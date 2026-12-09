/*
 * mutex_deadlock_demo_fixed - FIXED version of mutex_deadlock_demo.c (QNX 8.0).
 *
 * Only change: T2 locks accounts before audit, the same order as T1, so no
 * thread can hold one mutex while waiting for the other in reverse.
 *
 * Original description of the bug:
 *
 *   T1_transfer: lock(accounts) ... lock(audit)
 *   T2_report:   lock(audit)    ... lock(accounts)
 *
 * Each holds one mutex and waits (STATE_MUTEX) for the other: a 2-cycle in the
 * wait-for graph. Fix (mutex_deadlock_demo_fixed.c): both threads lock in the
 * same global order (accounts, then audit).
 *
 * APIs: pthread_mutex_lock/unlock, pthread_setname_np (pthread.h:251).
 * Build: qcc -Vgcc_ntox86_64 mutex_deadlock_demo_fixed.c -o mutex_deadlock_demo_fixed
 * Run:   ./mutex_deadlock_demo_fixed &   (runs forever, kill it to stop)
 */
#include <stdio.h>
#include <unistd.h>
#include <pthread.h>

#define DEMO_NAME "mutex_deadlock_demo_fixed"
#define T2_FIRST  accounts     /* FIX: same order as T1 */
#define T2_SECOND audit

static pthread_mutex_t accounts = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t audit = PTHREAD_MUTEX_INITIALIZER;

static void *transfer(void *arg)
{
    (void)arg;
    for (int i = 1;; i++) {
        pthread_mutex_lock(&accounts);
        usleep(100 * 1000);                 /* widen the race window */
        pthread_mutex_lock(&audit);
        printf("[T1] transfer %d done\n", i); fflush(stdout);
        pthread_mutex_unlock(&audit);
        pthread_mutex_unlock(&accounts);
        usleep(50 * 1000);
    }
    return NULL;
}

static void *report(void *arg)
{
    (void)arg;
    for (int i = 1;; i++) {
        pthread_mutex_lock(&T2_FIRST);
        usleep(100 * 1000);
        pthread_mutex_lock(&T2_SECOND);
        printf("[T2] report %d done\n", i); fflush(stdout);
        pthread_mutex_unlock(&T2_SECOND);
        pthread_mutex_unlock(&T2_FIRST);
        usleep(50 * 1000);
    }
    return NULL;
}

int main(void)
{
    pthread_t t1, t2;
    printf("%s pid %d\n", DEMO_NAME, getpid()); fflush(stdout);
    pthread_create(&t1, NULL, transfer, NULL);
    pthread_setname_np(t1, "T1_transfer");
    pthread_create(&t2, NULL, report, NULL);
    pthread_setname_np(t2, "T2_report");
    pthread_join(t1, NULL);
    return 0;
}
