import { z } from "zod";
import { connectTwt, twtCostCeilingSchema, twtPayload, twtSessionIdSchema } from "../providers/twt.js";

const REQUEST_COST_CEILING_USD = 0.05;
const NANO_USD_PER_USD = 1_000_000_000;

const reviewInput = z.object({
  diff: z.string().min(1),
  files: z.array(z.string().min(1)).min(1),
  sessionId: twtSessionIdSchema,
  maxCostUsd: twtCostCeilingSchema,
  quoteOnly: z.boolean().default(false),
});

const reviewOutput = z.object({
  observations: z.array(z.object({
    path: z.string().min(1),
    changeId: z.number().int().positive(),
    assessment: z.string().trim().min(1),
    severity: z.enum(["note", "warning", "error"]),
  })).min(1).max(4),
});

const tool = {
  name: "record_review",
  description: "Record up to four concrete, patch-specific review observations.",
  parameters: z.toJSONSchema(reviewOutput, { target: "draft-7" }),
};

const LOCKFILES = new Set([
  "bun.lock", "bun.lockb", "Cargo.lock", "composer.lock", "Gemfile.lock",
  "go.sum", "npm-shrinkwrap.json", "package-lock.json", "Pipfile.lock",
  "pnpm-lock.yaml", "poetry.lock", "uv.lock", "yarn.lock",
]);

type SummaryReason = "deleted" | "lockfile" | "generated" | "snapshot";
type FileChanges = {
  path: string;
  summary?: SummaryReason;
  lines: { id: number; hunk: string | null; text: string }[];
};

function summaryReason(path: string, headers: string[]): SummaryReason | undefined {
  if (headers.includes("+++ /dev/null") || headers.some((line) => line.startsWith("deleted file mode "))) return "deleted";
  const parts = path.split("/");
  const name = parts.pop() ?? "";
  if (LOCKFILES.has(name)) return "lockfile";
  if (name.endsWith(".snap") || parts.includes("__snapshots__")) return "snapshot";
  if (parts.some((part) => ["generated", "__generated__", "dist"].includes(part)) || /\.generated\.[^.]+$/.test(name)) return "generated";
}

export function groupChanges(diff: string, files: string[]): FileChanges[] {
  let id = 0;
  return diff.split(/^diff --git /m).slice(1).flatMap((patch) => {
    const lines = patch.split("\n");
    const start = lines.findIndex((line) => line.startsWith("@@ "));
    const headers = (start < 0 ? lines : lines.slice(0, start)).map((line) => line.trimEnd());
    const path = files.find((file) => headers.includes(`+++ b/${file}`) || headers.includes(`rename to ${file}`))
      ?? files.find((file) => headers.includes(`--- a/${file}`))
      ?? files.find((file) => headers[0] === `a/${file} b/${file}`);
    if (!path) return [];
    const summary = summaryReason(path, headers);
    if (summary) return [{
      path,
      summary,
      lines: [{ id: ++id, hunk: null, text: `File-level change: ${summary}; line diff omitted.` }],
    }];
    if (start < 0) return [];
    const group: FileChanges = { path, lines: [] };
    let hunk = lines[start];
    for (const line of lines.slice(start + 1)) {
      if (line.startsWith("@@ ")) hunk = line;
      if (/^[+-]/.test(line) && line.slice(1).trim()) {
        group.lines.push({ id: ++id, hunk, text: line });
      }
    }
    return group.lines.length ? [group] : [];
  });
}

function formatGroups(groups: FileChanges[]) {
  return groups.flatMap(({ path, lines }) => {
    let hunk;
    const text = [`File: ${path}`];
    for (const line of lines) {
      if (line.hunk !== null && line.hunk !== hunk) text.push(hunk = line.hunk);
      text.push(`[${line.id}] ${line.text}`);
    }
    return text;
  }).join("\n");
}

export async function reviewPatch(raw: unknown) {
  const { diff, files, sessionId, maxCostUsd, quoteOnly } = reviewInput.parse(raw);
  const groups = groupChanges(diff, files);
  if (!groups.length) {
    throw new Error("PR has no reviewable text changes.");
  }
  const client = await connectTwt({ sessionId, maxCostUsd: REQUEST_COST_CEILING_USD }, "coding_cost_quote");
  const chunks: { payload: ReturnType<typeof twtPayload>; groups: FileChanges[]; quotedCostUsd: number }[] = [];
  async function plan(batch: FileChanges[]): Promise<void> {
    const payload = twtPayload(tool, formatGroups(batch),
      "Review changed lines for concrete regressions. File-level entries omit line contents; cite them only for verification notes, not inferred defects. Do not infer missing code, claim tests passed, or approve the PR. For each observation use the file path and numeric changeId in brackets. If no actionable problem is evident, note a specific change and what would need verification.",
      { maxTokens: 4096, reasoningEffort: "none" });
    const quotedCostUsd = await client.quote(payload);
    if (quotedCostUsd !== null) {
      chunks.push({ payload, groups: batch, quotedCostUsd });
      return;
    }
    if (batch.length > 1) {
      const middle = Math.floor(batch.length / 2);
      await plan(batch.slice(0, middle));
      await plan(batch.slice(middle));
      return;
    }
    const [{ path, lines }] = batch;
    if (lines.length === 1) {
      throw new Error(`TwT review ceiling cannot fit change [${lines[0].id}] in ${path}; no chunks sent.`);
    }
    const middle = Math.floor(lines.length / 2);
    await plan([{ path, lines: lines.slice(0, middle) }]);
    await plan([{ path, lines: lines.slice(middle) }]);
  }
  await plan(groups);
  const quotedTotalUsd = chunks.reduce((sum, chunk) =>
    sum + Math.round(chunk.quotedCostUsd * NANO_USD_PER_USD), 0) / NANO_USD_PER_USD;
  if (quotedTotalUsd > maxCostUsd) {
    throw new Error(`TwT review quoted $${quotedTotalUsd} across ${chunks.length} chunks, exceeding the $${maxCostUsd} session budget; no chunks sent.`);
  }
  const summarizedFiles = groups.flatMap(({ path, summary }) => summary ? [{ path, reason: summary }] : []);
  if (quoteOnly) {
    return {
      quotedTotalUsd,
      summarizedFiles,
      chunks: chunks.map(({ groups, quotedCostUsd }) => ({ files: groups.map(({ path }) => path), quotedCostUsd })),
      receipts: [],
      modelUsed: false,
    };
  }

  const receipts = [];
  const grounded = [];
  for (const [index, chunk] of chunks.entries()) {
    try {
      const call = await client.complete(chunk.payload, chunk.quotedCostUsd);
      const receipt = { ...call.receipt, quotedCostUsd: chunk.quotedCostUsd, files: chunk.groups.map(({ path }) => path) };
      receipts.push(receipt);
      let observations;
      try {
        ({ observations } = reviewOutput.parse(JSON.parse(call.arguments)));
      } catch {
        throw new Error(`TwT review failed output validation (trace ${receipt.traceId}).`);
      }
      const changes = new Map(chunk.groups.flatMap(({ path, lines }) =>
        lines.map(({ id, text, hunk }) => [id, { path, excerpt: hunk === null ? text : text.slice(1).trim(), fileLevel: hunk === null }] as const)));
      grounded.push(...observations.map(({ path, changeId, assessment, severity }) => {
        const change = changes.get(changeId);
        if (!change || change.path !== path) {
          throw new Error(`TwT review supplied unverified patch evidence (trace ${receipt.traceId}).`);
        }
        const { fileLevel, ...evidence } = change;
        return { ...evidence, assessment, severity: fileLevel ? "note" : severity };
      }));
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      throw new Error(`TwT review chunk ${index + 1}/${chunks.length} failed: ${message} Completed receipts: ${JSON.stringify(receipts)}`);
    }
  }

  return {
    recommendation: grounded.some(({ severity }) => severity === "error") ? "Not Approved" : "Review Required",
    reviewComment: grounded.map(({ path, assessment }) => `${path}: ${assessment}`).join("\n"),
    findings: grounded.filter(({ severity }) => severity !== "note"),
    observations: grounded,
    reviewMode: "twt",
    modelUsed: true,
    quotedTotalUsd,
    summarizedFiles,
    receipts,
  };
}
