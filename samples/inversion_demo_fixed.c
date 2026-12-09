/*
 * inversion_demo_fixed - FIXED version of inversion_demo.c (QNX 8.0).
 *
 * Only change: the mutex uses PTHREAD_PRIO_INHERIT, so while H waits, L runs at
 * H's priority (30), beats M (20), finishes its work and unlocks quickly.
 *
 * Original description of the bug:
 *
 * All threads are SCHED_FIFO and pinned to CPU 0.
 *   L_logger  (prio 10) locks the mutex and needs ~LOW_WORK_MS of CPU inside it.
 *   H_control (prio 30) wants the same mutex 50 ms later -> blocks (STATE_MUTEX).
 *   M_hog     (prio 20) starts 100 ms later and burns CPU for hog_ms.
 * M outranks L, so L never runs, never unlocks, and H (the most urgent thread)
 * waits for the whole of M's run: a medium-priority thread delays a high one.
 *
 * The bug: the mutex is created with PTHREAD_PRIO_NONE (pthread.h:161), which turns
 * off QNX's default priority inheritance (PTHREAD_PRIO_INHERIT = 0, pthread.h:160).
 * Fix (inversion_demo_fixed.c): use PTHREAD_PRIO_INHERIT so L is boosted to 30.
 *
 * APIs: pthread_mutexattr_setprotocol (pthread.h:366), pthread_attr_setinheritsched/
 *       setschedpolicy/setschedparam (pthread.h:212-214), PTHREAD_EXPLICIT_SCHED (pthread.h:119),
 *       ThreadCtl(_NTO_TCTL_RUNMASK) (sys/neutrino.h:434,840), CLOCK_THREAD_CPUTIME_ID (time.h:101).
 * Build: qcc -Vgcc_ntox86_64 inversion_demo_fixed.c -o inversion_demo_fixed
 * Run:   ./inversion_demo_fixed [hog_ms]   (default 6000; may need root for FIFO priorities)
 */
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <unistd.h>
#include <time.h>
#include <pthread.h>
#include <sched.h>
#include <sys/neutrino.h>

#define MUTEX_PROTOCOL  PTHREAD_PRIO_INHERIT   /* FIX: priority inheritance */
#define DEMO_NAME       "inversion_demo_fixed"
#define LOW_WORK_MS     300

static pthread_mutex_t lock;
static long hog_ms = 6000;
static struct timespec t0;

static double now_ms(clockid_t clk)
{
    struct timespec ts;
    clock_gettime(clk, &ts);
    return ts.tv_sec * 1000.0 + ts.tv_nsec / 1e6;
}
static double since_start(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (ts.tv_sec - t0.tv_sec) * 1000.0 + (ts.tv_nsec - t0.tv_nsec) / 1e6;
}

static void pin_cpu0(void)
{
    if (ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)0x1) == -1)
        perror("ThreadCtl RUNMASK");
}

/* Burn `ms` of this thread's own CPU time (so preemption stretches wall time). */
static void cpu_work(double ms)
{
    double end = now_ms(CLOCK_THREAD_CPUTIME_ID) + ms;
    while (now_ms(CLOCK_THREAD_CPUTIME_ID) < end) { }
}

static void *low(void *arg)
{
    (void)arg;
    pin_cpu0();
    pthread_mutex_lock(&lock);
    printf("[%7.1f ms] L (prio 10) locked the mutex\n", since_start()); fflush(stdout);
    cpu_work(LOW_WORK_MS);
    pthread_mutex_unlock(&lock);
    printf("[%7.1f ms] L unlocked the mutex\n", since_start()); fflush(stdout);
    return NULL;
}

static void *high(void *arg)
{
    (void)arg;
    pin_cpu0();
    double t = since_start();
    printf("[%7.1f ms] H (prio 30) wants the mutex\n", t); fflush(stdout);
    pthread_mutex_lock(&lock);
    double waited = since_start() - t;
    pthread_mutex_unlock(&lock);
    printf("[%7.1f ms] H got the mutex after waiting %.1f ms\n", since_start(), waited);
    printf("RESULT %s: high-priority thread waited %.1f ms for the mutex\n", DEMO_NAME, waited);
    fflush(stdout);
    return NULL;
}

static void *medium(void *arg)
{
    (void)arg;
    pin_cpu0();
    printf("[%7.1f ms] M (prio 20) starts burning CPU for %ld ms\n", since_start(), hog_ms); fflush(stdout);
    double end = now_ms(CLOCK_MONOTONIC) + hog_ms;
    while (now_ms(CLOCK_MONOTONIC) < end) { }
    printf("[%7.1f ms] M done\n", since_start()); fflush(stdout);
    return NULL;
}

static pthread_t start(void *(*fn)(void *), int prio, const char *name)
{
    pthread_attr_t a;
    struct sched_param sp = { .sched_priority = prio };
    pthread_attr_init(&a);
    pthread_attr_setinheritsched(&a, PTHREAD_EXPLICIT_SCHED);
    pthread_attr_setschedpolicy(&a, SCHED_FIFO);
    pthread_attr_setschedparam(&a, &sp);
    pthread_t t;
    int rc = pthread_create(&t, &a, fn, NULL);
    if (rc) { fprintf(stderr, "pthread_create %s: %s\n", name, strerror(rc)); exit(1); }
    pthread_setname_np(t, name);
    return t;
}

int main(int argc, char **argv)
{
    if (argc > 1) hog_ms = atol(argv[1]);
    clock_gettime(CLOCK_MONOTONIC, &t0);

    /* main runs above everyone on CPU 0 so it can start threads on schedule */
    struct sched_param sp = { .sched_priority = 50 };
    int rc = pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    if (rc) { fprintf(stderr, "setschedparam: %s (try as root)\n", strerror(rc)); return 1; }
    pin_cpu0();
    pthread_setname_np(pthread_self(), "main");

    pthread_mutexattr_t ma;
    pthread_mutexattr_init(&ma);
    pthread_mutexattr_setprotocol(&ma, MUTEX_PROTOCOL);
    pthread_mutex_init(&lock, &ma);

    printf("%s pid %d, mutex protocol %s, hog %ld ms\n", DEMO_NAME, getpid(),
           MUTEX_PROTOCOL == PTHREAD_PRIO_INHERIT ? "PRIO_INHERIT" : "PRIO_NONE", hog_ms);
    fflush(stdout);

    pthread_t tl = start(low, 10, "L_logger");
    usleep(50 * 1000);
    pthread_t th = start(high, 30, "H_control");
    usleep(50 * 1000);
    pthread_t tm = start(medium, 20, "M_hog");

    pthread_join(th, NULL);
    pthread_join(tl, NULL);
    pthread_join(tm, NULL);
    return 0;
}
