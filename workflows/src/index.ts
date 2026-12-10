import { WorkflowRegistry } from "./registry.js";
import { createEchoWorkflow } from "./workflows/echo.js";
import { createFactoryWorkflows } from "./workflows/factory.js";
import { createStructuredExtractWorkflow } from "./workflows/structured_extract.js";

export function createDefaultRegistry(): WorkflowRegistry {
  const registry = new WorkflowRegistry();
  registry.register(createEchoWorkflow());
  registry.register(createStructuredExtractWorkflow());
  for (const workflow of createFactoryWorkflows()) registry.register(workflow);
  return registry;
}

export { WorkflowRegistry, WorkflowDefinition, invokeWorkflow, validateWorkflowInput } from "./registry.js";
export { runWorkflowGateway, RunWorkflowReceipt } from "./gateway.js";
export { WorkflowError, WorkflowValidationError } from "./errors.js";
export { WorkflowState, WorkflowStateType } from "./state.js";
export { createStdioMcpClient, McpToolClient } from "./mcpClient.js";
export { reviewPatch } from "./workflows/pr_review.js";
