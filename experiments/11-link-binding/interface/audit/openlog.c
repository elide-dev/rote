/*
 * File-open audit shim for the client runs of experiment 11's interface proof.
 *
 * Loaded with DYLD_INSERT_LIBRARIES into a client process (rust-analyzer,
 * node). Every successful or failed open/openat/fopen/opendir/stat-family call
 * appends one line "<op>\t<errno>\t<path>\n" to the file named by
 * ROTE11_OPENLOG (opened once, O_APPEND, so concurrent threads write whole
 * lines). Relative paths are logged as given, with the cwd recorded first.
 *
 * The analysis classifies every logged path; any path inside a dependency
 * location counts as a dependency file opened and fails the run. The shim
 * never changes behaviour: it calls the real function and returns its result.
 *
 * Hardened binaries without com.apple.security.cs.allow-dyld-environment-variables
 * and disable-library-validation ignore the shim; the harness checks that the
 * log was written (a "cwd" line) and refuses the run otherwise.
 */
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define DYLD_INTERPOSE(_replacement, _replacee)                                  \
    __attribute__((used)) static struct {                                        \
        const void *replacement;                                                 \
        const void *replacee;                                                    \
    } _interpose_##_replacee __attribute__((section("__DATA,__interpose"))) = { \
        (const void *)(unsigned long)&_replacement, (const void *)(unsigned long)&_replacee};

static int log_fd = -2;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
/* Calls made while recording (getcwd opens ".") must not re-enter. */
static __thread int busy;

static void ensure_log(void) {
    if (log_fd != -2) return;
    const char *p = getenv("ROTE11_OPENLOG");
    if (!p || !*p) {
        log_fd = -1;
        return;
    }
    /* open() here is the real one: dyld does not interpose calls made by the interposing image. */
    log_fd = open(p, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    if (log_fd >= 0) {
        char cwd[4096];
        char line[4200];
        if (getcwd(cwd, sizeof cwd)) {
            int n = snprintf(line, sizeof line, "cwd\t0\t%s\n", cwd);
            if (n > 0) write(log_fd, line, (size_t)(n < (int)sizeof line ? n : (int)sizeof line - 1));
        }
    }
}

static void record(const char *op, const char *path, int err) {
    if (!path || busy) return;
    busy = 1;
    pthread_mutex_lock(&lock);
    ensure_log();
    if (log_fd >= 0) {
        char line[4400];
        int n = snprintf(line, sizeof line, "%s\t%d\t%s\n", op, err, path);
        if (n > 0) write(log_fd, line, (size_t)(n < (int)sizeof line ? n : (int)sizeof line - 1));
    }
    pthread_mutex_unlock(&lock);
    busy = 0;
}

static int my_open(const char *path, int flags, ...) {
    mode_t mode = 0;
    if (flags & O_CREAT) {
        va_list ap;
        va_start(ap, flags);
        mode = (mode_t)va_arg(ap, int);
        va_end(ap);
    }
    int r = open(path, flags, mode);
    record("open", path, r < 0 ? errno : 0);
    return r;
}
DYLD_INTERPOSE(my_open, open)

static int my_openat(int fd, const char *path, int flags, ...) {
    mode_t mode = 0;
    if (flags & O_CREAT) {
        va_list ap;
        va_start(ap, flags);
        mode = (mode_t)va_arg(ap, int);
        va_end(ap);
    }
    int r = openat(fd, path, flags, mode);
    record(fd == AT_FDCWD ? "open" : "openat", path, r < 0 ? errno : 0);
    return r;
}
DYLD_INTERPOSE(my_openat, openat)

static FILE *my_fopen(const char *path, const char *mode) {
    FILE *f = fopen(path, mode);
    record("open", path, f ? 0 : errno);
    return f;
}
DYLD_INTERPOSE(my_fopen, fopen)

static DIR *my_opendir(const char *path) {
    DIR *d = opendir(path);
    record("opendir", path, d ? 0 : errno);
    return d;
}
DYLD_INTERPOSE(my_opendir, opendir)

static int my_stat(const char *path, struct stat *st) {
    int r = stat(path, st);
    record("stat", path, r < 0 ? errno : 0);
    return r;
}
DYLD_INTERPOSE(my_stat, stat)

static int my_lstat(const char *path, struct stat *st) {
    int r = lstat(path, st);
    record("stat", path, r < 0 ? errno : 0);
    return r;
}
DYLD_INTERPOSE(my_lstat, lstat)

static int my_fstatat(int fd, const char *path, struct stat *st, int flag) {
    int r = fstatat(fd, path, st, flag);
    record(fd == AT_FDCWD ? "stat" : "statat", path, r < 0 ? errno : 0);
    return r;
}
DYLD_INTERPOSE(my_fstatat, fstatat)

static int my_scandir(const char *path, struct dirent ***names, int (*sel)(const struct dirent *),
                      int (*cmp)(const struct dirent **, const struct dirent **)) {
    int r = scandir(path, names, sel, cmp);
    record("opendir", path, r < 0 ? errno : 0);
    return r;
}
DYLD_INTERPOSE(my_scandir, scandir)
