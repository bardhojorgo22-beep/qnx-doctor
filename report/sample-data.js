// SAMPLE DATA - placeholder so the report page can be designed before the scanner exists.
// Not loaded by the report page; kept for reference. Real runs are in report/data.js and runs/.
window.QNX_DOCTOR_DATA = {
  meta: {
    sample: true,
    app: "bank_demo (sample)",
    target: "qnxqemu - QNX 8.0.0 - x86_64 (QEMU)",
    durationMs: 1200
  },
  // prio: QNX priority, higher number = more urgent
  threads: [
    { id: "sensor_rd", name: "sensor_rd", prio: 40 },
    { id: "db_srv",    name: "db_srv",    prio: 30 },
    { id: "cache_srv", name: "cache_srv", prio: 25 },
    { id: "net_io",    name: "net_io",    prio: 20 },
    { id: "ui_main",   name: "ui_main",   prio: 15 },
    { id: "logger",    name: "logger",    prio: 5 }
  ],
  // [startMs, endMs, state]  states: run | ready | reply | mutex | idle
  timeline: {
    ui_main:   [[0,60,"run"],[60,90,"reply"],[90,200,"run"],[200,400,"idle"],[400,460,"run"],[460,500,"reply"],[500,640,"run"],[640,1200,"reply"]],
    db_srv:    [[0,60,"idle"],[60,85,"run"],[85,640,"idle"],[640,665,"run"],[665,1200,"reply"]],
    cache_srv: [[0,665,"idle"],[665,685,"run"],[685,1200,"reply"]],
    sensor_rd: [[0,30,"run"],[30,300,"idle"],[300,320,"run"],[320,470,"mutex"],[470,500,"run"],[500,1200,"idle"]],
    logger:    [[0,250,"idle"],[250,330,"run"],[330,460,"ready"],[460,480,"run"],[480,1200,"idle"]],
    net_io:    [[0,320,"idle"],[320,460,"run"],[460,700,"idle"],[700,760,"run"],[760,900,"idle"],[900,1200,"reply"]]
  },
  // wait-for graph snapshot at the end of the trace: "from" is blocked waiting on "to"
  waitFor: [
    { from: "ui_main",   to: "db_srv",    kind: "SEND/REPLY", cycle: true },
    { from: "db_srv",    to: "cache_srv", kind: "SEND/REPLY", cycle: true },
    { from: "cache_srv", to: "ui_main",   kind: "SEND/REPLY", cycle: true },
    { from: "net_io",    to: "ui_main",   kind: "SEND/REPLY", cycle: false }
  ],
  annotations: [
    { type: "point", t: 685, label: "deadlock forms", severity: "critical" },
    { type: "span", t0: 320, t1: 470, label: "priority inversion", severity: "serious" }
  ],
  findings: [
    {
      severity: "critical",
      title: "Deadlock: ui_main → db_srv → cache_srv → ui_main",
      detail: "Each thread is blocked waiting for a reply from the next one, so none of them can ever answer. The cycle closed at 685 ms.",
      fix: "Break the cycle: let cache_srv notify ui_main with a pulse (MsgSendPulse) instead of a blocking send."
    },
    {
      severity: "serious",
      title: "Priority inversion: sensor_rd (prio 40) waited 150 ms on logger (prio 5)",
      detail: "net_io (prio 20) kept preempting logger while logger held the mutex that sensor_rd needed.",
      fix: "Create the mutex with the PTHREAD_PRIO_INHERIT protocol so the holder is boosted while a higher-priority thread waits."
    },
    {
      severity: "warning",
      title: "net_io has been blocked for 300 ms behind the deadlock",
      detail: "net_io sent a request to ui_main at 900 ms, but ui_main is stuck in the cycle and never receives it.",
      fix: "Fixing the deadlock above clears this one too."
    }
  ]
};
