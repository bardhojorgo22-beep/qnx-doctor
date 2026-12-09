"""Static-hosting checks: the report served by `python3 -m http.server` under a subpath (/qnx-doctor/), as on
GitHub Pages, driven in a headless browser over DevTools (scripts/site_check.py). No QNX target needed.
Skipped without a Chromium-family browser and Node 22+.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import report_media as rm  # noqa: E402
import site_check as sc  # noqa: E402

READY = bool(rm.find_browser() and sc.find_node())


@unittest.skipUnless(READY, "needs a headless Chromium/Edge and Node 22+")
class SubpathHosting(unittest.TestCase):

    def test_static_files_for_pages(self):
        self.assertTrue(os.path.isfile(os.path.join(ROOT, ".nojekyll")))
        with open(os.path.join(ROOT, "report", "index.html")) as f:
            html = f.read()
        self.assertNotRegex(html, r'(src|href)="/', "absolute URLs break under a subpath")

    def test_report_under_a_subpath(self):
        srv, base = sc.serve_subpath()
        try:
            out = sc.check(base)                           # the repo root: must redirect to the report
        finally:
            srv.terminate()
        failed = [c for c in out.get("checks", []) if not c["ok"]]
        self.assertTrue(out.get("ok"), failed or out)
        self.assertTrue(out["location"].startswith(base + "report/index.html"), out["location"])

    def test_checker_notices_missing_files(self):
        # a copy of report/ without runs/: the run list fails to load, and the checker must say so
        parent = tempfile.mkdtemp()
        shutil.copytree(os.path.join(ROOT, "report"), os.path.join(parent, "qnx-doctor", "report"))
        port = sc.free_port()
        srv = subprocess.Popen([sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"], cwd=parent,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            import time
            time.sleep(0.5)
            out = sc.check(f"http://localhost:{port}/qnx-doctor/report/")
        finally:
            srv.terminate()
            shutil.rmtree(parent, ignore_errors=True)
        self.assertFalse(out.get("ok"))
        errors = [c for c in out["checks"] if c["name"].startswith("no console errors")][0]
        self.assertIn("404", errors["detail"])
        self.assertIn("runs/index.js", errors["detail"])


if __name__ == "__main__":
    unittest.main()
