import hashlib
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile
import threading

from broker import HOSTS
from reference_connectors import PAIRS, valid_draft
from sandbox_connectors import PAIRS as SANDBOX_PAIRS

HERE = Path(__file__).resolve().parent
WORKLOAD = HERE.parent / "spike/workload"


def digest(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(value).hexdigest()


def save(root, data):
    key = digest(data)
    path = root / key
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
            tmp.write(data)
        os.replace(tmp.name, path)
    return key


def contact_source(patch):
    src = (WORKLOAD / "main.go").read_text()
    # Schema errors are distinct from permitted empty email values.
    validation = '''
    var records []map[string]json.RawMessage
    if err := json.Unmarshal(raw, &records); err != nil { fail(2, "invalid batch") }
    for i, row := range records {
        email, ok := row["email"]
        PATCH
        if !ok || string(email) == "null" { fail(42, "schema drift") }
        if err := json.Unmarshal(email, &src[i].Email); err != nil { fail(42, "schema drift") }
    }
'''
    fallback = 'if !ok { email, ok = row["email_address"] }' if patch else ''
    src = src.replace("fetched := len(src)", validation.replace("PATCH", fallback) + "fetched := len(src)")
    src = src.replace('fmt.Printf("SUMMARY %s', 'if err := os.WriteFile(filepath.Join(base, "summary.json"), out, 0600); err != nil { fail(2, "summary") }; fmt.Printf("SUMMARY %s')
    return src


def build(root, patch, progress, workload="contacts"):
    src = (HERE / "workloads/invoices.go").read_text() if workload == "invoices" else contact_source(patch)
    go = shutil.which("go") or str(Path.home() / "workspace/tools/go1.23.4/bin/go")
    mod = (WORKLOAD / "go.mod").read_bytes()
    with tempfile.TemporaryDirectory(dir=root.parent) as directory:
        work = Path(directory)
        (work / "main.go").write_text(src)
        (work / "go.mod").write_bytes(mod)
        env = dict(PATH=os.path.dirname(go) + ":/usr/bin", HOME=directory,
                   GOCACHE=str(root.parent / "build-cache"), GOTOOLCHAIN="local",
                   GOPROXY="off", GOSUMDB="off", GOENV="off", GOOS="wasip1",
                   GOARCH="wasm", CGO_ENABLED="0", GOMAXPROCS="2")
        Path(env["GOCACHE"]).mkdir(exist_ok=True)
        (work / "tmp").mkdir()
        env["TMPDIR"] = str(work / "tmp")
        progress("compiling")
        subprocess.run([sys.executable, "-B", HERE / "build_sandbox.py", go, "build", "-trimpath", "-buildvcs=false", "-o", "job.wasm", "."],
                       cwd=work, env=env, check=True, timeout=180)
        return {"artifact": save(root, (work / "job.wasm").read_bytes()),
                "source": save(root, src.encode()), "dependencies": save(root, mod),
                "compiler": subprocess.check_output([go, "version"], env=env, text=True).strip()}


class Drift(Exception):
    pass


class Incomplete(Exception):
    pass


class Host:
    def __init__(self):
        self.lock = threading.Lock()
        self.process = subprocess.Popen(["node", HERE / "host.mjs"], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env={"PATH": os.defpath})

    def invoke(self, path, artifact, folder, refs):
        request = dict(path=str(path), hash=artifact, work=folder, refs=refs)
        with self.lock:
            self.process.stdin.write(json.dumps(request) + "\n")
            self.process.stdin.flush()
            if not select.select([self.process.stdout], [], [], 15)[0]:
                self.process.kill()
                raise RuntimeError("WASM timeout")
            return json.loads(self.process.stdout.readline())["code"]

    def run(self, root, artifact, batch, refs, workload="contacts"):
        rows = batch["rows"]
        with tempfile.TemporaryDirectory(dir=root.parent) as folder:
            work = Path(folder)
            (work / "source.json").write_text(json.dumps(rows))
            code = self.invoke(root / artifact, artifact, folder, refs)
            if code == 42:
                raise Drift()
            if code:
                raise RuntimeError("WASM execution failed")
            summary = json.loads((work / "summary.json").read_text())
            result = work / "destination.json"
            output = json.loads(result.read_text()) if result.exists() else []
        if workload == "invoices":
            accepted = [row for row in rows if valid_draft(row)]
            counts = dict(fetched=len(rows), accepted=len(output), rejected=len(rows)-len(output), duplicates=0)
            if (batch["expected"] != len(rows) or output != accepted or summary !=
                    dict(fetched=len(rows), kept=len(output), rejected=counts["rejected"])):
                raise Incomplete()
            return output, counts
        rejected = sum(r.get("email", r.get("email_address")) == "" for r in rows)
        accepted = len(output)
        distinct = {r.get("email", r.get("email_address")) for r in rows} - {""}
        if (batch["expected"] != len(rows) or not batch.get("contiguous", True)
                or distinct != {r["email"] for r in output}
                or summary["fetched"] != len(rows) or summary["kept"] != accepted
                or summary["rejected"] != rejected or summary["committed_new"] != accepted
                or len(rows) != accepted + rejected + summary["duplicates_dropped"]):
            raise Incomplete()
        return output, dict(fetched=len(rows), accepted=accepted, rejected=rejected,
                            duplicates=len(rows)-accepted-rejected)


def environment():
    return {name: digest((HERE / name).read_bytes()) for name in
            ("runtime.py", "host.mjs", "broker.py", "reference_connectors.py", "sandbox_connectors.py",
             "recording_doubles.py", "engine.py", "database.py", "build_sandbox.py")} | {
                "node": subprocess.check_output(["node", "-v"], text=True).strip()}


def verify(root, manifest):
    for key in ("source", "artifact", "dependencies"):
        if digest((root / manifest[key]).read_bytes()) != manifest[key]:
            raise ValueError("Artifact integrity failure")
    if manifest["runtime"] != environment() or manifest["connections"] not in (HOSTS, *PAIRS.values(), *SANDBOX_PAIRS):
        raise ValueError("Execution closure changed")
