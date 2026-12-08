import { z } from "zod";
import { callTwt, twtCostCeilingSchema, twtSessionIdSchema } from "../providers/twt.js";

const reviewInput = z.object({
  diff: z.string().min(1),
  files: z.array(z.string().min(1)).min(1),
  sessionId: twtSessionIdSchema,
  maxCostUsd: twtCostCeilingSchema,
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

export async function reviewPatch(raw: unknown) {
  const { diff, files, sessionId, maxCostUsd } = reviewInput.parse(raw);
  const changes: { path: string; excerpt: string }[] = [];
  const patchWithIds = diff.split(/^diff --git /m).slice(1).map((patch) => {
    const lines = patch.split("\n");
    const start = lines.findIndex((line) => line.startsWith("@@ "));
    if (start < 0) return patch;
    const headers = lines.slice(0, start).map((line) => line.trimEnd());
    const path = files.find((file) => headers.includes(`+++ b/${file}`))
      ?? files.find((file) => headers.includes(`--- a/${file}`));
    if (!path) return patch;
    return lines.map((line, index) => {
      if (index < start || !/^[+-]/.test(line) || !line.slice(1).trim()) return line;
      changes.push({ path, excerpt: line.slice(1).trim() });
      return `[${changes.length}] ${line}`;
    }).join("\n");
  }).join("\ndiff --git ");
  if (!changes.length) {
    throw new Error("PR has no reviewable text changes.");
  }
  const call = await callTwt(tool, {
    text: JSON.stringify({ files, diff: patchWithIds }),
    sessionId,
    maxCostUsd,
  }, "Review this pull request for concrete regressions. Use only the supplied patch; do not claim tests passed or approve the PR. For each observation name the actual changed file and give the numeric changeId in brackets on the added or removed line it concerns. If no actionable problem is evident, include a note describing a specific change and what would need verification.", 1024);

  let observations;
  try {
    ({ observations } = reviewOutput.parse(JSON.parse(call.arguments)));
  } catch {
    throw new Error(`TwT review failed output validation (trace ${call.receipt.traceId}).`);
  }
  const grounded = observations.map(({ path, changeId, assessment, severity }) => {
    const change = changes[changeId - 1];
    if (!change || change.path !== path) {
      throw new Error(`TwT review supplied unverified patch evidence (trace ${call.receipt.traceId}).`);
    }
    return { ...change, assessment, severity };
  });

  return {
    recommendation: grounded.some(({ severity }) => severity === "error") ? "Not Approved" : "Review Required",
    reviewComment: grounded.map(({ path, assessment }) => `${path}: ${assessment}`).join("\n"),
    findings: grounded.filter(({ severity }) => severity !== "note"),
    observations: grounded,
    reviewMode: "twt",
    modelUsed: true,
    receipt: call.receipt,
  };
}
