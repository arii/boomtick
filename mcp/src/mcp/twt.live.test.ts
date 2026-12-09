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

it.skipIf(!live || !reviewPr || !reviewRepo)("reviews a real GitHub patch with fresh TwT receipts including --no-cache", () => {
  if (!reviewPr || !reviewRepo) throw new Error("Set the live review PR and repository.");
  const gitHubDiff = execFileSync("gh", ["pr", "diff", reviewPr, "--repo", reviewRepo], { encoding: "utf8" });
  const sessionId = "twt-review-live-" + randomUUID();
  const traces = new Set<string>();
  for (const flags of [[], ["--no-cache"]]) {
    const output = spawnSync("td", [
      "ai", "review", reviewPr, "--repo", reviewRepo, "--session-id", sessionId, "--max-cost-usd", reviewCeiling, ...flags,
    ], { encoding: "utf8", timeout: 605_000 });
    expect(output.status, output.stdout || output.stderr || output.error?.message).toBe(0);
    const review = z.object({
      recommendation: z.enum(["Review Required", "Not Approved"]),
      reviewComment: z.string(),
      observations: z.array(z.object({ path: z.string(), excerpt: z.string(), assessment: z.string() })).min(1),
      receipts: z.array(receiptSchema.shape.result.shape.receipt.extend({
        costUsd: z.number().min(0).max(Number(reviewCeiling)),
        files: z.array(z.string().min(1)).min(1),
      })).min(requireChunks ? 2 : 1),
    }).parse(JSON.parse(output.stdout));
    for (const { path, excerpt } of review.observations) {
      expect(review.reviewComment).toContain(path);
      expect(gitHubDiff.split(/^diff --git /m).slice(1).some((patch) =>
        patch.split("\n").some((line) => line === "--- a/" + path || line === "+++ b/" + path) &&
        patch.split("\n").some((line) => /^[+-]/.test(line) && line.slice(1).trim() === excerpt)
      )).toBe(true);
    }
    for (const receipt of review.receipts) {
      expect(traces.has(receipt.traceId)).toBe(false);
      traces.add(receipt.traceId);
    }
    console.info("Live PR review", { flags, receipts: review.receipts, review: review.reviewComment });
  }
}, 1_220_000);
