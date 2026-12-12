import { execFile, execFileSync, spawnSync } from "node:child_process";
import { mkdir, mkdtemp, readdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { delimiter, join } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { expect, it } from "vitest";

const entry = fileURLToPath(new URL("../index.ts", import.meta.url));
const nodeArgs = ["--import", "tsx", entry];

it("prints standalone help without reading stdin", async () => {
  const { stdout, stderr } = await promisify(execFile)(process.execPath, [...nodeArgs, "--help"], {
    timeout: 10_000,
  });
  expect(stderr).toBe("");
  expect(stdout).toContain("Usage: boomtick-mcp");
  expect(stdout).toContain("MCP server over stdio");
  expect(stdout).toContain("one JSON object from stdin");
  for (const flag of ["--help", "--workflow", "--extract", "--review", "--quote-review"]) {
    expect(stdout).toContain(flag);
  }
}, 15_000);

it("rejects unknown options before consuming review input", () => {
  for (const flags of [["--unknown"], ["--review", "--quote-only"], ["--help", "--review"]]) {
    const result = spawnSync(process.execPath, [...nodeArgs, ...flags], {
      input: "",
      encoding: "utf8",
      timeout: 10_000,
    });
    expect(result.status, result.stderr).toBe(1);
    expect(result.stderr).toContain("Unsupported boomtick-mcp arguments");
    expect(result.stdout).toBe("");
  }
  const td = spawnSync("td", ["--unknown", "review-issue", "1"], { encoding: "utf8" });
  expect(td.status, td.stderr).toBe(2);
  expect(td.stderr).toMatch(/No such option.*--unknown/);
});

it("validates standard issue Markdown and rejects missing scope over MCP stdio", async () => {
  const repo = await mkdtemp(join(tmpdir(), "td-validate-issue-"));
  const client = new Client({ name: "td-gates-integration", version: "1" });
  try {
    execFileSync("git", ["init", "--quiet", repo]);
    await writeFile(join(repo, "project_config.json"), JSON.stringify({
      github_repo: "arii/boomtick",
      vite_base_path: "/",
    }));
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
      args: ["--import", import.meta.resolve("tsx"), entry],
      cwd: repo,
      env: { ...Object.fromEntries(Object.entries(process.env).filter(
        (entry): entry is [string, string] => entry[1] !== undefined
      )), MCP_TRANSPORT: "stdio", BOOMTICK_REPO_PATH: repo },
    }));
    const validate = () => client.callTool({
      name: "validate_spec",
      arguments: { file },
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

it.skipIf(process.env.BOOMTICK_LIVE_GITHUB !== "1")("reads a GitHub issue over stdio without changing the checkout", async () => {
  const dir = await mkdtemp(join(tmpdir(), "td-github-issue-"));
  const repo = join(dir, "checkout");
  const cache = join(dir, "cache");
  const client = new Client({ name: "github-issue-integration", version: "1" });
  try {
    await mkdir(repo);
    const git = (...args: string[]) => execFileSync("git", args, { cwd: repo, encoding: "utf8" });
    git("init", "--quiet");
    const status = () => git("status", "--porcelain=v1", "--untracked-files=all", "--ignored");
    const before = status();
    const cli = fileURLToPath(new URL("../../../cli", import.meta.url));
    await client.connect(new StdioClientTransport({
      command: process.execPath,
      args: ["--import", import.meta.resolve("tsx"), entry],
      cwd: repo,
      env: {
        ...process.env,
        MCP_TRANSPORT: "stdio",
        PYTHONPATH: [cli, process.env.PYTHONPATH].filter(Boolean).join(delimiter),
        XDG_CACHE_HOME: cache,
        TD_NO_CACHE: "false",
      },
    }));
    const result = await client.callTool({
      name: "read_issue",
      arguments: { repo: "microsoft/vscode", issue: 1 },
    });
    expect(status()).toBe(before);
    expect(result.structuredContent, JSON.stringify(result)).toMatchObject({
      status: "success",
      issue: { number: 1, htmlUrl: "https://github.com/microsoft/vscode/issues/1" },
    });
    expect(await readdir(join(cache, "boomtick", "github"))).not.toHaveLength(0);
  } finally {
    await client.close();
    await rm(dir, { recursive: true, force: true });
  }
}, 30_000);
