import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { tmpdir } from "node:os";
import { z } from "zod";
import { connectTwt, twtCostCeilingSchema, twtJsonPayload, twtSessionIdSchema } from "../providers/twt.js";

const REQUEST_COST_CEILING_USD = 0.05;
const NANO_USD_PER_USD = 1_000_000_000;

const reviewInput = z.object({
  diff: z.string().min(1),
  files: z.array(z.string().min(1)).min(1),
  sessionId: twtSessionIdSchema,
  maxCostUsd: twtCostCeilingSchema,
  quoteOnly: z.boolean().default(false),
  reservationTrace: z.string().min(1).optional(),
});

const reviewOutput = z.object({
  observations: z.array(z.object({
    path: z.string().min(1),
    changeId: z.number().int().positive(),
    excerpt: z.string().min(1),
    assessment: z.string().trim().min(1),
    severity: z.enum(["note", "warning", "error"]),
  })).min(0).max(4),
});

const responseSchema = {
  name: "record_review",
  schema: z.toJSONSchema(reviewOutput, { target: "draft-7" }),
};

function getReviewCachePath(): string {
  return process.env.BOOMTICK_REVIEW_CACHE_PATH ?? join(tmpdir(), "boomtick-review-cache.json");
}

type ReviewRecommendation = "Approved" | "Review Required" | "Not Approved";
type ReviewObservationInput = z.infer<typeof reviewOutput>["observations"][number];
type ReviewGroundedObservation = ReviewObservationInput & { hunk: string | null };
type ReviewReceipt = {
  traceId: string;
  provider: string;
  model: string;
  costUsd: number;
  quotedCostUsd: number;
  files: string[];
  droppedObservations: number;
  droppedFindings: number;
};
type ReviewPatchResult = {
  // Null for a quote: no review ran, so there is no verdict (#1641).
  recommendation: ReviewRecommendation | null;
  reviewComment: string;
  findings: ReviewGroundedObservation[];
  observations: ReviewGroundedObservation[];
  reviewMode: "twt";
  modelUsed: boolean;
  quotedTotalUsd: number;
  summarizedFiles: Array<{ path: string; reason: SummaryReason }>;
  droppedObservations: number;
  droppedFindings: number;
  receipts: ReviewReceipt[];
  chunks?: Array<{ files: string[]; quotedCostUsd: number }>;
};

type ReviewCache = Record<string, ReviewPatchResult>;
type ReviewCacheScope = { repo: string; branch: string };
let reviewCachePath: string | null = null;
let reviewCachePromise: Promise<ReviewCache> | null = null;

function gitScopeValue(args: string[]) {
  try {
    return execFileSync("git", args, { encoding: "utf8" }).trim();
  } catch {
    return "";
  }
}

function reviewCacheScope(): ReviewCacheScope {
  return {
    repo: gitScopeValue(["remote", "get-url", "origin"]) || gitScopeValue(["rev-parse", "--show-toplevel"]) || process.cwd(),
    branch: gitScopeValue(["branch", "--show-current"]) || gitScopeValue(["rev-parse", "--short", "HEAD"]) || "HEAD",
  };
}

async function loadReviewCache(): Promise<ReviewCache> {
  const currentPath = getReviewCachePath();
  if (reviewCachePromise && reviewCachePath === currentPath) {
    return reviewCachePromise;
  }
  reviewCachePath = currentPath;
  reviewCachePromise = readFile(currentPath, "utf8")
    .then((text) => JSON.parse(text) as ReviewCache)
    .catch(() => ({}));
  return reviewCachePromise;
}

async function saveReviewCache(cache: ReviewCache): Promise<void> {
  const currentPath = getReviewCachePath();
  reviewCachePath = currentPath;
  await mkdir(dirname(currentPath), { recursive: true });
  await writeFile(currentPath, JSON.stringify(cache, null, 2));
  reviewCachePromise = Promise.resolve(cache);
}

export function reviewCacheKey(input: { diff: string; files: string[]; maxCostUsd: number; quoteOnly: boolean; repo: string; branch: string }): string {
  return createHash("sha256").update(JSON.stringify(input)).digest("hex");
}

function chooseRecommendation(observations: ReviewGroundedObservation[]): ReviewRecommendation {
  if (observations.some(({ severity }) => severity === "error")) return "Not Approved";
  if (observations.some(({ severity }) => severity === "warning")) return "Review Required";
  return "Approved";
}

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
  hunks?: Map<string, { text: string; id?: number }[]>;
};

export function groundObservations(groups: FileChanges[], observations: ReviewObservationInput[]) {
  const changes = new Map(groups.flatMap((group) => group.lines.map((line) => [line.id, { group, line }] as const)));
  let droppedObservations = 0;
  let droppedFindings = 0;
  const grounded = observations.flatMap(({ path, changeId, excerpt, assessment, severity }) => {
    const change = changes.get(changeId);
    const hunk = change?.line.hunk ?? null;
    let canonical: string | undefined;
    if (change?.group.path === path) {
      if (hunk === null) {
        if (severity === "note" && change.line.text === excerpt) canonical = excerpt;
      } else {
        const lines = change.group.hunks!.get(hunk)!;
        const start = lines.findIndex(({ id }) => id === changeId);
        const cited = excerpt.split(/\r?\n/);
        const span = lines.slice(start, start + cited.length).map(({ text }) => text);
        if (start >= 0 && span.length === cited.length &&
          [0, 1].some((prefixLength) => span.every((line, i) => line.slice(prefixLength).trim() === cited[i].trim()))) {
          canonical = span.join("\n");
        }
      }
    }
    if (canonical === undefined) {
      droppedObservations++;
      if (severity !== "note") droppedFindings++;
      return [];
    }
    return [{ path, changeId, hunk, excerpt: canonical, assessment, severity }];
  }) as ReviewGroundedObservation[];
  return { grounded, droppedObservations, droppedFindings };
}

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
    const group: FileChanges = { path, lines: [], hunks: new Map() };
    let hunk = "";
    for (const text of lines.slice(start)) {
      if (text.startsWith("@@ ")) {
        hunk = text;
        group.hunks!.set(hunk, []);
      } else if (/^[ +-]/.test(text)) {
        if (text[0] !== " " && text.slice(1).trim()) {
          group.lines.push({ id: ++id, hunk, text });
          group.hunks!.get(hunk)!.push({ id, text });
        } else {
          group.hunks!.get(hunk)!.push({ text });
        }
      }
    }
    return group.lines.length ? [group] : [];
  });
}

function formatGroups(groups: FileChanges[]) {
  return groups.flatMap(({ path, lines, hunks }) => {
    const format = ({ id, text }: { id?: number; text: string }) => id === undefined ? text : `[${id}] ${text}`;
    const headers = [...new Set(lines.flatMap(({ hunk }) => hunk === null ? [] : [hunk]))];
    return [`File: ${path}`, ...(
      headers.length ? headers.flatMap((header) => [header, ...hunks!.get(header)!.map(format)]) : lines.map(format)
    )];
  }).join("\n");
}

export async function reviewPatch(raw: unknown): Promise<ReviewPatchResult> {
  const { diff, files, sessionId, maxCostUsd, quoteOnly, reservationTrace } = reviewInput.parse(raw);
  const scope = reviewCacheScope();
  const cacheKey = reviewCacheKey({ diff, files, maxCostUsd, quoteOnly, ...scope });
  const cache = await loadReviewCache();
  if (!reservationTrace) {
    const cached = cache[cacheKey];
    if (cached) {
      // Quotes cached before #1641 carry a fake "Approved"; a result
      // with no model used is a quote and must not report a verdict.
      if (!cached.modelUsed) cached.recommendation = null;
      return structuredClone(cached);
    }
  }
  const groups = groupChanges(diff, files);
  if (!groups.length) {
    throw new Error("PR has no reviewable text changes.");
  }
  const client = await connectTwt({ sessionId, maxCostUsd: Math.min(REQUEST_COST_CEILING_USD, maxCostUsd) }, "coding_cost_quote", reservationTrace);
  const chunks: { payload: ReturnType<typeof twtJsonPayload>; groups: FileChanges[]; quotedCostUsd: number }[] = [];
  async function plan(batch: FileChanges[]): Promise<void> {
    const payload = { ...twtJsonPayload(responseSchema, formatGroups(batch),
      "Review the complete supplied hunks for concrete regressions. Use the exact path and numeric changeId of the first changed line in the excerpt. Copy that line or contiguous lines in the same hunk, including diff prefixes but omitting [ID] labels. Explain how the cited change causes the defect, not just a concern. For test assertions, follow execution in the new version (context and + lines), including the last assignment, selection or state transition before the assertion. Do not assume code or test steps outside the supplied hunks. If required context is missing, report a verification note, not a warning or error. File-level entries can only be notes (copy their full text as excerpt). Do not claim tests passed or approve the PR.",
      { maxTokens: 4096, reasoningEffort: "none" }),
      ...(reservationTrace ? { routing_decision: "factory:review" } : {}) };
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
    const [group] = batch;
    const headers = [...new Set(group.lines.map(({ hunk }) => hunk))];
    if (headers.length === 1) {
      throw new Error(`TwT review ceiling cannot fit a complete hunk in ${group.path}; no chunks sent.`);
    }
    const first = new Set(headers.slice(0, Math.floor(headers.length / 2)));
    await plan([{ ...group, lines: group.lines.filter(({ hunk }) => first.has(hunk)) }]);
    await plan([{ ...group, lines: group.lines.filter(({ hunk }) => !first.has(hunk)) }]);
  }
  await plan(groups);
  const quotedTotalUsd = chunks.reduce((sum, chunk) =>
    sum + Math.round(chunk.quotedCostUsd * NANO_USD_PER_USD), 0) / NANO_USD_PER_USD;
  if (quotedTotalUsd > maxCostUsd) {
    throw new Error(`TwT review quoted $${quotedTotalUsd} across ${chunks.length} chunks, exceeding the $${maxCostUsd} session budget; no chunks sent.`);
  }
  const summarizedFiles = groups.flatMap(({ path, summary }) => summary ? [{ path, reason: summary }] : []);
  if (quoteOnly) {
    const result: ReviewPatchResult = {
      recommendation: null,
      quotedTotalUsd,
      summarizedFiles,
      chunks: chunks.map(({ groups, quotedCostUsd }) => ({ files: groups.map(({ path }) => path), quotedCostUsd })),
      receipts: [],
      modelUsed: false,
      reviewComment: "",
      findings: [],
      observations: [],
      droppedObservations: 0,
      droppedFindings: 0,
      reviewMode: "twt",
    };
    cache[cacheKey] = result;
    await saveReviewCache(cache);
    return structuredClone(result);
  }

  const receipts: ReviewReceipt[] = [];
  const grounded: ReviewGroundedObservation[] = [];
  for (const [index, chunk] of chunks.entries()) {
    try {
      const call = await client.completeJson(chunk.payload, chunk.quotedCostUsd);
      const receipt = {
        ...call.receipt, quotedCostUsd: chunk.quotedCostUsd, files: chunk.groups.map(({ path }) => path),
        droppedObservations: 0, droppedFindings: 0,
      };
      receipts.push(receipt);
      let evidence: ReturnType<typeof groundObservations>;
      try {
        const trace = `(trace ${receipt.traceId})`;
        if (call.finishReason === "length") {
          throw new Error(`TwT review JSON output truncated at ${chunk.payload.max_tokens} tokens ${trace}.`);
        }
        if (!call.content?.trim()) throw new Error(`TwT review returned no JSON content ${trace}.`);
        let json: unknown;
        try {
          json = JSON.parse(call.content);
        } catch {
          throw new Error(`TwT review returned malformed JSON ${trace}.`);
        }
        const parsed = reviewOutput.safeParse(json);
        if (!parsed.success) throw new Error(`TwT review JSON did not match the review schema ${trace}.`);
        evidence = groundObservations(chunk.groups, parsed.data.observations);
      } catch (error) {
        if (reservationTrace) await client.recordTaskOutcome(receipt.traceId, false);
        throw error;
      }
      if (reservationTrace) await client.recordTaskOutcome(receipt.traceId, evidence.droppedObservations === 0);
      receipt.droppedObservations = evidence.droppedObservations;
      receipt.droppedFindings = evidence.droppedFindings;
      grounded.push(...evidence.grounded);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      throw new Error(`TwT review chunk ${index + 1}/${chunks.length} failed: ${message} Completed receipts: ${JSON.stringify(receipts)}`);
    }
  }

  const droppedObservations = receipts.reduce((sum, receipt) => sum + receipt.droppedObservations, 0);
  const droppedFindings = receipts.reduce((sum, receipt) => sum + receipt.droppedFindings, 0);
  const result: ReviewPatchResult = {
    recommendation: chooseRecommendation(grounded),
    reviewComment: grounded.map(({ path, hunk, excerpt, assessment }) =>
      `${path}${hunk ? ` ${hunk}` : ""}: ${excerpt}\n${assessment}`).join("\n"),
    findings: grounded.filter(({ severity }) => severity !== "note"),
    observations: grounded,
    reviewMode: "twt",
    modelUsed: true,
    quotedTotalUsd,
    summarizedFiles,
    droppedObservations,
    droppedFindings,
    receipts,
  };
  cache[cacheKey] = result;
  await saveReviewCache(cache);
  return structuredClone(result);
}
