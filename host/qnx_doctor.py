#!/usr/bin/env python3
"""QNX Doctor host tool.

Runs the target-side scanner over ssh, builds a wait-for graph from the real
thread states, finds deadlocks and priority inversions, and writes the report
data file (report/data.js) used by report/index.html.

Python 3 standard library only. Commands:

  build                     cross-compile scanner and samples with qcc (needs qnxsdp-env.sh sourced)
  run APP [ARGS...]         copy APP (a name in samples/ or a path to a QNX binary) + scanner to the
                            target, start APP, sample it, stop it, analyze, write the report
  scan NAME                 sample an app that is already running on the target (by process name)
  analyze RAW.jsonl         analyze a saved scanner capture offline (--kev FILE.kev[.gz] for the trace)

  --trace                   also record a kernel trace (tracelogger) for an exact timeline; parsed on the
                            host with the SDP's traceprinter. Falls back to the sampled timeline if it fails.

Common options: --host localhost --port 2222 --user qnxuser --interval 50 --samples 60
                --out report/data.js
"""
import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCANNER = os.path.join(ROOT, "scanner", "qnx_doctor_scan")
RUNS = os.path.join(ROOT, "runs")

# QNX state name (sys/states.h) -> report state (run | ready | send | reply | mutex | idle)
STATE_MAP = {"RUNNING": "run", "READY": "ready", "SEND": "send", "REPLY": "reply", "MUTEX": "mutex"}
BLOCKED_STATES = ("send", "reply", "mutex")
WORK = os.path.join(ROOT, ".work")                 # scratch files, gitignored
NO_REPLY_MS = 1000          # REPLY-blocked this long on a server whose threads all wait in RECEIVE -> warning


# ---------------------------------------------------------------- target access

def die(msg, code=1):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


class Target:
    def __init__(self, host, port, user):
        self.dest = f"{user}@{host}"
        self.ssh = ["ssh", "-p", str(port), "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new"]
        self.scp = ["scp", "-q", "-P", str(port), "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new"]

    def check(self):
        """Fail early, with a hint, when the target cannot be reached without a password."""
        try:
            r = subprocess.run(self.ssh + ["-o", "ConnectTimeout=5", self.dest, "uname -sr"],
                               capture_output=True, text=True, timeout=20)
        except subprocess.TimeoutExpired:
            die(f"the target {self.dest} did not answer within 20 s. Is QEMU running (scripts/boot-qnx.sh)?")
        if r.returncode == 0:
            return r.stdout.strip()
        err = r.stderr.strip()
        if "Connection refused" in err or "Connection reset" in err or "closed by remote host" in err:
            hint = "the target is not running or still booting: start scripts/boot-qnx.sh and wait for login:"
        elif "Permission denied" in err:
            hint = "ssh key login is not set up: see docs/TUTORIAL.md step 2 (ssh-copy-id -p PORT qnxuser@localhost)"
        elif "Could not resolve" in err or "No route" in err or "timed out" in err:
            hint = "check --host and --port"
        else:
            hint = "see the ssh error above"
        die(f"cannot reach the QNX target {self.dest} ({err.splitlines()[-1] if err else 'no error text'})\n  {hint}")

    def run(self, cmd, check=True):
        r = subprocess.run(self.ssh + [self.dest, cmd], capture_output=True, text=True)
        if check and r.returncode != 0:
            die(f"target command failed ({r.returncode}): {cmd}\n{r.stderr.strip()}")
        return r.stdout

    def copy(self, *paths):
        """Upload under a temporary name, then rename: a rename works even while an old copy
        of the binary is still running or mapped on the target."""
        for p in paths:
            base = os.path.basename(p)
            r = subprocess.run(self.scp + [p, f"{self.dest}:~/.{base}.new"], capture_output=True, text=True)
            if r.returncode != 0:
                die(f"copying {p} to the target failed: {r.stderr.strip()}")
            self.run(f"mv -f .{shlex.quote(base)}.new {shlex.quote(base)}")


def sudo_prefix(t):
    """Root is needed to read other processes' memory (mutex owners). Fall back to no sudo."""
    if t.run("sudo -n true 2>/dev/null && echo yes", check=False).strip() == "yes":
        return "sudo -n "
    print("warning: passwordless sudo not available; mutex owners may be missing", file=sys.stderr)
    return ""


# ---------------------------------------------------------------- parsing

def parse(lines):
    """Scanner JSON lines -> (meta, [(t_ms, {(pid, tid): thread})])."""
    meta, samples, cur = {}, [], None
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:              # e.g. the last line of a capture cut off by a dropped ssh link
            print(f"warning: skipping a malformed scanner line: {line[:80]}", file=sys.stderr)
            continue
        typ = rec.get("type")
        if typ == "meta":
            meta = rec
        elif typ == "sample":
            cur = {}
            samples.append((rec["t_ms"], cur))
            meta.setdefault("_cycles", []).append(rec.get("cycles"))
        elif typ == "thread":
            if cur is None:                       # single-shot capture without sample lines
                cur = {}
                samples.append((0.0, cur))
            cur[(rec["pid"], rec["tid"])] = rec
    return meta, samples


def tid_key(t):
    return f"p{t['pid']}t{t['tid']}"


# ---------------------------------------------------------------- wait-for graph

def edges_for(sample):
    """Wait-for edges of one sample: list of (from_key, to_key, kind)."""
    by_pid = {}
    for (pid, _), t in sample.items():
        by_pid.setdefault(pid, []).append(t)
    out = []
    for t in sample.values():
        st, w = t["state_name"], t.get("wait", {})
        if st in ("SEND", "REPLY"):
            if w.get("nd", 0) != 0 or w.get("pid") in (None, 1):   # remote node, or procnto itself
                continue
            server = by_pid.get(w["pid"])
            if not server:
                continue                                         # server not in this capture
            receivers = [s for s in server if s["state_name"] == "RECEIVE"]
            if st == "SEND" and any(s["wait"].get("chid") == w.get("chid") for s in receivers):
                continue                                         # someone is ready to receive it
            for s in server:
                if s["state_name"] != "RECEIVE":
                    out.append((tid_key(t), tid_key(s), st))
        elif st == "MUTEX" and "owner_tid" in w:
            o = sample.get((w["owner_pid"], w["owner_tid"]))
            if o:
                out.append((tid_key(t), tid_key(o), "MUTEX"))
        elif st == "JOIN":
            o = sample.get((t["pid"], w.get("tid")))
            if o:
                out.append((tid_key(t), tid_key(o), "JOIN"))
    return out


def deadlocks(nodes, edges):
    """Strongly connected components with no edge leaving them (a "knot"): every thread
    in it waits only on threads in it, so none can ever run again."""
    adj = {n: [] for n in nodes}
    for a, b, _ in edges:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, [])
    index, low, stack, on, comps, counter = {}, {}, [], set(), [], [0]

    def strong(v):                                   # Tarjan, iterative
        work = [(v, iter(adj[v]))]
        index[v] = low[v] = counter[0]; counter[0] += 1
        stack.append(v); on.add(v)
        while work:
            node, it = work[-1]
            nxt = next(it, None)
            if nxt is None:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[node])
                if low[node] == index[node]:
                    comp = []
                    while True:
                        x = stack.pop(); on.discard(x); comp.append(x)
                        if x == node:
                            break
                    comps.append(comp)
            elif nxt not in index:
                index[nxt] = low[nxt] = counter[0]; counter[0] += 1
                stack.append(nxt); on.add(nxt)
                work.append((nxt, iter(adj[nxt])))
            elif nxt in on:
                low[node] = min(low[node], index[nxt])

    for n in list(adj):
        if n not in index:
            strong(n)
    knots = []
    for comp in comps:
        cs = set(comp)
        cyclic = len(comp) > 1 or comp[0] in adj[comp[0]]
        if cyclic and all(b in cs for a in comp for b in adj[a]):
            knots.append(cs)
    return knots


def cycle_order(knot, edges):
    """One walk around the knot, for the finding title."""
    nxt = {}
    for a, b, k in edges:
        if a in knot and b in knot and a not in nxt:
            nxt[a] = (b, k)
    start = min(knot)
    order, seen, cur = [start], {start}, start
    while True:
        b, _ = nxt[cur]
        if b in seen:
            # rotate so the walk starts where it closes
            i = order.index(b)
            return order[i:]
        order.append(b); seen.add(b); cur = b


# ---------------------------------------------------------------- analysis

# ---------------------------------------------------------------- kernel trace

TRACE_EVENT = re.compile(r"^t:0x([0-9a-f]+) CPU:(\d+) THREAD\s+:TH(\w+)\s+pid:(\d+) tid:(\d+)(?: priority:(\d+))?")
# tracelogger THREAD-class state names -> report states
TRACE_STATE = {"RUNNING": "run", "READY": "ready", "SEND": "send", "REPLY": "reply", "MUTEX": "mutex"}
TRACE_END = {"DEAD", "DESTROY"}
TRACE_NOT_STATE = {"CREATE"}


def find_traceprinter():
    for c in (os.environ.get("TRACEPRINTER"),
              os.path.expanduser("~/qnx800/host/linux/x86_64/usr/bin/traceprinter")):
        if c and os.path.exists(c):
            return c
    return shutil.which("traceprinter")


def parse_trace(text):
    """Text from the SDP's host traceprinter -> cycles/sec, sorted THREAD events, names."""
    cps, events, pnames, tnames = None, [], {}, {}
    rec, fields = None, {}

    def flush():
        if rec == "PROCCREATE_NAME" and "pid" in fields and "name" in fields:
            pnames[int(fields["pid"])] = os.path.basename(fields["name"])
        elif rec == "PROCTHREAD_NAME" and "pid" in fields and "tid" in fields and "name" in fields:
            tnames[(int(fields["pid"]), int(fields["tid"]))] = fields["name"]

    for line in text.splitlines():
        if "TRACE_CYCLES_PER_SEC::" in line:
            cps = int(line.split("::")[1])
            continue
        if line.startswith("t:0x"):
            flush()
            rec, fields = None, {}
            m = TRACE_EVENT.match(line)
            if m:
                events.append((int(m.group(1), 16), int(m.group(4)), int(m.group(5)), m.group(3),
                               int(m.group(6)) if m.group(6) else None))
            elif ":PROCCREATE_NAME" in line:
                rec = "PROCCREATE_NAME"
            elif ":PROCTHREAD_NAME" in line:
                rec = "PROCTHREAD_NAME"
        elif rec and ":" in line:
            k, v = line.strip().split(":", 1)
            fields[k] = v
    flush()
    events.sort(key=lambda e: e[0])
    if not cps:
        raise ValueError("no TRACE_CYCLES_PER_SEC in traceprinter output")
    return {"cps": cps, "events": events, "pnames": pnames, "tnames": tnames}


def trace_timeline(tr, keys, base, end_ms):
    """keys: {(pid, tid)}. Segments [start_ms, end_ms, state, prio] from every state change."""
    ms = lambda cyc: (cyc - base) * 1000.0 / tr["cps"]
    out = {}
    for cyc, pid, tid, ev, prio in tr["events"]:
        if (pid, tid) not in keys or ev in TRACE_NOT_STATE:
            continue
        t = max(0.0, ms(cyc))
        segs = out.setdefault((pid, tid), [])
        if segs and segs[-1][1] is None:
            segs[-1][1] = t
        if ev in TRACE_END:
            continue
        segs.append([t, None, TRACE_STATE.get(ev, "idle"), prio])
    for segs in out.values():
        if segs and segs[-1][1] is None:
            segs[-1][1] = end_ms
        merged = []
        for a, b, st, pr in segs:
            if merged and merged[-1][2] == st and merged[-1][3] == pr and abs(merged[-1][1] - a) < 1e-9:
                merged[-1][1] = b
            else:
                merged.append([a, b, st, pr])
        segs[:] = [[round(a, 3), round(b, 3), st, pr] for a, b, st, pr in merged if b > a]
    return out


def analyze(meta, samples, app=None, interval=None, run_label=None, trace=None):
    if not samples:
        die("no samples in capture")
    if app:                                           # exact process-name match
        samples = [(t, {k: v for k, v in s.items() if v["proc"] == app}) for t, s in samples]
    interval = interval or meta.get("interval_ms") or 0
    cyc0 = None
    if trace:
        cyc = meta.get("_cycles") or []
        if not cyc or None in cyc:
            die("scanner capture has no cycle counts (needs qnx_doctor_scan >= 0.4) for --trace")
        cyc0 = cyc[0]                                  # time 0 = first sample, same rdtsc clock as the trace
        samples = [((c - cyc0) * 1000.0 / trace["cps"], s) for c, (_, s) in zip(cyc, samples)]
    last_t = samples[-1][0]
    duration = round(last_t + (interval or 0))

    # names: thread name, or proc.tid; made unique with the pid when needed
    info, seen_name = {}, {}
    for _, s in samples:
        for t in s.values():
            info[tid_key(t)] = t
            if t["name"]:
                seen_name[tid_key(t)] = t["name"]    # a dead thread loses its name; keep the last one
    info = {k: dict(t, name=seen_name.get(k, t["name"])) for k, t in info.items()}
    base = {k: (t["name"] or f"{t['proc']}.{t['tid']}") for k, t in info.items()}
    counts = {}
    for n in base.values():
        counts[n] = counts.get(n, 0) + 1
    names = {k: (n if counts[n] == 1 else f"{n}@{info[k]['pid']}") for k, n in base.items()}

    # timeline, refined with the kernel's nsec_since_block for blocked states
    timeline = {}
    for i, (t_ms, s) in enumerate(samples):
        t_end = samples[i + 1][0] if i + 1 < len(samples) else t_ms + (interval or 1)
        for t in s.values():
            k, st = tid_key(t), STATE_MAP.get(t["state_name"], "idle")
            start = t_ms
            segs = timeline.setdefault(k, [])
            if st in BLOCKED_STATES and t.get("blocked_ns"):
                # the kernel says when this block began; use it (but never before the previous sample)
                since = t_ms - t["blocked_ns"] / 1e6
                prev_t = samples[i - 1][0] if i > 0 else 0.0
                start = max(prev_t, since, 0.0)
            if segs and segs[-1][2] == st and start <= segs[-1][1] + 1e-6:
                segs[-1][1] = t_end                    # same state continues
                continue
            if segs and segs[-1][1] > start:
                segs[-1][1] = start                    # previous state ended when this one began
            segs.append([start, t_end, st])
    for segs in timeline.values():
        for seg in segs:
            seg[0], seg[1] = round(seg[0]), round(seg[1])
        segs[:] = [s for s in segs if s[1] > s[0]]

    trace_segs = {}
    if trace:
        # threads of the app: seen in samples, or named as the app in the trace
        keys = {(t["pid"], t["tid"]) for t in info.values()}
        app_pids = {t["pid"] for t in info.values()} | {p for p, n in trace["pnames"].items() if n == app}
        keys |= {(p, tid) for _, p, tid, _, _ in trace["events"] if p in app_pids}
        end_ms = max(last_t + (interval or 0),
                     (trace["events"][-1][0] - cyc0) * 1000.0 / trace["cps"] if trace["events"] else 0)
        trace_segs = trace_timeline(trace, keys, cyc0, end_ms)
        for (p, tid), segs in trace_segs.items():
            k = f"p{p}t{tid}"
            if k not in info:                          # short-lived thread the sampler missed
                nm = trace["tnames"].get((p, tid)) or f"{trace['pnames'].get(p, p)}.{tid}"
                names[k] = nm
                info[k] = {"pid": p, "tid": tid, "name": nm, "real_prio": segs[0][3] or 0}
            elif trace["tnames"].get((p, tid)) and not info[k]["name"]:
                names[k] = trace["tnames"][(p, tid)]
        timeline = {f"p{p}t{tid}": segs for (p, tid), segs in trace_segs.items() if segs}
        duration = round(end_ms)

    def trace_block(k, state, t_ms):
        """Trace segment of thread k in `state` that covers t_ms (or None)."""
        p, tid = info[k]["pid"], info[k]["tid"]
        for seg in trace_segs.get((p, tid), []):
            if seg[2] == state and seg[0] <= t_ms + 1e-6 and (seg[1] >= t_ms - 1e-6):
                return seg
        return None

    findings, annotations, wait_for = [], [], {}
    first_dead = None
    last_sample = samples[-1][1]

    # deadlocks: a knot must show up in two consecutive samples. The scanner reads threads one after another,
    # so a single sample is not an atomic snapshot and could show a cycle that never existed; a real deadlock
    # never clears, so it is always in the next sample too. (A one-sample capture is taken as is.)
    per_sample = []
    for t_ms, s in samples:
        e = edges_for(s)
        per_sample.append((t_ms, s, e, deadlocks({tid_key(t) for t in s.values()}, e)))

    def confirmed(i):
        if len(per_sample) == 1:
            return per_sample[0][3]
        nxt = per_sample[i + 1][3] if i + 1 < len(per_sample) else []
        prv = per_sample[i - 1][3] if i > 0 else []
        return [k for k in per_sample[i][3] if k in nxt or k in prv]

    for i, (t_ms, s, e, _) in enumerate(per_sample):
        ks = confirmed(i)
        if ks:
            first_dead = (t_ms, s, e, ks)
            break
    final_edges = per_sample[-1][2]
    final_knots = confirmed(len(per_sample) - 1)
    graph_t, graph_sample, graph_edges, graph_knots = (last_t, last_sample, final_edges, final_knots)
    if first_dead and not final_knots:                # app went away; still show the deadlock
        graph_t, graph_sample, graph_edges, graph_knots = first_dead
    elif not final_edges:                              # show the last moment anything was blocked
        for _, s in reversed(samples):
            e = edges_for(s)
            if e:
                graph_sample, graph_edges = s, e
                break
    in_knot = set().union(*graph_knots) if graph_knots else set()
    for a, b, k in graph_edges:
        wait_for[(a, b)] = {"from": a, "to": b, "kind": k, "cycle": a in in_knot and b in in_knot}

    by_key = {tid_key(t): t for t in graph_sample.values()}
    for knot in graph_knots:
        order = cycle_order(knot, graph_edges)
        kinds = sorted({k for a, b, k in graph_edges if a in knot and b in knot})
        members = [by_key[k] for k in order]
        # kernel-measured (ms resolution, sys/debug.h): the cycle closed when its last member blocked
        newest = min(m.get("blocked_ns", 0) for m in members)
        formed = max(0.0, graph_t - newest / 1e6)
        title = "Deadlock: " + " → ".join(names[k] for k in order + [order[0]])
        detail = (f"{len(order)} threads wait on each other ({', '.join(kinds)}) and none can run again. "
                  + "; ".join(f"{names[tid_key(m)]} is {m['state_name']}-blocked"
                              f" for {m.get('blocked_ns', 0) / 1e6:.0f} ms" for m in members)
                  + f" (sample at {graph_t:.0f} ms), so the cycle closed at about {formed:.0f} ms.")
        if trace:
            starts = [trace_block(k, STATE_MAP.get(by_key[k]["state_name"], "idle"), graph_t)
                      for k in order]
            if all(starts):
                last = max(starts, key=lambda sg: sg[0])
                who = names[order[starts.index(last)]]
                formed = last[0]
                detail += (f" Kernel trace: {who} was the last to block, at {formed:.1f} ms; "
                           "from then on none of these threads ran again.")
        sends = [(x, y) for x, y, k in graph_edges if k == "SEND" and x in knot and y in knot]
        if set(kinds) <= {"SEND", "REPLY"}:
            hop = (f"{names[sends[0][0]]}'s MsgSend to {names[sends[0][1]]} is never received, because "
                   f"{names[sends[0][1]]} is itself blocked. " if len(sends) == 1 else "")
            fix = (hop + "Break the message cycle: make that hop non-blocking (MsgSendPulse instead "
                   "of MsgSend), or enforce a send hierarchy so blocking messages only flow one way.")
        elif kinds == ["MUTEX"]:
            fix = ("Lock the mutexes in one global order in every thread (or use "
                   "pthread_mutex_trylock and back off).")
        else:
            fix = "Break the cycle: one of these waits must become non-blocking or be reordered."
        findings.append({"severity": "critical", "title": title, "detail": detail, "fix": fix})
        annotations.append({"type": "point", "t": round(formed), "label": "deadlock forms",
                            "severity": "critical"})

    # threads waiting on a deadlocked thread from outside the knot
    for a, b, k in graph_edges:
        if b in in_knot and a not in in_knot:
            t = by_key[a]
            findings.append({
                "severity": "warning",
                "title": f"{names[a]} is blocked behind the deadlock",
                "detail": f"{names[a]} is {t['state_name']}-blocked on {names[b]}, which is part of the deadlock, "
                          f"for {t.get('blocked_ns', 0) / 1e6:.0f} ms so far.",
                "fix": "Fixing the deadlock above clears this one too."})

    # a client REPLY-blocked on a server whose threads are all back in RECEIVE: the server took the message and
    # never replied (lost rcvid, missing MsgReply on an error path). Drawn as a non-cycle REPLY edge. Deliberately deferred replies (resource managers) look the same: hence a warning.
    no_reply = {}
    for t_ms, s in samples:
        by_pid = {}
        for th in s.values():
            by_pid.setdefault(th["pid"], []).append(th)
        for th in s.values():
            w = th.get("wait", {})
            server = by_pid.get(w.get("pid")) if th["state_name"] == "REPLY" and w.get("pid") != 1 else None
            if server and all(x["state_name"] == "RECEIVE" for x in server) \
                    and th.get("blocked_ns", 0) / 1e6 >= NO_REPLY_MS:
                no_reply[tid_key(th)] = (th, server[0], t_ms)
    for k, (th, srv, t_ms) in no_reply.items():
        seg = trace_block(k, "reply", t_ms) if trace else None
        how_long = (f"for {'at least ' if seg[0] <= 1e-3 else ''}{seg[1] - seg[0]:.0f} ms (kernel trace, {'still blocked at the end of the capture' if seg[1] >= end_ms - 1e-3 else 'then released'})"
                    if seg else f"for {th['blocked_ns'] / 1e6:.0f} ms at the last sample ({t_ms:.0f} ms)")
        wait_for.setdefault((k, tid_key(srv)), {"from": k, "to": tid_key(srv), "kind": "REPLY", "cycle": False})
        findings.append({
            "severity": "warning",
            "title": f"No reply: {names[k]} waits for {names.get(tid_key(srv), srv['proc'])} (pid {srv['pid']}), "
                     "which is idle in MsgReceive",
            "detail": f"{names[k]} was REPLY-blocked on pid {srv['pid']} {how_long}, but every "
                      f"thread of pid {srv['pid']} is waiting in MsgReceive. The server received the message and has not "
                      "replied, and nothing in it is working on it. This is a bug unless the server holds the request "
                      "on purpose to reply later (for example a resource manager blocking a read until data arrives).",
            "fix": "Check the server's error paths: every MsgReceive that returns a rcvid needs a MsgReply or "
                   "MsgError, also when the request fails."})

    # priority inversion: a mutex waiter outranks the owner and the owner was not boosted
    inv = {}
    for t_ms, s in samples:
        running = [x for x in s.values() if x["state_name"] == "RUNNING"]
        for w in s.values():
            ww = w.get("wait", {})
            if w["state_name"] != "MUTEX" or "owner_tid" not in ww:
                continue
            o = s.get((ww["owner_pid"], ww["owner_tid"]))
            if not o or o["prio"] >= w["prio"] or o["state_name"] == "RUNNING":
                continue
            hogs = [x for x in running if o["prio"] < x["prio"] < w["prio"]]
            k = (tid_key(w), tid_key(o))
            rec = inv.setdefault(k, {"w": w, "o": o, "t0": t_ms, "t1": t_ms, "hogs": {}, "waited": 0})
            rec["t1"] = t_ms
            rec["waited"] = max(rec["waited"], w.get("blocked_ns", 0) / 1e6)
            for h in hogs:
                rec["hogs"][tid_key(h)] = h
    for (wk, ok), r in inv.items():
        w, o = r["w"], r["o"]
        hog_txt = ", ".join(f"{names[k]} (prio {h['prio']})" for k, h in r["hogs"].items())
        findings.append({
            "severity": "serious",
            "title": f"Priority inversion: {names[wk]} (prio {w['prio']}) waited ≥{r['waited']:.0f} ms "
                     f"on {names[ok]} (prio {o['prio']})",
            "detail": (f"{names[wk]} is blocked on a mutex held by {names[ok]}, whose priority stayed at "
                       f"{o['prio']} (not boosted), so it is {o['state_name']} instead of running. "
                       + (f"Meanwhile {hog_txt} kept the CPU. " if hog_txt else "")
                       + f"Seen in samples from {r['t0']:.0f} to {r['t1']:.0f} ms; the kernel reported "
                         f"{names[wk]} blocked for {r['waited']:.0f} ms."),
            "fix": ("Create the mutex with pthread_mutexattr_setprotocol(&attr, PTHREAD_PRIO_INHERIT) "
                    "(the QNX default) so the holder runs at the waiter's priority.")})
        span = (max(0.0, r["t1"] - r["waited"]), r["t1"] + (interval or 0))
        seg = trace_block(wk, "mutex", r["t1"]) if trace else None
        if seg:
            # a wait already running when the capture began is clamped to 0 in the trace; the kernel's
            # nsec_since_block (procfs) says when it really began
            began_before = seg[0] <= 1e-3
            start = min(seg[0], r["t1"] - r["waited"]) if began_before else seg[0]
            span = (max(0.0, start), seg[1])
            o_run = sum(min(b, seg[1]) - max(a, seg[0]) for a, b, st, _ in trace_segs.get((o["pid"], o["tid"]), [])
                        if st == "run" and b > seg[0] and a < seg[1])
            hog_run = {names[k]: sum(min(b, seg[1]) - max(a, seg[0])
                                     for a, b, st, _ in trace_segs.get((h["pid"], h["tid"]), [])
                                     if st == "run" and b > seg[0] and a < seg[1])
                       for k, h in r["hogs"].items()}
            still = seg[1] >= end_ms - 1e-3
            findings[-1]["title"] = (f"Priority inversion: {names[wk]} (prio {w['prio']}) waited "
                                     f"{'≥' if still or began_before else ''}{seg[1] - start:.0f} ms on {names[ok]} (prio {o['prio']})")
            findings[-1]["detail"] += (
                (f" Kernel trace: {names[wk]} was already blocked on the mutex when the capture began (procfs: since "
                 f"about {start:.0f} ms) and stayed blocked until {seg[1]:.1f} ms" if began_before else
                 f" Kernel trace: {names[wk]} was blocked on the mutex from {seg[0]:.1f} to {seg[1]:.1f} ms "
                 f"({seg[1] - seg[0]:.1f} ms)")
                + ("" if not still else " (still blocked when the capture ended)")
                + f"; in the traced part {names[ok]} ran for only {o_run:.1f} ms"
                + "".join(f", {n} ran for {v:.1f} ms" for n, v in hog_run.items()) + ".")
        annotations.append({"type": "span", "t0": round(span[0]), "t1": round(span[1]),
                            "label": "priority inversion", "severity": "serious"})

    sev = {"critical": 0, "serious": 1, "warning": 2}
    findings.sort(key=lambda f: sev[f["severity"]])

    # threads whose every observed SEND/REPLY wait is on procnto (pid 1), e.g. a parent in waitpid():
    # normal idling, so the before/after headline leaves them out
    kernel_only = {}
    for _, s in samples:
        for t in s.values():
            if t["state_name"] in ("SEND", "REPLY"):
                k = tid_key(t)
                kernel_only[k] = kernel_only.get(k, True) and t.get("wait", {}).get("pid") == 1
    threads = []
    for k in sorted(info):
        th = {"id": k, "name": names[k], "prio": info[k]["real_prio"]}
        if kernel_only.get(k):
            th["waitsOn"] = "procnto"
        threads.append(th)
    target = f"{meta.get('host', '?')} - {meta.get('sysname', 'QNX')} {meta.get('release', '?')} - {meta.get('machine', '?')}"
    return {
        "meta": {
            "sample": False,
            "app": run_label or app or "whole system",
            "target": target,
            "durationMs": duration,
            "method": ("kernel trace (tracelogger, " + str(len(trace["events"])) + " thread events) + procfs scans every "
                       f"{interval} ms for the wait-for graph" if trace else
                       f"procfs sampling every {interval} ms ({len(samples)} samples), qnx_doctor_scan on target"),
            "capturedAt": meta.get("time"),
        },
        "threads": threads,
        "timeline": timeline,
        "waitFor": list(wait_for.values()),
        "annotations": annotations,
        "findings": findings,
    }


def write_js(data, out):
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w") as f:
        f.write("// Generated by host/qnx_doctor.py from a real scan of a QNX target. Do not edit.\n")
        f.write("window.QNX_DOCTOR_DATA = ")
        json.dump(data, f, indent=1, ensure_ascii=False)
        f.write(";\n")


def headline(data):
    """Numbers for the before/after view: the longest single block of any thread."""
    best = None
    names = {t["id"]: t["name"] for t in data["threads"]}
    skip = {t["id"] for t in data["threads"] if t.get("waitsOn") == "procnto"}
    for k, segs in data["timeline"].items():
        if k in skip:
            continue
        for seg in segs:
            if seg[2] in BLOCKED_STATES and (best is None or seg[1] - seg[0] > best[1]):
                best = (k, seg[1] - seg[0], seg[2], seg[1] >= data["meta"]["durationMs"] - 1, seg[0] <= 0)
    sev = {"critical": 0, "serious": 0, "warning": 0}
    for f in data["findings"]:
        sev[f["severity"]] += 1
    out = {"findings": sev, "titles": [f["title"] for f in data["findings"]]}
    if best:
        out["longestBlock"] = {"thread": names.get(best[0], best[0]), "ms": round(best[1], 1),
                               "state": best[2], "stillBlockedAtEnd": best[3], "blockedAtStart": best[4]}
    return out


def write_index():
    """runs/index.js: the list of saved runs for the report's dropdown and before/after view."""
    import glob
    entries = []
    for js in sorted(glob.glob(os.path.join(RUNS, "*.js"))):
        if os.path.basename(js) == "index.js":
            continue
        with open(js) as f:
            txt = f.read()
        data = json.loads(txt[txt.index("=") + 1:].strip().rstrip(";"))
        m = data["meta"]
        app = m["app"].split()[0]
        stamp = re.search(r"-(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)\d\d\.js$", js)   # host local time of the capture
        entries.append({
            "when": "{}-{}-{} {}:{}".format(*stamp.groups()) if stamp else None,
            "file": os.path.basename(js), "app": m["app"], "demo": app.removesuffix("_fixed"),
            "args": m["app"][len(app):].strip(), "scan": m["app"].endswith(("(scan)", "(live)")),
            "fixed": app.endswith("_fixed"), "traced": m.get("method", "").startswith("kernel trace"),
            "capturedAt": m.get("capturedAt"), "durationMs": m["durationMs"], "method": m.get("method", ""),
            "appResult": [l for l in m.get("appOutput", []) if l.startswith("RESULT")],
            **headline(data)})
    with open(os.path.join(RUNS, "index.js"), "w") as f:
        f.write("// Generated by host/qnx_doctor.py: the saved runs in this folder. Do not edit.\n")
        f.write("window.QNX_DOCTOR_RUNS = ")
        json.dump(entries, f, indent=1, ensure_ascii=False)
        f.write(";\n")
    return entries


def summarize(data):
    print(f"threads: {len(data['threads'])}, wait-for edges: {len(data['waitFor'])}, "
          f"findings: {len(data['findings'])}")
    for f in data["findings"]:
        print(f"  [{f['severity']}] {f['title']}")
    if not data["findings"]:
        print("  no deadlock or priority inversion found")


# ---------------------------------------------------------------- commands

def cmd_build(a):
    srcs = [os.path.join(ROOT, "scanner", "qnx_doctor_scan.c")]
    sd = os.path.join(ROOT, "samples")
    srcs += sorted(os.path.join(sd, f) for f in os.listdir(sd) if f.endswith(".c"))
    for src in srcs:
        out = src[:-2]
        print("qcc", os.path.relpath(src, ROOT), flush=True)
        try:
            subprocess.run(["qcc", "-Vgcc_ntox86_64", "-Wall", "-Wextra", "-O2", src, "-o", out], check=True)
        except FileNotFoundError:
            die("qcc not found: run `source ~/qnx800/qnxsdp-env.sh` first")
        except subprocess.CalledProcessError:
            die(f"qcc failed on {os.path.relpath(src, ROOT)}")


def capture(t, a, name, launch=None):
    sp = sudo_prefix(t)
    t.copy(SCANNER)
    scan = f"{sp}./qnx_doctor_scan -n {shlex.quote(name)} -i {a.interval} -c {a.samples}"
    # the app runs under a small sh so its exit status lands in the log (a crash shows up as 128+signal)
    wrapped = shlex.quote(f"{launch}; echo QNX_DOCTOR_EXIT=$?")
    cmd = (f"nohup sh -c {wrapped} > {shlex.quote(name)}.log 2>&1 & {scan}") if launch else scan
    if a.trace:
        # kernel + interrupt classes off (-F1 -F2) keeps the file small; thread/process/comm events stay on
        secs = a.samples * a.interval / 1000.0 + 1.0
        cmd = (f"rm -f qnx_doctor.kev; {sp}tracelogger -w -s {secs:.1f} -F1 -F2 -f $HOME/qnx_doctor.kev "
               f"> tracelogger.log 2>&1 & TL=$!; sleep 0.5; {cmd}; wait $TL")
    try:
        raw = t.run(cmd)
    finally:                                           # also on Ctrl+C or errors: do not leave the app running
        if launch and not a.keep:
            t.run(f"slay -f {shlex.quote(name)} 2>/dev/null; true", check=False)
    app_log = t.run(f"cat {shlex.quote(name)}.log 2>/dev/null; true", check=False) if launch else ""
    return raw, app_log


EXIT_MARK = re.compile(r"QNX_DOCTOR_EXIT=(\d+)")


def exit_status(app_log):
    """Exit status the wrapper shell wrote to the app's log, or None if the app was still running."""
    found = EXIT_MARK.findall(app_log)       # the marker can follow output that had no newline
    return int(found[-1]) if found else None


def app_lines(app_log):
    """The app's output without the exit marker."""
    out = [EXIT_MARK.sub("", l).rstrip() for l in app_log.rstrip().splitlines()]
    return [l for l in out if l]


def fetch_trace(t, dest):
    r = subprocess.run(t.scp + [f"{t.dest}:qnx_doctor.kev", dest], capture_output=True, text=True)
    if r.returncode != 0:
        log = t.run("tail -3 tracelogger.log 2>/dev/null; true", check=False).strip()
        raise ValueError(f"no trace file on the target ({r.stderr.strip()}); tracelogger said: {log or 'nothing'}")
    tp = find_traceprinter()
    if not tp:
        sys.exit("traceprinter not found (source ~/qnx800/qnxsdp-env.sh or set TRACEPRINTER)")
    r = subprocess.run([tp, "-f", dest], capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"traceprinter failed: {r.stderr.strip()}")
    return r.stdout


def finish(a, name, raw, label, t=None, app_log=""):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    trace = None
    if a.trace:
        os.makedirs(RUNS, exist_ok=True)
        kev = os.path.join(RUNS, f"{name}-{stamp}.kev")
        try:
            trace = parse_trace(fetch_trace(t, kev))
            subprocess.run(["gzip", "-f", kev], check=False)     # .kev compresses ~10x; analyze takes .kev.gz too
            print(f"kernel trace: {len(trace['events'])} thread events, saved {os.path.relpath(kev)}.gz")
        except (subprocess.CalledProcessError, SystemExit, ValueError) as e:
            print(f"warning: kernel trace unusable ({e}); falling back to the procfs-sampled timeline",
                  file=sys.stderr)
            trace = None
    os.makedirs(RUNS, exist_ok=True)
    with open(os.path.join(RUNS, f"{name}-{stamp}.jsonl"), "w") as f:   # keep raw data even if analysis fails
        f.write(raw)
    meta, samples = parse(raw.splitlines())
    if not samples:
        die(f"the scanner returned no data (raw output saved in runs/{name}-{stamp}.jsonl)")
    seen = [t_ms for t_ms, s in samples if any(v["proc"] == name for v in s.values())]
    if not seen:
        die(f"{name} was not running during the capture: it exited or crashed at once, or the name is wrong.\n"
            f"  The scanner looks for a process named exactly '{name}'. Raw capture: runs/{name}-{stamp}.jsonl")
    if seen[-1] < samples[-1][0]:
        print(f"note: {name} exited about {seen[-1]:.0f} ms into the capture (its last sample); "
              "the analysis uses the samples while it ran", file=sys.stderr)
    data = analyze(meta, samples, app=name, interval=a.interval, run_label=label, trace=trace)
    status = exit_status(app_log)
    if status is not None and seen[-1] < samples[-1][0] and status != 0:
        sig = status - 128 if status > 128 else None
        signame = {6: "SIGABRT", 7: "SIGEMT", 8: "SIGFPE", 9: "SIGKILL", 10: "SIGBUS", 11: "SIGSEGV"}.get(sig, "")
        what = f"was killed by signal {sig}{' (' + signame + ')' if signame else ''}" if sig else f"exited with status {status}"
        data["findings"].insert(0, {
            "severity": "critical" if sig else "warning",
            "title": f"{name} {what} about {seen[-1]:.0f} ms into the capture",
            "detail": "The program stopped while QNX Doctor was watching it, so the rest of the report only covers "
                      "the time before that. Its last output: " + " | ".join(app_lines(app_log))[-300:],
            "fix": "Run it under the debugger or look at the core file (dumper) to find the faulting line."})
    if app_log:
        data["meta"]["appOutput"] = app_lines(app_log)[-30:]
    write_js(data, a.out)
    write_js(data, os.path.join(RUNS, f"{name}-{stamp}.js"))
    write_index()
    summarize(data)
    print(f"report data: {os.path.relpath(a.out)}  (raw capture: runs/{name}-{stamp}.jsonl)")
    if os.path.abspath(a.out) == os.path.join(ROOT, "report", "data.js"):
        print("view it: report/index.html#run=latest  (or pick 'Latest run' in the page's Run menu)")
    return data


def cmd_run(a):
    # APP is a program in samples/ or a path to any QNX x86_64 binary
    binary = a.app if os.sep in a.app else os.path.join(ROOT, "samples", a.app)
    name = os.path.basename(binary)
    if not os.path.isfile(binary):
        die(f"{binary} not found" + ("; run `qnx_doctor.py build` first" if os.sep not in a.app else ""))
    t = Target(a.host, a.port, a.user)
    t.check()
    t.copy(binary)
    launch = " ".join(shlex.quote(x) for x in [f"./{name}"] + a.args)
    raw, app_log = capture(t, a, name, launch)
    shown = "\n".join(app_lines(app_log))
    if shown:
        print("--- app output on target ---\n" + shown + "\n---", flush=True)
    return finish(a, name, raw, " ".join([name] + a.args), t, app_log)


def cmd_scan(a):
    t = Target(a.host, a.port, a.user)
    t.check()
    raw, _ = capture(t, a, a.name)
    return finish(a, a.name, raw, f"{a.name} (scan)", t)        # joined late: not a controlled run, see write_index


LIVE_JS = os.path.join(ROOT, "report", "live.js")


def write_live(name, lines, a, seq, started, done=False):
    """Analyze the newest --window seconds of the stream and write report/live.js for the page to poll."""
    meta, samples = parse(lines)
    keep = max(2, int(a.window * 1000 / a.interval))
    samples = samples[-keep:]
    if not any(v["proc"] == name for _, s in samples for v in s.values()):
        return False                                   # the app has not shown up in a sample yet
    t0 = samples[0][0]
    samples = [(t - t0, s) for t, s in samples]        # the window starts at 0 ms
    try:
        data = analyze(meta, samples, app=name, interval=a.interval, run_label=f"{name} (live)")
    except SystemExit:
        return False
    data["meta"]["live"] = {"seq": seq, "updated": time.strftime("%H:%M:%S"), "elapsedS": round(time.time() - started, 1),
                            "windowS": a.window, "done": done}
    tmp = LIVE_JS + ".tmp"
    write_js(data, tmp)
    os.replace(tmp, LIVE_JS)                           # the page never reads a half-written file
    return True


def cmd_live(a):
    """Start APP on the target and keep report/live.js updated from a streaming scan until Ctrl+C or --seconds."""
    binary = a.app if os.sep in a.app else os.path.join(ROOT, "samples", a.app)
    name = os.path.basename(binary)
    if not os.path.isfile(binary):
        die(f"{binary} not found" + ("; run `qnx_doctor.py build` first" if os.sep not in a.app else ""))
    t = Target(a.host, a.port, a.user)
    t.check()
    sp = sudo_prefix(t)
    t.copy(binary, SCANNER)
    launch = " ".join(shlex.quote(x) for x in [f"./{name}"] + a.args)
    wrapped = shlex.quote(f"{launch}; echo QNX_DOCTOR_EXIT=$?")
    t.run(f"nohup sh -c {wrapped} > {shlex.quote(name)}.log 2>&1 < /dev/null &")
    count = int(a.seconds * 1000 / a.interval) if a.seconds else 10 ** 8
    scan = f"{sp}./qnx_doctor_scan -n {shlex.quote(name)} -i {a.interval} -c {count}"
    proc = subprocess.Popen(t.ssh + [t.dest, scan], stdout=subprocess.PIPE, text=True, bufsize=1)
    print(f"live: {name} is running on the target. Open report/index.html#run=live  (Ctrl+C to stop)", flush=True)
    lines, seq, started, last = [], 0, time.time(), 0.0
    try:
        for line in proc.stdout:
            lines.append(line)
            now = time.time()
            if line.startswith('{"type":"sample"') and now - last >= a.refresh:
                last = now
                if write_live(name, lines, a, seq + 1, started):
                    seq += 1
                    print(f"\rlive update {seq} ({now - started:.0f} s)", end="", flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        proc.terminate()
        t.run(f"slay -f {shlex.quote(name)} 2>/dev/null; true", check=False)
    print()
    write_live(name, lines, a, seq + 1, started, done=True)
    app_log = t.run(f"cat {shlex.quote(name)}.log 2>/dev/null; true", check=False)
    return finish(a, name, "".join(lines), " ".join([name] + a.args) + " (live)", t, app_log)   # saved like any run


def cmd_analyze(a):
    if not os.path.isfile(a.raw):
        die(f"{a.raw} not found")
    with open(a.raw) as f:
        raw = f.read()
    meta, samples = parse(raw.splitlines())
    trace = None
    if a.kev:
        tp, kev = find_traceprinter(), a.kev
        if not tp:
            die("traceprinter not found (source ~/qnx800/qnxsdp-env.sh or set TRACEPRINTER)")
        if not os.path.isfile(kev):
            die(f"{kev} not found")
        if kev.endswith(".gz"):
            import gzip
            os.makedirs(WORK, exist_ok=True)
            kev = os.path.join(WORK, os.path.basename(kev)[:-3])
            with open(kev, "wb") as f:
                f.write(gzip.open(a.kev).read())
        trace = parse_trace(subprocess.run([tp, "-f", kev], capture_output=True, text=True, check=True).stdout)
    data = analyze(meta, samples, app=a.app, interval=meta.get("interval_ms"), run_label=a.label or a.app, trace=trace)
    write_js(data, a.out)
    summarize(data)
    return data


# ---------------------------------------------------------------- CI mode: exit codes and --json

EXIT_CLEAN, EXIT_ERROR, EXIT_FOUND = 0, 1, 2      # 1 is also what die() and uncaught errors give
SEVERITY_RANK = {"warning": 1, "serious": 2, "critical": 3}


def ci_result(data, fail_on):
    """Exit code and a JSON summary: EXIT_FOUND when a finding is at or above fail_on ("never" turns that off).
    The default, serious, catches deadlocks (critical) and priority inversions (serious) but not warnings."""
    counts = {k: 0 for k in SEVERITY_RANK}
    for f in data["findings"]:
        counts[f["severity"]] += 1
    limit = SEVERITY_RANK.get(fail_on, 99)
    failing = [f for f in data["findings"] if SEVERITY_RANK[f["severity"]] >= limit]
    m = data["meta"]
    return {"exitCode": EXIT_FOUND if failing else EXIT_CLEAN, "failOn": fail_on, "failing": len(failing),
            "app": m.get("app"), "target": m.get("target"), "method": m.get("method"), "durationMs": m.get("durationMs"),
            "counts": counts, "findings": data["findings"]}


class Parser(argparse.ArgumentParser):
    def error(self, message):                      # argparse exits 2 on usage errors; 2 means "found bugs" here
        self.print_usage(sys.stderr)
        die(f"{self.prog}: {message}", EXIT_ERROR)


def add_common(p, suppress=False):
    """Options accepted both before and after the subcommand."""
    d = (lambda v: argparse.SUPPRESS) if suppress else (lambda v: v)
    p.add_argument("--host", default=d("localhost"), help="target host (default localhost)")
    p.add_argument("--port", type=int, default=d(2222), help="target ssh port (default 2222, the QEMU forward)")
    p.add_argument("--user", default=d("qnxuser"), help="target user (default qnxuser)")
    p.add_argument("--interval", type=int, default=d(50), help="ms between procfs samples (default 50)")
    p.add_argument("--samples", type=int, default=d(60), help="number of procfs samples (default 60)")
    p.add_argument("--out", default=d(os.path.join(ROOT, "report", "data.js")),
                   help="report data file to write (default report/data.js)")
    p.add_argument("--trace", action="store_true", default=d(False),
                   help="also record a kernel trace with tracelogger for an exact timeline")
    p.add_argument("--fail-on", choices=["critical", "serious", "warning", "never"], default=d("serious"),
                   help="exit 2 when a finding is at or above this severity (default serious: deadlocks and "
                        "priority inversions); exit 0 when clean, 1 on tool errors")
    p.add_argument("--json", action="store_true", default=d(False),
                   help="print the findings as JSON on stdout (the usual output goes to stderr)")


def main(argv=None):
    p = Parser(prog="qnx_doctor.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
               epilog="exit status: 0 clean, 2 a finding at or above --fail-on, 1 tool error (130 on Ctrl+C)")
    add_common(p)
    sub = p.add_subparsers(dest="cmd", required=True, metavar="COMMAND")
    sp = sub.add_parser("build", help="cross-compile the scanner and samples with qcc")
    sp.set_defaults(fn=cmd_build)
    sp = sub.add_parser("index", help="rebuild runs/index.js (the report's list of runs)")
    sp.set_defaults(fn=lambda a: print(f"runs/index.js: {len(write_index())} runs"))
    r = sub.add_parser("run", help="deploy a sample to the target, run it, capture, analyze")
    add_common(r, suppress=True)
    r.add_argument("--keep", action="store_true", help="leave the app running afterwards")
    r.add_argument("app", help="program in samples/ (built with `build`), or a path to any QNX binary")
    r.add_argument("args", nargs=argparse.REMAINDER, help="arguments for the program")
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("scan", help="capture an app that is already running on the target")
    add_common(s, suppress=True)
    s.add_argument("name", help="exact process name on the target")
    s.set_defaults(fn=cmd_scan)
    lv = sub.add_parser("live", help="run APP on the target and update the report while it runs")
    add_common(lv, suppress=True)
    lv.add_argument("--seconds", type=float, default=0, help="stop after this many seconds (default: until Ctrl+C)")
    lv.add_argument("--refresh", type=float, default=1.0, help="seconds between report updates (default 1)")
    lv.add_argument("--window", type=float, default=10.0, help="seconds of history shown (default 10)")
    lv.add_argument("app", help="program in samples/ (built with `build`), or a path to any QNX binary")
    lv.add_argument("args", nargs=argparse.REMAINDER, help="arguments for the program")
    lv.set_defaults(fn=cmd_live)
    z = sub.add_parser("analyze", help="re-analyze a saved capture (runs/*.jsonl) offline")
    add_common(z, suppress=True)
    z.add_argument("raw", help="saved scanner capture (.jsonl)")
    z.add_argument("--app", help="exact process name to keep")
    z.add_argument("--kev", help="tracelogger .kev or .kev.gz captured alongside RAW")
    z.add_argument("--label", help="app label shown in the report (default: --app)")
    z.set_defaults(fn=cmd_analyze)
    a = p.parse_args(argv)
    if a.interval <= 0 or a.samples <= 0:
        p.error("--interval and --samples must be positive")
    real_stdout = sys.stdout
    if a.json:
        sys.stdout = sys.stderr                    # keep stdout for the JSON only
    try:
        data = a.fn(a)
    except KeyboardInterrupt:
        die("interrupted", 130)
    finally:
        sys.stdout = real_stdout
    if not isinstance(data, dict) or "findings" not in data:      # build, index
        return
    res = ci_result(data, a.fail_on)
    if a.json:
        print(json.dumps(res, indent=1, ensure_ascii=False))
    elif res["failing"]:
        sys.stdout.flush()
        print(f"exit status 2: {res['failing']} finding(s) at or above --fail-on {a.fail_on}", file=sys.stderr)
    sys.exit(res["exitCode"])


if __name__ == "__main__":
    main()
