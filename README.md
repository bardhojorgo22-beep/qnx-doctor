# QNX Doctor

A host-side diagnostic tool for QNX Neutrino systems. It scans a running QNX target and reports
deadlocks (as a wait-for graph), priority inversion and thread-state timelines in a visual HTML report.

Built for the QNX Global Hackathon, category: Developer Tooling and Host Tools. License: MIT.

**Status: scanner, samples, host tool and kernel-trace timeline work on QNX 8.0 (see `docs/DEVLOG.md` for real runs).**

## Tested environment

| Item | Value |
|---|---|
| QNX version | QNX SDP 8.0 (target `uname`: QNX 8.0.0) |
| Target | x86_64 QNX 8.0 Quick Start Target Image, run in QEMU |
| Toolchain | `qcc -Vgcc_ntox86_64` from the SDP |
| Host | Windows 11, WSL2 Ubuntu 24.04, QEMU with KVM |

## Build and run the hello sample

1. Install QNX SDP 8.0 and the QEMU Quick Start Target Image with QNX Software Center (free non-commercial license).
2. Unpack the image: `cd ~/qnx800/images/qemu && ./unpack_qemu_image.sh`
3. Boot it: `./scripts/boot-qnx.sh` (login `qnxuser` / `qnxuser`)
4. In another terminal, cross-compile and copy:
   ```
   source ~/qnx800/qnxsdp-env.sh
   qcc -Vgcc_ntox86_64 hello/hello.c -o hello/hello
   scp -P 2222 hello/hello qnxuser@localhost:~/
   ```
5. In the QNX console run `./hello`. Expected: `Compiled for QNX Neutrino` and `Hello from QNX 8.0.0 ...`.

**Note:** do not use `mkqnximage --run` here. In our setup it rebuilds the image, fails with
"Non-directory 'bin' has child nodes" and damages `ifs.bin`. Boot QEMU directly with the script.
If the image is damaged: `cd ~/qnx800/images/qemu; rm -rf qemu; ./unpack_qemu_image.sh`.

## Run QNX Doctor

With the target booted (step 3 above) and passwordless ssh to it (`ssh-copy-id -p 2222 qnxuser@localhost`):
```
source ~/qnx800/qnxsdp-env.sh
python3 host/qnx_doctor.py build                         # qcc: scanner + all samples
python3 host/qnx_doctor.py run deadlock_demo             # deploy, start, sample, stop, analyze
python3 host/qnx_doctor.py run inversion_demo 3000
python3 host/qnx_doctor.py scan my_app                   # sample an app already running on the target
python3 host/qnx_doctor.py --trace run inversion_demo 1500   # + kernel trace (tracelogger) for an exact timeline
```
`--trace` runs `tracelogger` on the target (needs the instrumented kernel `procnto-smp-instr`, which the QEMU image
uses) and decodes the .kev on the host with the SDP's `traceprinter`. If that fails, the tool falls back to the
procfs-sampled timeline and says so in the report.
Each run writes `report/data.js` and keeps the raw capture in `runs/`. The scanner needs root to resolve mutex owners;
the tool uses `sudo -n` on the target when it is available (it is for `qnxuser` on the QEMU image).

## View the report page

Open `report/index.html` in a browser. No build step.

## Layout

- `hello/` - toolchain smoke test (QNX evidence)
- `scripts/` - QEMU boot script
- `scanner/` - target-side scanner (C, runs on QNX): one JSON line per thread
- `samples/` - buggy and fixed example programs (deadlock, mutex deadlock, priority inversion)
- `host/` - host tool (Python 3, stdlib only): deploy, sample, wait-for graph, findings
- `runs/` - raw captures from real QNX runs (`.jsonl` scans, `.kev.gz` kernel traces) and the report data made from them
- `report/` - HTML report page and its data (`sample-data.js` is the original design placeholder)
- `docs/` - tutorial (planned)
