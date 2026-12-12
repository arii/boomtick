import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { expect, it } from "vitest";
import { z } from "zod";

const live = process.env.BOOMTICK_LIVE_FACTORY === "1";
const paidReceipt = z.object({
  traceId: z.uuid(),
  costUsd: z.number().min(0).max(0.05),
  model: z.string().min(1),
  provider: z.string().min(1),
});

function git(cwd: string, ...args: string[]) {
  return execFileSync("git", args, { cwd, encoding: "utf8" }).trim();
}

async function withMcp(repo: string, test: (client: Client) => Promise<void>) {
  const client = new Client({ name: "live-factory", version: "1" });
  const transport = new StdioClientTransport({
    command: "boomtick-mcp", args: [], cwd: repo, stderr: "inherit",
    env: { ...Object.fromEntries(Object.entries(process.env).filter((entry): entry is [string, string] => entry[1] !== undefined)), BOOMTICK_REPO_PATH: repo },
  });
  try {
    await client.connect(transport);
    await test(client);
  } finally {
    await client.close();
  }
}

async function workflow(client: Client, name: string, parameters: Record<string, unknown>) {
  const response = await client.callTool({
    name: "run_workflow", arguments: { workflow: name, parameters },
  }, undefined, { timeout: 160_000 });
  return z.object({
    status: z.string(), error: z.string().nullable(), result: z.record(z.string(), z.unknown()).nullable(),
  }).parse(response.structuredContent);
}

it.skipIf(!live)("records a settled review receipt on a checked managed issue head", () => {
  const root = process.env.BOOMTICK_LIVE_FACTORY_WORKTREE;
  if (!root) throw new Error("Set BOOMTICK_LIVE_FACTORY_WORKTREE to a managed issue worktree with current check and scope receipts.");
  const spec = process.env.BOOMTICK_LIVE_FACTORY_SPEC;
  const td = (...args: string[]) => JSON.parse(execFileSync("td", ["--json", ...args], {
    cwd: root, encoding: "utf8", timeout: 220_000,
  }));
  const head = git(root, "rev-parse", "HEAD");
  const response = td("review-issue", "--session-id", "factory-review-" + randomUUID(),
    "--max-cost-usd", "0.05", ...(spec ? ["--spec-file", spec] : []));
  expect(response.status).toBe("success");
  expect(response.result.head).toBe(head);
  const review = z.object({ receipts: z.array(paidReceipt).min(1), quotedTotalUsd: z.number().max(0.05) }).parse(response.result.review);
  expect(td("issue-status").receipts.review).toMatchObject({
    head, current: true, trace_ids: review.receipts.map(({ traceId }) => traceId).sort(),
  });
}, 240_000);

it.skipIf(!live)("reads a live issue and produces a deduplicated draft over the same MCP contract", async () => {
  const repo = process.env.BOOMTICK_LIVE_FACTORY_REPO_PATH;
  if (!repo) throw new Error("Set BOOMTICK_LIVE_FACTORY_REPO_PATH to a clean BoomTick checkout with a local RAG index.");
  const head = git(repo, "rev-parse", "HEAD");
  const params = { head, repo: "arii/boomtick", sessionId: "factory-issues-" + randomUUID(), maxCostUsd: 0.02 };
  await withMcp(repo, async (client) => {
    const malformed = await workflow(client, "issue_brief", { ...params, issue: 0 });
    expect(malformed.error).toContain("Input rejected");
    const brief = await workflow(client, "issue_brief", { ...params, issue: 1613 });
    expect(brief.status, brief.error ?? "").toBe("success");
    expect(brief.result).toMatchObject({ head, issue: { number: 1613 }, brief: { checklist: expect.any(Array) } });
    const briefReceipt = paidReceipt.parse(brief.result?.receipt);
    const draft = await workflow(client, "triage_to_issue", {
      ...params, text: "Synthetic UI evidence: the imaginary purple carton counter displays negative zero after opening the archived list. Expected 0.",
    });
    expect(draft.status, draft.error ?? "").toBe("success");
    expect(draft.result).toMatchObject({
      head, duplicates: [], issuePayload: { title: expect.any(String), body: expect.stringContaining("boomtick-triage-") },
    });
    console.info("Live issue workflows", { head, brief: briefReceipt, triage: paidReceipt.parse(draft.result?.receipt) });
  });
}, 240_000);
