// One host per dispatcher. Each occurrence receives a fresh instance and work directory.
import { WASI } from 'node:wasi';
import { createInterface } from 'node:readline';
import { readFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
const cache = new Map();
for await (const line of createInterface({input: process.stdin})) {
  try {
    const {path, hash, work, refs} = JSON.parse(line);
    const bytes = await readFile(path);
    if (createHash('sha256').update(bytes).digest('hex') !== hash) throw Error();
    if (!cache.has(hash)) cache.set(hash, await WebAssembly.compile(bytes));
    const wasi = new WASI({version:'preview1',args:['sync','/work'],env:{CRM_REF:refs.crm,WAREHOUSE_REF:refs.warehouse},
      preopens:{'/work':work}, returnOnExit:true, stdout:2, stderr:2});
    const instance = await WebAssembly.instantiate(cache.get(hash), {
      wasi_snapshot_preview1:wasi.wasiImport
    });
    console.log(JSON.stringify({code:wasi.start(instance)}));
  } catch { console.log('{"code":99}'); }
}
