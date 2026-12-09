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
 *   sys/target_nto.h:551 _NTO_SYNC_WAITING (top bit of __owner)
 *   sys/states.h      STATE_* values
 *
 * Usage: qnx_doctor_scan [-p pid] [-n name-substring]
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

/* Read the mutex owner word (struct _sync.__owner) from the process address space. */
static int mutex_owner(pid_t pid, uint64_t addr, unsigned *owner)
{
    char path[64];
    snprintf(path, sizeof path, "/proc/%d/as", pid);
    int fd = open(path, O_RDONLY);
    if (fd < 0) return -1;
    struct _sync s;
    ssize_t n = pread(fd, &s, sizeof s, (off_t)addr);
    close(fd);
    if (n != (ssize_t)sizeof s) return -1;
    *owner = s.__owner;
    return 0;
}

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

    procfs_info pi;
    int pinfo_ok = devctl(ctl, DCMD_PROC_INFO, &pi, sizeof pi, NULL) == EOK;

    for (unsigned tid = 1;; ) {
        procfs_status st;
        memset(&st, 0, sizeof st);
        st.tid = tid;
        int rc = devctl(ctl, DCMD_PROC_TIDSTATUS, &st, sizeof st, NULL);
        if (rc != EOK) break;               /* no thread with id >= tid */

        char tname[_NTO_THREAD_NAME_MAX + 1];
        thread_name(ctl, st.tid, tname, sizeof tname);

        printf("{\"type\":\"thread\",\"pid\":%d,\"tid\":%u,\"proc\":", pid, (unsigned)st.tid);
        json_str(pname);
        printf(",\"name\":");
        json_str(tname);
        printf(",\"prio\":%u,\"real_prio\":%u,\"policy\":%u,\"state\":%u,\"state_name\":\"%s\"",
               st.priority, st.real_priority, st.policy, st.state, state_name(st.state));
        if (pinfo_ok) printf(",\"proc_prio\":%u,\"uid\":%d", pi.priority, (int)pi.uid);
        printf(",\"blocked_ns\":%llu", (unsigned long long)st.nsec_since_block);

        switch (st.state) {
        case STATE_SEND:
        case STATE_REPLY:
            printf(",\"wait\":{\"kind\":\"%s\",\"nd\":%u,\"pid\":%d,\"chid\":%d,\"coid\":%d,\"scoid\":%d}",
                   st.state == STATE_SEND ? "send" : "reply",
                   st.blocked.connect.nd, st.blocked.connect.pid, st.blocked.connect.chid,
                   st.blocked.connect.coid, st.blocked.connect.scoid);
            break;
        case STATE_RECEIVE:
            printf(",\"wait\":{\"kind\":\"receive\",\"chid\":%d}", st.blocked.channel.chid);
            break;
        case STATE_MUTEX:
        case STATE_CONDVAR:
        case STATE_SEM:
        case STATE_RWLOCK_READ:
        case STATE_RWLOCK_WRITE:
        case STATE_BARRIER: {
            uint64_t addr = st.blocked.sync.sync;
            printf(",\"wait\":{\"kind\":\"%s\",\"id\":%lld,\"addr\":\"0x%llx\"",
                   st.state == STATE_MUTEX ? "mutex" : "sync",
                   (long long)st.blocked.sync.id, (unsigned long long)addr);
            unsigned owner;
            if (st.state == STATE_MUTEX && mutex_owner(pid, addr, &owner) == 0)
                printf(",\"owner_raw\":\"0x%x\",\"owner_tid\":%u", owner, owner & ~_NTO_SYNC_WAITING);
            printf("}");
            break;
        }
        case STATE_JOIN:
            printf(",\"wait\":{\"kind\":\"join\",\"tid\":%u}", (unsigned)st.blocked.join.tid);
            break;
        default:
            break;
        }
        printf("}\n");
        tid = st.tid + 1;
    }
    close(ctl);
}

int main(int argc, char **argv)
{
    pid_t only = 0;
    const char *filter = NULL;
    int c;
    while ((c = getopt(argc, argv, "p:n:")) != -1) {
        if (c == 'p') only = atoi(optarg);
        else if (c == 'n') filter = optarg;
        else { fprintf(stderr, "usage: %s [-p pid] [-n name]\n", argv[0]); return 2; }
    }

    struct utsname u;
    uname(&u);
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    printf("{\"type\":\"meta\",\"scanner\":\"qnx_doctor_scan 0.1\",\"host\":");
    json_str(u.nodename);
    printf(",\"sysname\":");
    json_str(u.sysname);
    printf(",\"release\":");
    json_str(u.release);
    printf(",\"machine\":");
    json_str(u.machine);
    printf(",\"time\":%lld,\"euid\":%d}\n", (long long)ts.tv_sec, (int)geteuid());

    if (only) { scan_pid(only, filter); return 0; }

    DIR *d = opendir("/proc");
    if (!d) { perror("opendir /proc"); return 1; }
    struct dirent *e;
    while ((e = readdir(d)) != NULL) {
        char *end;
        long pid = strtol(e->d_name, &end, 10);
        if (*end || pid <= 0) continue;
        scan_pid((pid_t)pid, filter);
    }
    closedir(d);
    return 0;
}
