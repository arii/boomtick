#!/usr/bin/env node
// Contract parity gate (#1636).
//
// verify:schemas only proves the generators run. This gate proves the three
// contracts a caller can meet agree for the tools the MCP flat tools share
// with the td CLI:
//   1. the packaged CLI schema (`td --json schema`),
//   2. the MCP advertised flat-tool input schemas (built mcp/dist), and
//   3. actual argument acceptance on both sides (parser rejection on the CLI,
//      zod rejection on the MCP, and one real shared dispatch: validate-spec).
//
// The field map below is the explicit contract. A field that appears on one
// side without a map entry, a type change, or a requiredness change fails the
// gate. Transforms that are deliberate (a number serialized into a string
// flag, an array comma-joined into one flag, a literal-true boolean becoming
// flag presence) are declared per field, never silently tolerated.
//
// MCP tools that do not dispatch to td (run_workflow, the github_* and repo_*
// server tools) take no CLI arguments and are out of scope by design. The two
// CLI commands with no MCP wrapper are listed in CLI_ONLY so a new unwrapped
// command also fails the gate until it is declared.
//
// Inputs: TD_BIN (default .venv/bin/td), MCP_FLAT_TOOLS (default
// mcp/dist/mcp/flat-tools.js). Runs as the last step of verify:schemas.
import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const root = process.cwd();
const tdBin = process.env.TD_BIN || path.join(root, ".venv/bin/td");
const flatToolsPath = process.env.MCP_FLAT_TOOLS || path.join(root, "mcp/dist/mcp/flat-tools.js");

for (const [label, file] of [
  ["td binary", tdBin],
  ["built MCP flat-tools module", flatToolsPath],
]) {
  if (!existsSync(file)) {
    console.error(`verify-contract-parity: missing ${label}: ${file}. Build the MCP tool and provision the venv first.`);
    process.exit(254);
  }
}

// to: "argument" for a positional, otherwise the CLI flag. cliType/mcpType are
// the types each side must advertise today; via names a deliberate transform.
const SHARED = [
  { mcp: "read_repo_context", cli: "read-repo-context", fields: { repo: { to: "--repo", cliType: "string" } } },
  {
    mcp: "read_issue",
    cli: "read-issue",
    fields: { issue: { to: "argument", cliType: "integer" }, repo: { to: "--repo", cliType: "string" } },
  },
  {
    mcp: "read_pr",
    cli: "read-pr",
    fields: { pr: { to: "argument", cliType: "integer" }, repo: { to: "--repo", cliType: "string" } },
  },
  {
    mcp: "search_context",
    cli: "search-context",
    fields: { query: { to: "argument", cliType: "string" }, repo: { to: "--repo", cliType: "string" } },
  },
  { mcp: "validate_spec", cli: "validate-spec", fields: { file: { to: "argument", cliType: "string" } } },
  {
    mcp: "start_issue",
    cli: "start-issue",
    fields: { issue: { to: "argument", cliType: "integer" }, repo: { to: "--repo", cliType: "string" } },
  },
  { mcp: "issue_status", cli: "issue-status", fields: { issue: { to: "argument", cliType: "integer" } } },
  {
    mcp: "check_issue",
    cli: "check-issue",
    fields: { issue: { to: "argument", cliType: "integer" }, specFile: { to: "--spec-file", cliType: "string" } },
  },
  {
    mcp: "diff_ux",
    cli: "diff-ux",
    fields: {
      baseUrl: { to: "--base", cliType: "string" },
      headUrl: { to: "--head", cliType: "string" },
      routes: { to: "--routes", cliType: "string", mcpType: "array", via: "array comma-joined into one flag" },
    },
  },
  {
    mcp: "review_issue",
    cli: "review-issue",
    fields: {
      issue: { to: "argument", cliType: "integer" },
      specFile: { to: "--spec-file", cliType: "string" },
      sessionId: { to: "--session-id", cliType: "string" },
      maxCostUsd: { to: "--max-cost-usd", cliType: "string", mcpType: "number", via: "number serialized into the flag value" },
    },
  },
  {
    mcp: "submit_issue",
    cli: "submit-issue",
    fields: {
      issue: { to: "argument", cliType: "integer" },
      title: { to: "--title", cliType: "string" },
      base: { to: "--base", cliType: "string" },
      approvePush: {
        to: "--approve-push",
        cliType: "boolean",
        via: "literal true becomes flag presence; the MCP side requires it, the CLI parser does not",
        cliRequired: false,
      },
    },
  },
];

// Deliberate: operator/meta commands with no MCP wrapper.
const CLI_ONLY = ["issue-brief", "schema"];

const failures = [];
const fail = (message) => failures.push(message);

function runTd(args) {
  try {
    const out = execFileSync(tdBin, args, { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
    return { rc: 0, out };
  } catch (error) {
    return { rc: error.status ?? 1, out: `${error.stdout ?? ""}${error.stderr ?? ""}` };
  }
}

// 1. The packaged CLI schema.
const schemaRun = runTd(["--json", "schema"]);
if (schemaRun.rc !== 0) {
  console.error(`verify-contract-parity: td --json schema failed (${schemaRun.rc}): ${schemaRun.out.slice(0, 400)}`);
  process.exit(254);
}
const cliSchema = JSON.parse(schemaRun.out).schema;

// 2. The MCP advertised flat-tool schemas, from the built package.
process.env.PATH = `${path.dirname(tdBin)}${path.delimiter}${process.env.PATH}`;
const { flatTools, flatToolDefinitions } = await import(pathToFileURL(flatToolsPath).href);
const mcpTools = new Map(flatToolDefinitions.map((tool) => [tool.name, tool]));

// 3. Contract agreement for every shared tool.
for (const shared of SHARED) {
  const mcpTool = mcpTools.get(shared.mcp);
  if (!mcpTool) {
    fail(`${shared.mcp}: MCP flat tool is not advertised`);
    continue;
  }
  const cliCommand = cliSchema[shared.cli];
  if (!cliCommand) {
    fail(`${shared.mcp}: CLI command ${shared.cli} is missing from td --json schema`);
    continue;
  }
  const cliArgs = new Map();
  for (const arg of cliCommand.required_arguments ?? []) cliArgs.set(`argument:${arg.name}`, { ...arg, required: true });
  for (const arg of cliCommand.optional_arguments ?? []) cliArgs.set(`argument:${arg.name}`, { ...arg, required: false });
  for (const flag of cliCommand.required_flags ?? []) cliArgs.set(flag.flag, { ...flag, required: true });
  for (const flag of cliCommand.optional_flags ?? []) cliArgs.set(flag.flag, { ...flag, required: false });

  const mcpProps = mcpTool.inputSchema.properties ?? {};
  const mcpRequired = new Set(mcpTool.inputSchema.required ?? []);
  const mappedCliKeys = new Set();
  for (const [field, spec] of Object.entries(shared.fields)) {
    const cliKey = spec.to === "argument" ? `argument:${field}` : spec.to;
    mappedCliKeys.add(cliKey);
    const cliEntry = cliArgs.get(cliKey);
    if (!cliEntry) {
      fail(`${shared.mcp}.${field}: no matching CLI ${spec.to} on ${shared.cli}`);
      continue;
    }
    if (cliEntry.type !== spec.cliType) {
      fail(`${shared.mcp}.${field}: CLI type is ${cliEntry.type}, contract says ${spec.cliType}`);
    }
    const mcpProp = mcpProps[field];
    if (!mcpProp) {
      fail(`${shared.mcp}.${field}: MCP input schema has no such property`);
      continue;
    }
    const expectedMcpType = spec.mcpType ?? spec.cliType;
    if (mcpProp.type !== expectedMcpType) {
      fail(`${shared.mcp}.${field}: MCP type is ${mcpProp.type}, contract says ${expectedMcpType}`);
    }
    const expectedCliRequired = spec.cliRequired ?? mcpRequired.has(field);
    if (cliEntry.required !== expectedCliRequired) {
      fail(
        `${shared.mcp}.${field}: CLI required=${cliEntry.required} but MCP required=${mcpRequired.has(field)}` +
          (spec.via ? ` (declared transform: ${spec.via})` : ""),
      );
    }
  }
  for (const field of Object.keys(mcpProps)) {
    if (!(field in shared.fields)) fail(`${shared.mcp}.${field}: MCP property has no contract map entry`);
  }
  for (const cliKey of cliArgs.keys()) {
    if (!mappedCliKeys.has(cliKey)) fail(`${shared.mcp}: CLI ${cliKey} on ${shared.cli} has no contract map entry`);
  }
}
for (const name of mcpTools.keys()) {
  if (!SHARED.some((tool) => tool.mcp === name)) fail(`${name}: MCP flat tool has no contract map entry`);
}
for (const command of Object.keys(cliSchema)) {
  if (!SHARED.some((tool) => tool.cli === command) && !CLI_ONLY.includes(command)) {
    fail(`td ${command}: CLI command is neither shared nor declared CLI-only`);
  }
}

// 4. Actual argument acceptance, CLI side: every shared command must reject
// a missing or mistyped required input at parse time (exit 2, before any
// network or workspace access).
for (const shared of SHARED) {
  const cliCommand = cliSchema[shared.cli];
  const hasRequired = (cliCommand.required_arguments?.length ?? 0) + (cliCommand.required_flags?.length ?? 0) > 0;
  const optionalInt = [...(cliCommand.optional_arguments ?? [])].find((arg) => arg.type === "integer");
  const probe = hasRequired
    ? ["--json", shared.cli]
    : optionalInt
      ? ["--json", shared.cli, "not-an-integer"]
      : ["--json", shared.cli, "--parity-nope"];
  const run = runTd(probe);
  if (run.rc !== 2) {
    fail(`td ${shared.cli}: expected parser rejection (exit 2), got ${run.rc}: ${run.out.slice(0, 200)}`);
  }
}

// 5. Actual argument acceptance, MCP side: an invalid payload must be
// rejected by the tool's own input validation before it can dispatch to td.
for (const shared of SHARED) {
  const tool = flatTools[shared.mcp];
  const mcpTool = mcpTools.get(shared.mcp);
  const required = mcpTool.inputSchema.required ?? [];
  let payload = {};
  if (required.length === 0) {
    const [field, spec] = Object.entries(shared.fields)[0];
    payload = { [field]: spec.cliType === "integer" ? "not-an-integer" : 42 };
  }
  let rejected = false;
  try {
    await tool.invoke(payload);
  } catch {
    rejected = true;
  }
  if (!rejected) fail(`${shared.mcp}: MCP tool accepted an invalid payload ${JSON.stringify(payload)}`);
}

// 6. One real shared dispatch: validate-spec must return the same verdict
// through the packaged CLI and through the MCP tool, for a valid and an
// invalid spec. The MCP handler throws on the CLI's nonzero exit for an
// invalid spec, embedding the CLI JSON; the verdict inside must still agree.
const scratch = mkdtempSync(path.join(os.tmpdir(), "boomtick-parity-"));
try {
  const validSpec = path.join(scratch, "valid.md");
  writeFileSync(
    validSpec,
    "# Parity probe\n\n## Problem Statement\nProbe.\n\n## Goal\nProve parity.\n\n## Scope\n- scripts/verify-contract-parity.mjs (CREATE)\n\n## Definition of Done\n- [ ] Gate passes\n",
  );
  const invalidSpec = path.join(scratch, "invalid.md");
  writeFileSync(invalidSpec, "# Parity probe\n\n## Problem Statement\nProbe only.\n");

  for (const [label, file, expected] of [
    ["valid", validSpec, true],
    ["invalid", invalidSpec, false],
  ]) {
    const cliRun = runTd(["--json", "validate-spec", file]);
    let cliVerdict;
    try {
      cliVerdict = JSON.parse(cliRun.out).valid;
    } catch {
      fail(`validate-spec (${label}): CLI did not return JSON: ${cliRun.out.slice(0, 200)}`);
      continue;
    }
    if (cliVerdict !== expected) fail(`validate-spec (${label}): CLI verdict ${cliVerdict}, expected ${expected}`);

    let mcpVerdict;
    try {
      mcpVerdict = (await flatTools.validate_spec.invoke({ file })).valid;
    } catch (error) {
      const match = String(error.message).match(/"valid":\s*(true|false)/);
      mcpVerdict = match ? match[1] === "true" : undefined;
    }
    if (mcpVerdict !== expected) {
      fail(`validate-spec (${label}): MCP verdict ${mcpVerdict}, expected ${expected} to agree with the CLI`);
    }
  }
} finally {
  rmSync(scratch, { recursive: true, force: true });
}

if (failures.length > 0) {
  console.error(`verify-contract-parity: ${failures.length} parity failure(s):`);
  for (const failure of failures) console.error(`  - ${failure}`);
  process.exit(1);
}
console.log(
  `verify-contract-parity: ok (${SHARED.length} shared tools agree across the CLI schema, the MCP advertised inputs, and live acceptance probes; CLI-only: ${CLI_ONLY.join(", ")})`,
);
