/* crash_demo - test program for the host tool's error handling: crashes 200 ms after start. */
#include <stdio.h>
#include <unistd.h>
int main(void) { printf("crash_demo: about to crash\n"); fflush(stdout); usleep(200000); return *(volatile int *)0; }
