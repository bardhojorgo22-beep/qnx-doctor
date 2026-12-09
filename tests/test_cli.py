"""Exit codes and --json of host/qnx_doctor.py (CI mode), on real saved runs. No QNX target needed.

0 = clean, 2 = a finding at or above --fail-on (default serious), 1 = tool error.
"""
import glob
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "host"))
import qnx_doctor as q  # noqa: E402

RUNS = os.path.join(ROOT, "runs")
OUT = os.path.join(tempfile.mkdtemp(), "data.js")        # never touch report/data.js


def newest(app):
    return sorted(glob.glob(os.path.join(RUNS, f"{app}-2*.jsonl")))[-1]


def doctor(*args):
    r = subprocess.run([sys.executable, os.path.join(ROOT, "host", "qnx_doctor.py"), *args, "--out", OUT],
                       capture_output=True, text=True, timeout=300)
    return r.returncode, r.stdout, r.stderr


def analyze(app, *extra):
    return doctor("analyze", newest(app), "--app", app, *extra)


class ExitCodes(unittest.TestCase):

    def test_deadlock_exits_2(self):
        self.assertEqual(analyze("deadlock_demo")[0], 2)

    def test_fixed_runs_exit_0(self):
        for app in ("deadlock_demo_fixed", "inversion_demo_fixed", "mutex_deadlock_demo_fixed", "noreply_demo_fixed"):
            with self.subTest(app=app):
                code, out, err = analyze(app)
                self.assertEqual(code, 0, out + err)
                self.assertIn("no deadlock or priority inversion found", out)

    def test_priority_inversion_exits_2(self):
        self.assertEqual(analyze("inversion_demo")[0], 2)

    def test_fail_on_threshold(self):
        self.assertEqual(analyze("inversion_demo", "--fail-on", "critical")[0], 0)      # serious < critical
        self.assertEqual(analyze("deadlock_demo", "--fail-on", "never")[0], 0)
        self.assertEqual(analyze("noreply_demo")[0], 0)                                # a warning: below serious
        self.assertEqual(analyze("noreply_demo", "--fail-on", "warning")[0], 2)

    def test_tool_errors_exit_1(self):
        self.assertEqual(doctor("analyze", os.path.join(RUNS, "no-such-run.jsonl"))[0], 1)
        self.assertEqual(doctor("analyze", "--no-such-option")[0], 1)        # argparse alone would exit 2
        self.assertEqual(doctor("analyze", newest("deadlock_demo"), "--fail-on", "sometimes")[0], 1)
        self.assertEqual(doctor("frobnicate")[0], 1)

    def test_json_on_stdout(self):
        code, out, err = analyze("deadlock_demo", "--json")
        self.assertEqual(code, 2)
        res = json.loads(out)                          # stdout is only JSON; the usual text went to stderr
        self.assertEqual(res["exitCode"], 2)
        self.assertEqual(res["counts"]["critical"], 1)
        self.assertTrue(res["findings"][0]["title"].startswith("Deadlock: "))
        self.assertIn("threads: 4", err)
        code, out, _ = analyze("deadlock_demo_fixed", "--json")
        self.assertEqual((code, json.loads(out)["findings"]), (0, []))

    @unittest.skipUnless(q.find_traceprinter(), "SDP traceprinter not found")
    def test_kernel_traced_deadlock_exits_2(self):
        kev = sorted(glob.glob(os.path.join(RUNS, "deadlock_demo-2*.kev.gz")))[-1]     # newest traced run
        raw = kev[:-len(".kev.gz")] + ".jsonl"
        code, out, err = doctor("analyze", raw, "--app", "deadlock_demo", "--kev", kev, "--json")
        self.assertEqual(code, 2, err[-500:])
        self.assertIn("Kernel trace: C_server was the last to block", json.loads(out)["findings"][0]["detail"])


if __name__ == "__main__":
    unittest.main()
