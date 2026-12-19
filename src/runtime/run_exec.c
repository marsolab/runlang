#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "run_exec.h"
#ifdef __APPLE__
#include <TargetConditionals.h>
#endif
#ifndef __wasi__
#include "run_scheduler.h"
#else
/* WASI process operations return immediately. */
static void run_entersyscall(void) {}
static void run_exitsyscall(void) {}
#endif

#include <errno.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#if defined(_WIN32)
#include <windows.h>
#elif !defined(__wasi__)
#include <fcntl.h>
#include <spawn.h>
#if defined(__GLIBC__)
#pragma weak posix_spawn_file_actions_addchdir_np
#endif
#include <signal.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
extern char **environ;
#endif

/* ── Helpers ─────────────────────────────────────────────────────────────── */

/* Convert run_string_t (ptr+len, not NUL-terminated) to a heap-allocated C string. */
static char *run_string_to_cstr(run_string_t s) {
    if (s.len >= PTRDIFF_MAX || (s.len && memchr(s.ptr, 0, s.len))) {
        errno = EINVAL;
        return NULL;
    }
    char *buf = malloc(s.len + 1);
    if (!buf) {
        return NULL;
    }
    if (s.len > 0) {
        memcpy(buf, s.ptr, s.len);
    }
    buf[s.len] = '\0';
    return buf;
}

/* ── Internal command struct ─────────────────────────────────────────────── */

struct run_exec_cmd {
    char *path;   /* NUL-terminated copy of program name/path */
    char **argv;  /* NULL-terminated argument vector */
    int argc;     /* number of args (excluding NULL sentinel) */
    int argv_cap; /* allocated capacity of argv array */
    char *dir;    /* working directory, NULL = inherit */
    char **envp;  /* environment, NULL = inherit */
    size_t envc;  /* number of env entries */
    const char *config_error;
    int64_t child_pid;
#ifdef _WIN32
    HANDLE process;
#endif
    int stdin_pipe[2]; /* [0]=read, [1]=write; -1 = not created */
    int stdout_pipe[2];
    int stderr_pipe[2];
    bool started;
    bool waited;
    int64_t exit_code;
    int exit_signal;
};

/* ── Public API ──────────────────────────────────────────────────────────── */

run_exec_cmd_t *run_exec_command(run_string_t name) {
    run_exec_cmd_t *cmd = run_gen_alloc(sizeof(*cmd));
    if (!cmd)
        return NULL;

    cmd->path = run_string_to_cstr(name);
    if (!cmd->path || !name.len)
        cmd->config_error =
            errno == ENOMEM && !cmd->path ? "exec: out of memory" : "exec: invalid executable";

    /* argv[0] = program name, argv[1] = NULL sentinel */
    cmd->argv_cap = 8;
    cmd->argv = (char **)calloc((size_t)cmd->argv_cap, sizeof(char *));
    if (!cmd->argv) {
        free(cmd->path);
        run_gen_free(cmd);
        return NULL;
    }
    cmd->argv[0] = cmd->path;
    cmd->argc = 1;

    cmd->stdin_pipe[0] = cmd->stdin_pipe[1] = -1;
    cmd->stdout_pipe[0] = cmd->stdout_pipe[1] = -1;
    cmd->stderr_pipe[0] = cmd->stderr_pipe[1] = -1;

    return cmd;
}

void run_exec_add_args(run_exec_cmd_t *cmd, run_string_t *args, size_t nargs) {
    if (!cmd || cmd->config_error || !args)
        return;
    for (size_t i = 0; i < nargs; i++) {
        /* Grow argv if needed (+1 for NULL sentinel) */
        if (cmd->argc + 1 >= cmd->argv_cap) {
            if (cmd->argv_cap > INT_MAX / 2 ||
                (size_t)cmd->argv_cap > SIZE_MAX / sizeof(char *) / 2) {
                cmd->config_error = "exec: too many arguments";
                return;
            }
            int new_cap = cmd->argv_cap * 2;
            char **new_argv = (char **)realloc((void *)cmd->argv, (size_t)new_cap * sizeof(char *));
            if (!new_argv) {
                cmd->config_error = "exec: out of memory";
                return;
            }
            cmd->argv = new_argv;
            cmd->argv_cap = new_cap;
        }
        char *s = run_string_to_cstr(args[i]);
        if (!s) {
            cmd->config_error = errno == EINVAL ? "exec: invalid argument" : "exec: out of memory";
            return;
        }
        cmd->argv[cmd->argc] = s;
        cmd->argc++;
        cmd->argv[cmd->argc] = NULL; /* maintain NULL sentinel */
    }
}

void run_exec_set_dir(run_exec_cmd_t *cmd, run_string_t dir) {
    if (!cmd)
        return;
    free(cmd->dir);
    cmd->dir = (dir.len > 0) ? run_string_to_cstr(dir) : NULL;
    if (dir.len && !cmd->dir)
        cmd->config_error = "exec: invalid directory or out of memory";
}

void run_exec_set_env(run_exec_cmd_t *cmd, run_string_t *env, size_t nenv) {
    if (!cmd)
        return;
    /* Free previous env */
    if (cmd->envp) {
        for (size_t i = 0; i < cmd->envc; i++)
            free(cmd->envp[i]);
        free((void *)cmd->envp);
    }
    if (nenv == 0 || !env) {
        cmd->envp = NULL;
        cmd->envc = 0;
        return;
    }
    if (nenv >= SIZE_MAX / sizeof(char *)) {
        cmd->envp = NULL;
        cmd->config_error = "exec: environment too large";
        return;
    }
    cmd->envp = (char **)calloc(nenv + 1, sizeof(char *));
    if (!cmd->envp) {
        cmd->config_error = "exec: out of memory";
        return;
    }
    for (size_t i = 0; i < nenv; i++) {
        cmd->envp[i] = run_string_to_cstr(env[i]);
        if (!cmd->envp[i])
            cmd->config_error = "exec: invalid environment or out of memory";
    }
    cmd->envp[nenv] = NULL;
    cmd->envc = nenv;
}

#if !defined(_WIN32) && !defined(__wasi__) && !TARGET_OS_IPHONE
static run_error_t launch_error(int code) {
    switch (code) {
    case ENOENT:
    case ENOTDIR:
        return RUN_ERR("exec: not found");
    case EACCES:
    case EPERM:
        return RUN_ERR("exec: permission denied");
    case ENOTSUP:
        return RUN_ERR("exec: working directory unavailable on this platform");
    case ENOEXEC:
        return RUN_ERR("exec: invalid executable format");
    case ENOMEM:
        return RUN_ERR("exec: out of memory");
    default:
        return RUN_ERR("exec: could not start process");
    }
}

/* Try each literal path. execvp and some implementations of posix_spawnp
 * may interpret an unrecognized executable as a shell script. */
static int search_path(const char *name, int (*visit)(const char *, void *), void *context) {
    if (strchr(name, '/'))
        return visit(name, context);
    const char *path = getenv("PATH");
    if (!path)
        path = "/bin:/usr/bin";
    char *candidate = malloc(strlen(path) + strlen(name) + 2);
    if (!candidate)
        return ENOMEM;
    int code = ENOENT;
    const char *end;
    do {
        end = strchr(path, ':');
        size_t len = end ? (size_t)(end - path) : strlen(path);
        memcpy(candidate, path, len); /* NOLINT(bugprone-not-null-terminated-result): strcpy below
                                         terminates candidate. */
        if (len)
            candidate[len++] = '/';
        strcpy(candidate + len, name);
        int rc = visit(candidate, context);
        if (rc != ENOENT && rc != ENOTDIR) {
            code = rc;
            if (rc != EACCES)
                break;
        }
        if (end)
            path = end + 1;
    } while (end);
    free(candidate);
    return code;
}

typedef struct {
    run_exec_cmd_t *cmd;
    posix_spawn_file_actions_t *actions;
    pid_t pid;
} spawn_request_t;

static int spawn_candidate(const char *path, void *context) {
    spawn_request_t *request = context;
    run_exec_cmd_t *cmd = request->cmd;
    return posix_spawn(&request->pid, path, request->actions, NULL, cmd->argv,
                       cmd->envp ? cmd->envp : environ);
}

static int configure_spawn(run_exec_cmd_t *cmd, posix_spawn_file_actions_t *actions) {
    if (cmd->dir) {
#ifdef __GLIBC__
        if (!posix_spawn_file_actions_addchdir_np)
            return ENOTSUP;
#endif
#if defined(__ANDROID__) && __ANDROID_API__ < 34
        int rc = ENOTSUP;
#elif defined(__APPLE__) && __MAC_OS_X_VERSION_MIN_REQUIRED >= 260000
        int rc = posix_spawn_file_actions_addchdir(actions, cmd->dir);
#else
        int rc = posix_spawn_file_actions_addchdir_np(actions, cmd->dir);
#endif
        if (rc)
            return rc;
    }
    int child[] = {cmd->stdin_pipe[0], cmd->stdout_pipe[1], cmd->stderr_pipe[1]};
    for (int i = 0; i < 3; ++i) {
        if (child[i] >= 0) {
            int rc = posix_spawn_file_actions_adddup2(actions, child[i], i);
            if (rc)
                return rc;
        }
    }
    int ends[] = {child[0],
                  cmd->stdin_pipe[1],
                  child[1],
                  cmd->stdout_pipe[0],
                  child[2] == child[1] ? -1 : child[2],
                  cmd->stderr_pipe[0]};
    for (size_t i = 0; i < sizeof(ends) / sizeof(ends[0]); ++i) {
        if (ends[i] > STDERR_FILENO) {
            int rc = posix_spawn_file_actions_addclose(actions, ends[i]);
            if (rc)
                return rc;
        }
    }
    return 0;
}

static run_error_t run_exec_do_start(run_exec_cmd_t *cmd) {
    if (!cmd)
        return RUN_ERR("exec: null command");
    if (cmd->config_error)
        return RUN_ERR(cmd->config_error);
    if (cmd->started)
        return RUN_ERR("exec: already started");
    posix_spawn_file_actions_t actions;
    int rc = posix_spawn_file_actions_init(&actions);
    if (rc)
        return launch_error(rc);
    spawn_request_t request = {.cmd = cmd, .actions = &actions};
    rc = configure_spawn(cmd, &actions);
    if (!rc)
        rc = search_path(cmd->path, spawn_candidate, &request);
    posix_spawn_file_actions_destroy(&actions);
    if (rc)
        return launch_error(rc);

    cmd->child_pid = request.pid;
    cmd->started = true;
    if (cmd->stdin_pipe[0] >= 0)
        close(cmd->stdin_pipe[0]);
    if (cmd->stdout_pipe[1] >= 0)
        close(cmd->stdout_pipe[1]);
    if (cmd->stderr_pipe[1] >= 0 && cmd->stderr_pipe[1] != cmd->stdout_pipe[1])
        close(cmd->stderr_pipe[1]);
    cmd->stdin_pipe[0] = cmd->stdout_pipe[1] = cmd->stderr_pipe[1] = -1;
    return RUN_OK;
}

static run_error_t run_exec_do_wait(run_exec_cmd_t *cmd) {
    if (!cmd || !cmd->started)
        return RUN_ERR("exec: not started");
    if (cmd->waited)
        return RUN_ERR("exec: already waited");
    int status;
    pid_t result;
    do {
        result = waitpid((pid_t)cmd->child_pid, &status, 0);
    } while (result < 0 && errno == EINTR);
    if (result < 0)
        return RUN_ERR("exec: waitpid failed");
    cmd->waited = true;
    cmd->exit_code = WIFEXITED(status) ? WEXITSTATUS(status) : -1;
    if (WIFSIGNALED(status)) {
        cmd->exit_signal = WTERMSIG(status);
        return RUN_ERR("exec: killed by signal");
    }
    return cmd->exit_code ? RUN_ERR("exec: non-zero exit") : RUN_OK;
}
/* Keep descriptors out of stdio slots and close them across unrelated execs. */
static run_error_t create_pipe(int ends[2]) {
    int raw[2];
#ifdef __linux__
    if (pipe2(raw, O_CLOEXEC) < 0)
        return RUN_ERR("exec: pipe failed");
#else
    if (pipe(raw) < 0)
        return RUN_ERR("exec: pipe failed");
#endif
    for (int i = 0; i < 2; ++i) {
        if (raw[i] <= STDERR_FILENO) {
            int fd = fcntl(raw[i], F_DUPFD_CLOEXEC, STDERR_FILENO + 1);
            if (fd < 0)
                goto fail;
            close(raw[i]);
            raw[i] = fd;
        } else if (fcntl(raw[i], F_SETFD, FD_CLOEXEC) < 0)
            goto fail;
    }
    memcpy(ends, raw, sizeof(raw));
    return RUN_OK;
fail:
    close(raw[0]);
    close(raw[1]);
    return RUN_ERR("exec: could not configure pipe");
}

static run_slice_t capture_output(run_exec_cmd_t *cmd, bool combined, run_error_t *err) {
    run_slice_t output = {0};
    if (!cmd || cmd->started || cmd->stdout_pipe[1] >= 0 ||
        (combined && cmd->stderr_pipe[1] >= 0)) {
        *err = RUN_ERR("exec: cannot configure output");
        return output;
    }
    *err = create_pipe(cmd->stdout_pipe);
    if (err->is_error)
        return output;
    if (combined)
        cmd->stderr_pipe[1] = cmd->stdout_pipe[1];
    *err = run_exec_do_start(cmd);
    if (err->is_error) {
        close(cmd->stdout_pipe[1]);
        cmd->stdout_pipe[1] = -1;
        if (combined)
            cmd->stderr_pipe[1] = -1;
    } else {
        output = run_slice_new(1, 4096);
        char buf[4096];
        for (;;) {
            ssize_t n = read(cmd->stdout_pipe[0], buf, sizeof(buf));
            if (n < 0 && errno == EINTR)
                continue;
            if (n < 0)
                *err = RUN_ERR("exec: read output failed");
            if (n <= 0)
                break;
            for (ssize_t i = 0; i < n; ++i)
                run_slice_append(&output, &buf[i]);
        }
    }
    close(cmd->stdout_pipe[0]);
    cmd->stdout_pipe[0] = -1;
    if (cmd->started) {
        run_error_t wait = run_exec_do_wait(cmd);
        if (!err->is_error)
            *err = wait;
    }
    return output;
}

run_slice_t run_exec_output(run_exec_cmd_t *cmd, run_error_t *err) {
    return capture_output(cmd, false, err);
}

run_slice_t run_exec_combined_output(run_exec_cmd_t *cmd, run_error_t *err) {
    return capture_output(cmd, true, err);
}

static int64_t command_pipe(run_exec_cmd_t *cmd, int ends[2], int parent, run_error_t *err) {
    if (!cmd || cmd->started || ends[1 - parent] >= 0) {
        *err = RUN_ERR("exec: cannot configure pipe");
        return -1;
    }
    *err = create_pipe(ends);
    if (err->is_error)
        return -1;
    int fd = ends[parent];
    ends[parent] = -1; /* The caller owns this descriptor. */
    return fd;
}

int64_t run_exec_stdin_pipe(run_exec_cmd_t *cmd, run_error_t *err) {
    return command_pipe(cmd, cmd ? cmd->stdin_pipe : NULL, 1, err);
}

int64_t run_exec_stdout_pipe(run_exec_cmd_t *cmd, run_error_t *err) {
    return command_pipe(cmd, cmd ? cmd->stdout_pipe : NULL, 0, err);
}

int64_t run_exec_stderr_pipe(run_exec_cmd_t *cmd, run_error_t *err) {
    return command_pipe(cmd, cmd ? cmd->stderr_pipe : NULL, 0, err);
}

/* ── Public: look_path ───────────────────────────────────────────────────── */

static int check_executable(const char *path, void *context) {
    struct stat info;
    if (stat(path, &info) < 0 || access(path, X_OK) < 0)
        return errno;
    if (!S_ISREG(info.st_mode))
        return EACCES;
    char **found = (char **)context;
    *found = strdup(path);
    return *found ? 0 : ENOMEM;
}

run_string_t run_exec_look_path(run_string_t file, run_error_t *err) {
    char *name = run_string_to_cstr(file);
    if (!name || !file.len) {
        *err = !name && errno == ENOMEM ? RUN_ERR("exec: out of memory")
                                        : RUN_ERR("exec: invalid executable");
        free(name);
        return (run_string_t){0};
    }
    char *found = NULL;
    int code = search_path(name, check_executable, (void *)&found);
    free(name);
    *err = code ? launch_error(code) : RUN_OK;
    return found ? run_string_from_cstr(found) : (run_string_t){0};
}
#else
#ifdef _WIN32
/* CreateProcessW takes a command line. Quote each element according to the
 * Microsoft C argv rules, including empty arguments and trailing slashes. */
static wchar_t *wide_string(const char *utf8) {
    int count = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, utf8, -1, NULL, 0);
    if (!count)
        return NULL;
    wchar_t *wide = malloc((size_t)count * sizeof(*wide));
    if (wide && !MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, utf8, -1, wide, count)) {
        free(wide);
        return NULL;
    }
    return wide;
}

static wchar_t *command_line(run_exec_cmd_t *cmd) {
    size_t size = 1;
    for (int i = 0; i < cmd->argc; ++i) {
        size_t len = strlen(cmd->argv[i]);
        if (size > SIZE_MAX - 3 || len > (SIZE_MAX - size - 3) / 2)
            return NULL;
        size += 2 * len + 3;
    }
    char *line = malloc(size);
    if (!line)
        return NULL;
    char *out = line;
    for (int i = 0; i < cmd->argc; ++i) {
        if (i)
            *out++ = ' ';
        *out++ = '"';
        const char *arg = cmd->argv[i];
        while (*arg) {
            size_t slashes = 0;
            while (*arg == '\\') {
                ++arg;
                ++slashes;
            }
            if (*arg == '"' || !*arg)
                slashes *= 2;
            while (slashes--)
                *out++ = '\\';
            if (*arg == '"')
                *out++ = '\\';
            if (*arg)
                *out++ = *arg++;
        }
        *out++ = '"';
    }
    *out = 0;
    wchar_t *wide = wide_string(line);
    free(line);
    return wide;
}

static run_error_t run_exec_do_start(run_exec_cmd_t *cmd) {
    if (!cmd)
        return RUN_ERR("exec: null command");
    if (cmd->config_error)
        return RUN_ERR(cmd->config_error);
    if (cmd->started)
        return RUN_ERR("exec: already started");
    if (strchr(cmd->path, '"'))
        return RUN_ERR("exec: invalid executable");
    if (cmd->envp)
        return RUN_ERR("exec: custom environment unavailable on Windows");
    wchar_t *line = command_line(cmd);
    wchar_t *dir = cmd->dir ? wide_string(cmd->dir) : NULL;
    STARTUPINFOW startup = {.cb = sizeof(startup)};
    PROCESS_INFORMATION process = {0};
    run_error_t result = RUN_OK;
    if (!line || (cmd->dir && !dir)) {
        result = RUN_ERR("exec: invalid UTF-8 or out of memory");
    } else if (!CreateProcessW(NULL, line, NULL, NULL, TRUE, 0, NULL, dir, &startup, &process)) {
        switch (GetLastError()) {
        case ERROR_FILE_NOT_FOUND:
        case ERROR_PATH_NOT_FOUND:
            result = RUN_ERR("exec: not found");
            break;
        case ERROR_ACCESS_DENIED:
            result = RUN_ERR("exec: permission denied");
            break;
        case ERROR_BAD_EXE_FORMAT:
            result = RUN_ERR("exec: invalid executable format");
            break;
        default:
            result = RUN_ERR("exec: could not start process");
            break;
        }
    } else {
        CloseHandle(process.hThread);
        cmd->process = process.hProcess;
        cmd->child_pid = process.dwProcessId;
        cmd->started = true;
    }
    free(line);
    free(dir);
    return result;
}

static run_error_t run_exec_do_wait(run_exec_cmd_t *cmd) {
    if (!cmd || !cmd->started)
        return RUN_ERR("exec: not started");
    if (cmd->waited)
        return RUN_ERR("exec: already waited");
    DWORD code;
    if (WaitForSingleObject(cmd->process, INFINITE) != WAIT_OBJECT_0 ||
        !GetExitCodeProcess(cmd->process, &code))
        return RUN_ERR("exec: wait failed");
    CloseHandle(cmd->process);
    cmd->process = NULL;
    cmd->waited = true;
    cmd->exit_code = code;
    return code ? RUN_ERR("exec: non-zero exit") : RUN_OK;
}
#else
static run_error_t run_exec_do_start(run_exec_cmd_t *cmd) {
    (void)cmd;
#if TARGET_OS_IPHONE
    return RUN_ERR("exec: subprocesses unavailable on iOS");
#else
    return RUN_ERR("exec: subprocesses unavailable on WASI");
#endif
}
static run_error_t run_exec_do_wait(run_exec_cmd_t *cmd) {
    return run_exec_do_start(cmd);
}
#endif

run_slice_t run_exec_output(run_exec_cmd_t *cmd, run_error_t *err) {
    (void)cmd;
    *err = RUN_ERR("exec: output capture unavailable on this platform");
    return (run_slice_t){0};
}

run_slice_t run_exec_combined_output(run_exec_cmd_t *cmd, run_error_t *err) {
    return run_exec_output(cmd, err);
}

int64_t run_exec_stdin_pipe(run_exec_cmd_t *cmd, run_error_t *err) {
    (void)cmd;
    *err = RUN_ERR("exec: pipes unavailable on this platform");
    return -1;
}

int64_t run_exec_stdout_pipe(run_exec_cmd_t *cmd, run_error_t *err) {
    return run_exec_stdin_pipe(cmd, err);
}

int64_t run_exec_stderr_pipe(run_exec_cmd_t *cmd, run_error_t *err) {
    return run_exec_stdin_pipe(cmd, err);
}

run_string_t run_exec_look_path(run_string_t file, run_error_t *err) {
    (void)file;
    *err = RUN_ERR("exec: lookPath unavailable on this platform");
    return (run_string_t){0};
}
#endif

run_error_t run_exec_run(run_exec_cmd_t *cmd) {
    run_error_t err = run_exec_do_start(cmd);
    if (err.is_error)
        return err;
    return run_exec_do_wait(cmd);
}

run_error_t run_exec_start(run_exec_cmd_t *cmd) {
    return run_exec_do_start(cmd);
}

run_error_t run_exec_wait(run_exec_cmd_t *cmd) {
    return run_exec_do_wait(cmd);
}

run_exec_process_state_t run_exec_process_state(run_exec_cmd_t *cmd) {
    if (!cmd || !cmd->waited)
        return (run_exec_process_state_t){0};
    return (run_exec_process_state_t){cmd->child_pid, cmd->exit_code, cmd->exit_code == 0};
}

/* ── Public: free ────────────────────────────────────────────────────────── */

static bool drop_command(void *slot, run_move_target_t *target) {
    if (target)
        return false;
    run_exec_cmd_t *cmd = slot;

    /* argv[0] == cmd->path, don't double-free */
    for (int i = 1; i < cmd->argc; i++) {
        free(cmd->argv[i]);
    }
    free((void *)cmd->argv);
    free(cmd->path);
    free(cmd->dir);

    if (cmd->envp) {
        for (size_t i = 0; i < cmd->envc; i++)
            free(cmd->envp[i]);
        free((void *)cmd->envp);
    }

#ifdef _WIN32
    if (cmd->process)
        CloseHandle(cmd->process);
#elif !defined(__wasi__)
    /* Close any still-open pipe fds */
    if (cmd->stdin_pipe[0] != -1)
        close(cmd->stdin_pipe[0]);
    if (cmd->stdin_pipe[1] != -1)
        close(cmd->stdin_pipe[1]);
    if (cmd->stdout_pipe[0] != -1)
        close(cmd->stdout_pipe[0]);
    if (cmd->stdout_pipe[1] != -1)
        close(cmd->stdout_pipe[1]);
    if (cmd->stderr_pipe[0] != -1)
        close(cmd->stderr_pipe[0]);
    if (cmd->stderr_pipe[1] != -1)
        close(cmd->stderr_pipe[1]);

#endif
    return false;
}

void run_exec_free(run_exec_cmd_t *cmd) {
    if (cmd) {
        run_gen_set_element_visitor(cmd, sizeof(*cmd), drop_command);
        run_gen_free(cmd);
    }
}

static run_exec_cmd_t *command_ptr(run_exec_handle_t handle) {
    return handle.ptr ? run_gen_ref_deref(handle) : NULL;
}

run_exec_handle_t run_exec_cmd_command(run_string_t name) {
    return run_gen_ref_create(run_exec_command(name));
}

run_exec_handle_t run_exec_owned_command(run_string_t name) {
    run_exec_cmd_t *cmd = run_exec_command(name);
    if (!cmd)
        return (run_exec_handle_t){0};
    run_gen_set_element_visitor(cmd, sizeof(*cmd), drop_command);
    return run_gen_ref_owned(cmd);
}

void run_exec_cmd_add_arg(run_exec_handle_t cmd, run_string_t arg) {
    run_exec_add_args(command_ptr(cmd), &arg, 1);
}

void run_exec_cmd_set_dir(run_exec_handle_t cmd, run_string_t dir) {
    run_exec_set_dir(command_ptr(cmd), dir);
}

void run_exec_cmd_set_env(run_exec_handle_t cmd, run_slice_t env) {
    run_exec_set_env(command_ptr(cmd), env.len ? run_slice_get(&env, 0) : NULL, env.len);
}

static run_string_t error_message(run_error_t err) {
    return err.is_error ? run_string_from_cstr(err.context) : (run_string_t){0};
}

run_err_void run_exec_cmd_start(run_exec_handle_t cmd) {
    run_entersyscall();
    run_error_t err = run_exec_start(command_ptr(cmd));
    run_exitsyscall();
    return (run_err_void){err.is_error, error_message(err)};
}

run_err_void run_exec_cmd_wait(run_exec_handle_t cmd) {
    run_entersyscall();
    run_error_t err = run_exec_wait(command_ptr(cmd));
    run_exitsyscall();
    return (run_err_void){err.is_error, error_message(err)};
}

run_err_void run_exec_cmd_run(run_exec_handle_t cmd) {
    run_entersyscall();
    run_error_t err = run_exec_run(command_ptr(cmd));
    run_exitsyscall();
    return (run_err_void){err.is_error, error_message(err)};
}

run_err_run_slice_t run_exec_cmd_output(run_exec_handle_t cmd) {
    run_error_t err;
    run_entersyscall();
    run_slice_t value = run_exec_output(command_ptr(cmd), &err);
    run_exitsyscall();
    if (err.is_error)
        run_slice_drop(&value);
    return (run_err_run_slice_t){err.is_error, error_message(err),
                                 err.is_error ? (run_slice_t){0} : value};
}

run_err_run_slice_t run_exec_cmd_combined_output(run_exec_handle_t cmd) {
    run_error_t err;
    run_entersyscall();
    run_slice_t value = run_exec_combined_output(command_ptr(cmd), &err);
    run_exitsyscall();
    if (err.is_error)
        run_slice_drop(&value);
    return (run_err_run_slice_t){err.is_error, error_message(err),
                                 err.is_error ? (run_slice_t){0} : value};
}

run_err_int64_t run_exec_cmd_stdin_pipe(run_exec_handle_t cmd) {
    run_error_t err;
    int64_t value = run_exec_stdin_pipe(command_ptr(cmd), &err);
    return (run_err_int64_t){err.is_error, error_message(err), value};
}

run_err_int64_t run_exec_cmd_stdout_pipe(run_exec_handle_t cmd) {
    run_error_t err;
    int64_t value = run_exec_stdout_pipe(command_ptr(cmd), &err);
    return (run_err_int64_t){err.is_error, error_message(err), value};
}

run_err_int64_t run_exec_cmd_stderr_pipe(run_exec_handle_t cmd) {
    run_error_t err;
    int64_t value = run_exec_stderr_pipe(command_ptr(cmd), &err);
    return (run_err_int64_t){err.is_error, error_message(err), value};
}

run_err_run_string_t run_exec_find_path(run_string_t name) {
    run_error_t err;
    run_string_t value = run_exec_look_path(name, &err);
    return (run_err_run_string_t){err.is_error, error_message(err), value};
}

run_exec_state_t run_exec_cmd_state(run_exec_handle_t cmd) {
    run_exec_process_state_t state = run_exec_process_state(command_ptr(cmd));
    return (run_exec_state_t){state.pid, state.exit_code, state.success};
}

int64_t run_exec_cmd_exit_status(run_exec_handle_t handle) {
    run_exec_cmd_t *cmd = command_ptr(handle);
    if (!cmd || !cmd->waited)
        return -1;
    return cmd->exit_signal ? 128 + cmd->exit_signal : cmd->exit_code;
}

void run_exec_cmd_free(run_exec_handle_t cmd) {
    run_exec_free(command_ptr(cmd));
}
