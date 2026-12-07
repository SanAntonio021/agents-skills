import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {
  NO_SQLITE_BACKEND_MESSAGE,
  buildHistoryQuery,
  detectPythonSqlite,
  loadNodeSqlite,
  queryWithNodeSqlite,
  queryWithPythonSqlite,
  queryWithSqliteCli,
  resolveSqliteBackend,
  searchBookmarks,
  searchHistory,
} from '../scripts/find-url.mjs';

const WEBKIT_EPOCH_DIFF_US = 11644473600000000n;

function toWebkitUs(isoString) {
  return BigInt(new Date(isoString).getTime()) * 1000n + WEBKIT_EPOCH_DIFF_US;
}

async function createSampleProfile(t) {
  const sqlite = await loadNodeSqlite();
  assert.ok(sqlite?.DatabaseSync, 'tests expect Node.js 22.13+ built-in node:sqlite');

  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'web-access-find-url-'));
  const profileDir = path.join(root, 'Default');
  const tempDir = path.join(root, 'tmp');
  fs.mkdirSync(profileDir, { recursive: true });
  fs.mkdirSync(tempDir, { recursive: true });
  t.after(() => {
    fs.rmSync(root, { recursive: true, force: true });
  });

  const historyPath = path.join(profileDir, 'History');
  const db = new sqlite.DatabaseSync(historyPath);
  try {
    db.exec(`
      CREATE TABLE urls (
        id INTEGER PRIMARY KEY,
        url LONGVARCHAR,
        title LONGVARCHAR,
        visit_count INTEGER DEFAULT 0,
        last_visit_time INTEGER DEFAULT 0
      );
    `);
    const insert = db.prepare(
      'INSERT INTO urls (url, title, visit_count, last_visit_time) VALUES (?, ?, ?, ?)',
    );
    insert.run('https://mail.example.test/inbox', '校园邮箱\t收件箱', 12, toWebkitUs('2026-12-06T10:00:00Z'));
    insert.run('https://portal.example.test/my_site?q=a%20b', '内部系统_测试页', 3, toWebkitUs('2026-12-07T02:00:00Z'));
    insert.run('https://archive.example.test/old', '历史归档', 40, toWebkitUs('2026-11-01T00:00:00Z'));
    insert.run('https://never.example.test/zero', '未访问条目', 0, 0);
  } finally {
    db.close();
  }

  fs.writeFileSync(
    path.join(profileDir, 'Bookmarks'),
    JSON.stringify({
      roots: {
        bookmark_bar: {
          name: 'Bookmarks bar',
          children: [
            { type: 'url', name: '内部邮件入口', url: 'https://mail.example.test/inbox' },
            {
              type: 'folder',
              name: '科研',
              children: [
                { type: 'url', name: '会议主页', url: 'https://conf.example.test/2026' },
              ],
            },
          ],
        },
      },
    }),
    'utf-8',
  );

  return { root, profileDir, tempDir, historyPath, sqlite };
}

test('searchHistory queries via built-in node:sqlite with literal substring matching, filters, and zero temp leftovers', async (t) => {
  const { profileDir, tempDir, sqlite } = await createSampleProfile(t);

  const byKeyword = await searchHistory(
    profileDir,
    'Default',
    'Edge',
    ['邮箱', 'mail.example'],
    null,
    10,
    'recent',
    { backend: { type: 'node:sqlite', module: sqlite }, tempDir },
  );
  assert.equal(byKeyword.length, 1);
  assert.equal(byKeyword[0].url, 'https://mail.example.test/inbox');
  assert.equal(byKeyword[0].visit_count, 12);

  // Underscore and percent are matched literally rather than as SQL LIKE wildcards.
  const literalWildcard = await searchHistory(
    profileDir,
    'Default',
    'Edge',
    ['my_site', '%20'],
    null,
    10,
    'recent',
    { backend: { type: 'node:sqlite', module: sqlite }, tempDir },
  );
  assert.equal(literalWildcard.length, 1);
  assert.equal(literalWildcard[0].url, 'https://portal.example.test/my_site?q=a%20b');

  const sinceFiltered = await searchHistory(
    profileDir,
    'Default',
    'Edge',
    [],
    new Date('2026-12-01T00:00:00Z'),
    0,
    'visits',
    { backend: { type: 'node:sqlite', module: sqlite }, tempDir },
  );
  assert.deepEqual(
    sinceFiltered.map(r => r.url),
    ['https://mail.example.test/inbox', 'https://portal.example.test/my_site?q=a%20b'],
  );

  assert.deepEqual(fs.readdirSync(tempDir), [], 'all temporary SQLite copies must be deleted');
});

test('resolveSqliteBackend falls back in order: node:sqlite -> sqlite3 CLI -> python sqlite3 -> null', async () => {
  const cliFallback = await resolveSqliteBackend({
    loadNodeSqliteFn: async () => null,
    detectSqliteCliFn: () => ({ type: 'sqlite3-cli', command: 'sqlite3' }),
    detectPythonSqliteFn: () => ({ type: 'python-sqlite3', command: 'python', baseArgs: [] }),
  });
  assert.equal(cliFallback?.type, 'sqlite3-cli');

  const pyFallback = await resolveSqliteBackend({
    loadNodeSqliteFn: async () => null,
    detectSqliteCliFn: () => null,
    detectPythonSqliteFn: () => ({ type: 'python-sqlite3', command: 'python', baseArgs: [] }),
  });
  assert.equal(pyFallback?.type, 'python-sqlite3');

  const none = await resolveSqliteBackend({
    loadNodeSqliteFn: async () => null,
    detectSqliteCliFn: () => null,
    detectPythonSqliteFn: () => null,
  });
  assert.equal(none, null);
});

test('searchHistory throws NO_SQLITE_BACKEND when every backend is unavailable', async (t) => {
  const { profileDir, tempDir } = await createSampleProfile(t);
  await assert.rejects(
    () => searchHistory(profileDir, 'Default', 'Edge', ['mail'], null, 5, 'recent', { backend: null, tempDir }),
    err => err?.code === 'NO_SQLITE_BACKEND' && err.message === NO_SQLITE_BACKEND_MESSAGE,
  );
  assert.deepEqual(fs.readdirSync(tempDir), []);
});

test('sqlite3 CLI parser and Python sqlite3 fallback match node:sqlite results', async (t) => {
  const { profileDir, tempDir, historyPath, sqlite } = await createSampleProfile(t);
  const query = buildHistoryQuery({ keywords: ['邮箱'], since: null, limit: 5, sort: 'recent' });

  const nodeRows = await queryWithNodeSqlite(historyPath, query, sqlite);
  assert.equal(nodeRows.length, 1);

  const cliRows = queryWithSqliteCli(historyPath, query, {
    runner: () => '校园邮箱 收件箱\thttps://mail.example.test/inbox\t2026-12-06 18:00:00\t12\r\n',
  });
  assert.equal(cliRows.length, 1);
  assert.equal(cliRows[0].url, 'https://mail.example.test/inbox');
  assert.equal(cliRows[0].visit_count, 12);

  const pyBackend = detectPythonSqlite();
  if (pyBackend) {
    const pyRows = await searchHistory(
      profileDir,
      'Default',
      'Edge',
      ['邮箱'],
      null,
      5,
      'recent',
      { backend: pyBackend, tempDir },
    );
    assert.equal(pyRows.length, 1);
    assert.equal(pyRows[0].url, nodeRows[0].url);
    assert.equal(pyRows[0].title, nodeRows[0].title);
    assert.equal(pyRows[0].visit_count, nodeRows[0].visit_count);
    assert.deepEqual(fs.readdirSync(tempDir), []);
  }
});

test('detectPythonSqlite skips Windows store stub non-ok output and picks working candidate', () => {
  const calls = [];
  const detected = detectPythonSqlite({
    platform: 'win32',
    runner: (cmd, args) => {
      calls.push([cmd, ...args.slice(0, 2)]);
      if (cmd === 'python') throw Object.assign(new Error('stub'), { status: 9009 });
      if (cmd === 'py') return 'ok\r\n';
      return '';
    },
  });
  assert.deepEqual(detected, { type: 'python-sqlite3', command: 'py', baseArgs: ['-3'] });
  assert.equal(calls[0][0], 'python');
  assert.equal(calls[1][0], 'py');
});

test('searchBookmarks continues to match keywords and folder trails', async (t) => {
  const { profileDir } = await createSampleProfile(t);
  const items = searchBookmarks(profileDir, 'Default', 'Edge', ['会议', '2026']);
  assert.equal(items.length, 1);
  assert.equal(items[0].folder, 'Bookmarks bar / 科研');
  assert.equal(items[0].url, 'https://conf.example.test/2026');
});
