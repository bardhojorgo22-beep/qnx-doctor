// Known fixes for the bundled demos, shown in the report's verdict box (display only, never applied).
// Each diff is an excerpt of `diff -u samples/<demo>.c samples/<demo>_fixed.c`; tests/test_report.py checks that
// every "-" line is in the buggy file and every "+" line is in the fixed one, so this cannot drift from the code.
window.QNX_DOCTOR_FIXES = {
 "deadlock_demo": {
  "file": "samples/deadlock_demo.c",
  "summary": "C notifies A with a non-blocking pulse instead of a blocking MsgSend, so blocking messages only flow A → B → C.",
  "diff": [
   "@@ C_server: notify A without blocking @@",
   " } else {",
   "-    /* BUG: blocking notification back to A while A waits on B */",
   "-    printf(\"[C pid %d] notifying A (blocking MsgSend)\\n\", getpid()); fflush(stdout);",
   "-    if (MsgSend(coid, \"done\", 5, reply, sizeof reply) == -1) die(\"C MsgSend\");",
   "+    /* FIX: non-blocking notification back to A */",
   "+    if (MsgSendPulse(coid, 10, _PULSE_CODE_MINAVAIL, 1) == -1) die(\"C MsgSendPulse\");",
   " }",
   "@@ A_client: collect the pulse after its own MsgSend returns @@",
   " printf(\"[A] job %d done: %s\\n\", job, reply); fflush(stdout);",
   "+struct _pulse pulse;                       /* collect C's notification */",
   "+if (MsgReceive(chid, &pulse, sizeof pulse, NULL) == 0)",
   "+    printf(\"[A] got pulse from C, value %d\\n\", pulse.value.sival_int);"
  ]
 },
 "inversion_demo": {
  "file": "samples/inversion_demo.c",
  "summary": "The mutex uses priority inheritance, so L_logger runs at H_control's priority while it holds the lock.",
  "diff": [
   "@@ mutex protocol @@",
   "-#define MUTEX_PROTOCOL  PTHREAD_PRIO_NONE      /* BUG: no priority inheritance */",
   "+#define MUTEX_PROTOCOL  PTHREAD_PRIO_INHERIT   /* FIX: priority inheritance */"
  ]
 }
};
