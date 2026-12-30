"""Check the native backend's platform bindings against the host SDK.

Developer oracle only. Bootstrap and application builds never execute this
script, read headers, or consume any object files made by it.
"""
import argparse
from pathlib import Path
import os
import platform
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]
HEADERS = """stdint.h stddef.h inttypes.h stdio.h limits.h stdlib.h float.h errno.h
time.h pthread.h fcntl.h sys/stat.h sys/mman.h sys/types.h signal.h unistd.h
dirent.h langinfo.h locale.h dlfcn.h spawn.h"""
DARWIN_HEADERS = "sys/event.h os/lock.h TargetConditionals.h libunwind.h"
VALUES = """AT_SYMLINK_NOFOLLOW CLOCK_MONOTONIC CLOCK_REALTIME DT_DIR DT_LNK DT_REG
EACCES EEXIST EFBIG EILSEQ EINTR EINVAL EIO EISDIR ENOENT ENOEXEC ENOMEM ENOSPC
ENOTDIR ENOTSUP EPERM ETIMEDOUT FD_CLOEXEC F_DUPFD_CLOEXEC F_SETFD F_SETFL
MADV_DONTNEED MADV_FREE MAP_ANONYMOUS MAP_PRIVATE O_CLOEXEC O_CREAT O_EXCL
O_NONBLOCK O_RDWR O_WRONLY PROT_NONE PROT_READ PROT_WRITE PTRDIFF_MAX RADIXCHAR
SA_ONSTACK SA_RESTART SA_SIGINFO SIGALRM SIGBUS SIGCHLD SIGCONT SIGHUP SIGINT
SIGPIPE SIGQUIT SIGSEGV SIGSTKSZ SIGTERM SIGTRAP SIGTSTP SIGURG SIGUSR1 SIGUSR2
SIG_BLOCK SIG_UNBLOCK SS_DISABLE STDERR_FILENO UINT64_MAX UNW_REG_IP X_OK
_SC_NPROCESSORS_ONLN _SC_PAGESIZE S_IFMT S_IFDIR S_IFLNK S_IFREG S_IFSOCK
S_IFIFO S_IFBLK S_IFCHR"""
DARWIN_VALUES = """EVFILT_READ EVFILT_USER EVFILT_WRITE EV_ADD EV_CLEAR EV_DELETE
EV_ONESHOT NOTE_TRIGGER"""
TYPES = {
    'pthread_mutex_t': '', 'pthread_cond_t': '', 'pthread_condattr_t': '',
    'max_align_t': '', 'unw_context_t': '', 'unw_cursor_t': '',
    'siginfo_t': 'si_addr', 'struct_sigaction': 'sa_handler sa_sigaction sa_flags sa_mask',
    'stack_t': 'ss_sp ss_size ss_flags', 'struct_timespec': 'tv_sec tv_nsec',
    'struct_tm': 'tm_gmtoff',
    'struct_dirent': 'd_type d_name', 'struct_stat': 'st_dev st_ino st_mode st_size st_mtime',
    'Dl_info': 'dli_fname dli_sname dli_fbase', 'struct_lconv': 'decimal_point',
}
DARWIN_TYPES = {'struct_kevent': 'ident filter flags fflags udata', 'os_unfair_lock': ''}
SCALARS = """size_t uintptr_t clockid_t pid_t pthread_t pthread_key_t sigset_t unw_word_t
posix_spawn_file_actions_t va_list"""


LINUX_HEADERS = """linux/io_uring.h poll.h sys/epoll.h sys/eventfd.h sys/syscall.h
sys/auxv.h sched.h link.h"""
LINUX_VALUES = """AT_HWCAP CPU_SETSIZE __NR_mbind __NR_set_mempolicy SYS_getrandom
EAGAIN EFD_CLOEXEC EFD_NONBLOCK ENOSYS EOPNOTSUPP EPOLLIN EPOLLONESHOT EPOLLOUT
EPOLL_CLOEXEC EPOLL_CTL_ADD EPOLL_CTL_DEL EPOLL_CTL_MOD IORING_ENTER_GETEVENTS
IORING_FEAT_NODROP IORING_FEAT_SINGLE_MMAP IORING_OFF_CQ_RING IORING_OFF_SQES
IORING_OFF_SQ_RING IORING_OP_POLL_ADD IORING_OP_POLL_REMOVE IORING_SQ_CQ_OVERFLOW
MAP_POPULATE MAP_SHARED POLLIN POLLOUT PT_LOAD SYS_io_uring_enter SYS_io_uring_setup"""
LINUX_TYPES = {
    'sigset_t': '', 'posix_spawn_file_actions_t': '', 'cpu_set_t': '',
    'struct_epoll_event': 'events data', 'epoll_data_t': 'u64',
    'struct_io_sqring_offsets': 'head tail ring_mask flags array',
    'struct_io_cqring_offsets': 'head tail ring_mask cqes',
    'struct_io_uring_params': 'sq_entries cq_entries features sq_off cq_off',
    'struct_io_uring_sqe': 'opcode fd addr poll_events user_data',
    'struct_io_uring_cqe': 'user_data', 'struct_pollfd': 'fd events revents',
    'struct_dl_phdr_info': 'dlpi_addr dlpi_phnum dlpi_phdr',
    'Elf64_Phdr': 'p_type p_vaddr p_memsz',
    'va_list': '',
}


WINDOWS_HEADERS = """stdint.h stddef.h inttypes.h stdio.h limits.h stdlib.h float.h errno.h
windows.h io.h fcntl.h signal.h process.h corecrt_startup.h locale.h"""
WINDOWS_VALUES = """CP_UTF8 CREATE_UNICODE_ENVIRONMENT CSTR_EQUAL DUPLICATE_SAME_ACCESS
EACCES EBADF EEXIST EFBIG EILSEQ EINTR EINVAL EIO EISDIR ENOENT ENOEXEC ENOMEM ENOSPC
ENOTDIR ENOTSUP EPERM ERROR_ACCESS_DENIED ERROR_ALREADY_EXISTS ERROR_BAD_EXE_FORMAT
ERROR_DIRECTORY ERROR_FILE_EXISTS ERROR_FILE_NOT_FOUND ERROR_NO_MORE_FILES
ERROR_PATH_NOT_FOUND ERROR_PIPE_CONNECTED ETIMEDOUT EXCEPTION_ACCESS_VIOLATION
EXCEPTION_CONTINUE_EXECUTION EXCEPTION_CONTINUE_SEARCH EXTENDED_STARTUPINFO_PRESENT
FILE_ATTRIBUTE_DEVICE FILE_ATTRIBUTE_DIRECTORY FILE_ATTRIBUTE_NORMAL FILE_ATTRIBUTE_REPARSE_POINT
FILE_FLAG_BACKUP_SEMANTICS FILE_FLAG_OPEN_REPARSE_POINT FILE_FLAG_OVERLAPPED FILE_READ_ATTRIBUTES
FILE_SHARE_DELETE FILE_SHARE_READ FILE_SHARE_WRITE FILE_TYPE_DISK GENERIC_WRITE
GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS INFINITE INVALID_FILE_ATTRIBUTES MB_ERR_INVALID_CHARS
MEM_COMMIT MEM_DECOMMIT MEM_RELEASE MEM_RESERVE MOVEFILE_REPLACE_EXISTING OPEN_EXISTING
PAGE_NOACCESS PAGE_READONLY PAGE_READWRITE PIPE_ACCESS_INBOUND PIPE_READMODE_BYTE PIPE_TYPE_BYTE
PIPE_WAIT PROC_THREAD_ATTRIBUTE_HANDLE_LIST PTRDIFF_MAX STARTF_USESTDHANDLES STD_ERROR_HANDLE
STD_INPUT_HANDLE STD_OUTPUT_HANDLE TLS_OUT_OF_INDEXES UINT64_MAX WAIT_OBJECT_0 WAIT_TIMEOUT
WC_ERR_INVALID_CHARS WT_EXECUTEDEFAULT _O_BINARY _O_NOINHERIT _O_RDONLY _O_WRONLY
_crt_argv_unexpanded_arguments __USE_MINGW_ANSI_STDIO"""
WINDOWS_TYPES = {
    'struct_timespec': 'tv_sec tv_nsec',
    'DYNAMIC_TIME_ZONE_INFORMATION': 'Bias StandardBias DaylightBias',
    'SYSTEM_INFO': 'dwPageSize dwNumberOfProcessors',
    'max_align_t': '', 'struct_lconv': 'decimal_point', 'SRWLOCK': '', 'CONDITION_VARIABLE': '',
    'EXCEPTION_RECORD': 'ExceptionCode NumberParameters ExceptionInformation',
    'EXCEPTION_POINTERS': 'ExceptionRecord', 'FILETIME': 'dwHighDateTime dwLowDateTime',
    'LARGE_INTEGER': 'QuadPart',
    'BY_HANDLE_FILE_INFORMATION': 'dwVolumeSerialNumber nFileIndexHigh nFileIndexLow nFileSizeHigh '
                                  'nFileSizeLow ftLastWriteTime dwFileAttributes',
    'WIN32_FIND_DATAA': 'cFileName dwFileAttributes', 'STARTUPINFOEXW': 'StartupInfo lpAttributeList',
    'STARTUPINFOW': 'cb dwFlags hStdInput hStdOutput hStdError',
    'PROCESS_INFORMATION': 'hThread hProcess dwProcessId',
}
WINDOWS_SCALARS = """size_t uintptr_t intptr_t va_list HANDLE DWORD LONG HMODULE _beginthreadex_proc_type
WAITORTIMERCALLBACK PVECTORED_EXCEPTION_HANDLER LPPROC_THREAD_ATTRIBUTE_LIST wchar_t"""


def read_bindings(command, headers, values, types, scalars, flags=(), pthread=True):
    """Only the test oracle uses headers. Cross probes read constant operands
    from Clang IR so that the target need not run on the development host."""
    labels = []
    source = ['#define _GNU_SOURCE', '#define UNW_LOCAL_ONLY'] if pthread else ['#define WIN32_LEAN_AND_MEAN']
    source.extend(f'#include <{name}>' for name in headers.split())
    source.append('extern void run_probe(long long);' if flags else
                  'void run_probe(long long value) { printf("%lld ", value); }')
    source.append('int main(void) {')

    def emit(label, *args):
        labels.append((label, len(args)))
        source.extend(f'run_probe((long long)({arg}));' for arg in args)

    for name in sorted(values.split()):
        emit(f'const {name}', name)
    if pthread:
        source += ['pthread_mutex_t mutex = PTHREAD_MUTEX_INITIALIZER;', 'uint64_t initial = 0;',
                   '__builtin_memcpy(&initial, &mutex, sizeof(mutex) < 8 ? sizeof(mutex) : 8);']
        emit('const PTHREAD_MUTEX_INITIALIZER', 'initial')
    else:
        emit('const SRWLOCK_INIT', '0')
    for name in sorted(set(scalars) | set(types)):
        ty = name.replace('struct_', 'struct ')
        kind = 'record' if name in types else 'scalar'
        emit(f'{kind} {name}', f'sizeof({ty})', f'_Alignof({ty})')
        for field in types.get(name, '').split():
            # wasi-libc declares a flexible array for the directory entry name.
            width = '-1' if field == 'd_name' and 'wasm32-wasi' in flags else f'sizeof((({ty}*)0)->{field})'
            emit(f'field {name}.{field}', f'offsetof({ty}, {field})', width)
    source.append('return 0; }')
    with tempfile.TemporaryDirectory() as folder:
        src = Path(folder) / 'probe.c'
        src.write_text('\n'.join(source))
        out = Path(folder) / 'probe'
        if flags:
            subprocess.run([*command, *flags, '-O2', '-S', '-emit-llvm', src, '-o', out], check=True)
            results = re.findall(r'call void @run_probe\(i64 (?:noundef )?(-?\d+)\)', out.read_text())
        else:
            subprocess.run([*command, src, '-o', out], check=True)
            results = subprocess.check_output([out], text=True).split()
    if len(results) != sum(n for _, n in labels):
        raise ValueError('an SDK probe did not reduce to a constant')
    rows = []
    at = 0
    for label, n in labels:
        rows.append(label + ' ' + ' '.join(results[at:at+n]) + '\n')
        at += n
    return ''.join(rows)


def probe(cc, arch=None, flags=(), ios=False):
    apple = platform.system() == 'Darwin'
    headers = HEADERS + (' ' + DARWIN_HEADERS if apple else ' ' + LINUX_HEADERS)
    values = VALUES + (' ' + DARWIN_VALUES if apple else ' ' + LINUX_VALUES)
    types = {**TYPES, **(DARWIN_TYPES if apple else LINUX_TYPES)}
    arch = arch or platform.machine()
    scalars = SCALARS.split()
    if apple and arch == 'x86_64':
        types['va_list'] = ''
    if ios:
        headers = headers.replace('libunwind.h', 'unwind.h')
        values = values.replace('UNW_REG_IP', '_URC_NO_REASON _URC_END_OF_STACK')
        scalars.remove('unw_word_t')
        scalars += ['_Unwind_Reason_Code', '_Unwind_Trace_Fn']
        del types['unw_context_t'], types['unw_cursor_t']
    if not apple:
        values = values.replace('UNW_REG_IP', '').replace('SIGSTKSZ', '_SC_SIGSTKSZ')
        scalars.remove('unw_word_t')
        del types['unw_context_t'], types['unw_cursor_t']
    if not apple and arch == 'aarch64':
        headers += ' asm/hwcap.h'
        values += ' HWCAP_ATOMICS'
    return read_bindings([cc], headers, values, types, scalars, flags)


ANDROID = {
    'aarch64-linux-android': 'android-arm64-v8a', 'x86_64-linux-android': 'android-x86_64',
    'arm-linux-androideabi': 'android-armeabi-v7a', 'x86-linux-android': 'android-x86',
}


def android_probe(target):
    import sys
    sys.path.insert(0, str(ROOT / 'tests/native_codegen'))
    from mobile_reference import android_flags
    command, _, _ = android_flags(ANDROID[target], os.environ.get('ANDROID_NDK_HOME'), 29)
    headers = HEADERS + ' ' + LINUX_HEADERS
    values = VALUES.replace('UNW_REG_IP', '') + ' ' + LINUX_VALUES
    types = {**TYPES, **LINUX_TYPES}
    del types['unw_context_t'], types['unw_cursor_t'], types['struct_dl_phdr_info'], types['Elf64_Phdr']
    scalars = SCALARS.split()
    scalars.remove('unw_word_t')
    return read_bindings(command[:1], headers, values, types, scalars, command[1:])


def wasi_probe(zig):
    headers = """stdint.h stddef.h stdlib.h limits.h errno.h unistd.h sys/stat.h
stdio.h pthread.h poll.h dirent.h fcntl.h time.h wasi/api.h"""
    values = """AT_SYMLINK_NOFOLLOW DT_DIR DT_LNK DT_REG EACCES EEXIST EFBIG EILSEQ EINTR EINVAL
EIO EISDIR ENOENT ENOEXEC ENOMEM ENOSPC ENOTDIR ENOTSUP EPERM ETIMEDOUT O_CREAT O_EXCL O_RDWR
POLLIN POLLOUT PTRDIFF_MAX UINT64_MAX _SC_NPROCESSORS_ONLN _SC_PAGESIZE
S_IFMT S_IFDIR S_IFLNK S_IFREG S_IFSOCK S_IFIFO S_IFBLK S_IFCHR"""
    types = {key: TYPES[key] for key in ('pthread_mutex_t', 'pthread_cond_t', 'max_align_t',
                                       'struct_stat', 'struct_dirent', 'struct_timespec')}
    types['struct_pollfd'] = 'fd events revents'
    scalars = ['size_t', 'uintptr_t', 'pthread_t', 'va_list', 'clockid_t']
    return read_bindings([zig, 'cc'], headers, values, types, scalars, ['-target', 'wasm32-wasi'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cc', default='cc')
    parser.add_argument('--zig', default='zig')
    cross = parser.add_mutually_exclusive_group()
    cross.add_argument('--wasi', action='store_true')
    cross.add_argument('--android', choices=ANDROID)
    cross.add_argument('--ios', choices=['aarch64-ios', 'aarch64-ios-simulator', 'x86_64-ios-simulator'])
    cross.add_argument('--apple-arch', choices=['x86_64', 'aarch64'])
    cross.add_argument('--windows-arch', choices=['x86_64', 'aarch64'])
    parser.add_argument('--update', action='store_true')
    args = parser.parse_args()
    arch = {'arm64': 'aarch64'}.get(platform.machine(), platform.machine())
    system = {'Darwin': 'macos', 'Linux': 'linux-gnu'}.get(platform.system())
    if args.wasi:
        arch, system = 'wasm32', 'wasi'
        actual = wasi_probe(args.zig)
    elif args.android:
        arch, system = args.android.split('-', 1)
        actual = android_probe(args.android)
    elif args.windows_arch:
        arch = args.windows_arch
        system = 'windows-gnu'
        actual = read_bindings([args.zig, 'cc'], WINDOWS_HEADERS, WINDOWS_VALUES, WINDOWS_TYPES,
                               WINDOWS_SCALARS.split(), ['-target', f'{arch}-{system}'], pthread=False)
    else:
        flags = []
        if args.apple_arch:
            if system != 'macos':
                parser.error('Apple ABI probes require the Apple SDK')
            arch = args.apple_arch
            flags = ['-arch', 'arm64' if arch == 'aarch64' else arch]
        if args.ios:
            import sys
            sys.path.insert(0, str(ROOT / 'tests/native_codegen'))
            from mobile_reference import ios_flags
            arch, system = args.ios.split('-', 1)
            toolchain, _, _ = ios_flags(system + '-' + arch.replace('aarch64', 'arm64'), '15.0')
            args.cc, *flags = toolchain
        actual = probe(args.cc, arch, flags, ios=bool(args.ios))
    file = ROOT / 'src/runtime/abi' / f'{arch}-{system}.abi'
    if args.update:
        file.write_text(actual)
    elif file.read_text() != actual:
        raise SystemExit(f'{file} differs from the host system ABI')
    print(f'{file.name} matches {len(actual.splitlines())} system ABI entries')


if __name__ == '__main__':
    main()
