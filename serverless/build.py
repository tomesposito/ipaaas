"""Build trusted repository workloads locally. No compiler or source input in Lambda."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
TENANT = HERE.parent / "tenant"
BUILD = HERE / ".build"
sys.path.insert(0, str(TENANT))
import runtime

# Explicit allowlist: never package a working directory, virtualenv or local AWS config.
TENANT_FILES = ("app.py", "broker.py", "database.py", "engine.py", "identity.py",
                "recording_doubles.py", "reference_connectors.py", "runtime.py",
                "sandbox_connectors.py", "watchdog.py")
CLOUD_FILES = ("backend.py", "browser.py", "runner.py", "state.py")


def compile_jobs():
    go = shutil.which("go")
    if not go:
        raise SystemExit("Install Go 1.23+ on the build machine.")
    objects = BUILD / "objects"
    objects.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, GOOS="wasip1", GOARCH="wasm", GOTOOLCHAIN="local",
               GOFLAGS="", GOWORK="off", GOENV="off", CGO_ENABLED="0", GOPROXY="off", GOSUMDB="off")
    compiler = subprocess.check_output([go, "version"], env=env, text=True).split()[2]
    dependencies = (runtime.WORKLOAD / "go.mod").read_bytes()
    index = {}
    for variant in ("original", "patch"):
        source = runtime.contact_source(variant == "patch").encode()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "go.mod").write_bytes(dependencies)
            (root / "main.go").write_bytes(source)
            subprocess.run([go, "build", "-trimpath", "-buildvcs=false", "-ldflags=-s -w",
                            "-o", "job.wasm", "."], check=True, env=env, cwd=root)
            index[variant] = dict(compiler=compiler, source=runtime.save(objects, source),
                                  dependencies=runtime.save(objects, dependencies),
                                  artifact=runtime.save(objects, (root / "job.wasm").read_bytes()))
    (BUILD / "jobs.json").write_text(json.dumps(index, sort_keys=True))
    return index


def package():
    index = compile_jobs()
    archive = BUILD / "errand.zip"
    with tempfile.TemporaryDirectory() as folder:
        deps = Path(folder)
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--no-compile",
                        "--target", folder, "--only-binary=:all:", "--platform", "manylinux2014_x86_64",
                        "--platform", "manylinux_2_28_x86_64", "--python-version", "3.13",
                        "--implementation", "cp", "--abi", "cp313", "-r", str(HERE / "requirements.txt")],
                       check=True)
        files = {p.relative_to(deps).as_posix(): p for p in deps.rglob("*") if p.is_file()}
        files.update({name: TENANT / name for name in TENANT_FILES})
        files.update({name: HERE / name for name in CLOUD_FILES})
        files[".build/jobs.json"] = BUILD / "jobs.json"
        for job in index.values():
            for key in ("source", "dependencies", "artifact"):
                name = ".build/objects/" + job[key]
                files[name] = HERE / name
        with zipfile.ZipFile(archive, "w") as bundle:
            for name, path in sorted(files.items()):
                info = zipfile.ZipInfo(name)
                info.external_attr = 0o100644 << 16
                bundle.writestr(info, path.read_bytes(), zipfile.ZIP_DEFLATED)
    return archive


if __name__ == "__main__":
    if sys.argv[1:] == ["--jobs-only"]:
        compile_jobs()
    else:
        print(package())
