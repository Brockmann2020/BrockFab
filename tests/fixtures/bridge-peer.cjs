// Trusted offline peer. All authentication and network assertions are synthetic.
const fs = require("node:fs");
const assert = require("node:assert/strict");
const {createInterface} = require("node:readline");
const args = process.argv.slice(2);
for (const name of ["apps", "hooks", "plugins", "remote_plugin", "unified_exec",
  "shell_tool", "multi_agent", "multi_agent_v2", "code_mode", "code_mode_host"]) {
  assert.equal(args[args.indexOf(name) - 1], "--disable");
}
assert.ok(args.includes('forced_login_method="chatgpt"'));
assert.ok(args.includes("mcp_servers={}"));
for (const name of ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]) {
  assert.equal(process.env[name], "http://127.0.0.1:19090");
}
for (const name of ["NO_PROXY", "no_proxy", "OPENAI_API_KEY", "GH_TOKEN"]) {
  assert.equal(process.env[name], undefined);
}
assert.deepEqual(fs.readdirSync(process.env.CODEX_HOME), ["auth.json"]);
assert.equal(fs.readlinkSync(process.env.CODEX_HOME + "/auth.json"), "/home/node/.codex/auth.json");
const mode = fs.readFileSync("/input/mode", "utf8");
let n = 0;
const send = message => console.log(JSON.stringify(message));
createInterface({input: process.stdin}).on("line", line => {
  const {id, method, params} = JSON.parse(line);
  const reply = result => send({id, result});
  switch (method) {
    case "initialize":
      return reply({});
    case "initialized":
      return;
    case "account/read":
      return reply({account: {type: mode === "api" ? "apiKey" : "chatgpt", planType: "plus"}});
    case "model/list":
      return reply({data: [{model: "gpt-6.2-sol", displayName: "Test Sol",
        supportedReasoningEfforts: [{reasoningEffort: "high"}]}]});
    case "thread/start":
      assert.ok(params.ephemeral && params.developerInstructions.includes("# Coding Agent"));
      assert.equal(params.approvalPolicy, "never");
      assert.equal(params.sandbox, "read-only");
      assert.equal(params.serviceTier, "default");
      return reply({thread: {id: "local"}, modelProvider: "openai", model: params.model,
        approvalPolicy: "never", sandbox: {type: "readOnly"},
        serviceTier: mode === "speed" ? "priority" : null,
        reasoningEffort: mode === "effort" ? "low" : params.config.model_reasoning_effort});
    case "mcpServerStatus/list":
      return reply({data: mode === "mcp" ? [{name: "untrusted"}] : []});
    case "turn/start": {
      assert.equal(params.effort, "high");
      assert.equal(params.threadId, "local");
      assert.equal(params.serviceTierForTurn, "default");
      const data = JSON.parse(params.input[0].text);
      if (!n) {
        assert.equal(data.rules["AGENTS.md"], "offline");
        assert.deepEqual(data.files, ["example.py"]);
        assert.deepEqual(data.checks, ["exit 7"]);
        assert.ok(!params.input[0].text.includes("DO_NOT_FORWARD"));
      } else {
        assert.deepEqual(data, {exit_code: 3, stdout: "mock", stderr: ""});
      }
      const turnId = String(++n);
      reply({turn: {id: turnId}});
      const fields = params.outputSchema.properties.summary.required;
      assert.ok(fields.includes("failed_checks"));
      const result = {
        status: n === 1 ? "command" : "ok", question: "",
        script: n === 1 ? "exit 3" : "",
        summary: Object.fromEntries(fields.map(k => [k, n === 1 ? "" : k]))
      };
      if (mode === "extra") result.sandbox = "other";
      if (mode === "oversized") result.script = "x".repeat(70000);
      if (mode === "question") Object.assign(result, {status:"needs_input",script:"",question:"Missing tool?"});
      send({method:"item/completed",params:{threadId:"local",turnId,
        item:{type: mode === "tool" ? "commandExecution" : "agentMessage",text: JSON.stringify(result)}}});
      return send({method:"turn/completed",params:{threadId:"local",turn:{id:turnId,status:"completed"}}});
    }
    default:
      process.exit(1);
  }
});
