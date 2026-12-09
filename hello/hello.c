#include <stdio.h>
#include <unistd.h>
#include <sys/utsname.h>

/* Smoke test: proves the QNX 8.0 cross-toolchain works end to end. */
int main(void) {
    struct utsname u;
    uname(&u);
#ifdef __QNXNTO__
    printf("Compiled for QNX Neutrino\n");
#endif
    printf("Hello from %s %s (%s), pid=%d\n", u.sysname, u.release, u.machine, (int)getpid());
    return 0;
}
