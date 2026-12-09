import { spawnSync } from "node:child_process";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { expect, it } from "vitest";

const entry = fileURLToPath(new URL("../index.ts", import.meta.url));
const nodeArgs = ["--import", "tsx", entry];

it("rejects unknown options before consuming review input", () => {
  for (const flags of [["--unknown"], ["--review", "--quote-only"]]) {
    const result = spawnSync(process.execPath, [...nodeArgs, ...flags], {
      input: "",
      encoding: "utf8",
      timeout: 10_000,
    });
    expect(result.status, result.stderr).toBe(1);
    expect(result.stderr).toContain("Unsupported boomtick-mcp arguments");
    expect(result.stdout).toBe("");
  }
  const td = spawnSync("td", ["--unknown", "ai", "review", "1"], { encoding: "utf8" });
  expect(td.status, td.stderr).toBe(2);
  expect(td.stderr).toMatch(/No such option.*--unknown/);
});

it("validates standard issue Markdown and rejects missing scope over MCP stdio", async () => {
  const repo = await mkdtemp(join(tmpdir(), "td-validate-issue-"));
  const client = new Client({ name: "td-gates-integration", version: "1" });
  try {
    const file = join(repo, "issue.md");
    await writeFile(join(repo, "index.html"), "<h1>Example</h1>");
    const standard = [
      "## Context",
      "The current page title is missing.",
      "## Scope",
      "Add a descriptive title to `index.html`.",
      "## Acceptance Criteria",
      "1. The title is visible in the browser tab.",
      "## Verification",
      "```bash",
      "test -f index.html",
      "```",
    ].join("\n");
    await client.connect(new StdioClientTransport({
      command: process.execPath,
      args: nodeArgs,
      env: { ...Object.fromEntries(Object.entries(process.env).filter(
        (entry): entry is [string, string] => entry[1] !== undefined
      )), MCP_TRANSPORT: "stdio" },
    }));
    const validate = () => client.callTool({
      name: "td_validate_issue",
      arguments: { file, repoRoot: repo },
    });
    await writeFile(file, standard);
    const valid = await validate();
    expect(valid.isError, JSON.stringify(valid)).not.toBe(true);
    expect(valid.structuredContent).toMatchObject({
      valid: true,
      allowed_files: ["index.html"],
      acceptance_criteria: ["The title is visible in the browser tab."],
      verification_commands: ["test -f index.html"],
    });
    for (const invalid of ["", standard.replace("## Scope", "## Notes"), standard.replaceAll("index.html", "missing.html")]) {
      await writeFile(file, invalid);
      expect((await validate()).isError).toBe(true);
    }
  } finally {
    await client.close();
    await rm(repo, { recursive: true, force: true });
  }
}, 30_000);
