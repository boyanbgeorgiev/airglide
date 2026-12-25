"""Checks on a real Mac (CI): run with the app's own Python, outside the unit tests.

Prints what each macOS backend returns; exits non-zero if something that needs no
permission fails.
"""
import json
import os
import subprocess
import sys
import time
import traceback

failed = []


def check(name, fn, needed=True):
    t = time.time()
    try:
        out = fn()
        print(f"ok   {name} ({time.time() - t:.2f}s): {str(out)[:300]}", flush=True)
        return out
    except Exception as e:
        print(f"FAIL {name}: {e!r}", flush=True)
        traceback.print_exc()
        if needed:
            failed.append(name)


from airglide import MAC, a11y, desktop, inputdev, kwin, macperm, plat  # noqa: E402

assert MAC
check("screens", kwin.screens)
check("cursor", kwin.cursor)
check("windows", lambda: [(w["app"], w["title"][:30], w["x"], w["y"], w["w"], w["h"]) for w in kwin.windows()[:6]])
check("active window", kwin.active_window)
check("desktop bounds", desktop.desktop_bounds)
shot = check("screenshot", lambda: (lambda s: (s.width, s.height, len(s.jpeg), s.ox, s.oy))(desktop.screenshot(0, 0)))
check("apps", lambda: (len(desktop.apps()), desktop.find_app("калкулатор"), desktop.find_app("terminal")))
check("browser", lambda: (desktop.default_browser_name(), plat.browser_name(), desktop.find_app("browser")))
check("combo", lambda: inputdev.parse_combo("cmd+shift+t"))
check("keys", lambda: [plat.keys(k) for k in ("ctrl+t", "alt+left", "f5", "alt+3", "ctrl+shift+v")])
check("a11y available", a11y.available, needed=False)
check("permissions", macperm.report, needed=False)
check("prompt", lambda: "Mac (macOS)" in plat.fit("the person's Fedora laptop (KDE Plasma 6, Wayland)", note=True))


def ipc():
    got = []
    assert kwin.claim_name()
    kwin.on_command("show", lambda: got.append("show"))
    kwin.app_handlers.update(status=got.append, request_id=lambda: 7, dictation=lambda: None,
                             focus_target=lambda: {"id": "x"}, target_info=lambda: None,
                             confirm=lambda q: True, point=lambda *a: got.append(a))
    assert kwin.send_command("show")
    p = kwin.app_proxy()
    p.status("hi")
    p.point(1, 2, "here")
    r = (int(p.requestId()), json.loads(str(p.focusTarget())), p.confirm("q", timeout=5), got)
    assert not kwin.claim_name()   # a second one sees the first
    return r


check("ipc", ipc)


def rec():
    r = subprocess.Popen([sys.executable, "-m", "airglide.mac.rec"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    time.sleep(2.5)
    r.terminate()
    out, err = r.communicate(timeout=5)
    return len(out), err.decode(errors="replace")[-200:]


check("microphone process", rec, needed=False)


def move():
    v = inputdev.VirtualInput()
    v.move(200, 150)
    time.sleep(0.2)
    return kwin.cursor()


check("pointer", move, needed=False)


def elements():
    w = kwin.active_window()
    return w and [e.label() for e in a11y.elements(w)[:10]]


check("elements of the active window", elements, needed=False)


def read_text():
    # A window with known text: Finder showing the home folder.
    subprocess.run(["open", "-a", "Finder", os.path.expanduser("~")])
    time.sleep(2.5)
    w = next((w for w in kwin.windows() if "finder" in (w.get("app") or "").lower()), None)
    if not w:
        return "no Finder window"
    text = a11y.text_of(w, limit=600)
    return len(text), text[:200]


check("read_text (Finder)", read_text, needed=False)

print("FAILED:", failed if failed else "nothing")
sys.exit(1 if failed else 0)
