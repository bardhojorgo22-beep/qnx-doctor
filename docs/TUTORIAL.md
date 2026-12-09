# QNX Doctor codelab: find a deadlock, fix it, prove it is gone

Time: about 10 minutes. You run a buggy QNX program, QNX Doctor finds the deadlock and shows it in a report,
you look at the one-line fix, run the fixed program, and get a clean report.

Every command below was run on QNX SDP 8.0 with the x86_64 QEMU target in WSL2 Ubuntu 24.04. The output shown
is real output from those runs (pids and times will differ on yours).

## What you need

- QNX SDP 8.0 installed at `~/qnx800` and the QEMU Quick Start Target Image unpacked
  (`~/qnx800/images/qemu`, see the README).
- This repository at `~/qnx-doctor-repo`.
- Python 3 (any recent version, standard library only).

## 1. Boot the QNX target

Open a **separate** terminal and leave it running (stop QEMU later with Ctrl+A, then x):

```
~/qnx-doctor-repo/scripts/boot-qnx.sh
```

Wait for the `login:` prompt. You do not need to log in there.

## 2. One-time: ssh key login to the target

QNX Doctor drives the target over ssh, so it needs a key instead of a password prompt.
Skip this if `ssh -p 2222 qnxuser@localhost uname -a` already works without a password.

```
[ -f ~/.ssh/id_ed25519 ] || ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519
ssh-copy-id -p 2222 qnxuser@localhost
```

The password is `qnxuser`. Check it:

```
ssh -p 2222 qnxuser@localhost uname -a
```

```
QNX qnxqemu 8.0.0 2026/06/05-16:26:03EDT x86pc x86_64
```

## 3. Build the scanner and the samples

In your normal terminal:

```
cd ~/qnx-doctor-repo
source ~/qnx800/qnxsdp-env.sh
python3 host/qnx_doctor.py build
```

```
qcc scanner/qnx_doctor_scan.c
qcc samples/deadlock_demo.c
qcc samples/deadlock_demo_fixed.c
qcc samples/inversion_demo.c
qcc samples/inversion_demo_fixed.c
qcc samples/mutex_deadlock_demo.c
qcc samples/mutex_deadlock_demo_fixed.c
qcc samples/noreply_demo.c
qcc samples/noreply_demo_fixed.c
```

## 4. Run the buggy program

`deadlock_demo` starts three processes. A sends a job to B, B forwards it to C, and C sends a
notification back to A with a blocking `MsgSend()`. A is still waiting for B's reply, so it never receives C's message.

```
python3 host/qnx_doctor.py run --trace deadlock_demo
```

```
--- app output on target ---
deadlock_demo: A=14069793 B=14069794 C=14069795 (Ctrl+C or kill 14057502 to stop)
[A pid 14069793] sending job 1 to B
[C pid 14069795] notifying A (blocking MsgSend)
---
kernel trace: 154645 thread events, saved runs/deadlock_demo-20261209-025813.kev.gz
threads: 4, wait-for edges: 3, findings: 1
  [critical] Deadlock: A_client → B_server → C_server → A_client
report data: report/data.js  (raw capture: runs/deadlock_demo-20261209-025813.jsonl)
```

What happened: the tool copied the program and the scanner to the target, started `tracelogger`, started the
program, read every thread's state from `/proc` every 50 ms for 3 seconds, stopped the program, fetched the kernel
trace and analyzed both. Without `--trace` it skips the kernel trace and builds the timeline from the 50 ms samples.

## 5. Look at the report

```
explorer.exe "$(wslpath -w report/index.html)"
```

This opens the report in your Windows browser (`explorer.exe` prints nothing and returns exit code 1 even when it
works; that is normal). The page opens on the newest buggy `deadlock_demo` run, which is the one you just made.
You should see:

- **A red verdict at the top**: `DEADLOCK: deadlock_demo is frozen for good`, one sentence in plain English, and the
  known fix as a small diff (shown only; QNX Doctor never edits your code).
- **Findings**: one CRITICAL finding, `Deadlock: A_client → B_server → C_server → A_client`, with the suggested fix:
  *C_server's MsgSend to A_client is never received, because A_client is itself blocked. ... make that hop
  non-blocking (MsgSendPulse instead of MsgSend).*
- **Thread states over time**: all three threads go from idle to blocked at about 284 ms and stay blocked (in our run the kernel
  trace shows A blocking at 284.08 ms, B at 284.10 ms and C at 284.13 ms).
  A and B are orange (blocked on REPLY), C is purple (blocked on SEND). A red line marks "deadlock forms".
- **Wait-for graph · time-travel replay**: a closed red triangle A → B → C → A. Press **Play**, or drag the slider:
  the replay is zoomed on the 0.08 ms around the deadlock, and you watch A block on B, then B on C, and the loop
  turn red at the moment C blocks on A. The lanes under the graph and the dashed line in the timeline show the
  same moment. All of it comes from the kernel trace.
- **Delay per thread**: each of the three threads blocked for the rest of the capture.

## 6. The fix

```
diff -u samples/deadlock_demo.c samples/deadlock_demo_fixed.c
```

The important lines:

```
-                if (MsgSend(coid, "done", 5, reply, sizeof reply) == -1) die("C MsgSend");
+                if (MsgSendPulse(coid, 10, _PULSE_CODE_MINAVAIL, 1) == -1) die("C MsgSendPulse");
```

A pulse does not block the sender, so C replies to B, B replies to A, and A picks up the pulse afterwards.
Blocking messages now only flow one way: A → B → C.

## 7. Run the fixed program

```
python3 host/qnx_doctor.py run --trace deadlock_demo_fixed
```

```
kernel trace: 157129 thread events, saved runs/deadlock_demo_fixed-20261209-025828.kev.gz
threads: 4, wait-for edges: 0, findings: 0
  no deadlock or priority inversion found
report data: report/data.js  (raw capture: runs/deadlock_demo_fixed-20261209-025828.jsonl)
```

In the report, pick **Latest run (report/data.js)** in the **Run** menu (or open `report/index.html#run=latest`):
the page opens on the buggy deadlock demo by default, and "Latest run" is whatever the last command wrote. The
verdict turns green (**✓ HEALTHY**), Findings shows **✓ CLEAN**, the wait-for graph is empty, and the timeline shows the
threads running jobs and going back to idle.

## 8. Compare before and after

Scroll to **Before and after the fix**. For `deadlock_demo` it shows the longest block in each run, for example
`A_client blocked ≥ 3,167 ms (never recovered) → 0.10 ms after the fix`. The "after" number changes from run to
run (0.1 to 71.3 ms in our saved runs): it is the longest normal wait, often A waiting a moment for the filesystem
while it writes its log, not a wait on another demo thread. Use the **Run** menu at the top, or
**Open this run**, to switch between any saved runs in `runs/`.

## Bonus: priority inversion

```
python3 host/qnx_doctor.py run --trace inversion_demo 1500
python3 host/qnx_doctor.py run --trace inversion_demo_fixed 1500
```

```
RESULT inversion_demo: high-priority thread waited 1755.7 ms for the mutex
  [serious] Priority inversion: H_control (prio 30) waited 1756 ms on L_logger (prio 10)
...
RESULT inversion_demo_fixed: high-priority thread waited 252.9 ms for the mutex
  no deadlock or priority inversion found
```

The buggy version creates its mutex with `PTHREAD_PRIO_NONE`, so the low-priority holder L_logger is starved by
M_hog and the high-priority H_control waits about 1.75 s. The fix is `PTHREAD_PRIO_INHERIT` (the QNX default).
In the fixed run's timeline, hover over L_logger's blue blocks: the tooltip says
`L_logger at prio 30 (base 10)`, which is the inherited priority, read straight from the kernel trace.

## If something goes wrong

- `Permission denied (publickey,password)`: redo step 2.
- `Connection refused` on port 2222: the target is not booted (step 1), or still booting.
- `samples/deadlock_demo not found`: run step 3 first, in the same terminal after `source ~/qnx800/qnxsdp-env.sh`.
- `warning: kernel trace unusable ...`: the report still works, with a timeline from the 50 ms samples instead.
