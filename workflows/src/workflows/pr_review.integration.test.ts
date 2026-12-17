import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, unlinkSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { once } from "node:events";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { expect, it, vi } from "vitest";
import { groundObservations, groupChanges, reviewCacheKey, reviewPatch } from "./pr_review.js";

it("scopes review cache keys by repo and branch", () => {
  const base = {
    diff: "diff --git a/example.ts b/example.ts\n--- a/example.ts\n+++ b/example.ts\n@@ -1 +1 @@\n-export const version = 1;\n+export const version = 2;\n",
    files: ["example.ts"],
    maxCostUsd: 0.05,
    quoteOnly: false,
  };
  const main = reviewCacheKey({ ...base, repo: "arii/boomtick", branch: "main" });
  expect(reviewCacheKey({ ...base, repo: "arii/remote-server", branch: "main" })).not.toEqual(main);
  expect(reviewCacheKey({ ...base, repo: "arii/boomtick", branch: "feature" })).not.toEqual(main);
});

it("keeps file-level summaries compact in a real Git patch without hiding source edits", () => {
  const cwd = mkdtempSync(join(tmpdir(), "boomtick-review-"));
  const git = (...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8" });
  const write = (path: string, contents: string | Buffer) => {
    mkdirSync(dirname(join(cwd, path)), { recursive: true });
    writeFileSync(join(cwd, path), contents);
  };
  try {
    git("init", "--quiet");
    const summaries = {
      "old source.ts": "deleted",
      "old.bin": "deleted",
      "package-lock.json": "lockfile",
      "app/pnpm-lock.yaml": "lockfile",
      "app/__snapshots__/large.snap": "snapshot",
      "app/generated/types.ts": "generated",
      "app/client.generated.ts": "generated",
    };
    for (const path of Object.keys(summaries)) write(path, "OMITTED_OLD_CONTENT\n");
    write("old.bin", Buffer.from([0, 1]));
    write("app/source.ts", "const edition = 'stable';\nexport const version = 1;\n");
    git("add", "--all");
    git("-c", "user.name=Integration Test", "-c", "user.email=test@example.invalid", "commit", "--quiet", "-m", "before");
    unlinkSync(join(cwd, "old source.ts"));
    unlinkSync(join(cwd, "old.bin"));
    for (const [path, reason] of Object.entries(summaries)) {
      if (reason !== "deleted") write(path, "OMITTED_NEW_CONTENT\n".repeat(2000));
    }
    write("app/source.ts", "const edition = 'stable';\nexport const version = 2;\n");
    const diff = git("diff", "--no-ext-diff", "HEAD");
    const files = git("diff", "--name-only", "-z", "HEAD").split("\0").slice(0, -1);
    expect(diff.length).toBeGreaterThan(100_000);
    const groups = groupChanges(diff, files);
    expect(groups).toHaveLength(Object.keys(summaries).length + 1);
    for (const [path, summary] of Object.entries(summaries)) {
      expect(groups.find((group) => group.path === path)).toEqual({
        path, summary, lines: [{ id: expect.any(Number), hunk: null, text: `File-level change: ${summary}; line diff omitted.` }],
      });
    }
    expect(groups.find(({ path }) => path === "app/source.ts")?.lines.map(({ text }) => text))
      .toEqual(["-export const version = 1;", "+export const version = 2;"]);
    const source = groups.find(({ path }) => path === "app/source.ts")!;
    const [{ hunk }] = source.lines;
    expect(source.hunks?.get(hunk!)).toEqual([
      { text: " const edition = 'stable';" },
      ...source.lines.map(({ id, text }) => ({ id, text })),
    ]);
    expect(JSON.stringify(groups)).not.toContain("OMITTED_");
  } finally {
    rmSync(cwd, { recursive: true, force: true });
  }
});

it("grounds contiguous source excerpts in a real renamed-file patch without accepting uncited lines", () => {
  const cwd = mkdtempSync(join(tmpdir(), "boomtick-review-evidence-"));
  const git = (...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8" });
  const context = Array.from({ length: 24 }, (_, i) => `# context ${i}`).join("\n");
  const original = "original file.py";
  const path = "renamed file.py";
  try {
    git("init", "--quiet");
    writeFileSync(join(cwd, original), `def read():\n    if old():\n        return None\n${context}\n    return old()\n`);
    git("add", original);
    git("-c", "user.name=Integration Test", "-c", "user.email=test@example.invalid", "commit", "--quiet", "-m", "before");
    git("mv", original, path);
    writeFileSync(join(cwd, path), `def read():\n    if invalid():\n        return "unavailable"\n${context}\n    return current()\n`);
    git("add", path);
    const groups = groupChanges(git("diff", "--cached", "--no-ext-diff", "HEAD"), [path]);
    const first = groups[0].lines.find(({ text }) => text.includes("if invalid()"))!;
    const last = groups[0].lines.find(({ text }) => text.includes("return current()"))!;
    const observed = (excerpt: string, changeId = first.id, file = path) => ({
      path: file, changeId, excerpt, assessment: "Check handling of invalid input.", severity: "warning" as const,
    });
    const evidence = groundObservations(groups, [
      observed('if invalid():\n        return "unavailable"'),
      observed('+    if invalid():\n+        return "unavailable"'),
      observed('if invalid():\n    return current()'),
      observed("if invalid():", first.id, original),
      observed('if invalid():\n        return "invented"'),
      observed("return current()", last.id),
      { ...observed("missing comment"), severity: "note" },
    ]);
    expect(first.hunk).not.toEqual(last.hunk);
    expect(evidence.droppedFindings).toBe(3);
    expect(evidence.droppedObservations).toBe(4);
    expect(evidence.grounded.map(({ changeId, hunk, excerpt }) => ({ changeId, hunk, excerpt }))).toEqual([
      { changeId: first.id, hunk: first.hunk, excerpt: '+    if invalid():\n+        return "unavailable"' },
      { changeId: first.id, hunk: first.hunk, excerpt: '+    if invalid():\n+        return "unavailable"' },
      { changeId: last.id, hunk: last.hunk, excerpt: "+    return current()" },
    ]);
  } finally {
    rmSync(cwd, { recursive: true, force: true });
  }
});

it("returns Approved when every grounded finding is non-actionable", async () => {
  const cwd = mkdtempSync(join(tmpdir(), "boomtick-review-receipt-"));
  const socket = join(cwd, "twt.sock");
  const cachePath = join(cwd, "review-cache.json");
  const traceId = "ee30872b-7308-42c4-a48f-d4867eb24859";
  const requests: (string | undefined)[] = [];
  const requestedModels: string[] = [];
  const server = createServer((req, res) => {
    requests.push(req.url);
    const chunks: Buffer[] = [];
    req.on("data", (chunk: Buffer) => chunks.push(chunk));
    req.on("end", () => {
      if (chunks.length) {
        const parsed = JSON.parse(Buffer.concat(chunks).toString("utf8")) as { model?: string };
        if (parsed.model) requestedModels.push(parsed.model);
      }
      res.setHeader("content-type", "application/json");
      switch (req.url) {
        case "/v1/models":
          res.end(JSON.stringify({ features: ["request_cost_ceiling", "coding_cost_quote"], data: [{ id: "fixture-model", chat: true, tools: true, json_schema: true }] }));
          break;
        case "/v1/chat/completions/quote":
          res.end(JSON.stringify({ fits: true, cost_upper_bound_usd: 0.01 }));
          break;
        case "/v1/chat/completions":
          res.setHeader("x-trace-id", traceId);
          res.setHeader("x-provider-used", "fixture");
          res.setHeader("x-cost-usd", "0.001");
          res.end(JSON.stringify({
            model: "fixture-model",
            choices: [{ finish_reason: "stop", message: { content: JSON.stringify({
              observations: [{
                path: "example.ts", changeId: 2, excerpt: "+export const version = 3;",
                assessment: "The version is out of range.", severity: "error",
              }],
            }) } }],
          }));
          break;
        default:
          res.writeHead(404).end();
      }
    });
  });
  server.listen(socket);
  try {
    await once(server, "listening");
    vi.stubEnv("BOOMTICK_REVIEW_CACHE_PATH", cachePath);
    vi.stubEnv("TWT_UDS", socket);
    vi.stubEnv("TWT_BASE_URL", "http://localhost/v1");
    const review = await reviewPatch({
      diff: "diff --git a/example.ts b/example.ts\n--- a/example.ts\n+++ b/example.ts\n@@ -1 +1 @@\n-export const version = 1;\n+export const version = 2;\n",
      files: ["example.ts"], sessionId: "evidence-rejection", maxCostUsd: 0.05,
    });
    expect(requests).toEqual(["/v1/models", "/v1/chat/completions/quote", "/v1/chat/completions"]);
    expect(requestedModels).toEqual(["route:coding", "route:coding"]);
    expect(review).toMatchObject({
      recommendation: "Approved", findings: [], observations: [], droppedFindings: 1,
      receipts: [{ traceId, quotedCostUsd: 0.01, costUsd: 0.001, droppedFindings: 1 }],
    });
  } finally {
    vi.unstubAllEnvs();
    await new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
    rmSync(cwd, { recursive: true, force: true });
  }
});

it("quotes report a plan and costs with no approval verdict, first or cached (#1641)", async () => {
  const cwd = mkdtempSync(join(tmpdir(), "boomtick-review-quote-"));
  const socket = join(cwd, "twt.sock");
  const cachePath = join(cwd, "review-cache.json");
  const requests: (string | undefined)[] = [];
  const server = createServer((req, res) => {
    requests.push(req.url);
    req.resume();
    res.setHeader("content-type", "application/json");
    switch (req.url) {
      case "/v1/models":
        res.end(JSON.stringify({ features: ["request_cost_ceiling", "coding_cost_quote"], data: [{ id: "fixture-model", chat: true, tools: true, json_schema: true }] }));
        break;
      case "/v1/chat/completions/quote":
        res.end(JSON.stringify({ fits: true, cost_upper_bound_usd: 0.01 }));
        break;
      default:
        res.writeHead(404).end();
    }
  });
  server.listen(socket);
  try {
    await once(server, "listening");
    vi.stubEnv("BOOMTICK_REVIEW_CACHE_PATH", cachePath);
    vi.stubEnv("TWT_UDS", socket);
    vi.stubEnv("TWT_BASE_URL", "http://localhost/v1");
    const input = {
      diff: "diff --git a/example.ts b/example.ts\n--- a/example.ts\n+++ b/example.ts\n@@ -1 +1 @@\n-export const version = 1;\n+export const version = 2;\n",
      files: ["example.ts"], sessionId: "quote-only", maxCostUsd: 0.05, quoteOnly: true,
    };
    const quote = await reviewPatch(input);
    expect(requests).toEqual(["/v1/models", "/v1/chat/completions/quote"]);
    expect(quote).toMatchObject({ recommendation: null, modelUsed: false, quotedTotalUsd: 0.01, receipts: [] });
    expect(quote.chunks).toEqual([{ files: ["example.ts"], quotedCostUsd: 0.01 }]);

    const cached = await reviewPatch(input);
    expect(requests).toHaveLength(2);
    expect(cached.recommendation).toBeNull();

    // A pre-#1641 cache entry with a fake approval must not revive it.
    const legacyPath = join(cwd, "legacy-cache.json");
    const legacy = JSON.parse(readFileSync(cachePath, "utf8")) as Record<string, { recommendation: string }>;
    for (const entry of Object.values(legacy)) entry.recommendation = "Approved";
    writeFileSync(legacyPath, JSON.stringify(legacy));
    vi.stubEnv("BOOMTICK_REVIEW_CACHE_PATH", legacyPath);
    const revived = await reviewPatch(input);
    expect(requests).toHaveLength(2);
    expect(revived.recommendation).toBeNull();
  } finally {
    vi.unstubAllEnvs();
    await new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
    rmSync(cwd, { recursive: true, force: true });
  }
});

it("reuses the cached review for an identical diff instead of dispatching again", async () => {
  const cwd = mkdtempSync(join(tmpdir(), "boomtick-review-cache-"));
  const socket = join(cwd, "twt.sock");
  const traceId = "8fb5d8e8-93c8-4d88-9a68-6a99b8d1b5ee";
  const requests: (string | undefined)[] = [];
  const cachePath = join(cwd, "review-cache.json");
  const server = createServer((req, res) => {
    requests.push(req.url);
    req.resume();
    res.setHeader("content-type", "application/json");
    switch (req.url) {
      case "/v1/models":
        res.end(JSON.stringify({ features: ["request_cost_ceiling", "coding_cost_quote"], data: [{ id: "fixture-model", chat: true, tools: true, json_schema: true }] }));
        break;
      case "/v1/chat/completions/quote":
        res.end(JSON.stringify({ fits: true, cost_upper_bound_usd: 0.01 }));
        break;
      case "/v1/chat/completions":
        res.setHeader("x-trace-id", traceId);
        res.setHeader("x-provider-used", "fixture");
        res.setHeader("x-cost-usd", "0.001");
        res.end(JSON.stringify({
          model: "fixture-model",
          choices: [{ finish_reason: "stop", message: { content: JSON.stringify({
            observations: [],
          }) } }],
        }));
        break;
      default:
        res.writeHead(404).end();
    }
  });
  server.listen(socket);
  try {
    await once(server, "listening");
    vi.stubEnv("BOOMTICK_REVIEW_CACHE_PATH", cachePath);
    vi.stubEnv("TWT_UDS", socket);
    vi.stubEnv("TWT_BASE_URL", "http://localhost/v1");
    const first = await reviewPatch({
      diff: "diff --git a/example.ts b/example.ts\n--- a/example.ts\n+++ b/example.ts\n@@ -1 +1 @@\n-export const version = 1;\n+export const version = 2;\n",
      files: ["example.ts"], sessionId: "cache-hit-1", maxCostUsd: 0.05,
    });
    expect(first).toMatchObject({ recommendation: "Approved", reviewComment: "", observations: [] });
    expect(requests).toEqual(["/v1/models", "/v1/chat/completions/quote", "/v1/chat/completions"]);
    const second = await reviewPatch({
      diff: "diff --git a/example.ts b/example.ts\n--- a/example.ts\n+++ b/example.ts\n@@ -1 +1 @@\n-export const version = 1;\n+export const version = 2;\n",
      files: ["example.ts"], sessionId: "cache-hit-2", maxCostUsd: 0.05,
    });
    expect(second).toEqual(first);
    expect(requests).toEqual(["/v1/models", "/v1/chat/completions/quote", "/v1/chat/completions"]);
  } finally {
    vi.unstubAllEnvs();
    await new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
    rmSync(cwd, { recursive: true, force: true });
  }
});
