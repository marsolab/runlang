#ifdef _WIN32
#define _CRT_RAND_S
#endif
#include "run_os.h"

#include "run_map.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#ifdef _WIN32
#include <direct.h>
#include <windows.h>
#else
#include <dirent.h>
#include <fcntl.h>
#include <unistd.h>
#endif

#if defined(__APPLE__)
#include <TargetConditionals.h>
#if !TARGET_OS_IPHONE
#include <sys/random.h>
#endif
#elif defined(__linux__)
#include <sys/syscall.h>
#endif

/* A successful call fills all len bytes from the system CSPRNG. */
static bool secure_random_bytes(unsigned char *out, size_t len) {
    while (len > 0) {
        size_t n;
#if defined(_WIN32)
        unsigned int word;
        if (rand_s(&word) != 0)
            return false;
        n = len < sizeof(word) ? len : sizeof(word);
        memcpy(out, &word, n);
#elif defined(__linux__) && defined(SYS_getrandom)
        /* Also works with libc versions predating the getrandom wrapper. */
        ssize_t count = syscall(SYS_getrandom, out, len, 0);
        if (count < 0 && errno == EINTR)
            continue;
        if (count <= 0)
            return false;
        n = (size_t)count;
#elif defined(__APPLE__) && TARGET_OS_IPHONE
        arc4random_buf(out, len);
        return true;
#elif defined(__APPLE__) || defined(__OpenBSD__) || defined(__FreeBSD__) || defined(__wasi__)
        n = len < 256 ? len : 256;
        if (getentropy(out, n) != 0) {
            if (errno == EINTR)
                continue;
            return false;
        }
#else
        (void)out;
        return false;
#endif
        out += n;
        len -= n;
    }
    return true;
}

run_err_void run_os_fill_random(run_slice_t buf) {
    if (buf.len && buf.read_only)
        return (run_err_void){.is_error = true,
                              .error_msg = run_string_from_cstr("invalidArgument")};
    if (buf.len && !secure_random_bytes(run_slice_get_mut(&buf, 0), buf.len))
        return (run_err_void){.is_error = true, .error_msg = run_string_from_cstr("readFailed")};
    return (run_err_void){0};
}

static int process_argc;
static char **process_argv;

void run_os_init_args(int argc, char **argv) {
    process_argc = argc;
    process_argv = argv;
}

run_slice_t run_os_args(void) {
    run_slice_t args = run_slice_new(sizeof(run_string_t), (size_t)process_argc);
    for (int i = 0; i < process_argc; ++i) {
        run_string_t arg = run_string_from_cstr(process_argv[i]);
        run_slice_append(&args, &arg);
    }
    return args;
}

_Noreturn void run_os_exit(int64_t status) {
    fflush(NULL);
    _Exit((unsigned char)status);
}

/* Run strings carry a length and may contain NUL or lack a terminator. */
static char *copy_path(run_string_t path) {
    if (path.len == 0 || path.len >= PTRDIFF_MAX || memchr(path.ptr, 0, path.len)) {
        errno = EINVAL;
        return NULL;
    }
    char *name = malloc(path.len + 1);
    if (!name) {
        errno = ENOMEM;
        return NULL;
    }
    memcpy(name, path.ptr, path.len);
    name[path.len] = 0;
    return name;
}

static FILE *open_path(run_string_t path, const char *mode) {
    char *name = copy_path(path);
    if (!name)
        return NULL;
    FILE *file = fopen(name, mode);
    int saved_errno = errno;
    free(name);
    errno = saved_errno;
    return file;
}

/* Error messages can outlive the call or cross green threads. */
static run_string_t file_error(int code) {
    const char *message;
    switch (code) {
    case EINVAL:
        message = "invalid file path";
        break;
    case ENOENT:
        message = "file not found";
        break;
    case EACCES:
        message = "permission denied";
        break;
    case EISDIR:
        message = "is a directory";
        break;
    case ENOTDIR:
        message = "not a directory";
        break;
    case ENOSPC:
        message = "no space left on device";
        break;
    case ENOMEM:
        message = "out of memory";
        break;
    case EFBIG:
        message = "file too large";
        break;
    default:
        message = "file I/O failed";
        break;
    }
    return run_string_from_cstr(message);
}

run_err_run_slice_t run_os_read_file(run_string_t path) {
    FILE *file = open_path(path, "rb");
    if (!file)
        return (run_err_run_slice_t){.is_error = true, .error_msg = file_error(errno)};

    /* Read to EOF, including streams and files whose reported size is zero. */
    size_t capacity = 0;
    size_t len = 0;
    uint8_t *buffer = NULL;
    int error = 0;
    for (;;) {
        if (len == capacity) {
            if (capacity > PTRDIFF_MAX / 2) {
                error = EFBIG;
                break;
            }
            capacity = capacity ? 2 * capacity : 8192;
            uint8_t *grown = realloc(buffer, capacity);
            if (!grown) {
                error = ENOMEM;
                break;
            }
            buffer = grown;
        }
        size_t count = fread(buffer + len, 1, capacity - len, file);
        len += count;
        if (ferror(file)) {
            error = errno ? errno : EIO;
            break;
        }
        if (feof(file))
            break;
    }
    if (fclose(file) != 0 && !error)
        error = errno;
    run_err_run_slice_t result = {0};
    if (error) {
        result.is_error = true;
        result.error_msg = file_error(error);
    } else {
        result.value = run_slice_new(sizeof(uint8_t), len);
        if (len)
            memcpy(result.value.ptr, buffer, len);
        result.value.len = len;
    }
    free(buffer);
    return result;
}

static run_err_void write_and_close(FILE *file, run_string_t data) {
    int error = 0;
    if (data.len && fwrite(data.ptr, 1, data.len, file) != data.len)
        error = errno ? errno : EIO;
    if (fclose(file) != 0 && !error)
        error = errno;
    if (error)
        return (run_err_void){.is_error = true, .error_msg = file_error(error)};
    return (run_err_void){0};
}

run_err_void run_os_write_string(run_string_t path, run_string_t data) {
    FILE *file = open_path(path, "wb");
    if (!file)
        return (run_err_void){.is_error = true, .error_msg = file_error(errno)};

    return write_and_close(file, data);
}

run_err_void run_os_write_file(run_string_t path, run_slice_t data) {
    const char *bytes = data.len ? run_slice_get(&data, 0) : NULL;
    return run_os_write_string(path, run_string_from_parts(bytes, data.len));
}

bool run_os_is_file(run_string_t path) {
    char *name = copy_path(path);
    struct stat st;
    bool regular = name && stat(name, &st) == 0 && S_ISREG(st.st_mode);
    free(name);
    return regular;
}

static int compare_names(const void *a, const void *b) {
    return strcmp(((const run_string_t *)a)->ptr, ((const run_string_t *)b)->ptr);
}

static int append_name(run_slice_t *names, const char *name) {
    char *copy = strdup(name);
    if (!copy)
        return ENOMEM;
    run_string_t entry = run_string_from_cstr(copy);
    run_slice_append(names, &entry);
    return 0;
}

static int list_names(const char *path, run_slice_t *names, bool directories) {
#ifdef _WIN32
    WIN32_FIND_DATAA entry;
    char *pattern = malloc(strlen(path) + 3);
    if (!pattern)
        return ENOMEM;
    sprintf(pattern, "%s/*", path);
    HANDLE it = FindFirstFileA(pattern, &entry);
    free(pattern);
    if (it == INVALID_HANDLE_VALUE) {
        DWORD error = GetLastError();
        if (error == ERROR_FILE_NOT_FOUND)
            return 0;
        return error == ERROR_PATH_NOT_FOUND ? ENOENT : EACCES;
    }
    int error = 0;
    do {
        if (strcmp(entry.cFileName, ".") && strcmp(entry.cFileName, "..") &&
            !(entry.dwFileAttributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DEVICE)) &&
            ((entry.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0) == directories)
            error = append_name(names, entry.cFileName);
    } while (!error && FindNextFileA(it, &entry));
    if (!error && GetLastError() != ERROR_NO_MORE_FILES)
        error = EIO;
    FindClose(it);
#else
    DIR *dir = opendir(path);
    if (!dir)
        return errno;
    int error = 0;
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(dir);
        if (!entry) {
            error = errno;
            break;
        }
        if (!strcmp(entry->d_name, ".") || !strcmp(entry->d_name, ".."))
            continue;
        struct stat st;
        if (fstatat(dirfd(dir), entry->d_name, &st, AT_SYMLINK_NOFOLLOW) != 0) {
            error = errno;
            break;
        }
        if (directories ? S_ISDIR(st.st_mode) : S_ISREG(st.st_mode)) {
            error = append_name(names, entry->d_name);
            if (error != 0)
                break;
        }
    }
    if (closedir(dir) != 0 && !error)
        error = errno;
#endif
    return error;
}

static run_err_run_slice_t read_dir_names(run_string_t path, bool directories) {
    char *name = copy_path(path);
    if (!name)
        return (run_err_run_slice_t){.is_error = true, .error_msg = file_error(errno)};
    run_slice_t names = run_slice_new(sizeof(run_string_t), 0);
    int error = list_names(name, &names, directories);
    free(name);
    if (error) {
        for (size_t i = 0; i < names.len; ++i)
            free((void *)((run_string_t *)names.ptr)[i].ptr);
        run_slice_drop(&names);
        return (run_err_run_slice_t){.is_error = true, .error_msg = file_error(error)};
    }
    if (names.len > 1)
        qsort(names.ptr, names.len, sizeof(run_string_t), compare_names);
    return (run_err_run_slice_t){.value = names};
}

run_err_run_slice_t run_os_read_dir_file_names(run_string_t path) {
    return read_dir_names(path, false);
}

run_err_run_slice_t run_os_read_dir_directory_names(run_string_t path) {
    return read_dir_names(path, true);
}

run_err_run_string_t run_os_cwd(void) {
#ifdef _WIN32
    char *path = _getcwd(NULL, 0);
#else
    char *path = getcwd(NULL, 0);
#endif
    if (!path)
        return (run_err_run_string_t){.is_error = true, .error_msg = file_error(errno)};
    return (run_err_run_string_t){.value = run_string_from_cstr(path)};
}

run_err_void run_os_mkdir(run_string_t path) {
    char *name = copy_path(path);
    if (!name)
        return (run_err_void){.is_error = true, .error_msg = file_error(errno)};
#ifdef _WIN32
    int rc = _mkdir(name);
#else
    int rc = mkdir(name, 0755);
#endif
    int error = rc == 0 ? 0 : errno;
    free(name);
    if (error == EEXIST)
        return (run_err_void){.is_error = true,
                              .error_msg = run_string_from_cstr("already exists")};
    if (error)
        return (run_err_void){.is_error = true, .error_msg = file_error(error)};
    return (run_err_void){0};
}

int64_t run_os_monotonic_millis(void) {
#ifdef _WIN32
    return (int64_t)GetTickCount64();
#else
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0)
        return 0;
    return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
#endif
}

run_err_void run_os_remove(run_string_t path) {
    char *name = copy_path(path);
    if (!name)
        return (run_err_void){.is_error = true, .error_msg = file_error(errno)};
    int error = remove(name) == 0 ? 0 : errno;
#ifdef _WIN32
    // The MSVCRT remove() call only unlinks files. Run also accepts empty directories.
    if (error && _rmdir(name) == 0)
        error = 0;
#endif
    free(name);
    if (error)
        return (run_err_void){.is_error = true, .error_msg = file_error(error)};
    return (run_err_void){0};
}

static run_err_run_string_t write_temp_in(const char *dir, run_string_t data) {
#ifdef _WIN32
    char path[MAX_PATH + 1];
    if (!GetTempFileNameA(dir, "run", 0, path))
        return (run_err_run_string_t){.is_error = true, .error_msg = file_error(EIO)};
    char *name = strdup(path);
    if (!name) {
        remove(path);
        return (run_err_run_string_t){.is_error = true, .error_msg = file_error(ENOMEM)};
    }
    FILE *file = fopen(name, "wb");
#else
    char *name = malloc(strlen(dir) + sizeof("/runc1-XXXXXX"));
    if (!name)
        return (run_err_run_string_t){.is_error = true, .error_msg = file_error(ENOMEM)};
    sprintf(name, "%s/runc1-XXXXXX", dir);
#ifdef __wasi__
    // WASI libc has no mkstemp. Create exclusively in the supplied preopen.
    const char *digits = "abcdefghijklmnopqrstuvwxyz0123456789";
    char *suffix = name + strlen(name) - 6;
    int fd;
    do {
        for (size_t i = 0; i < 6; ++i)
            suffix[i] = digits[arc4random_uniform(36)];
        fd = open(name, O_CREAT | O_EXCL | O_RDWR, 0600);
    } while (fd < 0 && errno == EEXIST);
#else
    int fd = mkstemp(name);
#endif
    if (fd < 0) {
        int error = errno;
        free(name);
        return (run_err_run_string_t){.is_error = true, .error_msg = file_error(error)};
    }
    FILE *file = fdopen(fd, "wb");
#endif
    run_err_void result;
    if (!file) {
        result = (run_err_void){.is_error = true, .error_msg = file_error(errno)};
#ifndef _WIN32
        close(fd);
#endif
    } else {
        result = write_and_close(file, data);
    }
    if (result.is_error) {
        remove(name);
        free(name);
        return (run_err_run_string_t){.is_error = true, .error_msg = result.error_msg};
    }
    return (run_err_run_string_t){.value = run_string_from_cstr(name)};
}

run_err_run_string_t run_os_write_temp_file(run_string_t data) {
#ifdef _WIN32
    char dir[MAX_PATH + 1];
    DWORD n = GetTempPathA(sizeof(dir), dir);
    if (!n || n >= sizeof(dir))
        return (run_err_run_string_t){.is_error = true, .error_msg = file_error(EIO)};
#else
    const char *dir = getenv("TMPDIR");
    if (!dir || !*dir) {
#ifdef __wasi__
        return (run_err_run_string_t){
            .is_error = true,
            .error_msg = run_string_from_cstr("set TMPDIR to a preopened directory")};
#else
        dir = "/tmp";
#endif
    }
#endif
    return write_temp_in(dir, data);
}

/* An existing file is identified by volume and file ID. A prospective file is
 * identified by its parent's ID and its basename, so symlinked parents work
 * even before the output exists. A dangling final symlink is never a new name. */
typedef struct {
    uint64_t volume, number;
    const char *leaf;
} file_identity_t;

static int get_identity(const char *name, bool directory, file_identity_t *id) {
#ifdef _WIN32
    HANDLE h = CreateFileA(name, 0, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL,
                           OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, NULL);
    if (h == INVALID_HANDLE_VALUE) {
        DWORD error = GetLastError();
        return error == ERROR_FILE_NOT_FOUND || error == ERROR_PATH_NOT_FOUND ? ENOENT : EACCES;
    }
    BY_HANDLE_FILE_INFORMATION st;
    bool ok = GetFileInformationByHandle(h, &st) && GetFileType(h) == FILE_TYPE_DISK;
    CloseHandle(h);
    if (!ok)
        return EIO;
    if (!!(st.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != directory)
        return directory ? ENOTDIR : EISDIR;
    id->volume = st.dwVolumeSerialNumber;
    id->number = ((uint64_t)st.nFileIndexHigh << 32) | st.nFileIndexLow;
#else
    struct stat st;
    if (stat(name, &st) != 0)
        return errno;
    if (directory && !S_ISDIR(st.st_mode))
        return ENOTDIR;
    if (!directory && !S_ISREG(st.st_mode))
        return S_ISDIR(st.st_mode) ? EISDIR : EINVAL;
    id->volume = st.st_dev;
    id->number = st.st_ino;
#endif
    return 0;
}

static int identify_path(char *name, file_identity_t *id) {
    int error = get_identity(name, false, id);
    if (error != ENOENT)
        return error;
#ifdef _WIN32
    if (GetFileAttributesA(name) != INVALID_FILE_ATTRIBUTES)
        return EINVAL;
#else
    struct stat link;
    if (lstat(name, &link) == 0)
        return EINVAL;
    if (errno != ENOENT)
        return errno;
#endif
    char *leaf = strrchr(name, '/');
#ifdef _WIN32
    char *backslash = strrchr(name, '\\');
    if (backslash && (!leaf || backslash > leaf))
        leaf = backslash;
    if (!leaf && name[1] == ':')
        leaf = name + 1;
#endif
    id->leaf = leaf ? leaf + 1 : name;
    if (!*id->leaf)
        return EINVAL;
    if (!leaf)
        return get_identity(".", true, id);
    /* Retain the separator for filesystem roots, including Windows drives. */
    char saved = leaf[1];
    leaf[1] = 0;
    error = get_identity(name, true, id);
    leaf[1] = saved;
    return error;
}

run_err_void run_os_require_distinct_files(run_string_t a, run_string_t b) {
    char *first = copy_path(a);
    if (!first)
        return (run_err_void){.is_error = true, .error_msg = file_error(errno)};
    char *second = copy_path(b);
    file_identity_t left = {0}, right = {0};
    int error = second ? identify_path(first, &left) : errno;
    if (!error)
        error = identify_path(second, &right);
    bool same = !error && left.volume == right.volume && left.number == right.number;
    if (same && (left.leaf || right.leaf)) {
        same = left.leaf && right.leaf;
        if (same) {
#if defined(_WIN32)
            same = _stricmp(left.leaf, right.leaf) == 0;
#elif defined(__APPLE__)
            same = strcasecmp(left.leaf, right.leaf) == 0;
#else
            same = strcmp(left.leaf, right.leaf) == 0;
#endif
        }
    }
    free(first);
    free(second);
    if (error)
        return (run_err_void){.is_error = true, .error_msg = file_error(error)};
    if (same)
        return (run_err_void){.is_error = true,
                              .error_msg =
                                  run_string_from_cstr("output collides with another build path")};
    return (run_err_void){0};
}

// Stable native inputs keep debug maps and linker build IDs reproducible.
// Publish a complete file once. Compare all bytes on a hash hit, including
// after losing a race to another compiler.
static char *cache_directory(void) {
    const char *base = getenv("ZIG_GLOBAL_CACHE_DIR");
    if (!base || !*base)
        base = getenv("XDG_CACHE_HOME");
    const char *suffix = "/runlang/generated";
    if (!base || !*base) {
        base = getenv("HOME");
        suffix = "/.cache/runlang/generated";
    }
    if (!base || !*base) {
        base = ".zig-cache";
        suffix = "/runlang/generated";
    }
    char *path = malloc(strlen(base) + strlen(suffix) + 1);
    if (path)
        sprintf(path, "%s%s", base, suffix);
    return path;
}

static int create_cache_directory(char *path) {
    for (char *p = path;; ++p) {
        if (*p == '/' || *p == 0) {
            char separator = *p;
            *p = 0;
            struct stat st;
            int error = 0;
            if (*path && stat(path, &st) != 0) {
#ifdef _WIN32
                if (_mkdir(path) != 0 && errno != EEXIST)
#else
                if (mkdir(path, 0700) != 0 && errno != EEXIST)
#endif
                    error = errno;
            }
            *p = separator;
            if (error || !separator)
                return error;
        }
    }
}

static bool stream_matches(FILE *file, run_string_t content) {
    char buf[8192];
    size_t n;
    size_t pos = 0;
    while ((n = fread(buf, 1, sizeof(buf), file)) != 0) {
        if (n > content.len - pos || memcmp(buf, content.ptr + pos, n) != 0)
            return false;
        pos += n;
    }
    return !ferror(file) && pos == content.len;
}

run_err_run_string_t run_os_cache_native_input(run_string_t content, bool assembly) {
    char *dir = cache_directory();
    int error = dir ? create_cache_directory(dir) : ENOMEM;
    char *name = NULL;
    if (!error) {
        name = malloc(strlen(dir) + 64);
        if (!name)
            error = ENOMEM;
    }
    unsigned long long hash = run_hash_string(&content, sizeof(content));
    unsigned int collision = 0;
    while (!error) {
        sprintf(name, "%s/%016llx-%u.%s", dir, hash, collision, assembly ? "S" : "c");
        // Only regular files published in this directory are valid candidates.
#ifdef _WIN32
        DWORD attr = GetFileAttributesA(name);
        if (attr != INVALID_FILE_ATTRIBUTES &&
            (attr &
             (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_DEVICE))) {
            error = EINVAL;
            break;
        }
#else
        struct stat st;
        if (lstat(name, &st) == 0 && !S_ISREG(st.st_mode)) {
            error = EINVAL;
            break;
        }
#endif
        FILE *existing = fopen(name, "rb");
        if (existing) {
            bool match = stream_matches(existing, content);
            if (ferror(existing))
                error = EIO;
            fclose(existing);
            if (match)
                break;
            ++collision;
            continue;
        }
        if (errno != ENOENT) {
            error = errno;
            break;
        }
        run_err_run_string_t tmp = write_temp_in(dir, content);
        if (tmp.is_error) {
            free(name);
            free(dir);
            return tmp;
        }
#ifdef _WIN32
        bool won = MoveFileA(tmp.value.ptr, name) != 0;
        if (!won && GetLastError() != ERROR_ALREADY_EXISTS && GetLastError() != ERROR_FILE_EXISTS)
            error = EIO;
#else
        bool won = link(tmp.value.ptr, name) == 0;
        if (!won && errno != EEXIST)
            error = errno;
#endif
        remove(tmp.value.ptr);
        free((void *)tmp.value.ptr);
        if (won)
            break;
        // Verify the concurrent publisher's bytes before reusing its path.
    }
    free(dir);
    if (error) {
        free(name);
        return (run_err_run_string_t){.is_error = true, .error_msg = file_error(error)};
    }
    return (run_err_run_string_t){.value = run_string_from_cstr(name)};
}

run_err_void run_os_require_outside_cache(run_string_t path) {
    char *dir = cache_directory();
    file_identity_t cache = {0};
    int error = dir ? get_identity(dir, true, &cache) : ENOMEM;
    free(dir);
    if (error == ENOENT)
        return (run_err_void){0};
    char *name = copy_path(path);
    if (!error && !name)
        error = errno;
    if (!error) {
        char *resolved = NULL;
#ifdef _WIN32
        resolved = _fullpath(NULL, name, 0);
#else
        resolved = realpath(name, NULL);
#endif
        char *dest = resolved ? resolved : name;
        char *leaf = strrchr(dest, '/');
#ifdef _WIN32
        char *back = strrchr(dest, '\\');
        if (back && (!leaf || back > leaf))
            leaf = back;
#endif
        if (leaf)
            leaf[1] = 0;
        file_identity_t parent = {0};
        error = get_identity(leaf ? dest : ".", true, &parent);
        free(resolved);
        if (!error && cache.volume == parent.volume && cache.number == parent.number) {
            free(name);
            return (run_err_void){
                .is_error = true,
                .error_msg = run_string_from_cstr("output path is inside the compiler cache")};
        }
    }
    free(name);
    return error ? (run_err_void){.is_error = true, .error_msg = file_error(error)}
                 : (run_err_void){0};
}
