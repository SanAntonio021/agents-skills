#!/usr/bin/env node
// find-url - 从本地 Chromium 系浏览器（Chrome / Edge）书签/历史中检索 URL
// 用于定位公网搜索覆盖不到的目标（组织内部系统、SSO 后台、内网域名等）。
// 历史检索优先使用 Node 内置 node:sqlite，不可用时自动回退到 sqlite3 命令或 Python sqlite3。
//
// 用法：
//   node find-url.mjs [关键词...] [--only bookmarks|history] [--browser chrome|edge] [--limit N] [--since 1d|7h|YYYY-MM-DD] [--sort recent|visits]
//
//   <关键词>             空格分词、多词 AND，匹配 title + url；可省略
//   --only <source>      限定数据源（bookmarks / history），默认两者都查
//   --browser <id>       限定浏览器（chrome / edge），默认遍历所有已安装的
//   --limit N            条数上限，默认 20；0 = 不限
//   --since <window>     时间窗（仅作用于历史）。1d / 7h / 30m 或 YYYY-MM-DD
//   --sort recent|visits 历史排序：按最近访问 / 按访问次数，默认 recent
//
// 示例：
//   node find-url.mjs 财务小智
//   node find-url.mjs agent skills
//   node find-url.mjs github --since 7d --only history
//   node find-url.mjs --since 7d --only history --sort visits   # 最近一周高频网站
//   node find-url.mjs --since 2d --only history --limit 0
//   node find-url.mjs github --browser edge                     # 只查 Edge

import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

export const NO_SQLITE_BACKEND_MESSAGE =
  '未找到可用的 SQLite 读取后端（已依次检查 Node 内置 node:sqlite、sqlite3 命令与 Python sqlite3）。建议升级 Node.js 到 22.13+，或在 Windows 安装 sqlite3（如 `winget install sqlite.sqlite`）后加入 PATH。';

const PYTHON_SQLITE_QUERY_SCRIPT = [
  'import json, sqlite3, sys',
  'payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))',
  'conn = sqlite3.connect(payload["db"])',
  'try:',
  '    rows = conn.execute(payload["sql"], payload["params"]).fetchall()',
  '    out = [{"title": r[0], "url": r[1], "visit": r[2], "visit_count": r[3]} for r in rows]',
  '    sys.stdout.write(json.dumps(out, ensure_ascii=True))',
  'finally:',
  '    conn.close()',
].join('\n');

// --- 参数解析 -----------------------------------------------------------
export function parseArgs(argv) {
  const a = { keywords: [], only: null, browser: null, limit: 20, since: null, sort: 'recent' };
  for (let i = 0; i < argv.length; i++) {
    const v = argv[i];
    if (v === '--only')         a.only    = argv[++i];
    else if (v === '--browser') a.browser = argv[++i];
    else if (v === '--limit')   a.limit   = parseInt(argv[++i], 10);
    else if (v === '--since')   a.since   = parseSince(argv[++i]);
    else if (v === '--sort')    a.sort    = argv[++i];
    else if (v === '-h' || v === '--help') { printUsage(); process.exit(0); }
    else if (v.startsWith('--')) die(`未知参数: ${v}`);
    else a.keywords.push(v);
  }
  if (a.only && !['bookmarks', 'history'].includes(a.only)) die(`--only 仅支持 bookmarks|history`);
  if (!['recent', 'visits'].includes(a.sort)) die(`--sort 仅支持 recent|visits`);
  if (Number.isNaN(a.limit) || a.limit < 0) die('--limit 需为非负整数');
  return a;
}

export function parseSince(s) {
  if (!s) die('--since 需要值');
  const m = s.match(/^(\d+)([dhm])$/);
  if (m) {
    const n = parseInt(m[1], 10);
    const ms = { d: 86400000, h: 3600000, m: 60000 }[m[2]];
    return new Date(Date.now() - n * ms);
  }
  const d = new Date(s);
  if (Number.isNaN(d.getTime())) die(`无效 --since 值: ${s}（用 1d / 7h / 30m / YYYY-MM-DD）`);
  return d;
}

function die(msg) { console.error(msg); process.exit(1); }

function printUsage() {
  const lines = fs.readFileSync(new URL(import.meta.url), 'utf-8').split(/\r?\n/).slice(1);
  const header = [];
  for (const line of lines) {
    if (!line.startsWith('//')) break;
    header.push(line.replace(/^\/\/ ?/, ''));
  }
  console.error(header.join('\n'));
}

function canonicalInvocationPath(value) {
  const resolved = path.resolve(value);
  try {
    return fs.realpathSync.native(resolved);
  } catch {
    return resolved;
  }
}

export function invokedAsMain(importMetaUrl, argvPath) {
  if (!argvPath) return false;
  const modulePath = canonicalInvocationPath(fileURLToPath(importMetaUrl));
  const invokedPath = canonicalInvocationPath(argvPath);
  if (os.platform() === 'win32') {
    return modulePath.toLowerCase() === invokedPath.toLowerCase();
  }
  return modulePath === invokedPath;
}

// --- 浏览器用户数据目录（跨平台 + 多浏览器） -----------------------------
// 加新浏览器：只改这里
export function knownBrowserDataDirs() {
  const home = os.homedir();
  const localAppData = process.env.LOCALAPPDATA || '';
  switch (os.platform()) {
    case 'darwin':
      return [
        { id: 'chrome', label: 'Chrome', dir: path.join(home, 'Library/Application Support/Google/Chrome') },
        { id: 'edge',   label: 'Edge',   dir: path.join(home, 'Library/Application Support/Microsoft Edge') },
      ];
    case 'linux':
      return [
        { id: 'chrome', label: 'Chrome', dir: path.join(home, '.config/google-chrome') },
        { id: 'edge',   label: 'Edge',   dir: path.join(home, '.config/microsoft-edge') },
      ];
    case 'win32':
      return [
        { id: 'chrome', label: 'Chrome', dir: path.join(localAppData, 'Google/Chrome/User Data') },
        { id: 'edge',   label: 'Edge',   dir: path.join(localAppData, 'Microsoft/Edge/User Data') },
      ];
    default:
      return [];
  }
}

// --- Profile 枚举 -------------------------------------------------------
export function listProfiles(dataDir) {
  try {
    const state = JSON.parse(fs.readFileSync(path.join(dataDir, 'Local State'), 'utf-8'));
    const info = state?.profile?.info_cache || {};
    const list = Object.keys(info).map(dir => ({ dir, name: info[dir].name || dir }));
    if (list.length) return list;
  } catch { /* 回退 */ }
  return [{ dir: 'Default', name: 'Default' }];
}

// --- 书签检索 -----------------------------------------------------------
export function searchBookmarks(profileDir, profileName, browserLabel, keywords) {
  const file = path.join(profileDir, 'Bookmarks');
  if (!fs.existsSync(file)) return [];
  let data;
  try { data = JSON.parse(fs.readFileSync(file, 'utf-8')); } catch { return []; }
  if (!keywords.length) return [];  // 书签无时间维度，无关键词不返回

  const needles = keywords.map(k => k.toLowerCase());
  const out = [];
  function walk(node, trail) {
    if (!node) return;
    if (node.type === 'url') {
      const hay = `${node.name || ''} ${node.url || ''}`.toLowerCase();
      if (needles.every(n => hay.includes(n))) {
        out.push({ browser: browserLabel, profile: profileName, name: node.name || '', url: node.url || '', folder: trail.join(' / ') });
      }
    }
    if (Array.isArray(node.children)) {
      const sub = node.name ? [...trail, node.name] : trail;
      for (const c of node.children) walk(c, sub);
    }
  }
  for (const root of Object.values(data.roots || {})) walk(root, []);
  return out;
}

// --- SQLite 后端探测与查询（node:sqlite → sqlite3 CLI → Python sqlite3） ---
const WEBKIT_EPOCH_DIFF_US = 11644473600000000n;  // 1601→1970 微秒差
let cachedNodeSqlite;
let cachedDefaultBackend;

export async function loadNodeSqlite() {
  if (cachedNodeSqlite !== undefined) return cachedNodeSqlite;
  const origEmit = process.emitWarning;
  process.emitWarning = (warning, ...args) => {
    const msg = typeof warning === 'string' ? warning : warning?.message || '';
    const type = typeof args[0] === 'string'
      ? args[0]
      : (warning?.name || args[0]?.type || '');
    if (type === 'ExperimentalWarning' && msg.includes('SQLite')) return;
    return origEmit.call(process, warning, ...args);
  };
  try {
    const mod = await import('node:sqlite');
    cachedNodeSqlite = typeof mod?.DatabaseSync === 'function' ? mod : null;
  } catch {
    cachedNodeSqlite = null;
  } finally {
    process.emitWarning = origEmit;
  }
  return cachedNodeSqlite;
}

export function detectSqliteCli(runner = execFileSync) {
  try {
    runner('sqlite3', ['-version'], {
      encoding: 'utf-8',
      stdio: ['ignore', 'pipe', 'pipe'],
      timeout: 5000,
      windowsHide: true,
    });
    return { type: 'sqlite3-cli', command: 'sqlite3' };
  } catch {
    return null;
  }
}

export function detectPythonSqlite({ platform = os.platform(), runner = execFileSync } = {}) {
  const candidates = platform === 'win32'
    ? [['python', []], ['py', ['-3']], ['python3', []]]
    : [['python3', []], ['python', []]];
  for (const [command, baseArgs] of candidates) {
    try {
      const out = runner(command, [...baseArgs, '-B', '-c', 'import sqlite3; print("ok")'], {
        encoding: 'utf-8',
        stdio: ['ignore', 'pipe', 'pipe'],
        timeout: 5000,
        windowsHide: true,
        env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' },
      });
      if (String(out || '').trim() === 'ok') {
        return { type: 'python-sqlite3', command, baseArgs };
      }
    } catch {
      // 尝试下一个候选项
    }
  }
  return null;
}

export async function resolveSqliteBackend(options = {}) {
  const useDefaultCache = Object.keys(options).length === 0;
  if (useDefaultCache && cachedDefaultBackend !== undefined) return cachedDefaultBackend;

  const {
    loadNodeSqliteFn = loadNodeSqlite,
    detectSqliteCliFn = detectSqliteCli,
    detectPythonSqliteFn = detectPythonSqlite,
  } = options;

  let backend = null;
  const nodeSqlite = await loadNodeSqliteFn();
  if (nodeSqlite?.DatabaseSync) {
    backend = { type: 'node:sqlite', module: nodeSqlite };
  } else {
    backend = detectSqliteCliFn() || detectPythonSqliteFn() || null;
  }

  if (useDefaultCache) cachedDefaultBackend = backend;
  return backend;
}

export function buildHistoryQuery({ keywords = [], since = null, limit = 20, sort = 'recent' } = {}) {
  const conds = ['last_visit_time > 0'];
  const inlineConds = ['last_visit_time > 0'];
  const params = [];
  for (const kw of keywords) {
    const needle = String(kw).toLowerCase();
    conds.push(`INSTR(LOWER(COALESCE(title, '') || ' ' || COALESCE(url, '')), ?) > 0`);
    params.push(needle);
    const esc = needle.replace(/\0/g, '').replace(/'/g, "''");
    inlineConds.push(`INSTR(LOWER(COALESCE(title, '') || ' ' || COALESCE(url, '')), '${esc}') > 0`);
  }
  if (since) {
    const webkitUs = BigInt(since.getTime()) * 1000n + WEBKIT_EPOCH_DIFF_US;
    conds.push(`last_visit_time >= ${webkitUs}`);
    inlineConds.push(`last_visit_time >= ${webkitUs}`);
  }
  const limitClause = limit === 0 ? -1 : limit;
  const orderBy = sort === 'visits'
    ? 'visit_count DESC, last_visit_time DESC'
    : 'last_visit_time DESC';
  const sql = `SELECT COALESCE(title, '') AS title, COALESCE(url, '') AS url,
      datetime((last_visit_time - 11644473600000000)/1000000, 'unixepoch', 'localtime') AS visit,
      visit_count
      FROM urls WHERE ${conds.join(' AND ')}
      ORDER BY ${orderBy} LIMIT ${limitClause};`;
  const inlineSql = `SELECT REPLACE(REPLACE(REPLACE(COALESCE(title, ''), char(9), ' '), char(13), ' '), char(10), ' '),
      REPLACE(REPLACE(REPLACE(COALESCE(url, ''), char(9), ' '), char(13), ' '), char(10), ' '),
      datetime((last_visit_time - 11644473600000000)/1000000, 'unixepoch', 'localtime') AS visit,
      visit_count
      FROM urls WHERE ${inlineConds.join(' AND ')}
      ORDER BY ${orderBy} LIMIT ${limitClause};`;
  return { sql, inlineSql, params };
}

export async function queryWithNodeSqlite(dbPath, query, sqliteMod = null) {
  const mod = sqliteMod || await loadNodeSqlite();
  if (!mod?.DatabaseSync) {
    throw Object.assign(new Error('node:sqlite 不可用'), { code: 'NO_SQLITE_BACKEND' });
  }
  const hasWal = fs.existsSync(`${dbPath}-wal`);
  const db = hasWal ? new mod.DatabaseSync(dbPath) : new mod.DatabaseSync(dbPath, { readOnly: true });
  try {
    return db.prepare(query.sql).all(...query.params);
  } finally {
    try { db.close(); } catch {}
  }
}

export function queryWithSqliteCli(dbPath, query, { command = 'sqlite3', runner = execFileSync } = {}) {
  const raw = runner(command, ['-separator', '\t', dbPath, query.inlineSql], {
    encoding: 'utf-8',
    maxBuffer: 50 * 1024 * 1024,
    stdio: ['ignore', 'pipe', 'pipe'],
    windowsHide: true,
  });
  return String(raw || '')
    .replace(/\r\n/g, '\n')
    .trim()
    .split('\n')
    .filter(Boolean)
    .map(line => {
      const [title = '', url = '', visit = '', visit_count = '0'] = line.split('\t');
      return { title, url, visit, visit_count: Number.parseInt(visit_count, 10) || 0 };
    });
}

export function queryWithPythonSqlite(dbPath, query, { command, baseArgs = [], runner = execFileSync }) {
  const payload = JSON.stringify({ db: dbPath, sql: query.sql, params: query.params });
  const raw = runner(command, [...baseArgs, '-B', '-c', PYTHON_SQLITE_QUERY_SCRIPT], {
    input: Buffer.from(payload, 'utf8'),
    encoding: 'utf-8',
    maxBuffer: 50 * 1024 * 1024,
    stdio: ['pipe', 'pipe', 'pipe'],
    windowsHide: true,
    env: {
      ...process.env,
      PYTHONDONTWRITEBYTECODE: '1',
      PYTHONUTF8: '1',
      PYTHONIOENCODING: 'utf-8',
    },
  });
  const parsed = JSON.parse(String(raw || '[]'));
  return Array.isArray(parsed) ? parsed : [];
}

function copyHistoryToTemp(src, tempDir = os.tmpdir()) {
  const tmp = path.join(
    tempDir,
    `browser-history-${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}.sqlite`,
  );
  fs.copyFileSync(src, tmp);
  for (const suffix of ['-wal', '-shm']) {
    const sidecar = src + suffix;
    if (fs.existsSync(sidecar)) {
      try { fs.copyFileSync(sidecar, tmp + suffix); } catch {}
    }
  }
  return tmp;
}

function cleanupTempHistory(tmp) {
  for (const suffix of ['', '-wal', '-shm', '-journal']) {
    try { fs.unlinkSync(tmp + suffix); } catch {}
  }
}

// --- 历史检索（SQLite 运行时锁定，需 copy 到 tmp） ------------------------
export async function searchHistory(
  profileDir,
  profileName,
  browserLabel,
  keywords,
  since,
  limit,
  sort,
  options = {},
) {
  const src = path.join(profileDir, 'History');
  if (!fs.existsSync(src)) return [];

  const backend = options.backend !== undefined ? options.backend : await resolveSqliteBackend();
  if (!backend) {
    throw Object.assign(new Error(NO_SQLITE_BACKEND_MESSAGE), { code: 'NO_SQLITE_BACKEND' });
  }

  let tmp = null;
  try {
    tmp = copyHistoryToTemp(src, options.tempDir || os.tmpdir());
    const query = buildHistoryQuery({ keywords, since, limit, sort });
    let rows;
    if (backend.type === 'node:sqlite') {
      rows = await queryWithNodeSqlite(tmp, query, backend.module);
    } else if (backend.type === 'sqlite3-cli') {
      rows = queryWithSqliteCli(tmp, query, { command: backend.command, runner: options.runner || execFileSync });
    } else if (backend.type === 'python-sqlite3') {
      rows = queryWithPythonSqlite(tmp, query, {
        command: backend.command,
        baseArgs: backend.baseArgs,
        runner: options.runner || execFileSync,
      });
    } else {
      throw Object.assign(new Error(NO_SQLITE_BACKEND_MESSAGE), { code: 'NO_SQLITE_BACKEND' });
    }
    return rows.map(row => ({
      browser: browserLabel,
      profile: profileName,
      title: row.title ?? '',
      url: row.url ?? '',
      visit: row.visit ?? '',
      visit_count: Number.parseInt(row.visit_count, 10) || 0,
    }));
  } catch (e) {
    if (e?.code === 'NO_SQLITE_BACKEND') throw e;
    return [];
  } finally {
    if (tmp) cleanupTempHistory(tmp);
  }
}

// --- 输出格式化 ---------------------------------------------------------
// 用 `|` 作字段分隔符；字段内含 `|` 的替换成 `│`（全宽竖线）避免歧义
const clean = s => String(s ?? '').replace(/[\r\n\t]+/g, ' ').replaceAll('|', '│').trim();

function originTag(item, showBrowser, showProfile) {
  if (showBrowser && showProfile) return '@' + clean(item.browser) + '-' + clean(item.profile);
  if (showBrowser) return '@' + clean(item.browser);
  if (showProfile) return '@' + clean(item.profile);
  return null;
}

function printBookmarks(items, showBrowser, showProfile) {
  console.log(`[书签] ${items.length} 条`);
  for (const b of items) {
    const segs = [clean(b.name) || '(无标题)', clean(b.url)];
    if (b.folder) segs.push(clean(b.folder));
    const tag = originTag(b, showBrowser, showProfile);
    if (tag) segs.push(tag);
    console.log('  ' + segs.join(' | '));
  }
}

function printHistory(items, showBrowser, showProfile, sortLabel) {
  console.log(`[历史] ${items.length} 条（${sortLabel}）`);
  for (const h of items) {
    const segs = [clean(h.title) || '(无标题)', clean(h.url), h.visit];
    if (h.visit_count > 1) segs.push(`visits=${h.visit_count}`);
    const tag = originTag(h, showBrowser, showProfile);
    if (tag) segs.push(tag);
    console.log('  ' + segs.join(' | '));
  }
}

// --- main ---------------------------------------------------------------
async function main(argv = process.argv.slice(2)) {
  const args = parseArgs(argv);

  let browsers = knownBrowserDataDirs().filter(b => fs.existsSync(b.dir));
  if (args.browser) {
    const filtered = browsers.filter(b => b.id === args.browser);
    if (!filtered.length) {
      const available = browsers.map(b => b.id).join('、') || '无';
      die(`未找到浏览器 ${args.browser} 的用户数据目录（已检测到：${available}）`);
    }
    browsers = filtered;
  }
  if (!browsers.length) die('未找到任何浏览器（Chrome / Edge）的用户数据目录');

  const doBookmarks = args.only !== 'history';
  const doHistory   = args.only !== 'bookmarks';

  const bookmarks = [];
  const history = [];
  for (const browser of browsers) {
    const profiles = listProfiles(browser.dir);
    for (const p of profiles) {
      const pDir = path.join(browser.dir, p.dir);
      if (!fs.existsSync(pDir)) continue;
      if (doBookmarks) bookmarks.push(...searchBookmarks(pDir, p.name, browser.label, args.keywords));
      if (doHistory) {
        try {
          const rows = await searchHistory(
            pDir,
            p.name,
            browser.label,
            args.keywords,
            args.since,
            args.limit === 0 ? 0 : args.limit * 2,
            args.sort,
          );
          history.push(...rows);
        } catch (e) {
          if (e?.code === 'NO_SQLITE_BACKEND') die(e.message);
          throw e;
        }
      }
    }
  }

  // 历史跨 profile/浏览器 合并后按指定 sort 重排 + 切顶
  if (args.sort === 'visits') {
    history.sort((a, b) => (b.visit_count || 0) - (a.visit_count || 0) || (b.visit || '').localeCompare(a.visit || ''));
  } else {
    history.sort((a, b) => (b.visit || '').localeCompare(a.visit || ''));
  }
  const bookmarksOut = args.limit === 0 ? bookmarks : bookmarks.slice(0, args.limit);
  const historyOut   = args.limit === 0 ? history   : history.slice(0, args.limit);

  // 仅当结果真的横跨多个 browser/profile 时才输出 @ 标注（避免单源场景噪音）
  const seenBrowsers = new Set([...bookmarksOut, ...historyOut].map(x => x.browser));
  const seenProfiles = new Set([...bookmarksOut, ...historyOut].map(x => x.profile));
  const showBrowser = seenBrowsers.size > 1;
  const showProfile = seenProfiles.size > 1;

  const sortLabel = args.sort === 'visits' ? '按访问次数' : '按最近访问';
  if (doBookmarks) printBookmarks(bookmarksOut, showBrowser, showProfile);
  if (doBookmarks && doHistory) console.log();
  if (doHistory)   printHistory(historyOut, showBrowser, showProfile, sortLabel);

  if (!args.keywords.length && doBookmarks && !doHistory) {
    console.error('\n提示：书签无时间维度，无关键词查询无意义。加关键词或切换 --only history。');
  }
}

if (invokedAsMain(import.meta.url, process.argv[1])) {
  main().catch(err => die(err?.message || String(err)));
}
