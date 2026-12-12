import { z } from "zod";
import { config } from "../config.js";
import { runTDCli } from "../lib/tdCli.js";

const issue = z.number().int().positive();
const repo = z.string().regex(/^[\w.-]+\/[\w.-]+$/).optional();
const text = z.string().min(1);
const issueInput = z.strictObject({ issue: issue.optional() });
const issueNumber = (value?: number) => value === undefined ? [] : [String(value)];
const option = (name: string, value?: string) => value === undefined ? [] : [name, value];

function operation<T extends z.ZodType>(
  description: string,
  input: T,
  args: (data: z.infer<T>) => string[],
) {
  const schema = z.toJSONSchema(input);
  return {
    description,
    outputSchema: { type: "object" as const, properties: { status: { type: "string" } } },
    inputSchema: { ...schema, type: "object" as const },
    invoke: (data: unknown) => runTDCli(["--json", ...args(input.parse(data))]),
  };
}

function localRepo(value?: string) {
  if (value && value.toLowerCase() !== `${config.githubOwner}/${config.githubRepo}`.toLowerCase()) {
    throw new Error("Local repository operations require the configured repository.");
  }
  return config.repoPath;
}

export const flatTools = {
  read_repo_context: operation("Read the configured repository context index.", z.strictObject({ repo }), (p) =>
    ["read-repo-context", "--repo", localRepo(p.repo)]),
  read_issue: operation("Read one GitHub issue.", z.strictObject({ issue, repo }), (p) =>
    ["read-issue", String(p.issue), ...option("--repo", p.repo)]),
  read_pr: operation("Read one GitHub pull request snapshot.", z.strictObject({ pr: issue, repo }), (p) =>
    ["read-pr", String(p.pr), ...option("--repo", p.repo)]),
  search_context: operation("Search the configured repository's context index.", z.strictObject({ query: text, repo }), (p) =>
    ["search-context", "--repo", localRepo(p.repo), "--", p.query]),
  validate_spec: operation("Validate one local design specification.", z.strictObject({ file: text }), (p) =>
    ["validate-spec", "--", p.file]),
  start_issue: operation("Open or reuse the managed worktree for one issue.", z.strictObject({ issue, repo }), (p) =>
    ["start-issue", String(p.issue), "--repo", localRepo(p.repo)]),
  issue_status: operation("Read an issue worktree's head, receipt status, and saved submission.", issueInput, (p) =>
    ["issue-status", ...issueNumber(p.issue)]),
  check_issue: operation("Run the shared local CI plan, audit, and scope gates in a managed issue worktree.", issueInput.extend({
    specFile: text.optional(),
  }), (p) => ["check-issue", ...issueNumber(p.issue), ...option("--spec-file", p.specFile)]),
  diff_ux: operation("Compare two served revisions on the supplied routes.", z.strictObject({
    baseUrl: z.url(), headUrl: z.url(), routes: z.array(text).min(1),
  }), (p) => ["diff-ux", "--base", p.baseUrl, "--head", p.headUrl, "--routes", p.routes.join(",")]),
  review_issue: operation("Review a checked issue head under a durable issue budget.", issueInput.extend({
    specFile: text.optional(), sessionId: text, maxCostUsd: z.number().min(0),
  }), (p) => ["review-issue", ...issueNumber(p.issue), ...option("--spec-file", p.specFile),
    "--session-id", p.sessionId, "--max-cost-usd", String(p.maxCostUsd)]),
  submit_issue: operation("Submit a clean issue head as a draft pull request after explicit approval.", issueInput.extend({
    title: text, base: text, approvePush: z.literal(true),
  }), (p) => ["submit-issue", ...issueNumber(p.issue), "--title", p.title, "--base", p.base, "--approve-push"]),
};

export const flatToolDefinitions = Object.entries(flatTools).map(([name, tool]) => ({
  name, description: tool.description, inputSchema: tool.inputSchema, outputSchema: tool.outputSchema,
}));
