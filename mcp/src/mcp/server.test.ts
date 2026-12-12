import { describe, it, expect, vi, beforeEach } from "vitest";
import { BoomtickMCPServer } from "./server.js";
import { flatToolDefinitions } from "./flat-tools.js";
import { config } from "../config.js";
import fs from "fs/promises";
import * as shellModule from "../lib/shell.js";
import * as gitLibModule from "../lib/git.js";
import * as tdCliModule from "../lib/tdCli.js";

vi.mock("fs/promises");
vi.mock("../config.js", () => ({
  config: {
    repoPath: "/mock/repo",
  },
}));

type TestTool = {
  name: string;
  outputSchema: { type: string; properties: Record<string, unknown> };
};

type TestContent = { uri: string; mimeType: string; text: string };

type TestResult = {
  prompts: Array<{ name: string }>;
  resources: Array<{ uri: string }>;
  resourceTemplates: Array<unknown>;
  contents: TestContent[];
  messages: Array<{ role: string; content: { type: string; text: string } }>;
  tools: TestTool[];
  structuredContent: Record<string, unknown>;
  content: Array<{ type: string; text: string }>;
  isError: boolean;
};

type TestHandler = (request: {
  method: string;
  params?: Record<string, unknown>;
}) => Promise<TestResult>;

type TestServerInstance = {
  _requestHandlers?: Map<string, TestHandler>;
  requestHandlers?: Map<string, TestHandler>;
};

describe("BoomtickMCPServer", () => {
  let mcpServer: BoomtickMCPServer;
  let serverInstance: TestServerInstance;
  let requestHandlers: Map<string, TestHandler>;

  beforeEach(() => {
    vi.resetAllMocks();
    requestHandlers = new Map<string, TestHandler>();

    mcpServer = new BoomtickMCPServer();
    serverInstance = (mcpServer as unknown as { server: TestServerInstance }).server;

    // Retrieve registered request handlers from SDK Server instance
    // SDK Server stores request handlers in server._requestHandlers or server.requestHandlers
    const handlers = serverInstance._requestHandlers || serverInstance.requestHandlers;
    if (handlers) {
      for (const [key, handler] of handlers.entries()) {
        requestHandlers.set(key, handler);
      }
    }
  });

  it("should instantiate server with correct name and capabilities", () => {
    expect(serverInstance).toBeDefined();
  });

  describe("ListPrompts", () => {
    it("should return prompts list", async () => {
      const handler = requestHandlers.get("prompts/list");
      expect(handler).toBeDefined();
      const result = await handler!({ method: "prompts/list" });
      expect(result.prompts).toBeDefined();
      expect(Array.isArray(result.prompts)).toBe(true);
    });
  });

  describe("GetPrompt", () => {
    it("should read prompt file and return message", async () => {
      const handler = requestHandlers.get("prompts/get");
      expect(handler).toBeDefined();

      vi.mocked(fs.readFile).mockResolvedValue("You are a helpful agent.");

      const result = await handler!({
        method: "prompts/get",
        params: { name: "test-agent" },
      });

      expect(fs.readFile).toHaveBeenCalledWith("/mock/repo/mcp/src/agents/test-agent.prompt.md", "utf-8");
      expect(result).toEqual({
        messages: [
          {
            role: "user",
            content: { type: "text", text: "You are a helpful agent." },
          },
        ],
      });
    });

    it("should prevent path traversal attacks", async () => {
      const handler = requestHandlers.get("prompts/get");

      await expect(
        handler!({
          method: "prompts/get",
          params: { name: "../../../etc/passwd" },
        })
      ).rejects.toThrow("Path traversal detected");
    });

    it("should throw when prompt file does not exist", async () => {
      const handler = requestHandlers.get("prompts/get");
      vi.mocked(fs.readFile).mockRejectedValue(new Error("File not found"));

      await expect(
        handler!({
          method: "prompts/get",
          params: { name: "nonexistent" },
        })
      ).rejects.toThrow("Prompt not found: nonexistent");
    });
  });

  describe("ListResources", () => {
    it("should return resources list containing workspace resources", async () => {
      const handler = requestHandlers.get("resources/list");
      expect(handler).toBeDefined();
      const result = await handler!({ method: "resources/list" });
      expect(result.resources).toBeDefined();
      expect(Array.isArray(result.resources)).toBe(true);
      const uris = result.resources.map((r: { uri: string }) => r.uri);
      expect(uris).toContain("mcp://workspace/agent-contract");
      expect(uris).toContain("mcp://git/changed-files");
      expect(uris).toContain("mcp://ci/latest-run");
    });

    it("should return resource templates list", async () => {
      const handler = requestHandlers.get("resources/templates/list");
      expect(handler).toBeDefined();
      const result = await handler!({ method: "resources/templates/list" });
      expect(result.resourceTemplates).toBeDefined();
      expect(Array.isArray(result.resourceTemplates)).toBe(true);
    });
  });

  describe("ReadResource", () => {
    it("should handle mcp://workspace/agent-contract", async () => {
      const handler = requestHandlers.get("resources/read");
      vi.mocked(fs.readFile).mockResolvedValue("# Agent Contract\nRule 1");

      const result = await handler!({
        method: "resources/read",
        params: { uri: "mcp://workspace/agent-contract" },
      });

      expect(fs.readFile).toHaveBeenCalledWith("/mock/repo/.agents/AGENT_CONTRACT.md", "utf-8");
      expect(result).toEqual({
        contents: [{ uri: "mcp://workspace/agent-contract", mimeType: "text/markdown", text: "# Agent Contract\nRule 1" }],
      });
    });

    it("should handle mcp://workspace/agent_contract (underscore variant)", async () => {
      const handler = requestHandlers.get("resources/read");
      vi.mocked(fs.readFile).mockResolvedValue("# Agent Contract\nRule 1");

      const result = await handler!({
        method: "resources/read",
        params: { uri: "mcp://workspace/agent_contract" },
      });

      expect(fs.readFile).toHaveBeenCalledWith("/mock/repo/.agents/AGENT_CONTRACT.md", "utf-8");
      expect(result).toEqual({
        contents: [{ uri: "mcp://workspace/agent_contract", mimeType: "text/markdown", text: "# Agent Contract\nRule 1" }],
      });
    });

    it("should handle repo://package-json", async () => {
      const handler = requestHandlers.get("resources/read");
      vi.mocked(fs.readFile).mockResolvedValue('{"name": "test"}');

      const result = await handler!({
        method: "resources/read",
        params: { uri: "repo://package-json" },
      });

      expect(result).toEqual({
        contents: [{ uri: "repo://package-json", mimeType: "application/json", text: '{"name": "test"}' }],
      });
    });

    it("should handle repo://design-tokens", async () => {
      const handler = requestHandlers.get("resources/read");
      vi.mocked(fs.readFile).mockResolvedValue("export const tokens = {};");

      const result = await handler!({
        method: "resources/read",
        params: { uri: "repo://design-tokens" },
      });

      expect(result).toEqual({
        contents: [{ uri: "repo://design-tokens", mimeType: "text/typescript", text: "export const tokens = {};" }],
      });
    });

    it("should handle repo://diff/:prNumber", async () => {
      const handler = requestHandlers.get("resources/read");
      vi.spyOn(shellModule, "runCommand").mockResolvedValue({ stdout: "diff --git a b", stderr: "", exitCode: 0, durationMs: 1, command: "gh" });

      const result = await handler!({
        method: "resources/read",
        params: { uri: "repo://diff/42" },
      });

      expect(result).toEqual({
        contents: [{ uri: "repo://diff/42", mimeType: "text/plain", text: "diff --git a b" }],
      });
    });

    it("should handle repo://ci/:prNumber", async () => {
      const handler = requestHandlers.get("resources/read");
      vi.spyOn(shellModule, "runCommand").mockResolvedValue({ stdout: '{"status":"success"}', stderr: "", exitCode: 0, durationMs: 1, command: "gh" });

      const result = await handler!({
        method: "resources/read",
        params: { uri: "repo://ci/42" },
      });

      expect(result.contents[0].uri).toBe("repo://ci/42");
      expect(JSON.parse(result.contents[0].text)).toEqual({ status: "success" });
    });

    it("should handle mcp://git/changed-files", async () => {
      const handler = requestHandlers.get("resources/read");
      vi.spyOn(gitLibModule, "getChangedFiles").mockResolvedValue([
        { status: "M", path: "src/index.ts" },
      ]);

      const result = await handler!({
        method: "resources/read",
        params: { uri: "mcp://git/changed-files" },
      });

      expect(result.contents[0].uri).toBe("mcp://git/changed-files");
      expect(result.contents[0].mimeType).toBe("application/json");
      expect(JSON.parse(result.contents[0].text)).toEqual({ files: [{ status: "M", path: "src/index.ts" }] });
    });

    it("should handle mcp://workspace/project-config", async () => {
      const handler = requestHandlers.get("resources/read");
      vi.mocked(fs.readFile).mockResolvedValue('{"packageName": "boomtick"}');

      const result = await handler!({
        method: "resources/read",
        params: { uri: "mcp://workspace/project-config" },
      });

      expect(result.contents[0].uri).toBe("mcp://workspace/project-config");
      expect(result.contents[0].mimeType).toBe("application/json");
      expect(JSON.parse(result.contents[0].text)).toEqual({ packageName: "boomtick" });
    });

    it("should handle mcp://git/status", async () => {
      const handler = requestHandlers.get("resources/read");

      const result = await handler!({
        method: "resources/read",
        params: { uri: "mcp://git/status" },
      });

      expect(result.contents[0].uri).toBe("mcp://git/status");
      expect(result.contents[0].mimeType).toBe("application/json");
      expect(JSON.parse(result.contents[0].text)).toHaveProperty("status");
    });

    it("should handle mcp://ci/latest-run", async () => {
      const handler = requestHandlers.get("resources/read");
      vi.spyOn(shellModule, "runCommand").mockResolvedValue({ stdout: '[{"databaseId":1,"status":"completed","conclusion":"success"}]', stderr: "", exitCode: 0, durationMs: 1, command: "gh" });

      const result = await handler!({
        method: "resources/read",
        params: { uri: "mcp://ci/latest-run" },
      });

      expect(result.contents[0].uri).toBe("mcp://ci/latest-run");
      expect(result.contents[0].mimeType).toBe("application/json");
      expect(JSON.parse(result.contents[0].text)).toEqual([{ databaseId: 1, status: "completed", conclusion: "success" }]);
    });

    it("should handle boomtick:// URIs", async () => {
      const handler = requestHandlers.get("resources/read");
      vi.mocked(fs.readFile).mockResolvedValue("# Agent Contract\nRule 1");

      const result = await handler!({
        method: "resources/read",
        params: { uri: "boomtick://workspace/agent-contract" },
      });

      expect(fs.readFile).toHaveBeenCalledWith("/mock/repo/.agents/AGENT_CONTRACT.md", "utf-8");
      expect(result.contents[0].uri).toBe("boomtick://workspace/agent-contract");
    });

    it("should throw when resource is unknown", async () => {
      const handler = requestHandlers.get("resources/read");

      await expect(
        handler!({
          method: "resources/read",
          params: { uri: "repo://unknown" },
        })
      ).rejects.toThrow("Resource not found: repo://unknown");
    });
  });

  describe("ListTools", () => {
    it("should return tools list", async () => {
      const handler = requestHandlers.get("tools/list");
      expect(handler).toBeDefined();
      const result = await handler!({ method: "tools/list" });
      expect(result.tools).toBeDefined();
      expect(Array.isArray(result.tools)).toBe(true);
    });

    it("should expose exactly the pruned worktree-safe toolset", async () => {
      const handler = requestHandlers.get("tools/list");
      const result = await handler!({ method: "tools/list" });
      const names = result.tools.map((t: { name: string }) => t.name).sort();
      expect(names).toEqual([
        "check_issue",
        "diff_ux",
        "issue_status",
        "read_issue",
        "read_pr",
        "read_repo_context",
        "review_issue",
        "search_context",
        "start_issue",
        "submit_issue",
        "validate_spec",
      ]);
    });

    it("publishes no schema definitions or references in tool inputs", () => {
      for (const { name, inputSchema } of flatToolDefinitions) {
        const keys: string[] = [];
        JSON.stringify(inputSchema, (key, value: unknown) => {
          keys.push(key);
          return value;
        });
        expect(keys, name).not.toContain("$defs");
        expect(keys, name).not.toContain("$ref");
      }
    });

    it("should ensure all tools have typed outputSchema and none are empty or untyped DEFAULT_OUTPUT_SCHEMA", async () => {
      const handler = requestHandlers.get("tools/list");
      const result = await handler!({ method: "tools/list" });
      for (const tool of result.tools) {
        expect(tool.outputSchema).toBeDefined();
        expect(tool.outputSchema.type).toBe("object");
        expect(tool.outputSchema.properties).toBeDefined();
        expect(Object.keys(tool.outputSchema.properties).length).toBeGreaterThan(0);
      }
    });
  });

  describe("CallTool", () => {
    it("rejects an issue write through the read-only tool", async () => {
      const handler = requestHandlers.get("tools/call");
      const result = await handler!({
        method: "tools/call",
        params: { name: "read_issue", arguments: { issue: 123, comment: "must not post" } },
      });
      expect(result.isError).toBe(true);
      expect(result.content[0].text).toContain("Unrecognized key");
    });

    it("rejects submission without explicit approval", async () => {
      const handler = requestHandlers.get("tools/call");
      const result = await handler!({
        method: "tools/call",
        params: { name: "submit_issue", arguments: { issue: 123, title: "Issue", base: "main" } },
      });
      expect(result.isError).toBe(true);
      expect(result.content[0].text).toContain("approvePush");
    });

    it("should return not-found for pruned legacy tools", async () => {
      const handler = requestHandlers.get("tools/call");
      for (const name of [
        // Absorbed into consolidated tools (feat/mcp-tool-consolidation-15-to-9).
        "boomtick_health",
        "run_workflow",
        "repo_test",
        "github_issue",
        "td_init",
        "repo_read_agent_context",
        "repo_read_ci_logs",
        "repo_run_tests",
        "github_get_pr",
        "github_issue_view",
        "github_issue_update",
        "github_issue_comment",
        // Pruned long before the consolidation.
        "github_get_pr_reviews",
        "github_get_pr_commits",
        "repo_get_workflow_runs",
        "repo_commit_patch",
        "repo_multi_exec",
        "skill_list",
        "skill_read",
        // Worktree lifecycle moved to the orchestrator (issue 1139, item 1).
        "worktree_create",
        "worktree_list",
        "worktree_remove",
      ]) {
        const result = await handler!({
          method: "tools/call",
          params: { name, arguments: {} },
        });
        expect(result.isError).toBe(true);
      }
    });

    it("dispatches validate_spec to the flat CLI", async () => {
      const handler = requestHandlers.get("tools/call");
      const run = vi.spyOn(tdCliModule, "runTDCli").mockResolvedValue({ valid: true });
      const response = await handler!({
        method: "tools/call",
        params: { name: "validate_spec", arguments: { file: "spec.md" } },
      });
      expect(run).toHaveBeenCalledWith(["--json", "validate-spec", "--", "spec.md"]);
      expect(response.structuredContent).toEqual({ valid: true });
    });

    it("should return error result for unknown tool", async () => {
      const handler = requestHandlers.get("tools/call");

      const result = await handler!({
        method: "tools/call",
        params: { name: "nonexistent.tool", arguments: {} },
      });

      expect(result).toEqual({
        content: [{ type: "text", text: "Tool not found: nonexistent.tool" }],
        isError: true,
      });
    });

    it("should return error result when tool execution throws error", async () => {
      const handler = requestHandlers.get("tools/call");
      vi.spyOn(tdCliModule, "runTDCli").mockRejectedValue(new Error("context index missing"));

      const result = await handler!({
        method: "tools/call",
        params: { name: "read_repo_context", arguments: {} },
      });

      expect(result).toEqual({
        content: [{ type: "text", text: "context index missing" }],
        isError: true,
      });
    });
  });
});
