// Offline Messages API for the real pinned CLI. All replies and logins are synthetic.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const https = require("node:https");
const mode = fs.readFileSync("/input/mode", "utf8");
let turns = 0;

function answer({properties}, prompt) {
  const fields = Object.fromEntries(properties.summary.required.map(k => [k, k]));
  // Optional report fields may stay empty.
  if ("open_questions" in fields) fields.open_questions = "";
  const result = {status: "ok", question: "", summary: fields};
  if (mode === "question") Object.assign(result, {status: "needs_input", question: "Missing tool?"});
  if (properties.script) {
    result.script = "";
    if (mode !== "question" && turns === 1) {
      assert.ok(prompt.includes("example.py") && prompt.includes("exit 7") && !prompt.includes("DO_NOT_FORWARD"));
      const empty = Object.fromEntries(Object.keys(fields).map(k => [k, ""]));
      return {...result, status: "command", script: "exit 3", summary: empty};
    }
    if (turns === 2) assert.ok(prompt.includes("mock") && !prompt.includes("DO_NOT_FORWARD"));
  } else {
    result.markdown = mode === "question" ? "" : "# ADR 0001\n\nStatus: Draft\n\n" +
      "[Constraints](../constraints.md) and [spike](../spike.md).\n";
  }
  return result;
}

const api = http.createServer((request, response) => {
  let body = "";
  request.on("data", data => body += data);
  request.on("end", () => {
    if (!request.url.startsWith("/v1/messages?")) return response.writeHead(404).end();
    const {model, messages, tools, output_config: output, speed} = JSON.parse(body);
    assert.equal(request.headers.authorization, "Bearer synthetic-access");
    assert.equal(request.headers["x-api-key"], undefined);
    assert.equal(model, "claude-opus-5-5");
    assert.equal(output.effort, "high");
    assert.equal(speed, undefined);
    assert.ok(tools.every(t => ["StructuredOutput", "DeferredToolPlaceholder"].includes(t.name)));
    if (["429", "401"].includes(mode)) {
      const type = mode === "429" ? "rate_limit_error" : "authentication_error";
      response.writeHead(Number(mode), {"content-type": "application/json", "x-should-retry": "false"});
      return response.end(JSON.stringify({type: "error", error: {type, message: "synthetic"}}));
    }
    turns++;
    const headers = {"content-type": "text/event-stream"};
    if (mode === "overage") Object.assign(headers, {
      "anthropic-ratelimit-unified-status": "rejected",
      "anthropic-ratelimit-unified-overage-status": "allowed",
      "anthropic-ratelimit-unified-representative-claim": "five_hour",
      "anthropic-ratelimit-unified-reset": String(Math.floor(Date.now() / 1000) + 3600)
    });
    response.writeHead(200, headers);
    const send = (type, data) => response.write(`event: ${type}\ndata: ${JSON.stringify({type, ...data})}\n\n`);
    const input = answer(tools.find(t => t.name === "StructuredOutput").input_schema,
      JSON.stringify(messages));
    send("message_start", {message: {id: "msg_" + turns, type: "message", role: "assistant",
      model: mode === "model" ? "claude-other" : model, content: [], stop_reason: null,
      stop_sequence: null, usage: {input_tokens: 1, output_tokens: 1,
        speed: mode === "speed" ? "fast" : "standard"}}});
    send("content_block_start", {index: 0, content_block: {type: "tool_use", id: "toolu_" + turns,
      name: mode === "tool" ? "Bash" : "StructuredOutput", input: {}}});
    send("content_block_delta", {index: 0, delta: {type: "input_json_delta",
      partial_json: JSON.stringify(input)}});
    send("content_block_stop", {index: 0});
    send("message_delta", {delta: {stop_reason: "tool_use", stop_sequence: null},
      usage: {output_tokens: 1}});
    send("message_stop", {});
    response.end();
  });
}).listen(8099, "127.0.0.1");

// Slow token endpoint behind a synthetic certificate. It rotates the refresh token.
if (fs.existsSync("/input/tls.key")) {
  const token = https.createServer({key: fs.readFileSync("/input/tls.key"),
    cert: fs.readFileSync("/input/tls.crt")}, (request, response) => {
    if (request.url !== "/v1/oauth/token") return response.writeHead(404).end();
    setTimeout(() => {
      response.writeHead(200, {"content-type": "application/json"});
      response.end(JSON.stringify({access_token: "synthetic-renewed", refresh_token: "synthetic-rotated",
        token_type: "Bearer", expires_in: 28800, scope: "user:inference user:profile"}));
    }, 6000);
  });
  api.on("connect", (request, socket) => {
    socket.on("error", () => {});
    if (request.url !== "platform.claude.com:443") return socket.end("HTTP/1.1 403 Forbidden\r\n\r\n");
    socket.write("HTTP/1.1 200 Connection Established\r\n\r\n");
    token.emit("connection", socket);
  });
}
