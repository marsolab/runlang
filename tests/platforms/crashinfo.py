#!/usr/bin/env python3
"""Run a Windows program under a minimal debugger and describe its first crash.

  crashinfo.py [--timeout S] PROGRAM [ARGS...]

Prints the exception code and address of the first exception that is not a
breakpoint, the module and file offset that address falls in, the faulting
data address for an access violation, the instruction bytes at the fault, and
(on x86-64) the general registers. Exit status: 0 when the program exits
normally, 1 after a crash, 2 on timeout. Windows only; no debugging tools
are needed, only ctypes.
"""
import argparse
import ctypes
from ctypes import wintypes
import os
import struct
import subprocess
import sys
import time

DEBUG_ONLY_THIS_PROCESS = 0x2
EXCEPTION, CREATE_THREAD, CREATE_PROCESS, EXIT_THREAD, EXIT_PROCESS, LOAD_DLL, UNLOAD_DLL, OUTPUT_STRING = 1, 2, 3, 4, 5, 6, 7, 8
DBG_CONTINUE, DBG_EXCEPTION_NOT_HANDLED = 0x10002, 0x80010001
IGNORED = {0x80000003, 0x4000001F, 0x406D1388}  # breakpoint, WOW64 breakpoint, thread name
CONTEXT_AMD64_FULL = 0x10000B
X64 = ("Rax", 0x78), ("Rcx", 0x80), ("Rdx", 0x88), ("Rbx", 0x90), ("Rsp", 0x98), ("Rbp", 0xA0), ("Rsi", 0xA8), ("Rdi", 0xB0), \
      ("R8", 0xB8), ("R9", 0xC0), ("R10", 0xC8), ("R11", 0xD0), ("R12", 0xD8), ("R13", 0xE0), ("R14", 0xE8), ("R15", 0xF0), ("Rip", 0xF8)


class ExceptionRecord(ctypes.Structure):
    pass


ExceptionRecord._fields_ = [("code", wintypes.DWORD), ("flags", wintypes.DWORD), ("record", ctypes.c_void_p),
                            ("address", ctypes.c_void_p), ("count", wintypes.DWORD), ("pad", wintypes.DWORD),
                            ("info", ctypes.c_uint64 * 15)]


class DebugEvent(ctypes.Structure):
    _fields_ = [("code", wintypes.DWORD), ("pid", wintypes.DWORD), ("tid", wintypes.DWORD), ("pad", wintypes.DWORD),
                ("u", ctypes.c_byte * 160)]


def mapped_name(process, module):
    """The file behind a loaded module (DLLs arrive without a name in the debug event)."""
    if module[1] != "dll":
        return module[1]
    name = ctypes.create_unicode_buffer(520)
    psapi = ctypes.WinDLL("psapi")
    psapi.GetMappedFileNameW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD]
    return name.value if psapi.GetMappedFileNameW(process, ctypes.c_void_p(module[0]), name, 520) else "dll"


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--timeout", type=float, default=60)
    cli.add_argument("program", nargs=argparse.REMAINDER)
    args = cli.parse_args()
    if os.name != "nt":
        print("crashinfo.py needs Windows", file=sys.stderr)
        return 2
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenThread.restype = wintypes.HANDLE
    k32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.GetThreadContext.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    k32.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
    k32.WaitForDebugEvent.argtypes = [ctypes.POINTER(DebugEvent), wintypes.DWORD]
    k32.ContinueDebugEvent.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
    proc = subprocess.Popen(args.program, creationflags=DEBUG_ONLY_THIS_PROCESS, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT)
    modules = []  # (base, path)
    deadline = time.time() + args.timeout
    event, crashed, status, firsts = DebugEvent(), False, 0, 0
    process_handle = None
    while True:
        if time.time() > deadline:
            proc.kill()
            print(f"timeout after {args.timeout}s")
            return 2
        if not k32.WaitForDebugEvent(ctypes.byref(event), 500):
            continue
        cont = DBG_CONTINUE
        u = bytes(event.u)
        if event.code == CREATE_PROCESS:
            # CREATE_PROCESS_DEBUG_INFO: hFile, hProcess, hThread, lpBaseOfImage
            _, process_handle, _, base = struct.unpack_from("<QQQQ", u)
            modules.append((base, os.path.abspath(args.program[0])))
        elif event.code == LOAD_DLL:
            _, base = struct.unpack_from("<QQ", u)
            modules.append((base, "dll"))
        elif event.code == EXCEPTION:
            code, flags, _, address, count = struct.unpack_from("<IIQQI", u)
            first_chance = u[152] != 0  # EXCEPTION_DEBUG_INFO.dwFirstChance follows the record
            if code in IGNORED:
                pass
            elif first_chance:
                # The program may handle it (guard-page stack growth, for instance).
                firsts += 1
                if firsts <= 8:
                    print(f"first-chance exception {code:#x} at {address:#x}")
                cont = DBG_EXCEPTION_NOT_HANDLED
            else:
                info = struct.unpack_from("<15Q", u, 32)
                names = {0xC0000005: "ACCESS_VIOLATION", 0xC000001D: "ILLEGAL_INSTRUCTION", 0xC00000FD: "STACK_OVERFLOW",
                         0xC0000094: "INT_DIVIDE_BY_ZERO", 0xC0000409: "STACK_BUFFER_OVERRUN", 0xC000008C: "ARRAY_BOUNDS",
                         0x80000002: "DATATYPE_MISALIGNMENT"}
                print(f"unhandled exception {code:#x} {names.get(code, '')} at {address:#x} thread {event.tid}"
                      f" after {firsts} first-chance exceptions")
                owner = max((m for m in modules if m[0] <= address), default=None, key=lambda m: m[0])
                if owner:
                    print(f"  module {mapped_name(process_handle, owner)} base {owner[0]:#x} offset {address - owner[0]:#x}")
                if code == 0xC0000005 and count >= 2:
                    print(f"  {['read', 'write', 'execute'][min(info[0], 2)]} of {info[1]:#x}")
                buf = (ctypes.c_ubyte * 24)()
                if k32.ReadProcessMemory(process_handle, ctypes.c_void_p(address), buf, 24, None):
                    print("  bytes at fault:", bytes(buf).hex(" "))
                if ctypes.sizeof(ctypes.c_void_p) == 8 and os.environ.get("PROCESSOR_ARCHITECTURE", "").upper() == "AMD64":
                    thread = k32.OpenThread(0x1FFFFF, False, event.tid)
                    raw = ctypes.create_string_buffer(1232 + 16)
                    aligned = (ctypes.addressof(raw) + 15) & ~15
                    struct.pack_into("<I", (ctypes.c_char * 4).from_address(aligned + 0x30), 0, CONTEXT_AMD64_FULL)
                    if k32.GetThreadContext(thread, ctypes.c_void_p(aligned)):
                        regs = ctypes.string_at(aligned, 1232)
                        print("  " + " ".join(f"{n}={struct.unpack_from('<Q', regs, o)[0]:#x}" for n, o in X64))
                crashed = True
                proc.kill()
                cont = DBG_EXCEPTION_NOT_HANDLED
        elif event.code == EXIT_PROCESS:
            status = struct.unpack_from("<I", u)[0]
            k32.ContinueDebugEvent(event.pid, event.tid, DBG_CONTINUE)
            break
        k32.ContinueDebugEvent(event.pid, event.tid, cont)
        if crashed:
            break
    try:
        out = proc.stdout.read().decode(errors="replace") if proc.poll() is not None else ""
    except OSError:
        out = ""
    print("program output:", repr(out[:400]))
    if not crashed:
        print(f"exited with status {status:#x}")
    return 1 if crashed or status else 0


if __name__ == "__main__":
    sys.exit(main())
