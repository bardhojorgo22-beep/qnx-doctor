# Samples

Buggy programs for QNX Doctor to find, each with a fixed twin. Build with
`qcc -Vgcc_ntox86_64 <file>.c -o <file>` and copy to the target.

| Buggy | Bug | Fixed | Fix |
|---|---|---|---|
| `deadlock_demo.c` | 3 processes in a SEND/REPLY cycle (A->B->C->A) | `deadlock_demo_fixed.c` | C notifies A with `MsgSendPulse` (non-blocking) |
| `inversion_demo.c` | Priority inversion: `PTHREAD_PRIO_NONE` mutex, H(30) waits on L(10) while M(20) hogs CPU 0 | `inversion_demo_fixed.c` | `PTHREAD_PRIO_INHERIT` |
| `mutex_deadlock_demo.c` | Two threads lock two mutexes in opposite order | `mutex_deadlock_demo_fixed.c` | Same lock order everywhere |
| `noreply_demo.c` | Server drops an invalid request without `MsgReply`, client hangs | `noreply_demo_fixed.c` | `MsgError(rcvid, EINVAL)` |

Measured on QNX 8.0 in QEMU (see docs/DEVLOG.md): inversion_demo with a 6000 ms hog, H waited 6251 ms vs 250.9 ms fixed;
with `inversion_demo 1500` (as in scripts/demo.sh) 1,756 ms vs 253 ms.
