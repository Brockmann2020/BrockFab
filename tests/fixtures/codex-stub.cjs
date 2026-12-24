// Offline app-server peer for the container protocol test.
const {createInterface} = require("node:readline");
let role;
const send = message => console.log(JSON.stringify(message));
createInterface({input: process.stdin}).on("line", line => {
  const {id, method, params} = JSON.parse(line);
  if (method === "initialized") return;
  const reply = result => send({id, result});
  switch (method) {
    case "initialize":
      return reply({});
    case "account/read":
      return reply({account: {type: "chatgpt", planType: "plus"}});
    case "model/list":
      return reply({data: [{model: "gpt-6.2-sol", displayName: "Test Sol",
        supportedReasoningEfforts: [{reasoningEffort: "high"}]}]});
    case "thread/start":
      role = params.developerInstructions.includes("# Investigative Agent") ? "investigative" : "architecture";
      if (params.serviceTier !== "default" || !params.ephemeral || params.sandbox !== "read-only" ||
          !(role === "investigative" || params.developerInstructions.includes("# Architecture Agent"))) process.exit(1);
      return reply({thread: {id: "local"}, modelProvider: "openai", model: params.model,
        serviceTier: process.env.MISMATCH === "speed" ? "priority" : null,
        reasoningEffort: process.env.MISMATCH === "effort" ? "low" : params.config.model_reasoning_effort});
    case "turn/start": {
      const context = JSON.parse(params.input[0].text);
      if (params.serviceTierForTurn !== "default" || params.effort !== "high" || !context.rules || !context.sources["docs/spike.md"] ||
          !(params.outputSchema.properties.markdown || params.outputSchema.properties.edits)) process.exit(1);
      reply({turn: {id: "test"}});
      if (context.repo === "owner/project" && ((context.paths.length && context.paths[0] !== "docs/new.md") ||
          context.sources["docs/spike.md"] !== "text" || context.rules["AGENTS.md"] !== "text")) {
        process.exit(1);
      }
      const fields = params.outputSchema.properties.summary.required;
      if (fields.includes("observations") !== (role === "investigative")) process.exit(1);
      const result = {
        status: "ok", question: "",
        summary: Object.fromEntries(fields.map(key => [key, "Offline " + key])),
        markdown: "Status: Draft\n[Constraints](../constraints.md)\n[Spike](../spike.md)\n"
      };
      if (params.outputSchema.properties.edits) {
        result.edits = [{path: "docs/new.md", old: "", new: result.markdown},
                        {path: "docs/spike.md", old: "text", new: "text with a link"}];
        if (!context.paths.length) result.edits = [];
        delete result.markdown;
      }
      send({method: "item/completed", params: {item: {type: "agentMessage", text: JSON.stringify(result)}}});
      return send({method: "turn/completed", params: {turn: {id: "test", status: "completed"}}});
    }
    default:
      process.exit(1);
  }
});
