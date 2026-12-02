// A fake LLM that replays a fixed script of tool calls and answers, so the chat's tests need no key and no network.
// Shaped after the agentify-website skill's templates/tests/scripted_model.mjs (cognizant-ai-labs/agentic-web,
// Apache-2.0). A step is {tool, arguments} or {text}; a step may also be a function of the calls so far, so a script
// can use an id an earlier tool returned, as a real model would.
export class ScriptedModel {
  constructor(steps) {
    this.steps = steps;
    this.calls = [];
  }

  async chat(request) {
    this.calls.push({ tools: Array.from(request.tools || []), messages: Array.from(request.messages || []) });
    let step = this.steps[this.calls.length - 1];
    if (typeof step === "function") step = step(this);
    if (step === undefined) throw new Error(`ScriptedModel ran out of steps after ${this.steps.length} replies.`);
    if (step.tool) {
      return {
        content: "",
        toolCalls: [{ id: `call-${this.calls.length}`, type: "function",
          function: { name: step.tool, arguments: JSON.stringify(step.arguments || {}) } }],
      };
    }
    return { content: step.text, toolCalls: [] };
  }

  toolNames(index) {
    return this.calls[index].tools.map((t) => t.function.name);
  }

  // The tool results (parsed) the runtime sent back on call `index`, latest last.
  toolResults(index) {
    return this.calls[index].messages.filter((m) => m.role === "tool").map((m) => {
      try { return JSON.parse(m.content); } catch { return m.content; } // "Error from tool ...": plain text
    });
  }

  lastResult() {
    const r = this.toolResults(this.calls.length - 1);
    return r[r.length - 1];
  }
}
