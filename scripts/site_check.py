#!/usr/bin/env python3
"""Check the report as a hosted site, in a real headless browser driven over the DevTools protocol.

  python3 scripts/site_check.py --serve          serve this repo with `python3 -m http.server` under the subpath
                                                 /qnx-doctor/ (from a temporary parent folder) and check
                                                 http://localhost:PORT/qnx-doctor/report/
  python3 scripts/site_check.py URL              check a live site, e.g. the GitHub Pages URL

Checks (scripts/site_check.mjs): the page opens on the buggy deadlock run, the Run menu lists and loads saved runs,
dragging the replay slider with the mouse moves time and changes the graph, Play animates, and there are no console
errors, exceptions or failed requests. Needs a Chromium-family browser (scripts/report_media.py finds it; from WSL the
Windows Edge) and Node 22+ (`node`, or the Windows node.exe from WSL). Exit 0 when all checks pass.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import report_media as rm  # noqa: E402

WIN_NODE = "/mnt/c/Program Files/nodejs/node.exe"


def find_node():
    for c in (os.environ.get("NODE"), shutil.which("node"), WIN_NODE):
        if c and os.path.exists(c):
            r = subprocess.run([c, "-e", "process.exit(+process.versions.node.split('.')[0] >= 22 ? 0 : 1)"],
                               capture_output=True)
            if r.returncode == 0:
                return c
    return None


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def node_path(node, path):
    """Path to give node: a Windows path for the Windows node.exe."""
    return rm._winpath(path) if node.lower().endswith(".exe") else path


def check(url, browser=None, node=None):
    browser, node = browser or rm.find_browser(), node or find_node()
    if not browser or not node:
        return {"ok": False, "skipped": True, "reason": f"browser={browser} node={node}"}
    port = free_port()
    profile, local = rm.new_profile(browser)
    proc = subprocess.Popen(rm.browser_args(browser, profile) + [f"--remote-debugging-port={port}", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=not rm._is_win(browser))
    try:
        # the DevTools port is on the browser's own loopback (Windows when run from WSL): ask node to wait for it
        wait = (f"for(let i=0;i<100;i++){{try{{await fetch('http://localhost:{port}/json/version');process.exit(0)}}"
                f"catch(e){{await new Promise(r=>setTimeout(r,200))}}}}process.exit(1)")
        if subprocess.run([node, "--input-type=module", "-e", wait], capture_output=True).returncode != 0:
            return {"ok": False, "reason": "the browser's DevTools port did not open"}
        r = subprocess.run([node, node_path(node, os.path.join(HERE, "site_check.mjs")), "--port", str(port),
                            "--url", url], capture_output=True, text=True, timeout=180)
        try:
            out = json.loads(r.stdout)
        except json.JSONDecodeError:
            out = {"ok": False, "reason": "checker output: " + (r.stdout + r.stderr)[-800:]}
        return out
    finally:
        # always: ask the browser to quit, then stop whatever still uses the profile, then delete the profile
        close = (f"const v=await (await fetch('http://localhost:{port}/json/version')).json();"
                 f"const w=new WebSocket(v.webSocketDebuggerUrl);w.onopen=()=>{{w.send(JSON.stringify({{id:1,method:'Browser.close'}}));"
                 f"setTimeout(()=>process.exit(0),500)}};w.onerror=()=>process.exit(1)")
        try:
            subprocess.run([node, "--input-type=module", "-e", close], capture_output=True, timeout=30)
        except subprocess.TimeoutExpired:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            rm.kill_profile_processes(browser, profile)
            proc.kill()
            proc.wait()
        if not rm._is_win(browser):
            try:
                os.killpg(proc.pid, 9)
            except OSError:
                pass
        rm.remove_profile(browser, profile, local)


def serve_subpath():
    """Serve the repo as /qnx-doctor/ from a temporary parent folder. Returns (server process, base URL)."""
    parent = tempfile.mkdtemp(prefix="qnxdoc-www-")
    os.symlink(ROOT, os.path.join(parent, "qnx-doctor"))
    port = free_port()
    srv = subprocess.Popen([sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"], cwd=parent,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    return srv, f"http://localhost:{port}/qnx-doctor/"


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    srv = None
    if sys.argv[1] == "--serve":
        srv, base = serve_subpath()
        url = base + "report/"
        print(f"serving {ROOT} at {base}", file=sys.stderr)
    else:
        url = sys.argv[1]
    try:
        out = check(url)
    finally:
        if srv:
            srv.terminate()
            srv.wait()
    print(json.dumps(out, indent=1))
    sys.exit(0 if out.get("ok") else 1)


if __name__ == "__main__":
    main()
