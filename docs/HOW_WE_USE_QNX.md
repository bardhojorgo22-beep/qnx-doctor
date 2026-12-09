# How QNX Doctor uses QNX

For reviewers: every QNX-specific feature the project relies on, where it is in the code, and how to see it working.
All APIs below were looked up in the QNX SDP 8.0 headers (`~/qnx800/target/qnx/usr/include`) and run on the
QNX 8.0.0 x86_64 QEMU target. The exact header lines are cited in the source comments.

Quick check: `scripts/demo.sh` runs everything below against a live QNX target and writes real captures to `runs/`.

## 1. Inspecting a live system through procfs (`scanner/qnx_doctor_scan.c`)

The scanner runs on the target and reads each thread's scheduler state straight from the QNX process manager:

| QNX feature | Where | What it gives us |
|---|---|---|
| `DCMD_PROC_TIDSTATUS` (`sys/procfs.h:247`) | `scanner/qnx_doctor_scan.c:193` | per-thread state, priority, and what the thread is blocked on (`blocked.connect`, `blocked.sync`, ...) |
| `DCMD_PROC_INFO` (`sys/procfs.h:166`) | `scanner/qnx_doctor_scan.c:180` | process info for each pid |
| `DCMD_PROC_THREADCTL` + `_NTO_TCTL_NAME` (`sys/procfs.h:382`, `sys/neutrino.h:441`) | `scanner/qnx_doctor_scan.c:111-122` | thread names |
| `pread` on `/proc/<pid>/as` | `scanner/qnx_doctor_scan.c:132` | reads the owner of a mutex out of the target process's memory |
| `STATE_*` values (`sys/states.h`) | `scanner/qnx_doctor_scan.c` | SEND, REPLY, RECEIVE, MUTEX, JOIN, READY, RUNNING, ... |

The scanner's thread counts and states were cross-checked against QNX's own `pidin` (see `docs/DEVLOG.md`).

## 2. Message passing: the deadlock demos (`samples/deadlock_demo*.c`)

QNX is a message-passing microkernel, and its blocking calls create the wait-for edges that QNX Doctor draws:
`MsgSend` blocks the sender (SEND state while the server has not received it, then REPLY state until it replies).

- `samples/deadlock_demo.c` builds a real three-process cycle with `ChannelCreate`, `ConnectAttach`, `MsgSend`,
  `MsgReceive` and `MsgReply`: A sends to B, B forwards to C, and C makes a blocking `MsgSend` back to A.
- `samples/deadlock_demo_fixed.c:54-70` is the canonical QNX fix: C notifies A with the non-blocking `MsgSendPulse`
  instead of a blocking `MsgSend`, so blocking messages only flow one way.
- QNX Doctor maps these states to graph edges in `host/qnx_doctor.py` and reports the cycle.

## 3. Priority inheritance: the inversion demos (`samples/inversion_demo*.c`)

QNX mutexes use priority inheritance by default. We found this while building the demo: the classic inversion
does not happen on QNX unless inheritance is switched off.

- `samples/inversion_demo.c:31` creates the mutex with `PTHREAD_PRIO_NONE` (the bug) and pins all threads to one CPU
  with `ThreadCtl(_NTO_TCTL_RUNMASK)` (line 54) and `SCHED_FIFO` (line 109).
- `samples/inversion_demo_fixed.c` uses `PTHREAD_PRIO_INHERIT`; the kernel trace shows the low-priority thread
  running at priority 30 while it holds the lock.
- Measured on the target: the high-priority thread waits **1753.5 ms** with the bug and **252.5 ms** with the fix
  (`runs/inversion_demo-*.jsonl`, `runs/inversion_demo_fixed-*.jsonl`).

## 4. Kernel tracing (`host/qnx_doctor.py`)

For an exact timeline QNX Doctor records a kernel event trace on the target and parses it on the host:

- `tracelogger` runs on the target (`host/qnx_doctor.py:702-703`) and writes a `.kev` file.
- The host parses it with the SDP's `traceprinter` (`host/qnx_doctor.py:241-250`) and turns THREAD-class events into
  the thread-state timeline (`host/qnx_doctor.py:235`).
- The raw traces are committed as `runs/*.kev.gz` (100,000+ thread events each) so reviewers can inspect them.
- If tracing fails, the tool falls back to the sampled timeline and says so in the report.

## 5. Toolchain and target

- QNX SDP 8.0, compiler `qcc -Vgcc_ntox86_64`, host tools from `~/qnx800/host/linux/x86_64`.
- Target: QNX 8.0.0 x86_64 Quick Start Target Image under QEMU/KVM (`scripts/boot-qnx.sh`), driven over ssh.
- `uname -a` on the target: `QNX qnxqemu 8.0.0 2026/06/05-16:26:03EDT x86pc x86_64`.

## What we did not do

- No QNX driver (DDK) work, no screen/GUI on the target (the QEMU image runs without graphics), no real hardware.
- Deadlock detection covers SEND/REPLY and mutex waits. Other blocking states (condvars, semaphores, ...) show up
  in the timeline but are not part of the cycle detection.
