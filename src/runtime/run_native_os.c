#include "run_native_os.h"

#include "run_exec.h"
#include "run_native_slice.h"
#include "run_native_string.h"
#include "run_native_value.h"
#include "run_os.h"

#include <errno.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#else
#include <dirent.h>
#include <fcntl.h>
#include <sys/stat.h>
#endif

static run_string_t text(int64_t value) {
    return run_string_from_parts(run_native_str_bytes(value), (size_t)run_native_str_len(value));
}

static int64_t tagged(int64_t tag, int64_t kind, int64_t owned) {
    int64_t result = run_native_object_new(2);
    run_native_object_init(result, 0, RUN_NATIVE_WORD, tag);
    run_native_object_init(result, 1, kind, owned);
    return result;
}

static int64_t failure(run_string_t message) {
    return tagged(1, RUN_NATIVE_STRING, run_native_str_from_bytes(message.ptr, message.len));
}

static int64_t void_result(run_err_void r) {
    return r.is_error ? failure(r.error_msg) : tagged(0, RUN_NATIVE_WORD, 0);
}

static int64_t int_result(run_err_int64_t r) {
    return r.is_error ? failure(r.error_msg) : tagged(0, RUN_NATIVE_WORD, r.value);
}

/* cwd, cache, temp paths, directory names and lookPath each transfer a
 * malloc-owned C string. Error messages, in contrast, are borrowed. */
static int64_t take_text(run_string_t s) {
    int64_t result = run_native_str_from_bytes(s.ptr, s.len);
    free((void *)s.ptr);
    return result;
}

static int64_t path_result(run_err_run_string_t r) {
    return r.is_error ? failure(r.error_msg) : tagged(0, RUN_NATIVE_STRING, take_text(r.value));
}

static int64_t bytes_result(run_err_run_slice_t r) {
    if (r.is_error)
        return failure(r.error_msg);
    return tagged(0, RUN_NATIVE_SLICE, run_native_slice_owned(r.value, RUN_NATIVE_SLICE_BYTE));
}

static int64_t names_result(run_err_run_slice_t r) {
    if (r.is_error)
        return failure(r.error_msg);
    int64_t names = run_native_slice_new(RUN_NATIVE_SLICE_STRING, run_slice_len(&r.value));
    for (size_t i = 0; i < r.value.len; ++i) {
        run_string_t *name = run_slice_get(&r.value, i);
        run_native_slice_append_owned(names, take_text(*name));
    }
    run_slice_drop(&r.value);
    return tagged(0, RUN_NATIVE_SLICE, names);
}

int64_t run_native_os_read_file(int64_t path) {
    return bytes_result(run_os_read_file(text(path)));
}

int64_t run_native_os_write_file(int64_t path, int64_t bytes) {
    return void_result(run_os_write_file(text(path), *run_native_slice_ptr(bytes)));
}

int64_t run_native_os_write_string(int64_t path, int64_t value) {
    return void_result(run_os_write_string(text(path), text(value)));
}

int64_t run_native_os_fill_random(int64_t bytes) {
    return void_result(run_os_fill_random(*run_native_slice_ptr(bytes)));
}

int64_t run_native_os_is_file(int64_t path) {
    return run_os_is_file(text(path));
}

int64_t run_native_os_read_dir_file_names(int64_t path) {
    return names_result(run_os_read_dir_file_names(text(path)));
}

int64_t run_native_os_read_dir_directory_names(int64_t path) {
    return names_result(run_os_read_dir_directory_names(text(path)));
}

int64_t run_native_os_cwd(void) {
    return path_result(run_os_cwd());
}

int64_t run_native_os_mkdir(int64_t path) {
    return void_result(run_os_mkdir(text(path)));
}

int64_t run_native_os_remove(int64_t path) {
    return void_result(run_os_remove(text(path)));
}

int64_t run_native_os_write_temp_file(int64_t value) {
    return path_result(run_os_write_temp_file(text(value)));
}

int64_t run_native_os_require_distinct_files(int64_t left, int64_t right) {
    return void_result(run_os_require_distinct_files(text(left), text(right)));
}

int64_t run_native_os_cache_native_input(int64_t value, int64_t assembly) {
    return path_result(run_os_cache_native_input(text(value), assembly != 0));
}

int64_t run_native_os_require_outside_cache(int64_t path) {
    return void_result(run_os_require_outside_cache(text(path)));
}

static void destroy_command(void *ptr) {
    run_exec_free(ptr);
}

/* Cmd's private handle slot is zero for an uninitialized command. A live
 * slot owns a checked resource shared with aliases. Keep using the runtime
 * command calls so blocking operations retain their scheduler transitions. */
static run_exec_handle_t command(int64_t cmd) {
    int64_t handle = run_native_object_get(cmd, 0);
    return run_gen_ref_create(handle ? run_native_object_ptr(handle) : NULL);
}

int64_t run_native_exec_owned_command(int64_t name) {
    int64_t cmd = run_native_object_new(1);
    run_exec_cmd_t *ptr = run_exec_command(text(name));
    if (ptr) {
        int64_t handle = run_native_object_resource(ptr, destroy_command);
        run_native_object_init(cmd, 0, RUN_NATIVE_OBJECT, handle);
    }
    return cmd;
}

int64_t run_native_exec_find_path(int64_t name) {
    return path_result(run_exec_find_path(text(name)));
}

void run_native_exec_cmd_add_arg(int64_t cmd, int64_t arg) {
    run_exec_cmd_add_arg(command(cmd), text(arg));
}

void run_native_exec_cmd_set_dir(int64_t cmd, int64_t dir) {
    run_exec_cmd_set_dir(command(cmd), text(dir));
}

void run_native_exec_cmd_set_env(int64_t cmd, int64_t env) {
    /* A native []string stores handles. The runtime copies borrowed string
     * views into its command before returning. */
    run_exec_handle_t handle = command(cmd);
    run_slice_t *values = run_native_slice_ptr(env);
    run_slice_t entries = run_slice_new(sizeof(run_string_t), (size_t)run_slice_len(values));
    for (size_t i = 0; i < values->len; ++i) {
        run_string_t entry = text(*(const int64_t *)run_slice_get(values, i));
        run_slice_append(&entries, &entry);
    }
    run_exec_cmd_set_env(handle, entries);
    run_slice_drop(&entries);
}

int64_t run_native_exec_cmd_run(int64_t cmd) {
    return void_result(run_exec_cmd_run(command(cmd)));
}

int64_t run_native_exec_cmd_start(int64_t cmd) {
    return void_result(run_exec_cmd_start(command(cmd)));
}

int64_t run_native_exec_cmd_wait(int64_t cmd) {
    return void_result(run_exec_cmd_wait(command(cmd)));
}

int64_t run_native_exec_cmd_output(int64_t cmd) {
    return bytes_result(run_exec_cmd_output(command(cmd)));
}

int64_t run_native_exec_cmd_combined_output(int64_t cmd) {
    return bytes_result(run_exec_cmd_combined_output(command(cmd)));
}

int64_t run_native_exec_cmd_stdin_pipe(int64_t cmd) {
    return int_result(run_exec_cmd_stdin_pipe(command(cmd)));
}

int64_t run_native_exec_cmd_stdout_pipe(int64_t cmd) {
    return int_result(run_exec_cmd_stdout_pipe(command(cmd)));
}

int64_t run_native_exec_cmd_stderr_pipe(int64_t cmd) {
    return int_result(run_exec_cmd_stderr_pipe(command(cmd)));
}

int64_t run_native_exec_cmd_state(int64_t cmd) {
    run_exec_state_t state = run_exec_cmd_state(command(cmd));
    int64_t obj = run_native_object_new(3);
    run_native_object_init(obj, 0, RUN_NATIVE_WORD, state.pid);
    run_native_object_init(obj, 1, RUN_NATIVE_WORD, state.exitCode);
    run_native_object_init(obj, 2, RUN_NATIVE_WORD, state.success);
    return obj;
}

int64_t run_native_exec_cmd_exit_status(int64_t cmd) {
    return run_exec_cmd_exit_status(command(cmd));
}

void run_native_exec_cmd_free(int64_t cmd) {
    int64_t handle = run_native_object_get(cmd, 0);
    if (handle)
        run_native_object_release_resource(handle);
}

/* Metadata is not part of run_os.h's scalar file API. Follow the declaration
 * order of FileMode, FileInfo and DirEntry in stdlib/os/os.run. */
enum file_mode { REGULAR, DIRECTORY, SYMBOLIC_LINK, SOCKET_FILE, PIPE_FILE, DEVICE };

static int64_t metadata_error(int code) {
    const char *message = "file I/O failed";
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
    case ENOTDIR:
        message = "not a directory";
        break;
    case ENOMEM:
        message = "out of memory";
        break;
    default:
        break;
    }
    return failure(run_string_from_cstr(message));
}

static char *metadata_path(int64_t path) {
    run_string_t p = text(path);
    if (!p.len || p.len > PTRDIFF_MAX - 3 || memchr(p.ptr, 0, p.len)) {
        errno = EINVAL;
        return NULL;
    }
    /* Leave space for the Windows directory search suffix. */
    char *s = malloc(p.len + 3);
    if (!s) {
        errno = ENOMEM;
        return NULL;
    }
    memcpy(s, p.ptr, p.len);
    s[p.len] = 0;
    return s;
}

static bool separator(char c) {
#ifdef _WIN32
    if (c == '\\')
        return true;
#endif
    return c == '/';
}

static int64_t base_name(const char *path) {
    size_t end = strlen(path);
    while (end > 1 && separator(path[end - 1]))
        --end;
    size_t start = end;
    while (start && !separator(path[start - 1]))
        --start;
    if (start == end)
        start = 0;
    return run_native_str_from_bytes(path + start, end - start);
}

static int64_t file_info(const char *path, enum file_mode type, int64_t size, int64_t modified) {
    int64_t info = run_native_object_new(5);
    run_native_object_init(info, 0, RUN_NATIVE_STRING, base_name(path));
    run_native_object_init(info, 1, RUN_NATIVE_WORD, size);
    run_native_object_init(info, 2, RUN_NATIVE_WORD, type == DIRECTORY);
    run_native_object_init(info, 3, RUN_NATIVE_OBJECT, tagged(type, RUN_NATIVE_WORD, 0));
    run_native_object_init(info, 4, RUN_NATIVE_WORD, modified);
    return tagged(0, RUN_NATIVE_OBJECT, info);
}

static void append_entry(int64_t entries, const char *name, enum file_mode type) {
    int64_t entry = run_native_object_new(3);
    run_native_object_init(entry, 0, RUN_NATIVE_STRING,
                           run_native_str_from_bytes(name, strlen(name)));
    run_native_object_init(entry, 1, RUN_NATIVE_WORD, type == DIRECTORY);
    run_native_object_init(entry, 2, RUN_NATIVE_OBJECT, tagged(type, RUN_NATIVE_WORD, 0));
    run_native_slice_append_owned(entries, entry);
}

static bool dot_entry(const char *s) {
    return !strcmp(s, ".") || !strcmp(s, "..");
}

#ifdef _WIN32
static int windows_error(DWORD code) {
    switch (code) {
    case ERROR_FILE_NOT_FOUND:
    case ERROR_PATH_NOT_FOUND:
        return ENOENT;
    case ERROR_DIRECTORY:
        return ENOTDIR;
    case ERROR_ACCESS_DENIED:
        return EACCES;
    default:
        return EIO;
    }
}

static enum file_mode file_type(DWORD attrs) {
    if (attrs & FILE_ATTRIBUTE_REPARSE_POINT)
        return SYMBOLIC_LINK;
    if (attrs & FILE_ATTRIBUTE_DIRECTORY)
        return DIRECTORY;
    return attrs & FILE_ATTRIBUTE_DEVICE ? DEVICE : REGULAR;
}

static int64_t inspect_path(const char *path, bool follow) {
    DWORD flags = FILE_FLAG_BACKUP_SEMANTICS | (follow ? 0 : FILE_FLAG_OPEN_REPARSE_POINT);
    HANDLE file = CreateFileA(path, FILE_READ_ATTRIBUTES,
                              FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL,
                              OPEN_EXISTING, flags, NULL);
    if (file == INVALID_HANDLE_VALUE)
        return metadata_error(windows_error(GetLastError()));
    BY_HANDLE_FILE_INFORMATION info;
    int error = GetFileInformationByHandle(file, &info) ? 0 : windows_error(GetLastError());
    CloseHandle(file);
    if (error)
        return metadata_error(error);
    uint64_t ticks =
        ((uint64_t)info.ftLastWriteTime.dwHighDateTime << 32) | info.ftLastWriteTime.dwLowDateTime;
    int64_t size = (int64_t)(((uint64_t)info.nFileSizeHigh << 32) | info.nFileSizeLow);
    return file_info(path, file_type(info.dwFileAttributes), size,
                     (int64_t)(ticks / 10000000) - INT64_C(11644473600));
}

static int list_entries(char *path, int64_t entries) {
    strcat(path, "/*");
    WIN32_FIND_DATAA entry;
    HANDLE it = FindFirstFileA(path, &entry);
    if (it == INVALID_HANDLE_VALUE) {
        DWORD code = GetLastError();
        return code == ERROR_FILE_NOT_FOUND ? 0 : windows_error(code);
    }
    do {
        if (!dot_entry(entry.cFileName))
            append_entry(entries, entry.cFileName, file_type(entry.dwFileAttributes));
    } while (FindNextFileA(it, &entry));
    DWORD code = GetLastError();
    FindClose(it);
    return code == ERROR_NO_MORE_FILES ? 0 : windows_error(code);
}
#else
static enum file_mode file_type(mode_t mode) {
    if (S_ISDIR(mode))
        return DIRECTORY;
    if (S_ISLNK(mode))
        return SYMBOLIC_LINK;
    if (S_ISSOCK(mode))
        return SOCKET_FILE;
    if (S_ISFIFO(mode))
        return PIPE_FILE;
    return S_ISCHR(mode) || S_ISBLK(mode) ? DEVICE : REGULAR;
}

static int64_t inspect_path(const char *path, bool follow) {
    struct stat info;
    if ((follow ? stat(path, &info) : lstat(path, &info)) != 0)
        return metadata_error(errno);
    return file_info(path, file_type(info.st_mode), info.st_size, info.st_mtime);
}

static int list_entries(const char *path, int64_t entries) {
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
        if (dot_entry(entry->d_name))
            continue;
        struct stat info;
        if (fstatat(dirfd(dir), entry->d_name, &info, AT_SYMLINK_NOFOLLOW) != 0) {
            error = errno;
            break;
        }
        append_entry(entries, entry->d_name, file_type(info.st_mode));
    }
    if (closedir(dir) != 0 && !error)
        error = errno;
    return error;
}
#endif

static int64_t metadata(int64_t path, bool follow) {
    char *name = metadata_path(path);
    if (!name)
        return metadata_error(errno);
    int64_t result = inspect_path(name, follow);
    free(name);
    return result;
}

int64_t run_native_os_stat(int64_t path) {
    return metadata(path, true);
}

int64_t run_native_os_lstat(int64_t path) {
    return metadata(path, false);
}

static int compare_entries(const void *left, const void *right) {
    run_string_t a = text(run_native_object_get(*(const int64_t *)left, 0));
    run_string_t b = text(run_native_object_get(*(const int64_t *)right, 0));
    int cmp = memcmp(a.ptr, b.ptr, a.len < b.len ? a.len : b.len);
    return cmp ? cmp : (a.len > b.len) - (a.len < b.len);
}

int64_t run_native_os_read_dir(int64_t path) {
    char *name = metadata_path(path);
    if (!name)
        return metadata_error(errno);
    int64_t entries = run_native_slice_new(RUN_NATIVE_SLICE_OBJECT, 0);
    int error = list_entries(name, entries);
    free(name);
    if (error) {
        run_native_slice_drop(entries);
        return metadata_error(error);
    }
    run_slice_t *s = run_native_slice_ptr(entries);
    if (s->len > 1)
        qsort(s->ptr, s->len, sizeof(int64_t), compare_entries);
    return tagged(0, RUN_NATIVE_SLICE, entries);
}
