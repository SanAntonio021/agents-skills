// Keep diagnostics separate from raw browser responses, including thrown errors.
// This function is self-contained so it can also run inside a task-owned page.
export function downloadReport(record) {
  const state = ['pending', 'receiving', 'complete', 'interrupted', 'blocked', 'error']
    .includes(record?.state) ? record.state : 'unknown';
  const result = { state };
  if (Number.isSafeInteger(record?.bytes) && record.bytes >= 0) result.bytes = record.bytes;
  if (Number.isInteger(record?.status) && record.status >= 100 && record.status <= 599)
    result.status = record.status;
  return result;
}

// Only wrap the current task's site action. Initiating it never proves delivery.
export async function requestDownload(id, start) {
  if (!validId(id)) return { state: 'error' };
  try { return downloadReport(await start(id)); }
  catch (error) { return downloadReport({ state: 'error', status: error?.status }); }
}

const validId = value => typeof value === 'string' && !!value.trim();
const invalid = () => { throw new Error('invalid_listing'); };

// readPage must be scoped to a single verified directory and report its actual id.
// Only return the fields needed for local verification. Never log this manifest.
export async function listDownloadTree(rootId, readPage) {
  if (!validId(rootId)) invalid();
  const queue = [{ id: rootId, path: '' }];
  const ids = new Set([rootId]);
  const paths = new Set();
  const files = [], directories = [];
  let bytes = 0;
  for (const dir of queue) {
    const seen = new Set();
    let cursor = null;
    do {
      let page;
      try { page = await readPage(dir.id, cursor); }
      catch { throw new Error('listing_failed'); }
      if (page?.id !== dir.id || !Array.isArray(page.items)) invalid();
      for (const item of page.items) {
        if (!item || typeof item !== 'object') invalid();
        const { id, name, kind, size, md5, sha256 } = item;
        if (!validId(id) || ids.has(id) || typeof name !== 'string' || !name ||
            /[<>:"/\\|?*\x00-\x1f]|[ .]$/.test(name) ||
            /^(?:con|prn|aux|nul|com[1-9\u00b9\u00b2\u00b3]|lpt[1-9\u00b9\u00b2\u00b3]) *(?:\.|$)/i.test(name)) invalid();
        const path = dir.path ? dir.path + '/' + name : name;
        const key = path.toUpperCase();
        if (paths.has(key)) invalid();
        ids.add(id);
        paths.add(key);
        if (kind === 'directory') {
          directories.push(path);
          queue.push({ id, path });
        } else if (kind === 'file') {
          if (!Number.isSafeInteger(size) || size < 0 || !Number.isSafeInteger(bytes + size)) invalid();
          const entry = { id, path, bytes: size };
          if (md5 != null) {
            if (typeof md5 !== 'string' || !/^[0-9a-f]{32}$/i.test(md5)) invalid();
            entry.md5 = md5;
          }
          if (sha256 != null) {
            if (typeof sha256 !== 'string' || !/^[0-9a-f]{64}$/i.test(sha256)) invalid();
            entry.sha256 = sha256;
          }
          files.push(entry);
          bytes += size;
        } else invalid();
      }
      cursor = page.next;
      if (cursor !== null && (!validId(cursor) || seen.has(cursor) || !page.items.length)) invalid();
      seen.add(cursor);
    } while (cursor !== null);
  }
  return { files, directories, bytes };
}
