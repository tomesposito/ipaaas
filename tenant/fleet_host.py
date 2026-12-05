"""Privilege boundary between the operator console and the local machine launcher."""
from contextlib import contextmanager
import json
from multiprocessing import Process
import os
from pathlib import Path
import socket
import threading
import uuid

from controller import Fleet
from fleet_ui import console


class LifecycleClient:
    def __init__(self, channel):
        self.channel = channel

    def call(self, method, *args):
        self.channel.write(json.dumps([method, args]).encode()+b"\n")
        success, value = json.loads(self.channel.readline())
        if not success:
            error = {"ValueError":ValueError, "PermissionError":PermissionError}.get(value,RuntimeError)
            raise error("Lifecycle operation refused")
        return value

    def step(self, index, run, email):
        return self.call("step", run, index, email)

    def start(self, run):
        return self.call("start", run)

    def stop(self, run):
        return self.call("stop", run)

    def destroy(self, run):
        return self.call("destroy", run)

    def command(self, run, op, generation=0):
        return self.call("command", run, op, generation)

    def recipient(self, run):
        return self.call("recipient", run)

    def resources(self, run):
        return self.call("resources", run)


def host_loop(channel, machines):
    with channel, channel.makefile("rwb", buffering=0) as wire:
        for line in wire:
            try:
                method, args = json.loads(line)
                run, *rest = args
                if str(uuid.UUID(run)) != run:
                    raise ValueError()
                if method == "step":
                    index, email = rest
                    if type(index) is not int or index not in range(6):
                        raise ValueError()
                    result = machines.step(index, run, email)
                elif method == "command":
                    op, generation = rest
                    if op not in ("status","issue","revoke") or type(generation) is not int or generation<0:
                        raise ValueError()
                    result = machines.command(run,op,generation)
                elif method in ("start","stop","destroy","resources","recipient") and not rest:
                    result = getattr(machines, method)(run)
                else:
                    raise PermissionError()
                response = [True,result]
            except Exception as error:
                response = [False,type(error).__name__]
            wire.write(json.dumps(response).encode()+b"\n")


@contextmanager
def operator_console(store, machines, credential):
    if os.geteuid() != 0:
        raise PermissionError("Local launcher needs separate host and controller Unix identities")
    store.mkdir(mode=0o700, exist_ok=True)
    os.chown(store,65534,65534)
    host, console_socket = socket.socketpair()
    with console_socket.makefile("rwb", buffering=0) as channel:
        # Bind before the fork so the parent can hand the address to the operator.
        fleet = Fleet(store,LifecycleClient(channel))
        server = console(fleet, credential)
        def serve():
            host.close()
            os.chdir(store)
            os.setgroups([])
            os.setgid(65534)
            os.setuid(65534)
            # A relative store handle avoids traversal of the launcher's private root.
            fleet.store = Path(".")
            server.serve_forever()
        process = Process(target=serve)
        process.start()
        port = server.server_port
        server.server_close()
        console_socket.close()
        thread = threading.Thread(target=host_loop,args=(host,machines),daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{port}"
        finally:
            process.terminate()
            process.join()
    thread.join()
