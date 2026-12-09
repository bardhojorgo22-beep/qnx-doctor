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
