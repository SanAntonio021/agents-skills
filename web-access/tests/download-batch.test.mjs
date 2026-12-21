import test from 'node:test';
import assert from 'node:assert/strict';
import { listDownloadTree, requestDownload, downloadReport } from '../scripts/download-batch.mjs';

const file = { id: '10', kind: 'file', name: 'a + b.bin', size: 3 };
const folder = { id: '11', kind: 'directory', name: 'folder' };
const secret = 'https://test.invalid/blob?sign=HIDDEN&access_token=PRIVATE#more';

test('enumerate only direct children, preserve empty folders, names and large string ids', async () => {
  const calls = [];
  const manifest = await listDownloadTree('root', async (id, cursor) => {
    calls.push([id, cursor]);
    if (id === 'root') return cursor ?
      { id, items: [{ ...file, url: secret }], next: null } :
      { id, items: [folder], next: 'page2' };
    if (id === '11') return { id, items: [{ ...file, id: '9007199254740993' },
      { ...folder, id: '12', name: 'empty' }], next: null };
    return { id, items: [], next: null };
  });
  assert.deepEqual(calls, [['root', null], ['root', 'page2'], ['11', null], ['12', null]]);
  assert.deepEqual(manifest, {
    directories: ['folder', 'folder/empty'], bytes: 6,
    files: [{ id: '10', path: file.name, bytes: 3 },
      { id: '9007199254740993', path: 'folder/' + file.name, bytes: 3 }]
  });
});

test('fail closed on wrong parent, collisions, cycles, links, invalid bytes and ambiguous pagination', async () => {
  const read = (items, next = null, id = 'root') => async () => ({ id, items, next });
  for (const page of [
    read([file], null, 'other'), read([file, { ...file, id: '12', name: 'A + B.bin' }]),
    read([{ ...folder, id: 'root' }]), read([{ ...file, size: -1 }]), read([null]),
    read([{ ...file, kind: 'link' }]), read([{ ...file, sha256: secret }]),
    read([], 'more'), async () => ({ id: 'root', items: [] }),
    async (id, cursor) => ({ id, items: [cursor ? folder : file], next: 'same' }),
    ...['..', 'a/b', 'a\\b', 'con.txt', 'x:', 'end.'].map(name => read([{ ...file, name }]))
  ]) await assert.rejects(listDownloadTree('root', page), { message: 'invalid_listing' });
  await assert.rejects(listDownloadTree('root', async () => { throw Error(secret); }), { message: 'listing_failed' });
});

test('drop raw URLs, secrets in arbitrary fields and exceptions before returning diagnostics', async () => {
  assert.deepEqual(downloadReport({ state: secret, status: secret, bytes: -2 }), { state: 'unknown' });
  let calls = 0;
  const status = await requestDownload(file.id, async id => {
    calls++;
    return { state: 'pending', status: 200, bytes: 3, id, url: secret, headers: { authorization: secret },
      message: encodeURIComponent(secret), token: secret };
  });
  assert.equal(calls, 1);
  assert.deepEqual(status, { state: 'pending', status: 200, bytes: 3 });
  assert.deepEqual(await requestDownload(file.id, async () => {
    throw Object.assign(Error(secret), { status: 403 });
  }), { state: 'error', status: 403 });
});
