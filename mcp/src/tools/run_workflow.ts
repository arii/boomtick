import { RunWorkflowInput, RunWorkflowResponse } from "./contract.js";

// The workflows package owns the registry and the gateway; this handler is a
// thin MCP shim and initializes the registry lazily.
type GatewayModule = typeof import("@arii/boomtick-workflows");
let gatewayPromise: Promise<{ runWorkflowGateway: GatewayModule["runWorkflowGateway"]; registry: InstanceType<GatewayModule["WorkflowRegistry"]> }> | undefined;

async function getGateway() {
  if (!gatewayPromise) {
    gatewayPromise = import("@arii/boomtick-workflows").then((module) => ({
      runWorkflowGateway: module.runWorkflowGateway,
      registry: module.createDefaultRegistry(),
    }));
  }
  return gatewayPromise;
}

/** Registry descriptor for the boomtick://workflows/registry resource. */
export async function describeWorkflowRegistry(): Promise<unknown> {
  const { registry } = await getGateway();
  return registry.describe();
}

export async function runWorkflowHandler({
  workflow, message, repeat, text, sessionId, maxCostUsd, parameters,
}: RunWorkflowInput): Promise<RunWorkflowResponse> {
  const { runWorkflowGateway, registry } = await getGateway();
  try {
    if (workflow === "echo" && (text != null || sessionId != null || maxCostUsd != null)) {
      throw new Error("Use message and optional repeat for echo; text is for structured_extract, along with sessionId and maxCostUsd.");
    }
    if (workflow === "structured_extract" && (message != null || repeat != null)) {
      throw new Error("Use text, sessionId and maxCostUsd for structured_extract; message and repeat are for echo.");
    }
    const flat = Object.fromEntries(Object.entries({ message, repeat, text, sessionId, maxCostUsd })
      .filter(([, value]) => value != null));
    if (parameters != null && Object.keys(flat).length) {
      throw new Error("Pass workflow arguments in parameters or as flat fields, not both.");
    }
    const receipt = await runWorkflowGateway({ workflow, input: parameters ?? flat }, { registry });
    return {
      message: null,
      code: null,
      status: receipt.status,
      workflow: receipt.workflow ?? null,
      result: receipt.result ?? null,
      steps: receipt.steps.map((step) => ({
        name: step.name,
        status: step.outcome,
        tier: step.tier,
        model: step.model,
        error: step.error ?? null,
      })),
      tier: receipt.tier ?? null,
      model: receipt.model ?? null,
      error: receipt.error ?? null,
    };
  } catch (error) {
    // Validation errors are deterministic rejections: report them as a
    // receipt, not an exception, so agents get actionable text back.
    return {
      message: null,
      code: null,
      status: "error",
      workflow,
      result: null,
      steps: [],
      tier: null,
      model: null,
      error: error instanceof Error ? error.message : String(error),
    };
  }
}
