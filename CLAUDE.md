# QNX Doctor - instructions for Claude Code

Owner: Joani (18, Tirana, solo). He does NOT write code. You build everything, he runs what you can't
(license prompts, recording video clips). Casual, direct communication; caveats up front, no fluff.

## Goal
Entry for the QNX Global Hackathon (https://qnx.devpost.com), category Developer Tooling and Host Tools.
Deadline: Dec 15 2026, 2pm EST (8pm Tirana). Needs: public repo with open-source license (MIT, done),
demo video under 3 min on YouTube, build instructions naming QNX version/target/toolchain,
evidence of QNX use. Re-read the live rules on the Devpost page before submission.

**QNX Doctor** finds concurrency bugs in QNX apps and shows them in a visual HTML report:
1. Base scanner: snapshot of threads, priorities, states.
2. Upgrade 1: deadlock detector (wait-for graph from SEND/REPLY/MUTEX blocked states, find cycles).
3. Upgrade 2: kernel-trace timeline (tracelogger .kev) showing thread states over time, priority inversion.
NOT doing: auto-fix and retest (Upgrade 3). Do not build it.

## Environment (verified working)
- Everything runs in WSL2 Ubuntu 24.04 on his Windows laptop. Run all commands in Ubuntu (`hp@...` prompt).
- QNX SDP 8.0 at ~/qnx800. Env: `source ~/qnx800/qnxsdp-env.sh`.
- Cross-compile: `qcc -Vgcc_ntox86_64 file.c -o out`. Target libs: ~/qnx800/target/qnx/x86_64/lib. Headers: ~/qnx800/target/qnx/usr/include.
- Target: QNX 8.0 x86_64 in QEMU. Boot with `scripts/boot-qnx.sh` (needs its own terminal; Ctrl+A then x stops it).
  NEVER run `mkqnximage --run` (rebuilds image, fails, wipes ifs.bin).
  If image damaged: `cd ~/qnx800/images/qemu; rm -rf qemu; ./unpack_qemu_image.sh > /dev/null`.
- Guest login qnxuser / qnxuser (root / root). SSH forwarded: host port 2222.
  Copy: `scp -P 2222 -o StrictHostKeyChecking=accept-new out qnxuser@localhost:~/` (fallback `-o MACs=hmac-sha2-256`).
  Run remotely: `ssh -p 2222 qnxuser@localhost ./out`. Password prompts: set up an ssh key or use sshpass so you can automate.
  Boot QEMU in the background (e.g. tmux session) so you can drive it over ssh.
- No graphics in the guest (`/dev/screen` fails, expected). The report is generated as HTML on the host.
- Known useful headers: sys/procfs.h (DCMD_PROC_TIDSTATUS), sys/states.h (STATE_SEND=4, RECEIVE=5, REPLY=6, MUTEX=13, CONDVAR=14, ...),
  sys/debug.h (thread status struct), sys/trace.h, sys/tracelog.h, sys/traceparser.h, sys/neutrino.h.
  Libs: libtracelog, libslog2.

## Rules
- Verify every QNX function/struct/field against the real headers and docs in the SDP before using it. Do not guess API names.
- Everything must really run on QNX 8.0 in QEMU. Never present fake data as measured. The sample data in report/data.js
  is flagged `meta.sample: true`; real runs must set it to false.
- Keep fallbacks: if kernel tracing is hard, the pidin/procfs-based scanner and deadlock detector must still work end to end.
- Commit small and often with clear messages; push to origin main. Keep README build instructions accurate (QNX 8.0, QEMU, qcc).
- Open-source friendly: MIT, no secrets, no credentials in the repo.

## Evidence rule
- Never say something works without running it on the QNX target and showing the real command and real output.
- When you use a QNX function or struct field, cite the header file and line where you found it.
- Keep `docs/DEVLOG.md`: for each step, the command run, the real output (trimmed), and what it proved. Append, never rewrite history.
- If something fails or you are unsure, say so plainly. A failed run logged honestly is better than a guessed success.

## Plan (do in order, get each working before the next)
1. Scanner (C, runs on target): walk /proc, for each process/thread output JSON lines: pid, tid, name, priority, state,
   and if blocked on SEND/REPLY/MUTEX the object it waits on (read the fields from the real struct in sys/debug.h).
2. Samples (C, runs on target): `samples/deadlock_demo.c` (3 threads/processes in a SEND/REPLY cycle), `samples/inversion_demo.c`
   (classic priority inversion with a mutex), and fixed versions of each (`*_fixed.c`).
3. Host tool (Python or shell, no heavy deps): scp+run scanner over ssh, build wait-for graph, detect cycles,
   write report/data.js in the same schema as the existing sample (meta, threads, timeline, waitFor, annotations, findings).
4. Trace timeline: use tracelogger on the target to capture a .kev, parse thread state changes (libtraceparser) into `timeline`.
5. Report page (report/index.html already exists with deadlock graph, timeline, findings, table views, light/dark): extend only as
   needed, e.g. a delay chart. Keep the data.js schema stable.
6. docs/TUTORIAL.md: short codelab walking through buggy -> detected -> fixed -> clean report.
7. Final: README polished, run everything fresh from a clean boot, tell Joani what clips to record for the demo video.

## Report data schema (report/data.js)
`window.QNX_DOCTOR_DATA = { meta:{sample,app,target,durationMs}, threads:[{id,name,prio}], timeline:{threadId:[[startMs,endMs,state]]},
waitFor:[{from,to,kind,cycle}], annotations:[{type:"point"|"span",...}], findings:[{severity:"critical"|"serious"|"warning",title,detail,fix}] }`
States: run | ready | reply | mutex | idle.
