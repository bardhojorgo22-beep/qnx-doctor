/*
 * qnx_doctor_scan - QNX Doctor target-side scanner (QNX 8.0).
 *
 * Walks /proc, and for every thread of every process prints one JSON line with
 * pid, tid, names, priority, scheduling state and, for blocked threads, the
 * object the thread waits on. The host tool builds the wait-for graph from this.
 *
 * APIs used (all verified against the QNX SDP 8.0 headers):
 *   sys/procfs.h:247  DCMD_PROC_TIDSTATUS  -> procfs_status (= debug_thread_t, procfs.h:50)
 *   sys/procfs.h:166  DCMD_PROC_INFO       -> procfs_info   (= debug_process_t, procfs.h:47)
 *   sys/procfs.h:382  DCMD_PROC_THREADCTL  -> procfs_threadctl (procfs.h:103)
 *   sys/neutrino.h:441 _NTO_TCTL_NAME, neutrino.h:478 struct _thread_name
 *   sys/debug.h:209   debug_thread64_t: state, priority, real_priority, policy,
 *                     blocked.connect{nd,pid,coid,chid}, blocked.channel.chid,
 *                     blocked.sync{id,sync}, blocked.join.tid, nsec_since_block
 *   sys/target_nto.h:262 struct _sync { __count; __owner }  (owner = tid for mutexes)
 *   sys/target_nto.h:552 _NTO_SYNC_OWNER_MASK; the owner word is the owning thread's
 *                     __tls()->__owner (sys/inline_mutex.h:65,102), read from each thread's
 *                     TLS (struct _thread_local_storage, sys/storage.h:52-60), found just below
 *                     debug_thread_t.tls by matching its __pid/__tid fields
 *   sys/states.h      STATE_* values
 *
 * Usage: qnx_doctor_scan [-p pid] [-n name-substring] [-i interval_ms -c count]
 *   -i/-c take `count` samples `interval_ms` apart; each begins with a {"type":"sample","t_ms":..} line.
 * Reading other users' processes (and mutex memory via /proc/<pid>/as) needs root.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#include <dirent.h>
#include <time.h>
#include <devctl.h>
#include <sys/procfs.h>
#include <sys/debug.h>
#include <sys/neutrino.h>
#include <sys/states.h>
#include <sys/utsname.h>
#include <sys/storage.h>

static const char *state_name(unsigned s)
{
    switch (s) {
    case STATE_DEAD: return "DEAD";
    case STATE_RUNNING: return "RUNNING";
    case STATE_READY: return "READY";
    case STATE_STOPPED: return "STOPPED";
    case STATE_SEND: return "SEND";
    case STATE_RECEIVE: return "RECEIVE";
    case STATE_REPLY: return "REPLY";
    case STATE_MQ_SEND: return "MQ_SEND";
    case STATE_MQ_RECEIVE: return "MQ_RECEIVE";
    case STATE_WAITPAGE: return "WAITPAGE";
    case STATE_SIGSUSPEND: return "SIGSUSPEND";
    case STATE_SIGWAITINFO: return "SIGWAITINFO";
    case STATE_NANOSLEEP: return "NANOSLEEP";
    case STATE_MUTEX: return "MUTEX";
    case STATE_CONDVAR: return "CONDVAR";
    case STATE_JOIN: return "JOIN";
    case STATE_INTR: return "INTR";
    case STATE_SEM: return "SEM";
    case STATE_WAITCTX: return "WAITCTX";
    case STATE_RWLOCK_READ: return "RWLOCK_READ";
    case STATE_RWLOCK_WRITE: return "RWLOCK_WRITE";
    case STATE_BARRIER: return "BARRIER";
    case STATE_PIPE: return "PIPE";
    case STATE_CREATE: return "CREATE";
    case STATE_DESTROY: return "DESTROY";
    case STATE_MUON_MUTEX: return "MUON_MUTEX";
    case STATE_TRACEBUFFER: return "TRACEBUFFER";
    case STATE_INTR_ATTACH_EV: return "INTR_ATTACH_EV";
    case STATE_TIMER_DELEGATE: return "TIMER_DELEGATE";
    case STATE_SEND_NOTIFY: return "SEND_NOTIFY";
    default: return "UNKNOWN";
    }
}

/* Print s as a JSON string literal. */
static void json_str(const char *s)
{
    putchar('"');
    for (; *s; s++) {
        unsigned char c = (unsigned char)*s;
        if (c == '"' || c == '\\') { putchar('\\'); putchar(c); }
        else if (c < 0x20) printf("\\u%04x", c);
        else putchar(c);
    }
    putchar('"');
}

/* Process name: basename of argv[0] from /proc/<pid>/cmdline. */
static void proc_name(pid_t pid, char *out, size_t len)
{
    char path[64];
    snprintf(path, sizeof path, "/proc/%d/cmdline", pid);
    out[0] = '\0';
    int fd = open(path, O_RDONLY);
    if (fd < 0) return;
    char buf[512];
    ssize_t n = read(fd, buf, sizeof buf - 1);
    close(fd);
    if (n <= 0) return;
    buf[n] = '\0';
    const char *base = strrchr(buf, '/');
    base = base ? base + 1 : buf;
    snprintf(out, len, "%s", base);
}

/* Thread name via DCMD_PROC_THREADCTL + _NTO_TCTL_NAME (new_name_len = -1 means read only). */
static void thread_name(int ctl, unsigned tid, char *out, size_t len)
{
    procfs_threadctl tc;
    struct _thread_name *tn = (struct _thread_name *)tc.data;
    memset(&tc, 0, sizeof tc);
    tc.tid = tid;
    tc.cmd = _NTO_TCTL_NAME;
    tn->new_name_len = -1;
    tn->name_buf_len = _NTO_THREAD_NAME_MAX;
    out[0] = '\0';
    if (devctl(ctl, DCMD_PROC_THREADCTL, &tc, sizeof tc, NULL) == EOK) {
        tn->name_buf[_NTO_THREAD_NAME_MAX - 1] = '\0';
        snprintf(out, len, "%s", tn->name_buf);
    }
}

/* Read `len` bytes at virtual address `addr` of the process (needs root). */
static int read_as(int as, uint64_t addr, void *buf, size_t len)
{
    if (as < 0 || addr == 0) return -1;
    return pread(as, buf, len, (off_t)addr) == (ssize_t)len ? 0 : -1;
}

/* Find the thread's struct _thread_local_storage (sys/storage.h:52) and return its __owner.
 * Observed on QNX 8.0 x86_64: the struct sits just below debug_thread_t.tls (at tls-128),
 * which the headers do not document, so instead of a fixed offset we search the 256 bytes
 * below tls for a struct whose __pid and __tid both match this thread. No match -> -1. */
static int tls_owner_key(int as, pid_t pid, const procfs_status *t, unsigned *key)
{
    enum { WIN = 256 };
    unsigned char buf[WIN + sizeof(struct _thread_local_storage)];
    if (t->tls < WIN || read_as(as, t->tls - WIN, buf, sizeof buf) != 0) return -1;
    for (int off = WIN; off >= 0; off -= 8) {
        const struct _thread_local_storage *c = (const void *)(buf + off);
        if (c->__pid == pid && c->__tid == (int)t->tid) { *key = c->__owner; return 0; }
    }
    /* Main thread: the struct is elsewhere, but a pointer to it is stored in the first
     * qwords at tls (observed at tls+16). Follow each candidate, validated the same way. */
    uint64_t ptrs[8];
    if (read_as(as, t->tls, ptrs, sizeof ptrs) != 0) return -1;
    for (int i = 0; i < 8; i++) {
        struct _thread_local_storage c;
        if (ptrs[i] && read_as(as, ptrs[i], &c, sizeof c) == 0 &&
            c.__pid == pid && c.__tid == (int)t->tid) { *key = c.__owner; return 0; }
    }
    return -1;
}

#define MAX_THREADS 4096

static void scan_pid(pid_t pid, const char *filter)
{
    char path[64], pname[512];
    proc_name(pid, pname, sizeof pname);
    if (filter && !strstr(pname, filter)) return;

    snprintf(path, sizeof path, "/proc/%d/ctl", pid);
    int ctl = open(path, O_RDONLY);
    if (ctl < 0) {
        printf("{\"type\":\"error\",\"pid\":%d,\"op\":\"open ctl\",\"errno\":%d,\"msg\":", pid, errno);
        json_str(strerror(errno));
        printf("}\n");
        return;
    }
    snprintf(path, sizeof path, "/proc/%d/as", pid);
    int as = open(path, O_RDONLY);                     /* -1 when not root: owner info is skipped */

    procfs_info pi;
    int pinfo_ok = devctl(ctl, DCMD_PROC_INFO, &pi, sizeof pi, NULL) == EOK;

    /* Pass 1: collect every thread's status and its TLS owner key.
     * A locked mutex's __owner word (target_nto.h:268) holds the owner's
     * __tls()->__owner value (sys/inline_mutex.h:65,102; storage.h:60), so we read that
     * field from each thread's TLS (debug_thread_t.tls) to map mutex owner -> tid. */
    static procfs_status st[MAX_THREADS];
    static unsigned okey[MAX_THREADS];
    static int okey_ok[MAX_THREADS];
    int n = 0;
    for (unsigned tid = 1; n < MAX_THREADS; ) {
        memset(&st[n], 0, sizeof st[n]);
        st[n].tid = tid;
        if (devctl(ctl, DCMD_PROC_TIDSTATUS, &st[n], sizeof st[n], NULL) != EOK)
            break;                                     /* no thread with id >= tid */
        okey_ok[n] = tls_owner_key(as, pid, &st[n], &okey[n]) == 0;
        tid = st[n].tid + 1;
        n++;
    }

    /* Pass 2: print. */
    for (int i = 0; i < n; i++) {
        procfs_status *t = &st[i];
        char tname[_NTO_THREAD_NAME_MAX + 1];
        thread_name(ctl, t->tid, tname, sizeof tname);

        printf("{\"type\":\"thread\",\"pid\":%d,\"tid\":%u,\"proc\":", pid, (unsigned)t->tid);
        json_str(pname);
        printf(",\"name\":");
        json_str(tname);
        printf(",\"prio\":%u,\"real_prio\":%u,\"policy\":%u,\"state\":%u,\"state_name\":\"%s\"",
               t->priority, t->real_priority, t->policy, t->state, state_name(t->state));
        if (pinfo_ok) printf(",\"proc_prio\":%u,\"uid\":%d", pi.priority, (int)pi.uid);
        printf(",\"last_cpu\":%u,\"blocked_ns\":%llu", t->last_cpu, (unsigned long long)t->nsec_since_block);
        if (okey_ok[i]) printf(",\"owner_key\":\"0x%x\"", okey[i]);

        switch (t->state) {
        case STATE_SEND:
        case STATE_REPLY:
            printf(",\"wait\":{\"kind\":\"%s\",\"nd\":%u,\"pid\":%d,\"chid\":%d,\"coid\":%d,\"scoid\":%d}",
                   t->state == STATE_SEND ? "send" : "reply",
                   t->blocked.connect.nd, t->blocked.connect.pid, t->blocked.connect.chid,
                   t->blocked.connect.coid, t->blocked.connect.scoid);
            break;
        case STATE_RECEIVE:
            printf(",\"wait\":{\"kind\":\"receive\",\"chid\":%d}", t->blocked.channel.chid);
            break;
        case STATE_MUTEX:
        case STATE_CONDVAR:
        case STATE_SEM:
        case STATE_RWLOCK_READ:
        case STATE_RWLOCK_WRITE:
        case STATE_BARRIER: {
            uint64_t addr = t->blocked.sync.sync;
            printf(",\"wait\":{\"kind\":\"%s\",\"id\":%lld,\"addr\":\"0x%llx\"",
                   t->state == STATE_MUTEX ? "mutex" : "sync",
                   (long long)t->blocked.sync.id, (unsigned long long)addr);
            struct _sync sy;
            if (t->state == STATE_MUTEX && read_as(as, addr, &sy, sizeof sy) == 0) {
                unsigned owner = sy.__owner & _NTO_SYNC_OWNER_MASK;   /* target_nto.h:552 */
                printf(",\"owner_raw\":\"0x%x\",\"owner_key\":\"0x%x\"", sy.__owner, owner);
                int found = 0;
                for (int j = 0; j < n && !found; j++)
                    if (okey_ok[j] && okey[j] == owner) {
                        printf(",\"owner_pid\":%d,\"owner_tid\":%u,\"owner_how\":\"tls\"", pid, (unsigned)st[j].tid);
                        found = 1;
                    }
                /* Fallback when the owner's TLS could not be read: every key read so far on
                 * QNX 8.0 equals ((pid << 16) | tid) & _NTO_SYNC_OWNER_MASK. Marked "inferred". */
                for (int j = 0; j < n && !found; j++)
                    if (((((unsigned)pid << 16) | (unsigned)st[j].tid) & _NTO_SYNC_OWNER_MASK) == owner) {
                        printf(",\"owner_pid\":%d,\"owner_tid\":%u,\"owner_how\":\"inferred\"", pid, (unsigned)st[j].tid);
                        found = 1;
                    }
            }
            printf("}");
            break;
        }
        case STATE_JOIN:
            printf(",\"wait\":{\"kind\":\"join\",\"tid\":%u}", (unsigned)t->blocked.join.tid);
            break;
        default:
            break;
        }
        printf("}\n");
    }
    if (as >= 0) close(as);
    close(ctl);
}

static void scan_all(pid_t only, const char *filter)
{
    if (only) { scan_pid(only, filter); return; }
    DIR *d = opendir("/proc");
    if (!d) { perror("opendir /proc"); exit(1); }
    struct dirent *e;
    while ((e = readdir(d)) != NULL) {
        char *end;
        long pid = strtol(e->d_name, &end, 10);
        if (*end || pid <= 0) continue;
        scan_pid((pid_t)pid, filter);
    }
    closedir(d);
}

static double mono_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000.0 + ts.tv_nsec / 1e6;
}

int main(int argc, char **argv)
{
    pid_t only = 0;
    const char *filter = NULL;
    long interval_ms = 0, count = 1;
    int c;
    while ((c = getopt(argc, argv, "p:n:i:c:")) != -1) {
        if (c == 'p') only = atoi(optarg);
        else if (c == 'n') filter = optarg;
        else if (c == 'i') interval_ms = atol(optarg);
        else if (c == 'c') count = atol(optarg);
        else {
            fprintf(stderr, "usage: %s [-p pid] [-n name] [-i interval_ms -c count]\n", argv[0]);
            return 2;
        }
    }
    if (count < 1) count = 1;

    struct utsname u;
    uname(&u);
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    printf("{\"type\":\"meta\",\"scanner\":\"qnx_doctor_scan 0.4\",\"host\":");
    json_str(u.nodename);
    printf(",\"sysname\":");
    json_str(u.sysname);
    printf(",\"release\":");
    json_str(u.release);
    printf(",\"machine\":");
    json_str(u.machine);
    printf(",\"time\":%lld,\"euid\":%d,\"interval_ms\":%ld,\"count\":%ld}\n",
           (long long)ts.tv_sec, (int)geteuid(), interval_ms, count);

    /* Repeated samples: each starts with a "sample" line holding its time since start. */
    double t0 = mono_ms();
    for (long k = 0; k < count; k++) {
        double due = t0 + (double)k * interval_ms;
        double now = mono_ms();
        if (due > now) {
            long us = (long)((due - now) * 1000.0);
            struct timespec d = { us / 1000000, (us % 1000000) * 1000 };
            nanosleep(&d, NULL);
        }
        /* cycles: ClockCycles() (x86_64/neutrino.h:32), the same counter that timestamps
         * tracelogger events, so the host can line samples up with a kernel trace. */
        printf("{\"type\":\"sample\",\"seq\":%ld,\"t_ms\":%.1f,\"cycles\":%llu}\n",
               k, mono_ms() - t0, (unsigned long long)ClockCycles());
        scan_all(only, filter);
        fflush(stdout);
    }
    return 0;
}
