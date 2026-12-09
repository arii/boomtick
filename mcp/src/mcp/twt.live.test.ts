import { execFileSync, spawnSync } from "node:child_process";
import { randomUUID } from "node:crypto";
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
const requireChunks = process.env.BOOMTICK_LIVE_REVIEW_CHUNKS === "1";
const minPatchChars = Number(process.env.BOOMTICK_LIVE_REVIEW_MIN_PATCH_CHARS ?? "0");

it.skipIf(!live || !reviewPr || !reviewRepo)("reviews a real GitHub patch with fresh TwT receipts including --no-cache", () => {
  if (!reviewPr || !reviewRepo) throw new Error("Set the live review PR and repository.");
  const gitHubDiff = execFileSync("gh", ["pr", "diff", reviewPr, "--repo", reviewRepo], { encoding: "utf8" });
  expect(gitHubDiff.length).toBeGreaterThanOrEqual(minPatchChars);
  const expectedFiles = gitHubDiff.split(/^diff --git /m).slice(1).flatMap((patch) => {
    const lines = patch.split("\n");
    const start = lines.findIndex((line) => line.startsWith("@@ "));
    if (start < 0 || !lines.slice(start + 1).some((line) => /^[+-]\s*\S/.test(line))) return [];
    const headers = lines.slice(0, start);
    const path = headers.find((line) => line.startsWith("+++ b/"))
      ?? headers.find((line) => line.startsWith("--- a/"));
    return path ? [path.slice(6).trimEnd()] : [];
  });
  const rejected = spawnSync("td", [
    "ai", "review", reviewPr, "--repo", reviewRepo, "--no-cache",
    "--session-id", "twt-review-budget-" + randomUUID(), "--max-cost-usd", "0",
  ], { encoding: "utf8", timeout: 605_000 });
  expect(rejected.status, rejected.stdout || rejected.stderr).toBe(1);
  expect(JSON.parse(rejected.stdout)).toMatchObject({
    status: "error",
    message: expect.stringMatching(/exceeding the \$0 session budget; no chunks sent/),
  });
  const output = spawnSync("td", [
    "ai", "review", reviewPr, "--repo", reviewRepo, "--session-id", "twt-review-live-" + randomUUID(),
    "--max-cost-usd", reviewCeiling, "--no-cache",
  ], { encoding: "utf8", timeout: 605_000 });
  expect(output.status, output.stdout || output.stderr || output.error?.message).toBe(0);
  const review = z.object({
    recommendation: z.enum(["Review Required", "Not Approved"]),
    reviewComment: z.string(),
    observations: z.array(z.object({ path: z.string(), excerpt: z.string(), assessment: z.string() })),
    droppedObservations: z.number().int().nonnegative(),
    summarizedFiles: z.array(z.object({ path: z.string(), reason: z.string() })),
    receipts: z.array(receiptSchema.shape.result.shape.receipt.extend({
      costUsd: z.number().min(0).max(0.05),
      quotedCostUsd: z.number().min(0).max(0.05),
      files: z.array(z.string().min(1)).min(1),
    })).min(requireChunks ? 2 : 1),
    quotedTotalUsd: z.number().min(0).max(Number(reviewCeiling)),
  }).parse(JSON.parse(output.stdout));
  expect(review.observations.length + review.droppedObservations).toBeGreaterThan(0);
  expect(new Set(review.receipts.map(({ traceId }) => traceId)).size).toBe(review.receipts.length);
  expect(review.receipts.reduce((sum, receipt) => sum + receipt.quotedCostUsd, 0)).toBeCloseTo(review.quotedTotalUsd, 9);
  expect(new Set(review.receipts.flatMap(({ files }) => files)))
    .toEqual(new Set([...expectedFiles, ...review.summarizedFiles.map(({ path }) => path)]));
  for (const { path, excerpt } of review.observations) {
    expect(review.reviewComment).toContain(path);
    const summary = review.summarizedFiles.find((file) => file.path === path);
    if (summary) {
      expect(excerpt).toBe(`File-level change: ${summary.reason}; line diff omitted.`);
      continue;
    }
    expect(gitHubDiff.split(/^diff --git /m).slice(1).some((patch) =>
      patch.split("\n").some((line) => line === "--- a/" + path || line === "+++ b/" + path) &&
      patch.split("\n").some((line) => /^[+-]/.test(line) && line.slice(1).trim() === excerpt)
    )).toBe(true);
  }
  const catalogUrl = (process.env.TWT_BASE_URL ?? "http://127.0.0.1:8000/v1").replace(/\/+$/, "") + "/catalog";
  const socket = process.env.TWT_UDS;
  const catalog = z.object({ data: z.array(z.object({
    provider: z.string(), id: z.string(), json_schema: z.boolean(),
  })).nonempty() }).parse(JSON.parse(execFileSync("curl", [
    "--fail", "--silent", "--show-error", "--max-time", "5", ...(socket ? ["--unix-socket", socket] : []), catalogUrl,
  ], { encoding: "utf8" })));
  for (const receipt of review.receipts) {
    expect(receipt.costUsd).toBeLessThanOrEqual(receipt.quotedCostUsd);
    expect(catalog.data).toContainEqual({ provider: receipt.provider, id: receipt.model, json_schema: true });
  }
  console.info("Live uncached PR review", { receipts: review.receipts });
}, 1_830_000);
