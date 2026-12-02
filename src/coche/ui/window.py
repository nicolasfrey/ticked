"""Main window: lists sidebar, task list, task detail."""

from __future__ import annotations

from datetime import datetime, timedelta
from gettext import gettext as _

from gi.repository import Adw, Gtk

from ..models import due_payload, local_zone
from ..sync import SyncEngine, SyncReport
from .detail import TaskDetail
from .rows import TODAY_ID, SidebarRow, TaskRow

LIST_ICONS = {"defaultList": "view-list-symbolic", "flaggedEmails": "mail-mark-important-symbolic"}


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, engine: SyncEngine, on_edit, on_sync_now, on_sign_in) -> None:
        super().__init__(application=app, title="Coche", default_width=1150, default_height=720)
        self.engine = engine
        self.store = engine.store
        self.zone = local_zone()
        self._on_edit = on_edit
        self._on_sign_in = on_sign_in
        self.current = TODAY_ID
        self._refreshing = False

        self.toasts = Adw.ToastOverlay()
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.toasts.set_child(self.stack)
        self.set_content(self.toasts)

        # --- sign-in page
        sign_in = Adw.StatusPage(
            icon_name="object-select-symbolic",
            title=_("Coche"),
            description=_("Your Microsoft To Do tasks on Linux.\nSign in with your personal Microsoft account."),
        )
        self.sign_in_button = Gtk.Button(label=_("Sign in with Microsoft"), halign=Gtk.Align.CENTER)
        self.sign_in_button.add_css_class("pill")
        self.sign_in_button.add_css_class("suggested-action")
        self.sign_in_button.connect("clicked", lambda _b: self._on_sign_in())
        sign_in.set_child(self.sign_in_button)
        sign_in_view = Adw.ToolbarView()
        sign_in_view.add_top_bar(Adw.HeaderBar())
        sign_in_view.set_content(sign_in)
        self.stack.add_named(sign_in_view, "sign-in")

        # --- sidebar
        self.sidebar_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.sidebar_list.add_css_class("navigation-sidebar")
        self.sidebar_list.connect("row-selected", self._on_list_selected)
        sidebar_view = Adw.ToolbarView()
        sidebar_header = Adw.HeaderBar()
        menu = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=self._menu())
        sidebar_header.pack_end(menu)
        sidebar_view.add_top_bar(sidebar_header)
        sidebar_view.set_content(Gtk.ScrolledWindow(child=self.sidebar_list, vexpand=True))
        sidebar_page = Adw.NavigationPage(title=_("Lists"), child=sidebar_view)

        # --- task list
        self.content_header = Adw.HeaderBar()
        self.sync_spinner = Adw.Spinner(visible=False)
        self.offline_icon = Gtk.Image(icon_name="network-offline-symbolic", visible=False,
                                      tooltip_text=_("Offline: changes will be sent later"))
        self.failed_button = Gtk.MenuButton(icon_name="dialog-warning-symbolic", visible=False,
                                            tooltip_text=_("Some changes were refused"))
        self.failed_button.add_css_class("flat")
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text=_("Sync now"))
        refresh.connect("clicked", lambda _b: on_sync_now())
        for widget in (refresh, self.sync_spinner, self.offline_icon, self.failed_button):
            self.content_header.pack_end(widget)

        self.new_task = Gtk.Entry(placeholder_text=_("Add a task"), hexpand=True,
                                  primary_icon_name="list-add-symbolic", margin_start=12, margin_end=12,
                                  margin_top=6, margin_bottom=6)
        self.new_task.connect("activate", self._add_task)

        self.task_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.task_list.add_css_class("boxed-list")
        self.task_list.connect("row-activated", self._on_task_activated)
        self.task_list.set_placeholder(Adw.StatusPage(icon_name="object-select-symbolic", title=_("All done")))
        self.done_expander = Gtk.Expander(label=_("Completed"), margin_top=12)
        self.done_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, margin_top=6)
        self.done_list.add_css_class("boxed-list")
        self.done_list.connect("row-activated", self._on_task_activated)
        self.done_expander.set_child(self.done_list)
        self.done_expander.connect("notify::expanded", lambda *_a: self._fill_done())

        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_start=12, margin_end=12, margin_bottom=24)
        column.append(self.task_list)
        column.append(self.done_expander)
        clamp = Adw.Clamp(child=column, maximum_size=900)
        tasks_view = Adw.ToolbarView()
        tasks_view.add_top_bar(self.content_header)
        tasks_view.add_top_bar(self.new_task)
        tasks_view.set_content(Gtk.ScrolledWindow(child=clamp, vexpand=True))

        # --- detail, as an overlay sidebar on the end side
        self.detail = TaskDetail(engine, self.zone, self._changed, self._close_detail)
        self.detail_split = Adw.OverlaySplitView(sidebar_position=Gtk.PackType.END, show_sidebar=False,
                                                 min_sidebar_width=340, max_sidebar_width=440)
        self.detail_split.set_content(tasks_view)
        self.detail_split.set_sidebar(self.detail)
        self.content_page = Adw.NavigationPage(title=_("Today"), child=self.detail_split)

        self.split = Adw.NavigationSplitView(sidebar=sidebar_page, content=self.content_page)
        self.stack.add_named(self.split, "main")

        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 760sp"))
        narrow.add_setter(self.split, "collapsed", True)
        narrow.add_setter(self.detail_split, "collapsed", True)
        self.add_breakpoint(narrow)

    def _menu(self):
        from gi.repository import Gio

        menu = Gio.Menu()
        menu.append(_("Sync now"), "app.sync")
        menu.append(_("Sign out"), "app.sign-out")
        menu.append(_("About Coche"), "app.about")
        return menu

    # --- pages ----------------------------------------------------------------------------------------

    def show_sign_in(self, busy: bool = False) -> None:
        self.sign_in_button.set_sensitive(not busy)
        self.sign_in_button.set_label(_("Waiting for the browser…") if busy else _("Sign in with Microsoft"))
        self.stack.set_visible_child_name("sign-in")

    def show_main(self) -> None:
        self.stack.set_visible_child_name("main")
        self.refresh()

    def toast(self, text: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=text, timeout=4))

    # --- sync feedback --------------------------------------------------------------------------------

    def sync_started(self) -> None:
        self.sync_spinner.set_visible(True)

    def sync_finished(self, report: SyncReport) -> None:
        self.sync_spinner.set_visible(False)
        self.offline_icon.set_visible(report.offline)
        failed = self.store.failed()
        self.failed_button.set_visible(bool(failed))
        if failed:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=8, margin_bottom=8,
                          margin_start=8, margin_end=8)
            for entry in failed[-10:]:
                box.append(Gtk.Label(label=f"{entry.op}: {entry.last_error}", xalign=0, wrap=True, max_width_chars=50))
            self.failed_button.set_popover(Gtk.Popover(child=box))
        self.refresh()

    # --- refresh --------------------------------------------------------------------------------------

    def refresh(self) -> None:
        self._refreshing = True
        try:
            self._fill_sidebar()
            self._fill_tasks()
            if self.detail.task_id and not self.detail.reload():
                self._close_detail()
        finally:
            self._refreshing = False

    def _fill_sidebar(self) -> None:
        self.sidebar_list.remove_all()
        now = datetime.now(self.zone)
        today_row = SidebarRow(TODAY_ID, _("Today"), "weather-clear-symbolic", len(self.store.today(now, self.zone)))
        self.sidebar_list.append(today_row)
        selected = today_row
        for todo_list in self.store.lists():
            row = SidebarRow(todo_list.id, todo_list.name, LIST_ICONS.get(todo_list.wellknown_name,
                             "view-list-bullet-symbolic"), len(self.store.tasks(todo_list.id)))
            self.sidebar_list.append(row)
            if todo_list.id == self.current:
                selected = row
        self.sidebar_list.select_row(selected)
        self.current = selected.item_id

    def _row(self, task, list_id, now, list_name=None) -> TaskRow:
        return TaskRow(task, list_id, self.zone, now, self._toggle_done, self._toggle_important, list_name)

    def _fill_tasks(self) -> None:
        now = datetime.now(self.zone)
        self.task_list.remove_all()
        if self.current == TODAY_ID:
            self.content_page.set_title(_("Today"))
            for list_id, task in self.store.today(now, self.zone):
                self.task_list.append(self._row(task, list_id, now, self.store.list_name(list_id)))
            self.done_expander.set_visible(False)
        else:
            self.content_page.set_title(self.store.list_name(self.current) or "")
            for task in self.store.tasks(self.current):
                self.task_list.append(self._row(task, self.current, now))
            self.done_expander.set_visible(True)
            self._fill_done()

    def _fill_done(self) -> None:
        self.done_list.remove_all()
        if self.current == TODAY_ID:
            return
        done = [task for task in self.store.tasks(self.current, include_done=True) if task.done]
        self.done_expander.set_label(_("Completed ({count})").format(count=len(done)))
        if not self.done_expander.get_expanded():
            return
        done.sort(key=lambda task: task.completed or datetime.min.replace(tzinfo=self.zone), reverse=True)
        now = datetime.now(self.zone)
        for task in done[:200]:  # the newest first; older ones are rarely useful
            self.done_list.append(self._row(task, self.current, now))

    # --- events ---------------------------------------------------------------------------------------

    def _on_list_selected(self, _box: Gtk.ListBox, row: SidebarRow | None) -> None:
        if row is None or self._refreshing:
            return
        self.current = row.item_id
        self._close_detail()
        self._fill_tasks()
        self.split.set_show_content(True)

    def _on_task_activated(self, _box: Gtk.ListBox, row: TaskRow) -> None:
        self.detail.show_task(row.task_id)
        self.detail_split.set_show_sidebar(True)

    def _close_detail(self) -> None:
        self.detail.task_id = None
        self.detail_split.set_show_sidebar(False)

    def _changed(self) -> None:
        self._on_edit()
        self.refresh()

    def _toggle_done(self, task_id: str, done: bool) -> None:
        if self._refreshing:
            return
        self.engine.complete_task(task_id, done)
        if done:
            self.toast(_("Task completed"))
        self._changed()

    def _toggle_important(self, task_id: str, important: bool) -> None:
        if not self._refreshing:
            self.engine.update_task(task_id, {"importance": "high" if important else "normal"})
            self._changed()

    def _default_list_id(self) -> str | None:
        lists = self.store.lists()
        default = next((item for item in lists if item.wellknown_name == "defaultList"), None)
        return (default or (lists[0] if lists else None)).id if lists else None

    def _add_task(self, entry: Gtk.Entry) -> None:
        title = entry.get_text().strip()
        if not title:
            return
        payload: dict = {"title": title}
        list_id = self.current
        if self.current == TODAY_ID:  # adding from Today: default list, due today, so it shows up here
            list_id = self._default_list_id()
            payload.update(due_payload(datetime.now(self.zone).date(), self.zone))
        if not list_id:
            self.toast(_("No list yet: sync first"))
            return
        self.engine.add_task(list_id, payload)
        entry.set_text("")
        self._changed()


__all__ = ["MainWindow", "timedelta"]
