#!/usr/bin/env node
import { text } from "node:stream/consumers";
import { BoomtickMCPServer } from "./mcp/server.js";
import { initializeConfig } from "./config.js";
import { RunWorkflowInputSchema } from "./tools/contract.js";
import { runWorkflowHandler } from "./tools/run_workflow.js";

async function main() {
  const [flag, ...extra] = process.argv.slice(2);
  if (extra.length || (flag !== undefined && !["--extract", "--workflow", "--review", "--quote-review"].includes(flag))) {
    throw new Error(`Unsupported boomtick-mcp arguments: ${process.argv.slice(2).join(" ")}`);
  }
  if (flag === "--extract" || flag === "--workflow") {
    const raw = JSON.parse(await text(process.stdin));
    const input = RunWorkflowInputSchema.parse(flag === "--extract" ? { ...raw, workflow: "structured_extract" } : raw);
    const receipt = await runWorkflowHandler(input);
    console.log(JSON.stringify(receipt));
    if (receipt.status !== "success") process.exitCode = 1;
    return;
  }

  if (flag === "--review" || flag === "--quote-review") {
    try {
      const { reviewPatch } = await import("@arii/boomtick-workflows");
      const input: unknown = JSON.parse(await text(process.stdin));
      const result = await reviewPatch(
        flag === "--quote-review" && input && typeof input === "object"
          ? { ...input, quoteOnly: true }
          : input,
      );
      console.log(JSON.stringify({ status: "success", result }));
    } catch (error) {
      console.log(JSON.stringify({
        status: "error",
        error: error instanceof Error ? error.message : String(error),
      }));
      process.exitCode = 1;
    }
    return;
  }

  initializeConfig();
  await new BoomtickMCPServer().run();
}

main().catch((error: unknown) => {
  console.error("Fatal error running boomtick-mcp:", error);
  process.exitCode = 1;
});
