# QNX Doctor dev log

Append-only. Each entry: command, real output (trimmed), what it proved.

## 2026-12-09 - Target access

Target already booted by Joani in QEMU (`scripts/boot-qnx.sh`, port 2222). Installed an ed25519 key for
`qnxuser` (one-time password via SSH_ASKPASS). Root ssh login is refused by sshd, but `sudo` is passwordless.

```
$ ssh -p 2222 qnxuser@localhost 'uname -a'
QNX qnxqemu 8.0.0 2026/06/05-16:26:03EDT x86pc x86_64
$ ssh qnx 'sudo -n id'
uid=0(root) gid=0(root) groups=0(root)
```
Proved: key login works without prompts and the host tool can run the scanner as root via `sudo`.

## 2026-12-09 - Step 1: scanner (`scanner/qnx_doctor_scan.c`)

APIs, checked in `~/qnx800/target/qnx/usr/include`:
- `sys/procfs.h:247` `DCMD_PROC_TIDSTATUS` with `procfs_status` (= `debug_thread_t`, procfs.h:50), on `/proc/<pid>/ctl`
- `sys/procfs.h:166` `DCMD_PROC_INFO` with `procfs_info` (= `debug_process_t`, procfs.h:47)
- `sys/procfs.h:382` `DCMD_PROC_THREADCTL`, `procfs_threadctl` (procfs.h:103) + `_NTO_TCTL_NAME` (neutrino.h:441), `struct _thread_name` (neutrino.h:478) for thread names
- `sys/debug.h:209-287` `debug_thread64_t`: `state`, `priority`, `real_priority`, `policy`, `nsec_since_block`,
  `blocked.connect{nd,pid,coid,chid,scoid}` (SEND/REPLY), `blocked.channel.chid` (RECEIVE), `blocked.sync{id,sync}` (MUTEX etc.), `blocked.join.tid`
- `sys/target_nto.h:262-268` `struct _sync { __count; __owner }` - owner is the thread id for mutexes; `_NTO_SYNC_WAITING` (target_nto.h:551) is the top bit.
  The scanner reads it with `pread` on `/proc/<pid>/as` at `blocked.sync.sync`.
- `sys/states.h:38-79` `STATE_*` values.

```
$ qcc -Vgcc_ntox86_64 -Wall -O2 scanner/qnx_doctor_scan.c -o scanner/qnx_doctor_scan
$ file scanner/qnx_doctor_scan
ELF 64-bit LSB pie executable, x86-64, ... interpreter /usr/lib/ldqnx-64.so.2
$ ssh qnx 'sudo ./qnx_doctor_scan' | head -3
{"type":"meta","scanner":"qnx_doctor_scan 0.1","host":"qnxqemu","sysname":"QNX","release":"8.0.0","machine":"x86pc","time":1796779709,"euid":0}
{"type":"thread","pid":1,"tid":1,"proc":"procnto-smp-instr","name":"idle_cpu_0","prio":0,"real_prio":1,"policy":1,"state":1,"state_name":"RUNNING",...}
{"type":"thread","pid":1,"tid":5,"proc":"procnto-smp-instr","name":"ipi_cpu_0","prio":255,...,"state_name":"READY",...}
```
Cross-check with pidin, same sudo session:
```
pidin threads: 157
scan threads: 157
pidin states: 6 CONDVAR 1 DEAD 15 INTR 3 NANOSLEEP 1 READY 81 RECEIVE 4 REPLY 4 RUNNING 21 SEM 1 SIGSUSPEND 19 SIGWAITINFO
scan states:  6 CONDVAR 1 DEAD 14 INTR 3 NANOSLEEP 2 READY 81 RECEIVE 3 REPLY 4 RUNNING 21 SEM 1 SEND_NOTIFY 1 SIGSUSPEND 19 SIGWAITINFO
{"type":"thread","pid":5390362,"tid":1,"proc":"bash",...,"state_name":"REPLY",...,"wait":{"kind":"reply","nd":0,"pid":1,"chid":1,"coid":1073741824,"scoid":65565}}
```
(state histograms come from two consecutive runs, so small differences are expected; pidin and the scanner each see themselves mid-call.)
Proved: the scanner enumerates every thread on QNX 8.0 and reads names, priorities, states and REPLY targets correctly.
Not yet proved: the SEND and MUTEX owner paths. Those need the step 2 samples.
Note: as qnxuser one process gave `open ctl ... ENOENT`. It was a short-lived process that exited mid-scan (race), reported as an `error` line.

## 2026-12-09 - Step 2: samples, and SEND/REPLY verified in the scanner

`samples/deadlock_demo.c`: A, B, C are separate processes (fork + ChannelCreate + ConnectAttach,
sys/neutrino.h:732,739). A sends to B, B forwards to C before replying, C does a *blocking* MsgSend back to A.
```
$ ssh qnx './deadlock_demo &'; sudo ./qnx_doctor_scan -n deadlock_demo
deadlock_demo: A=5578783 B=5578784 C=5578785
{"pid":5578783,"tid":1,"name":"A_client","state_name":"REPLY",...,"wait":{"kind":"reply","nd":0,"pid":5578784,"chid":1,...}}
{"pid":5578784,"tid":1,"name":"B_server","state_name":"REPLY",...,"wait":{"kind":"reply","nd":0,"pid":5578785,"chid":1,...}}
{"pid":5578785,"tid":1,"name":"C_server","state_name":"SEND", ...,"wait":{"kind":"send","nd":0,"pid":5578783,"chid":1,...}}
$ pidin -p deadlock_demo
 5578783   1 ./deadlock_demo               10r REPLY          5578784
 5578784   1 ./deadlock_demo               10r REPLY          5578785
 5578785   1 ./deadlock_demo               10r SEND           5578783
```
Proved: a real 3-process SEND/REPLY deadlock on QNX 8.0; the scanner's `wait.pid` matches pidin's Blocked column.

`samples/deadlock_demo_fixed.c` (C notifies A with MsgSendPulse, neutrino.h:793):
```
[A] job 1 done: ok from B
[A] got pulse from C, value 1
[A] job 2 done: ok from B
scan: A_client NANOSLEEP, B_server RECEIVE, C_server RECEIVE
```
Proved: no cycle; jobs keep flowing.

`samples/inversion_demo.c`: L(10) holds a PTHREAD_PRIO_NONE mutex (pthread.h:161), H(30) waits, M(20) burns CPU,
all SCHED_FIFO pinned to CPU 0 (ThreadCtl _NTO_TCTL_RUNMASK; scanner shows `last_cpu":0` for every thread).
```
inversion_demo pid 5976093, mutex protocol PRIO_NONE, hog 6000 ms
[   51.4 ms] H (prio 30) wants the mutex
[  102.7 ms] M (prio 20) starts burning CPU for 6000 ms
[ 6302.4 ms] H got the mutex after waiting 6251.0 ms
scan during the run: H_control MUTEX prio 30, L_logger READY prio 10 (not boosted), M_hog RUNNING prio 20
```
`samples/inversion_demo_fixed.c` (PTHREAD_PRIO_INHERIT, pthread.h:160):
```
inversion_demo_fixed pid 6025245, mutex protocol PRIO_INHERIT, hog 6000 ms
[  301.9 ms] H got the mutex after waiting 250.9 ms
```
Proved: unbounded priority inversion on QNX 8.0 (H blocked 6251 ms behind a medium thread), and the fix (250.9 ms = L's own work).

### Mutex owner: first attempt was wrong
v0.1 printed `owner_tid = __owner & ~_NTO_SYNC_WAITING` and got `owner_raw 0xb01d0002 -> owner_tid 807206914`: wrong.
`sys/inline_mutex.h:65,102` shows the owner word is the owner's `__tls()->__owner` (storage.h:60), not a tid.
Dumping memory around `debug_thread_t.tls` with a probe showed the `struct _thread_local_storage` at tls-128 for
pthread-created threads (`__stacksize 0x40000, __pid 0x61001d (=6357021), __tid 2, __owner 0x001d0002`), and for the main
thread a pointer to it at tls+16. The headers do not document this placement, so the scanner (v0.2) searches those places
and accepts a struct only if its `__pid` and `__tid` match the thread. Owner resolution reports `"owner_how":"tls"`.

`samples/mutex_deadlock_demo.c` (ABBA lock order):
```
T1_transfer MUTEX ... "owner_raw":"0xa01d0003","owner_key":"0x201d0003","owner_pid":6496285,"owner_tid":3,"owner_how":"tls"
T2_report   MUTEX ... "owner_raw":"0xa01d0002","owner_key":"0x201d0002","owner_pid":6496285,"owner_tid":2,"owner_how":"tls"
```
inversion_demo: `H_control MUTEX ... "owner_tid":2` (= L_logger).
Proved: mutex owners resolve correctly, giving a real 2-cycle T1 -> T2 -> T1.

Coverage over the whole system: TLS keys read for 113 of 156 threads (the misses are procnto's kernel threads and
12 driver threads with custom stacks). All 113 keys equal `((pid << 16) | tid) & 0x7fffffff`:
```
formula ok: 113 mismatch: 0
```
The scanner uses that formula only as a fallback when the owner's TLS cannot be read, labelled `"owner_how":"inferred"`.

## 2026-12-09 - Step 3: host tool (`host/qnx_doctor.py`, Python stdlib only)

Scanner v0.3 adds `-i <ms> -c <count>`: repeated samples, each starting with `{"type":"sample","t_ms":..}`.
The host tool deploys the app and scanner over scp (upload to a temp name + `mv`, because one plain scp over the
scanner failed with `dest open "./qnx_doctor_scan": Failure` right after a run), starts the app with nohup, samples it every 50 ms,
stops it with `slay`, then analyzes:
- wait-for edges: SEND/REPLY -> busy (non-RECEIVE) threads of `wait.pid` (procnto pid 1 and remote nodes skipped; a SEND is
  not a wait if a thread of the server is RECEIVE-blocked on that chid), MUTEX -> resolved owner, JOIN -> joined tid.
- deadlock = a strongly connected component with no edge leaving it (every member waits only on members).
- priority inversion = MUTEX waiter whose owner has a lower *effective* priority (not boosted) and is not running.
- timeline from the samples; blocked segments are back-dated with the kernel's `nsec_since_block`.

```
$ python3 host/qnx_doctor.py --samples 80 run deadlock_demo
deadlock_demo: A=8425503 B=8425504 C=8425505
threads: 4, wait-for edges: 3, findings: 1
  [critical] Deadlock: A_client → B_server → C_server → A_client
  detail: ... C_server is SEND-blocked for 3668 ms (sample at 3951 ms), so the cycle closed at about 284 ms.
  fix: C_server's MsgSend to A_client is never received, because A_client is itself blocked. ...
$ python3 host/qnx_doctor.py --samples 80 run deadlock_demo_fixed
threads: 4, wait-for edges: 0, findings: 0
$ python3 host/qnx_doctor.py --samples 80 run inversion_demo 3000
RESULT inversion_demo: high-priority thread waited 3255.0 ms for the mutex
  [serious] Priority inversion: H_control (prio 30) waited ≥3224 ms on L_logger (prio 10)
$ python3 host/qnx_doctor.py --samples 80 run inversion_demo_fixed 3000
RESULT inversion_demo_fixed: high-priority thread waited 252.8 ms for the mutex
threads: 4, wait-for edges: 1, findings: 0
$ python3 host/qnx_doctor.py --samples 40 run mutex_deadlock_demo
  [critical] Deadlock: T1_transfer → T2_report → T1_transfer
  [warning] mutex_deadlock_demo.1 is blocked behind the deadlock      (main thread JOIN-waits on T1)
$ python3 host/qnx_doctor.py --samples 40 run mutex_deadlock_demo_fixed
threads: 3, wait-for edges: 1, findings: 0
```
Why the fixed inversion run is clean, from its raw capture (`runs/inversion_demo_fixed-*.jsonl`):
```
50.7 L_logger RUNNING prio 30 real 10        <- inherited H's priority
50.7 H_control MUTEX prio 30 real 30 owner_tid 2
300.5 L_logger READY prio 10 real 10        <- back to base prio after unlocking
```
Proved: the tool detects both deadlock types and the inversion on real QNX 8.0 runs, reports nothing for the fixed
versions, and the kernel-measured wait (3224 ms) agrees with the app's own measurement (3255 ms).

Bugs found and fixed while doing this (all on the same captures, re-analyzed offline with `analyze`):
- "cycle closed at about 0 ms": the detail mixed blocked_ns from the last sample with the time of the first. Now one sample.
- "the last thread to block was A_client": wrong. All three blocked within the same ms and `nsec_since_block` has ms
  resolution (debug.h comment), so that claim was dropped. The fix text now names the SEND edge in the cycle instead.
- M_hog showed as `inversion_demo.4`: a dead thread has no name in the last sample; the last non-empty name is kept.

All raw captures are committed in `runs/*.jsonl` with the generated `runs/*.js`. Schema check of every generated file: OK.
Not yet checked: rendering of report/index.html with the real data (no browser in WSL).

## 2026-12-09 02:45 - Step 4 plan (time box 45 min, until 03:30; fallback = procfs-sampled timeline)

Plan: capture a .kev with `tracelogger` on the target (instrumented kernel `procnto-smp-instr`), scp it to the host, decode it with the SDP's host-side `traceprinter` (`~/qnx800/host/linux/x86_64/usr/bin/traceprinter`) and parse the THREAD state-change events (TH*/THRUNNING etc.) in Python into `timeline`; if traceprinter's text is not parseable, fall back to a small target-side C decoder using libtraceparser (`sys/traceparser.h`).

## 2026-12-09 - Step 4: kernel-trace timeline (done inside the time box; fallback kept)

Target kernel is `procnto-smp-instr` (instrumented). First manual capture worked:
```
$ ssh qnx 'sudo tracelogger -w -s 3 -F1 -F2 -f /data/home/qnxuser/inv.kev & ./inversion_demo 1500'
-rw-r--r--  1 root root 365696 ... inv.kev
$ ~/qnx800/host/linux/x86_64/usr/bin/traceprinter -f inv.kev
TRACE_CYCLES_PER_SEC:: 2945569814
t:0x7e3e8a239a7 CPU:00 THREAD          :THMUTEX            pid:10448926 tid:3 priority:30 policy:1
t:0x7e3e8a23c5a CPU:00 THREAD          :THRUNNING          pid:10448926 tid:2 priority:10 policy:2
t:0x7e3dfbf3867 CPU:00 PROCESS         :PROCTHREAD_NAME    pid:10448926 tid:2 name:L_logger   (multi-line in the output)
```
So the plan's first option held: the host tool parses traceprinter text (THREAD class lines -> state + priority per
event, PROCCREATE_NAME / PROCTHREAD_NAME -> names). Trace events carry no mutex owner, so the wait-for graph still
comes from the procfs scanner and the trace supplies the timeline.

Time alignment: scanner v0.4 prints `ClockCycles()` (x86_64/neutrino.h:32, `rdtsc`) in every sample line; trace
timestamps use the same counter, so samples and events share one axis (t=0 = first sample).

`host/qnx_doctor.py --trace`: starts `tracelogger -w -s <secs> -F1 -F2` before the app, samples as before, fetches the
.kev, runs traceprinter on the host, builds the timeline from every state change (segments carry the priority as an
optional 4th element), and refines the findings. Results (`runs/*-0248*.{jsonl,js,kev.gz}`):
```
$ python3 host/qnx_doctor.py --trace --samples 50 run inversion_demo 1500
RESULT inversion_demo: high-priority thread waited 1752.7 ms for the mutex           <- app's own measurement
kernel trace: 105079 thread events
  [serious] Priority inversion: H_control (prio 30) waited ≥1718 ms on L_logger (prio 10)
  ... Kernel trace: H_control was blocked on the mutex from 39.3 to 1792.0 ms (1752.7 ms); in that time
      L_logger ran for only 233.8 ms, M_hog ran for 1695.3 ms.
$ ... run inversion_demo_fixed 1500
RESULT inversion_demo_fixed: high-priority thread waited 253.0 ms for the mutex
  no findings. Trace: H mutex segment 39.194 -> 292.192 ms (253.0 ms);
  L_logger time by (state,prio): run@30: 250.5 ms, run@10: 38.2 ms        <- priority inheritance visible in the trace
$ ... run deadlock_demo
  [critical] Deadlock: A_client → B_server → C_server → A_client
  ... Kernel trace: C_server was the last to block, at 288.8 ms; from then on none of these threads ran again.
$ ... run mutex_deadlock_demo
  [critical] Deadlock: T1_transfer → T2_report → T1_transfer  ... T1_transfer was the last to block, at 87.8 ms
deadlock_demo_fixed, mutex_deadlock_demo_fixed: no findings
```
Proved: trace-measured blocking times equal the apps' own measurements to 0.1 ms (1752.7 = 1752.7, 253.0 = 253.0), and the
trace shows the inheritance boost (L at prio 30) directly. It also corrects step 3's guess about who closed the cycle:
the sampled data could not tell (ms resolution), the trace says C_server, which matches the code.

Bugs on the way: a variable name clash (`base`) crashed the first traced analysis, and the raw capture was lost because
it was only saved after analysis. Now the raw .jsonl is written first. Re-analysis from the saved .kev.gz gives an identical timeline.

Fallback tested: `TRACEPRINTER=/bin/false ... --trace run deadlock_demo` printed
`warning: kernel trace unusable (traceprinter failed: ); falling back to the procfs-sampled timeline`, still found the
deadlock, and set `meta.method` to "procfs sampling ...". (That test run was deleted, not committed.)

Sizes: a 3 s trace is ~4.8 MB .kev, 1.3 MB gzipped; traced data.js ~90 KB (about 1500 segments, real sub-ms preemptions
by the clock threads, not smoothed).

## 2026-12-09 - Step 5: report page

Changes:
- `send` is now its own state (trace `THSEND` / procfs `SEND`), shown as "Blocked on SEND"; REPLY stays "Blocked on REPLY".
  This adds one value to the timeline states (`run|ready|send|reply|mutex|idle`); old data files still render.
- Timeline is drawn from the kernel trace when the run has one; tooltips show the priority at that moment
  (e.g. "L_logger at prio 30 (base 10)"); span annotations are drawn as bands; time ticks adapt to the duration.
- New "Delay per thread" chart: stacked SEND/REPLY/mutex/ready time per thread, largest blocked total first; table view.
- New "Before and after the fix": the latest buggy run vs the latest fixed run for each demo (kernel-traced runs preferred),
  with the longest single block, findings and the app's own RESULT line (stored as `meta.appOutput` from now on).
- Run dropdown: `runs/index.js` (written by the host tool after each run, or `qnx_doctor.py index`) lists all saved runs;
  choosing one loads `runs/<file>.js` with a script tag (works from `file://`), and `#run=<file>` in the URL preselects one.
- Threads whose only SEND/REPLY waits are on procnto (a parent in `waitpid()`) get `waitsOn: "procnto"` and are left out of
  the "longest block" numbers. Without this the deadlock headline named the parent process, which is idle, not stuck.

All 12 saved runs re-analyzed offline from their raw `.jsonl` (+ `.kev.gz`) so they use the new state.

Test: headless Windows Chrome from WSL (`/mnt/c/Program Files/Google/Chrome/Application/chrome.exe --headless=new
--screenshot ...`, script `.work/shot.sh`, profile kept in the repo's ignored `.work/`). No node/Chromium in WSL.
Screenshots checked by eye:
- `report/index.html` (traced inversion_demo, dark): finding, timeline with the 1,753 ms "priority inversion" band, delay chart
  (H_control 1,753 ms mutex), graph main -JOIN-> H_control -MUTEX-> L_logger, before/after for all three demos:
  `A_client ≥ 2,207 ms (never recovered) → 0.10 ms`, `H_control 1,753 ms → 253 ms (6.9× shorter)`, `T2_report ≥ 2,397 ms → 85.5 ms`.
- `#run=deadlock_demo-20261209-024847.js` (light): C_server purple (SEND), A_client/B_server orange (REPLY), 3-cycle in the graph.
- `#run=deadlock_demo-20261209-023550.js` (sampled run): renders, method line says "procfs sampling".
Fixed after the first screenshot: delay label ignored ready time ("0.032 ms blocked" next to a long ready bar), axis showed
"0.000", graph had empty space, parent process topped the delay chart.
Not tested: the dropdown's change event by clicking (headless screenshots cannot click). It uses the same load() as the
`#run=` path that was tested. Chrome printed no console errors with `--enable-logging=stderr`, but I could not confirm that
console capture works in this setup, so "no JS errors" rests on the pages rendering fully.
Note: the 6251 ms / 250.9 ms numbers from step 2 were manual runs with a 6000 ms hog and no saved capture; the before/after
view shows the saved traced runs (1500 ms hog): 1,753 ms vs 253 ms.

## 2026-12-09 - Step 6: docs/TUTORIAL.md

Options such as `--trace` now also work after the subcommand (`run --trace deadlock_demo`), so the tutorial
commands read naturally; the old order still works. `--help` lists the commands with one line each.

Every tutorial command was run in a fresh login shell (`env -i HOME=$HOME bash -lc '...'`, logs in `.work/tut*.log`):
```
$ ssh -p 2222 qnxuser@localhost uname -a
QNX qnxqemu 8.0.0 2026/06/05-16:26:03EDT x86pc x86_64
$ python3 host/qnx_doctor.py build                (7 x qcc, no errors)
$ python3 host/qnx_doctor.py run --trace deadlock_demo
kernel trace: 154645 thread events, saved runs/deadlock_demo-20261209-025813.kev.gz
  [critical] Deadlock: A_client → B_server → C_server → A_client
$ diff -u samples/deadlock_demo.c samples/deadlock_demo_fixed.c
-                if (MsgSend(coid, "done", 5, reply, sizeof reply) == -1) die("C MsgSend");
+                if (MsgSendPulse(coid, 10, _PULSE_CODE_MINAVAIL, 1) == -1) die("C MsgSendPulse");
$ python3 host/qnx_doctor.py run --trace deadlock_demo_fixed
threads: 4, wait-for edges: 0, findings: 0
$ python3 host/qnx_doctor.py run --trace inversion_demo 1500
RESULT inversion_demo: high-priority thread waited 1754.0 ms for the mutex
  [serious] Priority inversion: H_control (prio 30) waited ≥1720 ms on L_logger (prio 10)
$ python3 host/qnx_doctor.py run --trace inversion_demo_fixed 1500
RESULT inversion_demo_fixed: high-priority thread waited 252.1 ms for the mutex
  no deadlock or priority inversion found
```
Tutorial claims checked against those runs' data: deadlock annotation at 284 ms (A 284.076, B 284.099, C 284.129 ms),
fixed run has run/ready/reply/idle segments and no long blocks, inversion_demo_fixed has 223 L_logger run segments at
prio 30 (the tooltip text). Before/after now shows `A_client ≥ 3,167 ms → 0.10 ms`.

Not verified: the step-1 boot command (QEMU was already running in Joani's terminal and must not be killed) and
`ssh-keygen`/`ssh-copy-id` (the key was installed earlier with an equivalent command; `ssh-copy-id` exists at
/usr/bin/ssh-copy-id). `explorer.exe "$(wslpath -w report/index.html)"` ran with exit code 1, which explorer.exe always
returns; whether the browser window opened I could not see. With a stripped PATH it was "command not found", so it
relies on WSL adding the Windows folders to PATH (the default).

## 2026-12-09 - scripts/demo.sh (one-command demo)

Sources the SDP env itself, checks ssh to the target, builds, runs deadlock_demo, deadlock_demo_fixed,
inversion_demo 1500 and inversion_demo_fixed 1500 with `--trace`, then opens report/index.html (explorer.exe in WSL,
xdg-open elsewhere, `--no-open` to skip).

First test from a fresh login shell in `~` failed:
```
=== Checking the QNX target at qnxuser@/home/hp/qnx800/host/linux/x86_64:2222
ssh: Could not resolve hostname /home/hp/qnx800/host/linux/x86_64: Name or service not known
```
`qnxsdp-env.sh` sets `QNX_HOST` (the SDP host-tools folder), which overwrote the script's own `QNX_HOST`. Renamed to
`TARGET_HOST/TARGET_PORT/TARGET_USER`. Second run (`cd ~ && bash -lc '~/qnx-doctor-repo/scripts/demo.sh --no-open'`):
```
=== Checking the QNX target at qnxuser@localhost:2222
QNX qnxqemu 8.0.0 2026/06/05-16:26:03EDT x86pc x86_64
=== Building scanner and samples (qcc -Vgcc_ntox86_64)          (7 x qcc)
=== Running deadlock_demo (buggy) with a kernel trace
  [critical] Deadlock: A_client → B_server → C_server → A_client
=== Running deadlock_demo_fixed (fixed) with a kernel trace
  no deadlock or priority inversion found
=== Running inversion_demo 1500 (buggy) with a kernel trace
RESULT inversion_demo: high-priority thread waited 1753.2 ms for the mutex
  [serious] Priority inversion: H_control (prio 30) waited ≥1517 ms on L_logger (prio 10)
=== Running inversion_demo_fixed 1500 (fixed) with a kernel trace
RESULT inversion_demo_fixed: high-priority thread waited 252.9 ms for the mutex
  no deadlock or priority inversion found
=== Done. Report: /home/hp/qnx-doctor-repo/report/index.html
```
Unreachable target (`TARGET_PORT=2299`): prints `error: cannot reach the target without a password.` plus what to do, exit 1.
The open step was not re-run here (it would pop a window on Joani's desktop); it is the same explorer.exe command as in the tutorial.
Found: the inversion finding's title used the last procfs sample (≥1517 ms) while the trace measured 1753 ms. To fix in the robustness pass.

## 2026-12-09 - Step 7 (first pass): README for judges

Rewritten: what it is, the problem, the report described section by section, a results table, tested environment
with real versions, build/run, how kernel tracing is used, limitations, layout, license. Two screenshots in
`docs/img/` taken with headless Chrome from real runs (`#run=deadlock_demo-20261209-025959.js`, and the new
`#view=ba` comparison-only page).

Versions in the table come from: `cmd.exe /c ver` → `Microsoft Windows [Version 10.0.26300.10075]`,
`/etc/os-release` → Ubuntu 24.04.5 LTS, `python3 --version` → 3.12.3, `qemu-system-x86_64 --version` → 8.2.2,
`ntox86_64-gcc --version` → `(QNX8.0.0-...) 12.2.0`, target `uname -a`, `ls /proc/boot/procnto*` → `procnto-smp-instr`.

README commands run now or earlier today: demo.sh, build, run (deadlock, fixed, inversion with args), explorer.exe line
(exit 1 as always), `--help`, `analyze ... --kev ...kev.gz` (found the deadlock), and
`scan --trace mutex_deadlock_demo` against a copy started by hand on the target:
```
kernel trace: 150790 thread events, saved runs/mutex_deadlock_demo-20261209-030229.kev.gz
  [critical] Deadlock: T1_transfer → T2_report → T1_transfer
```
Not run, on purpose: `unpack_qemu_image.sh` (would overwrite the image of the running target), `boot-qnx.sh` (QEMU
already running in Joani's terminal), `ssh-keygen` (would ask to overwrite the existing key). The unittest line
points at tests/, which come in the next task.

## 2026-12-09 - Robustness, --help, tests

Error handling in `host/qnx_doctor.py`, each case run for real (`.work/crash_demo` is `tests/target/crash_demo.c`,
which segfaults 200 ms after start; `.work/hello` is the hello sample):
```
$ qnx_doctor.py run --port 2299 deadlock_demo
error: cannot reach the QNX target qnxuser@localhost (ssh: connect to host localhost port 2299: Connection refused)
  the target is not running or still booting: start scripts/boot-qnx.sh and wait for login:       exit=1
$ qnx_doctor.py run --samples 20 .work/crash_demo
crash_demo: about to crash
Memory fault (core dumped)
  [critical] crash_demo was killed by signal 11 (SIGSEGV) about 201 ms into the capture         exit=0
$ qnx_doctor.py run --samples 10 .work/hello
error: hello was not running during the capture: it exited or crashed at once, or the name is wrong.  exit=1
$ qnx_doctor.py run nosuch_demo          -> error: .../samples/nosuch_demo not found; run `qnx_doctor.py build` first
$ qnx_doctor.py analyze runs/nope.jsonl  -> error: runs/nope.jsonl not found
$ qnx_doctor.py run --samples 0 ...      -> qnx_doctor.py: error: --interval and --samples must be positive (exit 2)
$ (no SDP env) qnx_doctor.py build       -> error: qcc not found: run `source ~/qnx800/qnxsdp-env.sh` first
```
- First version of the crash case said "no deadlock or priority inversion found" with exit 0, which is misleading. Now the app
  runs under `sh -c '<app>; echo QNX_DOCTOR_EXIT=$?'` and an early non-zero exit becomes a finding (128+N = signal N).
  The marker can follow output without a newline (`C MsgSend: QNX_DOCTOR_EXIT=0` was seen), so it is matched anywhere in a line.
- "Exits at once" printed the app output twice; "qcc not found" appeared before the buffered "qcc ..." line. Both fixed.
- Ctrl+C during a capture: the `slay` of the app now runs in a `finally`, so the app is not left running (not tested
  with a real Ctrl+C).
- Tracing failure: a missing .kev now reports tracelogger's last log lines and falls back (fallback path tested in step 4).
- `run` accepts a path to any QNX binary. `--help` documents every command and option.
- Inversion title now uses the trace's exact wait when there is a trace: "waited 1753 ms" instead of the sample's "≥1517 ms".

Tests: `tests/test_analysis.py` (unittest, no target needed): wait-for edges (SEND to busy/receiving server, procnto
and remote waits skipped, mutex owner), cycle search (3-cycle, cycle with a way out, self-wait, chain, two separate
deadlocks, cycle order), inversion (unboosted vs boosted owner), traceprinter parsing on `tests/data/trace_snippet.txt`
(out-of-order CPU events, names, priorities, THDEAD), the six saved demo captures, and one saved kernel trace whose H_control
mutex wait must equal the app's own 1753.2 ms within 1 ms (skipped without traceprinter).
```
$ python3 -m unittest discover -s tests -v
Ran 23 tests in 0.437s
OK
```
Mutation check: making `deadlocks()` ignore 1- and 2-cycles gives `FAILED (failures=2, errors=1)`, so the tests do catch it.
Test-only runs (crash_demo, hello, one deadlock_demo) were deleted from runs/.

## 2026-12-09 - Final verification from scratch

Clean state: deleted every file QNX Doctor had put in the target's home (listed with `ls -la ~` first; only files
dated today, root-owned ones with sudo, plus `cores/crash_demo.core`). The image's own files were left alone. Deleted the
host-side binaries. Then one fresh login shell with an empty environment
(`env -i HOME=$HOME TERM=xterm USER=$USER bash -lc '...'`, full log in `.work/final.log`):
```
$ git log --oneline -1
46c2f42 Host tool: friendly errors, crash detection, run any binary; add tests
$ ssh -p 2222 qnxuser@localhost "ls -A"
.cache .config .curlrc .local .profile .ssh bin cores lib projects repos solutions tmp
$ python3 -m unittest discover -s tests
Ran 23 tests in 0.490s
OK
$ scripts/demo.sh --no-open
QNX qnxqemu 8.0.0 2026/06/05-16:26:03EDT x86pc x86_64
qcc scanner/qnx_doctor_scan.c ... qcc samples/mutex_deadlock_demo_fixed.c      (7 files)
=== Running deadlock_demo (buggy) with a kernel trace
kernel trace: 161601 thread events, saved runs/deadlock_demo-20261209-030609.kev.gz
  [critical] Deadlock: A_client → B_server → C_server → A_client
=== Running deadlock_demo_fixed (fixed) with a kernel trace
  no deadlock or priority inversion found
=== Running inversion_demo 1500 (buggy) with a kernel trace
RESULT inversion_demo: high-priority thread waited 1755.7 ms for the mutex
  [serious] Priority inversion: H_control (prio 30) waited 1756 ms on L_logger (prio 10)
=== Running inversion_demo_fixed 1500 (fixed) with a kernel trace
RESULT inversion_demo_fixed: high-priority thread waited 252.9 ms for the mutex
  no deadlock or priority inversion found
$ python3 host/qnx_doctor.py run --trace mutex_deadlock_demo
  [critical] Deadlock: T1_transfer → T2_report → T1_transfer
  [warning] mutex_deadlock_demo.1 is blocked behind the deadlock
$ python3 host/qnx_doctor.py run --trace mutex_deadlock_demo_fixed
  no deadlock or priority inversion found
$ ssh -p 2222 qnxuser@localhost "pidin -F %N | grep -c demo"
0                                                       <- nothing left running on the target
```
Report (headless Chrome, `#view=ba`): `A_client ≥ 3,210 ms (never recovered) → 71.3 ms`,
`H_control 1,756 ms → 253 ms (6.9× shorter)`, `T1_transfer ≥ 3,401 ms → 90.3 ms`. The deadlock trace says C_server
blocked last at 291.5 ms. README screenshots and results table updated to these runs.

Two things seen in the logs that are expected, not bugs: the buggy demo's output ends in `C MsgSend` (C's MsgSend
fails when `slay` kills the processes, and it is killed while printing the error); the mutex demos print `Terminated` (the sh
wrapper reporting the `slay`). The "note: inversion_demo exited about 1750 ms into the capture" line is the normal exit.
Open question for review: the fixed runs' "longest block" (71.3 ms for A_client on REPLY) includes REPLY waits on any
server, e.g. the filesystem when printf writes the log file, not only waits on B.

## 2026-12-09 - Review pass 1 (host tool)

Reread `host/qnx_doctor.py` end to end. Found and fixed:
1. **Possible false deadlocks.** One scanner sample is not atomic (threads are read one after another), so a single sample
   could show a cycle that never existed. A knot must now appear in two consecutive samples (a one-sample capture is taken
   as is). All 29 saved runs keep their verdicts (re-analyzed from raw data: every buggy run still critical/serious, every
   fixed run still 0 findings). New tests: cycle in one sample only → no finding; in two samples → critical.
2. **Missed bug class: server that never replies.** A client REPLY-blocked on a server whose threads are all back in
   RECEIVE produced no edge and no finding. Now a warning after 1 s. New sample pair `samples/noreply_demo*.c`
   (`MsgError`, sys/neutrino.h:807). On the target:
   ```
   $ python3 host/qnx_doctor.py run --trace noreply_demo
   [client] request 21 -> 42
   [server] request -1 is invalid
     [warning] client never got a reply from server's process        (title reworded afterwards, see below)
   $ python3 host/qnx_doctor.py run --trace noreply_demo_fixed
   [client] request -1 failed: Invalid argument
   [client] request 5 -> 10
     no deadlock or priority inversion found
   ```
   Title now: "No reply: client waits for server (pid N), which is idle in MsgReceive". Tests on synthetic data (1 s threshold)
   and on both saved runs.
3. `parse()` crashed on a truncated JSON line (dropped ssh link); now skips it with a warning.
4. `analyze()` used bare `sys.exit` for two errors; now `die()` like the rest. Stale state-list comment, unused
   `BLOCKING` constant, and the module docstring for `run` fixed. `demo` key uses `removesuffix("_fixed")` instead of
   `replace` (an app called `my_fixed_srv` would have been mangled).
5. README limitations were missing: `run`/`scan` only capture processes named like the app, so a deadlock through
   another server process is not found; "longest block" counts short filesystem REPLY waits too (why the fixed
   deadlock_demo shows 71.3 ms). Both added. Results table has the noreply row.

`python3 -m unittest discover -s tests` → `Ran 28 tests ... OK`.

## 2026-12-09 - Review pass 2 (report page, tutorial, README)

1. **Run menu click path tested for real.** Before, only `#run=` URLs had been tested. Now: `python3 -m http.server`
   on 127.0.0.1 plus a test page (`.work/t/dd.html`, not committed) that loads the report in an iframe, sets the `<select>` and
   dispatches `change`, then headless Chrome `--dump-dom`:
   ```
   initial: noreply_demo_fixed · qnxqemu - QNX 8.0.0 - x86pc · 3,491 ms captured
   after change to noreply_demo-20261209-030854.js: hash=#run=noreply_demo-20261209-030854.js
   meta: noreply_demo · qnxqemu - QNX 8.0.0 - x86pc · 3,476 ms captured
   findings: ● WARNING No reply: client waits for server (pid 22233123), which is idle in MsgReceive ...
   options: 30, first after latest: noreply_demo_fixed · 2026-12-09 03:09 · kernel trace
   ```
2. **Wrong times in the Run menu.** They were the target's clock shown as UTC: a run saved at 03:06 (host, CET) showed
   "02:11". The guest clock is about 5 minutes off; `date` is not in the guest image (`bash: date: command not found`), so
   the offset is estimated from that example. `runs/index.js` now has `when`, the host local time from the file name,
   and the page shows that.
3. **noreply report contradicted itself.** The finding said "2961 ms" (procfs, at the last sample) while the timeline showed
   3,476 ms; the wait-for graph said "no thread was blocked on another thread". Now the finding uses the trace length
   ("for 3476 ms (kernel trace, still blocked at the end of the capture)") or says "at the last sample (T ms)", and
   the wait is drawn as a non-cycle REPLY edge client → server (it can never form a knot: the idle server has no
   outgoing edge). Screenshot checked.
4. Before/after card for a run with no blocking said "0 ms / no thread blocked on the app". Now: "no SEND, REPLY or
   mutex wait seen during the capture". Spacing between the intro and the first demo fixed.
5. TUTORIAL: the inversion output was from an older version ("waited ≥1720 ms"); replaced with the final run's real
   output (1756 ms; app 1755.7 / 252.9 ms). Build output now lists the noreply samples. The tooltip text it quotes
   (`L_logger at prio 30 (base 10)`) checked against index.html:314.
6. README had no description of the data format; added "Report data format" with the three additions to the original
   schema (`send` state, optional prio as 4th timeline value, optional meta/thread fields). The mock-up's header comment
   (`report/sample-data.js`) still said the scanner would overwrite it; fixed.

Tests: `Ran 28 tests ... OK`.

## 2026-12-09 - Review pass 3 (scanner, README claims, scan mode)

Scanner reread (`scanner/qnx_doctor_scan.c`): no bugs found. Notes: `-n` matches substrings (`deadlock_demo` also matches
`mutex_deadlock_demo`); harmless because the host keeps only the exact process name. `struct _thread_name` has a
flexible `name_buf` (sys/neutrino.h:478-482); 8 + `_NTO_THREAD_NAME_MAX` (100, neutrino.h:476) fits in
`procfs_threadctl.data[1024]` (procfs.h:106).

README claims tested that had not been tested in that form:
```
$ python3 host/qnx_doctor.py run --trace path/to/my_app --my-flag
error: path/to/my_app not found                      exit=1  (the flag goes to the app, argparse does not reject it)
$ ssh qnx 'nohup ./inversion_demo 4000 > inv_bg.log 2>&1 &'
$ time python3 host/qnx_doctor.py scan --trace --samples 30 inversion_demo
kernel trace: 67019 thread events, saved runs/inversion_demo-20261209-031259.kev.gz
  [serious] Priority inversion: H_control (prio 30) waited 1994 ms on L_logger (prio 10)
real 0m3.777s
(app on target)  [ 4302.8 ms] H got the mutex after waiting 4251.3 ms
```
**Bug found: "waited 1994 ms" was wrong.** H had blocked before the capture began; the trace segment is clamped to 0, so
the title showed only the traced part, without "≥". Fixed: a mutex wait that starts at the capture start takes
its start from the kernel's `nsec_since_block` (procfs said 3653 ms at the 1451 ms sample), and the title gets "≥". Now:
`waited ≥4196 ms` (app: 4251.3 ms, the wait went on after the capture), detail "already blocked on the mutex when the
capture began (procfs: since about -2203 ms) and stayed blocked until 1993.7 ms (still blocked when the capture ended)".
Second bug, found by the same run: "still blocked at the end" compared rounded (3-decimal) segment ends with a 1e-6
tolerance, so it could be missed. Tolerance is now 1e-3. New test: the saved scan run must give "≥" with a value between
procfs's 3653 ms and the app's 4251.3 ms.

The same "≥" rule now applies to the "longest block" numbers (KPI, before/after): `blockedAtStart` is added to
runs/index.js. It shows that the fixed mutex demo's 90.3 ms wait started before the first sample (the app starts a
few ms before sampling begins), so it reads "≥ 90.3 ms". That is accurate, not a regression.

**Before/after pairing.** That scan became the newest buggy inversion run and would have been compared with
`inversion_demo_fixed 1500`. Scans are now labelled "NAME (scan)" and left out, and buggy/fixed runs are paired only
when their arguments match (heading now "inversion_demo 1500 vs inversion_demo_fixed 1500"). Screenshot checked and
copied to docs/img/report-before-after.png.

All 30 saved runs were re-analyzed from raw data: every finding title is unchanged (script compared old and new
titles: 30× "same"). `python3 -m unittest discover -s tests` → `Ran 29 tests ... OK`.

## 2026-12-09 - Review pass 4 (README second half, demo.sh)

- README "Limitations" said a deadlock is always reported; since pass 1 it must last two consecutive samples
  (100 ms by default) before the capture ends. Reworded. "Dates from the target's clock (UTC)" was stale since pass 2;
  replaced, and the ~5 min guest clock offset noted. Added the "waits open at capture start are clamped, shown as ≥" limit
  and the no-reply REPLY edge to "How it works". Layout table paths checked (`ls -d hello LICENSE scripts/boot-qnx.sh
  samples/README.md`: all exist).
- `scripts/demo.sh` ignored unknown arguments, so `demo.sh --help` would have started the whole demo. Now:
  ```
  $ scripts/demo.sh --help      -> prints the header comment, exit=0
  $ scripts/demo.sh --bogus     -> usage: scripts/demo.sh [--no-open]   (--help for details)   exit=2
  $ bash -n scripts/demo.sh     -> syntax-ok
  ```

## 2026-12-09 - Review pass 5 (C warnings, index tests)

- All C code (scanner, 8 samples, crash test) compiled with `qcc -Vgcc_ntox86_64 -Wall -Wextra -O2`: zero warnings.
  `qnx_doctor.py build` now uses `-Wextra` too, so new warnings show up; rebuilt all 9 binaries cleanly.
- New tests for the data behind the before/after view: `headline()` marks a wait starting at 0 as `blockedAtStart`;
  runs/index.js has `demo`/`args`/`scan`/`when` right for the saved scan and the 1500 ms pair; the index lists exactly
  the saved runs/*.js files. `Ran 32 tests ... OK`.

## 2026-12-09 - Review pass 6: end-to-end rerun after the review fixes

Passes 1-5 changed the analysis, so the demo ran again from an empty environment:
```
$ env -i HOME=$HOME TERM=xterm USER=$USER bash -lc 'cd ~/qnx-doctor-repo && time scripts/demo.sh --no-open'
=== Running deadlock_demo (buggy) with a kernel trace
  [critical] Deadlock: A_client → B_server → C_server → A_client
=== Running deadlock_demo_fixed (fixed) with a kernel trace
  no deadlock or priority inversion found
=== Running inversion_demo 1500 (buggy) with a kernel trace
RESULT inversion_demo: high-priority thread waited 1753.0 ms for the mutex
  [serious] Priority inversion: H_control (prio 30) waited 1753 ms on L_logger (prio 10)
=== Running inversion_demo_fixed 1500 (fixed) with a kernel trace
RESULT inversion_demo_fixed: high-priority thread waited 252.0 ms for the mutex
  no deadlock or priority inversion found
real	0m22.794s                        exit=0
```
Confirms README's "under a minute" (22.8 s including the build). The README results table still quotes the 03:06 run;
these runs agree with it within a few ms.

## 2026-12-09 - Review pass 7 (copy-paste safety, repo size)

- `runs/` is now 45 MB (97 files; 42.9 MB of it .kev.gz), not the 7.7 MB reported in step 4, because every traced run
  adds about 1.3 MB. README now says so and how to prune: delete a run's files, then `qnx_doctor.py index`.
  Tested on a copy in .work/: deleting noreply_demo_fixed's files → `runs/index.js: 33 runs`, 0 mentions left.
- The tutorial's and README's `ssh-keygen ... -f ~/.ssh/id_ed25519` asks "Overwrite (y/n)?" when a key already
  exists. Now `[ -f ~/.ssh/id_ed25519 ] || ssh-keygen ...`; run here with a key present: nothing happens, exit 0.

## 2026-12-09 - Review pass 8 (old runs, no-reply false positives)

- Old sampled run (`#run=inversion_demo-20261209-023600.js`, 3-value segments, no trace) renders correctly in headless
  Chrome: finding with "≥3224 ms", timeline, delay chart, no priority tooltips. The schema additions are backward compatible.
- No-reply rule: a resource manager that holds a rcvid on purpose (blocking `read()` until data arrives) looks
  the same as a lost reply. The finding is a warning and now says so; README limitation added. The code comment
  was stale ("No edge exists"); fixed. noreply_demo run re-analyzed; tests `OK`.

## 2026-12-09 - Demo video plan

CLAUDE.md plan step 7 ends with "tell Joani what clips to record". Added `docs/VIDEO.md`: 7 clips, about 2:30 in total,
using only commands that were run here (demo.sh: 22.8 s in pass 6; diff and ssh uname from the tutorial). The colors and
labels it mentions were checked against report/index.html (mutex = green #00b894, run = blue, tooltip
"L_logger at prio 30 (base 10)" at index.html:314). Recording itself is for Joani (needs his screen and YouTube account).

## 2026-12-09 - Blocked: live Devpost rules

Tried to re-read the live rules (CLAUDE.md asks for that before submission):
`WebFetch https://qnx.devpost.com/rules` → `HTTP 403 Forbidden`; `https://qnx.devpost.com/` → `HTTP 403 Forbidden`
(the site refuses automated clients). **Joani: open the rules page in your browser before submitting** and check
against this list of what the repo provides, as far as CLAUDE.md describes the requirements:
- public repo with an open-source license: MIT (`LICENSE`), pushed to origin main.
- build instructions naming QNX version / target / toolchain: README "Tested environment" and "Build and run"
  (QNX SDP 8.0, x86_64 QEMU image, `qcc -Vgcc_ntox86_64`).
- evidence of QNX use: `runs/` (raw captures + kernel traces from the target), DEVLOG with real commands and output.
- demo video under 3 min on YouTube: plan in `docs/VIDEO.md`; recording and upload are yours.
- deadline Dec 15 2026, 2pm EST (8pm Tirana).
Anything in the live rules beyond this (text fields, screenshots, team info, AI-use disclosure) has not been checked.

## 2026-12-09 - Review pass 9 (tutorial step 8)

Step 8 quoted "→ 0.10 ms after the fix" as if fixed. Across saved runs the fixed deadlock_demo's longest block is
`[0.1, 0.1, 0.1, 34.4, 71.3]` ms (from runs/index.js), so the text now gives that range and the reason. The reason was
checked, not assumed. In `runs/deadlock_demo_fixed-20261209-030616.jsonl`, A_client's only non-app wait is
`REPLY` on pid 32773 (2 samples), and on the target:
```
$ ssh qnx 'sudo -n pidin -p 32773 -F "%a %N"'
   32773 devb-eide
```
devb-eide is the disk/filesystem driver, so the 71.3 ms is A waiting for a write to finish. That is normal, not
a wait on another demo thread. (Without sudo, `pidin -p` fails with "introspection_get_proc_info() failed:
Operation not permitted".)

## 2026-12-09 - Judge pass 1: verdict banner, default run, time-travel replay

Branch `working-v1` (origin) keeps the last known-good state. Rule for this pass: `scripts/demo.sh` and the tests
must both pass before every push.

**Verdict banner and default run** (`report/index.html`, `report/fixes.js`)
- With no `#run=` in the URL the page now opens on the newest kernel-traced run of the *buggy* `deadlock_demo`.
  `#run=latest` (or "Latest run" in the menu) still shows `report/data.js`; `qnx_doctor.py` now prints that hint,
  and TUTORIAL step 7 says so (it used to say "reload", which would now show the buggy run).
- A big verdict at the top: red DEADLOCK, orange PRIORITY INVERSION, green HEALTHY, one plain-English sentence built
  from the run's own findings, and for the bundled demos the known fix as a small diff (display only).
- `report/fixes.js` quotes `diff -u samples/X.c samples/X_fixed.c`. A test checks every `-` line is in the buggy
  sample and not the fixed one, and every `+` line is in the fixed one, so the diff cannot drift from the code.

**Time-travel replay** (wait-for graph card): play/pause, a slider, a zoom toggle, lanes under the graph, and a
dashed cursor in "Thread states over time" at the same moment. Only real data is used: *who* waits on whom comes
from the procfs scans (`waitFor`), *when* comes from the timeline (the kernel trace in traced runs). An edge is live
while its thread is in the matching blocked state (SEND/REPLY/MUTEX; JOIN = not running/ready), taking that thread's
longest such interval. The cycle turns red when its last edge starts. Earlier short REPLY blocks of A_client (before
289.7 ms in the 19:10 run) get no edge: the scans do not say whom they were on (most likely stdout), so none is drawn.
The deadlock forms within 0.02 ms of a 3.5 s capture, so when the graph forms within <1% of the capture the replay
opens zoomed on that moment (button toggles the whole capture). Rendering only changes attributes per animation
frame (requestAnimationFrame); no redraw.

Data check on the default run (python mirror of the page's rule, `scripts/report_media.py times`):
```
$ python3 scripts/report_media.py times
default run: deadlock_demo-20261209-191000.js
  p946209t1 -> p946210t1 REPLY cycle=True blocked 289.704 .. 3496.39
  p946210t1 -> p946211t1 REPLY cycle=True blocked 289.706 .. 3496.39
  p946211t1 -> p946209t1 SEND cycle=True blocked 289.723 .. 3496.39
cycle closes at 289.723
```
This matches the finding text from the analysis ("Kernel trace: C_server was the last to block, at 289.7 ms").

**Headless browser.** No Chromium in WSL, and pip is missing (no sudo; bootstrapping pip was refused by the
permission system, so nothing was installed). The Windows Microsoft Edge that is already installed runs headless
from WSL (`msedge.exe --headless=new --dump-dom / --screenshot`, page at `file://wsl.localhost/...`).
`scripts/report_media.py` wraps it (stdlib only, incl. its own PNG decoder and GIF encoder) and
`tests/test_report.py` uses it; the browser tests skip when no browser is found. DOM dump at three moments:
```
t=289.69   edges on: none                  caption: No thread of the cycle is blocked yet.
t=289.705  A->B on, grey                   caption: 289.7040 ms: A_client blocks (REPLY) waiting on B_server
t=289.71   A->B, B->C on, grey             caption: 289.7060 ms: B_server blocks (REPLY) waiting on C_server
t=289.724  A->B, B->C, C->A on, all red    caption: 289.7230 ms: the loop closes: DEADLOCK. ...
t=1000     all three on, red
```
`tests/test_report.py` asserts this for every edge 0.5 us before and after its start, that autoplay moves time
forward, that `#run=latest` still shows `data.js`, and that every one of the saved runs renders a verdict and a
replay. A GIF frame was decoded back with an independent decoder to check the encoder (pixel count 760000/760000,
image correct).

Fixes found by looking at screenshots: node state labels overlapped the next node in the left column (row spacing
77 -> 96 px); `inversion_demo` opened zoomed on 0-124 ms and hid the 1.75 s inversion (zoom-first only below 1%
of the capture now); at the end of that capture the app has exited, so the replay starts just after the last wait
began instead of on an empty graph.

Gate before pushing (QEMU target up):
```
$ time scripts/demo.sh --no-open                       exit=0, real 0m24.7s
=== Running deadlock_demo (buggy) with a kernel trace
kernel trace: 160401 thread events, saved runs/deadlock_demo-20261209-192849.kev.gz
  [critical] Deadlock: A_client → B_server → C_server → A_client
=== Running deadlock_demo_fixed (fixed) with a kernel trace
  no deadlock or priority inversion found
=== Running inversion_demo 1500 (buggy) with a kernel trace
RESULT inversion_demo: high-priority thread waited 1753.8 ms for the mutex
  [serious] Priority inversion: H_control (prio 30) waited 1754 ms on L_logger (prio 10)
=== Running inversion_demo_fixed 1500 (fixed) with a kernel trace
RESULT inversion_demo_fixed: high-priority thread waited 252.2 ms for the mutex
  no deadlock or priority inversion found
view it: report/index.html#run=latest  (or pick 'Latest run' in the page's Run menu)

$ python3 scripts/report_media.py times
default run: deadlock_demo-20261209-192849.js
  ... blocked 291.826 / 291.828 / 291.845 (SEND, last) ... cycle closes at 291.845
$ source ~/qnx800/qnxsdp-env.sh; python3 -m unittest discover -s tests
Ran 38 tests in 41.429s
OK
```
(The traceprinter-based tests need the SDP environment sourced, as before; without it they fail with exit 127.)
The 19:10 runs in `runs/` were made by an earlier `demo.sh` run today that had not been committed yet; they are
committed with this pass. `docs/HOW_WE_USE_QNX.md` cites `host/qnx_doctor.py:235, 241-250, 702-703`; all new
host code is below those lines and they were rechecked unchanged.

## 2026-12-09 - Judge pass 2: `qnx_doctor.py live APP` (stretch goal, done in about 20 minutes)

The scanner already flushes after every sample (`scanner/qnx_doctor_scan.c:340`), so live mode needed no target
changes. `live` copies APP and the scanner, starts APP with `nohup`, and reads the scanner's stream over one ssh
connection (`-c` large or `--seconds`). About once a second (`--refresh`) it analyzes the newest `--window` seconds
(default 10), rebased to start at 0 ms, and writes `report/live.js` atomically (write + `os.replace`). On Ctrl+C or
`--seconds` it stops the app (`slay`), writes a final `live.js` with `done: true`, and saves the whole stream as a
normal run in `runs/` (label "(live)"; `runs/index.js` treats it like a scan, so it is not used for "Before and after"
or as the page's default). The page's `#run=live` (also "Live session" in the Run menu) reloads `live.js` with a script tag
every second (works from `file://`, no server), re-renders when the data changes, and shows a LIVE banner.
Live data is procfs sampling only (no kernel trace: the trace is fetched and parsed after `tracelogger` stops).
`report/live.js` is gitignored. HOW_WE_USE_QNX.md's cited lines were rechecked: an extra docstring line
had moved them by one, so that line was dropped (the command is listed by `--help`).

Run on the QEMU target, with the page loaded in headless Edge 6 s in:
```
$ python3 host/qnx_doctor.py live --seconds 10 deadlock_demo
live: deadlock_demo is running on the target. Open report/index.html#run=live  (Ctrl+C to stop)
live update 10 (10 s)
threads: 4, wait-for edges: 3, findings: 1
  [critical] Deadlock: A_client → B_server → C_server → A_client
report data: report/data.js  (raw capture: runs/deadlock_demo-20261209-193239.jsonl)
exit=0

page (#run=live), dumped mid-session:
  data-run="live"
  meta: deadlock_demo (live) · qnxqemu - QNX 8.0.0 - x86pc · 4,851 ms captured
  loadBanner: ● LIVE · Updated 19:32:33, 5.2 s after the start; showing the last 10 s of procfs scans, refreshed every second.
  vTitle: ■ DEADLOCK: deadlock_demo is frozen for good
```
Index entry of the saved session: `"app": "deadlock_demo (live)", "scan": true, "traced": false`.
New tests (`tests/test_analysis.py` LiveWindow): the live file from a real saved capture has a 1 s window starting at
0 ms with the deadlock finding; nothing is written before the app appears in a sample.

Gate before pushing: `scripts/demo.sh --no-open` exit 0 (deadlock: critical; fixed: clean; inversion: H waited
1754.3 ms, serious; fixed: 252.2 ms, clean), then `python3 -m unittest discover -s tests`: Ran 40 tests, OK.
From now on the runs a gate makes are kept in `.work/gate-runs/` (gitignored), not committed: each gate adds about
6.5 MB of traces, and the README images are made from the committed default run (`deadlock_demo-20261209-192849`).
`runs/index.js` was rebuilt with `qnx_doctor.py index` and the tests re-run on that tree: OK.

## 2026-12-09 - Judge pass 3: README images and GIF, "scan any running app"

**Images** (`docs/img/`, made by `scripts/report_media.py` from the committed default run
`deadlock_demo-20261209-192849`, dark theme, 1000 px wide): `replay.gif` (30 frames over the zoom window
291.796-291.875 ms, last frame held 3 s; 1014 KiB), `replay-before.png` (t = 291.8365 ms: A→B and B→C grey, C running),
`replay-at.png` (t = 291.845 ms: all three edges red), `replay-after.png` (t = 2000 ms, whole capture),
`report-verdict.png` (top of the page). They are at the top of README.md, replacing `report-deadlock.png`
(the file stays in `docs/img/`). The README also describes the verdict, the replay, `#run=latest`, live mode
and the browser tests.

**Scan of a program that is not ours**: `io-sock`, the QNX 8 network stack, on the running target:
```
$ ssh qnx 'sudo -n pidin -F "%a %N"' | awk '{print $2}' | sort -u     (excerpt)
devb-eide devc-pty devc-ser8250 dhcpcd io-sock io-usb-otg mqueue pipe qconn random slogger2 sshd ...
$ python3 host/qnx_doctor.py scan --trace io-sock
kernel trace: 212975 thread events, saved runs/io-sock-20261209-193532.kev.gz
threads: 51, wait-for edges: 0, findings: 0
  no deadlock or priority inversion found
report data: report/data.js  (raw capture: runs/io-sock-20261209-193532.jsonl)
$ ssh qnx 'sudo -n pidin -p io-sock' | wc -l
52                                   (51 threads + header: matches the scan)
```
From the saved run: the largest blocked total is `iousb_poll_tq` 1.678 ms; `virtio_pci0 irq 257` ran 462 times in
the capture (README says "most likely" the scan's own ssh traffic: that is an inference, not measured).
Only `io-sock` was tried, and the README says so. The page rendered it (green HEALTHY, 51 lanes), which showed a
pre-existing problem: with no edges the wait-for graph puts the nodes in a grid, and its height was capped, so 51 nodes
were cut off. The height now fits all nodes.

Gate before pushing: `scripts/demo.sh --no-open` exit 0 (deadlock critical; fixed clean; inversion 1752.5 ms serious;
fixed 252.3 ms clean); images regenerated (byte-identical to the committed ones); gate runs moved to
`.work/gate-runs/`, `qnx_doctor.py index` (44 runs), then `python3 -m unittest discover -s tests`: Ran 40 tests, OK.
`host/qnx_doctor.py` lines cited by `docs/HOW_WE_USE_QNX.md` (235, 241-250, 702-703) rechecked: unchanged.
This ends the five-item judge pass.

## 2026-12-09 - Round 2, step 1: static hosting readiness

- `.nojekyll` (GitHub Pages serves the files as they are, no Jekyll) and a root `index.html` that redirects to
  `report/index.html` (meta refresh + `location.replace`, keeps the `#run=...` hash).
- The report only uses relative URLs (`data.js`, `fixes.js`, `../runs/index.js`, `../runs/<file>`, `live.js`), so it
  works under any subpath. Added an inline favicon (`data:,`) so a static server sees no `/favicon.ico` 404, and an
  error collector in the page (`window.QNX_DOCTOR_ERRORS`, `<html data-errors>`) for script errors and failed loads.
- Headless browser with real interaction: WSL2 runs in NAT mode, so WSL cannot reach the DevTools port of the Windows
  Edge, but the Windows Node 22 (`node.exe`, built-in `fetch` + `WebSocket`) can. `scripts/site_check.mjs` drives the
  page over DevTools: it selects a run in the Run menu (change event), drags the slider with
  `Input.dispatchMouseEvent`, clicks Play, and collects `Runtime.exceptionThrown`, `console.error`, `Log` errors,
  failed requests and HTTP >= 400. `scripts/site_check.py --serve` serves the repo with `python3 -m http.server` from
  a temporary parent folder holding a `qnx-doctor` symlink, i.e. at `/qnx-doctor/report/`.
```
$ python3 scripts/site_check.py --serve                 exit=0
serving /home/hp/qnx-doctor-repo at http://localhost:52159/qnx-doctor/
  PASS page loads and renders the default run | http://localhost:52159/qnx-doctor/report/
  PASS opens on the buggy deadlock_demo run with a red verdict | deadlock_demo-20261209-192849.js | ■ DEADLOCK: ...
  PASS run menu lists the saved runs | 44 runs, 46 menu entries
  PASS picking a run in the menu loads it from runs/ | inversion_demo-20261209-192901.js -> inversion_demo 1500 · ...
  PASS dragging the slider moves replay time | t = 291.7960 ms -> t = 291.8750 ms
  PASS graph changes with the slider (edges off at the start, red loop at the end) | start [00,00,00] end [11,11,11]
  PASS Play animates the replay | t = 291.7960 ms -> t = 291.8109 ms (❚❚ Pause)
  PASS no console errors, exceptions or failed requests | none (6 responses)
```
- `tests/test_hosting.py`: the same check from the repo root `/qnx-doctor/` (must redirect to the report), and a
  negative test: a copy of `report/` without `runs/` must fail with `HTTP 404 .../runs/index.js` (it does).
  First run failed: `picking a run ... -> deadlock_demo ...`. That was a race in the checker (its wait condition also
  matched the old run's title), not a page bug; it now waits for the title to change. Then 3 runs in a row: `Ran 3
  tests ... OK`.
Gate: `scripts/demo.sh --no-open` exit 0 (deadlock critical; fixed clean; inversion 1752.5 ms serious; fixed
253.9 ms clean); `python3 -m unittest discover -s tests`: Ran 43 tests, OK. Gate runs parked in `.work/gate-runs/`.

## 2026-12-09 - Round 2, step 2: GitHub Pages, homepage, topics

All through REST (`gh api`) and `gh repo edit`; no GraphQL. Account `bardhojorgo22-beep`, token scopes `repo`, `read:org`.
```
$ gh api repos/bardhojorgo22-beep/qnx-doctor --jq '{visibility, has_pages, homepage, topics}'
{"has_pages":false,"homepage":null,"topics":[],"visibility":"public"}
$ gh api -X POST repos/bardhojorgo22-beep/qnx-doctor/pages -f 'source[branch]=main' -f 'source[path]=/' -f build_type=legacy
{"url":"https://api.github.com/repos/bardhojorgo22-beep/qnx-doctor/pages","status":null,...,
 "html_url":"https://bardhojorgo22-beep.github.io/qnx-doctor/","build_type":"legacy",
 "source":{"branch":"main","path":"/"},"public":true,"https_enforced":true}
$ gh repo edit bardhojorgo22-beep/qnx-doctor --homepage "https://bardhojorgo22-beep.github.io/qnx-doctor/" \
    --add-topic qnx --add-topic rtos --add-topic deadlock-detection --add-topic developer-tools --add-topic qemu --add-topic tracing
exit=0
$ gh api repos/bardhojorgo22-beep/qnx-doctor --jq '{homepage, topics, has_pages}'
{"has_pages":true,"homepage":"https://bardhojorgo22-beep.github.io/qnx-doctor/",
 "topics":["deadlock-detection","developer-tools","qemu","qnx","rtos","tracing"]}
```
Polling (curl retries every 15 s, up to 10 min):
```
20:10:43
200 https://bardhojorgo22-beep.github.io/qnx-doctor/report/index.html
20:12:08
$ gh api repos/bardhojorgo22-beep/qnx-doctor/pages/builds/latest --jq '{status, commit, duration, error: .error.message}'
{"commit":"62a6d5e7608a67baad37c2b262253d67ad8e1c19","duration":88619,"error":null,"status":"built"}
200 /   200 /report/   200 /runs/index.js   200 /docs/img/replay.gif
```
Live site in headless Edge, entering at the site root (so the redirect is tested too):
```
$ python3 scripts/site_check.py https://bardhojorgo22-beep.github.io/qnx-doctor/        exit=0
ok True location https://bardhojorgo22-beep.github.io/qnx-doctor/report/index.html#run=deadlock_demo-20261209-192849.js
  PASS page loads and renders the default run
  PASS opens on the buggy deadlock_demo run with a red verdict | deadlock_demo-20261209-192849.js | ■ DEADLOCK: ...
  PASS run menu lists the saved runs | 44 runs, 46 menu entries
  PASS picking a run in the menu loads it from runs/ | inversion_demo-20261209-192901.js -> inversion_demo 1500 · ...
  PASS dragging the slider moves replay time | t = 291.7960 ms -> t = 291.8750 ms
  PASS graph changes with the slider (edges off at the start, red loop at the end) | start [00,00,00] end [11,11,11]
  PASS Play animates the replay | t = 291.7960 ms -> t = 291.8107 ms (❚❚ Pause)
  PASS no console errors, exceptions or failed requests | none (7 responses)
```
Nothing for Joani to click: the API accepted every call.

## 2026-12-09 - Round 2, step 3: CI mode (exit codes, --fail-on, --json)

- Exit status: 0 clean; 2 when a finding is at or above `--fail-on` (critical | serious | warning | never, default
  serious, so deadlocks (critical), priority inversions and crashes exit 2, a "no reply" warning alone does not);
  1 for tool errors. argparse exits 2 on usage errors, which would read as "bug found", so the parser's `error()`
  now exits 1. Ctrl+C stays 130 (shell convention). `--json` prints `{exitCode, failOn, failing, app, target,
  method, durationMs, counts, findings}` on stdout and sends the normal output to stderr.
- `finish()` and `cmd_analyze` now return the analysis; `main()` turns it into the exit status. All new code is below
  the lines HOW_WE_USE_QNX.md cites (235, 241-250, 702-703: rechecked, unchanged).
- `scripts/demo.sh` runs the buggy demos on purpose, under `set -e`: it now accepts 2 (`|| [ $? -eq 2 ]`).
- Found while testing: `run deadlock_demo --json` passed `--json` to the *app* (everything after APP goes to the app,
  as with `--trace`), so no JSON came out and the exit code was 2 from the default mode. The README now says options go
  before the app. Those two runs were moved to `.work/gate-runs/`.

Saved runs, offline (`analyze`):
```
analyze deadlock_demo-20261209-192849 (+ --kev)          exit=2   [critical] Deadlock: A_client → B_server → C_server → A_client
analyze deadlock_demo_fixed-20261209-192854              exit=0   no deadlock or priority inversion found
analyze inversion_demo-20261209-192901                   exit=2   [serious] Priority inversion: H_control (prio 30) ...
analyze inversion_demo-... --fail-on critical            exit=0
analyze noreply_demo-...                                 exit=0   [warning] No reply: client waits for server ...
analyze noreply_demo-... --fail-on warning               exit=2
analyze nope.jsonl                                       exit=1   error: nope.jsonl not found
analyze (no RAW)                                         exit=1   error: qnx_doctor.py analyze: the following arguments are required: raw
```
On the target:
```
$ python3 host/qnx_doctor.py run --json deadlock_demo_fixed > fixed.json; echo "exit $?"
exit 0          {"exitCode": 0, "failOn": "serious", "failing": 0, ..., "findings": []}
$ python3 host/qnx_doctor.py run --json deadlock_demo > bug.json; echo "exit $?"
exit 2          {"exitCode": 2, ..., "counts": {"warning": 0, "serious": 0, "critical": 1},
                 "findings": [{"severity": "critical", "title": "Deadlock: A_client → B_server → C_server → A_client", ...}]}
```
(runs `deadlock_demo_fixed-20261209-201413`, `deadlock_demo-20261209-201418`, sampled, committed as the README example.)
`tests/test_cli.py` (7 tests, subprocess on saved runs, `--out` to a temp file): deadlock 2, all four fixed demos 0,
inversion 2, thresholds, tool errors 1 (missing file, unknown option, bad `--fail-on`, unknown command), `--json`
parses and its text goes to stderr, kernel-traced deadlock 2. First run: 1 failure, the test took the newest
`deadlock_demo` capture, which was the live session and has no `.kev.gz`; it now takes the newest traced one. Then OK.
Gate: `scripts/demo.sh --no-open` exit 0 with the buggy demos now exiting 2 inside it (inversion 1758.9 ms; fixed 252.1 ms); `python3 -m unittest discover -s tests`: Ran 50 tests, OK.

## 2026-12-09 - Round 2, step 4: final gate and live check

README top now links the live demo. Gate before that push: `scripts/demo.sh --no-open` exit 0 (deadlock critical;
fixed clean; inversion 1754.5 ms serious; fixed 252.7 ms clean); tests: Ran 50 tests, OK. Pushed `b702011`.
```
$ gh api repos/bardhojorgo22-beep/qnx-doctor/pages/builds/latest --jq '.commit + " " + .status'   (polled every 15 s)
20:18:19 pushed ... 20:19:04  b702011c2f3ce2558d84d48ff7144255e274c487 built
$ curl -s -o /dev/null -w "%{http_code}" https://bardhojorgo22-beep.github.io/qnx-doctor/      200
$ curl -s https://bardhojorgo22-beep.github.io/qnx-doctor/README.md | grep -c "Live demo:"       1
$ python3 scripts/site_check.py https://bardhojorgo22-beep.github.io/qnx-doctor/                exit=0
ok True location https://bardhojorgo22-beep.github.io/qnx-doctor/report/index.html#run=deadlock_demo-20261209-192849.js
  PASS page loads and renders the default run
  PASS opens on the buggy deadlock_demo run with a red verdict | deadlock_demo-20261209-192849.js | ■ DEADLOCK: ...
  PASS run menu lists the saved runs | 46 runs, 48 menu entries
  PASS picking a run in the menu loads it from runs/ | inversion_demo-20261209-192901.js -> inversion_demo 1500 · ...
  PASS dragging the slider moves replay time | t = 291.7960 ms -> t = 291.8750 ms
  PASS graph changes with the slider (edges off at the start, red loop at the end) | start [00,00,00] end [11,11,11]
  PASS Play animates the replay | t = 291.7960 ms -> t = 291.8108 ms (❚❚ Pause)
  PASS no console errors, exceptions or failed requests | none (7 responses)
```
A headless Edge screenshot of the live root URL (`#theme=dark`) shows the report: red DEADLOCK verdict, the fix diff,
KPIs, findings. Noticed, not changed: on this run the finding's sampled estimate says the cycle closed "at about
284 ms", the verdict (from the trace annotation) says "about 292 ms"; the same finding also gives the kernel-trace
time, 291.8 ms. This ends round 2. (This DEVLOG entry went through one more gate before its own push.)

**The gate for this entry failed**, so nothing was pushed:
```
FAIL: test_play_advances_time (test_report.ReportInBrowser.test_play_advances_time)
AssertionError: 290.582 not greater than 290.582
Ran 50 tests in 90.431s   FAILED (failures=1)
```
During a gate the newest traced deadlock run is the gate's own capture (`deadlock_demo-20261209-201936`).
Reproduced with that run: 3 of 5 failed; with the committed default run 5 of 5 passed. Cause: under
`--virtual-time-budget` the headless browser runs only about one animation frame, so autoplay moves time by about one
frame (291.8063 -> 291.8064 ms on the old run, which reads with 4 decimals; the new run's wider window reads
with 3 decimals, so the move rounds away). The page was fine and the test was weak. Changes:
- `tests/test_report.py`: `test_autoplay_starts` checks only that `#...&play` starts the replay (Pause shown, time not
  before the start).
- `scripts/site_check.mjs` (real time over DevTools, used by `tests/test_hosting.py` and for the live site) now
  checks the speed: moved trace time vs. window span × elapsed / 8 s. The page exposes `QNX_DOCTOR_REPLAY.time()`
  and `.playMs` for it.
```
$ python3 scripts/site_check.py --serve      (3 times)
moved 0.02914 ms of trace in 1521 ms, expected ~0.02928
moved 0.02898 ms of trace in 1513 ms, expected ~0.02913
moved 0.02898 ms of trace in 1510 ms, expected ~0.02907
```
i.e. the replay runs within 0.5% of its intended speed.
Gate after the fix: `scripts/demo.sh --no-open` exit 0 (inversion 1752.5 ms serious; fixed 252.7 ms clean); tests: Ran 50 tests, OK. Pushed.

## 2026-12-09 - Browser checks: always close the browser and delete its profile

Joani reported about 15 blank "QNX Doctor report" windows of `msedgewebview2.exe` left on the Windows desktop after
the checks. Measured here (`.work/count.ps1`: Win32_Process command lines, window titles, `qnxdoc*` folders in %TEMP%):
```
before a check:   msedgewebview2.exe: 6   msedge.exe: 0    temp profiles: 36
during site_check: msedgewebview2.exe: 6   msedge.exe: 17 (all with a qnxdoc profile)
after site_check:  msedgewebview2.exe: 6   msedge.exe: 0    temp profiles: 37
```
The 6 `msedgewebview2.exe` belong to Windows Search (`--webview-exe-name=SearchHost.exe`) and never changed; our
checks run `msedge.exe`, and on this machine it exited after normal runs. I could not reproduce visible windows. Found
and fixed instead:
- every one-shot launch (`--dump-dom`, `--screenshot`) shared one profile, `qnxdoc-browser`. Chromium allows one
  browser per profile: a launch while an earlier one still runs hands its page to the old browser as a new window;
- on a timeout or crash only the WSL-side launcher was killed, not the Windows browser;
- temp profiles were never deleted (39 had piled up: `qnxdoc-browser`, `qnxdoc-browser-cdpPORT` ...).

Change (`scripts/report_media.py`, `scripts/site_check.py` only): each launch gets its own new profile
(`%TEMP%\qnxdoc-<pid>-<n>-<ms>`) and is always `--headless=new`. In a `finally` block: the DevTools check first asks the
browser to quit (`Browser.close`). Then any process whose command line names the profile is stopped (PowerShell
`Stop-Process` on Windows, `pkill -f` / process group on Linux), and the profile folder is deleted. On Windows a
running browser keeps files in its profile open, so a failed delete means something is still alive: stop it and retry.

Forced failure (a DevTools-port browser never exits on its own; `timeout=5`):
```
DURING (2.5 s in): msedgewebview2.exe: 6   msedge.exe: 16   (with a qnxdoc profile: 16) | temp profiles: 40
timed out after 10.4 s as forced; cleanup ran
AFTER: msedgewebview2.exe: 6   msedge.exe: 0   (with a qnxdoc profile: 0) | temp profiles: 39
```
Deleted the 39 old `qnxdoc*` profiles (none in use). Then everything that opens a browser
(`tests.test_report`, `tests.test_hosting`, `site_check.py` on the live Pages URL, `report_media.py shots`):
```
BEFORE           msedgewebview2.exe: 6   msedge.exe: 0                               temp profiles: 0
DURING sample 1  msedgewebview2.exe: 6   msedge.exe: 2                               temp profiles: 1
DURING sample 3  msedgewebview2.exe: 6   msedge.exe: 12 (with a qnxdoc profile: 12)  temp profiles: 1
Ran 9 tests in 148.617s  OK;  live check exit=0;  shots exit=0 (images byte-identical)
AFTER            msedgewebview2.exe: 6   msedge.exe: 0                               temp profiles: 0
```
Cost: those 9 tests took 149 s instead of about 60 s (a fresh profile per launch, plus deleting it through /mnt/c).
Also noted: one `site_check.py --serve` run made while a PowerShell count ran in parallel reported
`load failed: net::ERR_CONNECTION_REFUSED`; it passed twice in a row when run alone. Not changed.
Gate: `scripts/demo.sh --no-open` exit 0; tests: Ran 50 tests in 140.5 s, OK; afterwards msedgewebview2.exe 6, msedge.exe 0, temp profiles 0.
