/*
 * noreply_demo_fixed - FIXED version of noreply_demo.c (QNX 8.0).
 *
 * Only change: the server answers an invalid request with MsgError(rcvid, EINVAL),
 * so the client's MsgSend() returns -1 with errno EINVAL instead of blocking forever.
 *
 * Original description of the bug:
 *
 * The client process sends request 1 (valid) and request 2 (invalid). The server
 * process validates each request; for an invalid one it logs the error and goes
 * straight back to MsgReceive() without MsgReply()/MsgError(). The client stays
 * REPLY-blocked forever while the server sits idle in RECEIVE: no cycle, just a
 * message nobody will ever answer.
 *
 * Fix (noreply_demo_fixed.c): answer the bad request with MsgError(rcvid, EINVAL).
 *
 * APIs: ChannelCreate/ConnectAttach/MsgSend/MsgReceive/MsgReply/MsgError
 *       (sys/neutrino.h:732,739,759,775,781,807), _NTO_SIDE_CHANNEL (neutrino.h:565).
 * Build: qcc -Vgcc_ntox86_64 noreply_demo_fixed.c -o noreply_demo_fixed
 */
#include <stdio.h>
#include <stdlib.h>
#include <errno.h>
#include <string.h>
#include <unistd.h>
#include <signal.h>
#include <pthread.h>
#include <sys/neutrino.h>
#include <sys/wait.h>

#define DEMO_NAME "noreply_demo_fixed"
#define ANSWER_ERRORS 1              /* FIX: every request gets an answer */

static pid_t server;
static void stop(int sig) { (void)sig; if (server > 0) kill(server, SIGKILL); _exit(0); }

int main(void)
{
    int fds[2];
    if (pipe(fds)) { perror("pipe"); return 1; }
    server = fork();
    if (server == 0) {                                     /* server process */
        pthread_setname_np(pthread_self(), "server");
        int chid = ChannelCreate(0);
        write(fds[1], &chid, sizeof chid);
        for (;;) {
            int req;
            rcvid_t rcvid = MsgReceive(chid, &req, sizeof req, NULL);
            if (rcvid <= 0) continue;
            if (req < 0) {
                printf("[server] request %d is invalid\n", req); fflush(stdout);
                if (ANSWER_ERRORS) MsgError(rcvid, EINVAL);
                continue;
            }
            int answer = req * 2;
            MsgReply(rcvid, 0, &answer, sizeof answer);
        }
    }
    signal(SIGTERM, stop);
    signal(SIGINT, stop);
    int chid;
    if (read(fds[0], &chid, sizeof chid) != sizeof chid) { perror("read"); return 1; }
    int coid = ConnectAttach(0, server, chid, _NTO_SIDE_CHANNEL, 0);
    if (coid == -1) { perror("ConnectAttach"); return 1; }
    pthread_setname_np(pthread_self(), "client");
    printf("%s: client pid %d, server pid %d\n", DEMO_NAME, getpid(), server); fflush(stdout);

    int reqs[] = { 21, -1, 5 };
    for (int i = 0; i < 3; i++) {
        int answer = 0;
        long rc = MsgSend(coid, &reqs[i], sizeof reqs[i], &answer, sizeof answer);
        if (rc == -1) printf("[client] request %d failed: %s\n", reqs[i], strerror(errno));
        else printf("[client] request %d -> %d\n", reqs[i], answer);
        fflush(stdout);
    }
    printf("[client] all requests answered\n"); fflush(stdout);
    pause();                                                /* stay alive so QNX Doctor can look */
    stop(0);
    return 0;
}
