// The generated functions have internal linkage. Keep their C ABI private
// and return strings to Zig through a borrowed pointer/length pair.
#include "frontend.c"

typedef struct {
    const char *path;
    const char *data;
    size_t size;
} playground_file_t;
#include "stdlib.inc"

static run_string_t editor_source;
static run_string_t response;

run_slice_t run_os_args(void) {
    return run_slice_new(sizeof(run_string_t), 0);
}

static bool read_source(run_string_t path, run_string_t *data) {
    if (run_string_eq(path, run_string_from_cstr("source.run"))) {
        *data = editor_source;
        return true;
    }
    for (size_t i = 0; i < sizeof(files) / sizeof(files[0]); ++i) {
        if (run_string_eq(path, run_string_from_cstr(files[i].path))) {
            *data = run_string_from_parts(files[i].data, files[i].size);
            return true;
        }
    }
    return false;
}

// Use the compiler's package loader against the editor buffer and the
// installed standard library embedded by the build. Directory entries are
// sorted in the same order as the native driver.
bool run_os_is_file(run_string_t path) {
    run_string_t data;
    return read_source(path, &data);
}

run_err_run_slice_t run_os_read_file(run_string_t path) {
    run_string_t data;
    if (read_source(path, &data))
        return (run_err_run_slice_t){.value = run_string_to_bytes(data)};
    return (run_err_run_slice_t){.is_error = true,
                                 .error_msg = run_string_from_cstr("file not found")};
}

run_err_run_slice_t run_os_read_dir_file_names(run_string_t dir) {
    run_slice_t names = run_slice_new(sizeof(run_string_t), 0);
    for (size_t i = 0; i < sizeof(files) / sizeof(files[0]); ++i) {
        const char *path = files[i].path;
        if (strlen(path) <= dir.len || strncmp(path, dir.ptr, dir.len) || path[dir.len] != '/')
            continue;
        const char *name = path + dir.len + 1;
        if (strchr(name, '/'))
            continue;
        char *copy = strdup(name);
        if (!copy)
            abort();
        run_string_t entry = run_string_from_cstr(copy);
        run_slice_append(&names, &entry);
    }
    return (run_err_run_slice_t){.value = names};
}

const char *playground_frontend(const char *source, size_t len, int operation, size_t *size) {
    run_string_t input = run_string_from_parts(source, len);
    editor_source = input;
    response =
        operation == 2 ? f_playgroundDiagnostic(input) : f_toolsSnapshotMode(input, operation == 1);
    editor_source = (run_string_t){0};
    *size = response.len;
    return response.ptr;
}

void playground_release(void) {
    run_owner_string_drop(&response);
}

// A browser request runs synchronously on the WebAssembly call stack.
run_m_t *run_current_m(void) {
    return NULL;
}
void run_yield(void) {}
void run_stack_check(void *sp) {
    (void)sp;
}
