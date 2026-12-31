"""Exercise the real GTK widgets on an isolated X display."""

import sys
import time

from lab import ROOT, E, add

import gui
from gui import G, Gdk, GLib

for name, state, delay in [
    ("Data Processing Demo", "quota", 7200),
    ("Python Project", "quota", 10800),
    ("Documentation Update", "quota", 14400),
    ("Example Analysis", "completed", 0),
    ("Code Review Demo", "running", 0),
    ("Build Pipeline", "completed", 0),
    ("CLI Tutorial", "aborted", 0),
    ("Release Checklist", "quota", 0),
    ("Theme Preview", "error", 0),
    ("Unit Tests", "completed", 0),
]:
    add(name, state, delay=delay, demo=True)
gui.style()
screen = Gdk.Screen.get_default()
screen.get_display().get_default_seat().get_pointer().warp(screen, 1, 1)
w = gui.Window()
w.resize(1500, 970)


def settle(delay=0.22):
    until = time.monotonic() + delay
    while time.monotonic() < until:
        while G.events_pending():
            G.main_iteration()
        time.sleep(0.01)


def shot(name, widget=w):
    settle()
    if "--screenshots" not in sys.argv:
        return
    surface = widget.get_window()
    pix = Gdk.pixbuf_get_from_window(
        surface, 0, 0, surface.get_width(), surface.get_height()
    )
    pix.savev(str(ROOT / "assets/screenshots" / (name + ".png")), "png", [], [])


settle(0.6)
assert len(w.rows) == 10 and not w.submit.get_sensitive()
shot("main")
w.kind.set_active(1)
w.n.set_value(3)
w.apply_selection()
assert len(w.checked) == 3
w.expand.set_expanded(True)
shot("selection")
w.clear()
w.kind.set_active(0)
w.toggle("0")
w.wait.set_value(2.5)
assert len(w.checked) == 1 and w.build()["wait"] == 9000
shot("once")
w.toggle("1")
w.mode.set_active(1)
w.timing.set_active(1)
w.parallel.set_value(2)
assert w.build()["loop"] and w.lines["buffer"].get_visible()
shot("loop")
w.timing.set_active(2)
w.date.set_active(True)
settle()
assert w.pop.get_visible()
shot("calendar")
w.pop.popdown()
settle()
w.timing.set_active(1)
w.toggle("1")
seen = []


def confirm():
    for d in G.Window.list_toplevels():
        if isinstance(d, G.Dialog) and d.get_visible():
            seen.append(d.get_title())
            if len(seen) == 1:
                shot("preview", d)
            d.response(G.ResponseType.OK)
            return False
    return True


extra = E.proposal([w.rows[7]], wait=7200)
E.create(extra)
GLib.timeout_add(350, confirm)
w.submit.clicked()
assert seen == ["确认续跑计划"] and w.selected and len(w.batches) == 2
shot("tasks")
key = w.selected
GLib.timeout_add(200, confirm)
w.operation("cancel")
assert E.load(key)["status"] == "已取消"
print("PASS GTK selection, controls, calendar, preview, plan creation and cancellation")

second = gui.Window()
settle(0.5)
second.reload_plans()
assert len(second.batches) == 2 and second.cache[key]["status"] == "已取消"
print("PASS GUI reopened with saved plans and history")
