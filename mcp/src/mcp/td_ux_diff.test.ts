import { mkdtemp, readFile, rm } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { expect, it } from "vitest";
import { TdUxDiffResponseSchema } from "../tools/contract.js";

it.skipIf(process.env.BOOMTICK_LIVE_UX_DIFF !== "1")("reports clean and regressed built routes over MCP stdio with real td and Chromium", async () => {
  const outputDir = await mkdtemp(join(tmpdir(), "td-ux-diff-mcp-"));
  const http = createServer((req, res) => {
    if (!req.url || !/^\/(base|head|regression)\/demo$/.test(req.url)) {
      res.writeHead(404).end();
      return;
    }
    const title = req.url.startsWith("/regression/") ? "Regressed demo" : "Demo";
    res.writeHead(200, { "Content-Type": "text/html" });
    res.end(`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>${title}</title><main><h1>${title}</h1></main>`);
  });
  const client = new Client({ name: "td-ux-diff-integration", version: "1" });
  try {
    await new Promise<void>((listen) => http.listen(0, "127.0.0.1", listen));
    const address = http.address();
    if (!address || typeof address === "string") throw new Error("No HTTP fixture port");
    const origin = `http://127.0.0.1:${address.port}`;
    const env = Object.fromEntries(Object.entries(process.env).flatMap(([key, value]) =>
      value === undefined ? [] : [[key, value]]
    ));
    const transport = new StdioClientTransport({
      command: process.execPath,
      args: ["--import", "tsx", fileURLToPath(new URL("../index.ts", import.meta.url))],
      env: {
        ...env,
        BOOMTICK_REPO_PATH: fileURLToPath(new URL("../../..", import.meta.url)),
        MCP_TRANSPORT: "stdio",
      },
      stderr: "inherit",
    });
    await client.connect(transport);
    const { tools } = await client.listTools();
    const entry = tools.find(({ name }) => name === "td_ux_diff");
    expect(entry).toBeDefined();
    expect(entry?.inputSchema.required).toEqual(["base", "head", "routes"]);
    expect(JSON.stringify([entry?.inputSchema, entry?.outputSchema])).not.toMatch(/"\$(defs|ref)"/);

    for (const [head, status, exitCode] of [["head", "success", 0], ["regression", "error", 1]] as const) {
      const result = await client.callTool({
        name: "td_ux_diff",
        arguments: { base: `${origin}/base`, head: `${origin}/${head}`, routes: "/demo", viewports: "1440x900,390x844", outputDir },
      }, undefined, { timeout: 60_000 });
      const report = TdUxDiffResponseSchema.parse(result.structuredContent);
      const json = JSON.parse(await readFile(report.jsonPath, "utf8"));
      expect(Boolean(result.isError), JSON.stringify(json)).toBe(exitCode !== 0);
      expect(report).toMatchObject({ status, exitCode });
      expect(json.status).toBe(status);
      expect(json.pairs).toHaveLength(2);
      for (const pair of json.pairs) {
        expect(pair.regressions).toHaveLength(exitCode === 0 ? 0 : 2);
      }
      expect(await readFile(report.markdownPath, "utf8")).toContain("/demo");
      expect(report.screenshotPaths).toHaveLength(6);
      for (const screenshot of report.screenshotPaths) {
        const png = await readFile(screenshot);
        expect(png.subarray(0, 8).toString("hex")).toBe("89504e470d0a1a0a");
      }
    }
    for (const [base, head] of [[`${origin}/missing`, `${origin}/head`], [`${origin}/base`, "http://127.0.0.1:0"]]) {
      const result = await client.callTool({
        name: "td_ux_diff",
        arguments: { base, head, routes: "/demo", viewports: "390x844", outputDir },
      }, undefined, { timeout: 60_000 });
      expect(result.isError).toBe(true);
      expect(TdUxDiffResponseSchema.parse(result.structuredContent)).toMatchObject({ status: "error", exitCode: 1 });
    }
  } finally {
    await client.close();
    http.close();
    await rm(outputDir, { recursive: true, force: true });
  }
}, 140_000);
