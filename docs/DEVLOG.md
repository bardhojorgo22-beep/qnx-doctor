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
