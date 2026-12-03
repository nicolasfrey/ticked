# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Icon next to the clock: a StatusNotifierItem spoken over D-Bus with Gio.

GTK 4 has no status icon any more and libayatana-appindicator is GTK 3 only, so the small SNI protocol is implemented
here. On GNOME it needs the AppIndicator extension (shipped by Ubuntu and others). Click = open the window; the icon
switches to its "attention" variant while reminders have fired and are not done.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path

from gi.repository import Gio, GLib

log = logging.getLogger(__name__)

ICON_DIR = str(Path(__file__).resolve().parents[1] / "data" / "icons")
NORMAL_ICON = "ticked-tray"  # blue like the app icon
ATTENTION_ICON = "ticked-tray-attention"
WATCHER = "org.kde.StatusNotifierWatcher"

XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionIconPixmap" type="a(iiay)" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="Activate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="SecondaryActivate">
      <arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/>
    </method>
    <method name="ContextMenu"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="Scroll">
      <arg name="delta" type="i" direction="in"/><arg name="orientation" type="s" direction="in"/>
    </method>
    <signal name="NewIcon"/>
    <signal name="NewAttentionIcon"/>
    <signal name="NewStatus"><arg name="status" type="s"/></signal>
    <signal name="NewToolTip"/>
    <signal name="NewTitle"/>
  </interface>
</node>
"""


MENU_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <method name="GetLayout">
      <arg type="i" name="parentId" direction="in"/><arg type="i" name="recursionDepth" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="u" name="revision" direction="out"/><arg type="(ia{sv}av)" name="layout" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg type="ai" name="ids" direction="in"/><arg type="as" name="propertyNames" direction="in"/>
      <arg type="a(ia{sv})" name="properties" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg type="i" name="id" direction="in"/><arg type="s" name="name" direction="in"/>
      <arg type="v" name="value" direction="out"/>
    </method>
    <method name="Event">
      <arg type="i" name="id" direction="in"/><arg type="s" name="eventId" direction="in"/>
      <arg type="v" name="data" direction="in"/><arg type="u" name="timestamp" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg type="a(isvu)" name="events" direction="in"/><arg type="ai" name="idErrors" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg type="i" name="id" direction="in"/><arg type="b" name="needUpdate" direction="out"/>
    </method>
    <method name="AboutToShowGroup">
      <arg type="ai" name="ids" direction="in"/>
      <arg type="ai" name="updatesNeeded" direction="out"/><arg type="ai" name="idErrors" direction="out"/>
    </method>
    <signal name="ItemsPropertiesUpdated">
      <arg type="a(ia{sv})" name="updatedProps"/><arg type="a(ias)" name="removedProps"/>
    </signal>
    <signal name="LayoutUpdated"><arg type="u" name="revision"/><arg type="i" name="parent"/></signal>
    <signal name="ItemActivationRequested"><arg type="i" name="id"/><arg type="u" name="timestamp"/></signal>
  </interface>
</node>
"""


def _pixmaps(name: str) -> list[tuple[int, int, bytes]]:
    """SNI pixmaps (ARGB32, network byte order) rendered from our SVG: no icon-theme lookup on the panel side,
    which kept showing the plain icon instead of the attention one (02/12/2026)."""
    import gi

    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf

    result = []
    for size in (16, 22, 24, 32, 48):
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_size(str(Path(ICON_DIR) / f"{name}.svg"), size, size)
        if not pixbuf.get_has_alpha():
            pixbuf = pixbuf.add_alpha(False, 0, 0, 0)
        data = pixbuf.get_pixels()
        stride, width, height = pixbuf.get_rowstride(), pixbuf.get_width(), pixbuf.get_height()
        argb = bytearray()
        for y in range(height):
            row = data[y * stride : y * stride + width * 4]
            for x in range(0, width * 4, 4):
                r, g, b, a = row[x : x + 4]
                argb += bytes((a, r, g, b))
        result.append((width, height, bytes(argb)))
    return result


class MenuItem:
    """``label`` None = separator; ``action`` None = disabled (a heading)."""

    def __init__(self, label: str | None, action: Callable[[], None] | None = None) -> None:
        self.label = label
        self.action = action


class TrayIcon:
    PATH = "/StatusNotifierItem"
    MENU_PATH = "/MenuBar"

    def __init__(self, on_activate: Callable[[], None], menu: Callable[[], list[MenuItem]] | None = None) -> None:
        self._on_activate = on_activate
        self._menu_provider = menu or (lambda: [])
        self._items: list[MenuItem] = []
        self._ids: dict[int, MenuItem] = {}
        self._signature: tuple = ()
        self._revision = 1
        self._next_id = 1
        try:
            self._pix = {NORMAL_ICON: _pixmaps(NORMAL_ICON), ATTENTION_ICON: _pixmaps(ATTENTION_ICON)}
        except Exception as exc:  # no pixbuf loader: fall back to icon names
            log.warning("tray pixmaps unavailable: %s", exc)
            self._pix = {}
        self._attention = False
        self._tooltip = ("Ticked", "")
        self._bus: Gio.DBusConnection | None = None
        # a Flatpak may not own this name: there the item registers by object path, the watcher takes our unique name
        self._sandboxed = bool(os.environ.get("FLATPAK_ID"))
        self._name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self._registration = 0
        self._watch = 0

    def start(self) -> None:
        try:
            self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            info = Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0]
            self._registration = self._bus.register_object(self.PATH, info, self._on_call, self._on_get, None)
            menu_info = Gio.DBusNodeInfo.new_for_xml(MENU_XML).interfaces[0]
            self._menu_registration = self._bus.register_object(
                self.MENU_PATH, menu_info, self._on_menu_call, self._on_menu_get, None
            )
            if not self._sandboxed:
                Gio.bus_own_name_on_connection(self._bus, self._name, Gio.BusNameOwnerFlags.NONE, None, None)
            self._watch = Gio.bus_watch_name_on_connection(
                self._bus, WATCHER, Gio.BusNameWatcherFlags.NONE, self._watcher_appeared, None
            )
        except GLib.Error as exc:
            log.warning("no tray icon: %s", exc.message)

    def _watcher_appeared(self, connection: Gio.DBusConnection, _name: str, _owner: str) -> None:
        connection.call(
            WATCHER,
            "/StatusNotifierWatcher",
            WATCHER,
            "RegisterStatusNotifierItem",
            GLib.Variant("(s)", (self.PATH if self._sandboxed else self._name,)),
            None,
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            None,
            None,
        )

    def _on_call(self, _conn, _sender, _path, _iface, method: str, _params, invocation) -> None:
        if method in ("Activate", "SecondaryActivate", "ContextMenu"):
            GLib.idle_add(lambda: (self._on_activate(), False)[1])
        invocation.return_value(None)

    def _on_get(self, _conn, _sender, _path, _iface, prop: str):
        icon = ATTENTION_ICON if self._attention else NORMAL_ICON
        values = {
            "Category": GLib.Variant("s", "ApplicationStatus"),
            "Id": GLib.Variant("s", "ticked"),
            "Title": GLib.Variant("s", "Ticked"),
            "Status": GLib.Variant("s", "NeedsAttention" if self._attention else "Active"),
            "IconName": GLib.Variant("s", "" if self._pix else icon),
            "IconPixmap": GLib.Variant("a(iiay)", self._pix.get(icon, [])),
            "AttentionIconPixmap": GLib.Variant("a(iiay)", self._pix.get(ATTENTION_ICON, [])),
            "AttentionIconName": GLib.Variant("s", "" if self._pix else ATTENTION_ICON),
            "IconThemePath": GLib.Variant("s", ICON_DIR),
            "ToolTip": GLib.Variant("(sa(iiay)ss)", (icon, [], self._tooltip[0], self._tooltip[1])),
            "ItemIsMenu": GLib.Variant("b", False),
            "Menu": GLib.Variant("o", self.MENU_PATH),
        }
        return values.get(prop)

    # --- dbusmenu (right click) ---------------------------------------------------------------------

    def _props(self, index: int, item: MenuItem) -> dict:
        if item.label is None:
            return {"type": GLib.Variant("s", "separator"), "visible": GLib.Variant("b", True)}
        return {
            "type": GLib.Variant("s", "standard"),
            "label": GLib.Variant("s", item.label.replace("_", "__")),
            "enabled": GLib.Variant("b", item.action is not None),
            "visible": GLib.Variant("b", True),
        }

    def _rebuild(self) -> None:
        """Fresh ids each time the content changes: the panel caches items by id, and a reused id kept the
        look of what it was before (a separator showing up greyed with a line, 02/12/2026)."""
        self._items = self._menu_provider()
        self._ids = {}
        for item in self._items:
            self._ids[self._next_id] = item
            self._next_id += 1
        self._signature = tuple((item.label, item.action is not None) for item in self._items)

    def _layout(self) -> GLib.Variant:
        if not self._ids:
            self._rebuild()
        children = [
            GLib.Variant("(ia{sv}av)", (item_id, self._props(0, item), [])) for item_id, item in self._ids.items()
        ]
        root = (0, {"children-display": GLib.Variant("s", "submenu")}, children)
        return GLib.Variant("(u(ia{sv}av))", (self._revision, root))

    def _on_menu_call(self, _conn, _sender, _path, _iface, method: str, params, invocation) -> None:
        if method == "GetLayout":
            invocation.return_value(self._layout())
        elif method == "GetGroupProperties":
            ids = params.unpack()[0] or list(self._ids)
            props = [(i, self._props(0, self._ids[i])) for i in ids if i in self._ids]
            invocation.return_value(GLib.Variant("(a(ia{sv}))", (props,)))
        elif method == "GetProperty":
            invocation.return_value(GLib.Variant("(v)", (GLib.Variant("s", ""),)))
        elif method == "Event":
            item_id, event = params.unpack()[0], params.unpack()[1]
            item = self._ids.get(item_id)
            if event == "clicked" and item and item.action:
                GLib.idle_add(lambda a=item.action: (a(), False)[1])
            invocation.return_value(None)
        elif method == "EventGroup":
            for item_id, event, _data, _ts in params.unpack()[0]:
                item = self._ids.get(item_id)
                if event == "clicked" and item and item.action:
                    GLib.idle_add(lambda a=item.action: (a(), False)[1])
            invocation.return_value(GLib.Variant("(ai)", ([],)))
        elif method == "AboutToShow":
            invocation.return_value(GLib.Variant("(b)", (False,)))
        elif method == "AboutToShowGroup":
            invocation.return_value(GLib.Variant("(aiai)", (params.unpack()[0], [])))
        else:
            invocation.return_value(None)

    def _on_menu_get(self, _conn, _sender, _path, _iface, prop: str):
        return {
            "Version": GLib.Variant("u", 3),
            "TextDirection": GLib.Variant("s", "ltr"),
            "Status": GLib.Variant("s", "normal"),
            "IconThemePath": GLib.Variant("as", [ICON_DIR]),
        }.get(prop)

    def menu_changed(self) -> None:
        """Publish a new layout only when the content really changed (frequent LayoutUpdated signals made the
        panel's menu code fail with "_itemsBeingAdded is null")."""
        items = self._menu_provider()
        if tuple((item.label, item.action is not None) for item in items) == self._signature:
            return
        self._rebuild()
        self._revision += 1
        if self._bus:
            self._bus.emit_signal(
                None,
                self.MENU_PATH,
                "com.canonical.dbusmenu",
                "LayoutUpdated",
                GLib.Variant("(ui)", (self._revision, 0)),
            )

    def _emit(self, signal: str, params: GLib.Variant | None = None) -> None:
        if self._bus:
            self._bus.emit_signal(None, self.PATH, "org.kde.StatusNotifierItem", signal, params)

    def update(self, attention: bool, title: str, body: str) -> None:
        changed = attention != self._attention
        self._attention = attention
        self._tooltip = (title, body)
        self._emit("NewToolTip")
        self.menu_changed()
        if changed:
            self._emit("NewIcon")
            self._emit("NewAttentionIcon")
            self._emit("NewStatus", GLib.Variant("(s)", ("NeedsAttention" if attention else "Active",)))

    def stop(self) -> None:
        if self._bus and self._registration:
            self._bus.unregister_object(self._registration)
        if self._watch:
            Gio.bus_unwatch_name(self._watch)
