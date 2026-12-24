// Trusted provider container only. No listener on the host or in the coding VM.
import http from "node:http";
import readline from "node:readline";
const HOSTS = {
  codex: /^(auth\.openai\.com|chatgpt\.com):443$/,
  // No token endpoint. Coding must not rotate a login it cannot store.
  claude: /^api\.anthropic\.com:443$/
};
const allowed = HOSTS[process.argv[2] ?? "codex"];
const peers = new Map();
let next = 0;
const send = (...fields) => process.stdout.write(JSON.stringify(fields) + "\n");
const server = http.createServer({maxHeaderSize:4096}, (_, res) => res.writeHead(403).end());
server.on("connect", (req, stream, head) => {
  if (peers.size >= 12 || head.length || !allowed.test(req.url)) {
    stream.end("HTTP/1.1 403 Forbidden\r\n\r\n");
    return;
  }
  const id = ++next;
  peers.set(id, stream);
  stream.pause();
  stream.on("error", () => stream.destroy());
  stream.on("close", () => { peers.delete(id); send(id, "close"); });
  stream.on("data", data => {
    if (!send(id, "data", data.toString("base64"))) {
      stream.pause();
      process.stdout.once("drain", () => stream.resume());
    }
  });
  send(id, "open", req.url);
});
const lines = readline.createInterface({input:process.stdin});
lines.on("close", () => process.exit(0));
lines.on("line", line => {
  const [id, action, data] = JSON.parse(line);
  const peer = peers.get(id);
  if (!peer) return;
  if (action === "ready") {
    peer.write("HTTP/1.1 200 Connection Established\r\n\r\n");
    peer.resume();
  } else if (action === "data") {
    if (!peer.write(Buffer.from(data, "base64")) && peer.writableLength > 1048576) peer.destroy();
  } else peer.destroy();
});
server.listen(19090, "127.0.0.1", () => send(0, "listening"));
