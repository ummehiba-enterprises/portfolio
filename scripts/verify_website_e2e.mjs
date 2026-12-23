import { spawn } from "node:child_process";

const port = Number(process.env.E2E_PORT || 3187);
const base = `http://127.0.0.1:${port}`;
const server = spawn(process.execPath, ["node_modules/next/dist/bin/next", "start", "--hostname", "127.0.0.1", "--port", String(port)], {
  stdio: ["ignore", "pipe", "pipe"],
  env: { ...process.env, NODE_ENV: "production" },
});
let output = "";
server.stdout.on("data", (chunk) => { output += chunk.toString(); });
server.stderr.on("data", (chunk) => { output += chunk.toString(); });

async function waitForServer() {
  const deadline = Date.now() + 60_000;
  while (Date.now() < deadline) {
    if (server.exitCode !== null) throw new Error(`Next server exited early: ${output}`);
    try {
      const response = await fetch(base);
      if (response.ok) return;
    } catch { /* server is still starting */ }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  throw new Error(`Next server did not become ready: ${output}`);
}

async function expectStatus(path, init, expected) {
  const response = await fetch(base + path, init);
  if (response.status !== expected) {
    const body = (await response.text()).slice(0, 500);
    throw new Error(`${path}: expected HTTP ${expected}, got ${response.status}: ${body}`);
  }
  return response;
}

try {
  await waitForServer();
  for (const path of ["/", "/meeting", "/dashboard", "/privacy", "/terms", "/security", "/compliance"]) {
    const response = await fetch(base + path);
    if (!response.ok) throw new Error(`${path}: expected HTTP 200, got ${response.status}`);
    const html = await response.text();
    if (!html.includes("<html") || html.length < 500) throw new Error(`${path}: response is not a rendered page`);
    console.log(`[WEBSITE E2E] PASS page ${path}`);
  }

  await expectStatus("/api/inquiries", {
    method: "POST", headers: { "content-type": "application/json" }, body: "{invalid-json",
  }, 400);
  await expectStatus("/api/inquiries", {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ name: "Test User", email: "test@example.com", company: "Test Co", brief: "A valid length project brief for testing.", project_tier: "Unknown Tier" }),
  }, 400);
  await expectStatus("/api/approve-deal", {
    method: "GET",
  }, 400);
  await expectStatus("/api/approve-deal", {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({}),
  }, 400);
  await expectStatus("/api/approve-deal", {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ token: "tampered.token" }),
  }, 403);
  console.log("[WEBSITE E2E] PASS inquiry validation and approval-token fail-closed contracts");
  console.log("[WEBSITE E2E] PASS: production build served public pages and API validation routes");
} finally {
  server.kill("SIGTERM");
}
