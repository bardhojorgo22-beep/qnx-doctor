# Demo video plan (under 3 minutes)

Devpost asks for a demo video under 3 minutes on YouTube that shows the project working on QNX. This plan uses
only things that run for real; every command below was run on this setup (see docs/DEVLOG.md). Record the screen
with the Windows Snipping Tool (Win+Shift+R) or OBS. Total target: about 2:30, which leaves a margin.

Before recording: boot the target (`scripts/boot-qnx.sh` in its own terminal), wait for `login:`, make the
Ubuntu terminal font large (Ctrl + mouse wheel), and close other windows.

| # | Length | On screen | What to say (suggestion) |
|---|---|---|---|
| 1 | 0:15 | README top on GitHub (the deadlock screenshot) | "QNX Doctor finds deadlocks and priority inversions in QNX apps and shows them in a visual report." |
| 2 | 0:15 | The QEMU terminal with the QNX boot / `login:` prompt, then in Ubuntu: `ssh -p 2222 qnxuser@localhost uname -a` | "Everything runs on a real QNX 8.0 target in QEMU, built with the QNX SDP 8.0 qcc toolchain." |
| 3 | 0:35 | Ubuntu: `cd ~/qnx-doctor-repo && scripts/demo.sh` and let it run (about 25 s) | "One command builds the scanner and the demo programs, runs each buggy program and its fixed version on the target with a kernel trace, and analyzes them." Point at the `[critical] Deadlock: A_client → B_server → C_server → A_client` line and the `RESULT ... waited 1753 ms` line. |
| 4 | 0:40 | The report that opens: pick `deadlock_demo` in the Run menu. Show Findings, then the timeline (hover a block to show the tooltip), then the red triangle in the wait-for graph | "Three processes wait on each other in a message-passing cycle. The kernel trace shows the exact moment it formed, and the tool says which MsgSend to change." |
| 5 | 0:30 | Run menu: the buggy `inversion_demo 1500`. Hover H_control's green bar and the priority inversion band. Then the fixed run: hover L_logger's blue block to show "L_logger at prio 30 (base 10)" | "Priority inversion: the high-priority thread waits 1.75 seconds while a medium thread hogs the CPU. With priority inheritance, L runs at priority 30 and the wait drops to 253 ms." |
| 6 | 0:15 | Scroll to "Before and after the fix" | "For every demo: the buggy run next to the fixed run, with the real numbers from the target." |
| 7 | 0:10 | `diff -u samples/deadlock_demo.c samples/deadlock_demo_fixed.c`, or `docs/TUTORIAL.md` on GitHub | "The fix is one line; the tutorial walks through it step by step. MIT licensed, everything is on GitHub." |

Tips:
- If something goes wrong during recording, just rerun: every run is saved in `runs/` and appears in the Run menu.
- Do not show your Windows user folder, email or GitHub tokens on screen.
- Upload to YouTube as Public or Unlisted (check the current Devpost rules) and paste the link into the submission.
