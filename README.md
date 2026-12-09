# QNX Doctor

**QNX Doctor finds deadlocks and priority inversions in QNX applications and shows them in a visual report.**
It runs a tiny scanner on the QNX target, records a kernel trace with `tracelogger`, and turns both into a
wait-for graph, a thread-state timeline, a per-thread delay chart and plain-language findings with a suggested fix.

**Live demo: <https://bardhojorgo22-beep.github.io/qnx-doctor/>**: the report on real captures from QNX 8.0,
opened on the deadlock. Press **Play** in the replay, or pick another run in the Run menu. No install needed.

Built for the QNX Global Hackathon, category **Developer Tooling and Host Tools**. License: MIT.

![Time-travel replay of a real kernel trace: A_client blocks on B_server, B_server on C_server, and when C_server blocks on A_client at 291.845 ms the loop turns red](docs/img/replay.gif)

*The replay above is a real kernel trace from QNX 8.0 (run `deadlock_demo-20261209-192849`): the whole deadlock
forms in 19 microseconds, 291.826 → 291.845 ms into the capture.*

| Before: the chain is forming | At 291.845 ms: the loop closes | After: frozen for good |
|---|---|---|
| ![Two grey edges: A_client waits on B_server, B_server waits on C_server; C_server is still running](docs/img/replay-before.png) | ![All three edges red: C_server is now SEND-blocked on A_client](docs/img/replay-at.png) | ![Whole capture: the threads stay blocked for the remaining 3.2 seconds](docs/img/replay-after.png) |

![Top of the report: a red DEADLOCK verdict, one plain-English sentence, and the known fix as a diff](docs/img/report-verdict.png)

## The problem

QNX systems are built from processes that talk by message passing (`MsgSend` / `MsgReceive` / `MsgReply`) and
threads that share mutexes. Two bugs from that style are hard to see:

- **Deadlock**: A waits for B's reply, B waits for C, C waits for A. Nothing crashes; the system just stops
  responding, and `pidin` shows a screen of `REPLY` and `SEND` states that you have to connect by hand.
- **Priority inversion**: a high-priority thread waits on a mutex held by a low-priority thread, and a
  medium-priority thread keeps the CPU. The urgent work is late by however long the medium thread runs.
  Nothing is "blocked forever", so it hides until a deadline is missed.

QNX Doctor answers "who is waiting on whom, since when, and why" from real kernel data, and says what to change.

## What the report shows

Open `report/index.html` (no build step, no server). It opens on the newest buggy `deadlock_demo` run;
`report/index.html#run=latest` (or **Latest run** in the Run menu) shows the run you made last. From top to bottom:

- **Verdict**: a big red **DEADLOCK** (orange for a priority inversion, green **HEALTHY** for a clean run), one
  plain-English sentence, and for the bundled demos the known fix as a small diff. The diff is shown only;
  QNX Doctor never edits your code.
- **Findings**: for example *CRITICAL: Deadlock: A_client → B_server → C_server → A_client*, with the measured
  block times ("Kernel trace: C_server was the last to block, at 291.5 ms; from then on none of these threads ran
  again") and a fix ("C_server's MsgSend to A_client is never received, because A_client is itself blocked ... make
  that hop non-blocking (MsgSendPulse instead of MsgSend)"). A clean run shows "✓ CLEAN".
- **Thread states over time**: one row per thread, colored by state (running, ready, blocked on SEND, blocked on
  REPLY, blocked on mutex, idle), drawn from every state change in the kernel trace. Tooltips give exact times and
  the priority at that moment, so you can see priority inheritance ("L_logger at prio 30 (base 10)").
  A red line marks when a deadlock formed; a shaded band marks a priority inversion.
- **Delay per thread**: stacked bars of time spent blocked on SEND, REPLY and mutexes and time spent ready
  (waiting for a CPU), largest first.
- **Wait-for graph with time-travel replay**: an arrow means "is blocked waiting on", labelled SEND, REPLY, MUTEX
  or JOIN. Press **Play** or drag the slider: an arrow appears the moment its thread blocks, and a deadlock loop turns
  red the moment it closes. The lanes under the graph and a dashed line in the timeline mark the same moment. *Who*
  waits on whom comes from the procfs scans, *when* from the kernel trace; nothing is interpolated. When the graph
  forms within under 1% of the capture (a deadlock closes in microseconds) the replay opens zoomed on that moment.
- **Before and after the fix**: for each demo, the buggy run next to the fixed run with the same arguments, with real
  numbers. "≥" marks a wait that was already running when the capture began or still running when it ended.
- A **Run** menu to open any saved run in `runs/`, a light/dark toggle, and a table view for every chart.

![Before and after view: deadlock_demo A_client blocked at least 3,210 ms, then 71.3 ms; inversion_demo H_control 1,756 ms, then 253 ms; mutex_deadlock_demo at least 3,401 ms, then at least 90.3 ms; noreply_demo at least 3,476 ms, then 0 ms](docs/img/report-before-after.png)

Measured results from the final from-scratch run (QNX 8.0 in QEMU, kernel trace; `runs/*-20261209-0306*`):

| Demo | Bug | Buggy run | Fixed run |
|---|---|---|---|
| `deadlock_demo` | 3 processes in a SEND/REPLY cycle | critical deadlock; A_client blocked ≥ 3,210 ms, never recovers | no findings |
| `inversion_demo 1500` | mutex without priority inheritance | serious inversion; H_control blocked 1,756 ms (the app itself measured 1,755.7 ms) | no findings; 253 ms (app: 252.9 ms) |
| `mutex_deadlock_demo` | two mutexes locked in opposite order | critical deadlock T1_transfer ⇄ T2_report; blocked ≥ 3,401 ms | no findings |
| `noreply_demo` | server skips `MsgReply` on an error path | warning: "No reply: client waits for server (pid …), which is idle in MsgReceive" | no findings; client gets `EINVAL` |

## Tested environment

| Item | Value |
|---|---|
| QNX version | QNX SDP 8.0 (`ntox86_64-gcc` 12.2.0, `QNX8.0.0`); target `uname -a`: `QNX qnxqemu 8.0.0 2026/06/05-16:26:03EDT x86pc x86_64` |
| Target | x86_64 QNX 8.0 Quick Start Target Image in QEMU 8.2.2 with KVM, 4 CPUs, instrumented kernel `procnto-smp-instr` |
| Toolchain | `qcc -Vgcc_ntox86_64` from the SDP |
| Host | Windows 11 (build 26300), WSL2 Ubuntu 24.04.5, Python 3.12.3 (standard library only) |
| Trace decoding | `traceprinter` from the SDP (`~/qnx800/host/linux/x86_64/usr/bin/traceprinter`) |

Only this setup was tested. Other QNX 8.0 x86_64 targets should work; aarch64 targets were not tried.

## Build and run

### 1. Set up the target (once)

1. Install QNX SDP 8.0 and the QEMU Quick Start Target Image with QNX Software Center (free non-commercial license).
2. Unpack the image:
   ```
   cd ~/qnx800/images/qemu && ./unpack_qemu_image.sh
   ```
3. Boot it in its own terminal (stop it later with Ctrl+A, then x). Login is `qnxuser` / `qnxuser`:
   ```
   ~/qnx-doctor-repo/scripts/boot-qnx.sh
   ```
4. Give your host an ssh key login to the target (password `qnxuser`):
   ```
   [ -f ~/.ssh/id_ed25519 ] || ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519
   ssh-copy-id -p 2222 qnxuser@localhost
   ssh -p 2222 qnxuser@localhost uname -a
   ```

Do not use `mkqnximage --run` here: in our setup it rebuilds the image, fails with "Non-directory 'bin' has child
nodes" and damages `ifs.bin`. If that happened: `cd ~/qnx800/images/qemu; rm -rf qemu; ./unpack_qemu_image.sh`.

### 2. One-command demo

```
~/qnx-doctor-repo/scripts/demo.sh
```

It sources the SDP environment, checks the target, builds everything with `qcc`, runs `deadlock_demo` and
`inversion_demo` and their fixed versions with a kernel trace, and opens the report. Under a minute.

### 3. Step by step

```
cd ~/qnx-doctor-repo
source ~/qnx800/qnxsdp-env.sh
python3 host/qnx_doctor.py build
python3 host/qnx_doctor.py run --trace deadlock_demo
python3 host/qnx_doctor.py run --trace deadlock_demo_fixed
explorer.exe "$(wslpath -w report/index.html)"
```

On Linux without WSL, open `report/index.html` in any browser instead of the last line.
`docs/TUTORIAL.md` is a 10-minute codelab that walks through this with the expected output.

Other commands:

```
python3 host/qnx_doctor.py --help
python3 host/qnx_doctor.py run --trace inversion_demo 1500      # arguments after the app go to the app
python3 host/qnx_doctor.py scan --trace my_app                  # an app already running on the target
python3 host/qnx_doctor.py live deadlock_demo                   # the report updates while it runs (Ctrl+C stops)
python3 host/qnx_doctor.py run --trace path/to/my_app --my-flag  # your own QNX binary
python3 host/qnx_doctor.py analyze runs/deadlock_demo-20261209-030609.jsonl --app deadlock_demo --kev runs/deadlock_demo-20261209-030609.kev.gz
python3 -m unittest discover -s tests -v                        # tests on saved runs, no target needed
python3 scripts/report_media.py shots                           # README screenshots and GIF (headless Chrome/Edge)
```

The tests need the SDP environment sourced (they run `traceprinter`). `tests/test_report.py` loads the page in a
headless Chromium-family browser (Chrome/Chromium, or from WSL the Windows Microsoft Edge) and is skipped without one.

### Scan any running app

QNX Doctor is not limited to our demos. `scan` attaches to any process already running on the target, by its exact
name. Here it is pointed at `io-sock`, the QNX 8 network stack, on the running QEMU target:

```
$ python3 host/qnx_doctor.py scan --trace io-sock
kernel trace: 212975 thread events, saved runs/io-sock-20261209-193532.kev.gz
threads: 51, wait-for edges: 0, findings: 0
  no deadlock or priority inversion found
report data: report/data.js  (raw capture: runs/io-sock-20261209-193532.jsonl)
view it: report/index.html#run=latest  (or pick 'Latest run' in the page's Run menu)
```

The report shows a green HEALTHY verdict, all 51 threads of `io-sock` (`softirq_0`, `vtnet0 rxq 0`,
`resmgr chan 1`, ...) with their states from the kernel trace (its `virtio_pci0 irq 257` thread ran 462 times in
the 3.5 s, most likely the ssh traffic of the scan itself), and a delay chart where the worst blocked total is
1.7 ms (`iousb_poll_tq`). QNX's own `pidin -p io-sock` lists the same 51 threads. To find a process name, run
`pidin -F "%a %N"` on the target; `scan` takes any of them (only `io-sock` and our demos were tried).

### Live mode

`python3 host/qnx_doctor.py live APP [ARGS]` starts APP on the target and streams the scanner's output; about once a
second it rewrites `report/live.js` from the newest 10 s (`--window`). Open `report/index.html#run=live` (or
**Live session** in the Run menu): the page reloads it every second and shows a LIVE banner. Ctrl+C (or `--seconds N`)
stops the app and saves the session in `runs/` like any other run. Live mode uses procfs sampling only; for an exact
kernel-trace timeline use `run --trace`.

Every run writes `report/data.js` and keeps the raw data in `runs/` (`.jsonl` scanner capture, `.kev.gz` kernel
trace, `.js` report data). `runs/index.js` lists them for the report's Run menu.

### Use it in CI

The exit status says whether the app is healthy: **0** clean, **2** a finding at or above `--fail-on` (default
`serious`: deadlocks are critical, priority inversions serious; a "no reply" warning needs `--fail-on warning`),
**1** a tool error (target unreachable, bad arguments, ...). `--json` prints the findings as JSON on stdout and moves
the usual output to stderr. Options go **before** the app name; everything after it is passed to the app.
The CI machine needs ssh access to a QNX target (for example a self-hosted runner next to the QEMU target).

```
python3 host/qnx_doctor.py run --json deadlock_demo > findings.json
status=$?          # 0 clean, 2 deadlock/inversion found, 1 tool error
[ $status -eq 0 ] || { cat findings.json; exit $status; }
```

Real runs on the QEMU target (`runs/deadlock_demo_fixed-20261209-201413`, `runs/deadlock_demo-20261209-201418`):

```
$ python3 host/qnx_doctor.py run --json deadlock_demo_fixed > fixed.json; echo "exit $?"
exit 0
$ cat fixed.json
{ "exitCode": 0, "failOn": "serious", "failing": 0, "app": "deadlock_demo_fixed",
  "target": "qnxqemu - QNX 8.0.0 - x86pc", "durationMs": 3001,
  "counts": { "warning": 0, "serious": 0, "critical": 0 }, "findings": [], ... }

$ python3 host/qnx_doctor.py run --json deadlock_demo > bug.json; echo "exit $?"
exit 2
$ cat bug.json
{ "exitCode": 2, "failOn": "serious", "failing": 1, "app": "deadlock_demo",
  "counts": { "warning": 0, "serious": 0, "critical": 1 },
  "findings": [ { "severity": "critical",
                  "title": "Deadlock: A_client → B_server → C_server → A_client",
                  "detail": "3 threads wait on each other (REPLY, SEND) and none can run again. ...",
                  "fix": "... make that hop non-blocking (MsgSendPulse instead of MsgSend) ..." } ], ... }
```

(The JSON is printed indented, one field per line; it is shortened here.) `analyze` gives the same exit codes
offline on a saved capture, which is how `tests/test_cli.py` checks them.

## How it works

```
 QNX target (QEMU)                                       host (WSL)
 ─────────────────                                       ──────────
 qnx_doctor_scan  ── one JSON line per thread, ──ssh──▶  host/qnx_doctor.py
   /proc/<pid>/ctl + devctl()   every 50 ms               ├─ wait-for graph + cycle search
 tracelogger      ── qnx_doctor.kev ─────────────scp──▶  ├─ traceprinter → thread state timeline
                                                         └─ findings → report/data.js → report/index.html
```

**Scanner** (`scanner/qnx_doctor_scan.c`, C, runs on the target). For every process in `/proc` it opens
`/proc/<pid>/ctl` and calls `devctl(DCMD_PROC_TIDSTATUS)` for each thread (`sys/procfs.h:247`), which fills a
`debug_thread_t` (`sys/debug.h:209`): state, priority, base priority, time blocked, and what the thread is blocked
on (`blocked.connect.pid/chid` for SEND/REPLY, `blocked.sync.sync` for a mutex). For a mutex it reads the owner
word from the process memory (`/proc/<pid>/as`) and matches it to the owning thread through each thread's TLS
(`struct _thread_local_storage`, `sys/storage.h`). Thread names come from `DCMD_PROC_THREADCTL` with
`_NTO_TCTL_NAME`. Each sample is stamped with `ClockCycles()`, the same counter the kernel trace uses.

**Wait-for graph and deadlocks** (`host/qnx_doctor.py`). Edges: SEND/REPLY → the server process's busy threads,
MUTEX → the owner thread, JOIN → the joined thread, and REPLY → an idle server for a "no reply" wait (such an edge can
never be part of a cycle, since the idle server waits on no one). A deadlock is a strongly connected component of that graph
with no edge leaving it: every thread in it waits only on threads in it, so none can run again.
A cycle has to be present in two consecutive samples before it is reported, because one sample is not an atomic
snapshot (the scanner reads the threads one after another) and a real deadlock never clears.
Priority inversion: a thread blocked on a mutex whose owner runs at a lower priority (not boosted) and is not running.
No reply: a thread REPLY-blocked for over a second on a server whose threads are all back in `MsgReceive`.

**Kernel tracing.** With `--trace`, the tool starts `tracelogger -w -s <seconds> -F1 -F2` on the target
(wide events; kernel-call and interrupt classes off to keep the file small), runs the app, copies the `.kev` back
and decodes it on the host with the SDP's `traceprinter`. From the THREAD-class events (`THRUNNING`, `THREADY`,
`THSEND`, `THREPLY`, `THMUTEX`, ... each with pid, tid and current priority) and the `PROCTHREAD_NAME` events it
builds an exact per-thread timeline. The trace also times the findings: when the last thread of a deadlock blocked,
and how long the high-priority thread waited during an inversion and who ran meanwhile. Trace events do not say
who owns a mutex, so the graph still comes from the scanner. If tracing fails, the tool says so and uses the
50 ms samples for the timeline.

## Report data format

`report/data.js` and every `runs/*.js` file set `window.QNX_DOCTOR_DATA` to one object:

```
meta:        {sample, app, target, durationMs, method, capturedAt, appOutput}   sample is false for every real run
threads:     [{id, name, prio, waitsOn?}]           waitsOn:"procnto" marks threads that only wait on the kernel
timeline:    {threadId: [[startMs, endMs, state, prio?], ...]}
             state: run | ready | send | reply | mutex | idle; prio (4th value) only in kernel-traced runs
waitFor:     [{from, to, kind, cycle}]              kind: SEND | REPLY | MUTEX | JOIN
annotations: [{type:"point", t, label, severity} | {type:"span", t0, t1, label, severity}]
findings:    [{severity: critical|serious|warning, title, detail, fix}]
```

This is the schema of the original mock-up (`report/sample-data.js`, `meta.sample: true`) with three
additions: the `send` state (SEND-blocked threads used to be drawn as REPLY), the optional 4th timeline value and
the optional `meta` and `threads` fields. `runs/index.js` lists the saved runs for the Run menu and the
before/after view; `python3 host/qnx_doctor.py index` rebuilds it.

## Limitations

- **Tested only on QNX 8.0 x86_64 in QEMU** (see the table). Not tried on aarch64 or real hardware.
- **Mutex owners rely on an undocumented detail.** The owner word is the owner's `__tls()->__owner`
  (`sys/inline_mutex.h`), and where the TLS struct sits relative to `debug_thread_t.tls` was found by reading memory
  on this target. The scanner only accepts a match when the struct's pid and tid fields agree. When the TLS cannot be
  read (some driver threads) it falls back to `((pid << 16) | tid) & 0x7fffffff`, which matched all 113 keys we
  checked, and labels that result `"owner_how":"inferred"`.
- **Only mutexes in the same process are resolved.** A process-shared mutex owned by another process shows as blocked
  but without an owner edge. Condition variables, semaphores and rwlocks are reported as blocked states, not edges.
- **SEND/REPLY edges point at the server process's busy threads,** because the kernel does not say which server thread
  holds the message. With multi-threaded servers this can add edges.
- **Deadlocks are detected from the procfs samples** (every 50 ms by default). A cycle that forms and clears between
  two samples is not reported. A deadlock never clears, so it is reported as long as it exists for two consecutive
  samples (100 ms by default) before the capture ends.
- **Inversion detection covers mutexes only.** Message passing has priority inheritance in QNX by default and is
  not checked; semaphores have no owner to check.
- **"No reply" can be a false alarm:** a server that keeps a request on purpose and replies later (a resource manager
  blocking a `read()` until data arrives) looks the same from outside. That is why it is a warning, and the finding
  says so.
- Waits on procnto (pid 1) and on other nodes (Qnet) are not drawn as edges.
- **`run` and `scan` only capture processes named like the app** (the scanner's `-n` filter). A wait on some other
  server process (for example a resource manager the app calls) has no edge, so a deadlock that runs through a
  process with a different name is not found. The scanner itself can scan the whole system
  (`qnx_doctor_scan` without `-n`), but the host tool does not offer that yet.
- The "longest block" numbers in the before/after view count any SEND/REPLY wait, also short ones on the filesystem
  when the program writes its log, so a fixed run still shows tens of milliseconds.
- **Needs root on the target** (passwordless `sudo`, as on the QEMU image) to read other processes' memory and to
  run `tracelogger`. Without it, mutex owners are missing and `--trace` falls back to sampling.
- **Traces are large:** about 5 MB per 3 seconds (1.3 MB gzipped) with kernel calls and interrupts filtered out.
  Every run keeps its files in `runs/` (the committed evidence is about 45 MB). To prune, delete a run's
  `.js`/`.jsonl`/`.kev.gz` files and run `python3 host/qnx_doctor.py index`.
- `run` takes a program from `samples/` or a path to any QNX x86_64 binary; arguments after it go to the program.
  For a program that needs its own setup, start it on the target yourself and use `scan NAME`.
- Exit status (see "Use it in CI"): 0 clean, 2 a finding at or above `--fail-on` (default `serious`), 1 tool error.
  A "no reply" warning alone exits 0 unless you pass `--fail-on warning`.
- The Run menu and before/after view show the host's local time from the run's file name. The target's own clock
  (`meta.capturedAt`) was about 5 minutes off in our QEMU guest.
- **A wait already running when the capture begins** (typical for `scan`) is clamped to time 0 in the trace. For mutex
  waits the kernel's block time from procfs gives the real start; numbers for waits open at either end of the capture
  are shown as "≥".

## Project layout

| Path | What |
|---|---|
| `scanner/qnx_doctor_scan.c` | target-side scanner (C): one JSON line per thread, optional repeated samples |
| `host/qnx_doctor.py` | host tool (Python 3, standard library): build, deploy, capture, trace, analysis, report data |
| `report/index.html` | the report page (plain HTML/SVG/JS); `report/data.js` is the latest run, `sample-data.js` the original mock-up, `fixes.js` the known fixes of the demos |
| `samples/` | buggy programs and their fixed versions (`*_fixed.c`), see `samples/README.md` |
| `runs/` | raw data and report data from real runs on the QNX target |
| `tests/` | unit tests of the graph, cycle search and trace parsing on saved runs; browser tests of the report page |
| `scripts/boot-qnx.sh`, `scripts/demo.sh` | boot the QEMU target; one-command demo |
| `scripts/report_media.py` | screenshots and the replay GIF of the report, rendered headless from real saved runs |
| `docs/TUTORIAL.md` | codelab: buggy → detected → fixed → clean |
| `docs/VIDEO.md` | shot list for the under-3-minute demo video |
| `docs/DEVLOG.md` | every step with the real commands and output that proved it |
| `hello/` | toolchain smoke test |

## License

MIT, see `LICENSE`.
