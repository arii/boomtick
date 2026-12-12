import { initializeConfig } from "../config.js";
import { flatTools } from "../mcp/flat-tools.js";

async function runEvals() {
  initializeConfig();
  const context = await flatTools.read_repo_context.invoke({});
  console.log(JSON.stringify({ status: context.status, root: context.root }, null, 2));
}

runEvals().catch((error: unknown) => {
  console.error("Evaluation failed:", error);
  process.exitCode = 1;
});
