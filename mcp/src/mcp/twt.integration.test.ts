// Provider-safe cross-process gate (#1635): the packaged MCP workflow
// entries (--workflow and --extract) run the real structured_extract
// workflow against the real TwT gateway
// (tokens-with-taste/tests/stub_gateway_fixture.py) backed by one loopback
// stub provider. No provider credential is used and no request leaves
// loopback. This is blocking in the check plan; the paid live-provider
// variant stays opt-in in twt.live.test.ts (BOOMTICK_LIVE_TWT).
import { spawn, type ChildProcess } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { createServer, type Server } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterAll, beforeAll, expect, it } from "vitest";
import { z } from "zod";

const repoRoot = fileURLToPath(new URL("../../../", import.meta.url));
const entry = fileURLToPath(new URL("../index.ts", import.meta.url));
const fixture = join(repoRoot, "tokens-with-taste/tests/stub_gateway_fixture.py");
const text = "A robotic arm at the warehouse sorts blue cartons onto a conveyor.";

const receiptSchema = z.object({
  status: z.literal("success"),
  result: z.object({
    summary: z.string().min(1),
    tags: z.array(z.string()).max(5),
    receipt: z.object({
      traceId: z.uuid(),
      provider: z.literal("stub"),
      model: z.literal("stub/chat"),
      costUsd: z.number().min(0).max(0.5),
    }),
  }),
});

let stub: Server;
let stubRequests: { url: string; body: string }[] = [];
let twt: ChildProcess;
let twtBase: string;
let scratch: string;

// Spawn the packaged entry and feed it one JSON object on stdin. (spawn with
// an explicit stdin.end: execFile's input option never delivers EOF stdin
// on this Node, which leaves the entry waiting on stdin forever.)
function runEntry(flag: "--workflow" | "--extract", input: object) {
  return new Promise<{ status: number; receipt: unknown }>((resolve, reject) => {
    const child = spawn(process.execPath, ["--import", import.meta.resolve("tsx"), entry, flag], {
      cwd: repoRoot,
      env: { ...process.env, TWT_BASE_URL: twtBase, TWT_UDS: "" },
      stdio: ["pipe", "pipe", "pipe"],
    });
    let stdout = "";
    let stderr = "";
    child.stdout.on("data", (chunk) => (stdout += chunk));
    child.stderr.on("data", (chunk) => (stderr += chunk));
    const timer = setTimeout(() => {
      child.kill("SIGKILL");
      reject(new Error(`${flag} entry timed out after 60s. stderr: ${stderr.slice(0, 400)}`));
    }, 60_000);
    child.on("error", (error) => {
      clearTimeout(timer);
      reject(error);
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      try {
        resolve({ status: code ?? 1, receipt: JSON.parse(stdout) as unknown });
      } catch {
        reject(new Error(`${flag} entry did not print JSON (exit ${code}): ${stdout.slice(0, 200)} ${stderr.slice(0, 400)}`));
      }
    });
    child.stdin.end(JSON.stringify(input));
  });
}

async function freePort(): Promise<number> {
  const probe = createServer();
  await new Promise<void>((resolve) => probe.listen(0, "127.0.0.1", resolve));
  const address = probe.address();
  if (!address || typeof address === "string") throw new Error("Expected a loopback listener.");
  const port = address.port;
  await new Promise<void>((resolve) => probe.close(() => resolve()));
  return port;
}

function run(command: string, args: string[], timeout = 120_000): Promise<{ code: number; out: string }> {
  return new Promise((resolve) => {
    const child = spawn(command, args, { stdio: ["ignore", "pipe", "pipe"] });
    let out = "";
    child.stdout.on("data", (chunk) => (out += chunk));
    child.stderr.on("data", (chunk) => (out += chunk));
    const timer = setTimeout(() => child.kill("SIGKILL"), timeout);
    child.on("error", () => {
      clearTimeout(timer);
      resolve({ code: 1, out });
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      resolve({ code: code ?? 1, out });
    });
  });
}

// The fixture needs fastapi, httpx and uvicorn next to the twt package. Use
// the first interpreter that already has them (repo venv in dev); otherwise
// provision a throwaway venv from the checkout's tokens-with-taste package,
// so the gate also runs in CI jobs that only install the CLI.
async function resolvePython(scratchDir: string): Promise<string> {
  const candidates = [
    process.env.BOOMTICK_TWT_PYTHON,
    existsSync(join(repoRoot, ".venv/bin/python")) ? join(repoRoot, ".venv/bin/python") : undefined,
    "python3",
  ].filter((candidate): candidate is string => Boolean(candidate));
  for (const candidate of candidates) {
    const probe = await run(candidate, ["-c", "import fastapi, httpx, uvicorn"], 30_000);
    if (probe.code === 0) return candidate;
  }
  const venv = join(scratchDir, "venv");
  const created = await run("python3", ["-m", "venv", venv], 120_000);
  if (created.code !== 0) throw new Error(`Could not create a Python venv for the TwT fixture:\n${created.out}`);
  const python = join(venv, "bin/python");
  const installed = await run(join(venv, "bin/pip"), ["install", "--quiet", join(repoRoot, "tokens-with-taste")], 300_000);
  if (installed.code !== 0) throw new Error(`Could not install tokens-with-taste for the TwT fixture:\n${installed.out}`);
  const probe = await run(python, ["-c", "import fastapi, httpx, uvicorn"], 30_000);
  if (probe.code !== 0) throw new Error(`Provisioned venv still cannot import the TwT dependencies:\n${probe.out}`);
  return python;
}

async function waitForModels(base: string): Promise<void> {
  for (let attempt = 0; attempt < 60; attempt++) {
    try {
      const response = await fetch(`${base}/models`);
      const body = (await response.json()) as { data?: { id: string }[] };
      if (body.data?.some((model) => model.id === "stub/chat")) return;
    } catch {
      // Gateway not up yet.
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  throw new Error("TwT stub gateway did not serve stub/chat within 30s.");
}

beforeAll(async () => {
  scratch = await mkdtemp(join(tmpdir(), "boomtick-twt-integration-"));
  stubRequests = [];
  stub = createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", (chunk) => chunks.push(chunk));
    req.on("end", () => {
      stubRequests.push({ url: req.url ?? "", body: Buffer.concat(chunks).toString("utf8") });
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          id: "stub-1",
          model: "stub/chat",
          choices: [
            {
              finish_reason: "tool_calls",
              message: {
                role: "assistant",
                content: null,
                tool_calls: [
                  {
                    id: "call_1",
                    type: "function",
                    function: {
                      name: "extract_summary",
                      arguments: JSON.stringify({
                        summary: "A robotic arm sorts blue cartons.",
                        tags: ["robotics", "warehouse"],
                      }),
                    },
                  },
                ],
              },
            },
          ],
          usage: { prompt_tokens: 10, completion_tokens: 20, total_tokens: 30 },
        }),
      );
    });
  });
  await new Promise<void>((resolve) => stub.listen(0, "127.0.0.1", resolve));
  const stubAddress = stub.address();
  if (!stubAddress || typeof stubAddress === "string") throw new Error("Expected a loopback listener.");

  const twtPort = await freePort();
  twtBase = `http://127.0.0.1:${twtPort}/v1`;
  const python = await resolvePython(scratch);
  twt = spawn(
    python,
    [fixture, "--port", String(twtPort), "--db", join(scratch, "twt.sqlite3"), "--provider-url", `http://127.0.0.1:${stubAddress.port}/v1`],
    { stdio: ["ignore", "pipe", "pipe"] },
  );
  let twtLog = "";
  twt.stdout?.on("data", (chunk) => (twtLog += chunk));
  twt.stderr?.on("data", (chunk) => (twtLog += chunk));
  try {
    await waitForModels(twtBase);
  } catch (error) {
    throw new Error(`${error instanceof Error ? error.message : error}\nTwT gateway log:\n${twtLog}`);
  }
}, 420_000);

afterAll(async () => {
  twt?.kill("SIGTERM");
  await new Promise<void>((resolve) => stub?.close(() => resolve()));
  if (scratch) await rm(scratch, { recursive: true, force: true });
});

it("routes --workflow through the real TwT gateway and returns its receipt", async () => {
  const before = stubRequests.length;
  const run = await runEntry("--workflow", {
    workflow: "structured_extract",
    text,
    sessionId: `twt-integration-${Date.now()}`,
    maxCostUsd: 0.5,
  });
  expect(run.status, JSON.stringify(run.receipt)).toBe(0);
  const mcp = receiptSchema.parse(run.receipt);
  expect(mcp.result.summary).toMatch(/robotic arm/i);
  expect(mcp.result.receipt.costUsd).toBeGreaterThan(0);

  // The gateway, not the client, rewrote route:coding to the stub model and
  // sent exactly one completion to the provider.
  const sent = stubRequests.slice(before);
  expect(sent).toHaveLength(1);
  expect(JSON.parse(sent[0].body).model).toBe("chat");
}, 90_000);

it("runs the same extraction through the packaged --extract entry", async () => {
  const run = await runEntry("--extract", { text, sessionId: `twt-integration-cli-${Date.now()}`, maxCostUsd: 0.5 });
  expect(run.status, JSON.stringify(run.receipt)).toBe(0);
  const cli = receiptSchema.parse(run.receipt);
  expect(cli.result.summary).toMatch(/robotic arm/i);
}, 90_000);

it("enforces the cost ceiling before the provider is contacted", async () => {
  const before = stubRequests.length;
  const run = await runEntry("--workflow", {
    workflow: "structured_extract",
    text,
    sessionId: `twt-integration-cap-${Date.now()}`,
    maxCostUsd: 0,
  });
  expect(run.status, JSON.stringify(run.receipt)).toBe(1);
  const content = JSON.stringify(run.receipt);
  expect(content).not.toContain('"status":"success"');
  expect(stubRequests.length).toBe(before);

  // The 503 above is the ceiling, not an outage: the gateway's own quote
  // endpoint refuses the same route at a zero ceiling and fits it at 0.5.
  const quote = async (ceiling: number) =>
    (await (
      await fetch(`${twtBase}/chat/completions/quote`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Session-Id": "twt-integration-quote", "X-Max-Cost-Usd": String(ceiling) },
        body: JSON.stringify({ model: "route:coding", messages: [{ role: "user", content: text }], max_tokens: 256 }),
      })
    ).json()) as { fits: boolean };
  expect((await quote(0)).fits).toBe(false);
  expect((await quote(0.5)).fits).toBe(true);
  expect(stubRequests.length).toBe(before);
}, 90_000);
