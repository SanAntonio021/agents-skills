#!/usr/bin/env node
// web-access dual-proxy.2: task-scoped CDP proxy protocol v2.

import crypto from 'node:crypto';
import fs from 'node:fs';
import { startPageDownload, downloadUrlAllowed } from './download-page.mjs';
import { loginAutofillExpression, loginFormProgram, accessProbe } from './browser-access.mjs';
import { readLoginCredential, credentialStoreInfo } from './login-credentials.mjs';
import { loadFederatedProviders, hostMatches, classifyReleaseAttributes, classifyTermsStatement, consentPageProgram,
  registrableDomain, extractSamlRequestInfo } from './federated-access.mjs';
import { createPageFrames, FrameError } from './page-frames.mjs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { URL } from 'node:url';
import { selectBrowser, findFallbackPort } from './browser-discovery.mjs';
import { getProxyPort, readConfig, RuntimeConfigError } from './runtime-config.mjs';
import { BROKER_VERSION } from './broker-version.mjs';
import { focusBrowserWindow } from './window-focus.mjs';
// Integration tests simulate a Broker left over from an older release.
const REPORTED_BROKER_VERSION = process.env.WEB_ACCESS_TEST_MODE === '1' && process.env.WEB_ACCESS_TEST_REPORTED_BROKER_VERSION
  ? process.env.WEB_ACCESS_TEST_REPORTED_BROKER_VERSION : BROKER_VERSION;

function parseArgValue(name) {
  const argv = process.argv.slice(2);
  for (let index = 0; index < argv.length; index++) {
    if (argv[index] === name && argv[index + 1]) return argv[index + 1];
    if (argv[index].startsWith(`${name}=`)) return argv[index].slice(name.length + 1);
  }
  return null;
}

function parseStrictArgValue(name) {
  const argv = process.argv.slice(2);
  for (let index = 0; index < argv.length; index++) {
    if (argv[index] === name) {
      const next = argv[index + 1];
      if (!next || next.startsWith('--')) {
        console.error(`[CDP Proxy] ${name} requires a non-empty value.`);
        process.exit(2);
      }
      return next;
    }
    if (argv[index].startsWith(`${name}=`)) {
      const value = argv[index].slice(name.length + 1);
      if (!value) {
        console.error(`[CDP Proxy] ${name} requires a non-empty value.`);
        process.exit(2);
      }
      return value;
    }
  }
  return null;
}

const LOG_FILE = parseStrictArgValue('--log-file');
let logFd = null;
if (LOG_FILE) {
  try {
    const resolvedLogFile = path.resolve(LOG_FILE);
    fs.mkdirSync(path.dirname(resolvedLogFile), { recursive: true });
    logFd = fs.openSync(resolvedLogFile, 'a');
    const wrapStreamWrite = (stream) => {
      const originalWrite = stream.write.bind(stream);
      stream.write = (chunk, encoding, callback) => {
        const enc = typeof encoding === 'string' ? encoding : undefined;
        try {
          const buffer = Buffer.isBuffer(chunk) ? chunk : Buffer.from(String(chunk), enc || 'utf8');
          if (logFd !== null) fs.writeSync(logFd, buffer);
        } catch {}
        return originalWrite(chunk, encoding, callback);
      };
    };
    wrapStreamWrite(process.stdout);
    wrapStreamWrite(process.stderr);
    process.once('exit', () => {
      if (logFd !== null) {
        try { fs.closeSync(logFd); } catch {}
        logFd = null;
      }
    });
  } catch (error) {
    console.error(`[CDP Proxy] Failed to open --log-file ${LOG_FILE}: ${error.message}`);
    process.exit(2);
  }
}

const PROTOCOL_VERSION = 2;
const BROWSER_OVERRIDE = parseBrowserArg();
const RAW_DEVTOOLS_PATH = parseStrictArgValue('--devtools-path');
if (RAW_DEVTOOLS_PATH !== null && !path.isAbsolute(RAW_DEVTOOLS_PATH)) {
  console.error(`[CDP Proxy] --devtools-path must be an absolute path: ${RAW_DEVTOOLS_PATH}`);
  process.exit(2);
}
const DEVTOOLS_PATH = RAW_DEVTOOLS_PATH ? path.resolve(RAW_DEVTOOLS_PATH) : null;
const PROFILE_MODE = parseArgValue('--broker-profile-mode') ||
  (process.env.WEB_ACCESS_PROFILE_MODE === 'managed' ? 'managed' : 'existing');
const MANAGED_INSTANCE_ID = parseArgValue('--managed-instance-id') ||
  process.env.WEB_ACCESS_MANAGED_INSTANCE_ID ||
  null;
if (!['managed', 'existing'].includes(PROFILE_MODE)) {
  console.error(`[CDP Proxy] Invalid broker profile mode: ${PROFILE_MODE}`);
  process.exit(2);
}
if (PROFILE_MODE === 'managed' && !MANAGED_INSTANCE_ID) {
  console.error('[CDP Proxy] Managed profile mode requires --managed-instance-id.');
  process.exit(2);
}
let CONFIGURED_BROWSER;
let PORT;
try {
  CONFIGURED_BROWSER = BROWSER_OVERRIDE || readConfig().WEB_ACCESS_BROWSER;
  PORT = getProxyPort(CONFIGURED_BROWSER, { mode: PROFILE_MODE, includeLegacyCdpPort: true });
} catch (error) {
  const code = error instanceof RuntimeConfigError ? error.code : 'config_error';
  console.error(`[CDP Proxy] ${code}: ${error.message}`);
  process.exit(error?.exitCode || 1);
}
const TASK_LIMIT = parsePositiveInt(process.env.CDP_TASK_LIMIT, 32);
const TASK_IDLE_TIMEOUT = parsePositiveInt(process.env.CDP_TASK_IDLE_TIMEOUT || process.env.CDP_TASK_ACTIVE_TIMEOUT, 30 * 60_000);
const HANDOFF_TIMEOUT = parsePositiveInt(process.env.CDP_HANDOFF_TIMEOUT || process.env.CDP_TASK_HANDOFF_TIMEOUT, 30 * 60_000);
const TAB_IDLE_TIMEOUT = parsePositiveInt(process.env.CDP_TAB_IDLE_TIMEOUT, 15 * 60_000);
const TERMINAL_RETENTION = parsePositiveInt(process.env.CDP_TERMINAL_RETENTION, 5 * 60_000);
const SNAPSHOT_CACHE_TIMEOUT = parsePositiveInt(process.env.CDP_SNAPSHOT_CACHE_TIMEOUT, 60_000);
const CDP_COMMAND_TIMEOUT = parsePositiveInt(process.env.CDP_COMMAND_TIMEOUT, 30_000);
const CLEANUP_INTERVAL = Math.min(60_000, Math.max(250, Math.floor(Math.min(
  TASK_IDLE_TIMEOUT,
  HANDOFF_TIMEOUT,
  TAB_IDLE_TIMEOUT,
  TERMINAL_RETENTION,
) / 4)));
const MAX_BODY_BYTES = 2 * 1024 * 1024;
const DOWNLOAD_MAX_BYTES_DEFAULT = 50_000_000;
const DOWNLOAD_MAX_BYTES_HARD = 200_000_000;
const DOWNLOAD_CHUNK_CHARS = 262_144;
const DOWNLOAD_MAX_WRAPPER_DEPTH = 2;
const DOWNLOAD_ALLOWED_HOSTS_LIMIT = 10;
const SCREENSHOT_MAX_FULLPAGE_PX = 16_384;
const LOGIN_GUARD_WINDOW_MS = Math.min(15_000, parsePositiveInt(process.env.WEB_ACCESS_LOGIN_GUARD_MS, 5_000));
const ACCESS_SETTLE_MS = Math.min(20_000, parsePositiveInt(process.env.WEB_ACCESS_ACCESS_SETTLE_MS, 10_000));
const OVERLAY_SETTLE_MS = Math.min(2_000, parsePositiveInt(process.env.WEB_ACCESS_OVERLAY_SETTLE_MS, 300));
const LEGACY_PATHS = new Set([
  '/targets', '/new', '/close', '/navigate', '/back', '/eval', '/click',
  '/clickAt', '/setFiles', '/scroll', '/screenshot', '/info',
]);
const INTERACTIVE_ROLES = new Set([
  'button', 'checkbox', 'combobox', 'gridcell', 'link', 'listbox', 'menuitem',
  'menuitemcheckbox', 'menuitemradio', 'option', 'radio', 'scrollbar', 'searchbox',
  'slider', 'spinbutton', 'switch', 'tab', 'textbox', 'treeitem',
]);

let WS;
if (typeof globalThis.WebSocket !== 'undefined') {
  WS = globalThis.WebSocket;
} else {
  try {
    WS = (await import('ws')).default;
  } catch {
    console.error('[CDP Proxy] Node.js 22+ or the ws package is required.');
    process.exit(1);
  }
}

let ws = null;
let connectingPromise = null;
let chromePort = null;
let chromeWsPath = null;
let connectedBrowser = null;
let pinnedBrowserId = null;
let commandSequence = 0;
let cdpHandshakeAt = null;
let dialogSequence = 0;
let shutdownStarted = false;
let reconnectTimer = null;
let cleanupRunning = false;

const pendingCommands = new Map();
const sessions = new Map();
const sessionTargets = new Map();
const initializedSessions = new Set();
const guardedSessions = new Set();
const downloadPolicies = new Map();
const loginAttempts = new Map();
const loginGuards = new Map();
let controlProbe = { passed: null, checkedAt: null };
const tasks = new Map();
const tokenTasks = new Map();
const tabOwners = new Map();
const targetLocks = new Map();
const snapshots = new Map();
const dialogs = new Map();
const dialogOpenWaiters = new Map();
const lifecycle = new Map();
const startupIdempotency = new Map();
const lateCommandHandlers = new Map();
const terminalOpeners = new Map();
const claimingTargets = new Map();

class ApiError extends Error {
  constructor(status, code, message, details = undefined) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

class CdpTimeoutError extends Error {
  constructor(method) {
    super(`CDP command timed out: ${method}`);
    this.method = method;
  }
}

function parsePort(raw, name) {
  const value = Number(raw);
  if (!Number.isInteger(value) || value < 1 || value > 65535) {
    console.error(`[CDP Proxy] ${name} must be an integer from 1 to 65535; received ${JSON.stringify(raw)}.`);
    process.exit(1);
  }
  return value;
}

function parsePositiveInt(raw, fallback) {
  if (raw === undefined || raw === '') return fallback;
  const value = Number(raw);
  return Number.isFinite(value) && value > 0 ? Math.floor(value) : fallback;
}

function parseBrowserArg() {
  return parseArgValue('--browser');
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function delayOrAbort(ms, signal) {
  if (signal.aborted) return Promise.resolve();
  return new Promise((resolve) => {
    const finish = () => {
      clearTimeout(timer);
      signal.removeEventListener('abort', finish);
      resolve();
    };
    const timer = setTimeout(finish, ms);
    signal.addEventListener('abort', finish, { once: true });
  });
}

function digest(value) {
  return crypto.createHash('sha256').update(value).digest('hex');
}

function randomId(prefix, bytes = 16) {
  return `${prefix}_${crypto.randomBytes(bytes).toString('base64url')}`;
}

function websocketOpen() {
  return Boolean(ws && (ws.readyState === WS.OPEN || ws.readyState === 1));
}

function websocketUrl(port, wsPath) {
  return wsPath ? `ws://127.0.0.1:${port}${wsPath}` : `ws://127.0.0.1:${port}/devtools/browser`;
}

async function discoverBrowser() {
  const result = await selectBrowser(BROWSER_OVERRIDE, { edgeDevToolsPath: DEVTOOLS_PATH });
  if (result.kind === 'ok') {
    if (pinnedBrowserId && pinnedBrowserId !== result.browser.id) {
      throw new Error(`Proxy is pinned to ${pinnedBrowserId}; refusing ${result.browser.id}.`);
    }
    pinnedBrowserId = result.browser.id;
    connectedBrowser = {
      id: result.browser.id,
      label: result.browser.label,
      source: result.source,
      profileMode: PROFILE_MODE,
    };
    return { port: result.browser.port, wsPath: result.browser.wsPath };
  }
  if (result.kind === 'mismatch') {
    const expected = result.override || result.configured;
    throw new Error(
      `${expected} is not available. Open the browser, then enable Allow remote debugging at ` +
      `${expected}://inspect/#remote-debugging.`,
    );
  }
  if (pinnedBrowserId) {
    throw new Error(`Pinned browser ${pinnedBrowserId} is no longer available.`);
  }
  const fallbackPort = await findFallbackPort();
  if (fallbackPort !== null) {
    connectedBrowser = { id: 'unknown', label: 'Manual debugging port', source: 'fallback' };
    return { port: fallbackPort, wsPath: null };
  }
  throw new Error('No browser remote-debugging endpoint is available.');
}

function addWsListener(socket, event, listener) {
  if (socket.on) socket.on(event, listener);
  else socket.addEventListener(event, listener);
}

function rejectPendingCommands(error) {
  for (const { reject, timer } of pendingCommands.values()) {
    clearTimeout(timer);
    reject(error);
  }
  pendingCommands.clear();
  lateCommandHandlers.clear();
}

function clearLogicalOwnership() {
  for (const task of tasks.values()) {
    for (const controller of task.waits.keys()) controller.abort('proxy_disconnected');
  }
  tasks.clear();
  tokenTasks.clear();
  tabOwners.clear();
  targetLocks.clear();
  snapshots.clear();
  dialogs.clear();
  for (const waiters of dialogOpenWaiters.values()) for (const finish of waiters) finish(false);
  dialogOpenWaiters.clear();
  lifecycle.clear();
  startupIdempotency.clear();
  terminalOpeners.clear();
  claimingTargets.clear();
  sessions.clear();
  sessionTargets.clear();
  initializedSessions.clear();
  guardedSessions.clear();
  downloadPolicies.clear();
  loginAttempts.clear();
  loginGuards.clear();
  controlProbe = { passed: null, checkedAt: null };
}

async function connect() {
  if (websocketOpen()) return;
  if (connectingPromise) return connectingPromise;
  connectingPromise = (async () => {
    if (!chromePort) {
      const discovered = await discoverBrowser();
      chromePort = discovered.port;
      chromeWsPath = discovered.wsPath;
    }
    const socket = new WS(websocketUrl(chromePort, chromeWsPath));
    ws = socket;
    let initialized = false;
    await new Promise((resolve, reject) => {
      let opened = false;
      addWsListener(socket, 'open', () => {
        opened = true;
        resolve();
      });
      addWsListener(socket, 'error', (event) => {
        const message = event?.message || event?.error?.message || 'WebSocket connection failed';
        if (!opened) reject(new Error(message));
        else console.error('[CDP Proxy] WebSocket error:', message);
      });
      addWsListener(socket, 'close', () => {
        if (ws !== socket) return;
        ws = null;
        chromePort = null;
        chromeWsPath = null;
        cdpHandshakeAt = null;
        connectingPromise = null;
        rejectPendingCommands(new Error('Browser connection closed.'));
        clearLogicalOwnership();
        console.log('[CDP Proxy] Browser connection closed; task ownership was cleared.');
        // One bounded retry after an established connection drops; no background retry loop.
        // Failed handshakes never schedule retries, and shutdown cancels the pending attempt.
        if (initialized && !shutdownStarted && !reconnectTimer) {
          reconnectTimer = setTimeout(() => {
            reconnectTimer = null;
            if (shutdownStarted) return;
            connect().catch((error) => console.error('[CDP Proxy] Browser reconnect failed:', error.message));
          }, 250);
          reconnectTimer.unref();
        }
      });
      addWsListener(socket, 'message', (event) => {
        try {
          const raw = typeof event === 'string' ? event : (event.data ?? event);
          const message = JSON.parse(typeof raw === 'string' ? raw : raw.toString());
          handleCdpMessage(message);
        } catch (error) {
          console.error('[CDP Proxy] Ignored malformed CDP message:', error.message);
        }
      });
    });
    await sendCDP('Browser.getVersion');
    await sendCDP('Target.setDiscoverTargets', { discover: true });
    initialized = true;
    cdpHandshakeAt = new Date().toISOString();
    console.log(`[CDP Proxy] Connected to browser CDP port ${chromePort}.`);
  })();
  const attempt = connectingPromise;
  try {
    await attempt;
  } catch (error) {
    if (ws) {
      try { ws.close(); } catch {}
    }
    ws = null;
    chromePort = null;
    chromeWsPath = null;
    cdpHandshakeAt = null;
    throw error;
  } finally {
    if (connectingPromise === attempt) connectingPromise = null;
  }
}

function handleCdpMessage(message) {
  if (message.id && pendingCommands.has(message.id)) {
    const pending = pendingCommands.get(message.id);
    clearTimeout(pending.timer);
    pendingCommands.delete(message.id);
    if (message.error) pending.reject(new Error(`${pending.method}: ${message.error.message || 'CDP error'}`));
    else pending.resolve(message.result || {});
    return;
  }
  if (message.id && lateCommandHandlers.has(message.id)) {
    const late = lateCommandHandlers.get(message.id);
    lateCommandHandlers.delete(message.id);
    if (!message.error) {
      void Promise.resolve(late.onResult(message.result || {})).catch((error) => {
        console.error(`[CDP Proxy] Late ${late.method} result handling failed:`, error.message);
      });
    }
    return;
  }
  if (!message.method) return;
  const { method, params = {}, sessionId } = message;
  if (method === 'Target.attachedToTarget') {
    const targetId = params.targetInfo?.targetId;
    if (targetId && tabOwners.has(targetId)) {
      sessions.set(targetId, params.sessionId);
      sessionTargets.set(params.sessionId, targetId);
    }
    return;
  }
  if (method === 'Target.detachedFromTarget') {
    const targetId = sessionTargets.get(params.sessionId);
    if (targetId) sessions.delete(targetId);
    sessionTargets.delete(params.sessionId);
    initializedSessions.delete(params.sessionId);
    guardedSessions.delete(params.sessionId);
    return;
  }
  if (method === 'Target.targetCreated') {
    const info = params.targetInfo;
    if (info?.type === 'page' && info.openerId) void handlePopupCreated(info);
    return;
  }
  if (method === 'Target.targetInfoChanged') {
    const info = params.targetInfo;
    const owner = info?.targetId ? tabOwners.get(info.targetId) : null;
    if (!owner) return;
    const entry = owner;
    if (entry.url !== undefined && entry.url !== info.url) invalidateTarget(info.targetId, 'navigation');
    entry.url = info.url;
    recordTabHost(entry, info.url);
    entry.title = info.title;
    return;
  }
  if (method === 'Target.targetDestroyed') {
    removeOwnedTab(params.targetId);
    return;
  }
  const targetId = sessionId ? sessionTargets.get(sessionId) : null;
  if (!targetId || !tabOwners.has(targetId)) return;
  if (method === 'Page.domContentEventFired') {
    lifecycleState(targetId).domcontentloaded = true;
  } else if (method === 'Page.loadEventFired') {
    lifecycleState(targetId).domcontentloaded = true;
    lifecycleState(targetId).load = true;
  } else if (method === 'Page.frameNavigated' && !params.frame?.parentId) {
    lifecycle.set(targetId, { domcontentloaded: false, load: false });
    invalidateTarget(targetId, 'navigation');
  } else if (method === 'Page.javascriptDialogOpening') {
    dialogs.set(targetId, {
      generation: ++dialogSequence,
      type: params.type,
      message: params.message,
      defaultPrompt: params.defaultPrompt || '',
      url: params.url || '',
    });
    const waiters = dialogOpenWaiters.get(targetId);
    if (waiters) for (const finish of [...waiters]) finish(true);
  } else if (method === 'Page.javascriptDialogClosed') {
    dialogs.delete(targetId);
    invalidateTarget(targetId, 'dialog');
  } else if (method === 'DOM.documentUpdated') {
    invalidateTarget(targetId, 'document_updated');
  } else if (method === 'Network.requestWillBeSent') {
    if (params.type !== 'Document' || (params.frameId && params.frameId !== targetId)) return;
    const owner = tabOwners.get(targetId);
    const rawUrl = params.request?.url;
    if (!owner || !rawUrl) return;
    recordTabHost(owner, rawUrl);
    const saml = extractSamlRequestInfo(rawUrl, params.request?.postData);
    if (saml?.spEntityId && owner.inFederation) owner.samlRequest = saml;
  } else if (method === 'Fetch.requestPaused') {
    const policy = downloadPolicies.get(sessionId);
    const guard = policy ? null : loginGuards.get(sessionId);
    let permitted;
    if (guard) {
      permitted = !isProtectedDownloadUrl(params.request?.url) && loginRequestPermitted(guard, params, targetId);
    } else {
      permitted = policy && downloadUrlAllowed(params.request?.url, policy) &&
        !isProtectedDownloadUrl(params.request?.url);
      if (policy && !permitted) policy.blocked = true;
    }
    void sendCDP(permitted ? 'Fetch.continueRequest' : 'Fetch.failRequest', {
      requestId: params.requestId, ...(permitted ? {} : { errorReason: 'BlockedByClient' }),
    }, sessionId).catch(() => {});
  }
}

function sendCDP(method, params = {}, sessionId = null, timeoutMs = CDP_COMMAND_TIMEOUT, options = {}) {
  return new Promise((resolve, reject) => {
    if (!websocketOpen()) return reject(new Error('Browser WebSocket is not connected.'));
    const id = ++commandSequence;
    const payload = { id, method, params };
    if (sessionId) payload.sessionId = sessionId;
    const timer = setTimeout(() => {
      pendingCommands.delete(id);
      if (typeof options.onLateResult === 'function') {
        lateCommandHandlers.set(id, {
          method,
          onResult: options.onLateResult,
          expiresAt: Date.now() + TERMINAL_RETENTION,
        });
      }
      reject(new CdpTimeoutError(method));
    }, timeoutMs);
    pendingCommands.set(id, { resolve, reject, timer, method });
    try {
      ws.send(JSON.stringify(payload));
    } catch (error) {
      clearTimeout(timer);
      pendingCommands.delete(id);
      reject(error);
    }
  });
}

async function ensureSession(targetId) {
  if (sessions.has(targetId)) return sessions.get(targetId);
  const result = await sendCDP('Target.attachToTarget', { targetId, flatten: true });
  if (!result.sessionId) throw new Error('Target.attachToTarget returned no sessionId.');
  sessions.set(targetId, result.sessionId);
  sessionTargets.set(result.sessionId, targetId);
  await initializeSession(result.sessionId);
  return result.sessionId;
}

async function initializeSession(sessionId) {
  if (initializedSessions.has(sessionId)) return;
  await Promise.all([
    sendCDP('Page.enable', {}, sessionId),
    sendCDP('Runtime.enable', {}, sessionId),
    sendCDP('DOM.enable', {}, sessionId),
    sendCDP('Accessibility.enable', {}, sessionId),
  ]);
  initializedSessions.add(sessionId);
  // Passive: lets the Broker read the SP entityID from SAML requests that pass
  // through redirects (see Network.requestWillBeSent). No bodies are kept.
  await sendCDP('Network.enable', { maxTotalBufferSize: 1024, maxResourceBufferSize: 1024, maxPostDataSize: 65536 }, sessionId).catch(() => {});
  if (chromePort && !guardedSessions.has(sessionId)) {
    try {
      await sendCDP('Fetch.enable', { patterns: [
        { urlPattern: `http://127.0.0.1:${chromePort}/*`, requestStage: 'Request' },
        { urlPattern: `http://localhost:${chromePort}/*`, requestStage: 'Request' },
      ] }, sessionId);
      guardedSessions.add(sessionId);
    } catch {}
  }
}

function newTask() {
  const now = Date.now();
  const taskId = randomId('task', 16);
  const taskToken = crypto.randomBytes(32).toString('base64url');
  const tokenDigest = digest(taskToken);
  const task = {
    id: taskId,
    tokenDigest,
    state: 'active',
    stateSince: now,
    lastActivity: now,
    transitioning: null,
    tabs: new Set(),
    waits: new Map(),
    inFlight: 0,
    drainWaiters: new Set(),
    mutex: Promise.resolve(),
    idempotency: new Map(),
    terminalAt: null,
    completion: null,
  };
  tasks.set(taskId, task);
  tokenTasks.set(tokenDigest, taskId);
  return { task, taskToken };
}

function isTerminal(state) {
  return state === 'completed' || state === 'expired';
}

function activeTaskCount() {
  let count = 0;
  for (const task of tasks.values()) if (!isTerminal(task.state)) count++;
  return count;
}

async function withTaskMutex(task, operation) {
  const previous = task.mutex;
  let release;
  task.mutex = new Promise((resolve) => { release = resolve; });
  await previous;
  try {
    return await operation();
  } finally {
    release();
  }
}

function requireActive(task) {
  if (task.transitioning) {
    throw new ApiError(409, 'TASK_TRANSITIONING', `Task is entering ${task.transitioning}.`);
  }
  if (task.state === 'handoff') {
    throw new ApiError(409, 'TASK_IN_HANDOFF', 'Page access is disabled during handoff.');
  }
  if (isTerminal(task.state)) {
    throw new ApiError(410, 'TASK_TERMINAL', `Task is ${task.state}.`);
  }
  if (task.state !== 'active') throw new ApiError(409, 'INVALID_TASK_STATE', `Task is ${task.state}.`);
}

function recordTabHost(entry, rawUrl) {
  let url;
  try { url = new URL(rawUrl); } catch { return; }
  const host = url.hostname.toLowerCase();
  const protocol = url.protocol;
  if (entry.lastHost === host && entry.lastProtocol === protocol) return;
  entry.lastHost = host;
  entry.lastProtocol = protocol;
  const providers = loadFederatedProviders();
  const idp = providers.identityProviders.find(item => item.hosts.includes(host) || item.loginHosts.includes(host));
  const discovery = providers.discoveryServices.some(item => hostMatches(host, item.hosts));
  if (protocol === 'https:' && (idp || discovery)) {
    if (entry.idpId && (discovery || (idp && entry.idpId !== idp.id))) {
      entry.source = null;
      entry.samlRequest = null;
      entry.insecureChain = true;
    }
    if (idp) entry.idpId = idp.id;
    entry.inFederation = true;
    return;
  }
  // Start a new flow on every external hop. Never carry an old issuer,
  // an opener's history or a prior HTTPS visit through an HTTP intermediary.
  entry.source = ['http:', 'https:'].includes(protocol) ? { host, protocol } : null;
  entry.samlRequest = null;
  entry.idpId = null;
  entry.inFederation = false;
  entry.insecureChain = protocol !== 'https:';
}

function ownTab(task, targetId, kind, openerId = null, info = {}, options = {}) {
  const openerOwner = openerId ? tabOwners.get(openerId) : null;
  const origin = options.origin || (kind === 'claimed' ? 'claimed' : kind === 'created' ? 'created' : 'popup');
  const rootKind = options.rootKind || openerOwner?.rootKind || (kind === 'claimed' ? 'claimed' : kind === 'created' ? 'created' : null);
  const entry = {
    taskId: task.id,
    targetId,
    kind,
    origin,
    rootKind,
    openerId,
    createdAt: Date.now(),
    lastAccessed: Date.now(),
    generation: 0,
    title: info.title || '',
    url: info.url || 'about:blank',
    source: null,
    samlRequest: null,
  };
  recordTabHost(entry, entry.url);
  tabOwners.set(targetId, entry);
  task.tabs.add(targetId);
  lifecycle.set(targetId, { domcontentloaded: false, load: false });
  return entry;
}

function rememberTerminalOpener(targetId, taskId, rootKind) {
  if (rootKind !== 'created') return false;
  terminalOpeners.set(targetId, {
    taskId,
    closeDescendants: true,
    expiresAt: Date.now() + TERMINAL_RETENTION,
  });
  return true;
}

function isClaimedOwner(owner) {
  return owner?.kind === 'claimed' || owner?.origin === 'claimed' || owner?.rootKind === 'claimed';
}

function isReliablyClosableCreatedOwner(owner) {
  return owner?.rootKind === 'created' && ['created', 'popup'].includes(owner.kind);
}

async function closeOwnedTarget(targetId, { taskId = null, strict = false, rememberDescendants = false } = {}) {
  const owner = tabOwners.get(targetId);
  if (!owner) return { closed: false, released: false };
  if (taskId && owner.taskId !== taskId) {
    throw new Error('Refusing to close a target owned by another task.');
  }
  if (!isReliablyClosableCreatedOwner(owner) || isClaimedOwner(owner)) {
    await detachAndReleaseTab(targetId, { strict });
    return { closed: false, released: true };
  }
  if (rememberDescendants) rememberTerminalOpener(targetId, owner.taskId, owner.rootKind);
  const result = await sendCDP('Target.closeTarget', { targetId });
  removeOwnedTab(targetId);
  return { closed: result.success !== false, released: false };
}

async function closeLateTaskTarget(info, taskId, rootKind = 'created') {
  if (!info?.targetId) return;
  const task = tasks.get(taskId);
  if (!task) return;
  const existing = tabOwners.get(info.targetId);
  if (existing && (existing.taskId !== taskId || isClaimedOwner(existing))) return;
  if (!existing) {
    ownTab(task, info.targetId, info.openerId ? 'popup' : 'created', info.openerId, info, {
      origin: rootKind,
      rootKind,
    });
  }
  try {
    await closeOwnedTarget(info.targetId, { taskId, rememberDescendants: rootKind === 'created' });
  } catch (error) {
    console.error('[CDP Proxy] Failed to close a late task target:', error.message);
  }
}

async function handlePopupCreated(info) {
  if (tabOwners.has(info.targetId)) return;
  const openerOwner = tabOwners.get(info.openerId);
  if (openerOwner) {
    const task = tasks.get(openerOwner.taskId);
    if (!task) return;
    await withTaskMutex(task, async () => {
      if (tabOwners.has(info.targetId)) return;
      if (task.state === 'completed') {
        if (openerOwner.rootKind === 'created' && task.completion?.keep === false) {
          await closeLateTaskTarget(info, task.id, openerOwner.rootKind);
        }
        return;
      }
      if (task.state === 'expired' || task.transitioning === 'completed') return;
      ownTab(task, info.targetId, 'popup', info.openerId, info);
    });
    return;
  }
  const terminal = terminalOpeners.get(info.openerId);
  if (!terminal) return;
  if (terminal.expiresAt <= Date.now()) {
    terminalOpeners.delete(info.openerId);
    return;
  }
  if (terminal.closeDescendants) await closeLateTaskTarget(info, terminal.taskId, 'created');
}

async function reconcileTaskPopups(task) {
  const result = await sendCDP('Target.getTargets');
  const targetInfos = Array.isArray(result.targetInfos) ? result.targetInfos : [];
  let changed = true;
  let adopted = 0;
  while (changed) {
    changed = false;
    for (const info of targetInfos) {
      if (info?.type !== 'page' || !info.openerId || tabOwners.has(info.targetId)) continue;
      const openerOwner = tabOwners.get(info.openerId);
      if (!openerOwner || openerOwner.taskId !== task.id) continue;
      ownTab(task, info.targetId, 'popup', info.openerId, info);
      adopted++;
      changed = true;
    }
  }
  return adopted;
}

async function navigateCreatedTarget(targetId, url) {
  const sessionId = await ensureSession(targetId);
  invalidateTarget(targetId);
  lifecycle.set(targetId, { domcontentloaded: false, load: false });
  return sendCDP('Page.navigate', { url }, sessionId);
}

async function navigateAndReleaseLateTarget(targetId, url) {
  try {
    await navigateCreatedTarget(targetId, url);
  } finally {
    // This task no longer owns the late tab, so leave it navigated for the user.
    await detachAndReleaseTab(targetId);
  }
}

async function handleLateCreatedTarget(task, result, url) {
  const targetId = result?.targetId;
  if (!targetId) return;
  await withTaskMutex(task, async () => {
    if (tabOwners.has(targetId)) return;
    if (task.state === 'active' || task.state === 'handoff') {
      ownTab(task, targetId, 'created', null, { url: 'about:blank' });
      await navigateCreatedTarget(targetId, url);
      return;
    }
    if (task.state === 'completed' && task.completion?.keep === false) {
      await closeLateTaskTarget({ targetId }, task.id);
      return;
    }
    await navigateAndReleaseLateTarget(targetId, url);
  });
}

function clearDialogOpenWaiters(targetId) {
  const waiters = dialogOpenWaiters.get(targetId);
  if (waiters) for (const finish of [...waiters]) finish(false);
  dialogOpenWaiters.delete(targetId);
}

function cancelTargetWaits(task, targetId, reason) {
  for (const [controller, waitingTargetId] of task.waits) {
    if (waitingTargetId === targetId) controller.abort(reason);
  }
}

function removeOwnedTab(targetId) {
  const owner = tabOwners.get(targetId);
  if (owner) {
    const task = tasks.get(owner.taskId);
    task?.tabs.delete(targetId);
    if (task) cancelTargetWaits(task, targetId, 'target_removed');
  }
  tabOwners.delete(targetId);
  targetLocks.delete(targetId);
  snapshots.delete(targetId);
  dialogs.delete(targetId);
  clearDialogOpenWaiters(targetId);
  lifecycle.delete(targetId);
  const sessionId = sessions.get(targetId);
  if (sessionId) {
    sessionTargets.delete(sessionId);
    initializedSessions.delete(sessionId);
    guardedSessions.delete(sessionId);
  }
  sessions.delete(targetId);
}

async function detachAndReleaseTab(targetId, { strict = false } = {}) {
  const sessionId = sessions.get(targetId);
  if (sessionId && websocketOpen()) {
    try { await sendCDP('Target.detachFromTarget', { sessionId }); }
    catch (error) { if (strict && error instanceof CdpTimeoutError) throw error; }
  }
  removeOwnedTab(targetId);
}

function assertOwned(task, targetId) {
  const owner = tabOwners.get(targetId);
  if (!owner || owner.taskId !== task.id) {
    throw new ApiError(404, 'TARGET_NOT_FOUND', 'Target was not found.');
  }
  return owner;
}

function acquireTarget(task, targetId) {
  requireActive(task);
  const owner = assertOwned(task, targetId);
  if (targetLocks.has(targetId)) {
    throw new ApiError(409, 'TARGET_BUSY', 'Another operation is active on this target.');
  }
  targetLocks.set(targetId, task.id);
  task.inFlight++;
  task.lastActivity = Date.now();
  owner.lastAccessed = Date.now();
  let released = false;
  return () => {
    if (released) return;
    released = true;
    const completedAt = Date.now();
    const currentOwner = tabOwners.get(targetId);
    if (currentOwner?.taskId === task.id) currentOwner.lastAccessed = completedAt;
    task.lastActivity = completedAt;
    if (targetLocks.get(targetId) === task.id) targetLocks.delete(targetId);
    task.inFlight = Math.max(0, task.inFlight - 1);
    if (task.inFlight === 0) {
      for (const resolve of task.drainWaiters) resolve();
      task.drainWaiters.clear();
    }
  };
}

function waitForTaskIdle(task) {
  if (task.inFlight === 0) return Promise.resolve();
  return new Promise((resolve) => task.drainWaiters.add(resolve));
}

function cancelTaskWaits(task, reason) {
  for (const controller of task.waits.keys()) controller.abort(reason);
}

function lifecycleState(targetId) {
  if (!lifecycle.has(targetId)) lifecycle.set(targetId, { domcontentloaded: false, load: false });
  return lifecycle.get(targetId);
}

function invalidateTarget(targetId) {
  const owner = tabOwners.get(targetId);
  if (owner) owner.generation++;
  snapshots.delete(targetId);
}

function waitForDialogOpen(targetId, timeoutMs = 1000) {
  let settled = false;
  let timer;
  let finish;
  const promise = new Promise((resolve) => {
    finish = (opened) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      const waiters = dialogOpenWaiters.get(targetId);
      waiters?.delete(finish);
      if (waiters?.size === 0) dialogOpenWaiters.delete(targetId);
      resolve(opened);
    };
    if (!dialogOpenWaiters.has(targetId)) dialogOpenWaiters.set(targetId, new Set());
    dialogOpenWaiters.get(targetId).add(finish);
    timer = setTimeout(() => finish(false), timeoutMs);
  });
  return { promise, cancel: () => finish(false) };
}

function authenticate(req, expectedTaskId = null) {
  const header = req.headers.authorization || '';
  const match = /^Bearer ([A-Za-z0-9_-]+)$/.exec(header);
  if (!match) throw new ApiError(401, 'UNAUTHORIZED', 'A Bearer task token is required.');
  const taskId = tokenTasks.get(digest(match[1]));
  const task = taskId ? tasks.get(taskId) : null;
  if (!task || (expectedTaskId && task.id !== expectedTaskId)) {
    throw new ApiError(401, 'UNAUTHORIZED', 'Task token is invalid.');
  }
  return task;
}

async function readBody(req) {
  const chunks = [];
  let total = 0;
  for await (const chunk of req) {
    total += chunk.length;
    if (total > MAX_BODY_BYTES) throw new ApiError(413, 'BODY_TOO_LARGE', 'Request body is too large.');
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString('utf8');
}

function parseJsonBody(raw, { allowEmpty = false } = {}) {
  if (!raw.trim()) {
    if (allowEmpty) return {};
    throw new ApiError(400, 'INVALID_JSON', 'A JSON request body is required.');
  }
  try {
    const value = JSON.parse(raw);
    if (!value || Array.isArray(value) || typeof value !== 'object') {
      throw new Error('object required');
    }
    return value;
  } catch {
    throw new ApiError(400, 'INVALID_JSON', 'Request body must be a JSON object.');
  }
}

function jsonResponse(status, value, headers = {}) {
  return {
    status,
    headers: { 'Content-Type': 'application/json; charset=utf-8', ...headers },
    body: Buffer.from(JSON.stringify(value)),
  };
}

function binaryResponse(status, body, contentType, extraHeaders = {}) {
  return { status, headers: { 'Content-Type': contentType, ...extraHeaders }, body };
}

function errorResponse(error, { mutation = false } = {}) {
  if (error instanceof CdpTimeoutError) {
    if (!mutation) {
      return jsonResponse(504, {
        error: 'CDP_TIMEOUT',
        code: 'CDP_TIMEOUT',
        message: 'The browser did not answer the read operation before the timeout.',
      });
    }
    return jsonResponse(504, {
      error: 'UNKNOWN_RESULT',
      code: 'UNKNOWN_RESULT',
      message: 'The CDP action started but its result is unknown. Do not retry with a new idempotency key.',
    });
  }
  if (error instanceof ApiError) {
    const body = { error: error.code, code: error.code, message: error.message };
    if (error.details !== undefined) body.details = error.details;
    return jsonResponse(error.status, body);
  }
  return jsonResponse(500, { error: 'INTERNAL_ERROR', code: 'INTERNAL_ERROR', message: error.message || 'Internal error.' });
}

function writeResponse(res, response) {
  res.statusCode = response.status;
  for (const [name, value] of Object.entries(response.headers || {})) res.setHeader(name, value);
  res.setHeader('Cache-Control', 'no-store');
  res.setHeader('Content-Length', response.body.length);
  res.end(response.body);
}

function mutationRequest(req, pathname) {
  if (!pathname.startsWith('/v2/')) return false;
  return req.method === 'POST' || req.method === 'DELETE';
}

function requireIdempotencyKey(req) {
  const key = req.headers['idempotency-key'];
  if (typeof key !== 'string' || !key.trim() || key.length > 200) {
    throw new ApiError(400, 'IDEMPOTENCY_KEY_REQUIRED', 'A valid Idempotency-Key header is required.');
  }
  return key;
}

async function idempotent(cache, key, fingerprint, operation) {
  const existing = cache.get(key);
  if (existing) {
    if (existing.fingerprint !== fingerprint) {
      throw new ApiError(409, 'IDEMPOTENCY_CONFLICT', 'This idempotency key was used for a different request.');
    }
    return existing.promise;
  }
  const record = { fingerprint, createdAt: Date.now(), promise: null, taskId: null };
  record.promise = (async () => {
    try {
      const response = await operation();
      if (cache === startupIdempotency && response?.status === 201) {
        try { record.taskId = JSON.parse(response.body.toString('utf8')).taskId || null; } catch {}
      }
      return response;
    }
    catch (error) { return errorResponse(error, { mutation: true }); }
  })();
  cache.set(key, record);
  return record.promise;
}

function validateHostAndOrigin(req) {
  const host = String(req.headers.host || '').toLowerCase();
  if (host !== `127.0.0.1:${PORT}` && host !== `localhost:${PORT}`) {
    throw new ApiError(403, 'INVALID_HOST', 'Host header is not allowed.');
  }
  if (req.headers.origin !== undefined) {
    throw new ApiError(403, 'ORIGIN_FORBIDDEN', 'Browser-originated requests are not allowed.');
  }
}

function capabilities() {
  return {
    protocolVersion: PROTOCOL_VERSION,
    brokerVersion: REPORTED_BROKER_VERSION,
    profileMode: PROFILE_MODE,
    taskIsolation: true,
    tabClaim: {
      enabled: PROFILE_MODE === 'existing',
      candidates: 'GET /v2/tabs/candidates',
      claim: 'POST /v2/tabs/claim',
      release: 'POST /v2/tabs/{targetId}/release',
    },
    access: {
      endpoint: 'POST /v2/tabs/{targetId}/access',
      savedLoginSubmission: true,
      exportsCredentials: false,
      scriptSubmittedForms: 'network-guarded',
      credentialHelper: { ...credentialStoreInfo(), fallbackAfterBrowserAutofill: true, returnsSecrets: false },
      federatedConsent: { maxSteps: 6, autoCategories: ['affiliation', 'organization', 'pseudonymous_id'],
        remember: 'this-service-only', returnsAttributeValues: false },
    },
    extensionOverlays: 'dismissed-once-per-action',
    userTabsVisible: false,
    maxActiveTasks: TASK_LIMIT,
    snapshot: { source: 'cdp-ax', modes: ['interactive', 'all'], defaultDepth: 12, defaultMaxNodes: 300, hardMaxNodes: 1000 },
    actions: ['click', 'fill', 'type', 'press', 'check', 'uncheck', 'select', 'hover'],
    waits: ['selector', 'text', 'url', 'domcontentloaded', 'load'],
    fallbacks: ['eval', 'click', 'click-at', 'navigate', 'back', 'scroll', 'set-files'],
    screenshot: {
      endpoint: 'GET /v2/tabs/{targetId}/screenshot',
      formats: ['png', 'jpeg'],
      defaultScope: 'viewport',
      fullPage: true,
      maxFullPageDimension: SCREENSHOT_MAX_FULLPAGE_PX,
    },
    iframe: {
      frames: 'GET /v2/tabs/{targetId}/frames',
      frameText: 'POST /v2/tabs/{targetId}/frame-text',
      frameEval: 'POST /v2/tabs/{targetId}/eval with optional frameId',
      clickAt: 'POST /v2/tabs/{targetId}/click-at',
      maxNesting: 5,
    },
    download: {
      endpoint: 'POST /v2/tabs/{targetId}/download',
      modes: ['page-fetch'],
      maxBytesDefault: DOWNLOAD_MAX_BYTES_DEFAULT,
      maxBytesHard: DOWNLOAD_MAX_BYTES_HARD,
      verifiesPdfSignature: true,
      returnsSha256: true,
      writesPartialFiles: false,
    },
    unsupported: ['cross-origin-oopif-refs', 'network-capture', 'har', 'trace', 'networkidle', 'javascript-wait'],
    security: { bind: '127.0.0.1', cors: false, taskTokenIsLocalSecurityBoundary: false },
  };
}

function requestedBrowserInfo() {
  if (!BROWSER_OVERRIDE) return null;
  const labels = { edge: 'Microsoft Edge', chrome: 'Chrome', chromium: 'Chromium', 'chrome-canary': 'Chrome Canary' };
  return {
    id: BROWSER_OVERRIDE,
    label: labels[BROWSER_OVERRIDE] || BROWSER_OVERRIDE,
    source: PROFILE_MODE === 'managed' ? 'managed' : 'override',
    profileMode: PROFILE_MODE,
  };
}

function claimedTabCount() {
  let count = 0;
  for (const owner of tabOwners.values()) if (isClaimedOwner(owner)) count++;
  return count;
}

async function targetInfo(targetId) {
  try {
    const result = await sendCDP('Target.getTargetInfo', { targetId });
    return result.targetInfo || null;
  } catch (error) {
    if (error instanceof CdpTimeoutError) throw error;
    return null;
  }
}

async function listTaskTabs(task) {
  const output = [];
  for (const targetId of [...task.tabs]) {
    const owner = tabOwners.get(targetId);
    if (!owner || owner.taskId !== task.id) continue;
    const release = acquireTarget(task, targetId);
    try {
      const info = await targetInfo(targetId);
      if (!info) {
        removeOwnedTab(targetId);
        continue;
      }
      owner.title = info.title || owner.title;
      owner.url = info.url || owner.url;
      output.push({
        targetId,
        type: info.type || 'page',
        title: info.title || '',
        url: isClaimedOwner(owner) ? sanitizedPageUrl(info.url) : (info.url || ''),
        kind: owner.kind,
        openerId: owner.openerId,
      });
    } finally {
      release();
    }
  }
  return output;
}

function axValue(value) {
  return value && typeof value === 'object' && Object.hasOwn(value, 'value') ? value.value : undefined;
}

function axProperties(node) {
  const result = {};
  for (const property of node.properties || []) result[property.name] = axValue(property.value);
  return result;
}

function interactiveAxNode(node, properties) {
  const role = String(axValue(node.role) || '').toLowerCase();
  return INTERACTIVE_ROLES.has(role) || properties.focusable === true || properties.editable === true;
}

async function buildSnapshot(task, targetId, query) {
  const owner = assertOwned(task, targetId);
  const mode = query.get('mode') || 'interactive';
  if (!['interactive', 'all'].includes(mode)) throw new ApiError(400, 'INVALID_SNAPSHOT_MODE', 'mode must be interactive or all.');
  const depth = boundedInteger(query.get('depth'), 12, 1, 50, 'depth');
  const maxNodes = boundedInteger(query.get('maxNodes'), 300, 1, 1000, 'maxNodes');
  const cacheKey = `${mode}:${depth}:${maxNodes}`;
  const cached = snapshots.get(targetId);
  const sessionId = await ensureSession(targetId);
  let source;
  let axFetchedAt;
  if (query.get('refresh') !== 'true' && cached && cached.taskId === task.id && cached.cacheKey === cacheKey && Date.now() - cached.axFetchedAt <= SNAPSHOT_CACHE_TIMEOUT) {
    source = cached.axNodes;
    axFetchedAt = cached.axFetchedAt;
  } else {
    const result = await sendCDP('Accessibility.getFullAXTree', { depth }, sessionId);
    source = Array.isArray(result.nodes) ? result.nodes : [];
    axFetchedAt = Date.now();
  }
  owner.generation++;
  const generation = owner.generation;
  const refs = new Map();
  const nodes = [];
  let candidateCount = 0;
  for (const node of source) {
    if (node.ignored) continue;
    const properties = axProperties(node);
    const interactive = interactiveAxNode(node, properties);
    if (mode === 'interactive' && !interactive) continue;
    candidateCount++;
    if (nodes.length >= maxNodes) continue;
    const item = {
      role: axValue(node.role) || 'unknown',
      name: axValue(node.name) || '',
    };
    const value = axValue(node.value);
    const description = axValue(node.description);
    if (value !== undefined) item.value = value;
    if (description !== undefined) item.description = description;
    for (const name of ['checked', 'disabled', 'expanded', 'level', 'pressed', 'selected']) {
      if (properties[name] !== undefined) item[name] = properties[name];
    }
    if (node.backendDOMNodeId && (interactive || mode === 'all')) {
      const ref = `r${generation}_${nodes.length + 1}_${crypto.randomBytes(4).toString('hex')}`;
      item.ref = ref;
      refs.set(ref, { backendDOMNodeId: node.backendDOMNodeId, generation });
    }
    nodes.push(item);
  }
  const payload = {
    targetId,
    generation,
    mode,
    depth,
    maxNodes,
    truncated: candidateCount > maxNodes,
    nodes,
  };
  snapshots.set(targetId, { taskId: task.id, cacheKey, createdAt: Date.now(), axFetchedAt, generation, refs, payload, axNodes: source });
  return payload;
}

function boundedInteger(raw, fallback, minimum, maximum, name) {
  if (raw === null || raw === undefined || raw === '') return fallback;
  const value = Number(raw);
  if (!Number.isInteger(value) || value < minimum || value > maximum) {
    throw new ApiError(400, 'INVALID_ARGUMENT', `${name} must be an integer from ${minimum} to ${maximum}.`);
  }
  return value;
}

async function resolveRef(task, targetId, ref, { required = true } = {}) {
  if (!ref) {
    if (required) throw new ApiError(400, 'REF_REQUIRED', 'A snapshot ref is required.');
    return null;
  }
  const snapshot = snapshots.get(targetId);
  const owner = assertOwned(task, targetId);
  const record = snapshot?.refs.get(ref);
  if (!snapshot || snapshot.taskId !== task.id || snapshot.generation !== owner.generation || !record) {
    throw new ApiError(409, 'STALE_REF', 'Ref is not from the latest snapshot. Take a new snapshot.');
  }
  const sessionId = await ensureSession(targetId);
  let resolved;
  try {
    resolved = await sendCDP('DOM.resolveNode', { backendNodeId: record.backendDOMNodeId }, sessionId);
  } catch {
    invalidateTarget(targetId);
    throw new ApiError(409, 'STALE_REF', 'Referenced node is detached. Take a new snapshot.');
  }
  const objectId = resolved.object?.objectId;
  if (!objectId) {
    invalidateTarget(targetId);
    throw new ApiError(409, 'STALE_REF', 'Referenced node cannot be resolved. Take a new snapshot.');
  }
  let preflight = await callOnObject(sessionId, objectId, PREFLIGHT_FUNCTION);
  let overlayHandled = null;
  let obscuredBy = null;
  if (!preflight?.ok && preflight?.visible && !preflight?.disabled && preflight?.unobscured === false) {
    // A browser-extension popup over the target: dismiss it once, in this
    // background tab only, then re-check the same element.
    const cleared = await clearExtensionOverlay(sessionId, objectId);
    obscuredBy = cleared.info || null;
    if (cleared.action) {
      overlayHandled = cleared.action;
      preflight = await callOnObject(sessionId, objectId, PREFLIGHT_FUNCTION);
    }
  }
  if (!preflight?.ok) {
    try { await sendCDP('Runtime.releaseObject', { objectId }, sessionId); } catch {}
    invalidateTarget(targetId);
    const details = preflight ? { ...preflight, ...(preflight.unobscured === false ? { reason: 'obscured', obscuredBy } : {}) } : undefined;
    throw new ApiError(409, 'STALE_REF', 'Referenced element is detached, hidden, disabled, or obscured.', details);
  }
  return { sessionId, objectId, preflight, overlayHandled };
}

const PREFLIGHT_FUNCTION = `function () {
    const el = this;
    if (!(el instanceof Element) || !el.isConnected) return { ok: false, reason: 'detached' };
    const style = getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    const visible = style.display !== 'none' && style.visibility !== 'hidden' && Number(style.opacity || 1) > 0 && rect.width > 0 && rect.height > 0;
    const disabled = Boolean(el.disabled) || el.getAttribute('aria-disabled') === 'true';
    const x = rect.left + rect.width / 2;
    const y = rect.top + rect.height / 2;
    const hit = document.elementFromPoint(x, y);
    const unobscured = Boolean(hit && (hit === el || el.contains(hit)));
    return { ok: visible && !disabled && unobscured, visible, disabled, unobscured, x, y, tag: el.tagName, type: el.type || '', contentEditable: el.isContentEditable };
  }`;

// Called on the obscured target element. Finds the top-level element covering
// it; only overlays recognisably injected by a browser extension are touched.
const OVERLAY_FUNCTION = `function (mode) { /*web-access-overlay*/
    const el = this;
    const rect = el.getBoundingClientRect();
    const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
    if (!hit || hit === el || el.contains(hit)) return { obscured: false };
    const parentOf = node => node.parentElement || (node.getRootNode && node.getRootNode() !== document ? node.getRootNode().host : null);
    let overlay = null;
    for (let node = hit; node && node !== document.body && node !== document.documentElement; node = parentOf(node)) {
      if (node.contains(el)) break;
      overlay = node;
    }
    if (!overlay) return { obscured: true, overlay: false };
    const extensionUrl = /(?:chrome|moz|ms-browser|edge)-extension:\\/\\//i;
    const knownExtension = /easyscholar|grammarly|immersive-translate|monica|sider-|zotero-|scholarcy|youdao|baidu-translate|yd-mg-|yd-floating/i;
    const ident = [overlay.tagName, overlay.id, overlay.getAttribute('class')].join(' ');
    const roots = [overlay];
    let extension = knownExtension.test(ident);
    const nodes = [];
    for (let i = 0; i < roots.length && nodes.length < 800; i++) {
      const root = roots[i];
      const list = root.querySelectorAll ? [root, ...root.querySelectorAll('*')] : [];
      for (const node of list) {
        nodes.push(node);
        if (node.shadowRoot) roots.push(node.shadowRoot);
        if (!extension && node.getAttribute) {
          for (const key of ['src', 'href', 'style', 'data-src']) {
            if (extensionUrl.test(node.getAttribute(key) || '')) { extension = true; break; }
          }
        }
      }
    }
    // Text of the overlay (e.g. "easyScholar提示您…") names many extensions.
    if (!extension && knownExtension.test(String(overlay.textContent || '').slice(0, 300))) extension = true;
    // A UI-library widget whose library is absent from the page's own scripts
    // was injected from an isolated world, i.e. by an extension content script.
    const foreignWidgets = [['.swal2-container,.swal2-popup', ['Swal', 'Sweetalert2', 'swal', 'sweetAlert']],
      ['.layui-layer', ['layer', 'layui']], ['.toastify', ['Toastify']]];
    for (const [selector, globals] of foreignWidgets) {
      const inWidget = (overlay.matches && overlay.matches(selector)) || (overlay.querySelector && overlay.querySelector(selector));
      if (inWidget && globals.every(name => typeof window[name] === 'undefined')) { extension = true; break; }
    }
    // Custom elements defined by a content script are unknown to the page's registry.
    const tag = String(overlay.tagName || '').toLowerCase();
    if (!extension && tag.includes('-') && overlay.shadowRoot && document.readyState === 'complete' &&
        typeof customElements !== 'undefined' && !customElements.get(tag)) extension = true;
    // A fully transparent layer (e.g. a dialog stuck in its hide animation in a
    // background tab) is invisible to a user, so hiding it closes nothing.
    let opacity = 1;
    for (let node = hit; node; node = parentOf(node)) {
      try { opacity *= Number(getComputedStyle(node).opacity || 1); } catch (_) {}
      if (node === overlay) break;
    }
    const ghost = opacity <= 0.05;
    const info = { obscured: true, overlay: true, extension, ghost, tag };
    if (mode === 'inspect' || !(extension || ghost)) return info;
    if (ghost && mode === 'close') return { ...info, action: null };
    if (mode === 'close') {
      const closeLabel = /^(?:×|✕|✖|x|close|关闭|关闭窗口|dismiss|收起|隐藏)$/i;
      const control = nodes.find(node => {
        if (!node.getClientRects || !node.getClientRects().length) return false;
        const text = String(node.getAttribute('aria-label') || node.getAttribute('title') || node.textContent || '').trim();
        const marker = String(node.getAttribute('class') || '') + ' ' + String(node.id || '');
        return closeLabel.test(text) || (/(?:^|[\\s_-])close(?:$|[\\s_-]|btn|-icon)/i.test(marker) && text.length <= 3);
      });
      if (!control) return { ...info, action: null };
      if (typeof control.click === 'function') control.click();
      else control.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      return { ...info, action: 'close_control' };
    }
    if (mode === 'hide') {
      overlay.style.setProperty('visibility', 'hidden', 'important');
      overlay.style.setProperty('pointer-events', 'none', 'important');
      overlay.setAttribute('data-web-access-overlay-hidden', '1');
      return { ...info, action: 'hidden_in_this_tab' };
    }
    return info;
  }`;

async function clearExtensionOverlay(sessionId, objectId) {
  const inspect = () => callOnObject(sessionId, objectId, OVERLAY_FUNCTION, ['inspect']).catch(() => null);
  const first = await inspect();
  if (!first?.obscured || !first.overlay || !(first.extension || first.ghost)) return { action: null, info: first?.obscured ? first : null };
  const attempts = first.ghost ? [
    ['hidden_in_this_tab', () => callOnObject(sessionId, objectId, OVERLAY_FUNCTION, ['hide'])],
  ] : [
    ['close_control', () => callOnObject(sessionId, objectId, OVERLAY_FUNCTION, ['close'])],
    ['escape', () => dispatchPress(sessionId, 'Escape')],
    ['hidden_in_this_tab', () => callOnObject(sessionId, objectId, OVERLAY_FUNCTION, ['hide'])],
  ];
  for (const [action, run] of attempts) {
    let ran;
    try { ran = await run(); } catch { continue; }
    if (action !== 'escape' && !ran?.action) continue;
    await delay(OVERLAY_SETTLE_MS);
    const now = await inspect();
    if (now && !now.obscured) return { action, info: first };
  }
  return { action: null, info: first };
}

async function callOnObject(sessionId, objectId, functionDeclaration, args = []) {
  const result = await sendCDP('Runtime.callFunctionOn', {
    objectId,
    functionDeclaration,
    arguments: args.map((value) => ({ value })),
    returnByValue: true,
    awaitPromise: true,
  }, sessionId);
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.text || 'Runtime.callFunctionOn failed.');
  return result.result?.value;
}

async function mouseClick(sessionId, x, y, targetId = null) {
  await sendCDP('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', clickCount: 1 }, sessionId);
  if (!targetId) {
    await sendCDP('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 }, sessionId);
    return false;
  }
  const dialogWaiter = waitForDialogOpen(targetId);
  const releasePromise = sendCDP('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 }, sessionId);
  const outcome = await Promise.race([
    releasePromise.then(() => 'released'),
    dialogWaiter.promise.then((opened) => opened ? 'dialog' : 'no-dialog-event'),
  ]);
  if (outcome === 'dialog') {
    releasePromise.catch(() => {});
    return true;
  }
  dialogWaiter.cancel();
  if (outcome === 'no-dialog-event') await releasePromise;
  return false;
}

async function focusObject(sessionId, objectId) {
  await callOnObject(sessionId, objectId, 'function () { this.focus(); return document.activeElement === this; }');
}

async function readControlValue(sessionId, objectId) {
  return callOnObject(sessionId, objectId, `function () {
    if (this.isContentEditable) return this.textContent || '';
    if ('value' in this) return String(this.value ?? '');
    return this.textContent || '';
  }`);
}

async function dispatchSelectAll(sessionId) {
  const modifiers = os.platform() === 'darwin' ? 4 : 2;
  await sendCDP('Input.dispatchKeyEvent', { type: 'rawKeyDown', key: 'a', code: 'KeyA', windowsVirtualKeyCode: 65, modifiers }, sessionId);
  await sendCDP('Input.dispatchKeyEvent', { type: 'keyUp', key: 'a', code: 'KeyA', windowsVirtualKeyCode: 65, modifiers }, sessionId);
}

const KEY_DATA = {
  Enter: { code: 'Enter', windowsVirtualKeyCode: 13 },
  Tab: { code: 'Tab', windowsVirtualKeyCode: 9 },
  Escape: { code: 'Escape', windowsVirtualKeyCode: 27 },
  Backspace: { code: 'Backspace', windowsVirtualKeyCode: 8 },
  Delete: { code: 'Delete', windowsVirtualKeyCode: 46 },
  ArrowDown: { code: 'ArrowDown', windowsVirtualKeyCode: 40 },
  ArrowUp: { code: 'ArrowUp', windowsVirtualKeyCode: 38 },
  ArrowLeft: { code: 'ArrowLeft', windowsVirtualKeyCode: 37 },
  ArrowRight: { code: 'ArrowRight', windowsVirtualKeyCode: 39 },
  Home: { code: 'Home', windowsVirtualKeyCode: 36 },
  End: { code: 'End', windowsVirtualKeyCode: 35 },
  PageUp: { code: 'PageUp', windowsVirtualKeyCode: 33 },
  PageDown: { code: 'PageDown', windowsVirtualKeyCode: 34 },
  Space: { code: 'Space', windowsVirtualKeyCode: 32, text: ' ' },
};

async function dispatchPress(sessionId, input) {
  if (typeof input !== 'string' || input.length === 0) throw new ApiError(400, 'KEY_REQUIRED', 'key is required.');
  const parts = input.length === 1 ? [input] : input.split('+').map((value) => value.trim()).filter(Boolean);
  const key = parts.pop();
  let modifiers = 0;
  for (const modifier of parts) {
    const normalized = modifier.toLowerCase();
    if (normalized === 'alt') modifiers |= 1;
    else if (normalized === 'control' || normalized === 'ctrl') modifiers |= 2;
    else if (normalized === 'meta' || normalized === 'command' || normalized === 'cmd') modifiers |= 4;
    else if (normalized === 'shift') modifiers |= 8;
    else throw new ApiError(400, 'INVALID_KEY', `Unknown modifier: ${modifier}`);
  }
  const known = KEY_DATA[key] || {};
  const printable = [...key].length === 1;
  const params = {
    key: key === 'Space' ? ' ' : key,
    code: known.code || (printable && /^[A-Za-z]$/.test(key) ? `Key${key.toUpperCase()}` : key),
    windowsVirtualKeyCode: known.windowsVirtualKeyCode || (printable ? key.toUpperCase().charCodeAt(0) : 0),
    modifiers,
  };
  if ((known.text || printable) && modifiers === 0) {
    params.text = known.text || key;
    params.unmodifiedText = known.text || key;
  }
  await sendCDP('Input.dispatchKeyEvent', { type: params.text ? 'keyDown' : 'rawKeyDown', ...params }, sessionId);
  await sendCDP('Input.dispatchKeyEvent', { type: 'keyUp', ...params, text: undefined, unmodifiedText: undefined }, sessionId);
}

async function performAction(task, targetId, body) {
  const note = {};
  const result = await performActionCore(task, targetId, body, note);
  return note.overlayHandled ? { ...result, overlayHandled: note.overlayHandled } : result;
}

async function performActionCore(task, targetId, body, note) {
  const action = body.action;
  if (!['click', 'fill', 'type', 'press', 'check', 'uncheck', 'select', 'hover'].includes(action)) {
    throw new ApiError(400, 'INVALID_ACTION', 'Unsupported action.');
  }
  let resolved = null;
  if (action !== 'press' || body.ref) resolved = await resolveRef(task, targetId, body.ref);
  if (resolved?.overlayHandled) note.overlayHandled = resolved.overlayHandled;
  const sessionId = resolved?.sessionId || await ensureSession(targetId);
  try {
    if (action === 'click') {
      const dialogOpened = await mouseClick(sessionId, resolved.preflight.x, resolved.preflight.y, targetId);
      return { ok: true, action, ...(dialogOpened ? { dialogOpened: true } : {}) };
    }
    if (action === 'hover') {
      await sendCDP('Input.dispatchMouseEvent', { type: 'mouseMoved', x: resolved.preflight.x, y: resolved.preflight.y }, sessionId);
      return { ok: true, action };
    }
    if (action === 'fill') {
      if (typeof body.value !== 'string') throw new ApiError(400, 'VALUE_REQUIRED', 'fill requires string value.');
      await focusObject(sessionId, resolved.objectId);
      await dispatchSelectAll(sessionId);
      await sendCDP('Input.insertText', { text: body.value }, sessionId);
      const actual = await readControlValue(sessionId, resolved.objectId);
      if (actual !== body.value) throw new ApiError(409, 'ACTION_VERIFY_FAILED', 'Filled value did not match.', { expected: body.value, actual });
      return { ok: true, action, value: actual };
    }
    if (action === 'type') {
      if (typeof body.value !== 'string') throw new ApiError(400, 'VALUE_REQUIRED', 'type requires string value.');
      await focusObject(sessionId, resolved.objectId);
      for (const character of body.value) await dispatchPress(sessionId, character);
      return { ok: true, action, value: await readControlValue(sessionId, resolved.objectId) };
    }
    if (action === 'press') {
      if (resolved) await focusObject(sessionId, resolved.objectId);
      await dispatchPress(sessionId, body.key);
      return { ok: true, action, key: body.key };
    }
    if (action === 'check' || action === 'uncheck') {
      const desired = action === 'check';
      await focusObject(sessionId, resolved.objectId);
      const before = await callOnObject(sessionId, resolved.objectId, `function () {
        return { supported: this instanceof HTMLInputElement && ['checkbox', 'radio'].includes(this.type), checked: Boolean(this.checked) };
      }`);
      if (!before?.supported) throw new ApiError(400, 'UNSUPPORTED_ELEMENT', 'check/uncheck requires a native checkbox or radio input.');
      if (before.checked !== desired) await mouseClick(sessionId, resolved.preflight.x, resolved.preflight.y, targetId);
      const checked = await callOnObject(sessionId, resolved.objectId, 'function () { return Boolean(this.checked); }');
      if (checked !== desired) throw new ApiError(409, 'ACTION_VERIFY_FAILED', 'Checked state did not match.', { expected: desired, actual: checked });
      return { ok: true, action, checked };
    }
    const values = Array.isArray(body.values) ? body.values.map(String) : (body.value !== undefined ? [String(body.value)] : []);
    if (!values.length) throw new ApiError(400, 'VALUE_REQUIRED', 'select requires value or values.');
    const selection = await callOnObject(sessionId, resolved.objectId, `function (values) {
      if (!(this instanceof HTMLSelectElement)) return { supported: false };
      const wanted = new Set(values.map(String));
      for (const option of this.options) option.selected = wanted.has(option.value);
      this.dispatchEvent(new Event('input', { bubbles: true }));
      this.dispatchEvent(new Event('change', { bubbles: true }));
      return { supported: true, multiple: this.multiple, selected: Array.from(this.selectedOptions, option => option.value) };
    }`, [values]);
    if (!selection?.supported) throw new ApiError(400, 'UNSUPPORTED_ELEMENT', 'select requires a native select element.');
    const expected = selection.multiple ? [...new Set(values)].sort() : values.slice(0, 1);
    const actual = selection.multiple ? [...new Set(selection.selected)].sort() : selection.selected;
    if (JSON.stringify(actual) !== JSON.stringify(expected)) {
      throw new ApiError(409, 'ACTION_VERIFY_FAILED', 'Selected values did not match.', { expected, actual: selection.selected });
    }
    return { ok: true, action, values: selection.selected };
  } finally {
    if (resolved?.objectId && !dialogs.has(targetId)) {
      try { await sendCDP('Runtime.releaseObject', { objectId: resolved.objectId }, sessionId); } catch {}
    }
  }
}

function waitCondition(body) {
  const keys = ['selector', 'text', 'url'].filter((name) => body[name] !== undefined);
  if (body.state !== undefined) keys.push('state');
  if (keys.length !== 1) throw new ApiError(400, 'INVALID_WAIT', 'Specify exactly one of selector, text, url, or state.');
  if (body.state !== undefined && !['domcontentloaded', 'load'].includes(body.state)) {
    throw new ApiError(400, 'INVALID_WAIT', 'state must be domcontentloaded or load.');
  }
  return keys[0];
}

async function waitForCondition(task, targetId, body) {
  const kind = waitCondition(body);
  const timeoutMs = boundedInteger(body.timeoutMs, 15_000, 1, 30_000, 'timeoutMs');
  const controller = new AbortController();
  task.waits.set(controller, targetId);
  const deadline = Date.now() + timeoutMs;
  try {
    if (task.transitioning || task.state !== 'active') controller.abort('task_transition');
    let sessionId;
    try {
      sessionId = await ensureSession(targetId);
    } catch (error) {
      if (controller.signal.aborted) {
        throw new ApiError(409, 'WAIT_CANCELLED', 'Wait was cancelled by a task state transition.');
      }
      throw error;
    }
    while (Date.now() <= deadline) {
      if (controller.signal.aborted) throw new ApiError(409, 'WAIT_CANCELLED', 'Wait was cancelled by a task state transition.');
      if (dialogs.has(targetId)) throw new ApiError(409, 'DIALOG_OPEN', 'A JavaScript dialog must be handled explicitly before waiting.');
      let matched = false;
      if (kind === 'selector') {
        if (typeof body.selector !== 'string' || !body.selector) throw new ApiError(400, 'INVALID_WAIT', 'selector must be a non-empty string.');
        const expression = `Boolean(document.querySelector(${JSON.stringify(body.selector)}))`;
        const result = await sendCDP('Runtime.evaluate', { expression, returnByValue: true }, sessionId);
        matched = result.result?.value === true;
      } else if (kind === 'text') {
        if (typeof body.text !== 'string' || !body.text) throw new ApiError(400, 'INVALID_WAIT', 'text must be a non-empty string.');
        const expression = `(document.body?.innerText || '').includes(${JSON.stringify(body.text)})`;
        const result = await sendCDP('Runtime.evaluate', { expression, returnByValue: true }, sessionId);
        matched = result.result?.value === true;
      } else if (kind === 'url') {
        if (typeof body.url !== 'string' || !body.url) throw new ApiError(400, 'INVALID_WAIT', 'url must be a non-empty string.');
        const result = await sendCDP('Runtime.evaluate', { expression: 'location.href', returnByValue: true }, sessionId);
        matched = typeof result.result?.value === 'string' && result.result.value.includes(body.url);
      } else {
        const state = lifecycleState(targetId);
        if (state[body.state]) matched = true;
        else {
          const result = await sendCDP('Runtime.evaluate', { expression: 'document.readyState', returnByValue: true }, sessionId);
          const ready = result.result?.value;
          matched = body.state === 'load' ? ready === 'complete' : ['interactive', 'complete'].includes(ready);
        }
      }
      if (controller.signal.aborted) throw new ApiError(409, 'WAIT_CANCELLED', 'Wait was cancelled by a task state transition.');
      if (matched) {
        invalidateTarget(targetId);
        return { ok: true, condition: kind === 'state' ? body.state : kind };
      }
      await delayOrAbort(250, controller.signal);
    }
    throw new ApiError(408, 'WAIT_TIMEOUT', `Condition was not met within ${timeoutMs} ms.`);
  } finally {
    task.waits.delete(controller);
  }
}

async function bringHandoffWindowToFront(targetId, tabTitle) {
  const windowTimeoutMs = Math.min(CDP_COMMAND_TIMEOUT, 2000);
  try {
    const windowInfo = await sendCDP('Browser.getWindowForTarget', { targetId }, null, windowTimeoutMs);
    if (windowInfo?.bounds?.windowState === 'minimized' && Number.isInteger(windowInfo.windowId)) {
      await sendCDP('Browser.setWindowBounds', {
        windowId: windowInfo.windowId,
        bounds: { windowState: 'normal' },
      }, null, windowTimeoutMs);
    }
  } catch {}
  try {
    const result = await focusBrowserWindow({
      browserId: connectedBrowser?.id || CONFIGURED_BROWSER,
      cdpPort: chromePort,
      tabTitle,
    });
    return typeof result?.focused === 'boolean' ? result.focused : null;
  } catch {
    return false;
  }
}

async function taskHandoff(task, body) {
  return withTaskMutex(task, async () => {
    requireActive(task);
    if (!body.targetId) throw new ApiError(400, 'TARGET_REQUIRED', 'handoff requires targetId.');
    assertOwned(task, body.targetId);
    task.transitioning = 'handoff';
    cancelTaskWaits(task, 'handoff');
    await waitForTaskIdle(task);
    try {
      const info = await targetInfo(body.targetId);
      if (!info) {
        removeOwnedTab(body.targetId);
        throw new ApiError(404, 'TARGET_NOT_FOUND', 'Target was not found.');
      }
      task.state = 'handoff';
      task.stateSince = Date.now();
      task.lastActivity = Date.now();
      try {
        await sendCDP('Target.activateTarget', { targetId: body.targetId });
      } catch (error) {
        if (!(error instanceof CdpTimeoutError)) {
          task.state = 'active';
          task.stateSince = Date.now();
        }
        throw error;
      }
      const tabTitle = info.title || tabOwners.get(body.targetId)?.title || '';
      const windowFocused = await bringHandoffWindowToFront(body.targetId, tabTitle);
      return { taskId: task.id, state: task.state, targetId: body.targetId, windowFocused };
    } finally {
      task.transitioning = null;
    }
  });
}

async function taskResume(task) {
  return withTaskMutex(task, async () => {
    if (task.transitioning) throw new ApiError(409, 'TASK_TRANSITIONING', 'Task is transitioning.');
    if (task.state !== 'handoff') throw new ApiError(409, 'INVALID_TASK_STATE', 'Only a handoff task can resume.');
    const remaining = [];
    for (const targetId of [...task.tabs]) {
      if (await targetInfo(targetId)) remaining.push(targetId);
      else removeOwnedTab(targetId);
    }
    if (!remaining.length) {
      throw new ApiError(
        409,
        'NO_OWNED_TABS',
        'No task-owned created or claimed tab or popup remains open to resume.',
      );
    }
    for (const targetId of remaining) invalidateTarget(targetId);
    task.state = 'active';
    task.stateSince = Date.now();
    task.lastActivity = Date.now();
    return { taskId: task.id, state: task.state, snapshotRequired: true, targetIds: remaining };
  });
}

async function taskComplete(task, keep) {
  return withTaskMutex(task, async () => {
    if (task.state === 'completed') return task.completion;
    if (task.state === 'expired') throw new ApiError(410, 'TASK_EXPIRED', 'Task has expired.');
    if (task.transitioning) throw new ApiError(409, 'TASK_TRANSITIONING', 'Task is transitioning.');
    if (task.state !== 'active') {
      throw new ApiError(409, 'INVALID_TASK_STATE', 'Complete is allowed only while the task is active. Resume a handoff task first.');
    }
    task.transitioning = 'completed';
    cancelTaskWaits(task, 'complete');
    await waitForTaskIdle(task);
    let closed = 0;
    let released = 0;
    try {
      await reconcileTaskPopups(task);
      const targetIds = [...task.tabs];
      for (const targetId of targetIds) {
        if (keep) {
          await detachAndReleaseTab(targetId, { strict: true });
          released++;
        } else {
          const result = await closeOwnedTarget(targetId, {
            taskId: task.id,
            strict: true,
            rememberDescendants: true,
          });
          if (result.closed) closed++;
          if (result.released) released++;
        }
      }
      task.state = 'completed';
      task.stateSince = Date.now();
      task.terminalAt = Date.now();
      task.completion = { taskId: task.id, state: task.state, keep: Boolean(keep), closed, released };
      return task.completion;
    } catch (error) {
      if (error instanceof CdpTimeoutError) {
        const retained = [...task.tabs];
        for (const targetId of retained) {
          try { await detachAndReleaseTab(targetId); } catch {}
          released++;
        }
        task.state = 'completed';
        task.stateSince = Date.now();
        task.terminalAt = Date.now();
        task.completion = {
          taskId: task.id,
          state: task.state,
          keep: Boolean(keep),
          closed,
          released,
          unknownResult: true,
          retainedAsUserTabs: retained.length,
        };
      }
      throw error;
    } finally {
      task.transitioning = null;
    }
  });
}

// Preserve the single local CDP connection owner and normalize its response shape.
const pageFrames = createPageFrames({
  send: async (...args) => ({ result: await sendCDP(...args) }),
  ensureSession,
});

function normalizeAllowedHost(value) {
  if (typeof value !== 'string' || !value) return null;
  const host = value.trim().toLowerCase();
  if (!host || host.length > 253) return null;
  if (!/^[a-z0-9.-]+$/.test(host)) return null;
  return host;
}

function hostAllowed(host, allowedHosts) {
  const target = String(host || '').toLowerCase();
  return allowedHosts.some((allowed) => target === allowed || target.endsWith(`.${allowed}`));
}

function downloadFailure(code, message, details) {
  return new ApiError(422, code, message, details);
}

function isProtectedDownloadUrl(raw) {
  try {
    const url = new URL(raw);
    return isProtectedLocalPage(url);
  } catch { return true; }
}

function protectedProxyPorts() {
  return new Set([
    3456,
    3457,
    3458,
    PORT,
    chromePort,
    getProxyPort('edge', { mode: 'existing' }),
    getProxyPort('edge', { mode: 'managed' }),
    getProxyPort('chrome', { mode: 'existing' }),
    9222,
    9229,
    9333,
  ].filter((port) => Number.isInteger(port) && port > 0));
}

function isProtectedLocalPage(url) {
  const hostname = url.hostname.toLowerCase();
  if (!['127.0.0.1', 'localhost', '[::1]'].includes(hostname)) return false;
  const port = Number(url.port || (url.protocol === 'https:' ? 443 : 80));
  return protectedProxyPorts().has(port);
}

function sanitizedPageUrl(rawUrl) {
  const url = new URL(rawUrl);
  url.username = '';
  url.password = '';
  url.search = '';
  url.hash = '';
  return url.href;
}

function parseClaimFilters(searchParams) {
  const filters = {};
  const keys = ['host', 'urlPrefix', 'urlIncludes', 'titleIncludes'];
  for (const key of keys) {
    const values = searchParams.getAll(key);
    if (!values.length) continue;
    if (values.length !== 1) throw new ApiError(400, 'FILTER_TOO_BROAD', `${key} must be provided once.`);
    const value = values[0].trim();
    const lower = value.toLowerCase();
    const generic = new Set(['http', 'https', '://', 'www.', 'http://', 'https://', 'http://www.', 'https://www.']);
    if (!value || value.length < 3 || value.length > 512 || generic.has(lower)) {
      throw new ApiError(400, 'FILTER_TOO_BROAD', `${key} must be a specific non-empty value.`);
    }
    if (key === 'host') {
      if (value.includes('/') || value.includes(':') || /\s/.test(value)) {
        throw new ApiError(400, 'FILTER_TOO_BROAD', 'host must be a hostname.');
      }
      let hostname;
      try { hostname = new URL(`https://${value}`).hostname.toLowerCase(); }
      catch { throw new ApiError(400, 'FILTER_TOO_BROAD', 'host must be a hostname.'); }
      if (!hostname || hostname.length < 4 || hostname !== value.toLowerCase().replace(/\.$/, '')) {
        throw new ApiError(400, 'FILTER_TOO_BROAD', 'host must be a specific hostname.');
      }
      filters.host = hostname;
      continue;
    }
    if (lower.includes('://') && !/^https?:\/\/.{4,}/i.test(value)) {
      throw new ApiError(400, 'FILTER_TOO_BROAD', `${key} must identify a specific site or page.`);
    }
    filters[key] = value;
  }
  if (!Object.keys(filters).length) {
    throw new ApiError(400, 'FILTER_TOO_BROAD', 'At least one specific filter is required.');
  }
  return filters;
}

function matchesClaimFilters(info, filters, parsedUrl) {
  if (filters.host && parsedUrl.hostname.toLowerCase() !== filters.host &&
      !parsedUrl.hostname.toLowerCase().endsWith(`.${filters.host}`)) return false;
  if (filters.urlPrefix && !info.url.startsWith(filters.urlPrefix)) return false;
  if (filters.urlIncludes && !info.url.toLowerCase().includes(filters.urlIncludes.toLowerCase())) return false;
  if (filters.titleIncludes && !String(info.title || '').toLowerCase().includes(filters.titleIncludes.toLowerCase())) return false;
  return true;
}

function isHiddenFromTabClaim(info, task) {
  if (terminalOpeners.has(info.targetId) || (info.openerId && terminalOpeners.has(info.openerId))) return true;
  const owner = tabOwners.get(info.targetId);
  if (owner && owner.taskId !== task.id) return true;
  return Boolean(info.openerId && tabOwners.has(info.openerId));
}

function requireClaimTargetAvailable(info, task) {
  if (!info) return;
  if (terminalOpeners.has(info.targetId) || (info.openerId && terminalOpeners.has(info.openerId))) {
    throw new ApiError(404, 'TARGET_NOT_FOUND', 'Target was not found.');
  }
  const owner = tabOwners.get(info.targetId);
  if (owner && owner.taskId !== task.id) {
    if (isClaimedOwner(owner)) throw new ApiError(409, 'TARGET_ALREADY_CLAIMED', 'Target is already claimed.');
    throw new ApiError(404, 'TARGET_NOT_FOUND', 'Target was not found.');
  }
  if (owner) throw new ApiError(409, 'TARGET_ALREADY_OWNED', 'Target already belongs to this task.');
  if (info.openerId && tabOwners.has(info.openerId)) {
    const openerOwner = tabOwners.get(info.openerId);
    if (openerOwner.taskId !== task.id) throw new ApiError(404, 'TARGET_NOT_FOUND', 'Target was not found.');
    throw new ApiError(409, 'TARGET_ALREADY_OWNED', 'Target was opened by a tab that already belongs to this task.');
  }
}

async function listTabCandidates(task, searchParams) {
  requireActive(task);
  const filters = parseClaimFilters(searchParams);
  task.lastActivity = Date.now();
  const result = await sendCDP('Target.getTargets');
  const targetInfos = Array.isArray(result.targetInfos) ? result.targetInfos : [];
  const candidates = [];
  for (const info of targetInfos) {
    if (!info?.targetId || info.type !== 'page') continue;
    let url;
    try { url = new URL(info.url); } catch { continue; }
    if (!['http:', 'https:'].includes(url.protocol) || isProtectedLocalPage(url)) continue;
    if (isHiddenFromTabClaim(info, task)) continue;
    const owner = tabOwners.get(info.targetId);
    if (!matchesClaimFilters(info, filters, url)) continue;
    const ownedByCurrentTask = owner?.taskId === task.id;
    const claimInProgress = claimingTargets.has(info.targetId);
    const targetBusy = targetLocks.has(info.targetId);
    const busyReason = ownedByCurrentTask
      ? 'owned_by_current_task'
      : claimInProgress
        ? 'being_claimed'
        : targetBusy
          ? 'target_busy'
          : null;
    candidates.push({
      targetId: info.targetId,
      type: 'page',
      title: String(info.title || '').slice(0, 512),
      url: sanitizedPageUrl(info.url),
      claimable: !ownedByCurrentTask && !claimInProgress && !targetBusy,
      busyReason,
      ownedByCurrentTask,
    });
    if (candidates.length >= 20) break;
  }
  return candidates;
}

function validateExpectedOrigin(value) {
  if (typeof value !== 'string' || !value.trim()) {
    throw new ApiError(400, 'EXPECTED_ORIGIN_REQUIRED', 'expectedOrigin is required.');
  }
  let url;
  try { url = new URL(value); } catch { throw new ApiError(400, 'INVALID_EXPECTED_ORIGIN', 'expectedOrigin must be an HTTP or HTTPS origin.'); }
  if (!['http:', 'https:'].includes(url.protocol) || url.origin !== value || url.username || url.password || url.pathname !== '/' || url.search || url.hash) {
    throw new ApiError(400, 'INVALID_EXPECTED_ORIGIN', 'expectedOrigin must be a bare HTTP or HTTPS origin.');
  }
  return url.origin;
}

function validateClaimTargetInfo(info, expectedOrigin, expectedTitleIncludes, { identityChanged = false } = {}) {
  const changed = () => new ApiError(409, 'TARGET_IDENTITY_CHANGED', 'Target identity changed during claim.');
  if (!info) throw identityChanged ? changed() : new ApiError(404, 'TARGET_NOT_FOUND', 'Target was not found.');
  let url;
  try { url = new URL(info.url); } catch {
    if (identityChanged) throw changed();
    throw new ApiError(403, 'TARGET_URL_FORBIDDEN', 'Only ordinary HTTP and HTTPS pages can be claimed.');
  }
  if (info.type !== 'page' || !['http:', 'https:'].includes(url.protocol) || isProtectedLocalPage(url)) {
    if (identityChanged) throw changed();
    throw new ApiError(403, 'TARGET_URL_FORBIDDEN', 'Only ordinary HTTP and HTTPS pages can be claimed.');
  }
  if (url.origin !== expectedOrigin ||
      (expectedTitleIncludes && !String(info.title || '').includes(expectedTitleIncludes))) {
    throw changed();
  }
  return url;
}

async function claimTab(task, body) {
  return withTaskMutex(task, async () => {
    requireActive(task);
    if (PROFILE_MODE !== 'existing') {
      throw new ApiError(403, 'CLAIM_DISABLED_IN_MANAGED_MODE', 'Tab claiming is available only in existing browser mode.');
    }
    const targetId = typeof body.targetId === 'string' ? body.targetId.trim() : '';
    if (!targetId) throw new ApiError(400, 'TARGET_REQUIRED', 'targetId is required.');
    const expectedOrigin = validateExpectedOrigin(body.expectedOrigin);
    let expectedTitleIncludes = null;
    if (body.expectedTitleIncludes !== undefined) {
      const value = typeof body.expectedTitleIncludes === 'string' ? body.expectedTitleIncludes.trim() : '';
      if (!value || value.length < 3 || value.length > 256) {
        throw new ApiError(400, 'FILTER_TOO_BROAD', 'expectedTitleIncludes must be a specific non-empty value.');
      }
      expectedTitleIncludes = value;
    }
    if (body.activate !== undefined && typeof body.activate !== 'boolean') {
      throw new ApiError(400, 'INVALID_ACTIVATE', 'activate must be a boolean.');
    }

    const owner = tabOwners.get(targetId);
    if (owner) {
      if (owner.taskId !== task.id) {
        if (isClaimedOwner(owner)) throw new ApiError(409, 'TARGET_ALREADY_CLAIMED', 'Target is already claimed.');
        throw new ApiError(404, 'TARGET_NOT_FOUND', 'Target was not found.');
      }
      if (isClaimedOwner(owner)) {
        const info = await targetInfo(targetId);
        const url = validateClaimTargetInfo(info, expectedOrigin, expectedTitleIncludes);
        return {
          targetId,
          kind: owner.kind,
          origin: url.origin,
          url: sanitizedPageUrl(info.url),
          title: String(info.title || '').slice(0, 512),
          claimed: true,
        };
      }
      throw new ApiError(409, 'TARGET_ALREADY_OWNED', 'Target already belongs to this task.');
    }
    const claimingTaskId = claimingTargets.get(targetId);
    if (claimingTaskId && claimingTaskId !== task.id) {
      throw new ApiError(409, 'TARGET_ALREADY_CLAIMED', 'Target is already being claimed.');
    }
    const lockedTaskId = targetLocks.get(targetId);
    if (lockedTaskId && lockedTaskId !== task.id) {
      throw new ApiError(409, 'TARGET_ALREADY_CLAIMED', 'Target is busy in another task.');
    }
    claimingTargets.set(targetId, task.id);
    let sessionAttached = false;
    try {
      const initialInfo = await targetInfo(targetId);
      requireClaimTargetAvailable(initialInfo, task);
      validateClaimTargetInfo(initialInfo, expectedOrigin, expectedTitleIncludes);
      const sessionId = await ensureSession(targetId);
      sessionAttached = Boolean(sessionId);
      const confirmedInfo = await targetInfo(targetId);
      requireClaimTargetAvailable(confirmedInfo, task);
      const confirmedUrl = validateClaimTargetInfo(confirmedInfo, expectedOrigin, expectedTitleIncludes, { identityChanged: true });
      if (body.activate === true) await sendCDP('Target.activateTarget', { targetId });
      const entry = ownTab(task, targetId, 'claimed', null, confirmedInfo, {
        origin: 'claimed',
        rootKind: 'claimed',
      });
      task.lastActivity = Date.now();
      return {
        targetId,
        kind: entry.kind,
        origin: confirmedUrl.origin,
        url: sanitizedPageUrl(confirmedInfo.url),
        title: String(confirmedInfo.title || '').slice(0, 512),
        claimed: true,
      };
    } catch (error) {
      if (sessionAttached && !tabOwners.has(targetId)) await detachAndReleaseTab(targetId).catch(() => {});
      throw error;
    } finally {
      if (claimingTargets.get(targetId) === task.id) claimingTargets.delete(targetId);
    }
  });
}

async function downloadViaPage(task, targetId, body) {
  if (typeof body.url !== 'string' || !body.url) {
    throw new ApiError(400, 'URL_REQUIRED', 'download requires url.');
  }
  let requested;
  try {
    requested = new URL(body.url);
  } catch {
    throw new ApiError(400, 'INVALID_URL', 'url must be absolute.');
  }
  if (!['http:', 'https:'].includes(requested.protocol)) {
    throw new ApiError(400, 'INVALID_URL', 'Only http and https download URLs are allowed.');
  }
  if (requested.username || requested.password) {
    throw new ApiError(400, 'INVALID_URL', 'Credentials in the URL are not allowed.');
  }
  const maxBytes = Number.isFinite(Number(body.maxBytes))
    ? Math.min(Math.max(1, Math.floor(Number(body.maxBytes))), DOWNLOAD_MAX_BYTES_HARD)
    : DOWNLOAD_MAX_BYTES_DEFAULT;
  const timeoutMs = Number.isFinite(Number(body.timeoutMs))
    ? Math.min(Math.max(1000, Math.floor(Number(body.timeoutMs))), 300000)
    : 120000;
  const pageInfo = await targetInfo(targetId);
  let pageOrigin;
  try { pageOrigin = new URL(pageInfo?.url || 'about:blank').origin; } catch { pageOrigin = null; }
  const allowedHosts = Array.isArray(body.allowedHosts)
    ? body.allowedHosts.slice(0, DOWNLOAD_ALLOWED_HOSTS_LIMIT).map(normalizeAllowedHost).filter(Boolean) : [];
  const policy = { pageOrigin, allowedHosts };
  if (requested.protocol !== 'https:' && requested.origin !== pageOrigin) throw new ApiError(403, 'DOWNLOAD_HOST_NOT_ALLOWED', 'Cross-origin downloads must use HTTPS.');
  if (!downloadUrlAllowed(requested.href, policy) || isProtectedDownloadUrl(requested.href)) {
    throw new ApiError(403, 'DOWNLOAD_HOST_NOT_ALLOWED', 'Download URL is not the current origin or a confirmed HTTPS publisher host.');
  }
  const sessionId = await ensureSession(targetId);
  const key = `__webAccessDownload_${crypto.randomUUID().replace(/-/g, '')}`;
  const script = `(${startPageDownload.toString()})(${JSON.stringify({ key, startUrl: requested.href,
    pageOrigin, allowedHosts, maxBytes, timeoutMs, maxDepth: DOWNLOAD_MAX_WRAPPER_DEPTH })})`;
  downloadPolicies.set(sessionId, policy);
  try {
    await sendCDP('Fetch.enable', { patterns: [{ urlPattern: '*', requestStage: 'Request' }] }, sessionId);
  try {
    await fallbackEval(sessionId, script);
  } catch (error) {
    throw new ApiError(502, 'DOWNLOAD_START_FAILED', error.message || 'Download could not start.');
  }
  const deadline = Date.now() + timeoutMs + 10000;
  let metadata = null;
  while (Date.now() < deadline) {
    const { value: probe } = await fallbackEval(sessionId, `(() => { const x = window[${JSON.stringify(key)}]; if (!x || x.state === 'pending') return null; const { data, controller, ...rest } = x; return rest; })()`);
    if (probe && typeof probe === 'object') {
      if (probe.state !== 'done') {
        const code = policy.blocked ? 'unexpected_origin' : String(probe.code || 'download_failed');
        const mapped = code === 'http_401' ? 'auth_required'
          : code === 'http_403' ? 'access_denied'
            : code === 'http_429' ? 'rate_limited' : code === 'http_418' ? 'challenge'
              : code.startsWith('http_') ? 'access_denied'
                : ['too_large', 'not_pdf', 'incomplete', 'download_timeout'].includes(code) ? code
                  : 'download_failed';
        throw downloadFailure(mapped, `Browser download failed: ${code}`, { reason: code });
      }
      metadata = probe;
      break;
    }
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  if (!metadata) {
    throw new ApiError(504, 'download_timeout', 'Browser download timed out.');
  }
  const chars = Number(metadata.chars);
  const size = Number(metadata.bytes);
  const sha256 = String(metadata.sha256 || '');
  if (!Number.isSafeInteger(chars) || !Number.isSafeInteger(size) || size < 5 || size > maxBytes ||
      chars !== 4 * Math.ceil(size / 3) || !/^[a-f0-9]{64}$/.test(sha256) ||
      !downloadUrlAllowed(metadata.finalUrl, policy) || isProtectedDownloadUrl(metadata.finalUrl)) {
    throw downloadFailure(size > maxBytes ? 'too_large' : 'incomplete', 'Browser download metadata is invalid.');
  }
  const parts = [];
  for (let offset = 0; offset < chars; offset += DOWNLOAD_CHUNK_CHARS) {
    const { value: part } = await fallbackEval(sessionId, `window[${JSON.stringify(key)}].data.slice(${offset}, ${offset + DOWNLOAD_CHUNK_CHARS})`);
    if (typeof part !== 'string') {
        throw downloadFailure('incomplete', 'Browser download chunk is invalid.');
    }
    parts.push(part);
  }
  const raw = Buffer.from(parts.join(''), 'base64');
  if (raw.length !== size) throw downloadFailure('incomplete', 'Browser download length mismatch.');
  const actual = crypto.createHash('sha256').update(raw).digest('hex');
  if (actual !== sha256) throw downloadFailure('incomplete', 'Browser download integrity check failed.');
  if (!raw.subarray(0, 5).equals(Buffer.from('%PDF-'))) {
    throw downloadFailure('not_pdf', 'Browser download is not a PDF.');
  }
  return binaryResponse(200, raw, metadata.isPdf ? 'application/pdf' : 'application/octet-stream', {
    'X-Download-Sha256': sha256,
    'X-Download-Bytes': String(size),
    'X-Download-Is-Pdf': metadata.isPdf ? 'true' : 'false',
    'X-Download-Final-Url': encodeURIComponent(String(metadata.finalUrl || requested.href)),
  });
  } finally {
    await fallbackEval(sessionId, `(() => { const x = window[${JSON.stringify(key)}]; if (x?.controller) x.controller.abort(); delete window[${JSON.stringify(key)}]; })()`).catch(() => {});
    downloadPolicies.delete(sessionId);
    await sendCDP('Fetch.enable', { patterns: chromePort ? [
      { urlPattern: `http://127.0.0.1:${chromePort}/*`, requestStage: 'Request' },
      { urlPattern: `http://localhost:${chromePort}/*`, requestStage: 'Request' },
    ] : [] }, sessionId).catch(() => {});
  }

}

// Login network guard: while a login is being submitted, every request of the
// task page is paused. Same-origin requests continue. Cross-origin requests may
// continue only as GET/HEAD without the secret in the URL; any URL carrying the
// secret is blocked. The guard ends at the first top-level navigation or after
// LOGIN_GUARD_WINDOW_MS, so later SSO redirects (e.g. SAML POST) are untouched.
function secretVariants(secret) {
  if (typeof secret !== 'string' || !secret) return [];
  const encoded = encodeURIComponent(secret);
  return [...new Set([secret, encoded, encoded.replace(/%20/g, '+'), Buffer.from(secret, 'utf8').toString('base64')])];
}

function loginRequestPermitted(guard, params, targetId) {
  const request = params.request || {};
  const rawUrl = String(request.url || '');
  let url;
  try { url = new URL(rawUrl); } catch { guard.blocked++; return false; }
  const topLevelDocument = params.resourceType === 'Document' && (!params.frameId || params.frameId === targetId);
  if (guard.secrets.some(value => rawUrl.includes(value))) {
    guard.blocked++; guard.credentialBlocked = true; return false;
  }
  const method = String(request.method || 'GET').toUpperCase();
  let permitted = url.origin === guard.origin;
  if (!permitted && ['GET', 'HEAD'].includes(method)) {
    permitted = !guard.secrets.some(value => String(request.postData || '').includes(value));
  }
  if (!permitted) {
    guard.blocked++;
    if (topLevelDocument || guard.secrets.some(value => String(request.postData || '').includes(value))) guard.credentialBlocked = true;
    return false;
  }
  if (topLevelDocument) guard.navigated = true;
  return true;
}

async function restoreFetchGuard(sessionId) {
  await sendCDP('Fetch.enable', { patterns: chromePort ? [
    { urlPattern: `http://127.0.0.1:${chromePort}/*`, requestStage: 'Request' },
    { urlPattern: `http://localhost:${chromePort}/*`, requestStage: 'Request' },
  ] : [] }, sessionId).catch(() => {});
}

async function guardedLoginSubmit(sessionId, origin, secret, submit) {
  const guard = { origin, secrets: secretVariants(secret), navigated: false, blocked: 0, credentialBlocked: false };
  loginGuards.set(sessionId, guard);
  try {
    try {
      await sendCDP('Fetch.enable', { patterns: [{ urlPattern: '*', requestStage: 'Request' }] }, sessionId);
    } catch {
      return { result: { status: 'network_guard_unavailable' }, guard };
    }
    const result = await submit();
    if (result?.status === 'submitted') {
      const deadline = Date.now() + LOGIN_GUARD_WINDOW_MS;
      while (!guard.navigated && !guard.credentialBlocked && Date.now() < deadline) await delay(50);
    }
    return { result, guard };
  } finally {
    guard.secrets = [];
    await restoreFetchGuard(sessionId);
    loginGuards.delete(sessionId);
  }
}

// The secret is passed as a call argument, not embedded in script source.
async function callLoginProgram(sessionId, options) {
  const root = await sendCDP('Runtime.evaluate', { expression: 'globalThis', returnByValue: false }, sessionId);
  const objectId = root?.result?.objectId;
  if (!objectId) return { status: 'unavailable' };
  try {
    const called = await sendCDP('Runtime.callFunctionOn', {
      objectId, functionDeclaration: loginFormProgram.toString(),
      arguments: [{ value: options }], returnByValue: true, awaitPromise: true,
    }, sessionId);
    if (called.exceptionDetails) return { status: 'script_error' };
    const value = called.result?.value;
    return value && typeof value === 'object' ? value : { status: 'unavailable' };
  } finally {
    await sendCDP('Runtime.releaseObject', { objectId }, sessionId).catch(() => {});
  }
}

function loginOutcome(probe, submitted, guard, extra, statusKey) {
  let status = submitted?.status || 'submit_unknown';
  if (status === 'submitted' && guard?.credentialBlocked) status = 'blocked_by_network_guard';
  const output = { ...probe, ...extra, [statusKey]: status,
    state: status === 'submitted' ? 'login_submitted' : probe.state };
  if (submitted?.submitMode) output.submitMode = submitted.submitMode;
  if (guard) output.networkGuard = { navigated: guard.navigated, blockedRequests: guard.blocked,
    credentialRequestBlocked: guard.credentialBlocked };
  return output;
}

const PERSONAL_ATTRIBUTE_CATEGORIES = new Set(['name', 'email', 'person_id', 'phone']);
const PROGRESS_STATES = new Set(['login_submitted', 'attribute_consent_submitted']);

// Only the immediate external source in this tab may vouch for the recipient.
function verifyServiceProvider(owner, idpHost, consent, providers) {
  const source = owner?.source;
  const issuer = owner?.samlRequest?.host === idpHost ? owner.samlRequest.spEntityId : null;
  const entries = providers.serviceProviders;
  const listed = issuer ? entries.filter(entry => entry.entityIds.includes(issuer)) : [];
  const from = source?.protocol === 'https:' && !owner.insecureChain
    ? entries.filter(entry => hostMatches(source.host, entry.hosts)) : [];
  if (listed.length > 1 || from.length > 1) return { evidence: 'ambiguous' };
  if (listed.length) return from.includes(listed[0])
    ? { entry: listed[0], evidence: 'saml_request_issuer' } : { evidence: 'saml_issuer_without_history' };
  if (!source) return { evidence: 'no_evidence' };
  if (source.protocol !== 'https:' || owner.insecureChain) return { evidence: 'insecure_source' };
  if (issuer) {
    let url;
    try { url = new URL(issuer); } catch { return { evidence: 'saml_issuer_unlisted' }; }
    const unlisted = { evidence: 'saml_issuer_unlisted' };
    if (url.protocol !== 'https:' || url.username || url.password || url.port) return unlisted;
    // Never echo request parameters, credentials, fragments or opaque identifiers.
    const path = /^\/(?:(?:oa|sp|sso|saml2?|shibboleth|metadata)\/){0,4}(?:shibboleth(?:-sp)?|entity|saml2?|metadata|sp)?\/?$/i.test(url.pathname)
      ? url.pathname : '';
    unlisted.spEntityId = url.origin + path;
    if (url.search || url.hash) return unlisted;
    if (from.length && hostMatches(url.hostname, from[0].hosts) &&
        (!consent.spMatches?.length || consent.spMatches.includes(from[0].id)))
      return { entry: from[0], evidence: 'publisher_host_and_history' };
    const domain = registrableDomain(source.host);
    if (!from.length && consent.kind !== 'terms' && domain && domain === registrableDomain(url.hostname) &&
        !entries.some(entry => hostMatches(url.hostname, entry.hosts)) && !consent.spMatches?.length)
      return { groupOnly: true, evidence: 'https_same_registrable_domain' };
    return unlisted;
  }
  if (!from.length) return { evidence: 'came_from_unlisted_host' };
  if (consent.spMatches?.length && !consent.spMatches.includes(from[0].id)) return { evidence: 'name_mismatch' };
  return { entry: from[0], evidence: consent.spMatches?.length ? 'page_name_and_history' : 'navigation_history' };
}

async function handleConsentStep(task, targetId, sessionId, consent, providers, spNames, body) {
  const stop = (reason, extra = {}) => ({ state: 'attribute_consent_required', failureCode: 'attribute_consent_required',
    interactionRequired: true, handoffRequired: reason !== 'observe_only', reason, ...extra });
  if (consent.status !== 'ready') return stop(consent.status || 'attributes_unparsed');
  let pageOrigin = null;
  try {
    const url = new URL((await targetInfo(targetId))?.url || '');
    if (url.protocol === 'https:') pageOrigin = url.origin;
  } catch {}
  if (!pageOrigin || pageOrigin !== consent.origin) return stop('idp_unverified');
  const owner = tabOwners.get(targetId);
  const host = String(consent.host || '').toLowerCase();
  const classification = consent.kind === 'terms'
    ? classifyTermsStatement(consent.statement, providers.autoConsentCategories)
    : classifyReleaseAttributes(consent.attributes, providers.autoConsentCategories);
  const details = { consentType: consent.kind === 'terms' ? 'terms_of_use' : 'attribute_release',
    attributeCategories: classification.categories };
  if (!providers.identityProviders.some(entry => entry.hosts.includes(host)) || pageOrigin !== 'https://' + host)
    return stop('idp_unverified', details);
  const verified = verifyServiceProvider(owner, host, consent, providers);
  details.spEvidence = verified.evidence;
  if (verified.spEntityId) details.spEntityId = verified.spEntityId;
  if (verified.entry) details.serviceProvider = verified.entry.id;
  if (verified.groupOnly) {
    const extra = classification.categories.filter(value => !['affiliation', 'organization'].includes(value));
    if (extra.length && classification.autoConsent) return stop('attributes_not_allowed', { ...details, blockedCategories: extra });
  }
  if (classification.unparsed) return stop('attributes_unparsed', details);
  if (!classification.autoConsent) {
    const personal = classification.blocked.some((category) => PERSONAL_ATTRIBUTE_CATEGORIES.has(category));
    return stop(personal ? 'personal_attributes' : 'attributes_not_allowed', { ...details, blockedCategories: classification.blocked });
  }
  if (!verified.entry && !verified.groupOnly)
    return stop('sp_unverified', { ...details, handoffRequired: !details.spEntityId });
  if (!body.allowAutofill || body.allowAttributeConsent === false) return stop('observe_only', { ...details, consentEligible: true });
  const attemptKey = `${task.id}:${targetId}:consent:${consent.kind}:${host}:${consent.path}:${consent.flowStep || ''}`;
  if (loginAttempts.has(attemptKey)) return stop('already_attempted', details);
  loginAttempts.set(attemptKey, Date.now());
  const { value: submitted } = await fallbackEval(sessionId,
    `(${consentPageProgram.toString()})(${JSON.stringify({ submit: true, spNames, expected: consent })})`);
  if (submitted?.status !== 'submitted') return stop(submitted?.status || 'submit_unknown', details);
  return { state: 'attribute_consent_submitted', failureCode: null, interactionRequired: false, handoffRequired: false,
    reason: 'attribute_release', consent: { ...details, rememberMode: submitted.rememberMode } };
}

// Wait for the page to move on after a login or consent submission, including
// SAML auto-POST pages that hand the response on to the service provider.
async function settleAfterStep(targetId, sessionId, beforeUrl) {
  const deadline = Date.now() + ACCESS_SETTLE_MS;
  let changedAt = null;
  while (Date.now() < deadline) {
    const owner = tabOwners.get(targetId);
    if (!owner) return;
    if (owner.url !== beforeUrl && changedAt === null) changedAt = Date.now();
    const state = lifecycleState(targetId);
    if (changedAt !== null && (state.load || (state.domcontentloaded && Date.now() - changedAt > 1000))) {
      let relaying = false;
      try {
        ({ value: relaying } = await fallbackEval(sessionId,
          '!!document.querySelector(\'form input[name="SAMLResponse"],form input[name="SAMLRequest"]\')'));
      } catch {}
      if (!relaying) return;
      beforeUrl = owner.url; changedAt = null;
    }
    await delay(100);
  }
}

async function handleBrowserAccess(task, targetId, body) {
  const maxSteps = boundedInteger(body.maxSteps, 1, 1, 6, 'maxSteps');
  const sessionId = await ensureSession(targetId);
  const steps = [];
  let result;
  for (let step = 0; step < maxSteps; step++) {
    const beforeUrl = tabOwners.get(targetId)?.url;
    result = await accessStep(task, targetId, sessionId, body);
    steps.push({ state: result.state, ...(result.loginMethod ? { loginMethod: result.loginMethod } : {}),
      ...(result.reason ? { reason: result.reason } : {}),
      ...(result.consent?.spEvidence ? { spEvidence: result.consent.spEvidence } : {}) });
    if (!PROGRESS_STATES.has(result.state)) break;
    if (maxSteps === 1) break;
    await settleAfterStep(targetId, sessionId, beforeUrl);
    if (step === maxSteps - 1) {
      // Out of steps: report where the chain stands without acting again.
      result = { ...(await accessStep(task, targetId, sessionId, { ...body, allowAutofill: false })), lastAction: result.state };
      steps.push({ state: result.state, observedOnly: true });
    }
  }
  return maxSteps > 1 ? { ...result, steps } : result;
}

async function accessStep(task, targetId, sessionId, body) {
  const owner = tabOwners.get(targetId);
  if (owner) {
    try { const info = await targetInfo(targetId); if (info?.url) recordTabHost(owner, info.url); } catch {}
  }
  const providers = loadFederatedProviders();
  const spNames = Object.fromEntries(providers.serviceProviders.map((entry) => [entry.id, entry.names]));
  const { value: consent } = await fallbackEval(sessionId,
    `(${consentPageProgram.toString()})(${JSON.stringify({ submit: false, spNames })})`);
  const { value: probe } = await fallbackEval(sessionId, `(${accessProbe.toString()})()`);
  if (!probe || typeof probe !== 'object') throw new ApiError(502, 'action_timeout', 'Access probe did not return a state.');
  if (probe.handoffRequired || ['access_denied', 'rate_limited', 'page_pending'].includes(probe.state)) return probe;
  if (consent?.consent) return handleConsentStep(task, targetId, sessionId, consent, providers, spNames, body);
  if (!body.allowAutofill || probe.state !== 'auth_required') return probe;
  if (downloadPolicies.has(sessionId) || loginGuards.has(sessionId)) return { ...probe, autofillStatus: 'busy' };
  const { value: form } = await fallbackEval(sessionId, loginAutofillExpression(false, { allowScriptSubmit: true }));
  if (form?.status === 'ready') {
    // 1. The browser already autofilled a saved account: submit it as-is.
    const attemptKey = `${task.id}:${targetId}:${form.host}:${form.path}`;
    if (loginAttempts.has(attemptKey)) return { ...probe, autofillStatus: 'already_attempted' };
    // Record before the mutation. An ambiguous timeout must never replay a login.
    loginAttempts.set(attemptKey, Date.now());
    const { result, guard } = await guardedLoginSubmit(sessionId, form.origin, null, async () =>
      (await fallbackEval(sessionId, loginAutofillExpression(true, { allowScriptSubmit: true }))).value);
    return loginOutcome(probe, result, guard, { loginMethod: 'browser_autofill' }, 'autofillStatus');
  }
  const autofillStatus = form?.status || 'unavailable';
  if (!['identity_not_filled', 'password_not_filled'].includes(autofillStatus) || body.allowCredentialHelper === false) {
    return { ...probe, autofillStatus };
  }
  // 2. Fallback: the browser offers a native account picker (several saved
  //    accounts) or nothing. Use the user's OS credential store entry for this
  //    exact HTTPS origin, written and submitted by the Broker in this tab.
  const base = { ...probe, autofillStatus, loginMethod: 'credential_helper' };
  let origin = null;
  try {
    const url = new URL((await targetInfo(targetId))?.url || '');
    if (url.protocol === 'https:') origin = url.origin;
  } catch {}
  if (!origin) return { ...base, credentialStatus: 'origin_unverified' };
  const check = await callLoginProgram(sessionId, { mode: 'credential', submit: false, expectedOrigin: origin, allowScriptSubmit: true });
  if (check.status !== 'ready') return { ...base, credentialStatus: check.status };
  const attemptKey = `${task.id}:${targetId}:${check.host}:${check.path}`;
  if (loginAttempts.has(attemptKey)) return { ...base, credentialStatus: 'already_attempted' };
  const account = typeof body.account === 'string' && body.account.trim() ? body.account.trim().slice(0, 256) : null;
  let credential;
  try { credential = await readLoginCredential(origin, account); }
  catch { credential = { status: 'store_unavailable' }; }
  if (credential?.status !== 'ok' || typeof credential.secret !== 'string' || !credential.secret) {
    return { ...base, credentialStatus: credential?.status === 'ok' ? 'not_configured' : (credential?.status || 'store_unavailable') };
  }
  loginAttempts.set(attemptKey, Date.now());
  try {
    const { result, guard } = await guardedLoginSubmit(sessionId, origin, credential.secret, () =>
      callLoginProgram(sessionId, { mode: 'credential', submit: true, expectedOrigin: origin, allowScriptSubmit: true,
        account: credential.account, secret: credential.secret }));
    return loginOutcome(probe, result, guard, base, 'credentialStatus');
  } finally {
    credential.secret = null;
    credential = null;
  }
}

async function fallbackEval(sessionId, expression) {
  const result = await sendCDP('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true }, sessionId);
  if (result.exceptionDetails) throw new ApiError(400, 'EVAL_FAILED', result.exceptionDetails.text || 'Evaluation failed.');
  return { value: result.result?.value };
}

async function handleRoute(req, parsed, rawBody) {
  const pathname = parsed.pathname;
  if (pathname === '/health' && req.method === 'GET') {
    return jsonResponse(200, {
      service: 'web-access-cdp-proxy',
      status: 'ok',
      protocolVersion: PROTOCOL_VERSION,
      connected: websocketOpen(),
      proxyPort: PORT,
      requestedBrowser: BROWSER_OVERRIDE,
      browser: connectedBrowser || requestedBrowserInfo(),
      profileMode: PROFILE_MODE,
      managedProfile: PROFILE_MODE === 'managed',
      managedInstanceId: MANAGED_INSTANCE_ID,
      brokerVersion: REPORTED_BROKER_VERSION,
      sessions: sessions.size,
      managedTabs: tabOwners.size,
      claimedTabs: claimedTabCount(),
      activeTasks: activeTaskCount(),
      chromePort,
      controlProbe,
      cdp: {
        connected: websocketOpen(),
        connecting: Boolean(connectingPromise),
        port: chromePort,
        wsPathAvailable: Boolean(chromeWsPath),
        lastHandshakeAt: cdpHandshakeAt,
      },
      // A 404 from the HTTP discovery endpoint (/json/version) only means that
      // endpoint is unavailable. It must never be treated as proof that the CDP
      // WebSocket is down; only a failed handshake or tab creation is.
      httpDiscovery: {
        required: false,
        note: 'HTTP /json discovery is optional; WebSocket CDP is authoritative.',
      },
      pid: process.pid,
    });
  }
  if (pathname === '/capabilities' && req.method === 'GET') return jsonResponse(200, capabilities());
  if (LEGACY_PATHS.has(pathname)) {
    return jsonResponse(410, {
      error: 'LEGACY_API_DISABLED',
      code: 'LEGACY_API_DISABLED',
      message: 'Unversioned browser operation APIs are disabled.',
      migration: 'references/migration-dual-proxy.2.md',
    });
  }
  if (!pathname.startsWith('/v2/')) throw new ApiError(404, 'NOT_FOUND', 'Endpoint was not found.');
  await connect();

  if (pathname === '/v2/tasks' && req.method === 'POST') {
    parseJsonBody(rawBody, { allowEmpty: true });
    if (activeTaskCount() >= TASK_LIMIT) throw new ApiError(429, 'TASK_LIMIT_REACHED', `At most ${TASK_LIMIT} active tasks are allowed.`);
    const { task, taskToken } = newTask();
    return jsonResponse(201, { taskId: task.id, taskToken, state: task.state });
  }

  const taskStateMatch = /^\/v2\/tasks\/([^/]+)$/.exec(pathname);
  if (taskStateMatch && req.method === 'GET') {
    const task = authenticate(req, decodeURIComponent(taskStateMatch[1]));
    return jsonResponse(200, { taskId: task.id, state: task.state, tabCount: task.tabs.size, lastActivity: new Date(task.lastActivity).toISOString() });
  }

  const taskActionMatch = /^\/v2\/tasks\/([^/]+)\/(handoff|resume|complete)$/.exec(pathname);
  if (taskActionMatch && req.method === 'POST') {
    const task = authenticate(req, decodeURIComponent(taskActionMatch[1]));
    const body = parseJsonBody(rawBody, { allowEmpty: true });
    const action = taskActionMatch[2];
    if (action === 'handoff') return jsonResponse(200, await taskHandoff(task, body));
    if (action === 'resume') return jsonResponse(200, await taskResume(task));
    return jsonResponse(200, await taskComplete(task, Boolean(body.keep)));
  }

  const deleteTaskMatch = /^\/v2\/tasks\/([^/]+)$/.exec(pathname);
  if (deleteTaskMatch && req.method === 'DELETE') {
    const task = authenticate(req, decodeURIComponent(deleteTaskMatch[1]));
    return jsonResponse(200, await taskComplete(task, false));
  }

  if (pathname === '/v2/tabs' && req.method === 'POST') {
    const task = authenticate(req);
    const body = parseJsonBody(rawBody, { allowEmpty: true });
    return withTaskMutex(task, async () => {
      requireActive(task);
      const url = body.url === undefined ? 'about:blank' : String(body.url);
      let validated;
      try { validated = new URL(url); } catch { throw new ApiError(400, 'INVALID_URL', 'url must be an absolute URL.'); }
      if (!['http:', 'https:', 'about:'].includes(validated.protocol)) throw new ApiError(400, 'INVALID_URL', 'Only http, https, and about URLs are allowed.');
      const result = await sendCDP(
        'Target.createTarget',
        { url: 'about:blank', background: body.background !== false },
        null,
        CDP_COMMAND_TIMEOUT,
        { onLateResult: (late) => handleLateCreatedTarget(task, late, url) },
      );
      if (!result.targetId) throw new Error('Target.createTarget returned no targetId.');
      ownTab(task, result.targetId, 'created', null, { url: 'about:blank' });
      await navigateCreatedTarget(result.targetId, url);
      if (url === 'about:blank') controlProbe = { passed: true, checkedAt: new Date().toISOString(), background: body.background !== false };
      task.lastActivity = Date.now();
      return jsonResponse(201, { targetId: result.targetId, kind: 'created' });
    });
  }

  if (pathname === '/v2/tabs' && req.method === 'GET') {
    const task = authenticate(req);
    requireActive(task);
    task.lastActivity = Date.now();
    return jsonResponse(200, await listTaskTabs(task));
  }

  if (pathname === '/v2/tabs/candidates' && req.method === 'GET') {
    const task = authenticate(req);
    if (PROFILE_MODE !== 'existing') {
      throw new ApiError(403, 'CLAIM_DISABLED_IN_MANAGED_MODE', 'Tab claiming is available only in existing browser mode.');
    }
    return jsonResponse(200, await listTabCandidates(task, parsed.searchParams));
  }

  if (pathname === '/v2/tabs/claim' && req.method === 'POST') {
    const task = authenticate(req);
    const body = parseJsonBody(rawBody);
    return jsonResponse(200, await claimTab(task, body));
  }

  const releaseMatch = /^\/v2\/tabs\/([^/]+)\/release$/.exec(pathname);
  if (releaseMatch && req.method === 'POST') {
    const task = authenticate(req);
    const targetId = decodeURIComponent(releaseMatch[1]);
    assertOwned(task, targetId);
    cancelTargetWaits(task, targetId, 'released');
    await detachAndReleaseTab(targetId);
    task.lastActivity = Date.now();
    return jsonResponse(200, { targetId, released: true, closed: false });
  }

  const tabMatch = /^\/v2\/tabs\/([^/]+)(?:\/(snapshot|action|wait|dialog|navigate|back|eval|click|click-at|set-files|setFiles|scroll|screenshot|frames|frame-text|download|access))?$/.exec(pathname);
  if (!tabMatch) throw new ApiError(404, 'NOT_FOUND', 'Endpoint was not found.');
  const targetId = decodeURIComponent(tabMatch[1]);
  const operation = tabMatch[2] || null;
  const task = authenticate(req);
  requireActive(task);
  assertOwned(task, targetId);

  if (!operation && req.method === 'GET') {
    const release = acquireTarget(task, targetId);
    try {
      const info = await targetInfo(targetId);
      if (!info) {
        removeOwnedTab(targetId);
        throw new ApiError(404, 'TARGET_NOT_FOUND', 'Target was not found.');
      }
      return jsonResponse(200, {
        targetId,
        type: info.type,
        title: info.title,
        url: isClaimedOwner(tabOwners.get(targetId)) ? sanitizedPageUrl(info.url) : info.url,
        kind: tabOwners.get(targetId)?.kind,
        origin: tabOwners.get(targetId)?.origin,
        rootKind: tabOwners.get(targetId)?.rootKind,
        generation: tabOwners.get(targetId)?.generation || 0,
        dialog: dialogs.get(targetId) || null,
      });
    } finally { release(); }
  }

  if (!operation && req.method === 'DELETE') {
    const owner = assertOwned(task, targetId);
    if (isClaimedOwner(owner)) {
      throw new ApiError(403, 'CLAIMED_TAB_CLOSE_FORBIDDEN', 'Claimed tabs and their popups cannot be closed by the Broker.');
    }
    const release = acquireTarget(task, targetId);
    try {
      const result = await closeOwnedTarget(targetId, { taskId: task.id });
      return jsonResponse(200, { targetId, closed: result.closed, released: result.released });
    } finally { release(); }
  }

  if (operation === 'snapshot' && req.method === 'GET') {
    const release = acquireTarget(task, targetId);
    try {
      if (dialogs.has(targetId)) throw new ApiError(409, 'DIALOG_OPEN', 'Handle the JavaScript dialog before taking a snapshot.');
      return jsonResponse(200, await buildSnapshot(task, targetId, parsed.searchParams));
    }
    finally { release(); }
  }

  if (operation === 'frames' && req.method === 'GET') {
    const release = acquireTarget(task, targetId);
    try {
      if (dialogs.has(targetId)) throw new ApiError(409, 'DIALOG_OPEN', 'Handle the JavaScript dialog before reading frames.');
      return jsonResponse(200, { frames: await pageFrames.listFrames(targetId) });
    } finally { release(); }
  }

  if (operation === 'screenshot' && req.method === 'GET') {
    if (parsed.searchParams.has('file')) throw new ApiError(400, 'OUTPUT_PATH_DISABLED', 'Proxy does not accept local screenshot paths.');
    const format = parsed.searchParams.get('format') || 'png';
    if (!['png', 'jpeg'].includes(format)) throw new ApiError(400, 'INVALID_FORMAT', 'format must be png or jpeg.');
    const rawFullPage = parsed.searchParams.get('fullPage');
    let fullPage = false;
    if (rawFullPage !== null) {
      const normalizedFullPage = rawFullPage.trim().toLowerCase();
      if (normalizedFullPage === '1' || normalizedFullPage === 'true') fullPage = true;
      else if (normalizedFullPage === '0' || normalizedFullPage === 'false') fullPage = false;
      else throw new ApiError(400, 'INVALID_FULL_PAGE', 'fullPage must be true, false, 1, or 0.');
    }
    const release = acquireTarget(task, targetId);
    try {
      if (dialogs.has(targetId)) throw new ApiError(409, 'DIALOG_OPEN', 'Handle the JavaScript dialog before taking a screenshot.');
      const sessionId = await ensureSession(targetId);
      const screenshotParams = { format, ...(format === 'jpeg' ? { quality: 80 } : {}) };
      if (fullPage) {
        const metrics = await sendCDP('Page.getLayoutMetrics', {}, sessionId);
        const contentSize = metrics?.cssContentSize || metrics?.contentSize;
        const viewport = metrics?.cssLayoutViewport || metrics?.cssVisualViewport || metrics?.layoutViewport || metrics?.visualViewport;
        const originX = Number.isFinite(Number(contentSize?.x)) ? Math.max(0, Number(contentSize.x)) : 0;
        const originY = Number.isFinite(Number(contentSize?.y)) ? Math.max(0, Number(contentSize.y)) : 0;
        const width = Math.ceil(Math.max(Number(contentSize?.width) || 0, Number(viewport?.clientWidth) || 0));
        const height = Math.ceil(Math.max(Number(contentSize?.height) || 0, Number(viewport?.clientHeight) || 0));
        if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
          throw new ApiError(502, 'INVALID_LAYOUT_METRICS', 'Browser returned invalid layout dimensions for full-page screenshot.');
        }
        if (width > SCREENSHOT_MAX_FULLPAGE_PX || height > SCREENSHOT_MAX_FULLPAGE_PX) {
          throw new ApiError(
            413,
            'SCREENSHOT_TOO_LARGE',
            `Full-page dimensions (${width}x${height}) exceed ${SCREENSHOT_MAX_FULLPAGE_PX}px; scroll and capture sections instead.`,
          );
        }
        screenshotParams.captureBeyondViewport = true;
        screenshotParams.clip = { x: originX, y: originY, width, height, scale: 1 };
      }
      const result = await sendCDP('Page.captureScreenshot', screenshotParams, sessionId);
      return binaryResponse(200, Buffer.from(result.data || '', 'base64'), `image/${format}`);
    } finally { release(); }
  }

  if (req.method !== 'POST') throw new ApiError(405, 'METHOD_NOT_ALLOWED', 'Method is not allowed.');
  const body = parseJsonBody(rawBody, { allowEmpty: operation === 'back' });
  const release = acquireTarget(task, targetId);
  try {
    if (operation !== 'dialog' && dialogs.has(targetId)) {
      throw new ApiError(409, 'DIALOG_OPEN', 'Handle the JavaScript dialog before continuing.');
    }
    if (operation === 'download') return await downloadViaPage(task, targetId, body);
    if (operation === 'access') return jsonResponse(200, await handleBrowserAccess(task, targetId, body));
    if (operation === 'action') return jsonResponse(200, await performAction(task, targetId, body));
    if (operation === 'wait') return jsonResponse(200, await waitForCondition(task, targetId, body));
    if (operation === 'frame-text') {
      // The frame must be rediscovered beneath this owned page for every request.
      // No caller expression, target/session override, or action is accepted here.
      if (Object.keys(body).some(key => key !== 'frameId')) throw new ApiError(400, 'INVALID_FRAME_REQUEST', 'frame-text accepts frameId only.');
      let frame;
      try { frame = await pageFrames.frameContext(targetId, body.frameId); }
      catch (error) {
        if (error instanceof FrameError) throw new ApiError(400, 'INVALID_FRAME', error.message);
        throw error;
      }
      const result = await sendCDP('Runtime.evaluate', {
        expression: '({ title: document.title, url: location.href, text: (document.body?.innerText || "").slice(0, 100000) })',
        returnByValue: true,
        contextId: frame.contextId,
      }, frame.sessionId);
      if (result.exceptionDetails) throw new ApiError(400, 'FRAME_READ_FAILED', result.exceptionDetails.text || 'Frame reading failed.');
      return jsonResponse(200, { frameId: body.frameId, crossProcess: frame.frame.crossProcess, value: result.result?.value });
    }
    if (operation === 'click-at') {
      if (typeof body.x !== 'number' || typeof body.y !== 'number' || !Number.isFinite(body.x) || !Number.isFinite(body.y) || body.x < 0 || body.y < 0) {
        throw new ApiError(400, 'INVALID_COORDINATES', 'click-at requires finite non-negative numeric x and y viewport coordinates.');
      }
      let route;
      try { route = await pageFrames.routePoint(targetId, body.x, body.y); }
      catch (error) {
        if (error instanceof FrameError) throw new ApiError(400, 'COORDINATE_OUT_OF_VIEWPORT', error.message);
        throw error;
      }
      await sendCDP('Input.dispatchMouseEvent', {
        type: 'mouseMoved', x: route.x, y: route.y, button: 'none', buttons: 0, clickCount: 0,
      }, route.sessionId);
      await mouseClick(route.sessionId, route.x, route.y, targetId);
      return jsonResponse(200, {
        clicked: true,
        x: body.x,
        y: body.y,
        ...(route.frameId ? { frameId: route.frameId, crossProcess: route.crossProcess, depth: route.depth } : {}),
      });
    }
    const sessionId = await ensureSession(targetId);
    if (operation === 'dialog') {
      const current = dialogs.get(targetId);
      if (!current) throw new ApiError(409, 'NO_DIALOG', 'No JavaScript dialog is open.');
      if (!['accept', 'dismiss'].includes(body.action)) throw new ApiError(400, 'INVALID_DIALOG_ACTION', 'dialog action must be accept or dismiss.');
      await sendCDP('Page.handleJavaScriptDialog', {
        accept: body.action === 'accept',
        ...(body.promptText !== undefined ? { promptText: String(body.promptText) } : {}),
      }, sessionId);
      if (dialogs.get(targetId)?.generation === current.generation) {
        dialogs.delete(targetId);
        invalidateTarget(targetId);
      }
      return jsonResponse(200, { ok: true, action: body.action, type: current.type });
    }
    if (operation === 'navigate') {
      if (typeof body.url !== 'string' || !body.url) throw new ApiError(400, 'URL_REQUIRED', 'navigate requires url.');
      let url;
      try { url = new URL(body.url); } catch { throw new ApiError(400, 'INVALID_URL', 'url must be absolute.'); }
      if (!['http:', 'https:', 'about:'].includes(url.protocol)) throw new ApiError(400, 'INVALID_URL', 'Only http, https, and about URLs are allowed.');
      invalidateTarget(targetId);
      lifecycle.set(targetId, { domcontentloaded: false, load: false });
      const result = await sendCDP('Page.navigate', { url: body.url }, sessionId);
      return jsonResponse(200, { ok: true, frameId: result.frameId, loaderId: result.loaderId });
    }
    if (operation === 'back') {
      invalidateTarget(targetId);
      lifecycle.set(targetId, { domcontentloaded: false, load: false });
      await sendCDP('Runtime.evaluate', { expression: 'history.back()' }, sessionId);
      return jsonResponse(200, { ok: true });
    }
    if (operation === 'eval') {
      if (typeof body.expression !== 'string') throw new ApiError(400, 'EXPRESSION_REQUIRED', 'eval requires expression.');
      if (body.frameId !== undefined) {
        let frame;
        try { frame = await pageFrames.frameContext(targetId, body.frameId); }
        catch (error) {
          if (error instanceof FrameError) throw new ApiError(400, 'INVALID_FRAME', error.message);
          throw error;
        }
        const result = await sendCDP('Runtime.evaluate', {
          expression: body.expression,
          returnByValue: true,
          awaitPromise: true,
          contextId: frame.contextId,
        }, frame.sessionId);
        if (result.exceptionDetails) throw new ApiError(400, 'EVAL_FAILED', result.exceptionDetails.text || 'Evaluation failed.');
        return jsonResponse(200, { value: result.result?.value, frameId: body.frameId, crossProcess: frame.frame.crossProcess });
      }
      return jsonResponse(200, await fallbackEval(sessionId, body.expression));
    }
    if (operation === 'click') {
      if (typeof body.selector !== 'string' || !body.selector) throw new ApiError(400, 'SELECTOR_REQUIRED', 'click requires selector.');
      const expression = `(() => { const el = document.querySelector(${JSON.stringify(body.selector)}); if (!el) return { found: false }; el.scrollIntoView({ block: 'center' }); el.click(); return { found: true, clicked: true }; })()`;
      const result = await fallbackEval(sessionId, expression);
      if (result.value?.found === false) throw new ApiError(404, 'ELEMENT_NOT_FOUND', 'Selector did not match an element.');
      return jsonResponse(200, result.value);
    }
    if (operation === 'set-files' || operation === 'setFiles') {
      if (typeof body.selector !== 'string' || !Array.isArray(body.files) || !body.files.length || body.files.some((file) => typeof file !== 'string')) {
        throw new ApiError(400, 'INVALID_FILES', 'set-files requires selector and a non-empty files array.');
      }
      const documentResult = await sendCDP('DOM.getDocument', {}, sessionId);
      const nodeResult = await sendCDP('DOM.querySelector', { nodeId: documentResult.root.nodeId, selector: body.selector }, sessionId);
      if (!nodeResult.nodeId) throw new ApiError(404, 'ELEMENT_NOT_FOUND', 'File input was not found.');
      await sendCDP('DOM.setFileInputFiles', { nodeId: nodeResult.nodeId, files: body.files }, sessionId);
      return jsonResponse(200, { ok: true, files: body.files.length });
    }
    if (operation === 'scroll') {
      const y = Number.isFinite(Number(body.y)) ? Number(body.y) : 1000;
      const x = Number.isFinite(Number(body.x)) ? Number(body.x) : 0;
      const direction = body.direction || 'down';
      if (!['down', 'up', 'top', 'bottom'].includes(direction)) throw new ApiError(400, 'INVALID_DIRECTION', 'direction must be down, up, top, or bottom.');
      const expression = direction === 'top'
        ? 'window.scrollTo(0, 0)'
        : direction === 'bottom'
          ? 'window.scrollTo(0, document.documentElement.scrollHeight)'
          : `window.scrollBy(${x}, ${direction === 'up' ? -Math.abs(y) : Math.abs(y)})`;
      await sendCDP('Runtime.evaluate', { expression }, sessionId);
      return jsonResponse(200, { ok: true, direction, x, y });
    }
    throw new ApiError(404, 'NOT_FOUND', 'Endpoint was not found.');
  } finally {
    release();
  }
}

async function processRequest(req) {
  validateHostAndOrigin(req);
  const parsed = new URL(req.url, `http://127.0.0.1:${PORT}`);
  const rawBody = (req.method === 'POST' || req.method === 'DELETE') ? await readBody(req) : '';
  if (!mutationRequest(req, parsed.pathname)) {
    try { return await handleRoute(req, parsed, rawBody); }
    catch (error) { return errorResponse(error, { mutation: false }); }
  }
  const contentType = String(req.headers['content-type'] || '').toLowerCase();
  if (!contentType.startsWith('application/json')) {
    return errorResponse(new ApiError(415, 'JSON_REQUIRED', 'Mutations require Content-Type: application/json.'));
  }
  let cache = startupIdempotency;
  if (!(parsed.pathname === '/v2/tasks' && req.method === 'POST')) {
    const expected = /^\/v2\/tasks\/([^/]+)/.exec(parsed.pathname)?.[1];
    try {
      const task = authenticate(req, expected ? decodeURIComponent(expected) : null);
      cache = task.idempotency;
    } catch (error) {
      return errorResponse(error);
    }
  }
  let key;
  try { key = requireIdempotencyKey(req); }
  catch (error) { return errorResponse(error); }
  const fingerprint = digest(`${req.method}\n${parsed.pathname}${parsed.search}\n${rawBody}`);
  try {
    return await idempotent(cache, key, fingerprint, () => handleRoute(req, parsed, rawBody));
  } catch (error) {
    return errorResponse(error, { mutation: true });
  }
}

async function expireTask(task, reason) {
  if (isTerminal(task.state) || task.transitioning) return;
  await withTaskMutex(task, async () => {
    if (isTerminal(task.state) || task.transitioning) return;
    const now = Date.now();
    if (reason === 'active_idle_timeout' && (task.state !== 'active' || now - task.lastActivity < TASK_IDLE_TIMEOUT)) return;
    if (reason === 'handoff_timeout' && (task.state !== 'handoff' || now - task.stateSince < HANDOFF_TIMEOUT)) return;
    task.transitioning = 'expired';
    cancelTaskWaits(task, reason);
    await waitForTaskIdle(task);
    try {
      for (const targetId of [...task.tabs]) await detachAndReleaseTab(targetId);
      task.state = 'expired';
      task.stateSince = Date.now();
      task.terminalAt = Date.now();
      task.completion = { taskId: task.id, state: task.state, reason };
    } finally {
      task.transitioning = null;
    }
  });
}

function tryAcquireIdleTarget(task, targetId, now) {
  if (!task || task.state !== 'active' || task.transitioning || targetLocks.has(targetId)) return null;
  const owner = tabOwners.get(targetId);
  if (!owner || owner.taskId !== task.id || now - owner.lastAccessed < TAB_IDLE_TIMEOUT) return null;
  targetLocks.set(targetId, task.id);
  task.inFlight++;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    if (targetLocks.get(targetId) === task.id) targetLocks.delete(targetId);
    task.inFlight = Math.max(0, task.inFlight - 1);
    if (task.inFlight === 0) {
      for (const resolve of task.drainWaiters) resolve();
      task.drainWaiters.clear();
    }
  };
}

async function cleanupState() {
  if (cleanupRunning) return;
  cleanupRunning = true;
  try {
    const now = Date.now();
    for (const task of tasks.values()) {
      if (task.state === 'active' && now - task.lastActivity >= TASK_IDLE_TIMEOUT) await expireTask(task, 'active_idle_timeout');
      else if (task.state === 'handoff' && now - task.stateSince >= HANDOFF_TIMEOUT) await expireTask(task, 'handoff_timeout');
    }
    for (const [key, record] of startupIdempotency) {
      const task = record.taskId ? tasks.get(record.taskId) : null;
      if (task && !isTerminal(task.state)) continue;
      const retainedSince = task?.terminalAt || record.createdAt;
      if (now - retainedSince >= TERMINAL_RETENTION) startupIdempotency.delete(key);
    }
    for (const [targetId, owner] of [...tabOwners]) {
      const task = tasks.get(owner.taskId);
      const release = tryAcquireIdleTarget(task, targetId, now);
      if (!release) continue;
      try {
        await closeOwnedTarget(targetId, { taskId: task.id });
      } catch {}
      finally { release(); }
    }
    for (const [taskId, task] of [...tasks]) {
      if (!isTerminal(task.state) || !task.terminalAt || now - task.terminalAt < TERMINAL_RETENTION) continue;
      tasks.delete(taskId);
      tokenTasks.delete(task.tokenDigest);
    }
    for (const [targetId, policy] of terminalOpeners) {
      if (policy.expiresAt <= now) terminalOpeners.delete(targetId);
    }
    for (const [id, late] of lateCommandHandlers) {
      if (late.expiresAt <= now) lateCommandHandlers.delete(id);
    }
  } finally {
    cleanupRunning = false;
  }
}

const server = http.createServer(async (req, res) => {
  let response;
  try { response = await processRequest(req); }
  catch (error) { response = errorResponse(error); }
  writeResponse(res, response);
});

function getExistingProxyJson(port, route, timeoutMs = 200) {
  return new Promise((resolve) => {
    const request = http.get(`http://127.0.0.1:${port}${route}`, (response) => {
      let data = '';
      response.on('data', (chunk) => { data += chunk; });
      response.on('end', () => {
        try { resolve(JSON.parse(data)); } catch { resolve(null); }
      });
    });
    request.setTimeout(timeoutMs, () => { request.destroy(); resolve(null); });
    request.on('error', () => resolve(null));
  });
}

function isWebAccessProxy(health) {
  return health?.status === 'ok' && health?.service === 'web-access-cdp-proxy';
}

function existingBrowserId(health) {
  return health?.browser?.id || null;
}

function existingProxyMatchesBrowser(health) {
  const runningId = existingBrowserId(health);
  const requestedId = health?.requestedBrowser || null;
  if (!runningId || !requestedId) return false;
  if (runningId !== CONFIGURED_BROWSER || requestedId !== CONFIGURED_BROWSER) return false;
  if (health.profileMode !== PROFILE_MODE) return false;
  if (PROFILE_MODE === 'managed' && health.managedInstanceId !== MANAGED_INSTANCE_ID) return false;
  return true;
}

function existingProxyIsCompatible(health, capabilities, expectedCdpPort) {
  return isWebAccessProxy(health)
    && health.protocolVersion === PROTOCOL_VERSION
    && health.brokerVersion === REPORTED_BROKER_VERSION
    && health.profileMode === PROFILE_MODE
    && health.proxyPort === PORT
    && health.connected === true
    && health.chromePort === expectedCdpPort
    && Number.isInteger(health.pid)
    && health.pid > 0
    && existingProxyMatchesBrowser(health)
    && capabilities?.protocolVersion === PROTOCOL_VERSION
    && capabilities?.brokerVersion === REPORTED_BROKER_VERSION
    && capabilities?.profileMode === PROFILE_MODE
    && capabilities?.taskIsolation === true
    && capabilities?.userTabsVisible === false
    && Number.isInteger(capabilities?.maxActiveTasks)
    && capabilities.maxActiveTasks > 0;
}

async function waitForCompatibleProxy() {
  const selected = await selectBrowser(CONFIGURED_BROWSER, { edgeDevToolsPath: DEVTOOLS_PATH });
  const expectedCdpPort = selected.kind === 'ok' ? selected.browser.port : null;
  const deadline = Date.now() + 10_000;
  let lastHealth = null;
  while (Date.now() < deadline) {
    const health = await getExistingProxyJson(PORT, '/health');
    if (health) lastHealth = health;
    if (health && isWebAccessProxy(health)) {
      if (health.protocolVersion !== PROTOCOL_VERSION) return { compatible: false, reason: 'protocol_mismatch', health };
      if (health.proxyPort !== PORT) return { compatible: false, reason: 'proxy_port_mismatch', health };
      if (!existingProxyMatchesBrowser(health)) return { compatible: false, reason: 'browser_proxy_mismatch', health };
      if (expectedCdpPort !== null && health.connected && health.chromePort !== expectedCdpPort) {
        return { compatible: false, reason: 'cdp_port_mismatch', health };
      }
      if (health.connected && expectedCdpPort !== null) {
        const capabilities = await getExistingProxyJson(PORT, '/capabilities');
        if (existingProxyIsCompatible(health, capabilities, expectedCdpPort)) {
          return { compatible: true, health, capabilities };
        }
        if (capabilities) return { compatible: false, reason: 'capabilities_mismatch', health };
      }
    }
    await delay(250);
  }
  return { compatible: false, reason: lastHealth ? 'proxy_start_race_timeout' : 'port_conflict_unverified', health: lastHealth };
}

async function main() {
  let cleanupTimer = null;
  server.once('error', async (error) => {
    if (error.code === 'EADDRINUSE') {
      const result = await waitForCompatibleProxy();
      if (result.compatible) {
        console.log(`[CDP Proxy] Compatible protocol v2 proxy already runs on port ${PORT}.`);
        process.exit(0);
      }
      console.error(`[CDP Proxy] ${result.reason} on port ${PORT}; existing listener was preserved.`);
      process.exit(result.reason === 'protocol_mismatch' ? 2 : 1);
    }
    console.error(`[CDP Proxy] HTTP listen failed: ${error.code || error.message}`);
    process.exit(1);
  });
  server.listen(PORT, '127.0.0.1', () => {
    console.log(`[CDP Proxy] Protocol v2 listening on http://127.0.0.1:${PORT}`);
    cleanupTimer = setInterval(() => cleanupState().catch((error) => console.error('[CDP Proxy] Cleanup failed:', error.message)), CLEANUP_INTERVAL);
    cleanupTimer.unref();
    connect().catch((error) => console.error('[CDP Proxy] Initial browser connection failed:', error.message));
  });
  const shutdown = async (signal) => {
    if (shutdownStarted) return;
    shutdownStarted = true;
    if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
    console.log(`[CDP Proxy] ${signal}; releasing proxy state without closing browser tabs.`);
    if (cleanupTimer) clearInterval(cleanupTimer);
    clearLogicalOwnership();
    try { ws?.close(); } catch {}
    server.close(() => process.exit(0));
    setTimeout(() => process.exit(0), 1000).unref();
  };
  process.on('SIGINT', () => void shutdown('SIGINT'));
  process.on('SIGTERM', () => void shutdown('SIGTERM'));
}

process.on('uncaughtException', (error) => {
  console.error('[CDP Proxy] Uncaught exception:', error.message);
  process.exit(1);
});
process.on('unhandledRejection', (error) => {
  console.error('[CDP Proxy] Unhandled rejection:', error?.message || error);
  process.exit(1);
});

await main();
