"""Single-threaded Linux verifier worker. Refuse to run without kernel filtering."""
import ctypes as c
import errno
import os
import resource


def confine():
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    resource.setrlimit(resource.RLIMIT_CPU,(30,35))
    resource.setrlimit(resource.RLIMIT_AS,(768<<20,768<<20))
    os.closerange(3,resource.getrlimit(resource.RLIMIT_NOFILE)[0])
    lib = c.CDLL('libseccomp.so.2')
    lib.seccomp_init.argtypes = [c.c_uint32]
    lib.seccomp_init.restype = c.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [c.c_char_p]
    lib.seccomp_rule_add.argtypes = [c.c_void_p,c.c_uint32,c.c_int,c.c_uint]
    lib.seccomp_load.argtypes = [c.c_void_p]
    lib.seccomp_release.argtypes = [c.c_void_p]
    ctx = lib.seccomp_init(0x7fff0000)  # SCMP_ACT_ALLOW
    if not ctx:
        raise RuntimeError('seccomp initialization')
    try:
        for name in ('socket','socketpair','connect','bind','listen','accept','accept4',
                     'sendto','sendmsg','sendmmsg','execve','execveat','clone','clone3',
                     'ptrace','io_uring_setup','io_uring_enter'):
            number = lib.seccomp_syscall_resolve_name(name.encode())
            if number < 0 or lib.seccomp_rule_add(ctx,0x50000 | errno.EPERM,number,0):
                raise RuntimeError('cannot restrict '+name)
        if lib.seccomp_load(ctx):
            raise RuntimeError('filter activation')
    finally:
        lib.seccomp_release(ctx)
