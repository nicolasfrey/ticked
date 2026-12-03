# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Main window: lists sidebar, task list with quick add, task detail."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from gi.repository import Adw, Gio, GLib, Gtk

from .. import settings
from ..i18n import C_, _
from ..models import local_zone
from ..sync import SyncReport
from ..tasks import ALL, IMPORTANT, NEXT_7, NEXT_30, PLANNED, SEARCH, SMART_VIEWS, TODAY, TaskService
from ..when import parse_quick_add
from .background import describe_error, run_in_background
from .detail import TaskDetail
from .list_completion import ListCompletion
from .rows import SidebarRow, TaskRow, describe_day

LIST_ICONS = {"defaultList": "view-list-symbolic", "flaggedEmails": "mail-mark-important-symbolic"}
TODAY_ID, IMPORTANT_ID, PLANNED_ID, ALL_ID, SEARCH_ID = TODAY, IMPORTANT, PLANNED, ALL, SEARCH


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, on_edit, on_sync_now, on_sign_in) -> None:
        super().__init__(application=app, title="Ticked", default_width=1150, default_height=720)
        self.tasks: TaskService | None = None  # the account shown; set by show_account()
        self.zone = local_zone()
        self.prefs = settings.load()
        self._on_edit = on_edit
        self._on_sync_now = on_sync_now
        self._on_sign_in = on_sign_in
        self.current = TODAY_ID
        self._refreshing = False
        self._install_actions()
        style = Adw.StyleManager.get_default()  # badge colours are baked into the rows: redraw on a theme change
        for prop in ("notify::dark", "notify::accent-color-rgba"):
            style.connect(prop, lambda *_a: self.refresh() if self.tasks else None)

        self.toasts = Adw.ToastOverlay()
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.toasts.set_child(self.stack)
        self.set_content(self.toasts)

        # --- sign-in page
        sign_in = Adw.StatusPage(
            icon_name="object-select-symbolic",
            title="Ticked",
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
        self.sidebar_list.set_header_func(self._sidebar_header)
        sidebar_header = Adw.HeaderBar()
        # which account is shown, and the others: one account at a time
        self.account_button = Gtk.MenuButton(always_show_arrow=True, tooltip_text=_("Accounts"))
        self.account_button.add_css_class("flat")
        sidebar_header.set_title_widget(self.account_button)
        new_list = Gtk.Button(icon_name="list-add-symbolic", tooltip_text=_("New list"))
        new_list.connect("clicked", lambda _b: self._ask_name(_("New list"), "", _("Create"), self._create_list))
        sidebar_header.pack_start(new_list)
        sidebar_header.pack_end(
            Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=self._main_menu(), tooltip_text=_("Main menu"))
        )
        self.search = Gtk.SearchEntry(placeholder_text=_("Search"), margin_start=8, margin_end=8, margin_bottom=6)
        self.search.connect("search-changed", self._on_search)
        sidebar_view = Adw.ToolbarView()
        sidebar_view.add_top_bar(sidebar_header)
        sidebar_view.add_top_bar(self.search)
        sidebar_view.set_content(Gtk.ScrolledWindow(child=self.sidebar_list, vexpand=True))
        sidebar_page = Adw.NavigationPage(title=_("Lists"), child=sidebar_view)

        # --- task list
        content_header = Adw.HeaderBar()
        self.offline_icon = Gtk.Image(
            icon_name="network-offline-symbolic", visible=False, tooltip_text=_("Offline: changes will be sent later")
        )
        self.problem_icon = Gtk.Image(icon_name="dialog-error-symbolic", visible=False)
        self.problem_icon.add_css_class("error")
        self.failed_button = Gtk.MenuButton(
            icon_name="dialog-warning-symbolic", visible=False, tooltip_text=_("Some changes were refused")
        )
        self.failed_button.add_css_class("flat")
        self.failed_button.add_css_class("warning")
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text=_("Sync now (Ctrl+R)"))
        refresh.add_css_class("flat")
        refresh.connect("clicked", lambda _b: on_sync_now())
        # the spinner takes the refresh button's place: the icons beside it never move
        self.sync_state = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.sync_state.add_named(refresh, "idle")
        spinner = Adw.Spinner(width_request=16, height_request=16, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.sync_state.add_named(spinner, "syncing")  # an icon's size, not the button's
        for widget in (self.sync_state, self.offline_icon, self.problem_icon, self.failed_button):
            content_header.pack_end(widget)

        self.new_task = Gtk.Entry(
            placeholder_text=_("Add a task — e.g. “Call Paul tomorrow 9am #work !”"),
            primary_icon_name="list-add-symbolic",
        )
        self.new_task.connect("activate", self._add_task)
        self.new_task.connect("changed", self._preview_task)
        self._list_completion = ListCompletion(self.new_task, self._list_names)
        self.preview = Gtk.Label(xalign=0, margin_start=12, visible=False)
        self.preview.add_css_class("dim-label")
        self.preview.add_css_class("caption")

        # no GTK selection: it follows the keyboard focus and lit the first row after a refresh
        self.task_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, margin_top=12)
        self.task_list.add_css_class("boxed-list")
        self.task_list.connect("row-activated", self._on_task_activated)
        # an empty boxed list still draws its frame (a stray line): hide it and say so instead
        self.nothing = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=36, visible=False)
        self.nothing.add_css_class("dim-label")
        self.nothing.append(Gtk.Image(icon_name="object-select-symbolic", pixel_size=48))
        nothing_label = Gtk.Label(label=_("Nothing to do"))
        nothing_label.add_css_class("title-3")
        self.nothing.append(nothing_label)
        self.done_expander = Gtk.Expander(label=_("Completed"), margin_top=18)
        self.done_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, margin_top=6)
        self.done_list.add_css_class("boxed-list")
        self.done_list.connect("row-activated", self._on_task_activated)
        self.done_expander.set_child(self.done_list)
        self.done_expander.connect("notify::expanded", lambda *_a: (self._fill_done(), self._mark_open_task()))

        # one column, one width: the entry and the lists line up
        column = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=4,
            margin_top=12,
            margin_bottom=24,
            margin_start=18,
            margin_end=18,
        )
        for widget in (self.new_task, self.preview, self.task_list, self.nothing, self.done_expander):
            column.append(widget)
        tasks_view = Adw.ToolbarView()
        tasks_view.add_top_bar(content_header)
        tasks_view.set_content(Gtk.ScrolledWindow(child=column, vexpand=True))  # full width
        # a click on empty space (not a task, the entry or a button) hides the details
        outside = Gtk.GestureClick(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        outside.connect("pressed", self._on_tasks_pressed)
        tasks_view.add_controller(outside)

        # --- detail, as an overlay sidebar on the end side
        self.detail = TaskDetail(
            None, self.zone, self._changed, self._close_detail, self.toast_undo, lambda: self.prefs
        )
        self.detail_split = Adw.OverlaySplitView(
            sidebar_position=Gtk.PackType.END, show_sidebar=False, min_sidebar_width=360, max_sidebar_width=460
        )
        self.detail_split.set_content(tasks_view)
        self.detail_split.set_sidebar(self.detail)
        self.content_page = Adw.NavigationPage(title=_("Today"), child=self.detail_split)

        self.split = Adw.NavigationSplitView(sidebar=sidebar_page, content=self.content_page)
        self.stack.add_named(self.split, "main")

        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 760sp"))
        narrow.add_setter(self.split, "collapsed", True)
        narrow.add_setter(self.detail_split, "collapsed", True)
        self.add_breakpoint(narrow)

    # --- menus and actions ----------------------------------------------------------------------------

    def _install_actions(self) -> None:
        for name, handler in (("rename-list", self._rename_list_dialog), ("delete-list", self._delete_list_dialog)):
            action = Gio.SimpleAction.new(name, GLib.VariantType.new("s"))
            action.connect("activate", lambda _a, param, h=handler: h(param.get_string()))
            self.add_action(action)

    def _main_menu(self) -> Gio.Menu:
        menu = Gio.Menu()
        # one section per kind of action: data, application, leaving (accounts: the selector above)
        for items in (
            [(_("Sync now"), "app.sync")],
            [(_("Preferences"), "app.preferences"), (_("About Ticked"), "app.about")],
            [(_("Quit"), "app.quit")],
        ):
            section = Gio.Menu()
            for label, action in items:
                section.append(label, action)
            menu.append_section(None, section)
        return menu

    def _list_menu(self, list_id: str) -> Gio.Menu:
        menu = Gio.Menu()
        for label, action in ((_("Rename list…"), "win.rename-list"), (_("Delete list…"), "win.delete-list")):
            item = Gio.MenuItem.new(label, None)
            item.set_action_and_target_value(action, GLib.Variant.new_string(list_id))
            menu.append_item(item)
        return menu

    # --- pages and feedback ---------------------------------------------------------------------------

    def show_sign_in(self, busy: bool = False) -> None:
        self.sign_in_button.set_sensitive(not busy)
        self.sign_in_button.set_label(_("Waiting for the browser…") if busy else _("Sign in with Microsoft"))
        self.stack.set_visible_child_name("sign-in")

    def show_main(self) -> None:
        self.stack.set_visible_child_name("main")
        self.refresh()

    def show_account(self, tasks: TaskService, username: str, accounts_menu: Gio.MenuModel) -> None:
        """Show one account: its lists and tasks; the selector lists the others."""
        switched = tasks is not self.tasks
        self.tasks = tasks
        self.detail.tasks = tasks
        label = Gtk.Label(label=username, ellipsize=3, max_width_chars=22)
        label.add_css_class("heading")
        self.account_button.set_child(label)
        self.account_button.set_menu_model(accounts_menu)
        if switched:
            self.current = TODAY_ID
            self._close_detail()
            self._show_refused()
        self.show_main()

    def toast(self, text: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=text, timeout=4, use_markup=False))

    def toast_undo(self, text: str, undo: Callable[[], None], commit: Callable[[], None]) -> None:
        toast = Adw.Toast(title=text, button_label=_("Undo"), timeout=5, use_markup=False)
        state = {"undone": False}

        def on_undo(_toast: Adw.Toast) -> None:
            state["undone"] = True
            undo()

        def on_dismissed(_toast: Adw.Toast) -> None:
            if not state["undone"]:
                commit()

        toast.connect("button-clicked", on_undo)
        toast.connect("dismissed", on_dismissed)
        self.toasts.add_toast(toast)

    def sync_started(self) -> None:
        self.sync_state.set_visible_child_name("syncing")

    def sync_finished(self, report: SyncReport) -> None:
        self.sync_state.set_visible_child_name("idle")
        self.offline_icon.set_visible(report.offline)
        # a sync that could not finish says so (until a later one goes through)
        self.problem_icon.set_visible(bool(report.problem) and not report.offline)
        if report.problem:
            self.problem_icon.set_tooltip_text(_("Sync problem: {error}").format(error=report.problem))
        self._show_refused()
        self.refresh()

    def _show_refused(self) -> None:
        """The warning button lists the tasks whose changes the server refused, each with Retry and Abandon."""
        refused = self.tasks.refused()
        self.failed_button.set_visible(bool(refused))
        if not refused:
            self.failed_button.set_popover(None)
            return
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=6, margin_bottom=6)
        header = Gtk.Box(spacing=8)
        icon = Gtk.Image(icon_name="dialog-warning-symbolic", pixel_size=20, valign=Gtk.Align.START)
        icon.add_css_class("warning")
        header.append(icon)
        intro = Gtk.Label(label=_("Microsoft refused these changes; they are kept here."), xalign=0, wrap=True)
        intro.set_max_width_chars(38)
        header.append(intro)
        box.append(header)
        for item in refused:
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            row.add_css_class("card")
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=10, margin_bottom=10)
            inner.set_margin_start(12)
            inner.set_margin_end(12)
            row.append(inner)
            title = Gtk.Label(label=item.title or _("Untitled task"), xalign=0, wrap=True, max_width_chars=38)
            title.add_css_class("heading")
            error = Gtk.Label(label=item.error, xalign=0, wrap=True, max_width_chars=38)
            error.add_css_class("error")
            error.add_css_class("caption")
            buttons = Gtk.Box(spacing=6, halign=Gtk.Align.END)
            retry = Gtk.Button(label=_("Retry"))
            retry.add_css_class("suggested-action")
            retry.connect("clicked", lambda _b, task_id=item.task_id: self._retry_refused(task_id))
            abandon = Gtk.Button(label=_("Abandon"))
            abandon.add_css_class("destructive-action")
            abandon.connect("clicked", lambda _b, task_id=item.task_id: self._abandon_refused(task_id))
            buttons.append(retry)
            buttons.append(abandon)
            for widget in (title, error, buttons):
                inner.append(widget)
            box.append(row)
        scroller = Gtk.ScrolledWindow(child=box, propagate_natural_height=True, max_content_height=420)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.failed_button.set_popover(Gtk.Popover(child=scroller))

    def _retry_refused(self, task_id: str) -> None:
        self.failed_button.popdown()
        self.tasks.retry_refused(task_id)
        self._on_sync_now()

    def _abandon_refused(self, task_id: str) -> None:
        self.failed_button.popdown()
        dialog = Adw.AlertDialog(
            heading=_("Abandon these changes?"),
            body=_("The task goes back to the version saved by Microsoft; your changes are lost."),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("abandon", _("Abandon"))
        dialog.set_response_appearance("abandon", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_dialog, response: str) -> None:
            if response == "abandon":
                self.tasks.abandon_refused(task_id)
                self._show_refused()
                self.refresh()
                self._on_sync_now()

        dialog.connect("response", on_response)
        dialog.present(self)

    # --- refresh --------------------------------------------------------------------------------------

    def _visible_lists(self):
        show_flagged = self.prefs.get("show_flagged_emails", False)
        return self.tasks.lists(include_flagged=show_flagged)

    def refresh(self) -> None:
        if self.tasks is None:
            return
        self.detail.follow()
        self._refreshing = True
        try:
            self._fill_sidebar()
            self._fill_tasks()
            if self.detail_split.get_show_sidebar() and not self.detail.reload():
                self._close_detail()  # the task is gone (deleted here, elsewhere, or by a sync)
            self._mark_open_task()
        finally:
            self._refreshing = False

    def _fill_sidebar(self) -> None:
        self.sidebar_list.remove_all()
        now = datetime.now(self.zone)
        titles = self._view_titles()
        views = (
            (TODAY_ID, "weather-clear-symbolic"),
            (IMPORTANT_ID, "starred-symbolic"),
            (NEXT_7, "media-seek-forward-symbolic"),
            (NEXT_30, "media-skip-forward-symbolic"),
            (PLANNED_ID, "x-office-calendar-symbolic"),
            (ALL_ID, "view-list-bullet-symbolic"),
        )
        selected = None
        for view_id, icon in views:
            count = len(self.tasks.view(view_id, now))
            if view_id in (NEXT_7, NEXT_30) and not count and view_id != self.current:
                continue  # nothing due in that window: no row
            label = titles[view_id]
            row = SidebarRow(view_id, label, icon, count)
            self.sidebar_list.append(row)
            if selected is None or view_id == self.current:
                selected = row

        for todo_list in self._visible_lists():
            icon = LIST_ICONS.get(todo_list.wellknown_name, "view-list-bullet-symbolic")
            menu = self._list_menu(todo_list.id) if todo_list.wellknown_name == "none" else None
            row = SidebarRow(todo_list.id, todo_list.name, icon, len(self.tasks.tasks(todo_list.id)), menu)
            self.sidebar_list.append(row)
            if todo_list.id == self.current:
                selected = row
        if self.current == SEARCH_ID:
            self.sidebar_list.unselect_all()
            return
        self.sidebar_list.select_row(selected)
        self.current = selected.item_id

    @staticmethod
    def _sidebar_header(row: Gtk.ListBoxRow, before: Gtk.ListBoxRow | None) -> None:
        """A thin line between the computed views and the real lists."""
        first_list = (
            before is not None
            and getattr(before, "item_id", "") in SMART_VIEWS
            and getattr(row, "item_id", "") not in SMART_VIEWS
        )
        row.set_header(
            Gtk.Separator(margin_top=6, margin_bottom=6, margin_start=12, margin_end=12) if first_list else None
        )

    def _row(self, task, list_id, now, list_name=None) -> TaskRow:
        return TaskRow(task, list_id, self.zone, now, self._toggle_done, self._toggle_important, list_name)

    def _current_wellknown(self) -> str:
        return next((item.wellknown_name for item in self.tasks.lists() if item.id == self.current), "none")

    @staticmethod
    def _view_titles() -> dict[str, str]:
        return {
            TODAY_ID: _("Today"),
            IMPORTANT_ID: C_("view", "Important"),
            NEXT_7: _("Next 7 days"),
            NEXT_30: _("Next 30 days"),
            PLANNED_ID: _("Planned"),
            ALL_ID: _("All"),
            SEARCH_ID: _("Search"),
        }

    def _fill_tasks(self) -> None:
        now = datetime.now(self.zone)
        self.task_list.remove_all()
        views = self._view_titles()
        if self.current in views:
            self.content_page.set_title(views[self.current])
            for list_id, task in self.tasks.view(self.current, now, self.search.get_text()):
                self.task_list.append(self._row(task, list_id, now, self.tasks.list_name(list_id)))
            self.done_expander.set_visible(False)
        else:
            self.content_page.set_title(self.tasks.list_name(self.current) or "")
            for task in self.tasks.tasks(self.current):
                self.task_list.append(self._row(task, self.current, now))
            self.done_expander.set_visible(True)
            self._fill_done()
        empty = self.task_list.get_first_child() is None
        self.task_list.set_visible(not empty)
        self.nothing.set_visible(empty)

    def _fill_done(self) -> None:
        self.done_list.remove_all()
        if self.current in SMART_VIEWS or self.current == SEARCH_ID:
            return
        done = [task for task in self.tasks.tasks(self.current, include_done=True) if task.done]
        self.done_expander.set_label(_("Completed ({count})").format(count=len(done)))
        if not self.done_expander.get_expanded():
            return
        done.sort(key=lambda task: task.completed or datetime.min.replace(tzinfo=self.zone), reverse=True)
        now = datetime.now(self.zone)
        for task in done[:200]:  # newest first; older ones are rarely useful
            self.done_list.append(self._row(task, self.current, now))

    # --- task events ----------------------------------------------------------------------------------

    def _on_search(self, entry: Gtk.SearchEntry) -> None:
        if entry.get_text().strip():
            self.current = SEARCH_ID
            self.sidebar_list.unselect_all()
        elif self.current == SEARCH_ID:
            self.current = TODAY_ID
        self.refresh()
        self.split.set_show_content(True)

    def _on_list_selected(self, _box: Gtk.ListBox, row: SidebarRow | None) -> None:
        if row is None or self._refreshing or not isinstance(row, SidebarRow):
            return
        if row.item_id == self.current and not self.search.get_text():
            # the same list again: GTK re-selects it when the rebuilt sidebar had the focus; keep the open task
            self.split.set_show_content(True)
            return
        if self.search.get_text():
            self.search.set_text("")
        self.current = row.item_id
        self._close_detail()
        self._fill_tasks()
        self._preview_task(self.new_task)
        self.split.set_show_content(True)

    def _on_task_activated(self, _box: Gtk.ListBox, row: TaskRow) -> None:
        if self.detail_split.get_show_sidebar() and self.detail.task_id == row.task_id:
            self._close_detail()  # second click on the open task: hide the details
            return
        self.detail.show_task(row.task_id)
        self.detail_split.set_show_sidebar(True)
        self._mark_open_task()

    def _mark_open_task(self) -> None:
        """Highlight the task shown in the detail pane, in whichever list holds it."""
        open_id = self.detail.task_id if self.detail_split.get_show_sidebar() else None
        for box in (self.task_list, self.done_list):
            row = box.get_first_child()
            while row is not None:
                if isinstance(row, TaskRow):
                    if row.task_id == open_id:
                        row.add_css_class("open-task")
                    else:
                        row.remove_css_class("open-task")
                row = row.get_next_sibling()

    def _on_tasks_pressed(self, gesture: Gtk.GestureClick, _n: int, x: float, y: float) -> None:
        if not self.detail_split.get_show_sidebar() or self.detail_split.get_collapsed():
            return  # collapsed: the overlay already closes on an outside click
        widget = gesture.get_widget().pick(x, y, Gtk.PickFlags.DEFAULT)
        if widget is not None and not _is_interactive(widget):
            self._close_detail()

    def _close_detail(self) -> None:
        self.detail.save_pending()  # a note being typed is saved before the pane lets go of its task
        self.detail.task_id = None
        self.detail_split.set_show_sidebar(False)
        self._mark_open_task()

    def _changed(self) -> None:
        self._on_edit()
        self.refresh()

    def _toggle_done(self, task_id: str, done: bool) -> None:
        if self._refreshing:
            return
        self.tasks.set_done(task_id, done)
        if done:
            self.toast(_("Task completed"))
        self._changed()

    def _toggle_important(self, task_id: str, important: bool) -> None:
        if not self._refreshing:
            self.tasks.set_important(task_id, important)
            self._changed()

    # --- quick add ------------------------------------------------------------------------------------

    def _list_names(self) -> dict[str, str]:
        return {item.id: item.name for item in self.tasks.lists(include_flagged=False)} if self.tasks else {}

    def _parse(self, text: str):
        return parse_quick_add(text, datetime.now(self.zone), self._list_names(), self.prefs.get("times"))

    def _preview_task(self, entry: Gtk.Entry) -> None:
        text = entry.get_text().strip()
        if not text:
            self.preview.set_visible(False)
            return
        parsed = self._parse(text)
        today = datetime.now(self.zone).date()
        list_id, due, important = self.tasks.placement(parsed, self.current, today)
        parts = [f"« {parsed.title} »"]
        if due:
            parts.append(_("due {day}").format(day=describe_day(due, today)))
        if parsed.reminder:
            parts.append("⏰ " + f"{describe_day(parsed.reminder.date(), today)} {parsed.reminder.strftime('%H:%M')}")
        if important:
            parts.append("★")
        if list_id and (parsed.list_id or self.current in SMART_VIEWS):
            parts.append("→ " + (self.tasks.list_name(list_id) or ""))
        self.preview.set_label("  ·  ".join(parts))
        self.preview.set_visible(True)

    def _add_task(self, entry: Gtk.Entry) -> None:
        text = entry.get_text().strip()
        if not text:
            return
        placed = self.tasks.quick_add(self._parse(text), self.current, datetime.now(self.zone).date())
        if placed is None:
            self.toast(_("No list yet: sync first"))
            return
        task_id, list_id = placed.task_id, placed.list_id
        entry.set_text("")
        if list_id != self.current and self.current not in SMART_VIEWS:
            self.toast(_("Added to {list}").format(list=self.tasks.list_name(list_id)))
        self._changed()
        # open it at once, ready to add steps, a note, a reminder…
        self.detail.show_task(task_id, focus_title=True)
        self.detail_split.set_show_sidebar(True)
        self._mark_open_task()

    def show_task(self, task_id: str) -> None:
        """From a notification: show the task in its list."""
        task_id = self.tasks.current_id(task_id)
        list_id = self.tasks.list_of(task_id)
        if not list_id:
            return
        self.current = list_id
        self.refresh()
        self.detail.show_task(task_id)
        self.detail_split.set_show_sidebar(True)
        self.split.set_show_content(True)
        self._mark_open_task()

    def reload_prefs(self) -> None:
        self.prefs = settings.load()
        self.refresh()

    # --- lists ----------------------------------------------------------------------------------------

    def _ask_name(self, heading: str, initial: str, action_label: str, then: Callable[[str], None]) -> None:
        dialog = Adw.AlertDialog(heading=heading)
        entry = Gtk.Entry(text=initial, activates_default=True)
        dialog.set_extra_child(entry)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("ok", action_label)
        dialog.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("ok")

        def on_response(_dialog, response: str) -> None:
            name = entry.get_text().strip()
            if response == "ok" and name:
                then(name)

        dialog.connect("response", on_response)
        dialog.present(self)
        entry.grab_focus()

    def _online(self, work: Callable[[], object], done: Callable[[object], None], failure: str) -> None:
        """List changes need the server at once: run them off the UI thread."""
        run_in_background(
            work,
            lambda result: (done(result), self.refresh()),
            lambda exc: self.toast(f"{failure} : {describe_error(exc)}"),
        )

    def _create_list(self, name: str) -> None:
        def done(todo_list) -> None:
            self.current = todo_list.id

        self._online(lambda: self.tasks.create_list(name), done, _("Could not create the list"))

    def _rename_list_dialog(self, list_id: str) -> None:
        self._ask_name(
            _("Rename list"),
            self.tasks.list_name(list_id) or "",
            _("Rename"),
            lambda name: self._online(
                lambda: self.tasks.rename_list(list_id, name), lambda _r: None, _("Could not rename the list")
            ),
        )

    def _delete_list_dialog(self, list_id: str) -> None:
        name = self.tasks.list_name(list_id) or ""
        count = self.tasks.task_count(list_id)
        dialog = Adw.AlertDialog(
            heading=_("Delete “{name}”?").format(name=name),
            body=_("Its {count} tasks will be deleted on all your devices.").format(count=count),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_dialog, response: str) -> None:
            if response == "delete":

                def done(_result) -> None:
                    if self.current == list_id:
                        self.current = TODAY_ID

                self._online(lambda: self.tasks.delete_list(list_id), done, _("Could not delete the list"))

        dialog.connect("response", on_response)
        dialog.present(self)


_INTERACTIVE = (Gtk.ListBoxRow, Gtk.Editable, Gtk.Button, Gtk.MenuButton, Gtk.Expander, Gtk.Scrollbar)


def _is_interactive(widget: Gtk.Widget) -> bool:
    """Whether a click on this widget does something of its own (open a task, type, press a button)."""
    while widget is not None:
        if isinstance(widget, _INTERACTIVE):
            return True
        widget = widget.get_parent()
    return False
