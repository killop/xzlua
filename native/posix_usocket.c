/* POSIX BSD socket transport for LuaSocket on Android / iOS / Unix builds. */
#ifndef _WIN32

#include <limits.h>
#include <string.h>
#include <poll.h>
#include "socket.h"

#ifdef EWOULDBLOCK
#define XZ_IS_AGAIN(e) ((e) == EAGAIN || (e) == EWOULDBLOCK)
#else
#define XZ_IS_AGAIN(e) ((e) == EAGAIN)
#endif

#define WAITFD_R 1
#define WAITFD_W 2
#define WAITFD_C (WAITFD_R | WAITFD_W)

int socket_open(void) {
    signal(SIGPIPE, SIG_IGN);
    return 1;
}

int socket_close(void) {
    return 1;
}

void socket_setnonblocking(p_socket ps) {
    int flags = fcntl(*ps, F_GETFL, 0);
    if (flags >= 0) {
        fcntl(*ps, F_SETFL, flags | O_NONBLOCK);
    }
}

void socket_setblocking(p_socket ps) {
    int flags = fcntl(*ps, F_GETFL, 0);
    if (flags >= 0) {
        fcntl(*ps, F_SETFL, flags & ~O_NONBLOCK);
    }
}

int socket_waitfd(p_socket ps, int sw, p_timeout tm) {
    struct pollfd pfd;
    int ret;
    pfd.fd = *ps;
    pfd.events = 0;
    pfd.revents = 0;
    if (sw & WAITFD_R) pfd.events |= POLLIN;
    if (sw & WAITFD_W) pfd.events |= POLLOUT;
    if (timeout_iszero(tm)) return IO_TIMEOUT;
    do {
        double t = timeout_getretry(tm);
        int ms;
        if (t < 0.0) {
            ms = -1;
        } else {
            double scaled = t * 1000.0;
            if (scaled >= (double)INT_MAX) ms = INT_MAX;
            else {
                ms = (int)scaled;
                if (t > 0.0 && ms == 0) ms = 1;
            }
        }
        ret = poll(&pfd, 1, ms);
    } while (ret == -1 && errno == EINTR);
    if (ret == -1) return errno;
    if (ret == 0) return IO_TIMEOUT;
    if (pfd.revents & POLLNVAL) return EBADF;
    if (sw == WAITFD_C && (pfd.revents & (POLLIN | POLLERR | POLLHUP))) return IO_CLOSED;
    return IO_DONE;
}

int socket_select(t_socket n, fd_set *rfds, fd_set *wfds, fd_set *efds, p_timeout tm) {
    int ret;
    do {
        struct timeval tv;
        double t = timeout_getretry(tm);
        if (t >= 0.0) {
            if (t >= (double)INT_MAX) {
                tv.tv_sec = INT_MAX;
                tv.tv_usec = 0;
            } else {
                tv.tv_sec = (int)t;
                tv.tv_usec = (int)((t - tv.tv_sec) * 1.0e6);
            }
        }
        ret = select(n, rfds, wfds, efds, t >= 0.0 ? &tv : NULL);
    } while (ret < 0 && errno == EINTR);
    return ret;
}

void socket_destroy(p_socket ps) {
    if (*ps != SOCKET_INVALID) {
        close(*ps);
        *ps = SOCKET_INVALID;
    }
}

void socket_shutdown(p_socket ps, int how) {
    shutdown(*ps, how);
}

int socket_create(p_socket ps, int domain, int type, int protocol) {
    *ps = socket(domain, type, protocol);
    if (*ps != SOCKET_INVALID) {
#ifdef SO_NOSIGPIPE
        int on = 1;
        setsockopt(*ps, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof(on));
#endif
        return IO_DONE;
    }
    return errno;
}

int socket_bind(p_socket ps, SA *addr, socklen_t len) {
    int err = IO_DONE;
    socket_setblocking(ps);
    if (bind(*ps, addr, len) < 0) err = errno;
    socket_setnonblocking(ps);
    return err;
}

int socket_listen(p_socket ps, int backlog) {
    int err = IO_DONE;
    socket_setblocking(ps);
    if (listen(*ps, backlog) < 0) err = errno;
    socket_setnonblocking(ps);
    return err;
}

int socket_connect(p_socket ps, SA *addr, socklen_t len, p_timeout tm) {
    int err;
    if (*ps == SOCKET_INVALID) return IO_CLOSED;
    do {
        if (connect(*ps, addr, len) == 0) return IO_DONE;
    } while ((err = errno) == EINTR);
    if (err != EINPROGRESS && !XZ_IS_AGAIN(err)) return err;
    if (timeout_iszero(tm)) return IO_TIMEOUT;
    err = socket_waitfd(ps, WAITFD_C, tm);
    if (err == IO_CLOSED) {
        int so_err = 0;
        socklen_t optlen = sizeof(so_err);
        if (getsockopt(*ps, SOL_SOCKET, SO_ERROR, &so_err, &optlen) == 0 && so_err != 0)
            return so_err;
        if (recv(*ps, (char *)&so_err, 0, 0) == 0) return IO_DONE;
        return errno ? errno : IO_CLOSED;
    }
    return err;
}

int socket_accept(p_socket ps, p_socket pa, SA *addr, socklen_t *len, p_timeout tm) {
    if (*ps == SOCKET_INVALID) return IO_CLOSED;
    for (;;) {
        int err;
        if ((*pa = accept(*ps, addr, len)) != SOCKET_INVALID) return IO_DONE;
        err = errno;
        if (err == EINTR) continue;
        if (!XZ_IS_AGAIN(err) && err != ECONNABORTED) return err;
        if ((err = socket_waitfd(ps, WAITFD_R, tm)) != IO_DONE) return err;
    }
}

int socket_send(p_socket ps, const char *data, size_t count, size_t *sent, p_timeout tm) {
    int err;
    *sent = 0;
    if (*ps == SOCKET_INVALID) return IO_CLOSED;
    for (;;) {
#ifdef MSG_NOSIGNAL
        ssize_t put = send(*ps, data, count, MSG_NOSIGNAL);
#else
        ssize_t put = send(*ps, data, count, 0);
#endif
        if (put >= 0) {
            *sent = (size_t)put;
            return IO_DONE;
        }
        err = errno;
        if (err == EPIPE) return IO_CLOSED;
        if (err == EINTR) continue;
        if (!XZ_IS_AGAIN(err)) return err;
        if ((err = socket_waitfd(ps, WAITFD_W, tm)) != IO_DONE) return err;
    }
}

int socket_sendto(p_socket ps, const char *data, size_t count, size_t *sent,
                  SA *addr, socklen_t len, p_timeout tm) {
    int err;
    *sent = 0;
    if (*ps == SOCKET_INVALID) return IO_CLOSED;
    for (;;) {
#ifdef MSG_NOSIGNAL
        ssize_t put = sendto(*ps, data, count, MSG_NOSIGNAL, addr, len);
#else
        ssize_t put = sendto(*ps, data, count, 0, addr, len);
#endif
        if (put >= 0) {
            *sent = (size_t)put;
            return IO_DONE;
        }
        err = errno;
        if (err == EPIPE) return IO_CLOSED;
        if (err == EINTR) continue;
        if (!XZ_IS_AGAIN(err)) return err;
        if ((err = socket_waitfd(ps, WAITFD_W, tm)) != IO_DONE) return err;
    }
}

int socket_recv(p_socket ps, char *data, size_t count, size_t *got, p_timeout tm) {
    int err;
    *got = 0;
    if (*ps == SOCKET_INVALID) return IO_CLOSED;
    for (;;) {
        ssize_t taken = recv(*ps, data, count, 0);
        if (taken > 0) {
            *got = (size_t)taken;
            return IO_DONE;
        }
        err = errno;
        if (taken == 0) return IO_CLOSED;
        if (err == EINTR) continue;
        if (!XZ_IS_AGAIN(err)) return err;
        if ((err = socket_waitfd(ps, WAITFD_R, tm)) != IO_DONE) return err;
    }
}

int socket_recvfrom(p_socket ps, char *data, size_t count, size_t *got,
                    SA *addr, socklen_t *len, p_timeout tm) {
    int err;
    *got = 0;
    if (*ps == SOCKET_INVALID) return IO_CLOSED;
    for (;;) {
        ssize_t taken = recvfrom(*ps, data, count, 0, addr, len);
        if (taken > 0) {
            *got = (size_t)taken;
            return IO_DONE;
        }
        err = errno;
        if (taken == 0) return IO_CLOSED;
        if (err == EINTR) continue;
        if (!XZ_IS_AGAIN(err)) return err;
        if ((err = socket_waitfd(ps, WAITFD_R, tm)) != IO_DONE) return err;
    }
}

int socket_write(p_socket ps, const char *data, size_t count, size_t *sent, p_timeout tm) {
    return socket_send(ps, data, count, sent, tm);
}

int socket_read(p_socket ps, char *data, size_t count, size_t *got, p_timeout tm) {
    return socket_recv(ps, data, count, got, tm);
}

int socket_gethostbyaddr(const char *addr, socklen_t len, struct hostent **hp) {
    *hp = gethostbyaddr(addr, len, AF_INET);
    if (*hp) return IO_DONE;
    return h_errno ? h_errno : IO_UNKNOWN;
}

int socket_gethostbyname(const char *addr, struct hostent **hp) {
    *hp = gethostbyname(addr);
    if (*hp) return IO_DONE;
    return h_errno ? h_errno : IO_UNKNOWN;
}

const char *socket_hoststrerror(int err) {
    if (err <= 0) return io_strerror(err);
    switch (err) {
        case HOST_NOT_FOUND: return "host not found";
        default: return hstrerror(err);
    }
}

const char *socket_strerror(int err) {
    if (err <= 0) return io_strerror(err);
    switch (err) {
        case EADDRINUSE: return "address already in use";
        case EISCONN: return "already connected";
        case EACCES: return "permission denied";
        case ECONNREFUSED: return "connection refused";
        case ECONNABORTED: return "closed";
        case ECONNRESET: return "closed";
        case ETIMEDOUT: return "timeout";
        default: return strerror(err);
    }
}

const char *socket_ioerror(p_socket ps, int err) {
    (void)ps;
    return socket_strerror(err);
}

const char *socket_gaistrerror(int err) {
    if (err == 0) return NULL;
    switch (err) {
        case EAI_AGAIN: return "temporary failure in name resolution";
        case EAI_BADFLAGS: return "invalid value for ai_flags";
#ifdef EAI_BADHINTS
        case EAI_BADHINTS: return "invalid value for hints";
#endif
        case EAI_FAIL: return "non-recoverable failure in name resolution";
        case EAI_FAMILY: return "ai_family not supported";
        case EAI_MEMORY: return "memory allocation failure";
        case EAI_NONAME: return "host or service not provided, or not known";
#ifdef EAI_OVERFLOW
        case EAI_OVERFLOW: return "argument buffer overflow";
#endif
#ifdef EAI_PROTOCOL
        case EAI_PROTOCOL: return "resolved protocol is unknown";
#endif
        case EAI_SERVICE: return "service not supported for socket type";
        case EAI_SOCKTYPE: return "ai_socktype not supported";
#ifdef EAI_SYSTEM
        case EAI_SYSTEM: return strerror(errno);
#endif
        default: return gai_strerror(err);
    }
}

#endif /* !_WIN32 */
