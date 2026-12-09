#!/usr/bin/env node
import { text } from "node:stream/consumers";
import { BoomtickMCPServer } from "./mcp/server.js";
import { initializeConfig } from "./config.js";
import { RunWorkflowInputSchema } from "./tools/contract.js";
import { runWorkflowHandler } from "./tools/run_workflow.js";

async function main() {
  if (process.argv[2] === "--extract") {
    const input = RunWorkflowInputSchema.parse({
      ...JSON.parse(await text(process.stdin)),
      workflow: "structured_extract",
    });
    const receipt = await runWorkflowHandler(input);
    console.log(JSON.stringify(receipt));
    if (receipt.status !== "success") process.exitCode = 1;
    return;
  }

  if (process.argv[2] === "--review") {
    try {
      const { reviewPatch } = await import("@arii/boomtick-workflows");
      const result = await reviewPatch(JSON.parse(await text(process.stdin)));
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
