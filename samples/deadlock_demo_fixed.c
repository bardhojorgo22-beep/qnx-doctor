/*
 * deadlock_demo_fixed - FIXED version of deadlock_demo.c (QNX 8.0).
 *
 * Only change: C notifies A with MsgSendPulse() (non-blocking, sys/neutrino.h:793)
 * instead of a blocking MsgSend(). Blocking messages now only flow one way,
 * A -> B -> C, so the wait-for graph has no cycle. A picks up the pulse with
 * MsgReceive() after its own MsgSend() returns.
 *
 * Original description of the bug, kept for reference:
 * Three processes in a SEND/REPLY cycle.
 *
 *   A (client)  --MsgSend-->  B (server)  --MsgSend-->  C (server)  --MsgSend--> A
 *
 * B forwards each job to C before replying. C "notifies" A with a blocking
 * MsgSend. A is still REPLY-blocked waiting for B, so it never calls
 * MsgReceive and C stays SEND-blocked on A. Nobody can proceed:
 *   A: REPLY on B,  B: REPLY on C,  C: SEND on A   -> cycle.
 *
 * Fix (deadlock_demo_fixed.c): C notifies A with a non-blocking pulse
 * (MsgSendPulse), so messages only block "downhill" A -> B -> C.
 *
 * APIs: ChannelCreate/ConnectAttach/MsgSend/MsgReceive/MsgReply (sys/neutrino.h:732,739,759,775,781),
 *       _NTO_SIDE_CHANNEL (neutrino.h:565), pthread_setname_np (pthread.h:251).
 * Build: qcc -Vgcc_ntox86_64 deadlock_demo_fixed.c -o deadlock_demo_fixed
 * Run:   ./deadlock_demo_fixed &   (runs jobs forever, kill it to stop)
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <signal.h>
#include <pthread.h>
#include <sys/neutrino.h>
#include <sys/wait.h>

struct peer { pid_t pid; int chid; };

static pid_t children[3];
static void stop_all(int sig)
{
    (void)sig;
    for (int i = 0; i < 3; i++) if (children[i] > 0) kill(children[i], SIGKILL);
    _exit(0);
}

static void die(const char *what) { perror(what); exit(1); }

static void role_main(char role, int chid, struct peer next)
{
    char tname[32];
    snprintf(tname, sizeof tname, "%c_%s", role, role == 'A' ? "client" : "server");
    pthread_setname_np(pthread_self(), tname);

    int coid = ConnectAttach(0, next.pid, next.chid, _NTO_SIDE_CHANNEL, 0);
    if (coid == -1) die("ConnectAttach");

    char msg[64], reply[64];
    for (int job = 1;; job++) {
        if (role == 'A') {
            usleep(300 * 1000);
            snprintf(msg, sizeof msg, "job %d", job);
            printf("[A pid %d] sending %s to B\n", getpid(), msg); fflush(stdout);
            if (MsgSend(coid, msg, sizeof msg, reply, sizeof reply) == -1) die("A MsgSend");
            printf("[A] job %d done: %s\n", job, reply); fflush(stdout);
            struct _pulse pulse;                       /* collect C's notification */
            if (MsgReceive(chid, &pulse, sizeof pulse, NULL) == 0)
                printf("[A] got pulse from C, value %d\n", pulse.value.sival_int);
        } else {
            rcvid_t rcvid = MsgReceive(chid, msg, sizeof msg, NULL);
            if (rcvid == -1) die("MsgReceive");
            if (role == 'B') {
                /* forward to C and wait for its answer before replying to A */
                if (MsgSend(coid, msg, sizeof msg, reply, sizeof reply) == -1) die("B MsgSend");
            } else {
                /* FIX: non-blocking notification back to A */
                if (MsgSendPulse(coid, 10, _PULSE_CODE_MINAVAIL, 1) == -1) die("C MsgSendPulse");
            }
            snprintf(reply, sizeof reply, "ok from %c", role);
            MsgReply(rcvid, 0, reply, sizeof reply);
        }
    }
}

int main(void)
{
    const char roles[3] = { 'A', 'B', 'C' };
    int up[3][2], down[3][2];
    struct peer peers[3];

    for (int i = 0; i < 3; i++) {
        if (pipe(up[i]) || pipe(down[i])) die("pipe");
        pid_t pid = fork();
        if (pid == -1) die("fork");
        if (pid == 0) {
            int chid = ChannelCreate(0);
            if (chid == -1) die("ChannelCreate");
            write(up[i][1], &chid, sizeof chid);          /* tell parent our chid */
            struct peer next;
            if (read(down[i][0], &next, sizeof next) != sizeof next) die("read peer");
            role_main(roles[i], chid, next);
            _exit(0);
        }
        peers[i].pid = children[i] = pid;
        if (read(up[i][0], &peers[i].chid, sizeof(int)) != sizeof(int)) die("read chid");
    }
    for (int i = 0; i < 3; i++)                            /* A->B, B->C, C->A */
        write(down[i][1], &peers[(i + 1) % 3], sizeof(struct peer));

    printf("deadlock_demo_fixed: A=%d B=%d C=%d (Ctrl+C or kill %d to stop)\n",
           peers[0].pid, peers[1].pid, peers[2].pid, getpid());
    fflush(stdout);

    signal(SIGTERM, stop_all);
    signal(SIGINT, stop_all);
    int status;
    pid_t w = wait(&status);                               /* returns only if a child dies */
    if (w > 0) printf("child %d exited\n", w);
    stop_all(0);
    return 0;
}
