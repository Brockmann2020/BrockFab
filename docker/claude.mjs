// Each container owns temporary Claude Code processes over stream-json stdio.
import {spawn} from "node:child_process";
import {once} from "node:events";
import fs from "node:fs";
import path from "node:path";
import {codingContext, codingInstructions, codingResult, commandOutput, documentTask, emit,
  finishDocument, frames, MAX_COMMANDS} from "./task.mjs";

const coding = process.argv[3] === "coding";
const check = !coding && process.argv[2] === "check";
const timeout = check ? 25 : Number(process.argv[2]);
if (!Number.isInteger(timeout) || timeout < 1 || timeout > 3600) process.exit(17);
const timer = setTimeout(() => process.exit(124), timeout * 1000);

const CREDENTIALS = "/home/node/.claude/.credentials.json";
const MARGIN = 120000;
// The CLI renews a login on start once less than five minutes remain. Allow for start delay.
const RENEWAL = 330000;
// The CLI implements --json-schema as this single synthetic tool.
const OUTPUT_TOOL = "StructuredOutput";
let client;

function expiry() {
  try {
    return JSON.parse(fs.readFileSync(CREDENTIALS)).claudeAiOauth.expiresAt;
  } catch {
    throw new Error("login");
  }
}

function environment() {
  // Explicit allowlist. An inherited API key would silently replace the subscription.
  const env = {PATH: process.env.PATH, HOME: "/home/node",
    SSL_CERT_FILE: "/etc/ssl/certs/ca-certificates.crt"};
  for (const name of ["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "DISABLE_UPDATES",
    "CLAUDE_CODE_DISABLE_FAST_MODE", "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK",
    "CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK", "CLAUDE_CODE_DISABLE_CLAUDE_MDS",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY", "CLAUDE_CODE_SKIP_PROMPT_HISTORY"]) env[name] = "1";
  if (coding) {
    // Fresh state. The read-only login volume only supplies the credential file.
    env.HOME = fs.mkdtempSync("/tmp/coding-");
    fs.mkdirSync(path.join(env.HOME, ".claude"), {mode: 0o700});
    fs.symlinkSync(CREDENTIALS, path.join(env.HOME, ".claude/.credentials.json"));
    for (const name of ["HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"]) {
      env[name] = "http://127.0.0.1:19090";
    }
  }
  return env;
}

function start({model, effort, instructions, schema} = {}) {
  const args = ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
    "--restricted", "--strict-mcp-config", "--setting-sources=", "--tools=",
    "--disable-slash-commands", "--no-chrome", "--no-session-persistence",
    "--permission-mode", "dontAsk", "--permission-prompts", "none"];
  if (model) {
    args.push("--model", model, "--effort", effort, "--system-prompt", instructions,
      "--json-schema", JSON.stringify(schema));
  }
  const expires = expiry();
  const server = spawn("claude", args, {env: environment(), cwd: coding ? "/tmp" : "/job",
    stdio: ["pipe", "pipe", "ignore"]});
  server.stdin.on("error", () => {});
  client = {server, model, effort, expires, lines: frames(server.stdout, 4 * 1024 * 1024), sequence: 0,
    exited: once(server, "exit").catch(() => {})};
}

async function stop() {
  if (!client) return;
  const {server, exited, busy} = client;
  client = null;
  server.stdin.end();
  // catalog() has settled any renewal. A rejected turn must not keep using the quota.
  const force = setTimeout(() => server.kill("SIGKILL"), busy ? 1000 : 5000);
  await exited;
  clearTimeout(force);
}

function send(message) {
  client.server.stdin.write(JSON.stringify(message) + "\n");
}

function sameModel(name) {
  return name === client.model || (name?.startsWith(client.model + "-") &&
    /^\d{8}$/.test(name.slice(client.model.length + 1)));
}

// Any native tool, foreign model, faster tier or paid overage ends the job.
function guard(message) {
  if (message.type === "control_request" || message.parent_tool_use_id) throw new Error("tool");
  if (message.fast_mode_state && message.fast_mode_state !== "off") throw new Error("speed");
  if (message.type === "system" && message.subtype === "init") {
    if (message.apiKeySource !== "none") throw new Error("login");
    if (!sameModel(message.model)) throw new Error("profile");
    if (message.mcp_servers.length || message.slash_commands.length || message.skills.length ||
        message.permissionMode !== "dontAsk" || message.tools.some(name => name !== OUTPUT_TOOL)) {
      throw new Error("tool");
    }
  }
  if (message.type === "rate_limit_event" && message.rate_limit_info?.isUsingOverage) {
    throw new Error("quota");
  }
  if (message.type === "assistant") {
    const {model, content} = message.message;
    if (model !== "<synthetic>" && !sameModel(model)) throw new Error("profile");
    if (content.some(block => /tool_use$/.test(block.type) &&
        (block.type !== "tool_use" || block.name !== OUTPUT_TOOL))) throw new Error("tool");
  }
}

async function receive() {
  const {done, value} = await client.lines.next();
  if (done) throw new Error("protocol");
  const message = JSON.parse(value);
  guard(message);
  return message;
}

async function request(subtype) {
  const id = String(++client.sequence);
  send({type: "control_request", request_id: id, request: {subtype}});
  while (true) {
    const {type, response} = await receive();
    if (type !== "control_response" || response.request_id !== id) continue;
    if (response.subtype !== "success") throw new Error("protocol");
    return response.response;
  }
}

// Ending the CLI while a renewal is in flight would lose the rotated login.
async function settle() {
  if (coding || client.expires > Date.now() + RENEWAL) return;
  for (let i = 0; i < 75 && expiry() === client.expires; i++) {
    await new Promise(resolve => setTimeout(resolve, 200));
  }
}

async function catalog() {
  let reply;
  try {
    reply = await request("initialize");
  } finally {
    await settle();
  }
  const {account, models} = reply;
  if (account?.apiProvider !== "firstParty" || account.tokenSource || account.apiKeySource ||
      !account.subscriptionType) throw new Error("login");
  if (!/^Claude (Pro|Max|Ultra)$/.test(account.subscriptionType)) throw new Error("plan");
  if (expiry() <= Date.now()) throw new Error("login");
  // The CLI echoes unknown model names as custom entries. They prove nothing.
  return models.filter(m => m.resolvedModel && m.description !== "Custom model" && m.value !== "default")
    .map(m => ({model: m.resolvedModel, name: m.displayName, efforts: m.supportedEffortLevels ?? []}));
}

async function open(profile, instructions, schema) {
  const {provider, model, effort, service_tier: serviceTier} = profile;
  if (provider !== "claude" || serviceTier !== "default") throw new Error("profile");
  start({model, effort, instructions, schema});
  const models = await catalog();
  if (!models.some(m => m.model === model && m.efforts.includes(effort))) throw new Error("profile");
  const {applied} = await request("get_settings");
  if (applied?.model !== model || applied.effort !== effort ||
      applied.apiProvider !== "firstParty") throw new Error("profile");
  return {provider, model: applied.model, effort: applied.effort, service_tier: serviceTier};
}

function failure({subtype, api_error_status: status, api_error_type: type, api_error: code}) {
  if (subtype === "error_max_structured_output_retries") return "output";
  if (status === 429 || status === 402 || /rate_limit|billing/.test(type ?? "")) return "quota";
  if (status === 401 || status === 403 || code === "no_credential") return "login";
  return "turn";
}

async function turn(context) {
  send({type: "user", parent_tool_use_id: null,
    message: {role: "user", content: JSON.stringify(context)}});
  client.busy = true;
  while (true) {
    const message = await receive();
    if (message.type !== "result") continue;
    if (message.is_error || message.subtype !== "success") throw new Error(failure(message));
    const used = Object.keys(message.modelUsage);
    if (!used.length || !used.every(sameModel)) throw new Error("profile");
    if (message.usage.speed !== "standard") throw new Error("speed");
    if (message.permission_denials.length) throw new Error("tool");
    if (!message.structured_output) throw new Error("output");
    return message.structured_output;
  }
}

async function codingSession() {
  const host = frames(process.stdin, 1024 * 1024);
  const next = async () => {
    const {done, value} = await host.next();
    return done ? null : JSON.parse(value);
  };
  let first = await next();
  if (!first) throw new Error("protocol");
  // Renewal here would rotate the login without storing it in the read-only volume.
  if (expiry() < Date.now() + timeout * 1000 + MARGIN) throw new Error("stale");
  if (first.check === true) {
    start();
    const models = await catalog();
    await stop();
    emit({authentication: "claude.ai", models});
    first = await next();
    if (!first) return;
  }
  const effective = await open(first.ticket.profile, codingInstructions(first.ticket), first.schema);
  const fields = first.schema.properties.summary.required;
  let context = codingContext(first);
  for (let n = 0; n <= MAX_COMMANDS; n++) {
    const result = codingResult(await turn(context), fields, n);
    emit({...result, effective});
    // After a final answer the host closes the session or returns the reasons for a correction.
    const reply = await next();
    if (!reply && result.status !== "command") return;
    context = commandOutput(reply);
  }
}

async function run() {
  const task = documentTask();
  const effective = await open(task.ticket.profile, task.instructions, task.schema);
  console.log("claude profile verified");
  finishDocument(task, await turn(task.context), effective);
  console.log("claude finished");
}

const errors = {login: 10, plan: 11, profile: 12, tool: 13, turn: 14, quota: 15, output: 16,
  speed: 18, stale: 19};
try {
  if (check) {
    start();
    const models = await catalog();
    console.log(JSON.stringify({authentication: "claude.ai", models, expires: expiry()}));
  } else if (coding) await codingSession();
  else await run();
} catch (error) {
  const reason = Object.hasOwn(errors, error.message) ? error.message : "protocol";
  if (check) console.log(JSON.stringify({error: reason}));
  else process.exitCode = errors[reason] ?? 17;
} finally {
  if (coding) process.stdin.destroy();
  await stop();
  clearTimeout(timer);
}
