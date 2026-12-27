// The mail tools must not be reachable without signing in.
// No mail account is needed: nothing here gets as far as connecting to Zoho.
import test from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import http from "node:http";
import { fileURLToPath } from "node:url";

const SERVER = fileURLToPath(new URL("../server.js", import.meta.url));
const SECRET = "test-secret";
const HELLO = JSON.stringify({
  jsonrpc: "2.0", id: 1, method: "initialize",
  params: { protocolVersion: "2025-03-26", capabilities: {}, clientInfo: { name: "test", version: "1" } },
});

async function start(t, env) {
  const port = 20000 + Math.floor(Math.random() * 20000);
  const child = spawn(process.execPath, [SERVER], {
    env: { PATH: process.env.PATH, ZOHO_EMAIL: "someone@example.com", ZOHO_APP_PASSWORD: "x", PORT: String(port), ...env },
    stdio: ["ignore", "pipe", "inherit"],
  });
  t.after(() => child.kill());
  await new Promise((resolve, reject) => {
    child.on("exit", (code) => reject(new Error(`server stopped (${code})`)));
    child.stdout.on("data", (data) => { if (String(data).includes("running on port")) resolve(); });
  });
  return port;
}

// http.request sends the path as written, so "../" tricks reach the server untouched.
function send(port, { path, method = "GET", headers = {}, body }) {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: "127.0.0.1", port, path, method, headers }, (res) => {
      let text = "";
      res.on("data", (data) => { text += data; });
      res.on("end", () => resolve({ status: res.statusCode, headers: res.headers, text }));
    });
    req.on("error", reject);
    req.end(body);
  });
}

const hello = (port, headers = {}, path = "/mcp") => send(port, {
  path, method: "POST", body: HELLO,
  headers: { "content-type": "application/json", accept: "application/json, text/event-stream", ...headers },
});

const token = (port, fields, headers = {}) => send(port, {
  path: "/oauth/token", method: "POST", body: new URLSearchParams(fields).toString(),
  headers: { "content-type": "application/x-www-form-urlencoded", ...headers },
});

test("nothing is served without signing in", async (t) => {
  const port = await start(t, { MCP_API_KEY: SECRET });
  const first = await hello(port);
  assert.equal(first.status, 401);
  assert.match(first.headers["www-authenticate"], /\/\.well-known\/oauth-protected-resource/);
  for (const path of ["/mcp/", "/MCP", "/mcp?next=/health", "/health/../mcp", "/.well-known/../mcp", "//mcp", "/oauth/token/../../mcp"]) {
    const res = await hello(port, {}, path);
    assert.ok([401, 404].includes(res.status), `${path} answered ${res.status}`);
  }
  assert.equal((await hello(port, { "x-api-key": "wrong" })).status, 401);
  assert.equal((await hello(port, { authorization: "Bearer wrong" })).status, 401);
  assert.equal((await token(port, { grant_type: "client_credentials", client_id: "claude-ai", client_secret: "wrong" })).status, 401);
});

test("the key works, and so does signing in the way a connector does", async (t) => {
  const port = await start(t, { MCP_API_KEY: SECRET });
  assert.match((await hello(port, { "x-api-key": SECRET })).text, /serverInfo/);
  for (const path of ["/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-authorization-server"]) {
    assert.equal((await send(port, { path })).status, 200, path);
  }

  const back = "https://claude.ai/api/mcp/auth_callback";
  const asked = await send(port, { path: `/oauth/authorize?response_type=code&client_id=claude-ai&state=s&redirect_uri=${encodeURIComponent(back)}` });
  assert.equal(asked.status, 302);
  const code = new URL(asked.headers.location).searchParams.get("code");
  const answer = await token(port, { grant_type: "authorization_code", code, redirect_uri: back, client_id: "claude-ai", client_secret: SECRET });
  const { access_token } = JSON.parse(answer.text);
  assert.match((await hello(port, { authorization: `Bearer ${access_token}` })).text, /serverInfo/);

  const basic = `Basic ${Buffer.from(`claude-ai:${SECRET}`).toString("base64")}`;
  assert.equal((await token(port, { grant_type: "client_credentials" }, { authorization: basic })).status, 200);
});

test("with no secret set, nothing is served at all", async (t) => {
  const port = await start(t, {});
  const guessed = createHash("sha256").update("claude-ai:undefined:undefined").digest("hex");
  assert.equal((await hello(port, { authorization: `Bearer ${guessed}` })).status, 503);
  assert.equal((await hello(port)).status, 503);
  assert.equal((await token(port, { grant_type: "client_credentials", client_id: "claude-ai" })).status, 401);
});

test("the open health check does not name the mailbox", async (t) => {
  const port = await start(t, { MCP_API_KEY: SECRET });
  const res = await send(port, { path: "/health" });
  assert.equal(res.status, 200);
  assert.doesNotMatch(res.text, /example\.com/);
});
