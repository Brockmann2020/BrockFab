import {codingContext, codingInstructions, codingResult, commandOutput, documentTask, emit,
  finishDocument, frames, MAX_COMMANDS} from "./task.mjs";
// Each container owns one temporary Codex app-server over stdio.
import {spawn} from "node:child_process";
import fs from "node:fs";
import path from "node:path";

const coding = process.argv[3] === "coding";
const check = !coding && process.argv[2] === "check";
const timeout = check ? 22 : Number(process.argv[2]);
if (!Number.isInteger(timeout) || timeout < 1 || timeout > 3600) process.exit(17);
const timer = setTimeout(() => process.exit(124), timeout * 1000);

const host = coding ? frames(process.stdin, 1024 * 1024) : null;
let server, lines, sequence = 0;

function startServer() {
  const args = [
    "app-server", "--disable", "shell_tool", "--disable", "multi_agent",
    "--disable", "fast_mode", "--disable", "ultrafast_mode",
    "--disable", "multi_agent_v2", "-c", 'web_search="disabled"',
  ];
  let env = process.env;
  if (coding) {
    // Fresh settings, no inherited skills/config, auth only in this trusted container.
    const home = fs.mkdtempSync("/tmp/coding-");
    const codexHome = path.join(home, ".codex");
    fs.mkdirSync(codexHome, {mode: 0o700});
    fs.symlinkSync("/home/node/.codex/auth.json", path.join(codexHome, "auth.json"));
    const proxy = "http://127.0.0.1:19090";
    env = {
      PATH: process.env.PATH, HOME: home, CODEX_HOME: codexHome,
      SSL_CERT_FILE: "/etc/ssl/certs/ca-certificates.crt",
      HTTPS_PROXY: proxy, HTTP_PROXY: proxy, https_proxy: proxy, http_proxy: proxy
    };
    for (const feature of ["apps", "code_mode", "code_mode_host", "plugins", "hooks",
      "remote_plugin", "skill_mcp_dependency_install", "unified_exec"]) {
      args.push("--disable", feature);
    }
    args.push("--strict-config", "--enable", "skip_host_skill_discovery",
      "-c", "mcp_servers={}", "-c", 'forced_login_method="chatgpt"');
  }
  server = spawn("codex", args, {env, stdio: ["pipe", "pipe", "ignore"]});
  lines = frames(server.stdout, 4 * 1024 * 1024);
}

function send(message) {
  server.stdin.write(JSON.stringify(message) + "\n");
}

async function receive() {
  const {done, value} = await lines.next();
  if (done) throw new Error("protocol");
  const message = JSON.parse(value);
  if (message.method === "model/rerouted") throw new Error("profile");
  if (message.method && message.id != null) throw new Error("tool");
  if (coding && ["item/started", "item/completed"].includes(message.method) &&
      !["agentMessage", "userMessage", "plan", "reasoning", "contextCompaction"].includes(
        message.params.item.type)) throw new Error("tool");
  return message;
}

async function request(method, params) {
  const id = ++sequence;
  send({method, id, params});
  while (true) {
    const message = await receive();
    if (message.id !== id) continue;
    if (message.error) throw new Error("protocol");
    return message.result;
  }
}

async function catalog() {
  await request("initialize", {clientInfo: {name: "ai_factory", title: "AI Factory", version: "1.0"}});
  send({method: "initialized", params: {}});
  const {account} = await request("account/read", {refreshToken: false});
  if (account?.type !== "chatgpt") throw new Error("login");
  if (account.planType !== "plus") throw new Error("plan");
  const models = [];
  let cursor = null;
  do {
    const page = await request("model/list", {cursor, includeHidden: false});
    for (const entry of page.data) {
      if (!entry.hidden && /sol|astra|6[.-][23]/i.test(entry.model + entry.displayName)) {
        models.push({model: entry.model, name: entry.displayName,
          efforts: entry.supportedReasoningEfforts.map(option => option.reasoningEffort)});
      }
    }
    cursor = page.nextCursor;
  } while (cursor);
  return models;
}

async function nextHost() {
  const {done, value} = await host.next();
  return done ? null : JSON.parse(value);
}

async function codingSession(models, first) {
  if (first.check === true) {
    emit({authentication: "chatgpt", models});
    first = await nextHost();
    if (!first) return;
  }
  const {ticket, schema} = first;
  const {model, effort, service_tier: serviceTier, provider} = ticket.profile;
  if (provider !== "codex" || serviceTier !== "default" ||
      !models.some(m => m.model === model && m.efforts.includes(effort))) throw new Error("profile");
  const session = await request("thread/start", {
    ephemeral: true, model, serviceTier, modelProvider: "openai", cwd: "/job",
    approvalPolicy: "never", sandbox: "read-only",
    config: {model_reasoning_effort: effort},
    developerInstructions: codingInstructions(ticket)
  });
  if (session.model !== model || session.reasoningEffort !== effort ||
      session.modelProvider !== "openai") throw new Error("profile");
  if (session.serviceTier !== null && session.serviceTier !== serviceTier) throw new Error("speed");
  if (session.approvalPolicy !== "never" || session.sandbox?.type !== "readOnly" ||
      session.sandbox.networkAccess || session.instructionSources?.length) throw new Error("tool");
  const threadId = session.thread.id;
  const mcp = await request("mcpServerStatus/list", {threadId, limit: 1});
  if (mcp.data.length || mcp.nextCursor) throw new Error("tool");
  const effective = {provider, model: session.model, effort: session.reasoningEffort,
    service_tier: serviceTier};
  let context = codingContext(first);
  const fields = schema.properties.summary.required;
  for (let n = 0; n <= MAX_COMMANDS; n++) {
    const {turn} = await request("turn/start", {
      threadId, model, effort, serviceTierForTurn: serviceTier,
      input: [{type: "text", text: JSON.stringify(context)}], outputSchema: schema
    });
    let text;
    while (true) {
      const {method, params} = await receive();
      if (method === "item/completed" && params.item.type === "agentMessage") {
        if (params.threadId !== threadId || params.turnId !== turn.id) throw new Error("protocol");
        text = params.item.text;
      }
      if (method === "turn/completed") {
        if (params.threadId !== threadId || params.turn.id !== turn.id) throw new Error("protocol");
        if (params.turn.status !== "completed") {
          throw new Error(/usageLimit|quota|rateLimit/i.test(JSON.stringify(params.turn.error)) ? "quota" : "turn");
        }
        break;
      }
    }
    const result = codingResult(JSON.parse(text), fields, n);
    emit({...result, effective});
    // After a final answer the host closes the session or returns the reasons for a correction.
    const reply = await nextHost();
    if (!reply && result.status !== "command") return;
    context = commandOutput(reply);
  }
}

async function run(models) {
  const task = documentTask();
  const {ticket, instructions, context, schema} = task;
  const {model, effort} = ticket.profile;
  const serviceTier = "default";
  if (ticket.profile.service_tier !== serviceTier) throw new Error("profile");
  if (!models.some(m => m.model === model && m.efforts.includes(effort))) {
    throw new Error("profile");
  }
  const session = await request("thread/start", {
    ephemeral: true, model, serviceTier, modelProvider: "openai", cwd: "/job",
    approvalPolicy: "never", sandbox: "read-only",
    config: {model_reasoning_effort: effort},
    developerInstructions: instructions
  });
  if (session.model !== model || session.reasoningEffort !== effort ||
      session.modelProvider !== "openai") throw new Error("profile");
  // Codex 0.179 normalizes the standard tier to null.
  if (session.serviceTier !== null && session.serviceTier !== serviceTier) throw new Error("speed");
  console.log("codex profile verified");
  const {turn} = await request("turn/start", {
    threadId: session.thread.id, model, effort, serviceTierForTurn: serviceTier,
    input: [{type: "text", text: JSON.stringify(context)}],
    outputSchema: schema
  });
  let text;
  while (true) {
    const {method, params} = await receive();
    if (method === "item/completed" && params.item.type === "agentMessage") {
      text = params.item.text;
    }
    if (method === "turn/completed" && params.turn.id === turn.id) {
      if (params.turn.status !== "completed") {
        const detail = JSON.stringify(params.turn.error);
        throw new Error(/usageLimit|quota|rateLimit/i.test(detail) ? "quota" : "turn");
      }
      break;
    }
  }
  const effective = {provider: "codex", model: session.model, effort: session.reasoningEffort,
    service_tier: serviceTier};
  finishDocument(task, JSON.parse(text), effective);
  console.log("codex finished");
}

const errors = {login: 10, plan: 11, profile: 12, tool: 13, turn: 14, quota: 15, output: 16, speed: 18};
try {
  const first = coding ? await nextHost() : null;
  if (coding && !first) throw new Error("protocol");
  startServer();
  const models = await catalog();
  if (check) console.log(JSON.stringify({authentication: "chatgpt", models}));
  else if (coding) await codingSession(models, first);
  else await run(models);
} catch (error) {
  const reason = Object.hasOwn(errors, error.message) ? error.message : "protocol";
  if (check) console.log(JSON.stringify({error: reason}));
  else process.exitCode = errors[reason] ?? 17;
} finally {
  clearTimeout(timer);
  if (coding) process.stdin.destroy();
  server?.kill("SIGKILL");
}
