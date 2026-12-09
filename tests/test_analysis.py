"""Tests for QNX Doctor's host-side analysis. No QNX target needed.

Run from the repository root:  python3 -m unittest discover -s tests -v

The "saved run" tests use real captures from the QEMU target in runs/. The kernel-trace test also needs the SDP's
traceprinter (found the same way the tool finds it) and is skipped without it.
"""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "host"))
import qnx_doctor as q  # noqa: E402

RUNS = os.path.join(ROOT, "runs")
DATA = os.path.join(ROOT, "tests", "data")


def thread(pid, tid, state, prio=10, real=None, wait=None, name="", proc="app", blocked_ns=0):
    t = {"type": "thread", "pid": pid, "tid": tid, "proc": proc, "name": name or f"t{tid}", "prio": prio,
         "real_prio": real if real is not None else prio, "state_name": state, "blocked_ns": blocked_ns}
    if wait:
        t["wait"] = wait
    return t


def sample(*threads):
    return {(t["pid"], t["tid"]): t for t in threads}


def load_run(name):
    with open(os.path.join(RUNS, name)) as f:
        return q.parse(f.read().splitlines())


class WaitForEdges(unittest.TestCase):
    def test_send_to_busy_server_is_an_edge(self):
        s = sample(thread(10, 1, "SEND", wait={"kind": "send", "nd": 0, "pid": 20, "chid": 1}),
                   thread(20, 1, "REPLY", wait={"kind": "reply", "nd": 0, "pid": 30, "chid": 1}))
        self.assertIn(("p10t1", "p20t1", "SEND"), q.edges_for(s))

    def test_send_while_server_receives_on_that_channel_is_not_an_edge(self):
        s = sample(thread(10, 1, "SEND", wait={"kind": "send", "nd": 0, "pid": 20, "chid": 1}),
                   thread(20, 1, "RECEIVE", wait={"kind": "receive", "chid": 1}))
        self.assertEqual(q.edges_for(s), [])

    def test_waits_on_procnto_and_remote_nodes_are_skipped(self):
        s = sample(thread(10, 1, "REPLY", wait={"kind": "reply", "nd": 0, "pid": 1, "chid": 1}),
                   thread(11, 1, "REPLY", wait={"kind": "reply", "nd": 3, "pid": 20, "chid": 1}),
                   thread(20, 1, "RUNNING"))
        self.assertEqual(q.edges_for(s), [])

    def test_mutex_edge_goes_to_resolved_owner(self):
        s = sample(thread(10, 3, "MUTEX", prio=30, wait={"kind": "mutex", "owner_pid": 10, "owner_tid": 2}),
                   thread(10, 2, "READY"))
        self.assertEqual(q.edges_for(s), [("p10t3", "p10t2", "MUTEX")])

    def test_mutex_without_owner_has_no_edge(self):
        s = sample(thread(10, 3, "MUTEX", wait={"kind": "mutex", "addr": "0x10"}), thread(10, 2, "READY"))
        self.assertEqual(q.edges_for(s), [])


class CycleSearch(unittest.TestCase):
    def test_three_cycle_is_a_deadlock(self):
        e = [("a", "b", "REPLY"), ("b", "c", "REPLY"), ("c", "a", "SEND")]
        self.assertEqual(q.deadlocks({"a", "b", "c"}, e), [{"a", "b", "c"}])

    def test_cycle_with_a_way_out_is_not_a_deadlock(self):
        # a and b wait on each other, but a may also be served by d, which is not waiting
        e = [("a", "b", "SEND"), ("b", "a", "SEND"), ("a", "d", "SEND")]
        self.assertEqual(q.deadlocks({"a", "b", "d"}, e), [])

    def test_self_wait_is_a_deadlock(self):
        self.assertEqual(q.deadlocks({"a"}, [("a", "a", "MUTEX")]), [{"a"}])

    def test_chain_is_not_a_deadlock(self):
        self.assertEqual(q.deadlocks({"a", "b", "c"}, [("a", "b", "JOIN"), ("b", "c", "MUTEX")]), [])

    def test_two_separate_deadlocks(self):
        e = [("a", "b", "MUTEX"), ("b", "a", "MUTEX"), ("x", "y", "REPLY"), ("y", "x", "SEND"), ("w", "a", "JOIN")]
        found = sorted(sorted(k) for k in q.deadlocks({"a", "b", "x", "y", "w"}, e))
        self.assertEqual(found, [["a", "b"], ["x", "y"]])

    def test_cycle_order_walks_the_loop(self):
        e = [("a", "b", "REPLY"), ("b", "c", "REPLY"), ("c", "a", "SEND")]
        order = q.cycle_order({"a", "b", "c"}, e)
        self.assertEqual(len(order), 3)
        for x, y in zip(order, order[1:] + order[:1]):
            self.assertIn((x, y), {(a, b) for a, b, _ in e})


class Inversion(unittest.TestCase):
    def _run(self, owner_prio):
        samples = [(0.0, sample(
            thread(10, 3, "MUTEX", prio=30, name="H", wait={"kind": "mutex", "owner_pid": 10, "owner_tid": 2},
                   blocked_ns=40_000_000),
            thread(10, 2, "READY", prio=owner_prio, real=10, name="L"),
            thread(10, 4, "RUNNING", prio=20, name="M")))]
        return q.analyze({"interval_ms": 50}, samples, app="app")

    def test_unboosted_owner_is_an_inversion(self):
        d = self._run(owner_prio=10)
        self.assertEqual([f["severity"] for f in d["findings"]], ["serious"])
        self.assertIn("M (prio 20)", d["findings"][0]["detail"])

    def test_boosted_owner_is_not_an_inversion(self):
        self.assertEqual(self._run(owner_prio=30)["findings"], [])


class TraceParsing(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(DATA, "trace_snippet.txt")) as f:
            self.tr = q.parse_trace(f.read())

    def test_header_names_and_sorting(self):
        self.assertEqual(self.tr["cps"], 1_000_000)
        self.assertEqual(self.tr["pnames"], {500: "demo"})
        self.assertEqual(self.tr["tnames"], {(500, 2): "L_logger"})
        times = [e[0] for e in self.tr["events"]]
        self.assertEqual(times, sorted(times))          # CPU buffers interleave; events must be time-sorted

    def test_timeline_segments_with_priority(self):
        segs = q.trace_timeline(self.tr, {(500, 2), (500, 3)}, 1_000_000, 100.0)
        self.assertEqual(segs[(500, 2)], [[0.0, 50.0, "run", 10], [50.0, 66.656, "ready", 30],
                                          [66.656, 75.576, "run", 30]])          # ends at THDEAD
        self.assertEqual(segs[(500, 3)], [[1.0, 76.576, "mutex", 30], [76.576, 100.0, "run", 30]])
        self.assertNotIn((900, 1), segs)                 # other processes are ignored


class SavedRuns(unittest.TestCase):
    """Real captures from QNX 8.0 in QEMU (procfs samples only, no trace needed)."""

    def analyze(self, name, app):
        meta, samples = load_run(name)
        return q.analyze(meta, samples, app=app)

    def test_deadlock_demo(self):
        d = self.analyze("deadlock_demo-20261209-025959.jsonl", "deadlock_demo")
        crit = [f for f in d["findings"] if f["severity"] == "critical"]
        self.assertEqual(len(crit), 1)
        self.assertEqual(crit[0]["title"], "Deadlock: A_client → B_server → C_server → A_client")
        self.assertIn("C_server's MsgSend to A_client is never received", crit[0]["fix"])
        names = {t["id"]: t["name"] for t in d["threads"]}
        cyc = {(names[e["from"]], names[e["to"]], e["kind"]) for e in d["waitFor"] if e["cycle"]}
        self.assertEqual(cyc, {("A_client", "B_server", "REPLY"), ("B_server", "C_server", "REPLY"),
                               ("C_server", "A_client", "SEND")})
        parent = [t for t in d["threads"] if t["name"] == "deadlock_demo.1"]
        self.assertEqual(parent[0].get("waitsOn"), "procnto")   # parent in waitpid(): not part of the bug

    def test_deadlock_demo_fixed_is_clean(self):
        d = self.analyze("deadlock_demo_fixed-20261209-030005.jsonl", "deadlock_demo_fixed")
        self.assertEqual(d["findings"], [])
        self.assertFalse(any(e["cycle"] for e in d["waitFor"]))

    def test_inversion_demo(self):
        d = self.analyze("inversion_demo-20261209-030012.jsonl", "inversion_demo")
        self.assertEqual([f["severity"] for f in d["findings"]], ["serious"])
        self.assertIn("H_control (prio 30)", d["findings"][0]["title"])
        self.assertIn("L_logger (prio 10)", d["findings"][0]["title"])
        self.assertIn("M_hog (prio 20)", d["findings"][0]["detail"])

    def test_inversion_demo_fixed_is_clean(self):
        d = self.analyze("inversion_demo_fixed-20261209-030018.jsonl", "inversion_demo_fixed")
        self.assertEqual(d["findings"], [])

    def test_mutex_deadlock_demo(self):
        d = self.analyze("mutex_deadlock_demo-20261209-024856.jsonl", "mutex_deadlock_demo")
        self.assertEqual(d["findings"][0]["severity"], "critical")
        self.assertIn(d["findings"][0]["title"], ("Deadlock: T1_transfer → T2_report → T1_transfer",
                                                  "Deadlock: T2_report → T1_transfer → T2_report"))
        self.assertIn("one global order", d["findings"][0]["fix"])

    def test_mutex_deadlock_demo_fixed_is_clean(self):
        d = self.analyze("mutex_deadlock_demo_fixed-20261209-024901.jsonl", "mutex_deadlock_demo_fixed")
        self.assertEqual(d["findings"], [])

    def test_timeline_states_are_known(self):
        d = self.analyze("deadlock_demo-20261209-025959.jsonl", "deadlock_demo")
        for segs in d["timeline"].values():
            for a, b, st in segs:
                self.assertIn(st, ("run", "ready", "send", "reply", "mutex", "idle"))
                self.assertLess(a, b)


class SnapshotRules(unittest.TestCase):
    def _cycle(self):
        return sample(thread(10, 1, "REPLY", wait={"kind": "reply", "nd": 0, "pid": 20, "chid": 1}),
                      thread(20, 1, "SEND", wait={"kind": "send", "nd": 0, "pid": 10, "chid": 1}))

    def _free(self):
        return sample(thread(10, 1, "RUNNING"), thread(20, 1, "RECEIVE", wait={"kind": "receive", "chid": 1}))

    def test_cycle_in_one_sample_only_is_not_reported(self):
        # a torn snapshot: the next sample shows both threads free again
        d = q.analyze({"interval_ms": 50}, [(0.0, self._free()), (50.0, self._cycle()), (100.0, self._free())], app="app")
        self.assertEqual(d["findings"], [])

    def test_cycle_in_two_samples_is_reported(self):
        d = q.analyze({"interval_ms": 50}, [(0.0, self._free()), (50.0, self._cycle()), (100.0, self._cycle())], app="app")
        self.assertEqual([f["severity"] for f in d["findings"]], ["critical"])

    def test_reply_to_idle_server_is_a_no_reply_warning(self):
        s = sample(thread(10, 1, "REPLY", name="client", blocked_ns=2_000_000_000,
                          wait={"kind": "reply", "nd": 0, "pid": 20, "chid": 1}),
                   thread(20, 1, "RECEIVE", name="server", wait={"kind": "receive", "chid": 1}))
        d = q.analyze({"interval_ms": 50}, [(0.0, s)], app="app")
        self.assertEqual(len(d["findings"]), 1)
        self.assertTrue(d["findings"][0]["title"].startswith("No reply: client waits for server (pid 20)"))

    def test_short_reply_wait_is_not_a_warning(self):
        s = sample(thread(10, 1, "REPLY", blocked_ns=5_000_000, wait={"kind": "reply", "nd": 0, "pid": 20, "chid": 1}),
                   thread(20, 1, "RECEIVE", wait={"kind": "receive", "chid": 1}))
        self.assertEqual(q.analyze({"interval_ms": 50}, [(0.0, s)], app="app")["findings"], [])

    def test_saved_noreply_runs(self):
        d = q.analyze(*load_run("noreply_demo-20261209-030854.jsonl"), app="noreply_demo")
        self.assertEqual([f["severity"] for f in d["findings"]], ["warning"])
        self.assertIn("client", d["findings"][0]["title"])
        d = q.analyze(*load_run("noreply_demo_fixed-20261209-030901.jsonl"), app="noreply_demo_fixed")
        self.assertEqual(d["findings"], [])


class RunIndex(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(RUNS, "index.js")) as f:
            txt = f.read()
        self.idx = {e["file"]: e for e in json.loads(txt[txt.index("=") + 1:].strip().rstrip(";"))}

    def test_headline_marks_open_waits(self):
        d = {"meta": {"durationMs": 100}, "findings": [], "threads": [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}],
             "timeline": {"a": [[0, 40, "mutex"], [40, 100, "run"]], "b": [[10, 30, "reply"]]}}
        lb = q.headline(d)["longestBlock"]
        self.assertEqual((lb["thread"], lb["ms"], lb["blockedAtStart"], lb["stillBlockedAtEnd"]), ("A", 40, True, False))

    def test_saved_index_fields(self):
        scan = self.idx["inversion_demo-20261209-031259.js"]
        self.assertTrue(scan["scan"])
        run = self.idx["inversion_demo-20261209-030622.js"]
        self.assertEqual((run["demo"], run["args"], run["fixed"], run["scan"]), ("inversion_demo", "1500", False, False))
        self.assertEqual(self.idx["inversion_demo_fixed-20261209-030626.js"]["args"], "1500")
        self.assertEqual(run["when"], "2026-12-09 03:06")

    def test_index_lists_every_saved_run(self):
        saved = {f for f in os.listdir(RUNS) if f.endswith(".js") and f != "index.js"}
        self.assertEqual(saved, set(self.idx))


@unittest.skipUnless(q.find_traceprinter(), "traceprinter (QNX SDP) not available")
class SavedTrace(unittest.TestCase):
    def test_inversion_trace_matches_the_apps_own_measurement(self):
        import gzip
        import subprocess
        os.makedirs(q.WORK, exist_ok=True)
        kev = os.path.join(q.WORK, "test-inversion.kev")
        with open(kev, "wb") as f:
            f.write(gzip.open(os.path.join(RUNS, "inversion_demo-20261209-030012.kev.gz")).read())
        tr = q.parse_trace(subprocess.run([q.find_traceprinter(), "-f", kev], capture_output=True,
                                          text=True, check=True).stdout)
        meta, samples = load_run("inversion_demo-20261209-030012.jsonl")
        d = q.analyze(meta, samples, app="inversion_demo", trace=tr)
        h = [t for t in d["threads"] if t["name"] == "H_control"][0]
        mutex = [s for s in d["timeline"][h["id"]] if s[2] == "mutex" and s[1] - s[0] > 100]
        self.assertEqual(len(mutex), 1)
        # the app printed "high-priority thread waited 1753.2 ms for the mutex" in this run
        self.assertAlmostEqual(mutex[0][1] - mutex[0][0], 1753.2, delta=1.0)
        self.assertIn("waited 1753 ms", d["findings"][0]["title"])

    def test_wait_that_began_before_a_scan_uses_procfs_start(self):
        # scan --trace joined a running inversion_demo 4000; the app measured H's wait as 4251.3 ms
        import gzip
        import subprocess
        os.makedirs(q.WORK, exist_ok=True)
        kev = os.path.join(q.WORK, "test-scan.kev")
        with open(kev, "wb") as f:
            f.write(gzip.open(os.path.join(RUNS, "inversion_demo-20261209-031259.kev.gz")).read())
        tr = q.parse_trace(subprocess.run([q.find_traceprinter(), "-f", kev], capture_output=True,
                                          text=True, check=True).stdout)
        meta, samples = load_run("inversion_demo-20261209-031259.jsonl")
        d = q.analyze(meta, samples, app="inversion_demo", trace=tr)
        title = d["findings"][0]["title"]
        self.assertIn("waited ≥", title)
        waited = float(title.split("≥")[1].split(" ms")[0])
        self.assertGreater(waited, 3653)          # procfs alone already said 3653 ms
        self.assertLessEqual(waited, 4251.3)      # never more than the app measured


if __name__ == "__main__":
    unittest.main()


class LiveWindow(unittest.TestCase):
    """qnx_doctor.py live: the newest --window seconds of a real saved capture, rebased to start at 0 ms."""

    def test_live_file_from_a_saved_capture(self):
        import glob
        import tempfile
        from types import SimpleNamespace
        raw = sorted(glob.glob(os.path.join(RUNS, "deadlock_demo-*.jsonl")))[-1]
        with open(raw) as f:
            lines = f.readlines()
        a = SimpleNamespace(window=1.0, interval=50)
        out = os.path.join(tempfile.mkdtemp(), "live.js")
        old, q.LIVE_JS = q.LIVE_JS, out
        try:
            self.assertTrue(q.write_live("deadlock_demo", lines, a, 7, 0.0, done=True))
        finally:
            q.LIVE_JS = old
        with open(out) as f:
            txt = f.read()
        data = json.loads(txt[txt.index("=") + 1:].strip().rstrip(";"))
        self.assertEqual(data["meta"]["live"]["seq"], 7)
        self.assertTrue(data["meta"]["live"]["done"])
        self.assertLessEqual(data["meta"]["durationMs"], 1000 + 50 + 1)     # 1 s window (+ one interval)
        self.assertTrue(all(s[0] >= 0 for segs in data["timeline"].values() for s in segs))
        self.assertTrue(any(f["title"].startswith("Deadlock") for f in data["findings"]))

    def test_nothing_written_before_the_app_appears(self):
        from types import SimpleNamespace
        a = SimpleNamespace(window=1.0, interval=50)
        lines = ['{"type":"meta","interval_ms":50}', '{"type":"sample","seq":0,"t_ms":0.0,"cycles":1}',
                 json.dumps(thread(1, 1, "RECEIVE", proc="other"))]
        self.assertFalse(q.write_live("deadlock_demo", lines, a, 1, 0.0))
