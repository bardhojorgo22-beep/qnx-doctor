#!/usr/bin/env python3
"""Screenshots and a GIF of the QNX Doctor report, taken with a headless Chromium-family browser.

Python standard library only (PNG decoding and GIF encoding are done here), so it needs no pip installs.
It finds Chrome/Chromium/Edge on Linux, or Microsoft Edge on Windows when run from WSL (set BROWSER to override).

  python3 scripts/report_media.py shots    docs/img/report-verdict.png and the replay at three moments
  python3 scripts/report_media.py gif      docs/img/replay.gif (the deadlock forming, from the kernel trace)
  python3 scripts/report_media.py times    the run shown by default and its replay event times

Everything is rendered from the real saved run the report opens on by default (newest kernel-traced
deadlock_demo run in runs/); nothing is drawn by hand.
"""
import glob
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORT = os.path.join(ROOT, "report", "index.html")
IMG = os.path.join(ROOT, "docs", "img")
WIN_BROWSERS = ["/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
                "/mnt/c/Program Files/Microsoft/Edge/Application/msedge.exe",
                "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe"]


# ---------------------------------------------------------------- browser

def find_browser():
    if os.environ.get("BROWSER"):
        return os.environ["BROWSER"]
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "microsoft-edge"):
        p = shutil.which(name)
        if p:
            return p
    for p in WIN_BROWSERS:
        if os.path.exists(p):
            return p
    return None


def _is_win(browser):
    return browser.lower().endswith(".exe")


def _winpath(p):
    return subprocess.run(["wslpath", "-w", p], capture_output=True, text=True, check=True).stdout.strip()


def page_url(browser, hash_=""):
    if _is_win(browser):            # \\wsl.localhost\Distro\path -> file://wsl.localhost/Distro/path
        url = "file:" + _winpath(REPORT).replace("\\", "/")
    else:
        url = "file://" + REPORT
    return url + ("#" + hash_ if hash_ else "")


# Every launch gets a fresh profile folder of its own and is always headless. A shared profile lets a new launch
# hand its page to a browser that is still running from an earlier launch (Chromium's one-instance-per-profile rule)
# as an extra window. When a launch ends, also on errors and timeouts, any browser process still using the profile is
# stopped and the folder is deleted.
_WIN_TEMP = None
_seq = 0


def _win_temp():
    global _WIN_TEMP
    if _WIN_TEMP is None:
        _WIN_TEMP = subprocess.run(["cmd.exe", "/c", "echo %TEMP%"], capture_output=True, text=True,
                                   cwd="/mnt/c").stdout.strip()
    return _WIN_TEMP


def new_profile(browser):
    """(profile path for the browser, the same folder as a local path). A profile on the Windows side for the
    Windows browser: Edge is slow or fails with one on \\wsl$."""
    global _seq
    _seq += 1
    name = f"qnxdoc-{os.getpid()}-{_seq}-{int(time.time() * 1000) % 10 ** 8}"
    if _is_win(browser):
        tmp = _win_temp()
        local = os.path.join(subprocess.run(["wslpath", "-u", tmp], capture_output=True, text=True).stdout.strip(), name)
        return tmp + "\\" + name, local
    local = os.path.join(tempfile.gettempdir(), name)
    return local, local


def kill_profile_processes(browser, profile):
    """Stop every browser process whose command line names this profile (the whole tree: renderers, GPU, ...)."""
    if _is_win(browser):
        ps = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine.Contains('%s') } | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
              % profile.replace("'", "''"))
        subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], capture_output=True, cwd="/mnt/c", timeout=60)
    else:
        subprocess.run(["pkill", "-KILL", "-f", "--", profile], capture_output=True)


def remove_profile(browser, profile, local):
    """Delete the profile folder. On Windows a browser that still runs keeps files in it open, so a failed delete
    means a process was left: stop it and try again."""
    for attempt in range(8):
        shutil.rmtree(local, ignore_errors=True)
        if not os.path.exists(local):
            return
        if attempt in (2, 5):
            kill_profile_processes(browser, profile)
        time.sleep(0.4)
    print(f"warning: could not delete the browser profile {local}", file=sys.stderr)


def browser_args(browser, profile):
    return [browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--hide-scrollbars", "--disable-extensions", f"--user-data-dir={profile}", "--force-device-scale-factor=1"]


def run_browser_once(browser, extra, timeout=120):
    """One headless run (--dump-dom / --screenshot) with its own profile; always cleaned up."""
    profile, local = new_profile(browser)
    proc = None
    try:
        proc = subprocess.Popen(browser_args(browser, profile) + extra, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, start_new_session=not _is_win(browser))
        out, _ = proc.communicate(timeout=timeout)
        return out
    finally:
        if proc and proc.poll() is None:                  # timeout or interrupted: the browser still runs
            if not _is_win(browser):
                try:
                    os.killpg(proc.pid, 9)
                except OSError:
                    pass
            kill_profile_processes(browser, profile)
            proc.kill()
            proc.wait()
        elif not _is_win(browser):                        # helpers left in the session after a normal exit
            try:
                os.killpg(proc.pid, 9)
            except OSError:
                pass
        remove_profile(browser, profile, local)


def dump_dom(browser, hash_="", budget_ms=2000):
    return run_browser_once(browser, [f"--virtual-time-budget={budget_ms}", "--dump-dom", page_url(browser, hash_)])


def screenshot(browser, hash_, out_png, size=(1100, 900), budget_ms=2000, dark=False):
    out = os.path.abspath(out_png)
    target = _winpath(out) if _is_win(browser) else out
    extra = ["--force-dark-mode", "--blink-settings=preferredColorScheme=0"] if dark else []
    run_browser_once(browser, extra + [f"--window-size={size[0]},{size[1]}", f"--virtual-time-budget={budget_ms}",
                                       f"--screenshot={target}", page_url(browser, hash_)])
    if not os.path.exists(out):
        sys.exit(f"the browser wrote no screenshot to {out}")
    return out


# ---------------------------------------------------------------- data: same rules as report/index.html

def load_js(path):
    with open(path) as f:
        txt = f.read()
    return json.loads(txt[txt.index("=") + 1:].strip().rstrip(";"))


def default_run():
    """The run the report opens on by default: newest kernel-traced buggy deadlock_demo run."""
    best = None
    for e in load_js(os.path.join(ROOT, "runs", "index.js")):
        if e["demo"] != "deadlock_demo" or e["fixed"] or e["scan"]:
            continue
        if (best is None or (e["traced"] and not best["traced"])
                or (e["traced"] == best["traced"] and (e.get("capturedAt") or 0) >= (best.get("capturedAt") or 0))):
            best = e
    return best


KIND_STATE = {"SEND": "send", "REPLY": "reply", "MUTEX": "mutex"}


def edge_times(data):
    """For each wait-for edge, the [start, end] of the waiting thread's longest matching blocked interval."""
    out = []
    for e in data["waitFor"]:
        want, best = KIND_STATE.get(e["kind"]), None
        for s in data["timeline"].get(e["from"], []):
            ok = s[2] == want if want else s[2] not in ("run", "ready")
            if ok and s[1] > s[0] and (best is None or s[1] - s[0] > best[1] - best[0]):
                best = s
        out.append((e, best[0] if best else None, best[1] if best else None))
    return out


def close_time(data):
    cyc = [t0 for e, t0, _ in edge_times(data) if e["cycle"]]
    return max(cyc) if cyc and None not in cyc else None


# ---------------------------------------------------------------- PNG in, GIF out (stdlib only)

def png_read(path):
    """8-bit RGB/RGBA non-interlaced PNG -> (w, h, list of RGB row bytes)."""
    with open(path, "rb") as f:
        b = f.read()
    assert b[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    pos, idat, w = 8, b"", None
    while pos < len(b):
        n, typ = struct.unpack(">I4s", b[pos:pos + 8])
        chunk = b[pos + 8:pos + 8 + n]
        if typ == b"IHDR":
            w, h, depth, ctype, _, _, inter = struct.unpack(">IIBBBBB", chunk)
            assert depth == 8 and ctype in (2, 6) and inter == 0, "unsupported PNG"
            bpp = 4 if ctype == 6 else 3
        elif typ == b"IDAT":
            idat += chunk
        pos += 12 + n
    raw, stride, rows, prev = zlib.decompress(idat), w * bpp, [], bytearray(w * bpp)
    for y in range(h):
        f, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if f == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 255
        elif f == 2:
            line = bytearray((a + c) & 255 for a, c in zip(line, prev))
        elif f == 3:
            for i in range(stride):
                line[i] = (line[i] + ((line[i - bpp] if i >= bpp else 0) + prev[i]) // 2) & 255
        elif f == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                c = prev[i - bpp] if i >= bpp else 0
                bb = prev[i]
                p = a + bb - c
                pa, pb, pc = abs(p - a), abs(p - bb), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else bb if pb <= pc else c)) & 255
        prev = line
        if bpp == 4:
            line = bytearray(v for i, v in enumerate(line) if i % 4 != 3)
        rows.append(bytes(line))
    return w, h, rows


def crop(img, x, y, w, h):
    _, _, rows = img
    return w, h, [r[x * 3:(x + w) * 3] for r in rows[y:y + h]]


def png_write(path, img):
    w, h, rows = img
    raw = b"".join(b"\x00" + r for r in rows)
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _palette(frames):
    """The 256 most used colours across the frames (UI pages use few colours; the rest map to the nearest)."""
    count = {}
    for _, _, rows in frames:
        for r in rows[::2]:
            for i in range(0, len(r), 6):
                c = r[i:i + 3]
                count[c] = count.get(c, 0) + 1
    return [c for c, _ in sorted(count.items(), key=lambda kv: -kv[1])[:256]]


def _lzw(indices, min_size=8):
    clear, eoi = 1 << min_size, (1 << min_size) + 1
    out, bits, nbits = bytearray(), 0, 0
    size, table, nxt = min_size + 1, {}, eoi + 1

    def emit(code):
        nonlocal bits, nbits
        bits |= code << nbits
        nbits += size
        while nbits >= 8:
            out.append(bits & 255)
            bits >>= 8
            nbits -= 8
    emit(clear)
    cur = None
    for k in indices:
        if cur is None:
            cur = k
            continue
        key = (cur, k)
        if key in table:
            cur = table[key]
            continue
        emit(cur)
        if nxt < 4096:
            table[key] = nxt
            nxt += 1
            if nxt > (1 << size) and size < 12:
                size += 1
        else:
            emit(clear)
            table, nxt, size = {}, eoi + 1, min_size + 1
        cur = k
    if cur is not None:
        emit(cur)
    emit(eoi)
    if nbits:
        out.append(bits & 255)
    return bytes(out)


def gif_write(path, frames, delays_cs):
    w, h, _ = frames[0]
    pal = _palette(frames)
    pal += [b"\x00\x00\x00"] * (256 - len(pal))
    exact = {c: i for i, c in enumerate(pal)}
    cache = dict(exact)

    def index(c):
        i = cache.get(c)
        if i is None:
            r, g, b = c
            i = min(range(256), key=lambda j: (pal[j][0] - r) ** 2 + (pal[j][1] - g) ** 2 + (pal[j][2] - b) ** 2)
            cache[c] = i
        return i
    out = bytearray(b"GIF89a" + struct.pack("<HHBBB", w, h, 0xF7, 0, 0) + b"".join(pal))
    out += b"\x21\xFF\x0BNETSCAPE2.0\x03\x01\x00\x00\x00"           # loop forever
    for (fw, fh, rows), d in zip(frames, delays_cs):
        idx = [index(r[i:i + 3]) for r in rows for i in range(0, len(r), 3)]
        out += b"\x21\xF9\x04\x04" + struct.pack("<H", d) + b"\x00\x00"
        out += b"\x2C" + struct.pack("<HHHHB", 0, 0, fw, fh, 0) + b"\x08"
        data = _lzw(idx)
        for i in range(0, len(data), 255):
            out += bytes([len(data[i:i + 255])]) + data[i:i + 255]
        out += b"\x00"
    out += b"\x3B"
    with open(path, "wb") as f:
        f.write(out)


# ---------------------------------------------------------------- commands

def need_browser():
    b = find_browser()
    if not b:
        sys.exit("no Chromium-family browser found (set BROWSER=/path/to/chrome)")
    return b


REPLAY_CROP = (50, 0, 1000, 760)      # x, y, w, h of the replay card in a 1100 px wide window scrolled to it


def cmd_times():
    run = default_run()
    data = load_js(os.path.join(ROOT, "runs", run["file"]))
    print("default run:", run["file"])
    for e, t0, t1 in edge_times(data):
        print(f"  {e['from']} -> {e['to']} {e['kind']} cycle={e['cycle']} blocked {t0} .. {t1}")
    print("cycle closes at", close_time(data))


def cmd_shots():
    b = need_browser()
    run = default_run()
    data = load_js(os.path.join(ROOT, "runs", run["file"]))
    tc = close_time(data)
    times = sorted(t0 for _, t0, _ in edge_times(data) if t0 is not None)
    os.makedirs(IMG, exist_ok=True)
    tmp = tempfile.mkdtemp()
    full = screenshot(b, "theme=dark", os.path.join(tmp, "top.png"), size=(1100, 1000))
    png_write(os.path.join(IMG, "report-verdict.png"), crop(png_read(full), 50, 0, 1000, 1000))
    print("docs/img/report-verdict.png")
    moments = [("before", (times[-2] + times[-1]) / 2 if len(times) > 1 else times[0] - 0.001),   # chain built, loop not closed
               ("at", tc), ("after", 2000.0)]
    for label, t in moments:
        p = screenshot(b, f"run={run['file']}&t={t}&view=replay&theme=dark", os.path.join(tmp, label + ".png"), size=(1100, 800))
        png_write(os.path.join(IMG, f"replay-{label}.png"), crop(png_read(p), *REPLAY_CROP))
        print(f"docs/img/replay-{label}.png  (t = {t} ms)")


def cmd_gif(nframes=30):
    b = need_browser()
    run = default_run()
    data = load_js(os.path.join(ROOT, "runs", run["file"]))
    times = sorted(t0 for _, t0, _ in edge_times(data) if t0 is not None)
    lo, hi = times[0], times[-1]
    pad = max((hi - lo) * 0.6, 0.03)               # the page's zoom window (index.html setupReplay)
    z0, z1 = lo - pad, hi + pad
    tmp = tempfile.mkdtemp()
    frames, delays = [], []
    for i in range(nframes):
        t = z0 + (z1 - z0) * i / (nframes - 1)
        p = screenshot(b, f"run={run['file']}&t={t:.5f}&view=replay&theme=dark", os.path.join(tmp, f"f{i:02d}.png"),
                       size=(1100, 800))
        frames.append(crop(png_read(p), *REPLAY_CROP))
        delays.append(300 if i == nframes - 1 else 12)            # hold the closed loop for 3 s
        print(f"frame {i + 1}/{nframes}  t = {t:.4f} ms", flush=True)
    gif_write(os.path.join(IMG, "replay.gif"), frames, delays)
    print("docs/img/replay.gif", os.path.getsize(os.path.join(IMG, "replay.gif")) // 1024, "KiB")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    {"shots": cmd_shots, "gif": cmd_gif, "times": cmd_times}.get(cmd, lambda: sys.exit(__doc__))()
