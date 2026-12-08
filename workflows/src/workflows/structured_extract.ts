import { END, START, StateGraph } from "@langchain/langgraph";
import { z } from "zod";
import { callTwt, TWT_ROUTE, twtCostCeilingSchema, twtSessionIdSchema } from "../providers/twt.js";
import { WorkflowDefinition } from "../registry.js";
import { WorkflowState } from "../state.js";

const inputSchema = z.object({
  text: z.string().trim().min(1).describe("Text to summarize and tag."),
  sessionId: twtSessionIdSchema.describe("Caller-supplied TwT session ID."),
  maxCostUsd: twtCostCeilingSchema.describe("Maximum cost in USD for this TwT request."),
});

const outputSchema = z.object({
  summary: z.string().trim().min(1).describe("One-sentence summary of the text."),
  tags: z.array(z.string().trim().min(1)).describe("Zero to five topical tags."),
});

const tool = {
  name: "extract_summary",
  description: "Return a one-sentence summary and up to five topical tags.",
  parameters: z.toJSONSchema(outputSchema, { target: "draft-7" }),
};

export function createStructuredExtractWorkflow(): WorkflowDefinition {
  const graph = new StateGraph(WorkflowState)
    .addNode("extract", async (state) => {
      const tier = "twt" as const;
      try {
        const call = await callTwt(tool, inputSchema.parse(state.input), "Summarize and tag the supplied text.", { maxTokens: 256 });
        let output: z.infer<typeof outputSchema>;
        try {
          output = outputSchema.parse(JSON.parse(call.arguments));
        } catch {
          throw new Error("TwT extraction failed output validation (trace " + call.receipt.traceId + ").");
        }
        const model = call.receipt.model;
        return {
          result: { summary: output.summary, tags: output.tags.slice(0, 5), receipt: call.receipt },
          tier,
          model,
          steps: [{ name: "extract", tier, model, outcome: "ok" as const }],
        };
      } catch (failure) {
        const error = failure instanceof Error ? failure.message : String(failure);
        return {
          error,
          steps: [{ name: "extract", tier, model: TWT_ROUTE, outcome: "failed" as const, error }],
        };
      }
    })
    .addEdge(START, "extract")
    .addEdge("extract", END)
    .compile();

  return {
    id: "structured_extract",
    description: "Extract a summary and tags through a single capped TwT completion; return its spend receipt.",
    inputSchema,
    graph,
  };
}
