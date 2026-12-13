import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { realpath, readFile } from "node:fs/promises";
import { basename, dirname, isAbsolute, join, normalize, relative, sep } from "node:path";
import { promisify } from "node:util";
import { END, START, StateGraph } from "@langchain/langgraph";
import { z } from "zod";
import { type AttemptRecord } from "../errors.js";
import { connectTwt, TWT_ROUTE, twtCostCeilingSchema, twtJsonPayload, twtSessionIdSchema } from "../providers/twt.js";
import { type WorkflowDefinition } from "../registry.js";
import { WorkflowState } from "../state.js";
import { reviewPatch } from "./pr_review.js";

const run = promisify(execFile);
const commit = z.string().regex(/^[a-f0-9]{40}$/);
const common = z.object({
  head: commit.describe("Exact expected local Git HEAD. The checkout must be clean."),
  worktree: z.string().min(1).optional().describe("Absolute path to a worktree of the configured repository."),
  sessionId: twtSessionIdSchema,
  maxCostUsd: twtCostCeilingSchema,
});
const repoName = z.string().regex(/^[a-zA-Z0-9_.-]+\/[a-zA-Z0-9_.-]+$/);
const reviewInput = common.extend({
  reservationTrace: z.string().min(1),
  specFile: z.string().min(1).describe("Path to the approved scope spec relative to the target worktree."),
  ux: z.object({
    baseUrl: z.url(), headUrl: z.url(),
    routes: z.array(z.string().regex(/^\/(?!\/)[^,]*$/)).min(1).max(10),
  }).strict().optional(),
}).strict();
const briefInput = common.extend({
  repo: repoName,
  issue: z.number().int().positive(),
  reservationTrace: z.string().min(1),
  snapshot: z.object({
    repository: repoName, issue: z.number().int().positive(),
    revision: z.string(), title: z.string(), body: z.string(), body_sha256: z.string(),
  }).strict(),
}).strict();
const triageInput = common.extend({
  repo: repoName,
  text: z.string().trim().min(1).max(16_000).describe("Sanitized logs or browser evidence; do not include credentials."),
}).strict();
const briefSchema = z.strictObject({
  goal: z.string().min(1),
  checklist: z.array(z.string().min(1)).min(1).max(10),
  exclusions: z.array(z.string()).max(8),
});
const triageSchema = z.strictObject({
  title: z.string().trim().min(1).max(180),
  problem: z.string().min(1),
  scope: z.string().min(1),
  doneWhen: z.array(z.string().min(1)).min(1).max(8),
});

type Common = z.infer<typeof common>;
type RunContext = {
  root: string; head: string;
  step<T>(name: string, action: () => Promise<T>): Promise<T>;
};
type FlowResult = { output: Record<string, unknown>; model: string; traceIds: string[] };
const sha256 = (value: string) => createHash("sha256").update(value).digest("hex");

async function command(cwd: string, file: string, args: string[], timeout = 60_000) {
  try {
    return (await run(file, args, { cwd, timeout, maxBuffer: 4 * 1024 * 1024 })).stdout;
  } catch (error) {
    const result = error as { code?: string | number; signal?: string };
    throw new Error(`${file} ${args[0]} failed (${result.code ?? result.signal ?? "unknown status"}).`);
  }
}

async function gitRoot(cwd: string, option: string) {
  return realpath((await command(cwd, "git", ["rev-parse", "--path-format=absolute", option])).trim());
}

async function assertHead(root: string, head: string) {
  const actual = (await command(root, "git", ["rev-parse", "HEAD"])).trim();
  if (actual !== head || (await command(root, "git", ["status", "--porcelain", "--untracked-files=all"])).trim()) {
    throw new Error("The requested exact HEAD is not checked out cleanly.");
  }
}

async function resolveRoot(input: Common) {
  const checkout = process.env.BOOMTICK_REPO_PATH ?? process.cwd();
  const root = input.worktree ? await realpath(input.worktree) : await gitRoot(checkout, "--show-toplevel");
  if ((input.worktree && !isAbsolute(input.worktree)) || root !== await gitRoot(root, "--show-toplevel") ||
      await gitRoot(root, "--git-common-dir") !== await gitRoot(checkout, "--git-common-dir")) {
    throw new Error("worktree must be a root of the configured Git repository.");
  }
  await assertHead(root, input.head);
  return root;
}

async function td(root: string, args: string[], timeout?: number) {
  const value = z.object({ status: z.string().optional() }).passthrough().parse(
    JSON.parse(await command(root, "td", ["--json", ...args], timeout)),
  );
  if (value.status === "error") throw new Error(`td ${args.slice(0, 2).join(" ")} reported an error.`);
  return value;
}

async function assertRemote(root: string, repo: string) {
  const url = (await command(root, "git", ["remote", "get-url", "origin"])).trim();
  const slug = /^(?:https:\/\/github\.com\/|ssh:\/\/git@github\.com\/|git@github\.com:)([\w.-]+\/[\w.-]+)$/.exec(url)?.[1];
  if (slug?.replace(/\.git$/, "").toLowerCase() !== repo.toLowerCase()) {
    throw new Error("repo must match the configured worktree's GitHub origin.");
  }
}

async function reviewBase(root: string, head: string) {
  const ref = (await command(root, "git", ["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"]).catch((error: Error) => {
    if (error.message !== "git symbolic-ref failed (1).") throw error;
    return "refs/remotes/origin/main";
  })).trim();
  return commit.parse((await command(root, "git", ["merge-base", ref, head])).trim());
}

async function exactSpec(root: string, head: string, path: string) {
  const file = await realpath(join(root, path));
  const rel = relative(root, file);
  if (isAbsolute(path) || rel === ".." || rel.startsWith(`..${sep}`)) throw new Error("specFile must be inside the target worktree.");
  const bytes = await readFile(file, "utf8");
  if (!bytes.trim()) throw new Error("specFile must not be empty.");
  if (bytes !== await command(root, "git", ["show", `${head}:${rel}`])) {
    throw new Error("specFile must be tracked and match the requested head.");
  }
  return { file, sha256: sha256(bytes) };
}

async function assertServedRevision(address: string, sha: string) {
  const url = new URL(address);
  if (!["http:", "https:"].includes(url.protocol) || !["127.0.0.1", "localhost", "[::1]"].includes(url.hostname) ||
      url.username || url.password || url.search || url.hash) throw new Error("UX revision URLs must be loopback URLs.");
  const response = await fetch(url, { method: "HEAD", redirect: "error", signal: AbortSignal.timeout(5_000) });
  if (!response.ok || response.headers.get("x-boomtick-revision") !== sha) {
    throw new Error("UX server did not attest the expected revision in X-BoomTick-Revision.");
  }
}

async function verifyAndReview(input: z.infer<typeof reviewInput>, { root, head, step }: RunContext): Promise<FlowResult> {
  assertReservation(input.reservationTrace);
  const { base, spec } = await step("pin_inputs", async () => ({
    base: await reviewBase(root, head), spec: await exactSpec(root, head, input.specFile),
  }));
  const receipts = await step("check_issue_receipts", async () => {
    const expected = z.object({ head: z.literal(head), current: z.literal(true), spec_sha256: z.literal(spec.sha256) });
    return z.object({ receipts: z.object({
      check: expected.extend({ audit: z.unknown() }),
      scope: expected.extend({ scope: z.unknown() }),
    }) }).parse(await td(root, ["issue-status"])).receipts;
  });
  const { audit } = receipts.check;
  const { scope } = receipts.scope;
  const ux = input.ux;
  const uxDiff = ux ? await step("ux_diff", async () => {
    await Promise.all([assertServedRevision(ux.baseUrl, base), assertServedRevision(ux.headUrl, head)]);
    const result = await td(root, ["diff-ux", "--base", ux.baseUrl, "--head", ux.headUrl,
      "--routes", ux.routes.join(",")], 240_000);
    await Promise.all([assertServedRevision(ux.baseUrl, base), assertServedRevision(ux.headUrl, head)]);
    return result;
  }) : null;
  const review = await step("review", async () => {
    await assertHead(root, head);
    if (base !== await reviewBase(root, head)) throw new Error("The verification base changed during the gates.");
    const args = ["diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames"];
    const diff = await command(root, "git", [...args, base, head, "--"]);
    const files = (await command(root, "git", [...args, "--name-only", "-z", base, head, "--"])).split("\0").filter(Boolean);
    return reviewPatch({ diff, files, sessionId: input.sessionId, maxCostUsd: input.maxCostUsd,
      reservationTrace: input.reservationTrace });
  });
  return {
    output: { base, specSha256: spec.sha256, audit, scope, uxDiff, review },
    model: review.receipts.at(-1)?.model ?? TWT_ROUTE,
    traceIds: review.receipts.map(({ traceId }) => traceId),
  };
}

function assertReservation(trace: string) {
  if (trace !== process.env.BOOMTICK_ISSUE_TRACE_FILE) {
    throw new Error("Issue workflow must be launched from td with an active spend reservation.");
  }
}

async function extract<S extends z.ZodType>(input: Common & { reservationTrace?: string }, schema: S,
  task: string, name: string, instructions: string, context: unknown) {
  const client = await connectTwt(input, "factory_task_outcomes", input.reservationTrace);
  const payload = { ...twtJsonPayload({
    name, schema: z.toJSONSchema(schema, { target: "draft-7" }),
  }, JSON.stringify(context), instructions, { maxTokens: 1024, reasoningEffort: "none" }),
    routing_decision: task };
  const call = await client.completeJson(payload, input.maxCostUsd);
  let parsed: z.output<S>;
  try {
    if (!call.content || call.finishReason === "length") throw new Error("Incomplete output.");
    parsed = schema.parse(JSON.parse(call.content));
  } catch {
    await client.recordTaskOutcome(call.receipt.traceId, false);
    throw new Error(`TwT returned invalid workflow output (trace ${call.receipt.traceId}).`);
  }
  await client.recordTaskOutcome(call.receipt.traceId, true);
  return { payload: parsed, receipt: call.receipt };
}

async function issueBrief(input: z.infer<typeof briefInput>, { root, head, step }: RunContext): Promise<FlowResult> {
  assertReservation(input.reservationTrace);
  const issue = await step("validate_snapshot", async () => {
    await assertRemote(root, input.repo);
    const pinned = input.snapshot;
    if (pinned.repository !== input.repo || pinned.issue !== input.issue || sha256(pinned.body) !== pinned.body_sha256) {
      throw new Error("Issue snapshot identity or body hash does not match.");
    }
    return pinned;
  });
  const context = await step("rag_context", async () => {
    const primary = dirname(await gitRoot(root, "--git-common-dir"));
    const result = await td(root, ["search-context", "--repo", primary, "--", issue.title], 120_000);
    const hits = z.array(z.object({
      filepath: z.string().min(1), start_line: z.number().int().positive(), end_line: z.number().int().positive(),
    })).parse(result.hits);
    if (!hits.length) throw new Error("No matching RAG context; make sure the primary checkout has a current local index.");
    return Promise.all(hits.slice(0, 5).map(async ({ filepath, start_line, end_line }) => {
      if (isAbsolute(filepath) || filepath.includes(":") || normalize(filepath).startsWith(`..${sep}`) ||
          basename(filepath).startsWith(".env")) throw new Error("Unsafe path in RAG index.");
      const lines = (await command(root, "git", ["show", `${head}:${filepath}`])).split("\n");
      if (start_line > end_line || end_line > lines.length) throw new Error("RAG index does not match the requested revision.");
      return { filepath, start_line, end_line, text: lines.slice(start_line - 1, end_line).join("\n").slice(0, 2000) };
    }));
  });
  const brief = await step("extract_brief", () => extract(input, briefSchema, "factory:issue_brief", "record_issue_brief",
    "Write a scoped implementation checklist. Follow the issue scope; do not invent requirements or expand it.", { issue, context }));
  return {
    output: {
      repo: input.repo, issue: { number: issue.issue, url: `https://github.com/${input.repo}/issues/${issue.issue}`, updatedAt: issue.revision, bodySha256: issue.body_sha256 },
      context: context.map(({ filepath, start_line, end_line }) => ({ filepath, start_line, end_line })),
      brief: brief.payload, receipt: brief.receipt,
    },
    model: brief.receipt.model,
    traceIds: [brief.receipt.traceId],
  };
}

async function triageToIssue(input: z.infer<typeof triageInput>, { root, step }: RunContext): Promise<FlowResult> {
  await step("validate_repo", () => assertRemote(root, input.repo));
  const digest = sha256(input.text.normalize("NFKC").replace(/\s+/g, " ").trim());
  const marker = `boomtick-triage-${digest}`;
  const triage = await step("extract_issue", () => extract(input, triageSchema, "factory:triage", "record_issue_draft",
    "Turn evidence into one actionable GitHub issue. Do not fabricate reproduction or include credentials in the draft.", input.text));
  const { title, problem, scope, doneWhen } = triage.payload;
  const titleKey = (value: string) => value.normalize("NFKC").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
  const duplicates = await step("dedupe_issues", async () => {
    try {
      if (!titleKey(title)) throw new Error("Draft title has no searchable text.");
      const prefix = `repo:${input.repo} is:issue`;
      const query = `${prefix} "${titleKey(title)}" in:title OR ${prefix} "${marker}" in:body`;
      const response = z.object({ total_count: z.number(), incomplete_results: z.literal(false), items: z.array(z.object({
        number: z.number(), title: z.string(), html_url: z.url(), body: z.string().nullable(),
      })) }).parse(JSON.parse(await command(root, "gh", ["api", "--method", "GET", "search/issues", "-f", `q=${query}`, "-f", "per_page=100"])));
      if (response.total_count > response.items.length) throw new Error("Duplicate search result exceeded its completeness limit.");
      return response.items.filter((item) => titleKey(item.title) === titleKey(title) || item.body?.includes(`<!-- ${marker} -->`))
        .map(({ number, title, html_url }) => ({ number, title, url: html_url }));
    } catch (failure) {
      const error = failure instanceof Error ? failure.message : String(failure);
      throw new Error(`${error} (TwT trace ${triage.receipt.traceId}).`);
    }
  });
  return {
    output: {
      repo: input.repo, evidenceSha256: digest, duplicates,
      issuePayload: duplicates.length ? null : {
        title, body: `## Problem\n\n${problem}\n\n## Scope\n\n${scope}\n\n## Done when\n\n${doneWhen.map((x) => `- [ ] ${x}`).join("\n")}\n\n<!-- ${marker} -->`,
      },
      receipt: triage.receipt,
    },
    model: triage.receipt.model,
    traceIds: [triage.receipt.traceId],
  };
}

function fixedWorkflow<T extends Common>(
  id: string, description: string, schema: z.ZodType<T>, execute: (input: T, context: RunContext) => Promise<FlowResult>,
): WorkflowDefinition {
  const graph = new StateGraph(WorkflowState)
    .addNode("pin_head", async ({ input }) => {
      const pinned = schema.parse(input);
      const root = await resolveRoot(pinned);
      return { result: { root } };
    })
    .addNode("execute", async ({ input, result }) => {
      const parsed = schema.parse(input);
      const root = z.string().parse(result?.root);
      const steps: AttemptRecord[] = [];
      const step = async <R>(name: string, action: () => Promise<R>): Promise<R> => {
        try {
          const value = await action();
          steps.push({ name, tier: "local", model: "none", outcome: "ok" });
          return value;
        } catch (failure) {
          const error = failure instanceof Error ? failure.message : String(failure);
          steps.push({ name, tier: "local", model: "none", outcome: "failed", error });
          throw new Error(`${name}: ${error}`);
        }
      };
      try {
        const { output, model, traceIds } = await execute(parsed, { root, head: parsed.head, step });
        await step("verify_head", async () => {
          try {
            await assertHead(root, parsed.head);
          } catch {
            throw new Error(`HEAD changed during execution; receipt not attested (TwT traces ${traceIds.join(", ")}).`);
          }
        });
        return { steps, result: { head: parsed.head, sessionId: parsed.sessionId, maxCostUsd: parsed.maxCostUsd, ...output },
          tier: "twt" as const, model };
      } catch (failure) {
        return { steps, error: failure instanceof Error ? failure.message : String(failure) };
      }
    })
    .addEdge(START, "pin_head")
    .addEdge("pin_head", "execute")
    .addEdge("execute", END)
    .compile();
  return { id, description, inputSchema: schema, graph };
}

export function createFactoryWorkflows() {
  return [
    fixedWorkflow("verify_and_review", "Verify local check receipts and review the exact Git head under an issue spend reservation.", reviewInput, verifyAndReview),
    fixedWorkflow("issue_brief", "Read a GitHub issue and local RAG context; extract a scoped checklist with a TwT receipt.", briefInput, issueBrief),
    fixedWorkflow("triage_to_issue", "Extract an issue payload and search GitHub for duplicates without creating an issue.", triageInput, triageToIssue),
  ];
}
