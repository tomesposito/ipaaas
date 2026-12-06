"""Exercise the guest filesystem natively or in a networkless Linux guest on FUSE-less hosts."""
import base64
import functools
import gzip
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent


def initramfs(work, handoff=None, *, entry="storage_drill", extra_modules=(), extra_programs=()):
    tree = work/"root"
    tree.mkdir()
    def copy(source, name=None):
        target = tree / str(name or source).lstrip("/")
        target.parent.mkdir(parents=True,exist_ok=True)
        if not target.exists():
            shutil.copy(source,target)
        return target

    # Package only the interpreter, guest tools, their libraries and the tenant
    # modules. The VM has no network, host mounts, inherited environment or keys.
    stdlib = Path(os.__file__).parent
    shutil.copytree(stdlib,tree/stdlib.relative_to("/"),ignore=shutil.ignore_patterns("__pycache__","test","tests"))
    programs = [Path(sys.executable).resolve(), *(Path(shutil.which(n)) for n in
                ("gocryptfs","fusermount3","busybox", *extra_programs))]
    for program in programs:
        copy(program)
    for executable in programs + list(stdlib.glob("lib-dynload/*.so")):
        result = subprocess.run(["ldd",executable],capture_output=True,text=True)
        for name in re.findall(r"(/[^ \n]+) \(0x",result.stdout):
            copy(name)
    for module in ("storage_drill","engine","volume","identity","watchdog","runtime","broker","reference_connectors",
                   "sandbox_connectors","recording_doubles","app","build_sandbox","database", *extra_modules):
        copy(HERE/(module+".py"),"/tenant/"+module+".py")
    copy(HERE/"host.mjs","/tenant/host.mjs")
    for folder in ("dev","proc","sys","tmp","etc","bin","run"):
        (tree/folder).mkdir(exist_ok=True)
    for name in ("sh","mount","umount","poweroff","ip","mkdir","chmod","ln"):
        (tree/"bin"/name).symlink_to(shutil.which("busybox"))
    (tree/"bin/fusermount").symlink_to(shutil.which("fusermount3"))
    (tree/"etc/mtab").symlink_to("/proc/mounts")
    (tree/"etc/hosts").write_text("127.0.0.1 localhost\n")
    (tree/"etc/nsswitch.conf").write_text("hosts: files\n")
    (tree/"etc/passwd").write_text("root:x:0:0:root:/:/bin/sh\nnobody:x:65534:65534:nobody:/:/bin/sh\n")
    (tree/"etc/group").write_text("root:x:0:\nnogroup:x:65534:\n")
    (tree/"init").write_text(f"""#!/bin/sh
export PATH=/usr/bin:/bin
mount -t devtmpfs dev /dev
mount -t proc proc /proc
mount -t sysfs sys /sys
chmod 755 / /usr /usr/bin /bin /tenant /lib /lib64 /lib/x86_64-linux-gnu
chmod 1777 /tmp
ip link set lo up
{"ip addr add 192.0.2.1/32 dev lo" if entry == "controller_acceptance" else ""}
{programs[0]} /tenant/{entry}.py
poweroff -f
""")
    (tree/"init").chmod(0o755)
    if handoff:
        (tree/"handoff.tgz").write_bytes(handoff)
    archive = work/"guest.gz"
    listing = b"\0".join(os.fsencode(p.relative_to(tree)) for p in tree.rglob("*"))+b"\0"
    raw = subprocess.run(["cpio","--null","-o","-H","newc","--quiet"],input=listing,
                         cwd=tree,stdout=subprocess.PIPE,check=True).stdout
    with gzip.open(archive,"wb",compresslevel=1) as out:
        out.write(raw)
    return archive


@functools.lru_cache(maxsize=1)
def storage_evidence():
    if Path("/dev/fuse").exists() and os.geteuid()==0:
        from storage_drill import exercise
        with tempfile.TemporaryDirectory() as folder:
            return exercise(Path(folder))
    kernel = os.environ.get("IPAAS_DRILL_KERNEL")
    if not kernel:
        kernels = sorted(Path("/boot").glob("vmlinuz*")) + list(Path("/usr/local/share/ipaaas").glob("drill-vmlinuz"))
        if not kernels:
            raise RuntimeError("Storage probe requires guest FUSE or IPAAS_DRILL_KERNEL and QEMU")
        kernel = kernels[-1]
    def boot(handoff=None):
        with tempfile.TemporaryDirectory() as folder:
            archive = initramfs(Path(folder),handoff)
            result = subprocess.run(["qemu-system-x86_64","-machine","accel=tcg","-cpu","max",
                "-m","768M","-smp","2","-nodefaults","-no-reboot","-display","none",
                "-serial","stdio","-nic","none","-kernel",kernel,"-initrd",archive,
                "-append","console=ttyS0 quiet panic=-1 rdinit=/init"],stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,text=True,timeout=300,check=True)
            prefix = "STORAGE_RESULT" if handoff else "STORAGE_HANDOFF"
            match = re.search(r"^"+prefix+r" (.+)$",result.stdout,re.MULTILINE)
            if not match:
                diagnostic = re.sub(r"STORAGE_HANDOFF [^\n]+","",result.stdout)
                raise RuntimeError("Guest storage verification failed. "+diagnostic[-2000:])
            return match[1]

    return json.loads(boot(base64.b64decode(boot(),validate=True)))


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Run with Python assertions enabled")
    os.umask(0o077)
    print("RESTORE_RESULT " + json.dumps(storage_evidence()), flush=True)
