import { execFile, execFileSync, spawnSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { once } from "node:events";
import { createServer, request } from "node:http";
import { promisify } from "node:util";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { expect, it } from "vitest";
import { z } from "zod";

const live = process.env.BOOMTICK_LIVE_TWT === "1";
const receiptSchema = z.object({
  status: z.literal("success"),
  result: z.object({
    summary: z.string().min(1),
    tags: z.array(z.string()).max(5),
    receipt: z.object({
      traceId: z.uuid(),
      provider: z.string().min(1),
      model: z.string().min(1),
      costUsd: z.number().min(0).max(0.01),
    }),
  }),
});

it.skipIf(!live)("extracts and records actual TwT receipts over MCP and td", async () => {
  const env = Object.fromEntries(Object.entries(process.env).flatMap(([k, v]) => v === undefined ? [] : [[k, v]]));
  const client = new Client({ name: "live-twt-extraction", version: "1" });
  const transport = new StdioClientTransport({ command: "boomtick-mcp", args: [], env, stderr: "inherit" });
  const sessionId = "twt-extract-live-" + randomUUID();
  const text = "A robotic arm at the warehouse sorts blue cartons onto a conveyor.";
  try {
    await client.connect(transport);
    const response = await client.callTool({
      name: "run_workflow",
      arguments: { workflow: "structured_extract", text, sessionId, maxCostUsd: 0.01 },
    }, undefined, { timeout: 100_000 });
    expect(response.isError, JSON.stringify(response.structuredContent)).not.toBe(true);
    const mcp = receiptSchema.parse(response.structuredContent);
    expect(mcp.result.summary).toMatch(/robot|arm/i);

    const raw = execFileSync("td", ["ai", "extract", "--session-id", sessionId, "--max-cost-usd", "0.01"], {
      input: text,
      encoding: "utf8",
      timeout: 105_000,
    });
    const cli = receiptSchema.parse(JSON.parse(raw));
    expect(cli.result.summary).toMatch(/robot|arm/i);
    expect(cli.result.receipt.traceId).not.toBe(mcp.result.receipt.traceId);
    console.info("Live MCP and CLI TwT receipts", [mcp.result.receipt, cli.result.receipt]);
  } finally {
    await client.close();
  }
}, 220_000);

it.skipIf(!live)("reports an unavailable TwT socket instead of bypassing it", () => {
  const result = spawnSync("td", [
    "ai", "extract", "--session-id", "twt-unreachable-" + randomUUID(), "--max-cost-usd", "0.01",
  ], {
    input: "A robot sorts cartons.",
    encoding: "utf8",
    env: { ...process.env, TWT_UDS: "/run/twt/missing-" + randomUUID() + ".sock" },
    timeout: 15_000,
  });
  expect(result.status).toBe(1);
  expect(JSON.parse(result.stdout)).toMatchObject({ status: "error", message: expect.stringMatching(/TwT models unavailable/) });
}, 20_000);

const reviewPr = process.env.BOOMTICK_LIVE_REVIEW_PR;
const reviewRepo = process.env.BOOMTICK_LIVE_REVIEW_REPO;
const reviewCeiling = process.env.BOOMTICK_LIVE_REVIEW_CEILING ?? "0.01";
const minPatchChars = Number(process.env.BOOMTICK_LIVE_REVIEW_MIN_PATCH_CHARS ?? "0");

async function observeReviewRequest(args: string[]) {
  const upstream = new URL(process.env.TWT_BASE_URL ?? "http://127.0.0.1:8000/v1");
  const socketPath = process.env.TWT_UDS;
  const completionPath = upstream.pathname.replace(/\/+$/, "") + "/chat/completions";
  const completions: string[] = [];
  const proxy = createServer((req, res) => {
    if (req.method === "POST" && req.url === completionPath) {
      const chunks: Buffer[] = [];
      req.on("data", (chunk: Buffer) => chunks.push(chunk));
      req.on("end", () => completions.push(Buffer.concat(chunks).toString("utf8")));
    }
    const outgoing = request(upstream, {
      socketPath, path: req.url, method: req.method, headers: req.headers,
    }, (incoming) => {
      res.writeHead(incoming.statusCode!, incoming.headers);
      incoming.pipe(res);
    });
    outgoing.on("error", (error) => {
      if (res.headersSent) res.destroy(error);
      else res.writeHead(502).end(error.message);
    });
    req.pipe(outgoing);
  });
  proxy.listen(0, "127.0.0.1");
  await once(proxy, "listening");
  try {
    const address = proxy.address();
    if (!address || typeof address === "string") throw new Error("Expected a loopback listener.");
    const env = { ...process.env, TWT_BASE_URL: `http://127.0.0.1:${address.port}${upstream.pathname}`, TWT_UDS: "" };
    const output = await promisify(execFile)("td", args, { env, timeout: 605_000 })
      .then(({ stdout }) => ({ status: 0, stdout }), (error: { code: unknown; stdout: string }) => ({
        status: error.code, stdout: error.stdout,
      }));
    return { ...output, completions };
  } finally {
    await promisify(proxy.close.bind(proxy))();
  }
}

it.skipIf(!live || !reviewPr || !reviewRepo)("uses JSON Schema for one live uncached PR review dispatch", async () => {
  if (!reviewPr || !reviewRepo) throw new Error("Set the live review PR and repository.");
  const gitHubDiff = execFileSync("gh", ["pr", "diff", reviewPr, "--repo", reviewRepo], { encoding: "utf8" });
  expect(gitHubDiff.length).toBeGreaterThanOrEqual(minPatchChars);
  const rejected = spawnSync("td", [
    "ai", "review", reviewPr, "--repo", reviewRepo, "--no-cache",
    "--session-id", "twt-review-budget-" + randomUUID(), "--max-cost-usd", "0",
  ], { encoding: "utf8", timeout: 605_000 });
  expect(rejected.status, rejected.stdout || rejected.stderr).toBe(1);
  expect(JSON.parse(rejected.stdout)).toMatchObject({
    status: "error",
    message: expect.stringMatching(/exceeding the \$0 session budget; no chunks sent/),
  });
  const output = await observeReviewRequest([
    "ai", "review", reviewPr, "--repo", reviewRepo, "--session-id", "twt-review-live-" + randomUUID(),
    "--max-cost-usd", reviewCeiling, "--no-cache",
  ]);
  expect(output.completions).toHaveLength(1);
  const { model, response_format } = JSON.parse(output.completions[0]);
  expect({ model, response_format }).toMatchObject({
    model: "route:coding",
    response_format: { type: "json_schema", json_schema: { strict: true, schema: { required: ["observations"] } } },
  });

  const result: unknown = JSON.parse(output.stdout);
  const receiptsSchema = z.tuple([receiptSchema.shape.result.shape.receipt.extend({
    costUsd: z.number().min(0).max(0.05),
    quotedCostUsd: z.number().min(0).max(Math.min(0.05, Number(reviewCeiling))),
    droppedFindings: z.number().int().nonnegative(),
  })]);
  let classification: string;
  let receipt: z.infer<typeof receiptsSchema>[0];
  if (output.status === 0) {
    const review = z.object({
      recommendation: z.enum(["Review Required", "Not Approved"]),
      receipts: receiptsSchema,
      quotedTotalUsd: z.number().min(0).max(Number(reviewCeiling)),
    }).parse(result);
    [receipt] = review.receipts;
    expect(receipt.quotedCostUsd).toBeCloseTo(review.quotedTotalUsd, 9);
    classification = "schema-valid";
  } else {
    expect(output.status).toBe(1);
    const { message } = z.object({ status: z.literal("error"), message: z.string() }).parse(result);
    const guard = /^TwT review claimed ([1-9]\d*) finding\(s\) but no patch evidence could be verified\. Completed receipts: (\[.*\])$/.exec(message);
    expect(guard, message).not.toBeNull();
    [receipt] = receiptsSchema.parse(JSON.parse(guard![2]));
    expect(receipt.droppedFindings).toBe(Number(guard![1]));
    classification = "evidence-rejected";
  }
  const base = (process.env.TWT_BASE_URL ?? "http://127.0.0.1:8000/v1").replace(/\/+$/, "");
  const socket = process.env.TWT_UDS;
  const curl = ["--fail", "--silent", "--show-error", "--max-time", "5", ...(socket ? ["--unix-socket", socket] : [])];
  const catalog = z.object({ data: z.array(z.object({
    provider: z.string(), id: z.string(), json_schema: z.boolean(),
  })).nonempty() }).parse(JSON.parse(execFileSync("curl", [...curl, base + "/catalog"], { encoding: "utf8" })));
  expect(catalog.data).toContainEqual({ provider: receipt.provider, id: receipt.model, json_schema: true });
  const gateway = JSON.parse(execFileSync("curl", [
    ...curl, "--json", JSON.stringify({ trace_ids: [receipt.traceId] }), base + "/receipts",
  ], { encoding: "utf8" }));
  expect(gateway.receipts).toMatchObject([{
    trace_id: receipt.traceId, provider: receipt.provider, model: receipt.model, http_status: 200, upstream_attempts: 1,
  }]);
  expect(receipt.costUsd).toBeLessThanOrEqual(receipt.quotedCostUsd);
  console.info("Live uncached PR review", { classification, receipt });
}, 1_830_000);
