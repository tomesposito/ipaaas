#!/usr/bin/env python3
"""Verify a fresh offline installation by running the operator guide's shell blocks."""
from contextlib import closing, ExitStack
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlencode
import zipfile

from storage_guest import configured_drill_kernel, scan_address

HERE = Path(__file__).resolve().parent
STATE = Path("state.json")
CASE = Path("rehearsal").absolute()


def read(path):
    return json.loads(Path(path).read_text())


def write(path, data):
    Path(path).write_text(json.dumps(data) + "\n")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def refusal(manifest, bundle, trust, expected):
    state = STATE.read_bytes()
    roots = set(Path(read(STATE)["base"]).iterdir())
    result = subprocess.run([sys.executable, "-B", HERE / "upgrade_channel.py", "upgrade",
                             STATE, manifest, bundle, trust], capture_output=True, text=True)
    require(result.returncode == 1 and expected in result.stdout, f"expected {expected}: {result}")
    require(STATE.read_bytes() == state and set(Path(read(STATE)["base"]).iterdir()) == roots,
            "refused upgrade changed installed state")
    print(f"REFUSED {result.stdout.strip()}", flush=True)


def suspend():
    # All tenant imports in the operator phases resolve beside the installed script.
    from drills import due, engine, sql
    from engine import init
    from identity import enroll, fingerprint, redeem
    from reference_suite import PAIRS, prepare, runs, wire_writes
    from runtime import build, environment
    from watchdog import activate

    require(HERE.parent == Path(read(STATE)["current_root"]), "wrong initial platform")
    refusal("update/altered.json", "update/platform.zip", "trust.json", "signature")
    refusal("update/manifest.json", "update/platform.zip", "revoked.json", "revoked")
    refusal("update/manifest.json", "platform.zip", "trust.json", "digest")
    CASE.mkdir(mode=0o700)
    root, cache = CASE / "tenant", CASE / "build"
    cache.mkdir()
    init(root, 3600)
    activate(root, CASE / "authority")
    tenant, = sql(root, "SELECT id FROM tenant")[0]
    owner = secrets.token_urlsafe()
    claim = enroll(root, fingerprint(owner))
    require(redeem(root, tenant, claim, owner), "owner claim failed")
    artifacts = build(cache, False, lambda _: None, "invoices")
    with engine(root) as e:
        manifest, pin = prepare(e, 4, next(iter(PAIRS.values())), artifacts, cache)
        due(root, 1)
        e.dispatch()
        require(runs(e)[0][0] == "awaiting approval" and not wire_writes(e), "invoice did not suspend")
    (card,), = sql(root, "SELECT id FROM cards WHERE step='effect' AND state='waiting'")
    (occurrence,), = sql(root, "SELECT occurrence FROM runs")
    write(CASE / "expected.json", dict(tenant=tenant, owner=owner, card=card, pin=pin,
          artifact=manifest["artifact"], occurrence=occurrence, runtime=environment(),
          version=read(STATE)["version"], platform=str(HERE.parent)))
    print(f"SUSPENDED invoice on pin {pin}", flush=True)


def resume():
    from acceptance import until
    from drills import sql
    from reference_suite import INVOICE
    from reference_connectors import PAIRS, encode
    from runtime import environment

    before = read(CASE / "expected.json")
    state = read(STATE)
    require(HERE.parent == Path(state["current_root"]) and state["version"] > before["version"]
            and state["previous_root"] == before["platform"], "new release was not selected")
    require(before["runtime"] != environment(), "test release did not change the execution closure")
    refusal("initial.json", "platform.zip", "trust.json", "stale")
    root = CASE / "tenant"
    key = (before["occurrence"], before["pin"], before["artifact"])
    def status():
        return sql(root, "SELECT occurrence,pin,artifact,status FROM runs")
    require(sql(root, "SELECT id FROM tenant") == [(before["tenant"],)]
            and status() == [(*key, "awaiting approval")], "tenant or suspended run changed")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    def request(path, form=None):
        with closing(HTTPConnection("127.0.0.1", port, timeout=15)) as conn:
            conn.request("POST" if form else "GET", path, urlencode(form) if form else None,
                         headers={"Authorization": "Bearer " + before["owner"]})
            response = conn.getresponse()
            return response.status, response.read().decode()
    with ExitStack() as services:
        for service, options in (("serve", ["--offline", "--port", str(port)]), ("watchdog", [])):
            child = subprocess.Popen([sys.executable, "-B", HERE / "upgrade_channel.py", "launch",
                                      STATE, service, root, "--authority", CASE / "authority",
                                      "--synthetic-directory", *options])
            services.callback(stop_service, child)
        page = until(lambda: owner_page(request))
        require(before["card"] in page, "original owner card missing")
        csrf = re.search('name="csrf" value="([^"]+)"', page)[1]
        form = dict(id=before["card"], csrf=csrf, action="approve")
        require(request("/resolve", form)[0] == 303, "owner approval refused")
        until(lambda: status() == [(*key, "complete")])
        require(request("/resolve", form)[0] == 409, "consumed approval replayed")
    host = next(iter(PAIRS.values()))["warehouse"]
    writes = sql(root, "SELECT origin,path,body FROM requests WHERE method='POST' AND preview=0",
                 database="fixtures.db")
    require(len(writes) == 1 and writes[0][:2] == (host, "/invoice-drafts")
            and json.loads(writes[0][2]) == [encode(host, INVOICE)], "wrong destination effect")
    require(sql(root, "SELECT count(*) FROM effects", database="fixtures.db") == [(1,)], "missing durable effect")
    (receipts,), = sql(root, "SELECT receipts FROM run_receipts WHERE occurrence=?", (before["occurrence"],))
    require(json.loads(receipts) == [sql(root, "SELECT business_key FROM effects",
                                        database="fixtures.db")[0][0]], "wrong receipt")
    print(f"RESUMED same tenant and occurrence on pin {before['pin']}; one USD 27.50 draft", flush=True)


CRASH_CASE = Path("crash-rehearsal").absolute()


def crash_effect():
    """Crash between the destination effect and its receipt.

    Build a second suspended invoice, approve it, then run the effect
    in a child process that hard-exits after the destination commits
    but before the receipt is recorded. Restarting the watchdog must
    surface exactly one verified effect, a visible 'effect unknown'
    run, a paused job, no recorded receipt and no replay."""
    from drills import due, engine, sql
    from engine import init
    from identity import enroll, fingerprint, redeem
    from reference_suite import PAIRS, prepare, runs, wire_writes
    from runtime import build
    from watchdog import activate

    require(HERE.parent == Path(read(STATE)["current_root"]), "wrong initial platform")
    CRASH_CASE.mkdir(mode=0o700)
    root, cache = CRASH_CASE / "tenant", CRASH_CASE / "build"
    cache.mkdir()
    init(root, 3600)
    activate(root, CRASH_CASE / "authority")
    tenant, = sql(root, "SELECT id FROM tenant")[0]
    owner = secrets.token_urlsafe()
    require(redeem(root, tenant, enroll(root, fingerprint(owner)), owner), "owner claim failed")
    artifacts = build(cache, False, lambda _: None, "invoices")
    with engine(root) as e:
        manifest, pin = prepare(e, 4, next(iter(PAIRS.values())), artifacts, cache)
        due(root, 1)
        e.dispatch()
        require(runs(e)[0][0] == "awaiting approval" and not wire_writes(e),
                "invoice did not suspend before the crash rehearsal")
    (card,), = sql(root, "SELECT id FROM cards WHERE step='effect' AND state='waiting'")
    write(CRASH_CASE / "expected.json", dict(card=card, pin=pin))
    child = subprocess.run([sys.executable, "-B", HERE / "install_acceptance.py", "crash-resume"],
                           cwd=CRASH_CASE.parent, capture_output=True, text=True)
    require(child.returncode == 3, f"crash child did not die in the window: {child}")
    require(sql(root, "SELECT count(*) FROM effects", database="fixtures.db") == [(1,)],
            "destination did not commit exactly one effect before the crash")
    require(sql(root, "SELECT * FROM run_receipts") == [], "receipt recorded before the crash")
    require(sql(root, "SELECT status FROM runs") == [("claimed",)],
            "crashed run was not left claimed")
    with ExitStack() as services:
        watchdog = subprocess.Popen([sys.executable, "-B", HERE / "upgrade_channel.py", "launch",
                                     STATE, "watchdog", root, "--authority", CRASH_CASE / "authority",
                                     "--synthetic-directory"])
        services.callback(stop_service, watchdog)
        from acceptance import until
        def recovered():
            try:
                return sql(root, "SELECT status FROM runs") == [("effect unknown",)] or None
            except Exception:
                return None
        until(recovered)
    require(sql(root, "SELECT state,incident FROM jobs") == [("paused", "effect unknown")],
            "job was not paused with the effect unknown incident")
    require(sql(root, "SELECT count(*) FROM effects", database="fixtures.db") == [(1,)],
            "recovery replayed the destination effect")
    require(sql(root, "SELECT * FROM run_receipts") == [], "recovery invented a receipt")
    print("CRASH_EFFECT_RESULT one verified effect, run 'effect unknown', job paused, "
          "no receipt and no replay after a crash between effect and receipt", flush=True)


def crash_resume():
    """Child of crash_effect: approve the suspended effect, then die
    inside the receipt-recording step, after the destination commit."""
    from drills import engine
    from engine import Engine

    expected = read(CRASH_CASE / "expected.json")
    root = CRASH_CASE / "tenant"
    with engine(root) as e:
        e.resolve(expected["card"], "approve")

    def die(self, *args):
        os._exit(3)

    Engine.finish_batch = die
    with engine(root) as e:
        e.resume_effect()
    raise RuntimeError("crash window was not hit")


def owner_page(request):
    status, body = request("/")
    return body if status == 200 else None


def stop_service(process):
    process.terminate()
    process.wait(timeout=20)


def publisher(repo, kit, scratch):
    """The only checkout-side phase. Hand over ZIPs, public trust and detached documents."""
    sys.path.insert(0, str(repo / "packaging"))
    import ed25519
    import release

    update = kit / "update"
    update.mkdir()
    seed = secrets.token_bytes(32)
    signer = "local-test-custodian"
    trusted = {signer: ed25519.publickey(seed).hex()}
    write(kit / "trust.json", dict(trusted=trusted, revoked=[]))
    write(kit / "revoked.json", dict(trusted=trusted, revoked=[signer]))
    def assemble(source, target):
        return subprocess.check_output([sys.executable, "-B", repo / "packaging/install.py",
                                        "assemble", source, target], text=True).strip()
    def sign(doc):
        return release.sign_manifest(doc, seed.hex(), signer)
    def manifest(version, digest):
        return sign(dict(kind="release", version=version, bundle_digest=digest,
                         min_version=1, issued_at="2026-12-06T00:00:00Z", security_fix=version == 2))

    digest = assemble(repo, kit / "platform.zip")
    with zipfile.ZipFile(kit / "platform.zip") as bundle:
        (kit / "install.py").write_bytes(bundle.read("packaging/install.py"))
        (kit / "OPERATOR-GUIDE.md").write_bytes(bundle.read("docs/OPERATOR-GUIDE.md"))
    source = scratch / "publisher"
    subprocess.run(["git", "clone", "-q", "--no-local", repo, source], check=True)
    require(assemble(source, scratch / "repeat.zip") == digest, "clean checkout bundle differs")
    with (source / "tenant/host.mjs").open("a") as host:
        host.write("\n// Synthetic second release for the offline upgrade rehearsal.\n")
    subprocess.run(["git", "-c", "user.name=Test Custodian", "-c", "user.email=test@example.test",
                    "-c", "commit.gpgsign=false", "commit", "-qam", "Synthetic second release"],
                   cwd=source, check=True)
    new_digest = assemble(source, update / "platform.zip")
    require(new_digest != digest, "test release did not change")
    signed = manifest(2, new_digest)
    write(kit / "initial.json", manifest(1, digest))
    write(update / "manifest.json", signed)
    write(update / "altered.json", dict(signed, security_fix=False))
    write(update / "advisory.json", sign(dict(kind="advisory", security_release=2,
                                              issued_at=signed["issued_at"])))
    return digest


def run_guide():
    repo = HERE.parent
    with tempfile.TemporaryDirectory(prefix="errand-install-") as directory:
        scratch = Path(directory)
        kit = scratch / "delivery"
        kit.mkdir()
        home = scratch / "home"
        home.mkdir()
        digest = publisher(repo, kit, scratch)
        print(f"REPRODUCIBLE initial bundle {digest}", flush=True)
        guide = (kit / "OPERATOR-GUIDE.md").read_text()
        sections = re.findall(r"^## ([^\n]+)\n(.*?)(?=^## |\Z)", guide, re.M | re.S)
        phases = [(title, block) for title, body in sections
                  for block in re.findall(r"^```sh\n(.*?)^```$", body, re.M | re.S)]
        expected = ["Install", "Rehearse provisioning and claim (synthetic exercise — destroys its test tenants)",
                    "Run the reference workloads", "Check the signed advisory",
                    "Rehearse a suspended run (synthetic kit only)", "Apply the signed release",
                    "Verify the resumed run (synthetic kit only)", "Back up and restore"]
        require([title for title, _ in phases] == expected, "missing or reordered guide commands")
        # A single operator shell retains only documented assignments between steps.
        script = []
        for title, commands in phases:
            script.extend([f"echo 'RUN {title}'", "began=$(date +%s)", commands,
                           f"echo \"PASS {title} ($(( $(date +%s) - began )) s)\""])
        program_dirs = []
        for name in ("python3", "go", "node", "qemu-system-x86_64"):
            path = shutil.which(name)
            require(path, f"missing guide prerequisite on PATH: {name}")
            program_dirs.append(str(Path(path).resolve().parent))
        env = dict(PATH=os.pathsep.join(dict.fromkeys([*program_dirs, "/usr/bin", "/bin"])),
                   HOME=str(home), TMPDIR=str(scratch), LC_ALL="C.UTF-8", DIGEST=digest, VERSION="1")
        env["ERRAND_SCAN_ADDRESS"] = scan_address()
        kernel = configured_drill_kernel()
        if kernel:
            # Resolve before the guide shell changes to the delivery directory.
            env["ERRAND_DRILL_KERNEL"] = str(Path(kernel).resolve())
        started = time.monotonic()
        required = ["B05_RESULT ", "4/4 workloads passed on 2 pairs each", "Signed security release 2",
                    "SUSPENDED ", "upgraded", "RESUMED ", "RESTORE_RESULT "]
        with subprocess.Popen(["/bin/sh", "-eu", "-c", "\n".join(script)], cwd=kit, env=env,
                              stdout=subprocess.PIPE, text=True) as shell:
            for line in shell.stdout:
                print(line, end="", flush=True)
                if required and line.startswith(required[0]):
                    required.pop(0)
            require(shell.wait() == 0, "operator guide command failed")
        require(not required, f"missing guide evidence: {required}")
        platform = Path(read(kit / "state.json")["current_root"])
        child = subprocess.run([sys.executable, "-B", platform / "tenant/install_acceptance.py",
                                "crash-effect"], cwd=kit, env=env, capture_output=True, text=True)
        print(child.stdout, end="", flush=True)
        require(child.returncode == 0 and "CRASH_EFFECT_RESULT " in child.stdout,
                f"crash-between-effect-and-receipt rehearsal failed: {child.stderr[-500:]}")
        print(f"INSTALL_ACCEPTANCE_RESULT all guide steps passed ({time.monotonic()-started:.1f} s)")


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Run with assertions enabled")
    os.umask(0o077)
    if sys.argv[1:] == ["suspend"]:
        suspend()
    elif sys.argv[1:] == ["resume"]:
        resume()
    elif sys.argv[1:] == ["crash-effect"]:
        crash_effect()
    elif sys.argv[1:] == ["crash-resume"]:
        crash_resume()
    elif len(sys.argv) == 3 and sys.argv[1] == "prepare-kit":
        kit = Path(sys.argv[2]).resolve()
        kit.mkdir(mode=0o700)
        with tempfile.TemporaryDirectory(prefix="errand-publisher-") as work:
            digest = publisher(HERE.parent, kit, Path(work))
        print(f"export VERSION=1 DIGEST={digest}")
    elif not sys.argv[1:]:
        run_guide()
    else:
        sys.exit("usage: install_acceptance.py [prepare-kit NEW_DIRECTORY | suspend | resume | crash-effect]")
