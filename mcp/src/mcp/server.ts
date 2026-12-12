import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import {
  CallToolRequestSchema,
  ListToolsRequestSchema,
  ListResourcesRequestSchema,
  ListResourceTemplatesRequestSchema,
  ReadResourceRequestSchema,
  ListPromptsRequestSchema,
  GetPromptRequestSchema,
} from "@modelcontextprotocol/sdk/types.js";
import { config, initializeConfig } from "../config.js";
import { createSuccessResult, createErrorResult } from "../lib/result.js";
import { MCP_PROMPTS, MCP_RESOURCES, MCP_RESOURCE_TEMPLATES } from "./definitions.js";
import { flatTools, flatToolDefinitions } from "./flat-tools.js";
import { checkTdAvailability } from "../lib/tdHealth.js";
import { describeWorkflowRegistry } from "../tools/run_workflow.js";
import { getChangedFiles } from "../lib/git.js";
import { runCommand } from "../lib/shell.js";

import fs from "fs/promises";
import { existsSync, readFileSync } from "fs";
import path from "path";

import { spawnSync } from "child_process";
import { fileURLToPath } from "url";
import { createMcpHttpServer } from "./http.js";
import { resolveTransport } from "./transport.js";
import { installProcessGuards } from "../lib/processGuards.js";


export class BoomtickMCPServer {
  private server: Server;

  constructor() {
    this.server = this.createServer();
  }

  createServer(): Server {
    const server = new Server(
      {
        name: "boomtick-mcp",
        version: "0.2.0",
      },
      {
        capabilities: {
          tools: {},
          resources: {},
          prompts: {},
        },
      }
    );

    this.setupToolHandlers(server);
    this.setupResourceHandlers(server);
    this.setupPromptHandlers(server);
    return server;
  }

  private setupPromptHandlers(server: Server) {
    server.setRequestHandler(ListPromptsRequestSchema, async () => {
      return {
        prompts: MCP_PROMPTS,
      };
    });

    server.setRequestHandler(GetPromptRequestSchema, async (request) => {
      const name = request.params.name;

      const agentsDir = path.resolve(config.repoPath, "mcp/src/agents");
      // nosemgrep
      const promptPath = path.resolve(agentsDir, `${name}.prompt.md`);

      if (!promptPath.startsWith(agentsDir + path.sep)) {
        throw new Error("Path traversal detected");
      }

      try {
        const content = await fs.readFile(promptPath, "utf-8");
        return {
          messages: [
            {
              role: "user",
              content: { type: "text", text: content },
            },
          ],
        };
      } catch (e) {
        throw new Error(`Prompt not found: ${name}`);
      }
    });
  }

  private setupResourceHandlers(server: Server) {
    server.setRequestHandler(ListResourcesRequestSchema, async () => {
      return {
        resources: MCP_RESOURCES,
      };
    });

    server.setRequestHandler(ListResourceTemplatesRequestSchema, async () => {
      return {
        resourceTemplates: MCP_RESOURCE_TEMPLATES,
      };
    });

    server.setRequestHandler(ReadResourceRequestSchema, async (request) => {
      const uri = request.params.uri;
      if (
        uri === "boomtick://workspace/agent-contract" ||
        uri === "mcp://workspace/agent-contract" ||
        uri === "mcp://workspace/agent_contract"
      ) {
        const contractPath = path.join(config.repoPath, ".agents", "AGENT_CONTRACT.md");
        const content = await fs.readFile(contractPath, "utf-8");
        return {
          contents: [{ uri, mimeType: "text/markdown", text: content }],
        };
      }
      if (
        uri === "boomtick://workspace/project-config" ||
        uri === "mcp://workspace/project-config" ||
        uri === "mcp://workspace/project_config" ||
        uri === "repo://project-config"
      ) {
        const configPath = path.join(config.repoPath, "project_config.json");
        let content = "{}";
        try {
          content = await fs.readFile(configPath, "utf-8");
        } catch {
          // Fallback if file doesn't exist
        }
        return {
          contents: [{ uri, mimeType: "application/json", text: content }],
        };
      }
      if (
        uri === "boomtick://git/changed-files" ||
        uri === "mcp://git/changed-files" ||
        uri === "repo://changed-files"
      ) {
        const changedFiles = await getChangedFiles("main", "HEAD", config.repoPath);
        return {
          contents: [{ uri, mimeType: "application/json", text: JSON.stringify({ files: changedFiles }, null, 2) }],
        };
      }
      if (
        uri === "boomtick://git/status" ||
        uri === "mcp://git/status" ||
        uri === "repo://git-status" ||
        uri === "repo://status"
      ) {
        let statusText = "";
        try {
          const res = spawnSync("git", ["status", "--porcelain"], { cwd: config.repoPath, encoding: "utf-8" });
          statusText = res.stdout || "";
        } catch {
          // Fallback if git fails
        }
        return {
          contents: [{ uri, mimeType: "application/json", text: JSON.stringify({ status: statusText.trim() }, null, 2) }],
        };
      }
      if (
        uri === "boomtick://ci/latest-run" ||
        uri === "mcp://ci/latest-run" ||
        uri === "repo://ci/latest-run" ||
        uri === "repo://ci-latest-run"
      ) {
        const result = await runCommand("gh", ["run", "list", "--json", "databaseId,displayTitle,status,conclusion,url"]);
        if (result.exitCode !== 0) throw new Error(result.stderr);
        const workflowRuns: unknown = JSON.parse(result.stdout);
        return {
          contents: [{ uri, mimeType: "application/json", text: JSON.stringify(workflowRuns, null, 2) }],
        };
      }
      if (uri === "boomtick://repo/package-json" || uri === "repo://package-json" || uri === "mcp://workspace/package-json") {
        const content = await fs.readFile(path.join(config.repoPath, "package.json"), "utf-8");
        return {
          contents: [{ uri, mimeType: "application/json", text: content }],
        };
      }
      if (uri === "boomtick://repo/design-tokens" || uri === "repo://design-tokens" || uri === "mcp://workspace/design-tokens") {
        const tokensPath = path.join(config.repoPath, "src/styles/design-tokens.ts");
        const content = await fs.readFile(tokensPath, "utf-8");
        return {
          contents: [{ uri, mimeType: "text/typescript", text: content }],
        };
      }
      if (uri.startsWith("mcp://git/diff/") || uri.startsWith("repo://diff/")) {
        const prNumber = parseInt(uri.split("/").pop() || "");
        if (!Number.isSafeInteger(prNumber) || prNumber < 1) throw new Error("Invalid pull request number.");
        const result = await runCommand("gh", ["pr", "diff", String(prNumber)]);
        if (result.exitCode !== 0) throw new Error(result.stderr);
        return {
          contents: [{ uri, mimeType: "text/plain", text: result.stdout }],
        };
      }
      if (uri.startsWith("mcp://ci/logs/") || uri.startsWith("repo://ci/")) {
        const prNumber = parseInt(uri.split("/").pop() || "");
        if (!Number.isSafeInteger(prNumber) || prNumber < 1) throw new Error("Invalid pull request number.");
        const result = await runCommand("gh", ["pr", "checks", String(prNumber), "--json", "name,state,link"]);
        if (![0, 1, 8].includes(result.exitCode ?? -1)) throw new Error(result.stderr);
        const logs: unknown = JSON.parse(result.stdout);
        return {
          contents: [{ uri, mimeType: "application/json", text: JSON.stringify(logs, null, 2) }],
        };
      }
      if (uri === "boomtick://workflows/registry" || uri === "mcp://workflows/registry") {
        const registryDescriptor = await describeWorkflowRegistry();
        return {
          contents: [{ uri, mimeType: "application/json", text: JSON.stringify(registryDescriptor, null, 2) }],
        };
      }
      throw new Error(`Resource not found: ${uri}`);
    });
  }

  private setupToolHandlers(server: Server) {
    server.setRequestHandler(ListToolsRequestSchema, async () => {
      return {
        tools: flatToolDefinitions,
      };
    });

    server.setRequestHandler(CallToolRequestSchema, async (request) => {
      try {
        const name = request.params.name;
        if (!Object.hasOwn(flatTools, name)) return createErrorResult(`Tool not found: ${name}`);
        const tool = flatTools[name as keyof typeof flatTools];
        return createSuccessResult(await tool.invoke(request.params.arguments ?? {}));
      } catch (error) {
        return createErrorResult(error instanceof Error ? error.message : String(error));
      }
    });
  }
  private prepareEnvironmentAndPreflight() {
    const projectRoot = config.repoPath || process.cwd();
    const homeDir = process.env.HOME || "";
    const extraPaths = [];

    // 1. DYNAMIC PYTHON PATH (pip / virtualenv discovery)
    const venvDirs = [".venv", "venv", "env"];
    for (const venvDir of venvDirs) {
      const venvBin = path.join(projectRoot, venvDir, "bin");
      if (existsSync(venvBin)) {
        extraPaths.push(venvBin);
        break;
      }
    }

    // 2. DYNAMIC NODE PATH (.nvmrc parsing)
    const nvmrcPath = path.join(projectRoot, ".nvmrc");
    let targetNodeVersion = "";

    if (existsSync(nvmrcPath)) {
      const rawVersion = readFileSync(nvmrcPath, "utf-8").trim();
      targetNodeVersion = rawVersion.startsWith("v") ? rawVersion : `v${rawVersion}`;
    }

    if (homeDir) {
      extraPaths.push(
        path.join(homeDir, ".local", "bin"),
        path.join(homeDir, "miniforge3", "bin"),
        path.join(homeDir, "anaconda3", "bin"),
        path.join(homeDir, "miniconda3", "bin")
      );

      if (process.env.NVM_BIN) {
        extraPaths.push(process.env.NVM_BIN);
      } else if (targetNodeVersion) {
        extraPaths.push(path.join(homeDir, ".nvm", "versions", "node", targetNodeVersion, "bin"));
      } else {
        extraPaths.push(path.join(homeDir, ".nvm", "versions", "node", process.version, "bin"));
      }
    }

    extraPaths.push(path.dirname(process.execPath));

    const currentPath = process.env.PATH || "";
    const updatedPaths = [...extraPaths, ...currentPath.split(path.delimiter)];
    process.env.PATH = Array.from(new Set(updatedPaths))
      .filter(Boolean)
      .join(path.delimiter);

    initializeConfig(projectRoot);
    const preflight = checkTdAvailability(projectRoot);
    if (!preflight.available) {
      throw new Error(`Flat CLI discovery failed: ${preflight.reason}`);
    }
    console.error("td verified on PATH");
  }

  async run() {
    installProcessGuards();
    this.prepareEnvironmentAndPreflight();

    // Audit H5: HTTP requires an explicit opt-in (--http or
    // MCP_TRANSPORT=http). PORT / HTTP_PORT never flip the transport —
    // service managers export PORT and stdio clients would hang forever.
    const args = process.argv.slice(2);
    const selection = resolveTransport(args);

    if (selection.transport === "http") {
      const mcpHttp = createMcpHttpServer({
        port: selection.port,
        bearerToken: selection.bearerToken,
        createServer: () => this.createServer(),
      });
      await mcpHttp.listen(selection.port);
      return;
    }

    const transport = new StdioServerTransport();
    await this.server.connect(transport);
    console.error("Boomtick MCP Server running on stdio");
  }
}
