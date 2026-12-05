"""Run the controller drill on guest FUSE, or inside the B-03 networkless guest."""
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit, parse_qs
from urllib.request import Request, urlopen

from controller import Fleet, Machines, SIZE, VERSION, STEPS
from database import connection
from fleet_host import operator_console
from storage_drill import operator_access
from storage_guest import initramfs
from volume import crypt


def http(addr, data=None, auth=None, expected=200):
    request = Request(addr, urlencode(data).encode() if data is not None else None,
                      headers={"Authorization":"Bearer "+auth} if auth else {})
    try:
        with urlopen(request, timeout=90) as response:
            status, body = response.status, response.read().decode()
    except HTTPError as exc:
        status, body = exc.code, exc.read().decode()
    assert status == expected, (urlsplit(addr).path, status, expected)
    return body


def exercise(base, address):
    base.chmod(0o755)
    host = Machines(base/"machines",base/"custody",base/"mail",address)
    fleet = Fleet(base/"fleet",host)
    operator = secrets.token_urlsafe(32)
    console = operator_console(fleet.store,host,operator)
    ui = console.__enter__()
    results = {}
    owners = []
    def op(path, data=None):
        return http(ui+path,data,operator)
    def store(run):
        return json.loads(fleet.record(run).read_text())
    try:
        http(ui,expected=401)
        assert "New tenant" in op("/")
        for number in (1,2):
            email = f"owner{number}@example.test"
            box = host.mail/email
            box.mkdir(mode=0o700)
            form = op("/new")
            run = re.search('name=run value="([^"]+)"',form)[1]
            fields = dict(run=run,name=f"Tenant {number}",email=email,size=SIZE,version=VERSION)
            if number==2:
                http(ui+"/create",dict(fields,version="operator-replacement"),operator,403)
                assert len(fleet.runs())==1
            started = time.monotonic()
            if number==2:
                # Break the actual probe address after the guest has booted.
                host.scan_address = "127.0.0.1"
                request = Request(ui+"/create",urlencode(fields).encode(),
                                  headers={"Authorization":"Bearer "+operator})
                with urlopen(request,timeout=90) as stream:
                    assert b"<ol>" in stream.readline()
                    assert STEPS[0] in stream.readline().decode()
                    failure = stream.read().decode()
                assert "Failed at Loopback-only scan passed (ValueError)" in failure
                prior = host.processes[run].pid
                assert not list(box.iterdir())
                host.scan_address = address
                op("/retry",dict(run=run))
                assert host.processes[run].pid == prior
            else:
                op("/create",fields)
            progress = op("/create",fields)
            assert "Ready for claim" in progress and email in progress and all(s in progress for s in STEPS)
            assert len(list(box.iterdir())) == 1 and len(fleet.runs()) == number
            assert len(list(host.host.iterdir())) == number
            assert all(store(run)["events"].count(s)==1 for s in STEPS)
            provisioning = time.monotonic()-started
            def mail():
                return json.loads(sorted(box.iterdir())[-1].read_text())
            def invitation():
                url = mail()["url"]
                return url, parse_qs(urlsplit(url).query)["t"][0], url.split("/claim")[0]
            url, token, guest = invitation()
            assert token not in progress+op("/") and guest not in progress+op("/")
            vm = host.vm(run)
            root = vm/"mount/tenant"
            def query(sql, *params):
                with connection(root/"registry.db") as db:
                    return db.execute(sql,params).fetchall()
            if number==2:
                assert not operator_access(box,"read")
                # Observer advances just this invitation's expiry in its encrypted registry.
                query("UPDATE invite SET expires=0")
                http(url,expected=403)
                assert "Invitation expired" in op("/progress?run="+run)
                assert query("SELECT count(*) FROM runs")==[(0,)]
                assert query("SELECT wakes FROM tenant")==[(0,)] and not (root/"worker-alive").exists()
                op("/resend",dict(run=run))
                url, token, guest = invitation()
                assert "Invitation revoked" in op("/revoke",dict(run=run))
                http(url,expected=403)
                op("/resend",dict(run=run))
                url, token, guest = invitation()
                http(guest+"/prepare",dict(t=owners[0][2],credential="wrong"),expected=403)
            began = time.monotonic()
            claim = http(url)
            assert 0 < mail()["expires"] - time.time() <= 48*3600
            assert mail()["fingerprint"] in claim and "same fingerprint at every login" in claim
            credential = secrets.token_urlsafe(32)
            bootstrap = (host.external/run/"bootstrap").read_text()
            prepare = dict(t=token, credential=credential)
            backup = http(guest+"/prepare",prepare)
            recovery = re.search(r"<code>([0-9a-f]{64})</code>",backup)[1]
            assert "Losing it makes backups unrecoverable" in backup
            http(guest+"/prepare",prepare,expected=409)
            claimed = http(guest+"/claim",dict(t=token))
            assert "Claimed" in claimed
            workspace = re.search('href="([^"]+)/"', claimed)[1]
            elapsed = time.monotonic()-began
            assert not (host.external/run/"bootstrap").exists()
            assert query("SELECT count(*) FROM invite")==[(0,)]
            http(guest+"/claim",dict(t=token),expected=409)
            assert query("SELECT event FROM claim_audit")==[("repeat claim refused",)]
            login = http(workspace+"/",expected=403)
            csrf = re.search('name="csrf" value="([^"]+)"',login)[1]
            from http.cookiejar import CookieJar
            from urllib.request import build_opener, HTTPCookieProcessor
            browser = build_opener(HTTPCookieProcessor(CookieJar()))
            with browser.open(workspace+"/login",urlencode(dict(csrf=csrf,credential=credential)).encode()) as page:
                assert b"Chat" in page.read()
            assert mail()["fingerprint"] in login and recovery not in login
            assert "unrecoverable" in http(workspace+"/keys",auth=credential)
            deadline = time.monotonic()+20
            while store(run)["status"] != "Running" and time.monotonic()<deadline:
                time.sleep(.2)
            assert store(run)["status"]=="Running"
            assert "Running" in op("/progress?run="+run)
            assert store(run)["events"][-1]=="Claimed"
            owners.append((guest,credential,token))
            results[f"tenant{number}_seconds"] = [round(provisioning,3),round(elapsed,3)]
            if number==2:
                for denied in (operator,owners[0][1],bootstrap):
                    http(workspace+"/login",dict(csrf=csrf,credential=denied),expected=403)
                http(workspace+"/reset",dict(credential=operator),operator,403)
                keys = http(workspace+"/keys",auth=credential)
                grant = re.search('name="csrf" value="([^"]+)"',keys)[1]
                from broker import HOSTS
                fields = dict(csrf=grant,name="crm",host=HOSTS["crm"])
                http(workspace+"/connect",fields,operator,403)
                http(workspace+"/connect",fields,credential)
                assert "Connected" in http(workspace+"/keys",auth=credential)
                with connection(root/"vault.db") as db:
                    secret = db.execute("SELECT token FROM keys").fetchone()[0]
                receiver = vm/"image/broker.py"
                assert not operator_access(receiver,"write")
                assert not operator_access(root/"vault.db","read")
                assert not operator_access(host.external/run/"owner-key","read")
                op("/stop",dict(run=run))
                assert run not in host.processes and not (root/"registry.db").exists()
                copy = base/"snapshot"
                shutil.copytree(vm/"disk",copy)
                copy.chmod(0o755)
                for path in copy.rglob("*"):
                    path.chmod(0o755 if path.is_dir() else 0o644)
                    if path.is_file():
                        assert all(s.encode() not in path.read_bytes() for s in (secret,credential,recovery,email))
                assert operator_access(copy/"gocryptfs.conf","read")
                assert operator_access(fleet.record(run),"read")
                mount = base/"inspect"
                mount.mkdir()
                key = base/"test-key"
                for wrong in (operator,bootstrap):
                    key.write_text(wrong)
                    os.chown(key,65534,65534)
                    os.chown(mount,65534,65534)
                    attempt = subprocess.run(["gocryptfs","-q","-ro","-passfile",key,copy,mount],
                        user=65534, group=65534, extra_groups=[], stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, timeout=60)
                    assert attempt.returncode==12, ("Expected wrong-password rejection",attempt.returncode)
                key.write_text(recovery)
                crypt([],copy,key,mount)
                with connection(mount/"tenant/vault.db") as db:
                    assert db.execute("SELECT token FROM keys").fetchone()[0]==secret
                subprocess.run(["umount",mount],check=True)
                original = receiver.read_bytes()
                receiver.write_bytes(original+b"\n# synthetic substituted receiver\n")
                try:
                    host.start(run)
                except PermissionError:
                    pass
                else:
                    raise AssertionError("Altered image received owner volume")
                receiver.write_bytes(original)
                op("/start",dict(run=run))
                workspace = re.search('href="([^"]+)/"', http(guest+"/"))[1]
                http(workspace+"/keys",auth=credential)
                snapshot = store(run)
                assert set(snapshot)=={"name","status","version","heartbeat","resources","events"}
                assert set(snapshot["resources"])=={"cpu_seconds","memory_mib","disk_kib"}
                all_bytes = b"".join(p.read_bytes() for p in fleet.store.iterdir())
                for value in (credential,secret,bootstrap,recovery,token,email,mail()["fingerprint"]):
                    assert value.encode() not in all_bytes
                assert {p.name for p in fleet.store.iterdir()}=={".lock",*(r+".json" for r in fleet.runs())}
                results["store"] = snapshot
                op("/destroy",dict(run=run))
                assert not vm.exists() and store(run)["status"]=="Destroyed"
        return results
    finally:
        console.__exit__(None,None,None)
        for run in list(host.processes):
            host.stop(run)


def main():
    if not __debug__:
        raise RuntimeError("Assertions must be enabled")
    os.umask(0o077)
    if Path("/dev/fuse").exists() and os.geteuid()==0:
        address = os.environ.get("IPAAS_SCAN_ADDRESS","192.0.2.1")
        with tempfile.TemporaryDirectory() as folder:
            print("B05_RESULT "+json.dumps(exercise(Path(folder),address)),flush=True)
        return
    kernels = sorted(Path("/boot").glob("vmlinuz*"))+[Path("/usr/local/share/ipaaas/drill-vmlinuz")]
    kernel = os.environ.get("IPAAS_DRILL_KERNEL") or next((p for p in kernels if p.exists()),None)
    if not kernel:
        raise RuntimeError("Set IPAAS_DRILL_KERNEL to the B-03 drill kernel")
    with tempfile.TemporaryDirectory() as folder:
        archive = initramfs(Path(folder), entry="controller_acceptance",
                            extra_programs=("node",), extra_modules=("claim_guest","controller","fleet_ui","fleet_host","controller_acceptance","storage_guest"))
        result = subprocess.run(["qemu-system-x86_64","-machine","accel=tcg","-cpu","max","-m","1400M",
            "-smp","2","-nodefaults","-no-reboot","-display","none","-serial","stdio","-nic","none",
            "-kernel",kernel,"-initrd",archive,"-append","console=ttyS0 quiet panic=-1 rdinit=/init"],
            stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=480,check=True)
        lines = result.stdout.splitlines()
        if not any(line.startswith("B05_RESULT ") for line in lines):
            raise RuntimeError("Guest drill failed\n"+"\n".join(lines[-50:]))
        print(next(line for line in lines if line.startswith("B05_RESULT ")))


if __name__=="__main__":
    main()
