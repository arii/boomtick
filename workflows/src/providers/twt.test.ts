import { expect, it } from "vitest";
import { pickModel } from "./twt.js";

it("keeps live catalog rows without context_length eligible", () => {
  const model = pickModel([
    {
      id: "google/gemini-4-neon",
      chat: true,
      tools: true,
      json_schema: true,
    },
  ], {
    messages: [{ role: "user", content: "hello" }],
    max_tokens: 1,
  }, true);

  expect(model).toBe("google/gemini-4-neon");
});
