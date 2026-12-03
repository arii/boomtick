import { z } from "zod";
import { resolveRepo } from "../lib/gitRemote.js";
import { runTDCli } from "../lib/tdCli.js";
import { GithubIssueDetailSchema, GithubIssueInputSchema, GithubIssueResponseSchema } from "./contract.js";

export { GithubIssueInputSchema };

const TdIssueSchema = GithubIssueDetailSchema.omit({ htmlUrl: true }).extend({
  number: z.number().int().positive(),
  title: z.string().min(1),
  state: z.enum(["open", "closed"]),
  html_url: z.string().nullable().default(null),
});

const TdCommentSchema = z.object({
  id: z.number().int().positive(),
  html_url: z.string(),
  body: z.string(),
  user: z.object({ login: z.string() }).nullable(),
  created_at: z.string(),
  updated_at: z.string(),
});

export function normalizeTdIssue(raw: unknown) {
  const { html_url, ...issue } = TdIssueSchema.parse(raw);
  return { ...issue, htmlUrl: html_url };
}

function normalizeTdComment(raw: unknown) {
  const comment = TdCommentSchema.parse(raw);
  return {
    id: comment.id,
    url: comment.html_url,
    body: comment.body,
    author: comment.user?.login ?? null,
    createdAt: comment.created_at,
    updatedAt: comment.updated_at,
  };
}

function isWriteField(name: "setBody" | "addLabels" | "removeLabels" | "state", value: unknown): boolean {
  if (value === undefined || value === null) return false;
  if (Array.isArray(value)) return value.length > 0;
  return true;
}

export async function githubIssueHandler(
  args: z.input<typeof GithubIssueInputSchema>
): Promise<Record<string, unknown>> {
  const params = GithubIssueInputSchema.parse(args);
  const targetRepo = resolveRepo(params.repo);

  const wantsComment = params.comment !== undefined;
  const wantsUpdate =
    isWriteField("setBody", params.setBody) ||
    isWriteField("addLabels", params.addLabels) ||
    isWriteField("removeLabels", params.removeLabels) ||
    isWriteField("state", params.state);

  // The wire schema cannot express "exactly one write kind"; enforce here so
  // a comment+update call fails before any td write happens.
  if (wantsComment && wantsUpdate) {
    throw new Error(
      "Exactly one write per call: pass 'comment' or body/label/state changes, not both"
    );
  }

  if (wantsComment) {
    const output = await runTDCli(
      [
        "gh", "issue-comment", params.issueNumber.toString(),
        "--body", params.comment as string,
        "--repo", targetRepo,
      ],
      "post comment"
    );
    return GithubIssueResponseSchema.parse({
      status: "success",
      comment: normalizeTdComment(output.comment),
    });
  }

  if (wantsUpdate) {
    const cmdArgs = ["gh", "issue-update", params.issueNumber.toString()];
    if (params.setBody) cmdArgs.push("--body", params.setBody);
    if (params.addLabels && params.addLabels.length > 0) cmdArgs.push("--add-labels", params.addLabels.join(","));
    if (params.removeLabels && params.removeLabels.length > 0) cmdArgs.push("--remove-labels", params.removeLabels.join(","));
    if (params.state) cmdArgs.push("--state", params.state);
    cmdArgs.push("--repo", targetRepo);

    const output = await runTDCli(cmdArgs, "update issue");
    return GithubIssueResponseSchema.parse({
      status: "success",
      issue: normalizeTdIssue(output.issue),
    });
  }

  // Read mode: no write fields present.
  const output = await runTDCli(
    ["gh", "issue-view", params.issueNumber.toString(), "--repo", targetRepo],
    "view issue"
  );
  return GithubIssueResponseSchema.parse({
    status: "success",
    issue: normalizeTdIssue(output.issue),
  });
}
