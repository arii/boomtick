import { describe, expect, it } from "vitest";
import { runWorkflowGateway, GatewayDeps } from "./gateway.js";
import { WorkflowRegistry } from "./registry.js";
import { createEchoWorkflow } from "./workflows/echo.js";
import { createStructuredExtractWorkflow } from "./workflows/structured_extract.js";
import { WorkflowValidationError } from "./errors.js";

function registryWithExtract(): WorkflowRegistry {
  const registry = new WorkflowRegistry();
  registry.register(createEchoWorkflow());
  registry.register(createStructuredExtractWorkflow());
  return registry;
}

describe("run_workflow gateway: request validation", () => {
  const deps: GatewayDeps = { registry: registryWithExtract() };

  it("rejects a non-object request", async () => {
    await expect(runWorkflowGateway("echo", deps)).rejects.toThrow(WorkflowValidationError);
    await expect(runWorkflowGateway(null, deps)).rejects.toThrow(/Malformed run_workflow request/);
  });

  it("rejects a missing workflow id", async () => {
    await expect(runWorkflowGateway({ input: {} }, deps)).rejects.toThrow(
      /Malformed run_workflow request — workflow: Invalid input: expected string/,
    );
  });

  it("rejects unknown workflow ids deterministically, naming the registry", async () => {
    await expect(runWorkflowGateway({ workflow: "totally_unknown" }, deps)).rejects.toThrow(
      /Unknown workflow: "totally_unknown". Registered workflows: echo, structured_extract/,
    );
  });

  it("rejects input that fails the per-workflow schema", async () => {
    await expect(runWorkflowGateway({ workflow: "echo", input: { repeat: 2 } }, deps)).rejects.toThrow(
      /Input rejected for workflow "echo" — message:/,
    );
  });
});

describe("run_workflow gateway: end-to-end over the stub path", () => {
  const deps: GatewayDeps = { registry: registryWithExtract() };

  it("runs the echo workflow to completion with a tiered receipt", async () => {
    const receipt = await runWorkflowGateway(
      { workflow: "echo", input: { message: "hello world", repeat: 3 } },
      deps,
    );
    expect(receipt.status).toBe("success");
    expect(receipt.workflow).toBe("echo");
    expect(receipt.result).toEqual({ echoed: "hello world", repeat: 3 });
    expect(receipt.steps).toEqual([
      { name: "echo", tier: "local", model: "deterministic", outcome: "ok" },
    ]);
  });

  it("treats omitted input as an empty object (echo still requires its field)", async () => {
    await expect(runWorkflowGateway({ workflow: "echo" }, deps)).rejects.toThrow(/message:/);
  });
});
