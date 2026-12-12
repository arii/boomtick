import { Prompt, Resource, ResourceTemplate } from "@modelcontextprotocol/sdk/types.js";

export const MCP_PROMPTS: Prompt[] = [
  {
    name: "conflict-scout",
    description: "Find PRs worth rescuing.",
  },
  {
    name: "pr-consolidation",
    description: "Guidelines for analyzing and proposing consolidation of overlapping PRs.",
  },
  {
    name: "repo-context",
    description: "Gather repository context for a PR.",
  },
  {
    name: "repair-agent",
    description: "Apply the smallest safe fix for a PR.",
  },
  {
    name: "verifier-agent",
    description: "Verify that a repair works.",
  },
  {
    name: "pr-writer",
    description: "Write a summary for a replacement PR.",
  },
];

export const MCP_RESOURCES: Resource[] = [
  {
    uri: "boomtick://workspace/agent-contract",
    name: "Agent Contract",
    mimeType: "text/markdown",
    description: "The agent contract specification file (.agents/AGENT_CONTRACT.md) provided by the 'boomtick' MCP server.",
  },
  {
    uri: "mcp://workspace/agent-contract",
    name: "Agent Contract",
    mimeType: "text/markdown",
    description: "The agent contract specification file (.agents/AGENT_CONTRACT.md) provided by the 'boomtick' MCP server.",
  },
  {
    uri: "boomtick://workspace/project-config",
    name: "Project Configuration",
    mimeType: "application/json",
    description: "The project configuration (project_config.json) provided by the 'boomtick' MCP server.",
  },
  {
    uri: "mcp://workspace/project-config",
    name: "Project Configuration",
    mimeType: "application/json",
    description: "The project configuration (project_config.json) provided by the 'boomtick' MCP server.",
  },
  {
    uri: "boomtick://git/changed-files",
    name: "Git Changed Files",
    mimeType: "application/json",
    description: "List of changed files in the repository provided by the 'boomtick' MCP server.",
  },
  {
    uri: "mcp://git/changed-files",
    name: "Git Changed Files",
    mimeType: "application/json",
    description: "List of changed files in the repository provided by the 'boomtick' MCP server.",
  },
  {
    uri: "boomtick://git/status",
    name: "Git Status",
    mimeType: "application/json",
    description: "Current working directory git status provided by the 'boomtick' MCP server.",
  },
  {
    uri: "mcp://git/status",
    name: "Git Status",
    mimeType: "application/json",
    description: "Current working directory git status provided by the 'boomtick' MCP server.",
  },
  {
    uri: "boomtick://ci/latest-run",
    name: "Latest CI Run",
    mimeType: "application/json",
    description: "Recent CI exit statuses, workflow runs, and annotations provided by the 'boomtick' MCP server.",
  },
  {
    uri: "mcp://ci/latest-run",
    name: "Latest CI Run",
    mimeType: "application/json",
    description: "Recent CI exit statuses, workflow runs, and annotations provided by the 'boomtick' MCP server.",
  },
  {
    uri: "boomtick://repo/package-json",
    name: "package.json",
    mimeType: "application/json",
    description: "The root package.json file of the repository provided by the 'boomtick' MCP server.",
  },
  {
    uri: "repo://package-json",
    name: "package.json",
    mimeType: "application/json",
    description: "The root package.json file of the repository provided by the 'boomtick' MCP server.",
  },
  {
    uri: "boomtick://repo/design-tokens",
    name: "Design Tokens",
    mimeType: "application/json",
    description: "The design tokens used in the repository provided by the 'boomtick' MCP server.",
  },
  {
    uri: "repo://design-tokens",
    name: "Design Tokens",
    mimeType: "application/json",
    description: "The design tokens used in the repository provided by the 'boomtick' MCP server.",
  },
  {
    uri: "boomtick://workflows/registry",
    name: "Workflow Registry",
    mimeType: "application/json",
    description: "Registered run_workflow workflows with their descriptions and per-workflow JSON input schemas.",
  },
  {
    uri: "mcp://workflows/registry",
    name: "Workflow Registry",
    mimeType: "application/json",
    description: "Registered run_workflow workflows with their descriptions and per-workflow JSON input schemas.",
  },

];

export const MCP_RESOURCE_TEMPLATES: ResourceTemplate[] = [
  {
    uriTemplate: "mcp://git/diff/{prNumber}",
    name: "Git PR Diff",
    mimeType: "text/plain",
    description: "Diff and changed files for a pull request.",
  },
  {
    uriTemplate: "mcp://ci/logs/{prNumber}",
    name: "CI Logs",
    mimeType: "application/json",
    description: "CI logs for a pull request.",
  },
];

// The generated contract schemas carry readonly tuples where the MCP
// Tool type wants mutable fields, so every entry funnels through this
