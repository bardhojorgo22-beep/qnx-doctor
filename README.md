# QNX Doctor

A host-side diagnostic tool for QNX Neutrino systems. It scans a running QNX target and reports
deadlocks (as a wait-for graph), priority inversion and thread-state timelines in a visual HTML report.

Built for the QNX Global Hackathon, category: Developer Tooling and Host Tools. License: MIT.

**Status: early skeleton.** The report page in `report/` currently shows clearly labeled sample data.
The scanner is being built.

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

## View the report page

Open `report/index.html` in a browser. No build step.

## Layout

- `hello/` - toolchain smoke test (QNX evidence)
- `scripts/` - QEMU boot script
- `scanner/` - target-side scanner (planned)
- `samples/` - buggy and fixed example programs (planned)
- `report/` - HTML report page and its data
- `docs/` - tutorial (planned)
