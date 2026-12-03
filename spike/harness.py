#!/usr/bin/env python3
"""B-01 spike harness. Measures both runtime forms on identical fixtures.
Stdlib only. Every number in the report comes from a run here."""
import json, os, shutil, statistics, subprocess, sys, tempfile, time
from pathlib import Path

SPIKE = Path(__file__).resolve().parent
GO = Path.home() / "workspace/tools/go1.23.4/bin/go"
NATIVE = SPIKE / "sync-native"
WASM = SPIKE / "sync.wasm"
HOST = SPIKE / "host.mjs"

def make_fixture(workdir: Path):
    # 120 source rows: 95 unique emails, 20 duplicates (later updated_at),
    # 5 rows with no email (rejected). Deterministic.
    rows = []
    for i in range(95):
        rows.append({"id": f"L{i:03d}", "email": f"lead{i:03d}@example.test",
                     "name": f"Lead {i}", "updated_at": f"2026-12-01T08:{i%60:02d}:00Z"})
    for i in range(20):
        rows.append({"id": f"L{i:03d}b", "email": f"lead{i:03d}@example.test",
                     "name": f"Lead {i} updated", "updated_at": "2026-12-02T09:00:00Z"})
    for i in range(5):
        rows.append({"id": f"LX{i}", "email": "", "name": "No email", "updated_at": "2026-12-01T00:00:00Z"})
    (workdir / "source.json").write_text(json.dumps(rows))

def fresh_workdir():
    d = Path(tempfile.mkdtemp(prefix="spike-"))
    make_fixture(d)
    return d

def run_native(workdir, env=None, timeout=10):
    e = dict(os.environ); e.update(env or {})
    return subprocess.run([str(NATIVE), str(workdir)],
                          capture_output=True, text=True, timeout=timeout, env=e)

def run_wasm(workdir, env=None, timeout=10):
    e = dict(os.environ); e.update(env or {})
    return subprocess.run(["node", "--experimental-wasi-unstable-preview1",
                           str(HOST), str(WASM), str(workdir)],
                          capture_output=True, text=True, timeout=timeout, env=e)

RSS_WRAPPER = (
    "import resource, subprocess, sys\n"
    "r = subprocess.run(sys.argv[1:])\n"
    "print('RU_MAXRSS_KB', resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)\n"
    "sys.exit(r.returncode)\n"
)
def rss_kb(cmd):
    r = subprocess.run([sys.executable, "-c", RSS_WRAPPER] + cmd, capture_output=True, text=True)
    for line in r.stdout.splitlines():
        if line.startswith("RU_MAXRSS_KB"):
            return int(line.split()[1])
    return None

def timed(fn, workdir_fn, n=20):
    times = []
    for _ in range(n):
        wd = workdir_fn()
        t0 = time.perf_counter()
        fn(wd)
        times.append((time.perf_counter() - t0) * 1000)
        shutil.rmtree(wd, ignore_errors=True)
    return {"median_ms": round(statistics.median(times), 2), "min_ms": round(min(times), 2), "n": n}

results = {}

# --- Correctness on identical fixtures ---
for name, fn in [("native", run_native), ("wasm", run_wasm)]:
    wd = fresh_workdir()
    r = fn(wd)
    dest = json.loads((wd / "destination.json").read_text())
    emails = [d["email"] for d in dest]
    results[name] = {
        "exit": r.returncode,
        "summary_line": [l for l in r.stdout.splitlines() if l.startswith("SUMMARY")],
        "destination_total": len(dest),
        "destination_unique_emails": len(set(emails)),
        "checkpoint": json.loads((wd / "checkpoint.json").read_text()),
    }
    shutil.rmtree(wd, ignore_errors=True)

# --- Cold start (full sync each time, fresh fixture) ---
results["cold_start_native"] = timed(lambda wd: run_native(wd), fresh_workdir)
results["cold_start_wasm"] = timed(lambda wd: run_wasm(wd), fresh_workdir)

# --- Peak RSS on one full run each ---
wd = fresh_workdir(); results["rss_native_kb"] = rss_kb([str(NATIVE), str(wd)]); shutil.rmtree(wd, ignore_errors=True)
wd = fresh_workdir(); results["rss_wasm_kb"] = rss_kb(["node", "--experimental-wasi-unstable-preview1", str(HOST), str(WASM), str(wd)]); shutil.rmtree(wd, ignore_errors=True)

# --- Denial behavior ---
for name, fn in [("native", run_native), ("wasm", run_wasm)]:
    wd = fresh_workdir()
    r = fn(wd, env={"ATTEMPT_DENIED": "1"})
    results[f"denial_{name}"] = {"exit": r.returncode,
        "marker": [l for l in (r.stdout + r.stderr).splitlines() if "DENIED_EFFECT" in l]}
    shutil.rmtree(wd, ignore_errors=True)

# --- Timeout: DELAY_MS=5000, harness timeout 0.5s ---
for name, fn in [("native", run_native), ("wasm", run_wasm)]:
    wd = fresh_workdir()
    t0 = time.perf_counter()
    try:
        fn(wd, env={"DELAY_MS": "5000"}, timeout=0.5)
        outcome = "NOT_KILLED"
    except subprocess.TimeoutExpired:
        outcome = "killed_by_harness_timeout"
    results[f"timeout_{name}"] = {"outcome": outcome, "elapsed_ms": round((time.perf_counter()-t0)*1000)}
    shutil.rmtree(wd, ignore_errors=True)

# --- Crash + checkpoint/resume ---
for name, fn in [("native", run_native), ("wasm", run_wasm)]:
    wd = fresh_workdir()
    r1 = fn(wd, env={"CRASH_AFTER": "2"})
    dest_after_crash = len(json.loads((wd / "destination.json").read_text()))
    r2 = fn(wd)  # resume, same workdir
    dest = json.loads((wd / "destination.json").read_text())
    emails = [d["email"] for d in dest]
    results[f"crash_resume_{name}"] = {
        "crash_exit": r1.returncode, "destination_after_crash": dest_after_crash,
        "resume_exit": r2.returncode,
        "resume_summary": [l for l in r2.stdout.splitlines() if l.startswith("SUMMARY")],
        "final_total": len(dest), "final_unique": len(set(emails))}
    shutil.rmtree(wd, ignore_errors=True)

# --- Artifact sizes ---
results["sizes"] = {"native_bytes": NATIVE.stat().st_size, "wasm_bytes": WASM.stat().st_size}

print(json.dumps(results, indent=2))
(Path(SPIKE) / "results.json").write_text(json.dumps(results, indent=2))
