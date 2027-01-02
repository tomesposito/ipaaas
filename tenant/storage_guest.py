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


def scan_address():
    return os.environ.get("ERRAND_SCAN_ADDRESS", os.environ.get("IPAAS_SCAN_ADDRESS", "192.0.2.1"))


def configured_drill_kernel():
    return os.environ.get("ERRAND_DRILL_KERNEL", os.environ.get("IPAAS_DRILL_KERNEL"))


def drill_kernel(root=Path("/")):
    """Use the requested image, then a dedicated drill image, then the last /boot name."""
    configured = configured_drill_kernel()
    if configured:
        return Path(configured)
    for name in ("errand", "ipaaas"):
        image = root / "usr/local/share" / name / "drill-vmlinuz"
        if image.is_file():
            return image
    images = sorted(p for p in (root / "boot").glob("vmlinuz*") if p.is_file())
    if not images:
        raise RuntimeError("Set ERRAND_DRILL_KERNEL to the path of a kernel with FUSE and devtmpfs")
    return images[-1]


def initramfs(work, handoff=None, *, owner=None, entry="storage_drill", extra_modules=(), extra_programs=()):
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
                ("gocryptfs","fusermount3","busybox","findmnt", *extra_programs))]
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
    # The drill executes the operator guide's restore commands verbatim,
    # extracted from the guide itself inside the guest.
    copy(HERE.parent/"docs"/"OPERATOR-GUIDE.md","/tenant/OPERATOR-GUIDE.md")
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
    if owner:
        # Owner custody arrives as its own guest input, on the owner's
        # channel, never inside the controller handoff archive.
        (tree/"owner.tgz").write_bytes(owner)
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
    kernel = drill_kernel()
    def boot(handoff=None, owner=None):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            archive = initramfs(folder,handoff,owner=owner)
            # The guest's second serial port is the owner channel: it is
            # wired to its own host file, separate from the console
            # stream that carries the controller handoff.
            owner_channel = folder/"owner-channel.txt"
            result = subprocess.run(["qemu-system-x86_64","-machine","accel=tcg","-cpu","max",
                "-m","768M","-smp","2","-nodefaults","-no-reboot","-display","none",
                "-serial","stdio","-serial",f"file:{owner_channel}","-nic","none",
                "-kernel",kernel,"-initrd",archive,
                "-append","console=ttyS0 quiet panic=-1 rdinit=/init"],stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,text=True,timeout=300,check=True)
            prefix = "STORAGE_RESULT" if handoff else "STORAGE_HANDOFF"
            match = re.search(r"^"+prefix+r" (.+)$",result.stdout,re.MULTILINE)
            if not match:
                diagnostic = re.sub(r"STORAGE_HANDOFF [^\n]+","",result.stdout)
                raise RuntimeError("Guest storage verification failed. "+diagnostic[-2000:])
            if handoff:
                return match[1]
            channel = owner_channel.read_text() if owner_channel.exists() else ""
            owner_match = re.search(r"^OWNER_HANDOFF (.+)$",channel,re.MULTILINE)
            if not owner_match:
                raise RuntimeError("Guest storage verification failed: owner channel "
                                   "carried no custody material")
            return match[1], owner_match[1]

    handoff, owner = boot()
    return json.loads(boot(base64.b64decode(handoff,validate=True),
                           base64.b64decode(owner,validate=True)))


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Run with Python assertions enabled")
    os.umask(0o077)
    print("RESTORE_RESULT " + json.dumps(storage_evidence()), flush=True)
