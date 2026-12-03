"""Linux x86-64/aarch64 Landlock compiler sandbox for the fixed offline build."""
import ctypes
import errno
import os
from pathlib import Path
import sys


class Rule(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("access", ctypes.c_uint64), ("fd", ctypes.c_int32)]


def checked(result):
    if result < 0:
        raise OSError(ctypes.get_errno(), "Compiler sandbox unavailable")
    return result


def main():
    libc = ctypes.CDLL(None, use_errno=True)
    go = Path(sys.argv[1]).resolve()
    checked(libc.prctl(38, 1, 0, 0, 0))  # no_new_privs
    # ABI 3 handles truncate and cross-directory references.
    if checked(libc.syscall(444,0,0,1)) < 3:
        raise RuntimeError("Landlock ABI 3 required")
    access = (1 << 15) - 1
    ruleset = checked(libc.syscall(444,ctypes.byref(ctypes.c_uint64(access)),8,0))
    for path, rights in [(go.parent.parent,13),(Path.cwd(),access),
                         (Path(os.environ["GOCACHE"]),access),(Path("/dev/null"),6)]:
        fd = os.open(path, os.O_PATH)
        checked(libc.syscall(445,ruleset,1,ctypes.byref(Rule(rights,fd)),0))
        os.close(fd)
    checked(libc.syscall(446,ruleset,0))
    os.close(ruleset)
    # Deny creation of network and Unix sockets, inherited by all compiler children.
    # Load the library before restricting filesystem reads (see module entry).
    ctx = seccomp.seccomp_init(0x7fff0000)
    for name in [b"socket", b"socketpair"]:
        nr = seccomp.seccomp_syscall_resolve_name(name)
        checked(seccomp.seccomp_rule_add(ctx, 0x50000 | errno.EACCES, nr, 0))
    checked(seccomp.seccomp_load(ctx))
    os.execv(go, [str(go), *sys.argv[2:]])


if __name__ == "__main__":
    seccomp = ctypes.CDLL("libseccomp.so.2")
    seccomp.seccomp_init.restype = ctypes.c_void_p
    seccomp.seccomp_rule_add.argtypes = [ctypes.c_void_p,ctypes.c_uint32,ctypes.c_int,ctypes.c_uint]
    seccomp.seccomp_load.argtypes = [ctypes.c_void_p]
    main()
