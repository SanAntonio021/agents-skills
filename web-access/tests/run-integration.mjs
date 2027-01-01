#!/usr/bin/env node
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { startMockCdpServer } from './mock-cdp-server.mjs';

const skillRoot = path.resolve(process.argv[2] || '');
const outputPath = process.argv[3] ? path.resolve(process.argv[3]) : null;
const proxyScript = path.join(skillRoot, 'scripts', 'cdp-proxy.mjs');
const checkDepsScript = path.join(skillRoot, 'scripts', 'check-deps.mjs');
const runtimeConfigUrl = pathToFileURL(path.join(skillRoot, 'scripts', 'runtime-config.mjs')).href;

if (!fs.existsSync(proxyScript) || !fs.existsSync(checkDepsScript)) {
  throw new Error(`无效 skill 路径: ${skillRoot}`);
}

const proxySource = fs.readFileSync(proxyScript, 'utf8');
const checkDepsSource = fs.readFileSync(checkDepsScript, 'utf8');
const results = [];
const ownedChildren = new Set();
const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'web-access-dual-proxy-2-'));
let requestSequence = 0;

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function freePort() {
  const server = net.createServer();
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  const port = server.address().port;
  await new Promise((resolve) => server.close(resolve));
  return port;
}

function nextKey(prefix = 'test') {
  return `${prefix}-${++requestSequence}`;
}

function spawnNode(args, env, options = {}) {
  const child = spawn(process.execPath, args, {
    env,
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
    ...options,
  });
  child.stdoutText = '';
  child.stderrText = '';
  child.stdout?.on('data', (chunk) => { child.stdoutText += chunk; });
  child.stderr?.on('data', (chunk) => { child.stderrText += chunk; });
  ownedChildren.add(child);
  child.once('exit', () => ownedChildren.delete(child));
  return child;
}

function productionEnv(localAppData, extra = {}) {
  const env = { ...process.env, LOCALAPPDATA: localAppData, ...extra };
  delete env.WEB_ACCESS_TEST_MODE;
  delete env.WEB_ACCESS_TEST_ROOT;
  delete env.CDP_PROXY_PORT;
  return env;
}

function waitForExit(child, timeoutMs = 20000) {
  return new Promise((resolve, reject) => {
    if (child.exitCode !== null) return resolve(child.exitCode);
    const timer = setTimeout(() => reject(new Error(`进程超时: ${child.spawnargs.join(' ')}`)), timeoutMs);
    child.once('exit', (code) => {
      clearTimeout(timer);
      resolve(code);
    });
  });
}

async function request(url, options = {}, timeoutMs = 5000) {
  const response = await fetch(url, { ...options, signal: AbortSignal.timeout(timeoutMs) });
  const contentType = response.headers.get('content-type') || '';
  const raw = Buffer.from(await response.arrayBuffer());
  let body = raw;
  if (contentType.includes('json')) {
    try { body = JSON.parse(raw.toString('utf8')); }
    catch { body = raw.toString('utf8'); }
  } else if (contentType.startsWith('text/')) {
    body = raw.toString('utf8');
  }
  return { status: response.status, headers: response.headers, body, raw };
}

function jsonHeaders({ token, key, extra = {} } = {}) {
  const headers = { 'Content-Type': 'application/json', ...extra };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (key) headers['Idempotency-Key'] = key;
  return headers;
}

function postJson(base, pathname, body, { token, key = nextKey(), headers, timeoutMs } = {}) {
  return request(`${base}${pathname}`, {
    method: 'POST',
    headers: jsonHeaders({ token, key, extra: headers }),
    body: JSON.stringify(body ?? {}),
  }, timeoutMs);
}

function getJson(base, pathname, token, headers = {}) {
  return request(`${base}${pathname}`, {
    headers: jsonHeaders({ token, extra: headers }),
  });
}

function assertStatus(result, ...allowed) {
  assert.ok(allowed.includes(result.status), `HTTP ${result.status}: ${JSON.stringify(result.body)}`);
}

function errorCode(body) {
  if (!body || typeof body !== 'object') return null;
  if (body.code) return body.code;
  if (typeof body.error === 'object') return body.error.code || null;
  return body.errorCode || null;
}

function assertError(result, status, code) {
  assert.equal(result.status, status, JSON.stringify(result.body));
  assert.equal(errorCode(result.body), code, JSON.stringify(result.body));
}

async function waitForHealth(port, timeoutMs = 10000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const result = await request(`http://127.0.0.1:${port}/health`);
      if (result.status === 200 && result.body?.status === 'ok') return result.body;
    } catch {}
    await delay(50);
  }
  throw new Error(`Proxy ${port} 未在 ${timeoutMs}ms 内就绪`);
}

async function getHealth(port) {
  try {
    const result = await request(`http://127.0.0.1:${port}/health`);
    return result.status === 200 && result.body?.status === 'ok' ? result.body : null;
  } catch {
    return null;
  }
}

async function waitForNoHealth(port, timeoutMs = 5000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (!(await getHealth(port))) return;
    await delay(50);
  }
  throw new Error(`Proxy ${port} 未停止`);
}

async function waitUntil(predicate, description, timeoutMs = 4000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const value = await predicate();
    if (value) return value;
    await delay(25);
  }
  throw new Error(`等待超时: ${description}`);
}

function writeDevToolsPort(localAppData, browserId, port) {
  const relative = browserId === 'edge'
    ? path.join('Microsoft', 'Edge', 'User Data', 'DevToolsActivePort')
    : path.join('Google', 'Chrome', 'User Data', 'DevToolsActivePort');
  const target = path.join(localAppData, relative);
  fs.mkdirSync(path.dirname(target), { recursive: true });
  fs.writeFileSync(target, `${port}\n/devtools/browser/${browserId}\n`);
}

async function stopPid(pid) {
  if (!pid) return;
  try { process.kill(pid, 'SIGTERM'); }
  catch {}
}

async function stopChild(child) {
  if (!child || child.exitCode !== null) return;
  try { child.kill('SIGTERM'); }
  catch {}
  try { await waitForExit(child, 3000); }
  catch {
    try { child.kill('SIGKILL'); }
    catch {}
  }
}

async function runTest(name, fn) {
  const started = Date.now();
  try {
    const evidence = await fn();
    results.push({ name, passed: true, durationMs: Date.now() - started, evidence });
  } catch (error) {
    results.push({ name, passed: false, durationMs: Date.now() - started, evidence: error.stack || error.message });
  }
}

function tokenBytes(token) {
  if (/^[0-9a-f]{64}$/i.test(token)) return Buffer.from(token, 'hex').length;
  try { return Buffer.from(token, 'base64url').length; }
  catch { return 0; }
}

function verifyTemporaryTreeIsUnlinked(root) {
  const pending = [root];
  while (pending.length) {
    const current = pending.pop();
    const stats = fs.lstatSync(current);
    if (stats.isSymbolicLink() || (stats.attributes & 0x400)) {
      throw new Error('Temporary test directory contains a reparse point');
    }
    if (stats.isFile() && stats.nlink > 1) {
      throw new Error('Temporary test directory contains a hard-linked file');
    }
    if (stats.isDirectory()) {
      for (const entry of fs.readdirSync(current)) pending.push(path.join(current, entry));
    }
  }
}

async function createTask(base, key = nextKey('task')) {
  const result = await postJson(base, '/v2/tasks', {}, { key });
  assertStatus(result, 200, 201);
  assert.equal(typeof result.body.taskId, 'string');
  assert.equal(tokenBytes(result.body.taskToken), 32, 'taskToken 必须包含 256-bit 随机值');
  return { taskId: result.body.taskId, taskToken: result.body.taskToken, key, response: result };
}

async function createTab(base, task, url, key = nextKey('tab')) {
  const result = await postJson(base, '/v2/tabs', { url }, { token: task.taskToken, key });
  assertStatus(result, 200, 201);
  assert.equal(typeof result.body.targetId, 'string');
  return { targetId: result.body.targetId, key, response: result };
}

async function claimTab(base, task, targetId, expectedOrigin, options = {}, key = nextKey('claim')) {
  return postJson(base, '/v2/tabs/claim', {
    targetId,
    expectedOrigin,
    ...options,
  }, { token: task.taskToken, key });
}

function addMockPage(mock, targetId, url, title = 'Mock Page', extra = {}) {
  const target = { targetId, type: 'page', title, url, attached: false, ...extra };
  mock.targets.set(targetId, target);
  return target;
}

function tabsFrom(body) {
  return Array.isArray(body) ? body : body?.tabs;
}

async function listTabs(base, task) {
  const result = await getJson(base, '/v2/tabs', task.taskToken);
  assert.equal(result.status, 200, JSON.stringify(result.body));
  const tabs = tabsFrom(result.body);
  assert.ok(Array.isArray(tabs), JSON.stringify(result.body));
  return tabs;
}

async function getSnapshot(base, task, targetId, query = '') {
  const result = await getJson(base, `/v2/tabs/${encodeURIComponent(targetId)}/snapshot${query}`, task.taskToken);
  assert.equal(result.status, 200, JSON.stringify(result.body));
  assert.ok(Number.isInteger(result.body.generation));
  assert.ok(Array.isArray(result.body.nodes));
  return result.body;
}

function valueOf(field) {
  return field && typeof field === 'object' && Object.hasOwn(field, 'value') ? field.value : field;
}

function findNode(snapshot, role, name = null) {
  const node = snapshot.nodes.find((candidate) => {
    const candidateRole = valueOf(candidate.role);
    const candidateName = valueOf(candidate.name);
    return candidateRole === role && (name === null || candidateName === name);
  });
  assert.ok(node, `snapshot 缺少 ${role}${name ? `:${name}` : ''}`);
  assert.equal(typeof node.ref, 'string', 'interactive node 必须含 ref');
  return node;
}

async function doAction(base, task, targetId, body, key = nextKey('action')) {
  return postJson(base, `/v2/tabs/${encodeURIComponent(targetId)}/action`, body, {
    token: task.taskToken,
    key,
  });
}

async function taskTransition(base, task, transition, body = {}, key = nextKey(transition)) {
  return postJson(base, `/v2/tasks/${encodeURIComponent(task.taskId)}/${transition}`, body, {
    token: task.taskToken,
    key,
  });
}

function rawHostRequest(port, host) {
  return new Promise((resolve, reject) => {
    const req = http.request({
      hostname: '127.0.0.1',
      port,
      path: '/health',
      method: 'GET',
      headers: { Host: host },
    }, (res) => {
      let text = '';
      res.setEncoding('utf8');
      res.on('data', (chunk) => { text += chunk; });
      res.on('end', () => {
        let body = text;
        try { body = JSON.parse(text); } catch {}
        resolve({ status: res.statusCode, body });
      });
    });
    req.once('error', reject);
    req.end();
  });
}

async function startIsolatedProxy(mock, extraEnv = {}) {
  const proxyPort = await freePort();
  const profileMode = extraEnv.WEB_ACCESS_PROFILE_MODE || 'existing';
  const managedInstanceId = extraEnv.WEB_ACCESS_MANAGED_INSTANCE_ID || `isolated-managed-${proxyPort}`;
  const isolatedTestRoot = path.join(tempRoot, `isolated-${proxyPort}`);
  const isolatedLocalAppData = path.join(isolatedTestRoot, 'LocalAppData');
  fs.mkdirSync(isolatedTestRoot, { recursive: true });
  writeDevToolsPort(isolatedLocalAppData, 'edge', mock.port);
  const edgeExistingPort = profileMode === 'existing' ? proxyPort : await freePort();
  const edgeManagedPort = profileMode === 'managed' ? proxyPort : await freePort();
  const env = {
    ...process.env,
    WEB_ACCESS_TEST_MODE: '1',
    WEB_ACCESS_TEST_ROOT: isolatedTestRoot,
    LOCALAPPDATA: isolatedLocalAppData,
    WEB_ACCESS_PROFILE_MODE: profileMode,
    WEB_ACCESS_MANAGED_INSTANCE_ID: managedInstanceId,
    CDP_PROXY_PORT: String(proxyPort),
    WEB_ACCESS_EDGE_PORT: String(edgeExistingPort),
    WEB_ACCESS_EDGE_MANAGED_PORT: String(edgeManagedPort),
    WEB_ACCESS_CHROME_PORT: String(await freePort()),
    ...extraEnv,
  };
  const args = [proxyScript, '--browser', 'edge'];
  if (profileMode === 'managed') args.push('--broker-profile-mode', 'managed', '--managed-instance-id', managedInstanceId);
  const child = spawnNode(args, env);
  await waitForHealth(proxyPort);
  await waitUntil(async () => (await getHealth(proxyPort))?.connected, 'isolated proxy CDP connection');
  return { child, port: proxyPort, base: `http://127.0.0.1:${proxyPort}`, env };
}

async function stopIsolatedProxy(instance) {
  const health = await getHealth(instance.port);
  if (health?.pid) await stopPid(health.pid);
  await stopChild(instance.child);
}

async function startProxyStub(port, health, capabilitiesResponse = null) {
  const requests = [];
  const stub = http.createServer((req, res) => {
    requests.push({ method: req.method, url: req.url });
    if (req.url === '/health') {
      res.setHeader('Content-Type', 'application/json');
      res.end(JSON.stringify(health));
      return;
    }
    if (req.url === '/capabilities' && capabilitiesResponse) {
      res.statusCode = capabilitiesResponse.status || 200;
      res.setHeader('Content-Type', capabilitiesResponse.contentType || 'application/json');
      if (Object.hasOwn(capabilitiesResponse, 'rawBody')) res.end(capabilitiesResponse.rawBody);
      else res.end(JSON.stringify(capabilitiesResponse.body));
      return;
    }
    res.statusCode = 404;
    res.end();
  });
  await new Promise((resolve, reject) => {
    stub.once('error', reject);
    stub.listen(port, '127.0.0.1', resolve);
  });
  stub.requests = requests;
  return stub;
}

function startLegacyProxyStub(port) {
  return startProxyStub(port, {
    service: 'web-access-cdp-proxy',
    status: 'ok',
    protocolVersion: 1,
    connected: true,
    browser: { id: 'edge' },
  });
}

const edgeMock = await startMockCdpServer('edge');
const chromeMock = await startMockCdpServer('chrome');
const localAppData = path.join(tempRoot, 'LocalAppData');
writeDevToolsPort(localAppData, 'edge', edgeMock.port);
writeDevToolsPort(localAppData, 'chrome', chromeMock.port);

const edgeProxyPort = await freePort();
let chromeProxyPort = await freePort();
while (chromeProxyPort === edgeProxyPort) chromeProxyPort = await freePort();
const baseEnv = {
  ...process.env,
  WEB_ACCESS_TEST_MODE: '1',
  WEB_ACCESS_TEST_ROOT: tempRoot,
  LOCALAPPDATA: localAppData,
  WEB_ACCESS_PROFILE_MODE: 'existing',
  WEB_ACCESS_EDGE_PORT: String(edgeProxyPort),
  WEB_ACCESS_EDGE_MANAGED_PORT: String(await freePort()),
  WEB_ACCESS_CHROME_PORT: String(chromeProxyPort),
  CDP_PROXY_PORT: String(edgeProxyPort),
  CDP_TAB_IDLE_TIMEOUT: '300000',
  CDP_TASK_ACTIVE_TIMEOUT: '1800000',
  CDP_TASK_HANDOFF_TIMEOUT: '1800000',
};
const edgeBase = `http://127.0.0.1:${edgeProxyPort}`;
const chromeBase = `http://127.0.0.1:${chromeProxyPort}`;

let edgeHealth = null;
let chromeHealth = null;
let edgeProxyChild = null;
let chromeProxyChild = null;

try {
  await runTest('canonical-config-created-once-and-equal-production-override-is-compatible', async () => {
    const productionRoot = path.join(tempRoot, 'production-equal');
    const productionLocalAppData = path.join(productionRoot, 'LocalAppData');
    fs.mkdirSync(productionLocalAppData, { recursive: true });
    const legacyConfig = path.join(productionRoot, 'skill-copy', 'config.env');
    fs.mkdirSync(path.dirname(legacyConfig), { recursive: true });
    fs.writeFileSync(legacyConfig, 'WEB_ACCESS_BROWSER=edge\nWEB_ACCESS_EDGE_PORT=10056\nWEB_ACCESS_CHROME_PORT=10057\n');
    const script = `import { canonicalConfigPath, getProxyPort } from ${JSON.stringify(runtimeConfigUrl)}; ` +
      `console.log(JSON.stringify({ port: getProxyPort('edge'), configPath: canonicalConfigPath() }));`;
    const child = spawnNode(
      ['--input-type=module', '--eval', script],
      productionEnv(productionLocalAppData, { WEB_ACCESS_EDGE_PORT: '3456' }),
    );
    const code = await waitForExit(child, 10000);
    assert.equal(code, 0, `${child.stdoutText}\n${child.stderrText}`);
    const result = JSON.parse(child.stdoutText);
    assert.equal(result.port, 3456);
    assert.equal(result.configPath, path.join(productionLocalAppData, 'web-access', 'config.env'));
    const canonical = fs.readFileSync(result.configPath, 'utf8');
    assert.match(canonical, /^WEB_ACCESS_BROWSER_MODE=existing$/m);
    assert.match(canonical, /WEB_ACCESS_EDGE_PORT=3456/);
    assert.match(canonical, /WEB_ACCESS_EDGE_MANAGED_PORT=3458/);
    assert.match(canonical, /WEB_ACCESS_CHROME_PORT=3457/);
    assert.match(fs.readFileSync(legacyConfig, 'utf8'), /10056/);
    return { port: result.port, legacyIgnored: true, canonicalCreated: true };
  });

  await runTest('different-production-port-override-fails-before-browser-connection', async () => {
    const productionRoot = path.join(tempRoot, 'production-conflict');
    const productionLocalAppData = path.join(productionRoot, 'LocalAppData');
    fs.mkdirSync(productionLocalAppData, { recursive: true });
    const child = spawnNode(
      [proxyScript, '--browser', 'edge'],
      productionEnv(productionLocalAppData, { WEB_ACCESS_EDGE_PORT: String(await freePort()) }),
    );
    const code = await waitForExit(child, 10000);
    assert.equal(code, 2, `${child.stdoutText}\n${child.stderrText}`);
    assert.match(child.stderrText, /port_override_conflict/);
    return { rejectedBeforeListen: true, status: 'port_override_conflict' };
  });

  await runTest('tampered-canonical-production-ports-fail-closed', async () => {
    const productionRoot = path.join(tempRoot, 'production-tampered');
    const productionLocalAppData = path.join(productionRoot, 'LocalAppData');
    const configPath = path.join(productionLocalAppData, 'web-access', 'config.env');
    fs.mkdirSync(path.dirname(configPath), { recursive: true });
    fs.writeFileSync(configPath, 'WEB_ACCESS_BROWSER=edge\nWEB_ACCESS_EDGE_PORT=10056\nWEB_ACCESS_CHROME_PORT=10057\n');
    const child = spawnNode([proxyScript, '--browser', 'edge'], productionEnv(productionLocalAppData));
    const code = await waitForExit(child, 10000);
    assert.equal(code, 2, `${child.stdoutText}\n${child.stderrText}`);
    assert.match(child.stderrText, /config_invalid/);
    assert.match(child.stderrText, /Production Proxy ports are fixed/);
    return { rejectedBeforeListen: true, status: 'config_invalid' };
  });

  await runTest('test-mode-rejects-nonisolated-localappdata-before-browser-connection', async () => {
    const wrongLocalAppData = path.join(tempRoot, 'wrong-local-app-data');
    fs.mkdirSync(wrongLocalAppData, { recursive: true });
    const child = spawnNode([proxyScript, '--browser', 'edge'], {
      ...process.env,
      WEB_ACCESS_TEST_MODE: '1',
      WEB_ACCESS_TEST_ROOT: tempRoot,
      LOCALAPPDATA: wrongLocalAppData,
      CDP_PROXY_PORT: String(await freePort()),
      WEB_ACCESS_EDGE_PORT: String(await freePort()),
    });
    const code = await waitForExit(child, 10000);
    assert.equal(code, 2, `${child.stdoutText}\n${child.stderrText}`);
    assert.match(child.stderrText, /test_isolation_invalid/);
    return { rejectedBeforeListen: true, status: 'test_isolation_invalid' };
  });

  await runTest('dual-browser-check-deps-json', async () => {
    assert.ok(checkDepsSource.includes("'--json'") || checkDepsSource.includes('"--json"'), 'check-deps 缺少 --json');
    const child = spawnNode([checkDepsScript, '--all', '--mode', 'existing', '--no-probe', '--json'], baseEnv);
    const code = await waitForExit(child, 30000);
    assert.equal(code, 0, `check-deps --all --json exit=${code}\n${child.stdoutText}\n${child.stderrText}`);
    let report;
    assert.doesNotThrow(() => { report = JSON.parse(child.stdoutText); }, `stdout 不是纯 JSON: ${child.stdoutText}`);
    assert.equal(report.expectedProtocolVersion, 2);
    assert.equal(report.mode, 'all');
    assert.equal(report.ok, true);
    assert.equal(report.results?.length, 2);
    const browserIds = new Set(report.results.map((item) => item.browser?.id));
    assert.deepEqual(browserIds, new Set(['edge', 'chrome']));
    for (const item of report.results) {
      assert.equal(item.ready, true, JSON.stringify(item));
      assert.equal(item.proxy?.protocolVersion, 2, JSON.stringify(item));
      assert.equal(item.capabilities?.protocolVersion, 2, 'ready result 必须包含已验证的 /capabilities 响应');
    }
    edgeHealth = await waitForHealth(edgeProxyPort);
    chromeHealth = await waitForHealth(chromeProxyPort);
    return { edgeProxyPort, chromeProxyPort, results: report.results };
  });

  const capabilityHealth = {
    service: 'web-access-cdp-proxy',
    status: 'ok',
    protocolVersion: 2,
    connected: true,
    requestedBrowser: 'edge',
    browser: { id: 'edge', label: 'Microsoft Edge' },
    sessions: 0,
    managedTabs: 0,
    activeTasks: 0,
    chromePort: edgeMock.port,
    pid: process.pid,
  };
  const validCapabilities = {
    protocolVersion: 2,
    taskIsolation: true,
    userTabsVisible: false,
    maxActiveTasks: 32,
    actions: ['click'],
  };
  const injectedCapabilitySecret = 'capability-secret-must-not-be-reported';
  const untrustedCapabilities = {
    ...validCapabilities,
    taskToken: injectedCapabilitySecret,
    credentials: { password: injectedCapabilitySecret },
  };

  await runTest('check-deps-fetches-capabilities-before-reusing-ready-proxy', async () => {
    const proxyPort = await freePort();
    const expectedHealth = { ...capabilityHealth, proxyPort };
    const stub = await startProxyStub(proxyPort, expectedHealth, { body: untrustedCapabilities });
    try {
      const env = { ...baseEnv, CDP_PROXY_PORT: String(proxyPort), WEB_ACCESS_EDGE_PORT: String(proxyPort) };
      const child = spawnNode([checkDepsScript, '--browser', 'edge', '--mode', 'existing', '--no-probe', '--json'], env);
      const code = await waitForExit(child, 10000);
      assert.equal(code, 0, `${child.stdoutText}\n${child.stderrText}`);
      const report = JSON.parse(child.stdoutText);
      assert.equal(report.status, 'ready');
      assert.equal(report.results?.[0]?.ready, true);
      assert.equal(report.results?.[0]?.reused, true);
      assert.deepEqual(report.results?.[0]?.capabilities, validCapabilities);
      assert.ok(!child.stdoutText.includes(injectedCapabilitySecret), '未知 capabilities 字段不得进入 JSON 输出');

      const healthIndex = stub.requests.findIndex((entry) => entry.method === 'GET' && entry.url === '/health');
      const capabilitiesIndex = stub.requests.findIndex((entry) => entry.method === 'GET' && entry.url === '/capabilities');
      assert.ok(healthIndex >= 0, 'check-deps 必须先读取 /health');
      assert.ok(capabilitiesIndex > healthIndex, 'ready 前必须完成 GET /capabilities');
      assert.equal(stub.requests.filter((entry) => entry.url === '/health').length, 1, '复用现有 Proxy 不得启动竞争进程');
      assert.equal(stub.listening, true);
      return { requestOrder: ['/health', '/capabilities'], capabilities: validCapabilities, reused: true };
    } finally {
      await new Promise((resolve) => stub.close(resolve));
    }
  });

  await runTest('check-deps-whitelists-tab-claim-capabilities-when-present', async () => {
    const proxyPort = await freePort();
    const expectedHealth = { ...capabilityHealth, proxyPort };
    const tabClaim = {
      enabled: true,
      candidates: 'GET /v2/tabs/candidates',
      claim: 'POST /v2/tabs/claim',
      release: 'POST /v2/tabs/{targetId}/release',
      secret: 'must-not-pass-through',
    };
    const stub = await startProxyStub(proxyPort, expectedHealth, {
      body: { ...validCapabilities, tabClaim, unknown: 'must-not-pass-through' },
    });
    try {
      const env = { ...baseEnv, CDP_PROXY_PORT: String(proxyPort), WEB_ACCESS_EDGE_PORT: String(proxyPort) };
      const child = spawnNode([checkDepsScript, '--browser', 'edge', '--mode', 'existing', '--no-probe', '--json'], env);
      const code = await waitForExit(child, 10000);
      assert.equal(code, 0, `${child.stdoutText}\n${child.stderrText}`);
      const report = JSON.parse(child.stdoutText);
      assert.deepEqual(report.results?.[0]?.capabilities?.tabClaim, {
        enabled: true,
        candidates: 'GET /v2/tabs/candidates',
        claim: 'POST /v2/tabs/claim',
        release: 'POST /v2/tabs/{targetId}/release',
      });
      assert.ok(!child.stdoutText.includes('must-not-pass-through'));
      assert.equal(report.results?.[0]?.capabilities?.userTabsVisible, false);
      return { tabClaimWhitelisted: true, unknownFieldsRemoved: true, userTabsVisible: false };
    } finally {
      await new Promise((resolve) => stub.close(resolve));
    }
  });

  await runTest('managed-and-existing-brokers-run-on-independent-ports', async () => {
    const mock = await startMockCdpServer('edge');
    let existing = null;
    let managed = null;
    try {
      existing = await startIsolatedProxy(mock, { WEB_ACCESS_PROFILE_MODE: 'existing' });
      managed = await startIsolatedProxy(mock, { WEB_ACCESS_PROFILE_MODE: 'managed' });
      const [existingHealth, managedHealth] = await Promise.all([
        waitForHealth(existing.port),
        waitForHealth(managed.port),
      ]);
      assert.notEqual(existing.port, managed.port);
      assert.equal(existingHealth.profileMode, 'existing');
      assert.equal(managedHealth.profileMode, 'managed');
      assert.equal(existingHealth.proxyPort, existing.port);
      assert.equal(managedHealth.proxyPort, managed.port);
      const managedCapabilities = await getJson(managed.base, '/capabilities');
      assert.equal(managedCapabilities.body.userTabsVisible, false);
      assert.equal(managedCapabilities.body.tabClaim.enabled, false);
      const task = await createTask(managed.base);
      const candidates = await getJson(managed.base, '/v2/tabs/candidates?host=user-existing.test', task.taskToken);
      assertError(candidates, 403, 'CLAIM_DISABLED_IN_MANAGED_MODE');
      return { existingPort: existing.port, managedPort: managed.port, simultaneous: true, managedClaimDisabled: true };
    } finally {
      if (managed) await stopIsolatedProxy(managed);
      if (existing) await stopIsolatedProxy(existing);
      await mock.close();
    }
  });

  await runTest('existing-mode-safely-migrates-verified-old-managed-broker', async () => {
    const mock = await startMockCdpServer('edge');
    const oldManaged = await startIsolatedProxy(mock, { WEB_ACCESS_PROFILE_MODE: 'managed' });
    try {
      const oldHealth = await getHealth(oldManaged.port);
      assert.equal(oldHealth.profileMode, 'managed');
      assert.equal(oldHealth.proxyPort, oldManaged.port);
      assert.equal(oldHealth.activeTasks, 0);
      assert.equal(oldHealth.sessions, 0);
      assert.equal(oldHealth.managedTabs, 0);

      const env = {
        ...baseEnv,
        CDP_PROXY_PORT: String(oldManaged.port),
        WEB_ACCESS_EDGE_PORT: String(oldManaged.port),
      };
      const statusCheck = spawnNode([
        checkDepsScript,
        '--browser', 'edge',
        '--mode', 'existing',
        '--status-only',
        '--no-probe',
        '--json',
      ], env);
      await waitForExit(statusCheck, 10000);
      const statusReport = JSON.parse(statusCheck.stdoutText);
      assert.equal(statusReport.results?.[0]?.status, 'managed_proxy_migration_available');
      assert.equal((await getHealth(oldManaged.port)).pid, oldHealth.pid, 'status-only must leave the old Broker running');

      const migration = spawnNode([
        checkDepsScript,
        '--browser', 'edge',
        '--mode', 'existing',
        '--no-probe',
        '--json',
      ], env);
      assert.equal(await waitForExit(migration, 30000), 0, `${migration.stdoutText}\n${migration.stderrText}`);
      const report = JSON.parse(migration.stdoutText);
      const migratedHealth = await waitUntil(async () => {
        const health = await getHealth(oldManaged.port);
        return health?.profileMode === 'existing' ? health : null;
      }, 'existing Broker after safe migration');
      assert.equal(report.results?.[0]?.status, 'ready');
      assert.equal(migratedHealth.proxyPort, oldManaged.port);
      assert.notEqual(migratedHealth.pid, oldHealth.pid);
      return { statusOnlyPreservedOldBroker: true, verifiedManagedBrokerReplaced: true, newMode: 'existing' };
    } finally {
      await stopIsolatedProxy(oldManaged);
      await mock.close();
    }
  });

  const capabilityFailureScenarios = [
    {
      name: 'missing-endpoint',
      response: null,
      expectedCapabilities: null,
      expectedStatus: 'capabilities_unavailable',
    },
    {
      name: 'non-json-response',
      response: { contentType: 'text/plain', rawBody: 'not-json' },
      expectedCapabilities: null,
      expectedStatus: 'capabilities_unavailable',
    },
    {
      name: 'json-with-wrong-content-type',
      response: { contentType: 'text/plain', rawBody: JSON.stringify(untrustedCapabilities) },
      expectedCapabilities: null,
      expectedStatus: 'capabilities_unavailable',
    },
    {
      name: 'http-error-with-valid-looking-json',
      response: { status: 500, body: untrustedCapabilities },
      expectedCapabilities: null,
      expectedStatus: 'capabilities_unavailable',
    },
    {
      name: 'oversized-json-response',
      response: { rawBody: JSON.stringify({ ...untrustedCapabilities, padding: 'x'.repeat(70 * 1024) }) },
      expectedCapabilities: null,
      expectedStatus: 'capabilities_unavailable',
    },
    {
      name: 'protocol-version-mismatch',
      response: { body: { ...untrustedCapabilities, protocolVersion: 1 } },
      expectedCapabilities: { ...validCapabilities, protocolVersion: 1 },
      expectedStatus: 'capabilities_mismatch',
    },
  ];
  for (const scenario of capabilityFailureScenarios) {
    await runTest(`check-deps-capabilities-${scenario.name}-fails-closed`, async () => {
      const proxyPort = await freePort();
      const expectedHealth = { ...capabilityHealth, proxyPort };
      const stub = await startProxyStub(proxyPort, expectedHealth, scenario.response);
      try {
        const env = { ...baseEnv, CDP_PROXY_PORT: String(proxyPort), WEB_ACCESS_EDGE_PORT: String(proxyPort) };
        const child = spawnNode([checkDepsScript, '--browser', 'edge', '--mode', 'existing', '--no-probe', '--json'], env);
        const code = await waitForExit(child, 10000);
        assert.equal(code, 1, `${child.stdoutText}\n${child.stderrText}`);
        const report = JSON.parse(child.stdoutText);
        const result = report.results?.[0];
        assert.equal(report.ok, false, JSON.stringify(report));
        assert.equal(result?.ok, false, JSON.stringify(result));
        assert.equal(result?.ready, false, JSON.stringify(result));
        assert.equal(result?.status, scenario.expectedStatus);
        assert.ok(Object.hasOwn(result || {}, 'capabilities'), '失败 result 也必须记录 capabilities 握手结果');
        assert.deepEqual(result.capabilities, scenario.expectedCapabilities);
        assert.ok(!child.stdoutText.includes(injectedCapabilitySecret), '失败结果也不得透传 capabilities 未知字段');
        assert.ok(stub.requests.some((entry) => entry.method === 'GET' && entry.url === '/capabilities'));

        await delay(150);
        assert.equal(stub.requests.filter((entry) => entry.url === '/health').length, 1, 'capabilities 失败不得启动第二个 Proxy');
        assert.equal(stub.listening, true, 'capabilities 失败不得停止或覆盖现有 Proxy');
        const preserved = await request(`http://127.0.0.1:${proxyPort}/health`);
        assert.equal(preserved.status, 200);
        assert.deepEqual(preserved.body, expectedHealth);
        return { scenario: scenario.name, failedClosed: true, existingProxyPreserved: true };
      } finally {
        await new Promise((resolve) => stub.close(resolve));
      }
    });
  }

  if (!(await getHealth(edgeProxyPort))) {
    edgeProxyChild = spawnNode([proxyScript, '--browser', 'edge'], baseEnv);
    edgeHealth = await waitForHealth(edgeProxyPort);
  }
  if (!(await getHealth(chromeProxyPort))) {
    chromeProxyChild = spawnNode([proxyScript, '--browser', 'chrome'], { ...baseEnv, CDP_PROXY_PORT: String(chromeProxyPort) });
    chromeHealth = await waitForHealth(chromeProxyPort);
  }

  await runTest('protocol-capabilities-and-http-guards', async () => {
    edgeHealth = await waitForHealth(edgeProxyPort);
    assert.equal(edgeHealth.protocolVersion, 2);
    assert.equal(edgeHealth.browser?.id, 'edge');
    const capabilities = await getJson(edgeBase, '/capabilities');
    assert.equal(capabilities.status, 200, JSON.stringify(capabilities.body));
    assert.equal(capabilities.body.protocolVersion, 2);

    const origin = await postJson(edgeBase, '/v2/tasks', {}, {
      key: nextKey('origin'),
      headers: { Origin: 'https://untrusted-page.test' },
    });
    assertStatus(origin, 403);
    assert.ok(!JSON.stringify(origin.body).includes('taskToken'));

    const host = await rawHostRequest(edgeProxyPort, 'untrusted-page.test');
    assertStatus(host, 403);
    return { protocolVersion: 2, originRejected: true, hostRejected: true };
  });

  await runTest('broker-download-validates-pdf-size-and-access-failures', async () => {
    const pdf = Buffer.from('%PDF-1.7\nlocal fixture');
    const mock = await startMockCdpServer('edge', {
      downloadFixtures: {
        '/ok': { bytes: pdf, finalUrl: 'https://publisher.test/final.pdf' },
        '/html': { error: 'not_pdf' },
        '/large': { error: 'too_large' },
        '/truncated': { error: 'incomplete' },
        '/unauthorized': { error: 'http_401' },
        '/forbidden': { error: 'http_403' },
        '/challenge': { error: 'http_418' },
      },
    });
    const instance = await startIsolatedProxy(mock);
    try {
      const task = await createTask(instance.base);
      const tab = await createTab(instance.base, task, 'https://publisher.test/article');
      const endpoint = `/v2/tabs/${encodeURIComponent(tab.targetId)}/download`;
      const valid = await postJson(instance.base, endpoint, {
        url: 'https://publisher.test/ok',
        timeoutMs: 5000,
        maxBytes: 1024,
      }, { token: task.taskToken });
      assertStatus(valid, 200);
      assert.deepEqual(valid.raw, pdf);
      assert.equal(valid.headers.get('x-download-bytes'), String(pdf.length));
      assert.equal(valid.headers.get('x-download-sha256'), crypto.createHash('sha256').update(pdf).digest('hex'));
      assert.equal(decodeURIComponent(valid.headers.get('x-download-final-url')), 'https://publisher.test/final.pdf');

      const wrongHost = await postJson(instance.base, endpoint, {
        url: 'https://unconfirmed.test/paper.pdf',
      }, { token: task.taskToken });
      assertError(wrongHost, 403, 'DOWNLOAD_HOST_NOT_ALLOWED');

      for (const [pathname, expected] of [
        ['/html', 'not_pdf'],
        ['/large', 'too_large'],
        ['/truncated', 'incomplete'],
        ['/unauthorized', 'auth_required'],
        ['/forbidden', 'access_denied'],
        ['/challenge', 'challenge'],
      ]) {
        const failed = await postJson(instance.base, endpoint, {
          url: `https://publisher.test${pathname}`,
          timeoutMs: 5000,
          maxBytes: 1024,
        }, { token: task.taskToken });
        assertError(failed, 422, expected);
      }
      const completed = await taskTransition(instance.base, task, 'complete', { keep: false });
      assertStatus(completed, 200);
      return { pdfBytes: pdf.length, rejectedNonPdf: true, rejectedUnconfirmedHost: true, categorizedFailures: 6 };
    } finally {
      await stopIsolatedProxy(instance);
      await mock.close();
    }
  });

  await runTest('legacy-routes-disabled', async () => {
    const probes = [
      await getJson(edgeBase, '/targets'),
      await postJson(edgeBase, '/new', { url: 'https://example.test/' }, { key: nextKey('legacy') }),
      await getJson(edgeBase, '/info?target=guessed-target'),
    ];
    for (const probe of probes) {
      assertError(probe, 410, 'LEGACY_API_DISABLED');
      assert.match(JSON.stringify(probe.body), /migration/i);
    }
    return { routes: ['/targets', '/new', '/info'], status: 410 };
  });

  await runTest('task-token-and-idempotency-contract', async () => {
    const missingKey = await postJson(edgeBase, '/v2/tasks', {}, { key: null });
    assertStatus(missingKey, 400, 428);

    const key = nextKey('task-replay');
    const first = await createTask(edgeBase, key);
    const replay = await postJson(edgeBase, '/v2/tasks', {}, { key });
    assertStatus(replay, 200, 201);
    assert.equal(replay.body.taskId, first.taskId);
    assert.equal(replay.body.taskToken, first.taskToken);

    const tabKey = nextKey('tab-replay');
    const tab = await createTab(edgeBase, first, 'https://example.test/idempotent', tabKey);
    const same = await postJson(edgeBase, '/v2/tabs', { url: 'https://example.test/idempotent' }, {
      token: first.taskToken,
      key: tabKey,
    });
    assert.equal(same.status, tab.response.status);
    assert.equal(same.body.targetId, tab.targetId);
    const conflict = await postJson(edgeBase, '/v2/tabs', { url: 'https://example.test/different' }, {
      token: first.taskToken,
      key: tabKey,
    });
    assertStatus(conflict, 409);
    assert.ok(!JSON.stringify(conflict.body).includes(first.taskToken));
    return { tokenBytes: tokenBytes(first.taskToken), replayedTask: first.taskId, replayedTarget: tab.targetId };
  });

  await runTest('tab-candidates-apply-narrow-filters-hide-private-tabs-and-redact-urls', async () => {
    const target = edgeMock.targets.get('edge-user-target');
    target.title = 'Existing Publisher Article';
    target.url = 'https://user-existing.test/article/path?session-secret=private#section';
    const task = await createTask(edgeBase);
    const otherTask = await createTask(edgeBase);
    const privateTab = await createTab(edgeBase, otherTask, 'https://user-existing.test/private-task-page');
    const ownedTab = await createTab(edgeBase, task, 'https://user-existing.test/current-task-page');
    const unaccountedPopupId = 'unaccounted-popup-of-other-task';
    addMockPage(edgeMock, unaccountedPopupId, 'https://user-existing.test/private-popup', 'Private popup', {
      openerId: privateTab.targetId,
    });
    addMockPage(edgeMock, 'internal-chrome-page', 'chrome://settings/', 'Settings');
    addMockPage(edgeMock, 'internal-broker-page', `http://127.0.0.1:${edgeProxyPort}/health`, 'Broker health');
    addMockPage(edgeMock, 'internal-old-edge-port', 'http://127.0.0.1:3456/health', 'Legacy Broker health');
    addMockPage(edgeMock, 'internal-managed-edge-port', 'http://127.0.0.1:3458/health', 'Managed Broker health');

    const candidates = await getJson(edgeBase, '/v2/tabs/candidates?host=user-existing.test', task.taskToken);
    assert.equal(candidates.status, 200, JSON.stringify(candidates.body));
    const userCandidate = candidates.body.find((item) => item.targetId === 'edge-user-target');
    assert.ok(userCandidate, JSON.stringify(candidates.body));
    assert.equal(userCandidate.claimable, true);
    assert.equal(userCandidate.busyReason, null);
    assert.equal(userCandidate.ownedByCurrentTask, false);
    assert.equal(userCandidate.url, 'https://user-existing.test/article/path');
    assert.ok(!JSON.stringify(candidates.body).includes('session-secret'));
    assert.ok(!candidates.body.some((item) => item.targetId === privateTab.targetId));
    assert.ok(!candidates.body.some((item) => item.targetId === unaccountedPopupId));
    assert.ok(!candidates.body.some((item) => item.targetId.startsWith('internal-')));
    const owned = candidates.body.find((item) => item.targetId === ownedTab.targetId);
    assert.equal(owned?.claimable, false);
    assert.equal(owned?.busyReason, 'owned_by_current_task');
    assert.equal(owned?.ownedByCurrentTask, true);

    const privatePopupClaim = await claimTab(edgeBase, task, unaccountedPopupId, 'https://user-existing.test');
    assertError(privatePopupClaim, 404, 'TARGET_NOT_FOUND');

    const completedOtherTask = await taskTransition(edgeBase, otherTask, 'complete', { keep: false });
    assert.equal(completedOtherTask.status, 200, JSON.stringify(completedOtherTask.body));
    const terminalPopupId = 'unaccounted-popup-of-terminal-task';
    addMockPage(edgeMock, terminalPopupId, 'https://user-existing.test/late-popup', 'Late private popup', {
      openerId: privateTab.targetId,
    });
    const afterCompletion = await getJson(edgeBase, '/v2/tabs/candidates?host=user-existing.test', task.taskToken);
    assert.equal(afterCompletion.status, 200, JSON.stringify(afterCompletion.body));
    assert.ok(!afterCompletion.body.some((item) => item.targetId === terminalPopupId));
    const terminalPopupClaim = await claimTab(edgeBase, task, terminalPopupId, 'https://user-existing.test');
    assertError(terminalPopupClaim, 404, 'TARGET_NOT_FOUND');

    for (const query of ['', '?host=', '?urlIncludes=ht', '?titleIncludes=https']) {
      const result = await getJson(edgeBase, `/v2/tabs/candidates${query}`, task.taskToken);
      assertError(result, 400, 'FILTER_TOO_BROAD');
    }
    return {
      candidateRedacted: true,
      privatePagesHidden: true,
      unaccountedPopupHidden: true,
      terminalOpenerPopupHidden: true,
      protectedPagesHidden: true,
      broadFiltersRejected: true,
    };
  });

  await runTest('claim-requires-origin-redacts-url-and-prevents-cross-task-races', async () => {
    const targetId = 'claim-race-target';
    const rawUrl = 'https://claim.example.test/article?secret=query-value#private-fragment';
    addMockPage(edgeMock, targetId, rawUrl, 'Claimable article');
    addMockPage(edgeMock, 'claim-internal-protocol', 'chrome://settings/', 'Internal settings');
    for (const [internalId, port] of [
      ['claim-internal-existing-broker', 3456],
      ['claim-internal-chrome-broker', 3457],
      ['claim-internal-managed-broker', 3458],
      ['claim-internal-cdp', edgeMock.port],
    ]) {
      addMockPage(edgeMock, internalId, `http://127.0.0.1:${port}/health`, 'Broker health');
    }
    const taskA = await createTask(edgeBase);
    const taskB = await createTask(edgeBase);
    const missingOrigin = await postJson(edgeBase, '/v2/tabs/claim', { targetId }, {
      token: taskA.taskToken,
      key: nextKey('claim-missing-origin'),
    });
    assertError(missingOrigin, 400, 'EXPECTED_ORIGIN_REQUIRED');
    const protocolPage = await claimTab(edgeBase, taskA, 'claim-internal-protocol', 'https://settings.example.test');
    assertError(protocolPage, 403, 'TARGET_URL_FORBIDDEN');
    for (const targetId of [
      'claim-internal-existing-broker',
      'claim-internal-chrome-broker',
      'claim-internal-managed-broker',
      'claim-internal-cdp',
    ]) {
      const protectedPage = await claimTab(edgeBase, taskA, targetId, 'http://127.0.0.1');
      assertError(protectedPage, 403, 'TARGET_URL_FORBIDDEN');
    }
    const changedIdentity = await claimTab(edgeBase, taskA, targetId, 'https://other.example.test');
    assertError(changedIdentity, 409, 'TARGET_IDENTITY_CHANGED');

    const [claimA, claimB] = await Promise.all([
      claimTab(edgeBase, taskA, targetId, 'https://claim.example.test'),
      claimTab(edgeBase, taskB, targetId, 'https://claim.example.test'),
    ]);
    const claims = [claimA, claimB];
    const winnerIndex = claims.findIndex((result) => result.status === 200);
    assert.notEqual(winnerIndex, -1, JSON.stringify(claims.map((result) => result.body)));
    const loser = claims[1 - winnerIndex];
    assertError(loser, 409, 'TARGET_ALREADY_CLAIMED');
    const winner = winnerIndex === 0 ? taskA : taskB;
    const loserTask = winner === taskA ? taskB : taskA;
    const claimed = claims[winnerIndex];
    assert.equal(claimed.body.kind, 'claimed');
    assert.equal(claimed.body.origin, 'https://claim.example.test');
    assert.equal(claimed.body.url, 'https://claim.example.test/article');
    assert.ok(!JSON.stringify(claimed.body).includes('secret=query-value'));
    assert.ok(!JSON.stringify(claimed.body).includes('private-fragment'));
    const state = await getJson(edgeBase, `/v2/tabs/${encodeURIComponent(targetId)}`, winner.taskToken);
    assert.equal(state.body.kind, 'claimed');
    assert.equal(state.body.origin, 'claimed');
    assert.equal(state.body.rootKind, 'claimed');
    assert.equal(state.body.url, 'https://claim.example.test/article');
    const privateRead = await getJson(edgeBase, `/v2/tabs/${encodeURIComponent(targetId)}`, loserTask.taskToken);
    assertError(privateRead, 404, 'TARGET_NOT_FOUND');
    const secondClaim = await claimTab(edgeBase, loserTask, targetId, 'https://claim.example.test');
    assertError(secondClaim, 409, 'TARGET_ALREADY_CLAIMED');
    const deleteAttempt = await request(`${edgeBase}/v2/tabs/${encodeURIComponent(targetId)}`, {
      method: 'DELETE',
      headers: jsonHeaders({ token: winner.taskToken, key: nextKey('claimed-delete') }),
      body: '{}',
    });
    assertError(deleteAttempt, 403, 'CLAIMED_TAB_CLOSE_FORBIDDEN');
    assert.ok(edgeMock.targets.has(targetId), 'claimed page DELETE must preserve the browser page');

    const release = await postJson(edgeBase, `/v2/tabs/${encodeURIComponent(targetId)}/release`, {}, {
      token: winner.taskToken,
      key: nextKey('claimed-release'),
    });
    assert.equal(release.status, 200, JSON.stringify(release.body));
    assert.deepEqual(release.body, { targetId, released: true, closed: false });
    assert.ok(edgeMock.targets.has(targetId));
    assert.equal(edgeMock.sessionForTarget(targetId), null);
    return { winner: winner.taskId, concurrentLoserCode: 'TARGET_ALREADY_CLAIMED', redacted: true, releaseDidNotClose: true };
  });

  await runTest('claim-rechecks-origin-after-session-attach-and-detaches-on-change', async () => {
    let mock = null;
    let reads = 0;
    const targetId = 'claim-toctou-target';
    mock = await startMockCdpServer('edge', {
      afterGetTargetInfo: (info, requestedId) => {
        if (requestedId !== targetId || !info) return;
        reads++;
        if (reads === 1) mock.targets.get(targetId).url = 'https://changed-origin.example.test/article';
      },
    });
    mock.addPage(targetId, 'https://expected-origin.example.test/article', 'TOCTOU page');
    const instance = await startIsolatedProxy(mock);
    try {
      const task = await createTask(instance.base);
      const before = mock.commands.length;
      const claim = await claimTab(instance.base, task, targetId, 'https://expected-origin.example.test');
      assertError(claim, 409, 'TARGET_IDENTITY_CHANGED');
      const commands = mock.commands.slice(before);
      const attach = commands.findIndex((command) => command.method === 'Target.attachToTarget' && command.params.targetId === targetId);
      const detach = commands.findIndex((command) => command.method === 'Target.detachFromTarget');
      assert.ok(attach >= 0 && detach > attach, JSON.stringify(commands.map(({ method }) => method)));
      const tabs = await getJson(instance.base, '/v2/tabs', task.taskToken);
      assert.deepEqual(tabs.body, []);
      assert.ok(mock.targets.has(targetId));
      assert.equal(mock.sessionForTarget(targetId), null);
      assert.equal(mock.commands.some((command) => command.method === 'Target.closeTarget' && command.params.targetId === targetId), false);
      return { secondOriginCheck: true, detachedAfterMismatch: true, pagePreserved: true };
    } finally {
      await stopIsolatedProxy(instance);
      await mock.close();
    }
  });

  await runTest('created-tab-attaches-and-initializes-before-requested-navigation', async () => {
    const task = await createTask(edgeBase);
    const url = 'https://example.test/create-order';
    const before = edgeMock.commands.length;
    const tab = await createTab(edgeBase, task, url);
    const commands = edgeMock.commands.slice(before);
    const createIndex = commands.findIndex((command) => command.method === 'Target.createTarget');
    const attachIndex = commands.findIndex((command) => command.method === 'Target.attachToTarget' && command.params.targetId === tab.targetId);
    const navigateIndex = commands.findIndex((command) => command.method === 'Page.navigate' && command.params.url === url);
    const initialized = commands.filter((command) => command.sessionId && [
      'Page.enable', 'Runtime.enable', 'DOM.enable', 'Accessibility.enable',
    ].includes(command.method));
    assert.ok(createIndex >= 0 && attachIndex > createIndex && navigateIndex > attachIndex, JSON.stringify(commands));
    assert.equal(commands[createIndex].params.url, 'about:blank');
    assert.equal(initialized.length, 4, JSON.stringify(commands));
    assert.ok(initialized.every((command) => commands.indexOf(command) < navigateIndex), JSON.stringify(commands));
    assert.equal(edgeMock.targets.get(tab.targetId)?.url, url);
    return { createUrl: 'about:blank', attachedBeforeNavigate: true, initializedBeforeNavigate: true };
  });

  await runTest('task-tab-isolation-popup-and-browser-scope', async () => {
    const connectionsBefore = edgeMock.totalConnections;
    const taskA = await createTask(edgeBase);
    const taskB = await createTask(edgeBase);
    const [tabA, tabB] = await Promise.all([
      createTab(edgeBase, taskA, 'https://example.test/task-a'),
      createTab(edgeBase, taskB, 'https://example.test/task-b'),
    ]);

    const tabsA = await listTabs(edgeBase, taskA);
    const tabsB = await listTabs(edgeBase, taskB);
    assert.deepEqual(tabsA.map((tab) => tab.targetId), [tabA.targetId]);
    assert.deepEqual(tabsB.map((tab) => tab.targetId), [tabB.targetId]);
    assert.ok(!tabsA.some((tab) => tab.targetId === 'edge-user-target'), '用户已有 tab 不得枚举');

    const crossRead = await getJson(edgeBase, `/v2/tabs/${encodeURIComponent(tabA.targetId)}/snapshot`, taskB.taskToken);
    assert.equal(crossRead.status, 404, JSON.stringify(crossRead.body));
    const crossBrowser = await getJson(chromeBase, '/v2/tabs', taskA.taskToken);
    assertStatus(crossBrowser, 401, 404);

    const popupId = edgeMock.createPopup(tabA.targetId);
    const popupTabs = await waitUntil(async () => {
      const tabs = await listTabs(edgeBase, taskA);
      return tabs.some((tab) => tab.targetId === popupId) ? tabs : null;
    }, 'popup 继承 task');
    assert.ok(popupTabs.some((tab) => tab.targetId === popupId));
    assert.ok(!(await listTabs(edgeBase, taskB)).some((tab) => tab.targetId === popupId));
    assert.equal(edgeMock.totalConnections, connectionsBefore, '任务隔离操作不得重建既有 CDP WebSocket');
    return { taskATabs: popupTabs.map((tab) => tab.targetId), taskBTabs: [tabB.targetId], cdpWebSocketsReused: true };
  });

  await runTest('popup-lineage-reconciles-and-late-popups-follow-complete-policy', async () => {
    const reconciledTask = await createTask(edgeBase);
    const reconciledTab = await createTab(edgeBase, reconciledTask, 'https://example.test/popup-reconcile');
    const hiddenParent = edgeMock.createPopup(reconciledTab.targetId, 'https://popup.test/hidden-parent', { emitEvent: false });
    const hiddenChild = edgeMock.createPopup(hiddenParent, 'https://popup.test/hidden-child', { emitEvent: false });
    const reconciledComplete = await taskTransition(edgeBase, reconciledTask, 'complete', { keep: false });
    assert.equal(reconciledComplete.status, 200, JSON.stringify(reconciledComplete.body));
    await waitUntil(() => !edgeMock.targets.has(hiddenParent) && !edgeMock.targets.has(hiddenChild), 'complete 对账并关闭嵌套 popup');

    const lateTask = await createTask(edgeBase);
    const lateTab = await createTab(edgeBase, lateTask, 'https://example.test/popup-late');
    const lateParent = edgeMock.createPopup(lateTab.targetId, 'https://popup.test/late-parent', { delayMs: 75 });
    const lateChild = edgeMock.createPopup(lateParent, 'https://popup.test/late-child', { delayMs: 125 });
    const lateComplete = await taskTransition(edgeBase, lateTask, 'complete', { keep: false });
    assert.equal(lateComplete.status, 200, JSON.stringify(lateComplete.body));
    await waitUntil(() => !edgeMock.targets.has(lateParent) && !edgeMock.targets.has(lateChild), '终态墓碑关闭晚到 popup', 3000);
    return { reconciledNested: true, lateNestedClosed: true };
  });

  await runTest('claimed-tab-popups-survive-delete-and-handoff-resume-complete', async () => {
    const target = edgeMock.targets.get('edge-user-target');
    target.title = 'Claimed article for handoff';
    target.url = 'https://handoff-claim.example.test/article?private=query#section';
    const task = await createTask(edgeBase);
    const claim = await claimTab(edgeBase, task, target.targetId, 'https://handoff-claim.example.test');
    assert.equal(claim.status, 200, JSON.stringify(claim.body));
    const rootState = await getJson(edgeBase, `/v2/tabs/${encodeURIComponent(target.targetId)}`, task.taskToken);
    assert.equal(rootState.body.kind, 'claimed');
    assert.equal(rootState.body.rootKind, 'claimed');

    const popupId = edgeMock.createPopup(target.targetId, 'https://handoff-claim.example.test/popup?private=popup');
    await waitUntil(async () => {
      const tabs = await listTabs(edgeBase, task);
      return tabs.some((tab) => tab.targetId === popupId) ? tabs : null;
    }, 'claimed popup adoption');
    const popupState = await getJson(edgeBase, `/v2/tabs/${encodeURIComponent(popupId)}`, task.taskToken);
    assert.equal(popupState.body.kind, 'popup');
    assert.equal(popupState.body.rootKind, 'claimed');
    for (const targetId of [target.targetId, popupId]) {
      const deleted = await request(`${edgeBase}/v2/tabs/${encodeURIComponent(targetId)}`, {
        method: 'DELETE',
        headers: jsonHeaders({ token: task.taskToken, key: nextKey('claimed-popup-delete') }),
        body: '{}',
      });
      assertError(deleted, 403, 'CLAIMED_TAB_CLOSE_FORBIDDEN');
    }

    const handoff = await taskTransition(edgeBase, task, 'handoff', { targetId: target.targetId });
    assert.equal(handoff.status, 200, JSON.stringify(handoff.body));
    const resume = await taskTransition(edgeBase, task, 'resume');
    assert.equal(resume.status, 200, JSON.stringify(resume.body));
    assert.ok(resume.body.targetIds.includes(target.targetId));
    assert.ok(resume.body.targetIds.includes(popupId));
    const before = edgeMock.commands.length;
    const complete = await taskTransition(edgeBase, task, 'complete', { keep: false });
    assert.equal(complete.status, 200, JSON.stringify(complete.body));
    assert.equal(complete.body.closed, 0);
    assert.equal(complete.body.released, 2);
    assert.ok(edgeMock.targets.has(target.targetId));
    assert.ok(edgeMock.targets.has(popupId));
    assert.equal(edgeMock.commands.slice(before).filter((command) =>
      command.method === 'Target.closeTarget' && [target.targetId, popupId].includes(command.params.targetId)).length, 0);
    assert.equal(edgeMock.sessionForTarget(target.targetId), null);
    assert.equal(edgeMock.sessionForTarget(popupId), null);
    return { handoffResumeComplete: true, claimedTabsReleased: 2, claimedPagesClosed: 0 };
  });

  await runTest('claimed-popup-created-during-complete-lock-is-never-closed', async () => {
    const delays = {};
    const raceMock = await startMockCdpServer('edge', { commandDelays: delays });
    const raceProxy = await startIsolatedProxy(raceMock);
    try {
      const target = raceMock.targets.get('edge-user-target');
      target.url = 'https://complete-race.example.test/article';
      const task = await createTask(raceProxy.base);
      const claim = await claimTab(raceProxy.base, task, target.targetId, 'https://complete-race.example.test');
      assert.equal(claim.status, 200, JSON.stringify(claim.body));

      delays['Target.getTargets'] = 500;
      const before = raceMock.commands.filter((command) => command.method === 'Target.getTargets').length;
      const completion = taskTransition(raceProxy.base, task, 'complete', { keep: false });
      await waitUntil(() => raceMock.commands.filter((command) => command.method === 'Target.getTargets').length > before,
        'complete popup reconciliation');
      const popupId = raceMock.createPopup(target.targetId, 'https://complete-race.example.test/popup');
      const complete = await completion;
      assert.equal(complete.status, 200, JSON.stringify(complete.body));
      assert.equal(complete.body.closed, 0);
      assert.equal(complete.body.released, 1);
      await delay(100);
      assert.ok(raceMock.targets.has(target.targetId));
      assert.ok(raceMock.targets.has(popupId));
      assert.equal(raceMock.commands.some((command) =>
        command.method === 'Target.closeTarget' && [target.targetId, popupId].includes(command.params.targetId)), false);
      return { completionLockRace: true, claimedRootPreserved: true, latePopupPreserved: true };
    } finally {
      await stopIsolatedProxy(raceProxy);
      await raceMock.close();
    }
  });

  await runTest('resume-explains-when-no-created-or-claimed-page-remains', async () => {
    const task = await createTask(edgeBase);
    const tab = await createTab(edgeBase, task, 'https://example.test/resume-release');
    const handoff = await taskTransition(edgeBase, task, 'handoff', { targetId: tab.targetId });
    assert.equal(handoff.status, 200, JSON.stringify(handoff.body));
    const release = await postJson(edgeBase, `/v2/tabs/${encodeURIComponent(tab.targetId)}/release`, {}, {
      token: task.taskToken,
      key: nextKey('resume-release'),
    });
    assert.deepEqual(release.body, { targetId: tab.targetId, released: true, closed: false });
    const resume = await taskTransition(edgeBase, task, 'resume');
    assertError(resume, 409, 'NO_OWNED_TABS');
    assert.equal(
      resume.body.message,
      'No task-owned created or claimed tab or popup remains open to resume.',
    );
    return { releasedDuringHandoff: true, resumeMessageClear: true };
  });

  await runTest('cross-process-handoff-resume-keeps-token-in-private-temp-state', async () => {
    const mock = await startMockCdpServer('edge');
    const instance = await startIsolatedProxy(mock);
    const stateDirectory = fs.mkdtempSync(path.join(os.tmpdir(), 'web-access-task-state-'));
    const statePath = path.join(stateDirectory, 'task-state.json');
    const workerScript = `
import fs from 'node:fs';
import crypto from 'node:crypto';

const [phase, base, statePath] = process.argv.slice(1);

function requireState(condition) {
  if (!condition) throw new Error('cross-process task state phase failed');
}

async function post(pathname, body, taskToken = null) {
  const headers = {
    'Content-Type': 'application/json',
    'Idempotency-Key': crypto.randomUUID(),
  };
  if (taskToken) headers.Authorization = 'Bearer ' + taskToken;
  const response = await fetch(base + pathname, {
    method: 'POST',
    headers,
    body: JSON.stringify(body),
  });
  let responseBody = {};
  try { responseBody = await response.json(); }
  catch {}
  return { status: response.status, body: responseBody };
}

async function main() {
  if (phase === 'create-handoff') {
    const createdTask = await post('/v2/tasks', {});
    requireState([200, 201].includes(createdTask.status));
    requireState(typeof createdTask.body.taskId === 'string');
    requireState(typeof createdTask.body.taskToken === 'string');
    const createdTab = await post('/v2/tabs', {
      url: 'https://cross-process-handoff.example.test/session',
    }, createdTask.body.taskToken);
    requireState([200, 201].includes(createdTab.status));
    requireState(typeof createdTab.body.targetId === 'string');
    fs.writeFileSync(statePath, JSON.stringify({
      taskId: createdTask.body.taskId,
      taskToken: createdTask.body.taskToken,
      targetId: createdTab.body.targetId,
    }), { flag: 'wx', mode: 0o600 });
    const handoff = await post(
      '/v2/tasks/' + encodeURIComponent(createdTask.body.taskId) + '/handoff',
      { targetId: createdTab.body.targetId },
      createdTask.body.taskToken,
    );
    requireState(handoff.status === 200 && handoff.body.state === 'handoff');
    return;
  }

  if (phase === 'resume-complete') {
    const task = JSON.parse(fs.readFileSync(statePath, 'utf8'));
    requireState(Object.keys(task).sort().join(',') === 'targetId,taskId,taskToken');
    const resumed = await post(
      '/v2/tasks/' + encodeURIComponent(task.taskId) + '/resume',
      {},
      task.taskToken,
    );
    requireState(resumed.status === 200 && resumed.body.snapshotRequired === true);
    requireState(resumed.body.targetIds.includes(task.targetId));
    const completed = await post(
      '/v2/tasks/' + encodeURIComponent(task.taskId) + '/complete',
      { keep: false },
      task.taskToken,
    );
    requireState(completed.status === 200 && completed.body.state === 'completed');
    fs.unlinkSync(statePath);
    requireState(!fs.existsSync(statePath));
    return;
  }

  requireState(false);
}

main().catch(() => {
  process.stderr.write('cross-process task state phase failed');
  process.exitCode = 1;
});
`;

    const runPhase = async (phase) => {
      const child = spawnNode(
        ['--input-type=module', '--eval', workerScript, phase, instance.base, statePath],
        { ...process.env },
      );
      const code = await waitForExit(child, 15000);
      if (code !== 0) throw new Error('cross-process task state phase failed');
      if (child.stdoutText !== '' || child.stderrText !== '') {
        throw new Error('cross-process task state phase wrote output');
      }
    };

    try {
      await runPhase('create-handoff');
      if (!fs.existsSync(statePath)) throw new Error('private task state was not created');
      const taskState = JSON.parse(fs.readFileSync(statePath, 'utf8'));
      if (Object.keys(taskState).sort().join(',') !== 'targetId,taskId,taskToken') {
        throw new Error('private task state contains unexpected fields');
      }
      if (tokenBytes(taskState.taskToken) !== 32) throw new Error('private task token is invalid');

      await runPhase('resume-complete');
      if (fs.existsSync(statePath)) throw new Error('private task state was not deleted');
      if (fs.readdirSync(stateDirectory).length !== 0) throw new Error('private task state directory is not empty');
      await waitUntil(() => !mock.targets.has(taskState.targetId), 'completed cross-process task tab closed');
      if (!mock.targets.has('edge-user-target')) throw new Error('unrelated mock page was removed');
      return { independentProcesses: 2, lifecycle: 'create-handoff-resume-complete', tokenOutput: false, stateDeleted: true, unrelatedPagePreserved: true };
    } finally {
      await stopIsolatedProxy(instance);
      await mock.close();
      if (fs.existsSync(stateDirectory)) {
        const directoryStats = fs.lstatSync(stateDirectory);
        if (directoryStats.isSymbolicLink() || (directoryStats.attributes & 0x400)) {
          throw new Error('private task state directory became a reparse point');
        }
        const entries = fs.readdirSync(stateDirectory);
        if (entries.some((entry) => entry !== path.basename(statePath))) {
          throw new Error('private task state directory contains unexpected files');
        }
        if (fs.existsSync(statePath)) {
          const stateStats = fs.lstatSync(statePath);
          if (!stateStats.isFile() || stateStats.isSymbolicLink() || (stateStats.attributes & 0x400) || stateStats.nlink > 1) {
            throw new Error('private task state file is linked or has an unexpected type');
          }
          fs.unlinkSync(statePath);
        }
        if (fs.readdirSync(stateDirectory).length !== 0) {
          throw new Error('private task state directory is not empty after file cleanup');
        }
        fs.rmdirSync(stateDirectory);
      }
      if (fs.existsSync(stateDirectory)) throw new Error('private task state directory was not removed');
    }
  });

  await runTest('handoff-resume-complete-and-wait-cancellation', async () => {
    const task = await createTask(edgeBase);
    const tab = await createTab(edgeBase, task, 'https://example.test/handoff');
    const firstSnapshot = await getSnapshot(edgeBase, task, tab.targetId);
    const oldRef = findNode(firstSnapshot, 'button', 'Submit').ref;

    const waitStarted = Date.now();
    const pendingWait = postJson(edgeBase, `/v2/tabs/${encodeURIComponent(tab.targetId)}/wait`, {
      text: 'never-appears',
      timeoutMs: 30000,
    }, { token: task.taskToken, key: nextKey('wait-cancel'), timeoutMs: 35000 });
    await delay(100);
    const busy = await doAction(edgeBase, task, tab.targetId, { action: 'click', ref: oldRef });
    assertError(busy, 409, 'TARGET_BUSY');

    const handoff = await taskTransition(edgeBase, task, 'handoff', { targetId: tab.targetId });
    assert.equal(handoff.status, 200, JSON.stringify(handoff.body));
    assert.equal(edgeMock.activeTargetId, tab.targetId);
    const cancelled = await pendingWait;
    assertStatus(cancelled, 409, 410, 499);
    assert.ok(Date.now() - waitStarted < 5000, 'handoff 应取消进行中的 wait');

    const blockedRead = await getJson(edgeBase, `/v2/tabs/${encodeURIComponent(tab.targetId)}/snapshot`, task.taskToken);
    assertStatus(blockedRead, 409);
    const blockedComplete = await taskTransition(edgeBase, task, 'complete', { keep: false });
    assertError(blockedComplete, 409, 'INVALID_TASK_STATE');
    assert.ok(edgeMock.targets.has(tab.targetId), 'handoff 期间 complete 不得关闭用户正在操作的 tab');
    const resume = await taskTransition(edgeBase, task, 'resume');
    assert.equal(resume.status, 200, JSON.stringify(resume.body));
    const staleAfterResume = await doAction(edgeBase, task, tab.targetId, { action: 'click', ref: oldRef });
    assertError(staleAfterResume, 409, 'STALE_REF');
    await getSnapshot(edgeBase, task, tab.targetId);

    const completeKey = nextKey('complete');
    const complete = await taskTransition(edgeBase, task, 'complete', { keep: false }, completeKey);
    assert.equal(complete.status, 200, JSON.stringify(complete.body));
    await waitUntil(() => !edgeMock.targets.has(tab.targetId), 'complete 关闭 task tab');
    const completeReplay = await taskTransition(edgeBase, task, 'complete', { keep: false }, completeKey);
    assert.equal(completeReplay.status, complete.status);
    assert.deepEqual(completeReplay.body, complete.body);
    const resumeCompleted = await taskTransition(edgeBase, task, 'resume');
    assertStatus(resumeCompleted, 409, 410);

    const keepTask = await createTask(edgeBase);
    const keptTab = await createTab(edgeBase, keepTask, 'https://example.test/keep');
    const keepComplete = await taskTransition(edgeBase, keepTask, 'complete', { keep: true });
    assert.equal(keepComplete.status, 200, JSON.stringify(keepComplete.body));
    assert.ok(edgeMock.targets.has(keptTab.targetId), 'keep=true 应释放而非关闭 tab');
    return { handoffTarget: tab.targetId, waitCancelledMs: Date.now() - waitStarted, completed: true, keptTarget: keptTab.targetId };
  });

  await runTest('handoff-activation-timeout-is-fail-closed', async () => {
    const timeoutMock = await startMockCdpServer('edge', { commandDelays: { 'Target.activateTarget': 250 } });
    const timeoutProxy = await startIsolatedProxy(timeoutMock, { CDP_COMMAND_TIMEOUT: '50' });
    try {
      const task = await createTask(timeoutProxy.base);
      const tab = await createTab(timeoutProxy.base, task, 'https://example.test/handoff-timeout');
      const handoff = await taskTransition(timeoutProxy.base, task, 'handoff', { targetId: tab.targetId });
      assertError(handoff, 504, 'UNKNOWN_RESULT');
      const state = await getJson(timeoutProxy.base, `/v2/tasks/${encodeURIComponent(task.taskId)}`, task.taskToken);
      assert.equal(state.status, 200, JSON.stringify(state.body));
      assert.equal(state.body.state, 'handoff');
      const blocked = await getJson(timeoutProxy.base, `/v2/tabs/${encodeURIComponent(tab.targetId)}/snapshot`, task.taskToken);
      assertError(blocked, 409, 'TASK_IN_HANDOFF');
      assert.equal(
        timeoutMock.commands.some((command) => command.method === 'Browser.getWindowForTarget'),
        false,
        'Target.activateTarget 超时后不应继续执行窗口恢复',
      );
      const resume = await taskTransition(timeoutProxy.base, task, 'resume');
      assert.equal(resume.status, 200, JSON.stringify(resume.body));
      return { unknownResult: true, stateAfterTimeout: state.body.state, readBlocked: true };
    } finally {
      await stopIsolatedProxy(timeoutProxy);
      await timeoutMock.close();
    }
  });

  await runTest('handoff-restores-minimized-window-and-ignores-focus-errors', async () => {
    const minimizedMock = await startMockCdpServer('edge', { windowState: 'minimized' });
    const minimizedProxy = await startIsolatedProxy(minimizedMock);
    try {
      const task = await createTask(minimizedProxy.base);
      const tab = await createTab(minimizedProxy.base, task, 'https://example.test/minimized-handoff');
      const handoff = await taskTransition(minimizedProxy.base, task, 'handoff', { targetId: tab.targetId });
      assert.equal(handoff.status, 200, JSON.stringify(handoff.body));
      assert.equal(handoff.body.state, 'handoff');
      assert.equal(handoff.body.windowFocused, null);
      assert.equal(minimizedMock.activeTargetId, tab.targetId);
      assert.equal(minimizedMock.windowState, 'normal', '最小化窗口应在 handoff 后恢复为 normal');
      assert.ok(minimizedMock.commands.some((command) => command.method === 'Browser.setWindowBounds'));

      const resume = await taskTransition(minimizedProxy.base, task, 'resume');
      assert.equal(resume.status, 200, JSON.stringify(resume.body));

      minimizedMock.setWindowState('maximized');
      const boundsBefore = minimizedMock.commands.filter((command) => command.method === 'Browser.setWindowBounds').length;
      const secondHandoff = await taskTransition(minimizedProxy.base, task, 'handoff', { targetId: tab.targetId });
      assert.equal(secondHandoff.status, 200, JSON.stringify(secondHandoff.body));
      assert.equal(minimizedMock.windowState, 'maximized', '已最大化窗口不应被改成 normal');
      const boundsAfter = minimizedMock.commands.filter((command) => command.method === 'Browser.setWindowBounds').length;
      assert.equal(boundsAfter, boundsBefore);
    } finally {
      await stopIsolatedProxy(minimizedProxy);
      await minimizedMock.close();
    }

    const errorMock = await startMockCdpServer('edge', {
      commandErrors: { 'Browser.getWindowForTarget': 'Browser window lookup unsupported' },
    });
    const errorProxy = await startIsolatedProxy(errorMock);
    try {
      const task = await createTask(errorProxy.base);
      const tab = await createTab(errorProxy.base, task, 'https://example.test/window-error-handoff');
      const handoff = await taskTransition(errorProxy.base, task, 'handoff', { targetId: tab.targetId });
      assert.equal(handoff.status, 200, JSON.stringify(handoff.body));
      assert.equal(handoff.body.state, 'handoff');
      assert.equal(errorMock.activeTargetId, tab.targetId);
      const blocked = await getJson(errorProxy.base, `/v2/tabs/${encodeURIComponent(tab.targetId)}/snapshot`, task.taskToken);
      assertError(blocked, 409, 'TASK_IN_HANDOFF');
      return { minimizedRestored: true, maximizedPreserved: true, windowErrorNonBlocking: true };
    } finally {
      await stopIsolatedProxy(errorProxy);
      await errorMock.close();
    }
  });

  await runTest('ax-snapshot-ref-generation-and-actions', async () => {
    const task = await createTask(edgeBase);
    const tab = await createTab(edgeBase, task, 'https://example.test/actions');
    const first = await getSnapshot(edgeBase, task, tab.targetId);
    assert.ok(first.nodes.length >= 4);
    const firstButtonRef = findNode(first, 'button', 'Submit').ref;
    const second = await getSnapshot(edgeBase, task, tab.targetId);
    assert.ok(second.generation > first.generation);
    const stale = await doAction(edgeBase, task, tab.targetId, { action: 'click', ref: firstButtonRef });
    assertError(stale, 409, 'STALE_REF');

    const cases = [
      { action: 'click', role: 'button', name: 'Submit' },
      { action: 'fill', role: 'textbox', name: 'Name', value: 'Alice' },
      { action: 'type', role: 'textbox', name: 'Name', value: ' B' },
      { action: 'press', role: 'textbox', name: 'Name', key: 'Tab' },
      { action: 'check', role: 'checkbox', name: 'Remember' },
      { action: 'uncheck', role: 'checkbox', name: 'Remember' },
      { action: 'select', role: 'combobox', name: 'Choice', values: ['two'] },
      { action: 'hover', role: 'button', name: 'Submit' },
    ];
    for (const testCase of cases) {
      const snapshot = await getSnapshot(edgeBase, task, tab.targetId);
      const node = findNode(snapshot, testCase.role, testCase.name);
      const action = await doAction(edgeBase, task, tab.targetId, { ...testCase, role: undefined, name: undefined, ref: node.ref });
      assert.equal(action.status, 200, `${testCase.action}: ${JSON.stringify(action.body)}`);
    }

    const redrawSnapshot = await getSnapshot(edgeBase, task, tab.targetId);
    const redrawRef = findNode(redrawSnapshot, 'button', 'Submit').ref;
    edgeMock.redraw(tab.targetId);
    await delay(25);
    const staleAfterRedraw = await doAction(edgeBase, task, tab.targetId, { action: 'click', ref: redrawRef });
    assertError(staleAfterRedraw, 409, 'STALE_REF');

    assert.ok(edgeMock.commands.some((command) => command.method === 'Accessibility.getFullAXTree'));
    assert.ok(edgeMock.commands.some((command) => command.method === 'DOM.resolveNode'));
    assert.ok(edgeMock.commands.some((command) => command.method === 'Input.dispatchMouseEvent'));
    assert.ok(edgeMock.commands.some((command) => command.method === 'Input.dispatchKeyEvent' || command.method === 'Input.insertText'));
    return { nodes: first.nodes.length, actions: cases.map((item) => item.action), staleRefChecked: true };
  });

  await runTest('wait-contract', async () => {
    const task = await createTask(edgeBase);
    const tab = await createTab(edgeBase, task, 'https://example.test/wait');
    const conditions = [
      { selector: '#ready', timeoutMs: 1000 },
      { text: 'Ready', timeoutMs: 1000 },
      { url: 'https://example.test/wait', timeoutMs: 1000 },
      { state: 'domcontentloaded', timeoutMs: 1000 },
      { state: 'load', timeoutMs: 1000 },
    ];
    for (const condition of conditions) {
      const result = await postJson(edgeBase, `/v2/tabs/${encodeURIComponent(tab.targetId)}/wait`, condition, {
        token: task.taskToken,
        key: nextKey('wait'),
      });
      assert.equal(result.status, 200, JSON.stringify({ condition, response: result.body }));
    }
    const invalid = await postJson(edgeBase, `/v2/tabs/${encodeURIComponent(tab.targetId)}/wait`, {
      selector: '#ready',
      text: 'Ready',
    }, { token: task.taskToken, key: nextKey('wait-invalid') });
    assertStatus(invalid, 400);

    const removedTask = await createTask(edgeBase);
    const removedTab = await createTab(edgeBase, removedTask, 'https://example.test/wait-removed');
    const waitStarted = Date.now();
    const removedWait = postJson(edgeBase, `/v2/tabs/${encodeURIComponent(removedTab.targetId)}/wait`, {
      text: 'never-appears',
      timeoutMs: 30000,
    }, { token: removedTask.taskToken, key: nextKey('wait-removed'), timeoutMs: 5000 });
    await delay(100);
    edgeMock.destroyTarget(removedTab.targetId);
    const cancelled = await removedWait;
    assertError(cancelled, 409, 'WAIT_CANCELLED');
    assert.ok(Date.now() - waitStarted < 3000, 'target 销毁应定向取消 wait');
    return { conditions: ['selector', 'text', 'url', 'domcontentloaded', 'load'], ambiguousRejected: true, targetRemovalCancelled: true };
  });

  await runTest('claimed-release-works-through-dialogs-and-pending-waits', async () => {
    const task = await createTask(edgeBase);
    const dialogId = edgeMock.addPage('claimed-release-dialog', 'https://release.example.test/dialog', 'Dialog page');
    const dialogClaim = await claimTab(edgeBase, task, dialogId, 'https://release.example.test');
    assert.equal(dialogClaim.status, 200, JSON.stringify(dialogClaim.body));
    edgeMock.openDialog(dialogId, { type: 'confirm', message: 'Leave this open?' });
    const dialogRelease = await postJson(edgeBase, `/v2/tabs/${encodeURIComponent(dialogId)}/release`, {}, {
      token: task.taskToken,
      key: nextKey('release-dialog'),
    });
    assert.deepEqual(dialogRelease.body, { targetId: dialogId, released: true, closed: false });
    assert.ok(edgeMock.targets.has(dialogId));
    assert.equal(edgeMock.sessionForTarget(dialogId), null);

    const pendingId = edgeMock.addPage('claimed-release-pending', 'https://release.example.test/pending', 'Pending page');
    const pendingClaim = await claimTab(edgeBase, task, pendingId, 'https://release.example.test');
    assert.equal(pendingClaim.status, 200, JSON.stringify(pendingClaim.body));
    const pendingWait = postJson(edgeBase, `/v2/tabs/${encodeURIComponent(pendingId)}/wait`, {
      text: 'never-appears',
      timeoutMs: 30000,
    }, { token: task.taskToken, key: nextKey('release-pending-wait'), timeoutMs: 35000 });
    await delay(100);
    const pendingRelease = await postJson(edgeBase, `/v2/tabs/${encodeURIComponent(pendingId)}/release`, {}, {
      token: task.taskToken,
      key: nextKey('release-pending'),
    });
    assert.deepEqual(pendingRelease.body, { targetId: pendingId, released: true, closed: false });
    const cancelledWait = await pendingWait;
    assertError(cancelledWait, 409, 'WAIT_CANCELLED');
    assert.ok(edgeMock.targets.has(pendingId));
    assert.equal(edgeMock.sessionForTarget(pendingId), null);
    assert.equal(edgeMock.commands.some((command) =>
      command.method === 'Target.closeTarget' && [dialogId, pendingId].includes(command.params.targetId)), false);
    return { dialogRelease: true, pendingWaitCancelled: true, pagesPreserved: true, sessionsDetached: true };
  });

  await runTest('claimed-tab-idle-timeout-detaches-without-closing', async () => {
    const idleMock = await startMockCdpServer('edge');
    const idleProxy = await startIsolatedProxy(idleMock, {
      CDP_TAB_IDLE_TIMEOUT: '700',
      CDP_TASK_ACTIVE_TIMEOUT: '60000',
      CDP_TASK_HANDOFF_TIMEOUT: '60000',
    });
    try {
      const target = idleMock.targets.get('edge-user-target');
      target.url = 'https://idle-claim.example.test/article';
      const task = await createTask(idleProxy.base);
      const claim = await claimTab(idleProxy.base, task, target.targetId, 'https://idle-claim.example.test');
      assert.equal(claim.status, 200, JSON.stringify(claim.body));
      await waitUntil(() => idleMock.sessionForTarget(target.targetId) === null, 'claimed idle target release', 5000);
      assert.ok(idleMock.targets.has(target.targetId));
      assert.equal(idleMock.sessionForTarget(target.targetId), null);
      assert.equal(idleMock.commands.some((command) =>
        command.method === 'Target.closeTarget' && command.params.targetId === target.targetId), false);
      return { timedOutClaimReleased: true, pageClosed: false };
    } finally {
      await stopIsolatedProxy(idleProxy);
      await idleMock.close();
    }
  });

  await runTest('dialog-default-deny-explicit-resolution-and-ref-invalidation', async () => {
    const task = await createTask(edgeBase);
    const tab = await createTab(edgeBase, task, 'https://example.test/dialog');
    const snapshot = await getSnapshot(edgeBase, task, tab.targetId);
    const oldRef = findNode(snapshot, 'button', 'Submit').ref;
    const before = edgeMock.commands.filter((command) => command.method === 'Page.handleJavaScriptDialog').length;
    edgeMock.openDialog(tab.targetId, { type: 'confirm', message: 'Delete?' });
    await delay(50);
    assert.equal(edgeMock.commands.filter((command) => command.method === 'Page.handleJavaScriptDialog').length, before, 'dialog 不得自动接受');

    const dismiss = await postJson(edgeBase, `/v2/tabs/${encodeURIComponent(tab.targetId)}/dialog`, { action: 'dismiss' }, {
      token: task.taskToken,
      key: nextKey('dialog-dismiss'),
    });
    assert.equal(dismiss.status, 200, JSON.stringify(dismiss.body));
    const dismissCommand = edgeMock.commands.filter((command) => command.method === 'Page.handleJavaScriptDialog').at(-1);
    assert.equal(dismissCommand?.params.accept, false);
    const stale = await doAction(edgeBase, task, tab.targetId, { action: 'click', ref: oldRef });
    assertError(stale, 409, 'STALE_REF');

    await getSnapshot(edgeBase, task, tab.targetId);
    edgeMock.openDialog(tab.targetId, { type: 'prompt', message: 'Name?', defaultPrompt: '' });
    await delay(25);
    const accept = await postJson(edgeBase, `/v2/tabs/${encodeURIComponent(tab.targetId)}/dialog`, {
      action: 'accept',
      promptText: 'Alice',
    }, { token: task.taskToken, key: nextKey('dialog-accept') });
    assert.equal(accept.status, 200, JSON.stringify(accept.body));
    const acceptCommand = edgeMock.commands.filter((command) => command.method === 'Page.handleJavaScriptDialog').at(-1);
    assert.equal(acceptCommand?.params.accept, true);
    assert.equal(acceptCommand?.params.promptText, 'Alice');
    return { defaultAccepted: false, explicitDismiss: true, explicitAccept: true, refInvalidated: true };
  });

  await runTest('consecutive-dialogs-preserve-the-new-dialog-generation', async () => {
    const task = await createTask(edgeBase);
    const tab = await createTab(edgeBase, task, 'https://example.test/consecutive-dialogs');
    await getSnapshot(edgeBase, task, tab.targetId);
    const before = edgeMock.commands.filter((command) => command.method === 'Page.handleJavaScriptDialog').length;

    edgeMock.openDialog(tab.targetId, { type: 'confirm', message: 'First dialog' });
    edgeMock.queueDialogAfterHandle(tab.targetId, { type: 'prompt', message: 'Second dialog', defaultPrompt: 'next' });
    await delay(25);

    const first = await postJson(edgeBase, `/v2/tabs/${encodeURIComponent(tab.targetId)}/dialog`, {
      action: 'dismiss',
    }, { token: task.taskToken, key: nextKey('dialog-first') });
    assert.equal(first.status, 200, JSON.stringify(first.body));

    const between = await getJson(edgeBase, `/v2/tabs/${encodeURIComponent(tab.targetId)}`, task.taskToken);
    assert.equal(between.status, 200, JSON.stringify(between.body));
    assert.equal(between.body.dialog?.message, 'Second dialog', '处理首个 dialog 不得清除同步打开的新 dialog');
    assert.equal(between.body.dialog?.defaultPrompt, 'next');

    const second = await postJson(edgeBase, `/v2/tabs/${encodeURIComponent(tab.targetId)}/dialog`, {
      action: 'accept',
      promptText: 'confirmed',
    }, { token: task.taskToken, key: nextKey('dialog-second') });
    assert.equal(second.status, 200, JSON.stringify(second.body));

    const after = await getJson(edgeBase, `/v2/tabs/${encodeURIComponent(tab.targetId)}`, task.taskToken);
    assert.equal(after.status, 200, JSON.stringify(after.body));
    assert.equal(after.body.dialog, null);
    const handled = edgeMock.commands.filter((command) => command.method === 'Page.handleJavaScriptDialog').slice(before);
    assert.equal(handled.length, 2);
    assert.equal(handled[0].params.accept, false);
    assert.equal(handled[1].params.accept, true);
    assert.equal(handled[1].params.promptText, 'confirmed');
    return { dialogsHandled: 2, secondGenerationPreserved: true };
  });

  await runTest('authenticated-fallback-api-regression', async () => {
    const task = await createTask(edgeBase);
    const tab = await createTab(edgeBase, task, 'https://example.test/fallback');
    const targetPath = `/v2/tabs/${encodeURIComponent(tab.targetId)}`;
    const navigateUrl = 'https://example.test/next?a=1&b=2';
    const navigate = await postJson(edgeBase, `${targetPath}/navigate`, { url: navigateUrl }, { token: task.taskToken });
    assert.equal(navigate.status, 200, JSON.stringify(navigate.body));
    const evaluate = await postJson(edgeBase, `${targetPath}/eval`, { expression: 'document.title' }, { token: task.taskToken });
    assert.equal(evaluate.status, 200, JSON.stringify(evaluate.body));
    assert.equal(evaluate.body.value, 'Mock Page');
    const click = await postJson(edgeBase, `${targetPath}/click`, { selector: 'button' }, { token: task.taskToken });
    assert.equal(click.status, 200, JSON.stringify(click.body));

    const uploadPath = path.join(tempRoot, 'upload.txt');
    fs.writeFileSync(uploadPath, 'fixture');
    const upload = await postJson(edgeBase, `${targetPath}/set-files`, {
      selector: 'input[type=file]',
      files: [uploadPath],
    }, { token: task.taskToken });
    assert.equal(upload.status, 200, JSON.stringify(upload.body));
    const scroll = await postJson(edgeBase, `${targetPath}/scroll`, { direction: 'down', y: 120 }, { token: task.taskToken });
    assert.equal(scroll.status, 200, JSON.stringify(scroll.body));
    const back = await postJson(edgeBase, `${targetPath}/back`, {}, { token: task.taskToken });
    assert.equal(back.status, 200, JSON.stringify(back.body));

    const capabilitiesRes = await getJson(edgeBase, '/capabilities');
    assert.equal(capabilitiesRes.status, 200);
    assert.equal(capabilitiesRes.body?.screenshot?.fullPage, true);
    assert.equal(capabilitiesRes.body?.screenshot?.defaultScope, 'viewport');
    assert.equal(capabilitiesRes.body?.screenshot?.maxFullPageDimension, 16384);

    const beforeShots = edgeMock.commands.length;
    const screenshot = await getJson(edgeBase, `${targetPath}/screenshot`, task.taskToken);
    assert.equal(screenshot.status, 200);
    assert.equal(screenshot.headers.get('content-type'), 'image/png');
    assert.ok(screenshot.raw.length > 0);
    const viewportShotCmd = edgeMock.commands.slice(beforeShots).find((command) => command.method === 'Page.captureScreenshot');
    assert.ok(viewportShotCmd);
    assert.equal(viewportShotCmd.params.captureBeyondViewport, undefined);

    edgeMock.setContentSize(tab.targetId, [1280, 3254]);
    const beforeFullShots = edgeMock.commands.length;
    const fullScreenshot = await getJson(edgeBase, `${targetPath}/screenshot?format=png&fullPage=1`, task.taskToken);
    assert.equal(fullScreenshot.status, 200);
    assert.equal(fullScreenshot.headers.get('content-type'), 'image/png');
    assert.ok(fullScreenshot.raw.length > 0);
    const fullShotCmds = edgeMock.commands.slice(beforeFullShots);
    assert.ok(fullShotCmds.some((command) => command.method === 'Page.getLayoutMetrics'));
    const fullCaptureCmd = fullShotCmds.find((command) => command.method === 'Page.captureScreenshot');
    assert.ok(fullCaptureCmd);
    assert.equal(fullCaptureCmd.params.captureBeyondViewport, true);
    assert.deepEqual(fullCaptureCmd.params.clip, { x: 0, y: 0, width: 1280, height: 3254, scale: 1 });

    const invalidFullPage = await getJson(edgeBase, `${targetPath}/screenshot?fullPage=maybe`, task.taskToken);
    assert.equal(invalidFullPage.status, 400);
    assert.equal(invalidFullPage.body?.code, 'INVALID_FULL_PAGE');

    edgeMock.setContentSize(tab.targetId, [1280, 20000]);
    const beforeTooLarge = edgeMock.commands.length;
    const tooLargeShot = await getJson(edgeBase, `${targetPath}/screenshot?fullPage=true`, task.taskToken);
    assert.equal(tooLargeShot.status, 413);
    assert.equal(tooLargeShot.body?.code, 'SCREENSHOT_TOO_LARGE');
    assert.equal(
      edgeMock.commands.slice(beforeTooLarge).some((command) => command.method === 'Page.captureScreenshot'),
      false,
    );

    assert.ok(edgeMock.commands.some((command) => command.method === 'DOM.setFileInputFiles'));
    return { apiChecks: ['navigate', 'eval', 'click', 'set-files', 'scroll', 'back', 'screenshot', 'screenshot-fullpage'], screenshotBytes: screenshot.raw.length };
  });

  await runTest('iframe-eval-click-at-and-ownership-guards', async () => {
    const task = await createTask(edgeBase);
    const tab = await createTab(edgeBase, task, 'https://example.test/iframe');
    const frameId = 'edge-oopif-integration-frame';
    edgeMock.setIframeFixture(tab.targetId, {
      viewport: [800, 600],
      iframes: [{
        frameId,
        crossProcess: true,
        title: 'Integration iframe',
        url: 'https://iframe.example.test/form',
        text: 'iframe integration content',
        attributes: { id: 'embedded-form', src: 'https://iframe.example.test/form' },
        content: [100, 120, 400, 120, 400, 320, 100, 320],
        viewport: [300, 200],
      }],
    });

    const targetPath = `/v2/tabs/${encodeURIComponent(tab.targetId)}`;
    const frames = await getJson(edgeBase, `${targetPath}/frames`, task.taskToken);
    assert.equal(frames.status, 200, JSON.stringify(frames.body));
    assert.deepEqual(frames.body.frames, [{
      index: 0,
      frameId,
      crossProcess: true,
      url: 'https://iframe.example.test/form',
      id: 'embedded-form',
      src: 'https://iframe.example.test/form',
    }]);

    const frameText = await postJson(edgeBase, `${targetPath}/frame-text`, { frameId }, { token: task.taskToken });
    assert.equal(frameText.status, 200, JSON.stringify(frameText.body));
    assert.equal(frameText.body.value.text, 'iframe integration content');

    const frameEval = await postJson(edgeBase, `${targetPath}/eval`, {
      expression: 'document.body.innerText',
      frameId,
    }, { token: task.taskToken });
    assert.equal(frameEval.status, 200, JSON.stringify(frameEval.body));
    assert.equal(frameEval.body.value, 'iframe integration content');
    assert.equal(frameEval.body.crossProcess, true);

    const click = await postJson(edgeBase, `${targetPath}/click-at`, { x: 160, y: 150 }, { token: task.taskToken });
    assert.equal(click.status, 200, JSON.stringify(click.body));
    assert.deepEqual({ frameId: click.body.frameId, depth: click.body.depth, crossProcess: click.body.crossProcess }, {
      frameId, depth: 1, crossProcess: true,
    });
    const childSession = edgeMock.sessionForTarget(frameId);
    assert.ok(childSession, 'click-at 应在跨进程 iframe session 发出鼠标事件');
    assert.equal(edgeMock.commands.filter((command) => command.method === 'Input.dispatchMouseEvent' && command.sessionId === childSession).length, 3);

    const invalidFrame = await postJson(edgeBase, `${targetPath}/eval`, {
      expression: 'document.title', frameId: 'not-a-frame',
    }, { token: task.taskToken });
    assertError(invalidFrame, 400, 'INVALID_FRAME');

    const outside = await postJson(edgeBase, `${targetPath}/click-at`, { x: 801, y: 600 }, { token: task.taskToken });
    assertError(outside, 400, 'COORDINATE_OUT_OF_VIEWPORT');

    const otherTask = await createTask(edgeBase);
    const otherTaskFrames = await getJson(edgeBase, `${targetPath}/frames`, otherTask.taskToken);
    assertError(otherTaskFrames, 404, 'TARGET_NOT_FOUND');
    return { frameEval: true, clickAt: true, invalidFrame: true, outsideViewport: true, ownership: true };
  });

  await runTest('element-state-guards-react-contenteditable-and-multiselect', async () => {
    const task = await createTask(edgeBase);
    const tab = await createTab(edgeBase, task, 'https://example.test/interactive-states');
    const assertBlocked = async (patch) => {
      const snapshot = await getSnapshot(edgeBase, task, tab.targetId);
      const ref = findNode(snapshot, 'button', 'Submit').ref;
      edgeMock.setElementState(tab.targetId, 102, patch);
      const result = await doAction(edgeBase, task, tab.targetId, { action: 'click', ref });
      assertError(result, 409, 'STALE_REF');
      edgeMock.setElementState(tab.targetId, 102, { visible: true, enabled: true, obscured: false });
    };
    await assertBlocked({ visible: false });
    await assertBlocked({ enabled: false });
    await assertBlocked({ obscured: true });
    // A site overlay (not an extension) is never dismissed automatically.
    {
      const snapshot = await getSnapshot(edgeBase, task, tab.targetId);
      const ref = findNode(snapshot, 'button', 'Submit').ref;
      edgeMock.setElementState(tab.targetId, 102, { obscured: true, overlay: { extension: false, closeControl: true } });
      const result = await doAction(edgeBase, task, tab.targetId, { action: 'click', ref });
      assertError(result, 409, 'STALE_REF');
      assert.equal(result.body.details?.reason, 'obscured', JSON.stringify(result.body));
      assert.equal(result.body.details?.obscuredBy?.extension, false);
      edgeMock.setElementState(tab.targetId, 102, { obscured: false, overlay: null });
    }
    // Extension popups: close control, then Escape, then hide in this tab only.
    for (const [overlay, expected] of [
      [{ extension: true, closeControl: true }, 'close_control'],
      [{ extension: true, closeControl: false, escapeCloses: true }, 'escape'],
      [{ extension: true, closeControl: false, escapeCloses: false }, 'hidden_in_this_tab'],
      // A transparent layer stuck in a hide animation (e.g. easyScholar's SweetAlert2 toast in a background tab).
      [{ extension: false, ghost: true, closeControl: true }, 'hidden_in_this_tab'],
    ]) {
      const snapshot = await getSnapshot(edgeBase, task, tab.targetId);
      const ref = findNode(snapshot, 'button', 'Submit').ref;
      edgeMock.setElementState(tab.targetId, 102, { obscured: true, overlay });
      const result = await doAction(edgeBase, task, tab.targetId, { action: 'click', ref });
      assert.equal(result.status, 200, JSON.stringify(result.body));
      assert.equal(result.body.overlayHandled, expected);
      edgeMock.setElementState(tab.targetId, 102, { obscured: false, overlay: null });
    }

    const reactSnapshot = await getSnapshot(edgeBase, task, tab.targetId);
    const input = findNode(reactSnapshot, 'textbox', 'Name');
    const fill = await doAction(edgeBase, task, tab.targetId, { action: 'fill', ref: input.ref, value: 'React controlled value' });
    assert.equal(fill.status, 200, JSON.stringify(fill.body));
    assert.equal(fill.body.value, 'React controlled value');

    const notesSnapshot = await getSnapshot(edgeBase, task, tab.targetId);
    const notes = findNode(notesSnapshot, 'textbox', 'Notes');
    const contenteditable = await doAction(edgeBase, task, tab.targetId, { action: 'fill', ref: notes.ref, value: 'Editable text' });
    assert.equal(contenteditable.status, 200, JSON.stringify(contenteditable.body));
    assert.equal(contenteditable.body.value, 'Editable text');

    const selectSnapshot = await getSnapshot(edgeBase, task, tab.targetId);
    const multi = findNode(selectSnapshot, 'combobox', 'Multi Choice');
    const multiSelect = await doAction(edgeBase, task, tab.targetId, { action: 'select', ref: multi.ref, values: ['one', 'two'] });
    assert.equal(multiSelect.status, 200, JSON.stringify(multiSelect.body));
    assert.deepEqual(multiSelect.body.values, ['one', 'two']);
    return { guarded: ['hidden', 'disabled', 'obscured'], inputEvents: true, contenteditable: true, multiSelect: true };
  });

  await runTest('concurrent-idempotency-key-executes-once', async () => {
    const task = await createTask(edgeBase);
    const key = nextKey('concurrent-tab');
    const before = edgeMock.commands.filter((command) => command.method === 'Target.createTarget').length;
    const requests = await Promise.all([
      postJson(edgeBase, '/v2/tabs', { url: 'https://example.test/concurrent' }, { token: task.taskToken, key }),
      postJson(edgeBase, '/v2/tabs', { url: 'https://example.test/concurrent' }, { token: task.taskToken, key }),
    ]);
    assert.equal(requests[0].status, 201, JSON.stringify(requests[0].body));
    assert.equal(requests[1].status, 201, JSON.stringify(requests[1].body));
    assert.equal(requests[0].body.targetId, requests[1].body.targetId);
    const after = edgeMock.commands.filter((command) => command.method === 'Target.createTarget').length;
    assert.equal(after - before, 1);
    return { targetId: requests[0].body.targetId, cdpCreates: 1 };
  });

  await runTest('active-task-idempotency-survives-terminal-retention-window', async () => {
    const retentionMock = await startMockCdpServer('edge');
    const retentionProxy = await startIsolatedProxy(retentionMock, {
      CDP_TASK_IDLE_TIMEOUT: '5000',
      CDP_HANDOFF_TIMEOUT: '5000',
      CDP_TAB_IDLE_TIMEOUT: '5000',
      CDP_TERMINAL_RETENTION: '300',
    });
    try {
      const taskKey = nextKey('retained-task');
      const task = await createTask(retentionProxy.base, taskKey);
      const tabKey = nextKey('retained-tab');
      const before = retentionMock.commands.filter((command) => command.method === 'Target.createTarget').length;
      const tab = await createTab(retentionProxy.base, task, 'https://example.test/retained-idempotency', tabKey);

      await delay(800);

      const taskReplay = await postJson(retentionProxy.base, '/v2/tasks', {}, { key: taskKey });
      assert.equal(taskReplay.status, task.response.status, JSON.stringify(taskReplay.body));
      assert.deepEqual(taskReplay.body, task.response.body);
      const tabReplay = await postJson(retentionProxy.base, '/v2/tabs', {
        url: 'https://example.test/retained-idempotency',
      }, { token: task.taskToken, key: tabKey });
      assert.equal(tabReplay.status, tab.response.status, JSON.stringify(tabReplay.body));
      assert.deepEqual(tabReplay.body, tab.response.body);

      const after = retentionMock.commands.filter((command) => command.method === 'Target.createTarget').length;
      assert.equal(after - before, 1, 'active task 的 tab 幂等记录不得按终态 retention 回收');
      const health = await getHealth(retentionProxy.port);
      assert.equal(health?.activeTasks, 1, 'startup key 重放不得创建第二个 active task');
      return { retentionMs: 300, waitedMs: 800, startupReplayStable: true, tabReplayStable: true };
    } finally {
      await stopIsolatedProxy(retentionProxy);
      await retentionMock.close();
    }
  });

  await runTest('task-expiry-releases-tabs-and-enforces-task-limit', async () => {
    const ttlMock = await startMockCdpServer('edge');
    const ttlProxy = await startIsolatedProxy(ttlMock, {
      CDP_TASK_IDLE_TIMEOUT: '300',
      CDP_TASK_HANDOFF_TIMEOUT: '300',
      CDP_TAB_IDLE_TIMEOUT: '5000',
      CDP_TERMINAL_RETENTION: '2500',
    });
    try {
      const activeTask = await createTask(ttlProxy.base);
      const activeTab = await createTab(ttlProxy.base, activeTask, 'https://example.test/active-expiry');
      await delay(700);
      const activeState = await getJson(ttlProxy.base, `/v2/tasks/${encodeURIComponent(activeTask.taskId)}`, activeTask.taskToken);
      assert.equal(activeState.status, 200, JSON.stringify(activeState.body));
      assert.equal(activeState.body.state, 'expired');
      assert.ok(ttlMock.targets.has(activeTab.targetId), 'expired active task must release, not close, its tab');

      const handoffTask = await createTask(ttlProxy.base);
      const handoffTab = await createTab(ttlProxy.base, handoffTask, 'https://example.test/handoff-expiry');
      const handoff = await taskTransition(ttlProxy.base, handoffTask, 'handoff', { targetId: handoffTab.targetId });
      assert.equal(handoff.status, 200, JSON.stringify(handoff.body));
      await delay(700);
      const handoffState = await getJson(ttlProxy.base, `/v2/tasks/${encodeURIComponent(handoffTask.taskId)}`, handoffTask.taskToken);
      assert.equal(handoffState.status, 200, JSON.stringify(handoffState.body));
      assert.equal(handoffState.body.state, 'expired');
      assert.ok(ttlMock.targets.has(handoffTab.targetId), 'expired handoff task must leave its tab to the user');
    } finally {
      await stopIsolatedProxy(ttlProxy);
      await ttlMock.close();
    }

    const limitMock = await startMockCdpServer('edge');
    const limitProxy = await startIsolatedProxy(limitMock, { CDP_TASK_IDLE_TIMEOUT: '30000' });
    try {
      for (let index = 0; index < 32; index++) await createTask(limitProxy.base);
      const overflow = await postJson(limitProxy.base, '/v2/tasks', {}, { key: nextKey('task-overflow') });
      assertError(overflow, 429, 'TASK_LIMIT_REACHED');
    } finally {
      await stopIsolatedProxy(limitProxy);
      await limitMock.close();
    }
    return { activeAndHandoffExpired: true, taskLimit: 32 };
  });

  await runTest('expiry-waits-for-in-flight-action-and-cancels-in-flight-wait', async () => {
    const barrierMock = await startMockCdpServer('edge', {
      commandDelays: {
        'Runtime.callFunctionOn': 1000,
        'Runtime.evaluate': 1000,
      },
    });
    const barrierProxy = await startIsolatedProxy(barrierMock, {
      CDP_TASK_IDLE_TIMEOUT: '200',
      CDP_HANDOFF_TIMEOUT: '200',
      CDP_TAB_IDLE_TIMEOUT: '5000',
      CDP_TERMINAL_RETENTION: '3000',
      CDP_COMMAND_TIMEOUT: '3000',
    });
    try {
      const actionTask = await createTask(barrierProxy.base);
      const actionTab = await createTab(barrierProxy.base, actionTask, 'https://example.test/expiry-action');
      const actionSnapshot = await getSnapshot(barrierProxy.base, actionTask, actionTab.targetId);
      const actionRef = findNode(actionSnapshot, 'button', 'Submit').ref;
      const actionCommandsBefore = barrierMock.commands.filter((command) => command.method === 'Runtime.callFunctionOn').length;
      const action = doAction(barrierProxy.base, actionTask, actionTab.targetId, { action: 'click', ref: actionRef });
      await waitUntil(
        () => barrierMock.commands.filter((command) => command.method === 'Runtime.callFunctionOn').length > actionCommandsBefore,
        'delayed action entered CDP',
      );
      await delay(650);

      const actionDuringExpiry = await getJson(
        barrierProxy.base,
        `/v2/tasks/${encodeURIComponent(actionTask.taskId)}`,
        actionTask.taskToken,
      );
      assert.equal(actionDuringExpiry.status, 200, JSON.stringify(actionDuringExpiry.body));
      assert.equal(actionDuringExpiry.body.state, 'active', 'expiry 屏障结束前不得先发布终态');
      assert.equal(actionDuringExpiry.body.tabCount, 1, 'expiry 屏障结束前不得释放 ownership');
      const actionBlocked = await getJson(barrierProxy.base, '/v2/tabs', actionTask.taskToken);
      assertError(actionBlocked, 409, 'TASK_TRANSITIONING');

      const actionResult = await action;
      assert.equal(actionResult.status, 200, JSON.stringify(actionResult.body));
      const expiredActionTask = await waitUntil(async () => {
        const state = await getJson(
          barrierProxy.base,
          `/v2/tasks/${encodeURIComponent(actionTask.taskId)}`,
          actionTask.taskToken,
        );
        return state.body?.state === 'expired' ? state : null;
      }, 'action task expiry after in-flight drain');
      assert.equal(expiredActionTask.body.tabCount, 0);
      assert.ok(barrierMock.targets.has(actionTab.targetId), 'expired action tab must remain as a user tab');

      const waitTask = await createTask(barrierProxy.base);
      const waitTab = await createTab(barrierProxy.base, waitTask, 'https://example.test/expiry-wait');
      const waitCommandsBefore = barrierMock.commands.filter((command) => command.method === 'Runtime.evaluate').length;
      const waiting = postJson(barrierProxy.base, `/v2/tabs/${encodeURIComponent(waitTab.targetId)}/wait`, {
        text: 'never-appears',
        timeoutMs: 30000,
      }, { token: waitTask.taskToken, key: nextKey('expiry-wait'), timeoutMs: 5000 });
      await waitUntil(
        () => barrierMock.commands.filter((command) => command.method === 'Runtime.evaluate').length > waitCommandsBefore,
        'delayed wait entered CDP',
      );
      await delay(650);

      const waitDuringExpiry = await getJson(
        barrierProxy.base,
        `/v2/tasks/${encodeURIComponent(waitTask.taskId)}`,
        waitTask.taskToken,
      );
      assert.equal(waitDuringExpiry.status, 200, JSON.stringify(waitDuringExpiry.body));
      assert.equal(waitDuringExpiry.body.state, 'active', 'wait 排空前不得先发布 expired');
      assert.equal(waitDuringExpiry.body.tabCount, 1, 'wait 排空前不得释放 ownership');
      const waitBlocked = await getJson(barrierProxy.base, '/v2/tabs', waitTask.taskToken);
      assertError(waitBlocked, 409, 'TASK_TRANSITIONING');

      const waitResult = await waiting;
      assertError(waitResult, 409, 'WAIT_CANCELLED');
      const expiredWaitTask = await waitUntil(async () => {
        const state = await getJson(
          barrierProxy.base,
          `/v2/tasks/${encodeURIComponent(waitTask.taskId)}`,
          waitTask.taskToken,
        );
        return state.body?.state === 'expired' ? state : null;
      }, 'wait task expiry after cancellation');
      assert.equal(expiredWaitTask.body.tabCount, 0);
      assert.ok(barrierMock.targets.has(waitTab.targetId), 'expired wait tab must remain as a user tab');

      const matchedTask = await createTask(barrierProxy.base);
      const matchedTab = await createTab(barrierProxy.base, matchedTask, 'https://example.test/expiry-matched-wait');
      const matchedCommandsBefore = barrierMock.commands.filter((command) => command.method === 'Runtime.evaluate').length;
      const matchedWait = postJson(barrierProxy.base, `/v2/tabs/${encodeURIComponent(matchedTab.targetId)}/wait`, {
        text: 'Ready',
        timeoutMs: 30000,
      }, { token: matchedTask.taskToken, key: nextKey('expiry-matched-wait'), timeoutMs: 5000 });
      await waitUntil(
        () => barrierMock.commands.filter((command) => command.method === 'Runtime.evaluate').length > matchedCommandsBefore,
        'matching wait entered delayed CDP evaluation',
      );
      await delay(650);
      const matchedWaitResult = await matchedWait;
      assertError(matchedWaitResult, 409, 'WAIT_CANCELLED');
      const expiredMatchedTask = await waitUntil(async () => {
        const state = await getJson(
          barrierProxy.base,
          `/v2/tasks/${encodeURIComponent(matchedTask.taskId)}`,
          matchedTask.taskToken,
        );
        return state.body?.state === 'expired' ? state : null;
      }, 'matched wait task expiry after cancellation');
      assert.equal(expiredMatchedTask.body.tabCount, 0);
      assert.ok(barrierMock.targets.has(matchedTab.targetId), 'cancelled matching wait tab must remain as a user tab');
      return {
        actionDrainedBeforeExpiry: true,
        waitCancelledBeforeExpiry: true,
        cancellationWinsDelayedMatch: true,
        ownershipHeldByBarrier: true,
      };
    } finally {
      await stopIsolatedProxy(barrierProxy);
      await barrierMock.close();
    }
  });

  await runTest('handoff-cancels-wait-that-is-still-in-session-initialization', async () => {
    const initializationMock = await startMockCdpServer('edge', {
      commandDelays: { 'Target.attachToTarget': 700 },
    });
    const initializationProxy = await startIsolatedProxy(initializationMock, {
      CDP_TASK_IDLE_TIMEOUT: '5000',
      CDP_HANDOFF_TIMEOUT: '5000',
      CDP_TAB_IDLE_TIMEOUT: '5000',
      CDP_COMMAND_TIMEOUT: '3000',
    });
    try {
      const task = await createTask(initializationProxy.base);
      const tab = await createTab(initializationProxy.base, task, 'https://example.test/wait-initializing');
      const popupId = initializationMock.createPopup(tab.targetId, 'https://example.test/wait-initializing-popup');
      await waitUntil(async () => {
        const tabs = await listTabs(initializationProxy.base, task);
        return tabs.some((candidate) => candidate.targetId === popupId);
      }, 'popup ownership before initialization wait');
      const attachBefore = initializationMock.commands.filter((command) => command.method === 'Target.attachToTarget').length;
      const started = Date.now();
      const waiting = postJson(initializationProxy.base, `/v2/tabs/${encodeURIComponent(popupId)}/wait`, {
        text: 'never-appears',
        timeoutMs: 2500,
      }, { token: task.taskToken, key: nextKey('initializing-wait'), timeoutMs: 5000 });
      await waitUntil(
        () => initializationMock.commands.filter((command) => command.method === 'Target.attachToTarget').length > attachBefore,
        'wait entered Target.attachToTarget',
      );

      const handoff = taskTransition(initializationProxy.base, task, 'handoff', { targetId: popupId });
      const waitResult = await waiting;
      assertError(waitResult, 409, 'WAIT_CANCELLED');
      const handoffResult = await handoff;
      assert.equal(handoffResult.status, 200, JSON.stringify(handoffResult.body));
      assert.equal(handoffResult.body.state, 'handoff');
      assert.ok(Date.now() - started < 1800, 'handoff 应取消初始化中的 wait，不得等待业务 timeout');
      return { cancelledDuringInitialization: true, attachDelayMs: 700 };
    } finally {
      await stopIsolatedProxy(initializationProxy);
      await initializationMock.close();
    }
  });

  await runTest('idle-gc-locks-in-flight-action-and-restarts-idle-window-after-release', async () => {
    const idleMock = await startMockCdpServer('edge', {
      commandDelays: { 'Runtime.callFunctionOn': 900 },
    });
    const idleProxy = await startIsolatedProxy(idleMock, {
      CDP_TASK_IDLE_TIMEOUT: '5000',
      CDP_HANDOFF_TIMEOUT: '5000',
      CDP_TAB_IDLE_TIMEOUT: '400',
      CDP_TERMINAL_RETENTION: '3000',
      CDP_COMMAND_TIMEOUT: '3000',
    });
    try {
      const task = await createTask(idleProxy.base);
      const tab = await createTab(idleProxy.base, task, 'https://example.test/idle-gc-action');
      const snapshot = await getSnapshot(idleProxy.base, task, tab.targetId);
      const ref = findNode(snapshot, 'button', 'Submit').ref;
      const callBefore = idleMock.commands.filter((command) => command.method === 'Runtime.callFunctionOn').length;
      const action = doAction(idleProxy.base, task, tab.targetId, { action: 'click', ref });
      await waitUntil(
        () => idleMock.commands.filter((command) => command.method === 'Runtime.callFunctionOn').length > callBefore,
        'idle GC action entered CDP',
      );
      await delay(650);
      assert.ok(idleMock.targets.has(tab.targetId), 'target lock 持有期间 idle GC 不得关闭 tab');

      const actionResult = await action;
      assert.equal(actionResult.status, 200, JSON.stringify(actionResult.body));
      assert.ok(idleMock.targets.has(tab.targetId), 'action 返回时 tab 必须仍存在');
      await delay(250);
      assert.ok(idleMock.targets.has(tab.targetId), 'idle 窗口必须从 action 完成后重新计算');
      await waitUntil(() => !idleMock.targets.has(tab.targetId), 'tab GC after post-action idle window', 2000);
      const closeCommands = idleMock.commands.filter(
        (command) => command.method === 'Target.closeTarget' && command.params.targetId === tab.targetId,
      );
      assert.equal(closeCommands.length, 1);
      return { protectedWhileBusy: true, postActionIdleMs: 400, closedOnce: true };
    } finally {
      await stopIsolatedProxy(idleProxy);
      await idleMock.close();
    }
  });

  await runTest('mutation-timeout-is-unknown-result-and-replay-is-safe', async () => {
    const timeoutMock = await startMockCdpServer('edge', { commandDelays: { 'Target.createTarget': 250 } });
    const timeoutProxy = await startIsolatedProxy(timeoutMock, { CDP_COMMAND_TIMEOUT: '50' });
    try {
      const task = await createTask(timeoutProxy.base);
      const key = nextKey('unknown-result');
      const first = await postJson(timeoutProxy.base, '/v2/tabs', { url: 'https://example.test/slow-create' }, { token: task.taskToken, key, timeoutMs: 2000 });
      assertError(first, 504, 'UNKNOWN_RESULT');
      const replay = await postJson(timeoutProxy.base, '/v2/tabs', { url: 'https://example.test/slow-create' }, { token: task.taskToken, key, timeoutMs: 2000 });
      assertError(replay, 504, 'UNKNOWN_RESULT');
      assert.deepEqual(replay.body, first.body);
      await waitUntil(
        () => [...timeoutMock.targets.values()].some((target) => target.url === 'https://example.test/slow-create'),
        'late-created target navigation',
      );
    } finally {
      await stopIsolatedProxy(timeoutProxy);
      await timeoutMock.close();
    }
    return { unknownResult: true, replayedWithoutSecondMutation: true };
  });

  await runTest('late-create-target-is-owned-while-active-and-closed-after-complete', async () => {
    const lateMock = await startMockCdpServer('edge', { commandDelays: { 'Target.createTarget': 250 } });
    const lateProxy = await startIsolatedProxy(lateMock, {
      CDP_COMMAND_TIMEOUT: '50',
      CDP_TASK_IDLE_TIMEOUT: '5000',
      CDP_TAB_IDLE_TIMEOUT: '5000',
    });
    try {
      const activeTask = await createTask(lateProxy.base);
      const activeKey = nextKey('late-active-create');
      const activeUrl = 'https://example.test/late-active';
      const activeCreate = await postJson(lateProxy.base, '/v2/tabs', { url: activeUrl }, {
        token: activeTask.taskToken,
        key: activeKey,
        timeoutMs: 2000,
      });
      assertError(activeCreate, 504, 'UNKNOWN_RESULT');
      const activeTabs = await waitUntil(async () => {
        const listed = await getJson(lateProxy.base, '/v2/tabs', activeTask.taskToken);
        if (listed.status !== 200) return null;
        const tabs = tabsFrom(listed.body) || [];
        return tabs.some((tab) => lateMock.targets.get(tab.targetId)?.url === activeUrl) ? tabs : null;
      }, 'late create target ownership');
      const activeTargetId = activeTabs.find((tab) => lateMock.targets.get(tab.targetId)?.url === activeUrl)?.targetId;
      assert.ok(activeTargetId, 'mock 必须已创建并导航等待晚到结果的 target');
      assert.ok(activeTabs.some((tab) => tab.targetId === activeTargetId));
      const activeCreates = lateMock.commands.filter(
        (command) => command.method === 'Target.createTarget' && command.params.url === 'about:blank',
      );
      assert.equal(activeCreates.length, 1);

      const completedTask = await createTask(lateProxy.base);
      const completedUrl = 'https://example.test/late-completed';
      const completedCreate = await postJson(lateProxy.base, '/v2/tabs', { url: completedUrl }, {
        token: completedTask.taskToken,
        key: nextKey('late-completed-create'),
        timeoutMs: 2000,
      });
      assertError(completedCreate, 504, 'UNKNOWN_RESULT');
      const completedTargetId = [...lateMock.targets.values()].find((target) => target.url === 'about:blank')?.targetId;
      assert.ok(completedTargetId, 'mock 必须已创建待回收的晚到 target');
      assert.ok(lateMock.targets.has(completedTargetId));

      const complete = await taskTransition(lateProxy.base, completedTask, 'complete');
      assert.equal(complete.status, 200, JSON.stringify(complete.body));
      assert.equal(complete.body.state, 'completed');
      assert.equal(complete.body.keep, false);
      await waitUntil(() => !lateMock.targets.has(completedTargetId), 'late target closed after task completion');
      const lateClose = lateMock.commands.filter(
        (command) => command.method === 'Target.closeTarget' && command.params.targetId === completedTargetId,
      );
      assert.equal(lateClose.length, 1, '终态晚到 target 必须且只能关闭一次');

      const keptTask = await createTask(lateProxy.base);
      const keptUrl = 'https://example.test/late-kept';
      const keptCreate = await postJson(lateProxy.base, '/v2/tabs', { url: keptUrl }, {
        token: keptTask.taskToken,
        key: nextKey('late-kept-create'),
        timeoutMs: 2000,
      });
      assertError(keptCreate, 504, 'UNKNOWN_RESULT');
      const keptTargetId = [...lateMock.targets.values()].find((target) => target.url === 'about:blank')?.targetId;
      assert.ok(keptTargetId, 'mock 必须已创建待保留的晚到 target');
      const keep = await taskTransition(lateProxy.base, keptTask, 'complete', { keep: true });
      assert.equal(keep.status, 200, JSON.stringify(keep.body));
      assert.equal(keep.body.keep, true);
      await waitUntil(() => lateMock.targets.get(keptTargetId)?.url === keptUrl, 'kept late target navigation');
      assert.ok(lateMock.targets.has(keptTargetId), 'keep:true 必须保留晚到 target');
      assert.equal(lateMock.commands.filter(
        (command) => command.method === 'Target.closeTarget' && command.params.targetId === keptTargetId,
      ).length, 0);
      const terminalRead = await getJson(lateProxy.base, '/v2/tabs', completedTask.taskToken);
      assertError(terminalRead, 410, 'TASK_TERMINAL');
      return { activeLateTargetOwned: true, completedLateTargetClosed: true, keptLateTargetNavigated: true };
    } finally {
      await stopIsolatedProxy(lateProxy);
      await lateMock.close();
    }
  });

  await runTest('expired-late-create-target-keeps-original-navigation', async () => {
    const expiredMock = await startMockCdpServer('edge', { commandDelays: { 'Target.createTarget': 500 } });
    const expiredProxy = await startIsolatedProxy(expiredMock, {
      CDP_COMMAND_TIMEOUT: '50',
      CDP_TASK_IDLE_TIMEOUT: '100',
      CDP_TAB_IDLE_TIMEOUT: '5000',
      CDP_TERMINAL_RETENTION: '2000',
    });
    try {
      const task = await createTask(expiredProxy.base);
      const url = 'https://example.test/late-expired';
      const create = await postJson(expiredProxy.base, '/v2/tabs', { url }, {
        token: task.taskToken,
        key: nextKey('late-expired-create'),
        timeoutMs: 2000,
      });
      assertError(create, 504, 'UNKNOWN_RESULT');
      const targetId = [...expiredMock.targets.values()].find((target) => target.url === 'about:blank')?.targetId;
      assert.ok(targetId, 'mock 必须已创建等待过期的 target');
      await waitUntil(async () => {
        const state = await getJson(expiredProxy.base, `/v2/tasks/${encodeURIComponent(task.taskId)}`, task.taskToken);
        return state.status === 200 && state.body.state === 'expired';
      }, 'task expiry before late create result');
      await waitUntil(() => expiredMock.targets.get(targetId)?.url === url, 'expired late target navigation');
      assert.ok(expiredMock.targets.has(targetId), 'expired task 的晚到 target 应作为用户 tab 保留');
      return { expiredBeforeLateResult: true, originalUrlPreserved: true };
    } finally {
      await stopIsolatedProxy(expiredProxy);
      await expiredMock.close();
    }
  });

  await runTest('complete-close-timeout-is-terminal-and-idempotently-replayed', async () => {
    const closeMock = await startMockCdpServer('edge', { commandDelays: { 'Target.closeTarget': 250 } });
    const closeProxy = await startIsolatedProxy(closeMock, {
      CDP_COMMAND_TIMEOUT: '50',
      CDP_TASK_IDLE_TIMEOUT: '5000',
      CDP_TAB_IDLE_TIMEOUT: '5000',
      CDP_TERMINAL_RETENTION: '3000',
    });
    try {
      const task = await createTask(closeProxy.base);
      const tab = await createTab(closeProxy.base, task, 'https://example.test/slow-complete-close');
      const key = nextKey('complete-close-timeout');
      const before = closeMock.commands.filter(
        (command) => command.method === 'Target.closeTarget' && command.params.targetId === tab.targetId,
      ).length;

      const first = await taskTransition(closeProxy.base, task, 'complete', {}, key);
      assertError(first, 504, 'UNKNOWN_RESULT');
      const state = await getJson(closeProxy.base, `/v2/tasks/${encodeURIComponent(task.taskId)}`, task.taskToken);
      assert.equal(state.status, 200, JSON.stringify(state.body));
      assert.equal(state.body.state, 'completed', 'closeTarget 超时后 complete 仍必须进入终态');
      const terminalRead = await getJson(closeProxy.base, '/v2/tabs', task.taskToken);
      assertError(terminalRead, 410, 'TASK_TERMINAL');
      const terminalWrite = await postJson(closeProxy.base, '/v2/tabs', { url: 'https://example.test/blocked' }, {
        token: task.taskToken,
        key: nextKey('terminal-write'),
      });
      assertError(terminalWrite, 410, 'TASK_TERMINAL');

      const replay = await taskTransition(closeProxy.base, task, 'complete', {}, key);
      assert.equal(replay.status, first.status);
      assert.deepEqual(replay.body, first.body);
      await delay(300);
      const after = closeMock.commands.filter(
        (command) => command.method === 'Target.closeTarget' && command.params.targetId === tab.targetId,
      ).length;
      assert.equal(after - before, 1, '相同 complete 幂等键不得重复 closeTarget');
      return { unknownResult: true, terminalState: 'completed', closeCommands: 1, exactReplay: true };
    } finally {
      await stopIsolatedProxy(closeProxy);
      await closeMock.close();
    }
  });

  await runTest('old-proxy-is-rejected-without-stop-or-overwrite', async () => {
    const legacyPort = await freePort();
    const legacy = await startLegacyProxyStub(legacyPort);
    try {
      const env = { ...baseEnv, CDP_PROXY_PORT: String(legacyPort), WEB_ACCESS_EDGE_PORT: String(legacyPort) };
      const child = spawnNode([checkDepsScript, '--browser', 'edge', '--mode', 'existing', '--no-probe', '--json'], env);
      const code = await waitForExit(child, 10000);
      assert.equal(code, 1, `${child.stdoutText}\n${child.stderrText}`);
      const report = JSON.parse(child.stdoutText);
      assert.equal(report.status, 'protocol_mismatch');
      assert.equal(report.results?.[0]?.status, 'protocol_mismatch');
      assert.equal(legacy.listening, true, 'check-deps must not stop an old proxy');
    } finally {
      await new Promise((resolve) => legacy.close(resolve));
    }
    return { legacyPreserved: true, status: 'protocol_mismatch' };
  });

  await runTest('protocol-v2-proxy-with-unknown-browser-is-rejected-and-preserved', async () => {
    const unknownPort = await freePort();
    const unknown = await startProxyStub(unknownPort, {
      service: 'web-access-cdp-proxy',
      status: 'ok',
      protocolVersion: 2,
      connected: true,
      requestedBrowser: 'unknown',
      proxyPort: unknownPort,
      browser: { id: 'unknown', label: 'Unknown browser' },
      sessions: 0,
      managedTabs: 0,
      activeTasks: 0,
      chromePort: null,
      pid: process.pid,
    }, { body: validCapabilities });
    try {
      const env = { ...baseEnv, CDP_PROXY_PORT: String(unknownPort), WEB_ACCESS_EDGE_PORT: String(unknownPort) };
      const check = spawnNode([checkDepsScript, '--browser', 'edge', '--mode', 'existing', '--no-probe', '--json'], env);
      const checkCode = await waitForExit(check, 10000);
      assert.equal(checkCode, 1, `${check.stdoutText}\n${check.stderrText}`);
      const report = JSON.parse(check.stdoutText);
      assert.equal(report.status, 'browser_proxy_mismatch');
      assert.equal(report.results?.[0]?.status, 'browser_proxy_mismatch');
      assert.equal(report.results?.[0]?.actualBrowserId, 'unknown');
      assert.equal(unknown.listening, true, 'check-deps 不得停止 browser=unknown 的 v2 Proxy');

      const direct = spawnNode([proxyScript, '--browser', 'edge'], env);
      const directCode = await waitForExit(direct, 10000);
      assert.equal(directCode, 1, `${direct.stdoutText}\n${direct.stderrText}`);
      assert.ok(!direct.stdoutText.includes('Compatible protocol v2 proxy already runs'));
      assert.equal(unknown.listening, true, '直接启动也不得停止或替换 browser=unknown 的 Proxy');
      return { checkDepsRejected: true, directStartRejected: true, existingProxyPreserved: true };
    } finally {
      await new Promise((resolve) => unknown.close(resolve));
    }
  });

  const browserIdentityScenarios = [
    {
      name: 'missing-browser-id',
      health: { ...capabilityHealth, browser: null },
      expectedIssue: 'browser_id_missing',
      directStartMustReject: true,
    },
    {
      name: 'requested-browser-conflict',
      health: { ...capabilityHealth, requestedBrowser: 'chrome' },
      expectedIssue: 'requested_browser_conflict',
      directStartMustReject: true,
    },
    {
      name: 'cdp-port-mismatch',
      health: { ...capabilityHealth, chromePort: edgeMock.port + 1000 },
      expectedIssue: 'cdp_port_mismatch',
      directStartMustReject: false,
    },
  ];
  for (const scenario of browserIdentityScenarios) {
    await runTest(`protocol-v2-proxy-${scenario.name}-is-rejected-and-preserved`, async () => {
      const proxyPort = await freePort();
      const stub = await startProxyStub(proxyPort, { ...scenario.health, proxyPort }, { body: untrustedCapabilities });
      try {
        const env = { ...baseEnv, CDP_PROXY_PORT: String(proxyPort), WEB_ACCESS_EDGE_PORT: String(proxyPort) };
        const check = spawnNode([checkDepsScript, '--browser', 'edge', '--mode', 'existing', '--no-probe', '--json'], env);
        const checkCode = await waitForExit(check, 10000);
        assert.equal(checkCode, 1, `${check.stdoutText}\n${check.stderrText}`);
        const report = JSON.parse(check.stdoutText);
        assert.equal(report.status, 'browser_proxy_mismatch');
        assert.equal(report.results?.[0]?.status, 'browser_proxy_mismatch');
        assert.equal(report.results?.[0]?.identityIssue, scenario.expectedIssue);
        assert.equal(stub.requests.filter((entry) => entry.url === '/capabilities').length, 0, '身份无效时不得继续能力握手');
        assert.ok(!check.stdoutText.includes(injectedCapabilitySecret));

        if (scenario.directStartMustReject) {
          const direct = spawnNode([proxyScript, '--browser', 'edge'], env);
          const directCode = await waitForExit(direct, 10000);
          assert.equal(directCode, 1, `${direct.stdoutText}\n${direct.stderrText}`);
        }

        assert.equal(stub.listening, true, '身份检查失败不得停止或替换现有 Proxy');
        return {
          identityIssue: scenario.expectedIssue,
          existingProxyPreserved: true,
          directStartRejected: scenario.directStartMustReject,
        };
      } finally {
        await new Promise((resolve) => stub.close(resolve));
      }
    });
  }

  await runTest('check-deps-recovers-disconnected-proxy-without-restart', async () => {
    const mock = await startMockCdpServer('edge');
    const instance = await startIsolatedProxy(mock);
    try {
      const task = await createTask(instance.base);
      const tab = await createTab(instance.base, task, 'https://example.test/recover');
      const before = await getHealth(instance.port);
      mock.disconnectAll();
      await waitUntil(async () => !(await getHealth(instance.port))?.connected, 'isolated disconnection');
      const child = spawnNode([checkDepsScript, '--browser', 'edge', '--mode', 'existing', '--no-probe', '--json'], instance.env);
      const code = await waitForExit(child, 30000);
      assert.equal(code, 0, `reconnect check failed: ${child.stdoutText}\n${child.stderrText}`);
      const report = JSON.parse(child.stdoutText);
      assert.equal(report.ok, true);
      const after = await getHealth(instance.port);
      assert.equal(after.pid, before.pid, 'recovery must retain the original proxy');
      assert.equal(after.browser.id, 'edge');
      assert.equal(after.chromePort, mock.port);
      assert.ok(mock.targets.has(tab.targetId), 'recovery must preserve browser tabs');
      const oldToken = await getJson(instance.base, '/v2/tabs', task.taskToken);
      assertError(oldToken, 401, 'UNAUTHORIZED');
      assert.equal(after.activeTasks, 0, 'disconnect must not restore cleared task ownership');
      return { originalProxyRetained: true, browserIdentityVerified: true, tabsPreserved: true, oldTokensRejected: true };
    } finally {
      await stopIsolatedProxy(instance);
      await mock.close();
    }
  });

  await runTest('check-deps-reuses-existing-broker-across-skill-versions', async () => {
    const mock = await startMockCdpServer('edge');
    const oldVersion = 'existing-edge.0-outdated';
    const instance = await startIsolatedProxy(mock, { WEB_ACCESS_TEST_REPORTED_BROKER_VERSION: oldVersion });
    try {
      await waitUntil(async () => (await getHealth(instance.port))?.cdp?.lastHandshakeAt, 'isolated proxy CDP handshake');
      const { WEB_ACCESS_TEST_REPORTED_BROKER_VERSION: _override, ...env } = instance.env;
      const before = await getHealth(instance.port);
      const connections = mock.totalConnections;
      const args = [checkDepsScript, '--browser', 'edge', '--json'];
      const task = await createTask(instance.base);
      const check = async (extra = []) => {
        const child = spawnNode([...args, ...extra], env);
        assert.equal(await waitForExit(child, 30000), 0, `${child.stdoutText}\n${child.stderrText}`);
        const report = JSON.parse(child.stdoutText);
        assert.equal(report.ready, true);
        assert.equal(report.reused, true);
        assert.equal(report.browserMode, 'existing');
        assert.equal(report.runningBrokerVersion, oldVersion);
        assert.notEqual(report.brokerVersion, report.runningBrokerVersion);
        const after = await getHealth(instance.port);
        assert.equal(after.pid, before.pid);
        assert.equal(after.cdp.lastHandshakeAt, before.cdp.lastHandshakeAt);
        assert.equal(mock.totalConnections, connections, 'The approved browser connection must be reused');
        return report;
      };
      assert.equal((await check()).controlProbe.passed, true);
      await postJson(instance.base, `/v2/tasks/${task.taskId}/complete`, { keep: false }, { token: task.taskToken });
      assert.equal((await getHealth(instance.port)).activeTasks, 0);
      assert.equal((await check()).controlProbe.passed, true);
      assert.equal((await check(['--status-only', '--no-probe'])).controlProbe.skipped, true);
      return { busyBrokerReused: true, idleBrokerReused: true, additionalBrowserConnections: 0 };
    } finally {
      await stopIsolatedProxy(instance);
      await mock.close();
    }
  });

  await runTest('status-only-preserves-missing-and-legacy-config', async () => {
    const mock = await startMockCdpServer('edge');
    const instance = await startIsolatedProxy(mock);
    try {
      await waitUntil(async () => (await getHealth(instance.port))?.cdp?.lastHandshakeAt, 'isolated proxy CDP handshake');
      const configPath = path.join(instance.env.LOCALAPPDATA, 'web-access', 'config.env');
      const legacy = Buffer.from(fs.readFileSync(configPath, 'utf8').replace(/^WEB_ACCESS_BROWSER_MODE=.*\r?\n?/m, ''));
      assert.doesNotMatch(legacy.toString('utf8'), /^WEB_ACCESS_BROWSER_MODE=/m);
      const before = await getHealth(instance.port);
      const connections = mock.totalConnections;
      const managedCdpPort = await freePort();
      const isolatedEnv = {
        ...instance.env,
        WEB_ACCESS_MANAGED_EDGE_CDP_PORT: String(managedCdpPort),
      };
      const check = async () => {
        const args = [checkDepsScript, '--status-only', '--no-probe', '--json'];
        const child = spawnNode(args, isolatedEnv);
        assert.equal(await waitForExit(child, 30000), 0, `${child.stdoutText}\n${child.stderrText}`);
        const report = JSON.parse(child.stdoutText);
        assert.equal(report.browserMode, 'existing');
        assert.equal(report.ready, true);
        assert.equal(report.reused, true);
        assert.equal(report.controlProbe.skipped, true);
        const managed = spawnNode([...args, '--mode', 'managed'], isolatedEnv);
        assert.equal(await waitForExit(managed, 30000), 1, `${managed.stdoutText}\n${managed.stderrText}`);
        const managedReport = JSON.parse(managed.stdoutText);
        assert.equal(managedReport.browserMode, 'managed');
        assert.equal(managedReport.status, 'managed_browser_start_required');
        assert.equal(managedReport.controlProbe.skipped, true);
      };
      fs.unlinkSync(configPath);
      await check();
      assert.equal(fs.existsSync(configPath), false, 'Status check must not create a config');
      fs.writeFileSync(configPath, legacy);
      await check();
      assert.deepEqual(fs.readFileSync(configPath), legacy, 'Status check must not migrate the config');
      const after = await getHealth(instance.port);
      assert.equal(after.pid, before.pid);
      assert.equal(after.cdp.lastHandshakeAt, before.cdp.lastHandshakeAt);
      assert.equal(mock.totalConnections, connections);
      return { missingConfigPreserved: true, legacyConfigPreserved: true, additionalBrowserConnections: 0 };
    } finally {
      await stopIsolatedProxy(instance);
      await mock.close();
    }
  });

  await runTest('failed-auto-recovery-does-not-loop', async () => {
    const mock = await startMockCdpServer('edge');
    const instance = await startIsolatedProxy(mock);
    try {
      await waitUntil(async () => (await getHealth(instance.port))?.cdp?.lastHandshakeAt, 'isolated proxy CDP handshake');
      await mock.close();
      await delay(1500);
      const first = instance.child.stderrText.split('Browser reconnect failed:').length - 1;
      assert.equal(first, 1, instance.child.stderrText);
      await delay(1000);
      assert.equal(instance.child.stderrText.split('Browser reconnect failed:').length - 1, 1);
      const health = await getHealth(instance.port);
      assert.equal(health.status, 'ok');
      assert.ok(!health.connected, 'failed reconnect must remain disconnected');
      return { failedAttempts: 1, originalProxyAlive: true };
    } finally { await stopIsolatedProxy(instance); }
  });

  await runTest('check-deps-wakes-idle-disconnected-existing-broker-after-delayed-cdp', async () => {
    const mock1 = await startMockCdpServer('edge');
    const instance = await startIsolatedProxy(mock1);
    let mock2 = null;
    let rejectServer = null;
    try {
      await waitUntil(async () => (await getHealth(instance.port))?.cdp?.lastHandshakeAt, 'initial CDP handshake');
      const before = await getHealth(instance.port);
      await mock1.close();
      await delay(1500);
      const stale = await getHealth(instance.port);
      assert.equal(stale.connected, false);
      assert.equal(stale.cdp.connecting, false);
      assert.equal(stale.activeTasks, 0);

      // 1. When a replacement port accepts TCP but immediately rejects HTTP Upgrade, check-deps wakes once and fails fast without claiming an approval popup.
      rejectServer = http.createServer((_req, res) => {
        res.writeHead(403);
        res.end('forbidden');
      });
      rejectServer.on('upgrade', (_req, socket) => {
        socket.write('HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n');
        socket.destroy();
      });
      await new Promise((resolve, reject) => {
        rejectServer.once('error', reject);
        rejectServer.listen(0, '127.0.0.1', resolve);
      });
      writeDevToolsPort(instance.env.LOCALAPPDATA, 'edge', rejectServer.address().port);

      const statusOnlyBefore = spawnNode([checkDepsScript, '--browser', 'edge', '--mode', 'existing', '--status-only', '--no-probe', '--json'], instance.env);
      assert.equal(await waitForExit(statusOnlyBefore, 10000), 1);
      const statusOnlyReport = JSON.parse(statusOnlyBefore.stdoutText);
      assert.equal(statusOnlyReport.status, 'stale_proxy');

      const rejectedWake = spawnNode([checkDepsScript, '--browser', 'edge', '--mode', 'existing', '--no-probe', '--json'], instance.env);
      const rejectedStarted = Date.now();
      assert.equal(await waitForExit(rejectedWake, 10000), 1);
      const rejectedElapsed = Date.now() - rejectedStarted;
      assert.ok(rejectedElapsed < 8000, `rejected handshake should fail fast without 20s wait, took ${rejectedElapsed}ms`);
      assert.doesNotMatch(rejectedWake.stderrText, /浏览器可能有授权弹窗/);
      await new Promise((resolve) => rejectServer.close(resolve));
      rejectServer = null;

      // 2. Once real CDP server comes back on a new DevToolsActivePort, non-status-only check-deps wakes the existing Broker PID and passes controlProbe.
      mock2 = await startMockCdpServer('edge');
      writeDevToolsPort(instance.env.LOCALAPPDATA, 'edge', mock2.port);
      assert.equal((await getHealth(instance.port)).connected, false, 'broker must stay idle until check-deps or /v2 wakes it');

      const statusOnlyStillStale = spawnNode([checkDepsScript, '--browser', 'edge', '--mode', 'existing', '--status-only', '--no-probe', '--json'], instance.env);
      assert.equal(await waitForExit(statusOnlyStillStale, 10000), 1);
      assert.equal(mock2.totalConnections, 0, '--status-only must not wake or connect');

      const recovered = spawnNode([checkDepsScript, '--browser', 'edge', '--mode', 'existing', '--json'], instance.env);
      assert.equal(await waitForExit(recovered, 30000), 0, `${recovered.stdoutText}\n${recovered.stderrText}`);
      const report = JSON.parse(recovered.stdoutText);
      assert.equal(report.ok, true);
      assert.equal(report.ready, true);
      assert.equal(report.reused, true);
      assert.equal(report.controlProbe.passed, true);
      const after = await getHealth(instance.port);
      assert.equal(after.pid, before.pid, 'must retain the original existing Broker PID');
      assert.equal(after.connected, true);
      assert.equal(after.cdp.connecting, false);
      assert.equal(after.chromePort, mock2.port);
      return { originalPidRetained: true, statusOnlyStayedReadOnly: true, rejectedFastFailMs: rejectedElapsed, newCdpPort: after.chromePort };
    } finally {
      if (rejectServer) await new Promise((resolve) => rejectServer.close(resolve));
      await stopIsolatedProxy(instance);
      if (mock2) await mock2.close();
    }
  });

  await runTest('explicit-proxy-stop-does-not-reconnect', async () => {
    const mock = await startMockCdpServer('edge');
    const instance = await startIsolatedProxy(mock);
    try {
      const before = mock.totalConnections;
      await stopIsolatedProxy(instance);
      await delay(600);
      assert.equal(mock.totalConnections, before);
      assert.equal(await getHealth(instance.port), null);
      return { stoppedProxyStaysStopped: true, noNewConnection: true };
    } finally { await mock.close(); }
  });

  await runTest('proxy-restart-keeps-tabs-but-clears-task-tokens-and-ownership', async () => {
    const task = await createTask(edgeBase);
    const tab = await createTab(edgeBase, task, 'https://example.test/restart');
    const before = await waitForHealth(edgeProxyPort);
    await stopPid(before.pid);
    await waitForNoHealth(edgeProxyPort);
    assert.ok(edgeMock.targets.has(tab.targetId), 'stopping a proxy must not close browser tabs');
    edgeProxyChild = spawnNode([proxyScript, '--browser', 'edge'], baseEnv);
    await waitForHealth(edgeProxyPort);
    await waitUntil(async () => (await getHealth(edgeProxyPort))?.connected, 'restarted Edge proxy connection');
    const oldToken = await getJson(edgeBase, '/v2/tabs', task.taskToken);
    assertError(oldToken, 401, 'UNAUTHORIZED');
    assert.ok(edgeMock.targets.has(tab.targetId), 'old task tab remains as a user tab after restart');
    return { tabPreserved: true, oldTokenRejected: true };
  });

  await runTest('stopping-edge-does-not-affect-chrome', async () => {
    edgeHealth = await waitForHealth(edgeProxyPort);
    chromeHealth = await waitForHealth(chromeProxyPort);
    assert.ok(edgeHealth.pid, 'health 应暴露 Edge Proxy PID');
    assert.ok(chromeHealth.pid, 'health 应暴露 Chrome Proxy PID');
    await stopPid(edgeHealth.pid);
    await waitForNoHealth(edgeProxyPort);
    const after = await waitForHealth(chromeProxyPort);
    assert.equal(after.browser?.id, 'chrome');
    assert.equal(after.protocolVersion, 2);
    const capabilities = await getJson(chromeBase, '/capabilities');
    assert.equal(capabilities.status, 200);
    return { stopped: 'edge', unaffected: 'chrome', chromePid: after.pid };
  });

  await runTest('concurrent-start-has-one-live-proxy', async () => {
    const proxyPort = await freePort();
    const env = { ...baseEnv, CDP_PROXY_PORT: String(proxyPort), WEB_ACCESS_EDGE_PORT: String(proxyPort) };
    const connectionsBefore = edgeMock.totalConnections;
    const children = Array.from({ length: 20 }, () => spawnNode([proxyScript, '--browser', 'edge'], env));
    const health = await waitForHealth(proxyPort);
    await delay(1500);
    const alive = children.filter((child) => child.exitCode === null);
    assert.equal(alive.length, 1, `同一端口仍有 ${alive.length} 个存活 Proxy 进程`);
    assert.equal(edgeMock.totalConnections - connectionsBefore, 1, '并发输家不得连接浏览器 CDP');
    assert.equal(health.browser?.id, 'edge');
    assert.equal(health.protocolVersion, 2);
    await Promise.all(children.map(stopChild));
    return {
      attempted: children.length,
      liveProcesses: alive.length,
      newCdpWebSockets: edgeMock.totalConnections - connectionsBefore,
      proxyPid: health.pid || null,
    };
  });

  await runTest('cli-log-file-and-devtools-path-rediscovery', async () => {
    const mock1 = await startMockCdpServer('edge');
    let mock2 = null;
    let child = null;
    try {
      const isolatedRoot = fs.mkdtempSync(path.join(tempRoot, 'cli-flags-'));
      const isolatedLocal = path.join(isolatedRoot, 'LocalAppData');
      const customDir = path.join(isolatedRoot, 'custom profile 路径');
      const customDevTools = path.join(customDir, 'DevToolsActivePort');
      const logFile = path.join(isolatedRoot, 'logs', 'proxy-cli.log');
      fs.mkdirSync(customDir, { recursive: true });
      fs.mkdirSync(path.join(isolatedLocal, 'web-access'), { recursive: true });
      fs.writeFileSync(customDevTools, `${mock1.port}\n/devtools/browser/edge\n`, 'utf8');
      fs.writeFileSync(
        path.join(isolatedLocal, 'web-access', 'config.env'),
        [
          'WEB_ACCESS_BROWSER=edge',
          'WEB_ACCESS_BROWSER_MODE=managed',
          'WEB_ACCESS_EDGE_PORT=3456',
          'WEB_ACCESS_EDGE_MANAGED_PORT=3458',
          'WEB_ACCESS_CHROME_PORT=3457',
        ].join('\n') + '\n',
        'utf8',
      );
      const proxyPort = await freePort();
      const env = {
        ...process.env,
        WEB_ACCESS_TEST_MODE: '1',
        WEB_ACCESS_TEST_ROOT: isolatedRoot,
        LOCALAPPDATA: isolatedLocal,
        WEB_ACCESS_EDGE_PORT: String(proxyPort),
        CDP_PROXY_PORT: String(proxyPort),
      };
      delete env.WEB_ACCESS_EDGE_DEVTOOLS_PATH;

      // 1. Early config error is captured by --log-file
      const badChild = spawnNode([
        proxyScript,
        '--browser', 'edge',
        '--broker-profile-mode', 'invalid-mode',
        '--log-file', logFile,
      ], env);
      const badExit = await waitForExit(badChild, 10000);
      assert.equal(badExit, 2);
      const earlyLog = fs.readFileSync(logFile, 'utf8');
      assert.match(earlyLog, /Invalid broker profile mode: invalid-mode/);

      // 2. Relative or empty --devtools-path is rejected early and logged
      const relChild = spawnNode([
        proxyScript,
        '--browser', 'edge',
        '--devtools-path', 'relative/DevToolsActivePort',
        '--log-file', logFile,
      ], env);
      const relExit = await waitForExit(relChild, 10000);
      assert.equal(relExit, 2);
      assert.match(fs.readFileSync(logFile, 'utf8'), /--devtools-path must be an absolute path/);

      const emptyDevToolsChild = spawnNode([
        proxyScript,
        '--browser', 'edge',
        '--devtools-path=',
        '--log-file', logFile,
      ], env);
      assert.equal(await waitForExit(emptyDevToolsChild, 10000), 2);
      assert.match(fs.readFileSync(logFile, 'utf8'), /--devtools-path requires a non-empty value/);

      // 3. Running proxy appends to --log-file and follows --devtools-path across reconnect
      child = spawnNode([
        proxyScript,
        '--browser', 'edge',
        '--broker-profile-mode', 'existing',
        '--devtools-path', customDevTools,
        '--log-file', logFile,
      ], env);
      await waitUntil(async () => {
        const h = await getHealth(proxyPort);
        return h?.connected === true && h.cdp?.lastHandshakeAt && h.chromePort === mock1.port;
      }, 'proxy connected via --devtools-path');
      mock2 = await startMockCdpServer('edge');
      fs.writeFileSync(customDevTools, `${mock2.port}\n/devtools/browser/edge\n`, 'utf8');
      await mock1.close();
      await waitUntil(async () => {
        const h = await getHealth(proxyPort);
        return h?.connected === true && h.cdp?.lastHandshakeAt && h.chromePort === mock2.port;
      }, 'proxy reconnected via --devtools-path to mock2');
      const finalLog = fs.readFileSync(logFile, 'utf8');
      assert.match(finalLog, /Invalid broker profile mode: invalid-mode/);
      assert.match(finalLog, new RegExp(`listening on http://127\\.0\\.0\\.1:${proxyPort}`));
      assert.match(finalLog, new RegExp(`Connected to browser CDP port ${mock1.port}`));
      assert.match(finalLog, new RegExp(`Connected to browser CDP port ${mock2.port}`));
      return { earlyErrorLogged: true, appendedAcrossRuns: true, reconnectedPort: mock2.port };
    } finally {
      if (child) await stopChild(child);
      await mock1.close().catch(() => {});
      if (mock2) await mock2.close().catch(() => {});
    }
  });

  await runTest('atomic-bind-and-fatal-error-guard', async () => {
    assert.ok(!proxySource.includes('function checkPortAvailable'), '仍存在先探测端口再监听的竞态窗口');
    assert.match(proxySource, /server\.once\('error',[\s\S]*EADDRINUSE/);
    assert.match(proxySource, /uncaughtException[\s\S]*process\.exit\(1\)/);
    return { atomicListen: true, eaddrinuseHandled: true, fatalErrorsExit: true };
  });
} finally {
  const liveEdge = await getHealth(edgeProxyPort);
  const liveChrome = await getHealth(chromeProxyPort);
  if (liveEdge?.pid) await stopPid(liveEdge.pid);
  if (liveChrome?.pid) await stopPid(liveChrome.pid);
  await stopChild(edgeProxyChild);
  await stopChild(chromeProxyChild);
  for (const child of [...ownedChildren]) await stopChild(child);
  await edgeMock.close();
  await chromeMock.close();
  verifyTemporaryTreeIsUnlinked(tempRoot);
  fs.rmSync(tempRoot, { recursive: true, force: true });
  if (fs.existsSync(tempRoot)) throw new Error('Temporary integration directory was not removed');
}

const report = {
  skillRoot,
  generatedAt: new Date().toISOString(),
  passed: results.filter((result) => result.passed).length,
  failed: results.filter((result) => !result.passed).length,
  results,
};

if (outputPath) {
  fs.mkdirSync(path.dirname(outputPath), { recursive: true });
  fs.writeFileSync(outputPath, `${JSON.stringify(report, null, 2)}\n`);
}
process.stdout.write(`${JSON.stringify(report, null, 2)}\n`);
process.exitCode = report.failed ? 1 : 0;
