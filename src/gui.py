#!/usr/bin/python3
import datetime as dt
import json
import os
import re
import threading
import time

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Pango
from gi.repository import Gtk as G

import engine as E
import sessions as S
from runtime import BASE, CFG, check_cli
from sessions import STATUS, fmt

TITLE = "Codex 续跑管理器"
CSS = b"""
window.main {background:#f3f6f8;color:#193044;}
.main label {color:#193044;}
#preview {background:#eef8f6;padding:14px;border-radius:10px;border:1px solid #cfe5df;}
#due {font-size:22px;font-weight:700;color:#103f44;}
#brand {font-weight:700;font-size:20px;}
#section {font-weight:bold;font-size:16px;}
#note {color:#597182;font-size:13px;}
#teal {color:#087766;font-weight:bold;}
#card {background:#ffffff;border:1px solid #dce4e8;border-radius:12px;padding:16px;}
.main entry, .main spinbutton, .main button {min-height:30px;border-radius:6px;}
.main button {padding:3px 12px;}
.main button#primary {background:#096b63;color:white;border:1px solid #075e56;font-weight:bold;}
.main button#primary:hover {background:#118577;}
.main button#primary label {color:white;}
.main treeview {background:#fff;color:#203649;}
.main treeview:selected {background:#d8efec;color:#15354b;}
.main treeview header button {background:#edf3f5;border-radius:0;border:0;}
.main treeview header button label {font-weight:bold;color:#415668;}
.main scrolledwindow {border:1px solid #e1e7eb;border-radius:5px;}
.main stacksidebar {background:#fff;}
"""


def style():
    css = G.CssProvider()
    css.load_from_data(CSS)
    G.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), css, G.STYLE_PROVIDER_PRIORITY_APPLICATION
    )


def box(vertical=False, gap=10, card=False):
    b = G.Box(
        orientation=G.Orientation.VERTICAL if vertical else G.Orientation.HORIZONTAL,
        spacing=gap,
    )
    if card:
        b.set_name("card")
    return b


def put(b, w, expand=False):
    b.pack_start(w, expand, expand, 0)
    return w


def label(txt, name=None):
    w = G.Label(label=txt, xalign=0)
    if name:
        w.set_name(name)
    return w


def btn(txt, fn, primary=False):
    b = G.Button(label=txt)
    b.connect("clicked", lambda *_: fn())
    if primary:
        b.set_name("primary")
    return b


def combo(values):
    c = G.ComboBoxText()
    c.connect("scroll-event", lambda widget, event: not widget.props.popup_shown)
    for x in values:
        c.append_text(x)
    c.set_active(0)
    # GtkComboBox opens on press, positioning the active option under the
    # pointer. A long click or slight motion then selects it on release.
    # Claim only the opening click. Selection and dismissal remain GTK's.
    click = G.GestureMultiPress.new(c)
    click.set_button(1)
    click.set_propagation_phase(G.PropagationPhase.CAPTURE)

    def press(gesture, n, x, y):
        if not c.props.popup_shown:
            gesture.set_state(G.EventSequenceState.CLAIMED)
            if c.props.focus_on_click:
                c.grab_focus()

    def outside(menu, event):
        # GTK may ignore a very early release while waiting for the
        # opening button-up. Here the opening release has already run.
        surface = menu.get_toplevel().get_window()
        if surface and c.props.popup_shown:
            ox, oy = surface.get_origin()[-2:]
            if not (
                ox <= event.x_root < ox + surface.get_width()
                and oy <= event.y_root < oy + surface.get_height()
            ):
                c.popdown()
                return True
        return False

    def release(gesture, n, x, y):
        if (
            c.get_mapped()
            and c.is_sensitive()
            and not c.props.popup_shown
            and 0 <= x < c.get_allocated_width()
            and 0 <= y < c.get_allocated_height()
        ):
            c.popup_for_device(gesture.get_device())
            menu = G.grab_get_current()
            if isinstance(menu, G.Menu) and not getattr(menu, "_outside_handler", None):
                menu._outside_handler = menu.connect("button-press-event", outside)

    click.connect("pressed", press)
    click.connect("released", release)
    c._opening_click = click
    return c


def spin(value, lo, hi, step=1, digits=0):
    s = G.SpinButton.new_with_range(lo, hi, step)
    if digits:

        def compact(widget):
            val = f"{widget.get_value():.{digits}f}".rstrip("0").rstrip(".")
            if widget.get_text() != val:
                widget.set_text(val)
            return True

        s.connect("output", compact)
    s.set_digits(digits)
    s.set_value(value)
    s.set_numeric(True)
    s.set_width_chars(6)
    s.connect("scroll-event", lambda field, event: not field.has_focus())
    return s


def scroll(w):
    sc = G.ScrolledWindow()
    sc.set_policy(G.PolicyType.AUTOMATIC, G.PolicyType.AUTOMATIC)
    sc.add(w)
    return sc


def textview():
    t = G.TextView(editable=False, cursor_visible=False, wrap_mode=G.WrapMode.WORD_CHAR)
    t.set_left_margin(14)
    t.set_right_margin(14)
    t.set_top_margin(10)
    t.set_bottom_margin(10)
    t.set_pixels_below_lines(5)
    return t


def column(tree, caption, n, width, markup=False, expand=False):
    r = G.CellRendererText(ypad=9, xpad=10, ellipsize=Pango.EllipsizeMode.END)
    col = G.TreeViewColumn(caption, r, **{"markup" if markup else "text": n})
    col.set_sizing(G.TreeViewColumnSizing.FIXED)
    col.set_fixed_width(width)
    col.set_expand(expand)
    col.set_resizable(True)
    tree.append_column(col)


def esc(x):
    return GLib.markup_escape_text(x)


def pair(one, two):
    return (
        esc(one) + '\n<span size="small" foreground="#5b7282">' + esc(two) + "</span>"
    )


def local(ts):
    return fmt(ts).replace(" ", "\n") if ts else "—"


class Window(G.Window):
    def __init__(self):
        super().__init__(title=TITLE)
        self.set_default_size(1500, 904)
        self.set_position(G.WindowPosition.CENTER)
        self.set_icon_from_file(str(BASE.parent / "assets/icon.svg"))
        self.get_style_context().add_class("main")
        self.connect("destroy", lambda *_: G.main_quit())
        self.rows = []
        self.checked = set()
        self.refreshing = False
        self.selected = None
        self.pending_history = None
        self.pending_render = False
        self.menus = ()
        root = box(True, 16)
        root.set_border_width(20)
        self.add(root)
        bar = put(root, box(False, 12))
        put(
            bar,
            G.Image.new_from_pixbuf(
                GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    str(BASE.parent / "assets/icon.svg"), 45, 45, True
                )
            ),
        )
        put(bar, label(self.get_title(), "brand"))
        put(bar, label("   本机时间 · " + S.ZONE_NAME + "", "note"), True)
        self.stack = G.Stack()
        put(bar, G.StackSwitcher(stack=self.stack))
        put(
            bar,
            btn("使用说明", lambda: self.open_path(BASE.parent / "README.zh-CN.md")),
        )
        put(root, self.stack, True)
        self.stack.add_titled(self.setup(), "setup", "配置续跑")
        self.stack.add_titled(self.manage(), "plans", "计划管理")
        self.menus = (self.kind, self.mode, self.timing, self.hour, self.minute)
        for menu in self.menus:
            menu.connect("notify::popup-shown", self.menu_changed)
            for signal in ("released", "cancel"):
                menu._opening_click.connect_after(signal, self.menu_changed)
        self.stack.connect("notify::visible-child-name", self.page_changed)
        self.show_all()
        self.adjust()
        self.refresh()
        self.clock_id = GLib.timeout_add_seconds(1, self.clock_tick)
        self.connect("destroy", lambda *_: GLib.source_remove(self.clock_id))
        self.tick_id = GLib.timeout_add_seconds(3, self.tick)
        self.connect("destroy", lambda *_: GLib.source_remove(self.tick_id))

    def open_path(self, path):
        if path.is_file():
            return self.dialog("使用说明", path.read_text())
        try:
            Gio.AppInfo.launch_default_for_uri(path.as_uri(), None)
        except Exception as e:
            self.alert(str(e))

    def alert(self, msg):
        d = G.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=G.MessageType.INFO,
            buttons=G.ButtonsType.OK,
            text=msg,
        )
        d.run()
        d.destroy()

    def setup(self):
        page = box(False, 16)
        left = put(page, box(True, 12, True), True)
        bar = put(left, box())
        put(bar, label("历史会话", "section"))
        self.search = put(
            bar, G.SearchEntry(placeholder_text="搜索名称、目录或 SESSION_ID"), True
        )
        self.search.connect("search-changed", lambda *_: self.render())
        self.refreshbtn = put(bar, btn("刷新会话列表", self.refresh))
        bar = put(left, box(False, 8))
        self.kind = put(
            bar, combo(["最近 N 个会话", "最近 N 个项目", "指定 SESSION_ID"])
        )
        self.n = put(bar, spin(3, 1, 999999))
        self.ids = put(
            bar, G.Entry(placeholder_text="多个 UUID 用空格或逗号分隔"), True
        )
        self.ids.set_property("truncate-multiline", False)
        self.ids.set_width_chars(18)
        self.kind.connect("changed", lambda *_: self.adjust())
        put(bar, btn("应用选择", self.apply_selection))
        put(bar, btn("清空", self.clear))
        put(
            left,
            label(
                "同一工作目录归为一个项目，包含该目录下所有主会话。项目共用目录时请直接勾选。",
                "note",
            ),
        )
        self.store = G.ListStore(bool, str, str, str, str, str, str)
        tree = G.TreeView(model=self.store)
        tree.set_tooltip_column(6)
        tree.set_enable_search(False)
        r = G.CellRendererToggle()
        r.connect("toggled", lambda _, path: self.toggle(path))
        tree.append_column(G.TreeViewColumn("选择", r, active=0))
        column(tree, "会话名称 / SESSION_ID", 1, 304, True, True)
        column(tree, "工作目录", 2, 167, True, True)
        column(tree, "最后活动", 3, 113)
        column(tree, "当前状态", 4, 112, True)
        column(tree, "刷新边界", 5, 115)
        tree.connect("row-activated", lambda _, path, col: self.toggle(path))
        put(left, scroll(tree), True)
        bar = put(left, box())
        self.summary = put(bar, label("读取本机会话…", "teal"), True)
        put(bar, btn("复制所选 ID", self.copy_ids))
        put(left, G.Separator())
        lower = put(left, box(False, 10))
        self.inherit = put(lower, G.CheckButton(label="沿用原会话模型及配置"))
        self.inherit.set_active(True)
        self.model = put(lower, G.Entry(placeholder_text="模型 ID，保留原授权范围"))
        self.model.set_width_chars(15)
        self.outputs = put(
            lower,
            G.Entry(placeholder_text="共享输出路径（选填，多条用分号隔开）"),
            True,
        )
        self.outputs.set_tooltip_text(
            "填入绝对路径后，本批次任务串行，并与声明同一路径的计划互斥。"
        )
        pane = put(page, box(True, 9, True))
        pane.set_size_request(424, -1)
        put(pane, label("续跑设置", "section"))
        self.lines = {}

        def setting(key, caption, widget):
            line = put(pane, box())
            self.lines[key] = line
            put(line, label(caption), True)
            put(line, widget)
            return widget

        self.mode = setting("mode", "模式", combo(["单次续跑", "循环续跑"]))
        self.timing = setting(
            "timing",
            "首次检查",
            combo(["等待指定时长", "跟随额度刷新时间", "指定日期与时间"]),
        )
        self.wait = setting(
            "wait", "等待时长（小时）", spin(CFG["wait_hours"], 0.001, 8760, 0.5, 3)
        )
        date_line = put(pane, box(False, 6))
        self.lines["date"] = date_line
        self.date = put(date_line, G.MenuButton(), True)
        self.calendar = G.Calendar()
        self.pop = G.Popover.new(self.date)
        self.pop.set_position(G.PositionType.BOTTOM)
        cal_box = box(True, 8)
        cal_box.set_border_width(10)
        put(cal_box, self.calendar)
        put(cal_box, btn("确定日期", self.pop.popdown, True))
        self.pop.add(cal_box)
        cal_box.show_all()
        self.date.set_popover(self.pop)
        self.pop.connect("closed", self.menu_changed)
        self.pop.connect("hide", self.menu_changed)
        self.calendar.connect(
            "day-selected-double-click", lambda *_: self.pop.popdown()
        )
        self.hour = put(date_line, combo([f"{n:02}" for n in range(24)]))
        put(date_line, label("时"))
        self.minute = put(date_line, combo([f"{n:02}" for n in range(60)]))
        put(date_line, label("分"))
        future = dt.datetime.fromtimestamp(
            time.time() + E.hours(CFG["wait_hours"]), S.TZ
        )
        self.calendar.select_month(future.month - 1, future.year)
        self.calendar.select_day(future.day)
        self.hour.set_active(future.hour)
        self.minute.set_active(future.minute)
        self.buffer = setting(
            "buffer", "额度恢复后延迟（分钟）", spin(CFG["buffer_minutes"], 0, 10080)
        )
        self.fallback = setting(
            "fallback",
            "备用等待时长（小时）",
            spin(CFG["fallback_hours"], 0.001, 8760, 0.5, 3),
        )
        self.parallel = setting("parallel", "同时续跑任务数", spin(1, 1, 1))
        self.hint = put(pane, label("", "note"))
        self.hint.set_line_wrap(True)
        self.hint.set_max_width_chars(32)
        self.hint.set_yalign(0)
        put(pane, box(), True)
        plan = put(pane, box(True, 6))
        plan.set_name("preview")
        title = put(plan, box())
        put(title, label("执行计划预览", "section"), True)
        self.overview = put(title, label("", "teal"))
        self.local_now = put(plan, label("", "note"))
        put(plan, G.Separator())
        self.first_label = put(plan, label("", "note"))
        self.due_label = put(plan, label("", "due"))
        self.countdown = put(plan, label("", "teal"))
        self.reset_label = put(plan, label("", "note"))
        self.strategy = put(plan, label("", "note"))
        self.strategy.set_line_wrap(True)
        self.strategy.set_max_width_chars(31)
        self.expand = put(plan, G.Expander(label="各会话的首次检查时间"))
        self.per_task = textview()
        task_scroll = scroll(self.per_task)
        task_scroll.set_size_request(-1, 86)
        self.expand.add(task_scroll)
        self.expand.connect("notify::expanded", lambda *_: self.update_preview())
        for field in (self.mode, self.timing, self.inherit):
            field.connect(
                "toggled" if field == self.inherit else "changed",
                lambda *_: self.adjust(),
            )
        for field in (
            self.wait,
            self.fallback,
            self.buffer,
            self.parallel,
            self.hour,
            self.minute,
        ):
            field.connect("changed", lambda *_: self.update_preview())
        for sig in ("day-selected", "month-changed"):
            self.calendar.connect(sig, lambda *_: self.change_date())
        self.outputs.connect("changed", lambda *_: self.update_preview())
        self.model.connect("changed", lambda *_: self.update_preview())
        buttons = put(pane, box())
        put(buttons, btn("查看计划摘要", lambda: self.preview(False)))
        self.submit = put(
            buttons, btn("创建续跑计划", lambda: self.preview(True), True), True
        )
        self.change_date()
        return page

    def change_date(self):
        year, month, day = self.calendar.get_date()
        self.date.set_label(f"{year:04}-{month + 1:02}-{day:02}   ▾")
        self.update_preview()

    def manual_time(self):
        y, m, d = self.calendar.get_date()
        return S.local_epoch(
            dt.datetime(
                y, m + 1, d, self.hour.get_active(), self.minute.get_active(), 0
            )
        )

    def adjust(self):
        byid = self.kind.get_active() == 2
        self.n.set_visible(not byid)
        self.ids.set_visible(byid)
        manual = self.timing.get_active() == 2
        auto = self.timing.get_active() == 1
        loop = self.mode.get_active() == 1
        self.lines["wait"].set_visible(not manual and not auto)
        self.lines["date"].set_visible(manual)
        self.lines["buffer"].set_visible(auto or loop)
        self.lines["fallback"].set_visible(auto or loop)
        self.strategy.set_visible(loop)
        self.model.set_visible(not self.inherit.get_active())
        self.count()

    def page_changed(self, *_):
        if self.stack.get_visible_child_name() == "plans":
            self.reload_plans()

    def menu_busy(self):
        return self.pop.get_visible() or any(
            c.props.popup_shown or c._opening_click.is_active() for c in self.menus
        )

    def menu_changed(self, *_):
        # Let GTK finish selection, focus delivery and releasing the grab.
        GLib.idle_add(self.flush_history)

    def flush_history(self):
        if self.menu_busy() or not self.get_visible():
            return False
        if self.pending_history is not None:
            data, self.pending_history = self.pending_history, None
            self.loaded(*data)
        elif self.pending_render:
            self.render()
        else:
            self.update_preview()
        return False

    def refresh(self):
        if self.refreshing:
            return
        self.refreshing = True
        self.refreshbtn.set_sensitive(False)
        self.summary.set_text("正在只读加载会话…")

        def task():
            try:
                GLib.idle_add(self.loaded, S.history(), None)
            except Exception as e:
                GLib.idle_add(self.loaded, [], str(e))

        threading.Thread(target=task, daemon=True).start()

    def loaded(self, items, error):
        if not self.get_visible():
            return False
        if self.menu_busy():
            self.pending_history = (items, error)
            return False
        self.refreshing = False
        self.refreshbtn.set_sensitive(True)
        if error:
            # Keep the previous snapshot and selections. Never open a modal
            # dialog as a side effect of completing a background read.
            if self.pending_render:
                self.render()
            self.summary.set_text("刷新失败，已保留原列表。悬停查看详情。")
            self.summary.set_tooltip_text(str(error))
            return False
        self.summary.set_tooltip_text(None)
        self.rows = items
        self.checked.intersection_update(t["id"] for t in items)
        self.render()
        return False

    def render(self):
        self.pending_render = self.menu_busy()
        if self.pending_render:
            return
        term = self.search.get_text().casefold()
        self.store.clear()
        self.visible = []
        for t in self.rows:
            sid = t["id"]
            title = t["name"]
            cwd = t["cwd"]
            if term not in (" ".join((sid, title, cwd))).casefold():
                continue
            self.visible.append(sid)
            state = t["state"]
            color = {
                "quota": "#b35212",
                "running": "#1162ab",
                "completed": "#087766",
            }.get(state, "#637786")
            refresh = (
                local(t.get("reset"))
                if t["reset"]
                else ("未识别" if state == "quota" else "—")
            )
            self.store.append(
                (
                    sid in self.checked,
                    pair(title, sid),
                    pair(os.path.basename(cwd) or "/", cwd),
                    local(t["updated"]),
                    f'<span foreground="{color}">{STATUS[state]}</span>',
                    refresh,
                    esc(
                        "\n".join(
                            [
                                title,
                                sid,
                                cwd,
                                t.get("reason")
                                or STATUS[state] + "  " + fmt(t["updated"]),
                                "额度刷新边界  " + fmt(t["reset"]),
                            ]
                        )
                    ),
                )
            )
        self.count()

    def toggle(self, path):
        row = self.store[path]
        sid = self.visible[row.path.get_indices()[0]]
        self.checked.symmetric_difference_update({sid})
        row[0] = sid in self.checked
        self.count()

    def targets(self):
        return [t for t in self.rows if t["id"] in self.checked]

    def count(self):
        if not hasattr(self, "submit"):
            return
        current = self.targets()
        n = len(current)
        limited = sum(t["state"] == "quota" for t in current)
        self.summary.set_text(
            f"共 {len(self.rows)} 个主会话    已选 {n}    额度中断 {limited}"
        )
        self.lines["parallel"].set_visible(n > 1)
        if self.parallel.get_adjustment().get_upper() != max(n, 1):
            self.parallel.set_range(1, max(n, 1))
        self.expand.set_visible(n > 1)
        self.update_preview()

    def update_preview(self):
        if not hasattr(self, "submit"):
            return
        if self.menu_busy():
            return
        now = time.time()
        self.local_now.set_text(fmt(now) + "   ·   " + S.ZONE_NAME)
        how = self.timing.get_active()
        looping = self.mode.get_active() == 1
        tasks = self.targets()
        n = len(tasks)
        self.overview.set_text(self.mode.get_active_text() + f"   ·   {n} 个任务")
        self.first_label.set_text("预计首次检查   ·   " + self.timing.get_active_text())
        self.expand.set_visible(n > 1)
        self.strategy.set_visible(looping)
        try:
            # A virtual row previews the settings before selection. It cannot be submitted.
            p = self.build(now, display=True)
            entries = list(p["targets"].values())
            self.overview.set_text(
                self.mode.get_active_text()
                + f"  ·  {n} 个任务  ·  同时 {p['parallel'] if n else 0} 个"
            )
            if any(t["warning"] for t in entries):
                hint = "注意：指定时间早于额度恢复。届时先检查，额度仍不足时延后调用。"
            elif how == 1 and any(t["basis"] == "备用等待" for t in entries):
                hint = "未识别有效刷新时间的会话，按备用时长等待，不叠加延迟。"
            elif p["parallel"] > 1:
                hint = "共享目录自动串行。外部共用文件请填写共享输出路径。"
            else:
                hint = [
                    "确认创建后开始计时。仅恢复确认因额度耗尽中断的会话。",
                    "每个会话单独计算。下方展示最早的检查时间。",
                    "本机 24 小时制，秒数固定为 00。",
                ][how]
            self.hint.set_text(hint)
            self.due_label.set_text(fmt(p["due"]))
            delay = max(0, int(p["due"] - now + 0.999))
            if all(t["interval"] for t in entries):
                delay = min(t["interval"] for t in entries)
            h, rem = divmod(delay, 3600)
            days, h = divmod(h, 24)
            prefix = f"{days} 天 " if days else ""
            self.countdown.set_text(
                f"距首次检查   {prefix}{h:02}:{rem // 60:02}:{rem % 60:02}"
            )
            resets = sorted(
                set(t["reset"] for t in entries if t.get("reset") and t["reset"] > now)
            )
            display = fmt(resets[0]) if resets else "未识别"
            if len(resets) > 1:
                display += " 等"
            suffix = f"延迟 {p['buffer'] // 60} 分钟" if how == 1 else "首次无延迟"
            self.reset_label.set_text(f"额度刷新   {display}   ·   {suffix}")
            if looping:
                self.strategy.set_text(
                    "再次耗尽后按刷新时间加 %d 分钟恢复，未知时从耗尽起等待 %g 小时。"
                    % (p["buffer"] // 60, p["fallback"] / 3600)
                )
            if (
                self.expand.get_expanded()
                and not self.per_task.get_buffer().get_has_selection()
            ):
                data = "\n".join(
                    fmt(t["first_due"]) + "    " + t["name"] + " · " + t["basis"]
                    for t in entries
                )
                if getattr(self, "last_preview", None) != data:
                    scroll = self.per_task.get_vadjustment()
                    pos = scroll.get_value()
                    self.per_task.get_buffer().set_text(data)
                    if pos:
                        scroll.set_value(pos)
                    self.last_preview = data
            if self.submit.get_sensitive() != (n > 0):
                self.submit.set_sensitive(n > 0)
            self.preview_due = p["due"]
        except (ValueError, OverflowError, ArithmeticError) as e:
            self.hint.set_text("请检查所选时间与参数。")
            self.due_label.set_text("无法创建计划")
            self.countdown.set_text(str(e)[:34])
            self.reset_label.set_text("")
            self.strategy.set_text("")
            self.expand.hide()
            self.submit.set_sensitive(False)
            self.preview_due = None

    def clock_tick(self):
        if (
            self.stack.get_visible_child_name() == "setup"
            and not self.menu_busy()
            and not G.grab_get_current()
        ):
            self.update_preview()
        return True

    def apply_selection(self):
        try:
            sel = S.select(
                self.rows,
                ["sessions", "projects", "ids"][self.kind.get_active()],
                self.n.get_value_as_int(),
                self.ids.get_text(),
            )
            self.checked = {t["id"] for t in sel}
            self.search.set_text("")
            self.render()
        except ValueError as e:
            self.alert(str(e))

    def clear(self):
        self.checked.clear()
        self.render()

    def copy_ids(self):
        if self.checked:
            G.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(
                "\n".join(sorted(self.checked)), -1
            )

    def build(self, now=None, display=False):
        kind = ["wait", "auto", "manual"][self.timing.get_active()]
        stamp = self.manual_time() if kind == "manual" else 0
        outputs = [
            os.path.expanduser(x.strip())
            for x in re.split("[;；]", self.outputs.get_text())
            if x.strip()
        ]
        if not all(os.path.isabs(x) for x in outputs):
            raise ValueError("共享输出请填写绝对路径")

        def number(w):
            text = w.get_text().strip()
            if not re.fullmatch(r"\d+(\.\d{0,3})?", text):
                raise ValueError("请填写有效数值")
            lo, hi = w.get_range()
            x = float(text)
            if not lo <= x <= hi:
                raise ValueError(f"允许的数值范围为 {lo:g} 至 {hi:g}")
            return x

        targets = self.targets()
        if not targets and display:
            targets = [dict(id="", name="", cwd="", state="unknown")]
        loop = self.mode.get_active() == 1
        use_fallback = loop or kind == "auto"
        p = E.proposal(
            targets,
            kind=kind,
            wait=E.hours(number(self.wait)) if kind == "wait" else 18000,
            manual=stamp,
            buffer=60 * int(number(self.buffer)) if use_fallback else 0,
            loop=loop,
            fallback=E.hours(number(self.fallback)) if use_fallback else 18000,
            parallel=int(number(self.parallel)) if len(targets) > 1 else 1,
            outputs=outputs,
            now=now,
        )
        if not self.inherit.get_active():
            model = self.model.get_text().strip()
            if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9._-]{0,95}", model):
                raise ValueError("请输入有效模型 ID")
            p["override"] = model
        return p

    def describe(self, p):
        first = p.get("first_due", p["due"])
        txt = [
            "批次  "
            + p["id"]
            + "     "
            + p["status"]
            + "     "
            + ("循环续跑" if p["loop"] else "单次续跑"),
            "创建  "
            + fmt(p["created"])
            + "     首次检查  "
            + fmt(first)
            + "     最近唤醒  "
            + fmt(p["actual"]),
            "目标 %d 个    同时续跑 %d 个    额度恢复后延迟 %d 分钟"
            % (len(p["targets"]), p["parallel"], p["buffer"] // 60),
            "模型  "
            + p.get("override", "沿用原会话")
            + "    权限沿用原会话，不扩大授权范围。",
        ]
        if p.get("problem"):
            txt.append(p["problem"])
        if any(t.get("warning") for t in p["targets"].values()):
            txt.insert(
                0,
                "⚠ 指定检查早于已知额度恢复时间。到时仅检查，仍受限的会话会延后调用。",
            )
        if p["loop"]:
            txt.append(
                "再次耗尽后优先使用新刷新时间。无法识别时从耗尽起等待 %g 小时。"
                % (p["fallback"] / 3600)
            )
        if p["outputs"]:
            txt.append("共享输出  " + "；".join(p["outputs"]))
        if p["parallel"] > 1:
            txt.append("请确认不同目录输出独立，未声明的外部共享文件无法自动识别。")
        txt.append("正常结束仅表示该会话本轮结束，项目是否通过验收需另行核实。")
        for sid, t in p["targets"].items():
            policy = json.loads(t["policy"] or "{}").get("type", "未知")
            txt.extend(
                [
                    "",
                    t["name"] + "    " + t["result"] + "    已续跑 %d 次" % t["count"],
                    sid + "    " + str(t["model"]),
                    "预计首次  "
                    + fmt(t["first_due"])
                    + "     下一次  "
                    + fmt(t.get("next_at"))
                    + "     "
                    + t["basis"],
                    "额度刷新  " + fmt(t.get("reset")) + "    " + t["reset_source"],
                    "实际检查  "
                    + fmt(t.get("checked"))
                    + "     最近调用  "
                    + fmt(t.get("last_start")),
                    t["cwd"]
                    + "    "
                    + (
                        "原会话具有完全访问权限"
                        if policy == "disabled"
                        else str(policy)
                    ),
                ]
            )
        return "\n".join(txt)

    def dialog(self, title, msg, accept=None):
        d = G.Dialog(title=title, transient_for=self, modal=True)
        d.set_default_size(805, 510)
        d.add_button("返回" if accept else "关闭", G.ResponseType.CANCEL)
        if accept:
            d.add_button(accept, G.ResponseType.OK)
        view = textview()
        view.get_buffer().set_text(msg)
        put(d.get_content_area(), scroll(view), True)
        d.show_all()
        yes = d.run() == G.ResponseType.OK
        d.destroy()
        return yes

    def preview(self, create):
        try:
            p = self.build()
            warning = any(t["warning"] for t in p["targets"].values())
            message = self.describe(p)
            if p["kind"] == "wait" or any(
                t["basis"] == "备用等待" for t in p["targets"].values()
            ):
                message = (
                    "相对时长从确认创建时开始计算。正式时间将在创建后锁定。\n" + message
                )
            if self.dialog(
                "确认续跑计划" if create else "计划摘要",
                message,
                ("仍按指定时间检查" if warning else "确认创建") if create else None,
            ):
                # Duration plans start on confirmation. Absolute deadlines stay fixed.
                p = self.build()
                check_cli()
                self.selected = E.create(p)
                self.clear()
                self.reload_plans()
                self.stack.set_visible_child_name("plans")
        except Exception as e:
            self.alert("无法创建计划\n" + str(e))

    def manage(self):
        page = box(True, 12, True)
        bar = put(page, box())
        put(bar, label("续跑批次", "section"), True)
        put(bar, btn("查看计划", lambda: self.display("plan")))
        put(bar, btn("查看当前状态", lambda: self.display("state")))
        put(bar, btn("查看执行日志", lambda: self.display("log")))
        put(bar, btn("打开日志目录", lambda: self.open_path(E.LOG)))
        self.batches = G.ListStore(*([str] * 8))
        self.table = G.TreeView(model=self.batches)
        for n, (title, width) in enumerate(
            zip(
                [
                    "批次 / 模式",
                    "目标会话",
                    "创建时间",
                    "下次检查",
                    "最近检查",
                    "状态",
                    "续跑次数",
                ],
                [168, 210, 165, 165, 165, 112, 90],
            )
        ):
            column(self.table, title, n, width, False, n == 1)
        self.table.get_selection().connect("changed", self.pick)
        put(page, scroll(self.table), True)
        self.details = textview()
        self.detail_scroller = put(page, scroll(self.details), True)
        bar = put(page, box())
        put(
            bar,
            label(
                "取消未来续跑会保留进行中的工作。停止当前续跑仅针对本批次客户端及可验证的轮次。",
                "note",
            ),
            True,
        )
        put(bar, btn("取消未来续跑", lambda: self.cancel(False)))
        put(bar, btn("停止当前续跑", lambda: self.cancel(True)))
        return page

    def set_details(self, text):
        buf = self.details.get_buffer()
        if buf.get_text(*buf.get_bounds(), True) == text:
            return
        adj = self.detail_scroller.get_vadjustment()
        old = adj.get_value()
        buf.set_text(text)
        if old:

            def restore():
                if adj.get_value() == 0:
                    adj.set_value(old)
                return False

            GLib.idle_add(restore)

    def pick(self, sel):
        model, it = sel.get_selected()
        if it is not None:
            self.selected = model[it][7]
            self.set_details(self.describe(E.load(self.selected)))

    def reload_plans(self):
        plans = E.plans()
        key = self.selected
        if not plans:
            self.batches.clear()
            self.selected = None
            self.set_details(
                "暂无续跑计划。请在「配置续跑」中选择会话，查看摘要后创建计划。"
            )
            return
        idx = 0
        data = []
        for n, p in enumerate(plans):
            if p["id"] == key:
                idx = n
            ts = list(p["targets"].values())
            pending = [
                t["next_at"] for t in ts if t.get("pending") and t.get("next_at")
            ]
            data.append(
                (
                    p["id"] + "\n" + ("循环" if p["loop"] else "单次"),
                    ts[0]["name"] + (" 等 %d 个" % len(ts) if len(ts) > 1 else ""),
                    fmt(p["created"]),
                    fmt(min(pending, default=None)),
                    fmt(max((t.get("checked") or 0 for t in ts), default=0)),
                    p["status"],
                    str(sum(t["count"] for t in ts)),
                    p["id"],
                )
            )
        # Most refreshes only change counters. Keep the selected row, scroll
        # position and keyboard cursor instead of clearing the whole model.
        same = [r[7] for r in self.batches] == [r[7] for r in data]
        if same:
            for row, record in zip(self.batches, data):
                for i, value in enumerate(record):
                    if row[i] != value:
                        row[i] = value
        else:
            self.batches.clear()
            for record in data:
                self.batches.append(record)
        sel = self.table.get_selection()
        path = G.TreePath.new_from_indices([idx])
        if not sel.path_is_selected(path):
            sel.select_path(path)
        self.set_details(self.describe(plans[idx]))

    def tick(self):
        if (
            self.stack.get_visible_child_name() != "plans"
            or self.menu_busy()
            or G.grab_get_current() is not None
            or self.details.get_buffer().get_has_selection()
        ):
            return True
        try:
            key = tuple(
                sorted((x.name, x.stat().st_mtime_ns) for x in E.PLANS.glob("*.json"))
            )
            if key != getattr(self, "stamp", None):
                self.reload_plans()
                self.stamp = key
        except (OSError, ValueError):
            # A concurrent update can replace the file. Try on the next tick.
            pass
        return True

    def display(self, what):
        if not self.selected:
            return self.alert("请先选择一个批次")
        p = E.load(self.selected)
        if what == "log":
            f = E.LOG / (p["id"] + ".jsonl")
            return self.dialog(
                "执行日志", f.read_text() if f.exists() else "暂无执行记录"
            )
        msg = self.describe(p)
        if what == "state":
            msg += "\n\n系统状态\n"
            if p["status"] in E.ACTIVE:
                try:
                    msg += E.ctl(
                        "show",
                        E.PREFIX + p["id"] + ".timer",
                        "-p",
                        "ActiveState",
                        "-p",
                        "NextElapseUSecRealtime",
                        "-p",
                        "LastTriggerUSec",
                    )
                except Exception as e:
                    msg += str(e)
            else:
                msg += "批次已停止。"
        self.dialog("计划详情" if what == "plan" else "当前状态", msg)

    def cancel(self, stop):
        if not self.selected:
            return self.alert("请先选择一个批次")
        p = E.load(self.selected)
        if p["status"] not in E.ACTIVE:
            return self.alert("此计划已经结束")
        if stop and p["status"] == "等待中":
            return self.alert("当前没有运行中的续跑，请使用「取消未来续跑」。")
        title = "停止当前续跑并取消后续" if stop else "取消未来续跑"
        if self.dialog(
            title,
            self.describe(p) + "\n\n不会撤销已提交到外部系统的工作。",
            "确认" + title,
        ):
            try:
                E.cancel(self.selected, stop)
            except Exception as e:
                self.alert(str(e))
            self.reload_plans()


def main():
    GLib.set_prgname("codex-resume")
    GLib.set_application_name(TITLE)
    style()
    _window = Window()
    G.main()
