export class WorkflowError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "WorkflowError";
  }
}

export class WorkflowValidationError extends WorkflowError {
  constructor(message: string) {
    super(message);
    this.name = "WorkflowValidationError";
  }
}

export type ProviderTier = "local" | "twt";

export interface AttemptRecord {
  readonly name: string;
  readonly tier: ProviderTier;
  readonly model: string;
  readonly outcome: "ok" | "failed";
  readonly error?: string;
}
