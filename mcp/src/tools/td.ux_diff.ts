import { dirname, resolve } from "node:path";
import { z } from "zod";
import { config } from "../config.js";
import { runCommand } from "../lib/shell.js";
import { TdUxDiffInputSchema, TdUxDiffResponseSchema, type TdUxDiffInput } from "./contract.js";

export { TdUxDiffInputSchema };

const captureSchema = z.object({ screenshot: z.string().nullable() });
const reportSchema = z.object({
  status: z.enum(["success", "error"]),
  json_path: z.string(),
  markdown_path: z.string(),
  pairs: z.array(z.object({
    base: captureSchema,
    head: captureSchema,
    comparison_screenshot: z.string().nullable(),
  })),
});
const commandSchema = z.discriminatedUnion("status", [
  reportSchema.extend({ status: z.literal("success") }),
  z.object({ status: z.literal("error"), message: z.string(), data: reportSchema.optional() }),
]);

export async function tdUxDiffHandler({ base, head, routes, viewports, outputDir }: TdUxDiffInput) {
  const args = ["ux", "diff", "--json", `--base=${base}`, `--head=${head}`, `--routes=${routes}`];
  if (viewports !== undefined) args.push(`--viewports=${viewports}`);
  if (outputDir !== undefined) args.push(`--out=${outputDir}`);

  const { exitCode, stdout, stderr } = await runCommand("td", args, { timeout: 240_000 });
  const first = stdout.indexOf("{");
  const last = stdout.lastIndexOf("}");
  if (first < 0 || last <= first || exitCode === null) {
    throw new Error(`td ux diff failed (exit ${exitCode}): ${stderr.trim() || stdout.trim()}`);
  }
  const command = commandSchema.parse(JSON.parse(stdout.slice(first, last + 1)));
  const report = command.status === "error" ? command.data : command;
  if (!report) throw new Error(command.status === "error" ? command.message : "td ux diff did not return a report");
  if ((exitCode === 0) !== (report.status === "success") || report.status !== command.status) {
    throw new Error(`td ux diff returned inconsistent status ${report.status} (exit ${exitCode})`);
  }
  const jsonPath = resolve(config.repoPath, report.json_path);
  const screenshotPaths = report.pairs.flatMap(({ base, head, comparison_screenshot }) =>
    [base.screenshot, head.screenshot, comparison_screenshot].flatMap((file) =>
      file === null ? [] : [resolve(dirname(jsonPath), file)]
    )
  );
  return TdUxDiffResponseSchema.parse({
    status: report.status,
    exitCode,
    jsonPath,
    markdownPath: resolve(config.repoPath, report.markdown_path),
    screenshotPaths,
  });
}
