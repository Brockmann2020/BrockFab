import {indexDocs, linkEdits} from "./references.mjs";
// Each container owns one temporary Codex app-server over stdio.
import {spawn} from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import {createInterface} from "node:readline";

const check = process.argv[2] === "check";
const timeout = check ? 22 : Number(process.argv[2]);
const timer = setTimeout(() => process.exit(124), timeout * 1000);
const server = spawn("codex", [
  "app-server", "--disable", "shell_tool", "--disable", "multi_agent",
  "--disable", "fast_mode", "--disable", "ultrafast_mode",
  "--disable", "multi_agent_v2", "-c", 'web_search="disabled"',
], {stdio: ["pipe", "pipe", "ignore"]});
const lines = createInterface({input: server.stdout})[Symbol.asyncIterator]();
let sequence = 0;

function send(message) {
  server.stdin.write(JSON.stringify(message) + "\n");
}

async function receive() {
  const {done, value} = await lines.next();
  if (done) throw new Error("protocol");
  const message = JSON.parse(value);
  if (message.method === "model/rerouted") throw new Error("profile");
  if (message.method && message.id != null) throw new Error("tool");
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

async function run(models) {
  const ticket = JSON.parse(fs.readFileSync("/input/input.json"));
  const {model, effort} = ticket.profile;
  const serviceTier = "default";
  if (ticket.profile.service_tier !== serviceTier) throw new Error("profile");
  if (!models.some(m => m.model === model && m.efforts.includes(effort))) {
    throw new Error("profile");
  }
  const github = ticket.case === "github";
  const links = github && ticket.repo === "brockmann2020/noesis" && ticket.issue === 20;
  const taskRules = ticket.result_mode === "comment"
    ? "Read AGENTS.md first. Return findings in summary, including method, facts, evidence paths, hypotheses, limitations and suggested follow-ups. edits must be []."
    : links ? [
    "You direct a deterministic Markdown linking pass in your worker. Inspect the complete heading",
    "and definition index, counts, examples and existing links provided. Decide canonical targets.",
    "Use edits as mapping groups: path = exact destination filename, old = space-separated explicit",
    "IDs (no ranges, no duplicates), new = exact section slug from outline, or empty for document.",
    "Include all unambiguous IDs from counts. Prefer section anchors for tables, spike plan headings",
    "and exact ADR documents. Omit ambiguous IDs and list unresolved references. The worker applies",
    "mappings to eligible prose excluding code, headings, links and local definitions.",
    "Report index-based coverage honestly. Host independently checks link destinations after generation."
  ].join(" ") : github
    ? "Return minimal edits in order. Each path must be authorized. old is an exact unique " +
      "substring of the current file including enough context. new replaces it literally. " +
      "Use empty old only to create a missing file. Return no edits if blocked. " +
      "List unresolved references in the report. Preserve wording and IDs for link tasks."
    : "Return the complete proposed Markdown in markdown. Use exactly 'Status: Draft' " +
      "and relative links to both sources. For needs_input return empty markdown.";
  const session = await request("thread/start", {
    ephemeral: true, model, serviceTier, modelProvider: "openai", cwd: "/job",
    approvalPolicy: "never", sandbox: "read-only",
    config: {model_reasoning_effort: effort},
    developerInstructions: ticket.prompts.join("\n\n") + "\n" +
      "Use only the supplied texts. No tools. " +
      taskRules + " " +
      "Fill the structured summary for your role. For needs_input return a question."
  });
  if (session.model !== model || session.reasoningEffort !== effort ||
      session.modelProvider !== "openai") throw new Error("profile");
  // Codex 0.179 normalizes the standard tier to null.
  if (session.serviceTier !== null && session.serviceTier !== serviceTier) throw new Error("speed");
  console.log("codex profile verified");
  const context = {rules: {}, repo: ticket.repo, issue: ticket.issue, title: ticket.title,
    task: ticket.body, paths: ticket.paths, sources: {}};
  const names = github ? ticket.source_names : ["AGENTS.md", "docs/constraints.md", "docs/spike.md"];
  for (const name of names) {
    const group = path.basename(name) === "AGENTS.md" ? context.rules : context.sources;
    group[name] = fs.readFileSync(path.join("/input/tree", name), "utf8");
  }
  const sources = context.sources;
  const index = links ? indexDocs(sources) : null;
  if (links) {
    const {outline, counts, samples} = index;
    const conventions = [...new Set(Object.values(sources).flatMap(body =>
      body.match(/\[[A-Z]+-\d+[a-z]?\]\([^)]+\)/g) ?? []))].slice(0, 100);
    context.sources = {outline, counts, samples, conventions};
  }
  const {turn} = await request("turn/start", {
    threadId: session.thread.id, model, effort, serviceTierForTurn: serviceTier,
    input: [{type: "text", text: JSON.stringify(context)}],
    outputSchema: JSON.parse(fs.readFileSync("/input/schema.json"))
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
  const result = JSON.parse(text);
  if (links && result.status === "ok") result.edits = linkEdits(index, sources, result);
  const edits = github ? result.edits : (result.markdown ?
    [{path: ticket.paths[0], old: "", new: result.markdown}] : []);
  if (!Array.isArray(edits) || (result.status !== "ok" && edits.length)) throw new Error("output");
  fs.cpSync("/input/tree", "/job/tree", {recursive: true});
  for (const edit of edits) {
    const target = edit.path;
    if (!ticket.paths.includes(target) || !target.endsWith(".md") || path.isAbsolute(target) ||
        target.split("/").some(part => ["", ".", "..", ".git", "AGENTS.md"].includes(part)) ||
        typeof edit.old !== "string" || typeof edit.new !== "string") throw new Error("output");
    const output = path.join("/job/tree", target);
    let body = edit.new;
    if (fs.existsSync(output)) {
      const current = fs.readFileSync(output, "utf8");
      const at = current.indexOf(edit.old);
      if (!edit.old || at < 0 || current.lastIndexOf(edit.old) !== at) throw new Error("output");
      body = current.slice(0, at) + edit.new + current.slice(at + edit.old.length);
    } else if (edit.old) throw new Error("output");
    fs.mkdirSync(path.dirname(output), {recursive: true});
    fs.writeFileSync(output, body, {mode: 0o644});
  }
  const effective = {provider: "codex", model: session.model, effort: session.reasoningEffort,
    service_tier: serviceTier};
  fs.writeFileSync("/job/result.json", JSON.stringify({status: result.status,
    summary: result.summary, question: result.question, effective, findings: []}));
  console.log("codex finished");
}

const errors = {login: 10, plan: 11, profile: 12, tool: 13, turn: 14, quota: 15, output: 16, speed: 18};
try {
  const models = await catalog();
  if (check) console.log(JSON.stringify({authentication: "chatgpt", models}));
  else await run(models);
} catch (error) {
  const reason = Object.hasOwn(errors, error.message) ? error.message : "protocol";
  if (check) console.log(JSON.stringify({error: reason}));
  else process.exitCode = errors[reason] ?? 17;
} finally {
  clearTimeout(timer);
  server.kill("SIGKILL");
}
