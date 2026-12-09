"""Tests for the report page (report/index.html). No QNX target needed.

Run from the repository root:  python3 -m unittest discover -s tests -v

The browser tests load the page in a headless Chromium-family browser (Chrome/Chromium on Linux, or Microsoft
Edge on Windows when run from WSL; see scripts/report_media.py) and read the rendered DOM. They are skipped
when no such browser is found. The known-fix test needs no browser.
"""
import json
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import report_media as rm  # noqa: E402

BROWSER = rm.find_browser()


def edges_in(dom):
    """{(from, to): (on, red)} of the replay's wait-for edges in a dumped DOM."""
    out = {}
    for m in re.finditer(r'<g class="redge" data-from="([^"]+)" data-to="([^"]+)" data-cycle="\d"([^>]*)>', dom):
        on = re.search(r'data-on="(\d)"', m.group(3))
        red = re.search(r'data-red="(\d)"', m.group(3))
        out[(m.group(1), m.group(2))] = (on and on.group(1) == "1", red and red.group(1) == "1")
    return out


def text_of(dom, id_):
    m = re.search(r'id="%s"[^>]*>([^<]*)<' % id_, dom)
    return m.group(1) if m else None


class KnownFixes(unittest.TestCase):
    """report/fixes.js must quote the real samples: '-' lines from the buggy file, '+' lines from the fixed one."""

    def test_diff_lines_are_in_the_samples(self):
        fixes = rm.load_js(os.path.join(ROOT, "report", "fixes.js"))
        self.assertIn("deadlock_demo", fixes)
        for demo, fx in fixes.items():
            with open(os.path.join(ROOT, "samples", demo + ".c")) as f:
                buggy = [l.strip() for l in f]
            with open(os.path.join(ROOT, "samples", demo + "_fixed.c")) as f:
                fixed = [l.strip() for l in f]
            for line in fx["diff"]:
                body = line[1:].strip()
                if line.startswith("-"):
                    self.assertIn(body, buggy, f"{demo}: removed line not in the buggy sample: {line}")
                    self.assertNotIn(body, fixed, f"{demo}: removed line still in the fixed sample: {line}")
                elif line.startswith("+"):
                    self.assertIn(body, fixed, f"{demo}: added line not in the fixed sample: {line}")
                elif line.startswith(" "):
                    self.assertIn(body, buggy, f"{demo}: context line not in the buggy sample: {line}")


@unittest.skipUnless(BROWSER, "no headless Chromium/Edge found")
class ReportInBrowser(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.demo_run = rm.default_run()
        cls.data = rm.load_js(os.path.join(ROOT, "runs", cls.demo_run["file"]))

    def test_opens_on_the_buggy_deadlock_run_with_a_red_verdict(self):
        dom = rm.dump_dom(BROWSER)
        self.assertIn(f'data-run="{self.demo_run["file"]}"', dom)
        self.assertIn("DEADLOCK", text_of(dom, "vTitle"))
        self.assertIn('class="verdict"', dom)                      # red (critical) style, not .ok / .serious
        self.assertIn("A_client, B_server and C_server", text_of(dom, "vText"))
        self.assertIn('<pre class="diff">', dom)
        self.assertIn("MsgSendPulse", dom)

    def test_latest_hash_still_shows_report_data_js(self):
        latest = rm.load_js(os.path.join(ROOT, "report", "data.js"))
        dom = rm.dump_dom(BROWSER, "run=latest")
        self.assertIn('data-run="latest"', dom)
        self.assertIn(latest["meta"]["app"], text_of(dom, "meta"))

    def test_replay_edges_follow_the_kernel_trace(self):
        times = rm.edge_times(self.data)
        tc = rm.close_time(self.data)
        self.assertIsNotNone(tc)
        eps = 0.0005                                                # 0.5 us, below the trace's 1 us rounding
        for t, label in [(min(t0 for _, t0, _ in times) - eps, "before any block")] + \
                        [(t0 + eps, "just after an edge starts") for _, t0, _ in times] + \
                        [(t0 - eps, "just before an edge starts") for _, t0, _ in times] + [(tc + eps, "after close")]:
            with self.subTest(t=t, moment=label):
                dom = rm.dump_dom(BROWSER, f"run={self.demo_run['file']}&t={t:.5f}")
                got = edges_in(dom)
                self.assertEqual(len(got), len(self.data["waitFor"]))
                for e, t0, t1 in times:
                    on, red = got[(e["from"], e["to"])]
                    self.assertEqual(on, t0 <= t < t1, f"edge {e['from']}->{e['to']} at {t}")
                    self.assertEqual(red, bool(e["cycle"]) and t >= tc and on, f"edge colour at {t}")
                if t >= tc:
                    self.assertIn("DEADLOCK", text_of(dom, "caption"))

    def test_autoplay_starts(self):
        # #...&play starts the replay. How far it moves is not checked here: with --virtual-time-budget the headless
        # browser runs only about one animation frame. tests/test_hosting.py checks the real speed in real time.
        lo = min(t0 for _, t0, _ in rm.edge_times(self.data))
        start = lo - 0.02
        dom = rm.dump_dom(BROWSER, f"run={self.demo_run['file']}&t={start}&play", budget_ms=3000)
        t = float(re.search(r"t = ([\d.]+) ms", text_of(dom, "tRead")).group(1))
        self.assertGreaterEqual(t, round(start, 3))
        self.assertIn("Pause", dom)

    def test_every_saved_run_renders(self):
        runs = rm.load_js(os.path.join(ROOT, "runs", "index.js"))
        for e in runs:
            with self.subTest(run=e["file"]):
                dom = rm.dump_dom(BROWSER, f"run={e['file']}")
                self.assertTrue(text_of(dom, "vTitle"), "verdict missing")
                self.assertRegex(text_of(dom, "tRead") or "", r"^t = [\d.]+ ms$", "replay not set up")
                data = rm.load_js(os.path.join(ROOT, "runs", e["file"]))
                if not data["findings"]:
                    self.assertIn('class="verdict ok"', dom)


if __name__ == "__main__":
    unittest.main()
