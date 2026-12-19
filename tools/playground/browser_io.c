// WASI libc references these calls from stderr's vtable. Requests send output
// through the memory API, so the reactor has no open descriptors.
#include <errno.h>
#include <sys/uio.h>
#include <unistd.h>

int close(int fd) {
    (void)fd;
    errno = EBADF;
    return -1;
}

off_t __lseek(int fd, off_t offset, int whence) {
    (void)fd;
    (void)offset;
    (void)whence;
    errno = EBADF;
    return -1;
}

ssize_t writev(int fd, const struct iovec *vec, int count) {
    (void)fd;
    (void)vec;
    (void)count;
    errno = EBADF;
    return -1;
}
