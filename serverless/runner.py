"""Immutable, prebuilt contact jobs with one fresh WASI instance per run."""
from functools import lru_cache
from importlib.metadata import version
import json
from pathlib import Path

import wasmtime
import runtime
from broker import HOSTS
from runtime import digest

HERE = Path(__file__).resolve().parent
ASSETS = HERE / ".build"


def build(root, patch, progress):
    jobs = json.loads((ASSETS / "jobs.json").read_text())
    job = jobs["patch" if patch else "original"]
    for key in ("source", "dependencies", "artifact"):
        if digest((root / job[key]).read_bytes()) != job[key]:
            raise ValueError("Bundled job integrity failure")
    return job


def environment():
    files = [runtime.HERE / name for name in ("runtime.py", "engine.py", "database.py", "broker.py",
             "reference_connectors.py", "sandbox_connectors.py", "recording_doubles.py")]
    files.extend(HERE / name for name in ("runner.py", "backend.py", "state.py"))
    return {p.name: digest(p.read_bytes()) for p in files} | {"wasmtime": version("wasmtime")}


def verify(root, manifest):
    patch = manifest["schema"] == "email or email_address"
    job = build(root, patch, None)
    if (manifest["connections"] != HOSTS or manifest["runtime"] != environment()
            or any(manifest[k] != v for k, v in job.items())):
        raise ValueError("Serverless execution closure changed")


@lru_cache(maxsize=2)
def compiled(path, artifact):
    binary = path.read_bytes()
    if digest(binary) != artifact:
        raise ValueError("Unexpected WASM digest")
    config = wasmtime.Config()
    config.consume_fuel = True
    config.cranelift_opt_level = "none"
    config.parallel_compilation = False
    engine = wasmtime.Engine(config)
    return engine, wasmtime.Module(engine, binary)


class Host(runtime.Host):
    def __init__(self):
        # No persistent Node subprocess. Only the read-only compiled module is cached.
        pass

    def invoke(self, path, artifact, folder, refs):
        engine, module = compiled(path.resolve(), artifact)
        with wasmtime.Store(engine) as store, wasmtime.Linker(engine) as linker:
            store.set_limits(memory_size=128 << 20)
            store.set_fuel(200_000_000)
            wasi = wasmtime.WasiConfig()
            wasi.argv = ["sync", "/work"]
            wasi.env = [("CRM_REF", refs["crm"]), ("WAREHOUSE_REF", refs["warehouse"])]
            wasi.preopen_dir(folder, "/work")
            store.set_wasi(wasi)
            linker.define_wasi()
            instance = linker.instantiate(store, module)
            try:
                instance.exports(store)["_start"](store)
            except wasmtime.ExitTrap as exit_trap:
                return exit_trap.code
            return 0
