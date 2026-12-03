// Capability host sketch for the WASM form (B-01).
// Node's built-in WASI is the host: the module gets capabilities ONLY as
// preopens and env explicitly handed to it here. There is no preopen for "/",
// so an absolute-path read outside the workdir cannot resolve — the host,
// not the module's own code, enforces the denial.
// Usage: node host.mjs <wasm-path> <real-workdir>   (module sees the dir as /work)
import { WASI } from 'node:wasi';
import fs from 'node:fs';

const [wasmPath, workdir] = process.argv.slice(2);
// Only allowlisted env crosses into the module.
const env = {};
for (const k of ['ATTEMPT_DENIED', 'DELAY_MS', 'CRASH_AFTER']) {
  if (process.env[k] !== undefined) env[k] = process.env[k];
}
const wasi = new WASI({
  version: 'preview1',
  args: ['sync', '/work'],
  env,
  preopens: { '/work': workdir },
});
const bytes = fs.readFileSync(wasmPath);
const { instance } = await WebAssembly.instantiate(bytes, {
  wasi_snapshot_preview1: wasi.wasiImport,
});
try {
  const code = wasi.start(instance);
  process.exit(code);
} catch (e) {
  console.error('HOST_ERROR', e.message);
  process.exit(99);
}
