from gui import G, GLib, Gdk, S, E, Window, style, BASE, time


def smoke(items):
    assert S.TEST
    G.Settings.get_default().set_property("gtk-enable-tooltips", False)
    style()
    window = Window()

    def accept():
        for w in G.Window.list_toplevels():
            if isinstance(w, G.Dialog) and w.get_visible():
                if w.get_title() == "确认续跑计划":
                    w.response(G.ResponseType.OK)
                    return False
                print("unexpected dialog", w.get_title(), flush=True)
                w.response(G.ResponseType.CANCEL)
                return False
        return True

    def go():
        if window.refreshing:
            return True
        assert len(window.rows) == 18
        window.limit.set_value(5)
        window.save_limit()
        assert E.global_limit() == 5 and not window.parallel.get_sensitive()
        print("PASS GUI 保存全局上限，独立于批次", flush=True)
        window.toggle("0")
        window.toggle("2")
        window.toggle("4")
        window.parallel.set_value(2)
        assert window.parallel.get_sensitive() and E.global_limit() == 5
        window.wait.set_value(0.05)
        window.mode.set_active(0)
        print("mock ids", list(window.checked), flush=True)
        while G.events_pending():
            G.main_iteration()
        snap = Gdk.pixbuf_get_from_window(
            window.get_window(),
            0,
            0,
            window.get_allocated_width(),
            window.get_allocated_height(),
        )
        snap.savev(str(BASE / "window.png"), "png", [], [])
        GLib.timeout_add(150, accept)
        window.submit.clicked()
        assert window.selected
        saved = E.load(window.selected)
        assert saved["first_due"] == __import__("math").ceil(
            saved["created"] + E.hours(0.05)
        )
        assert saved["parallel"] == 2 and len(saved["targets"]) == 3
        tree = window.table
        sel = tree.get_selection()
        sel.unselect_all()
        assert not any(b.get_sensitive() for b in window.buttons.values())
        print("PASS GUI 未选择时四个控制按钮全部禁用", flush=True)
        tree.expand_all()
        path = lambda x: G.TreePath.new_from_string(x)
        window.toggle_plan(path("0:1"))
        window.toggle_plan(path("0:2"))
        window.reload_plans()
        assert (
            len(window.targets_selected()) == 2
            and not window.buttons["stop"].get_sensitive()
        )
        assert window.buttons["cancel"].get_sensitive()
        print("PASS GUI 多选刷新及等待状态按钮", flush=True)
        window.toggle_plan(path("0"))
        assert len(window.targets_selected()) == 3
        seen = []

        def confirm(title, msg, action=None):
            seen.append(msg)
            return False

        window.dialog = confirm
        window.lock_view()
        assert (
            "无人值守预检" in seen[-1]
            and "原生写锁" in seen[-1]
            and "管理器锁" in seen[-1]
        )
        print("PASS GUI 展开会话锁详情及预检", flush=True)
        window.buttons["finish"].clicked()
        assert seen and all(sid in seen[-1] for sid in saved["targets"])
        print("PASS GUI 整批确认全部列出，返回不提交", flush=True)
        window.toggle_plan(path("0:1"))
        assert len(window.targets_selected()) == 2
        while G.events_pending():
            G.main_iteration()
        snap = Gdk.pixbuf_get_from_window(
            window.get_window(),
            0,
            0,
            window.get_allocated_width(),
            window.get_allocated_height(),
        )
        snap.savev(str(BASE / "management.png"), "png", [], [])
        window.dialog = lambda *args: True
        window.buttons["cancel"].clicked()
        window.reload_plans()
        assert sum(t["pending"] for t in E.load(saved["id"])["targets"].values()) == 1
        assert (
            window.buttons["restore"].get_sensitive()
            and not window.buttons["stop"].get_sensitive()
        )
        print("PASS GUI 精确取消两个会话，保留另一个", flush=True)
        E.cancel(saved["id"])
        window.stack.set_visible_child_name("setup")
        window.toggle("0")
        window.wait.set_value(0.002)
        window.submit.clicked()
        window.unattended = window.selected
        assert window.unattended != saved["id"]
        print("GUI batch", window.selected, "closed", time.time(), flush=True)
        window.destroy()
        return False

    GLib.timeout_add(700, go)
    G.main()
    assert window.selected
    assert not G.Window.list_toplevels() or not window.get_visible()
    deadline = time.time() + 32
    while E.load(window.unattended)["status"] in E.ACTIVE and time.time() < deadline:
        time.sleep(0.2)
    saved = E.load(window.unattended)
    assert (
        saved["status"] == "续跑成功"
        and next(iter(saved["targets"].values()))["count"] == 1
    )
    print("PASS GUI 关闭后真实用户定时器在隔离目录完成一次有效续跑", flush=True)
