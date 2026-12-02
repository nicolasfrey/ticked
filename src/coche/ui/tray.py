"""Icon next to the clock: a StatusNotifierItem spoken over D-Bus with Gio.

GTK 4 has no status icon any more and libayatana-appindicator is GTK 3 only, so the small SNI protocol is implemented
here. On GNOME it needs the AppIndicator extension (installed on nfrey's desktop). Click = open the window; the icon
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
NORMAL_ICON = "coche-tray"  # blue like the app icon
ATTENTION_ICON = "coche-tray-attention"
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
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="Activate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="SecondaryActivate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="ContextMenu"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="Scroll"><arg name="delta" type="i" direction="in"/><arg name="orientation" type="s" direction="in"/></method>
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
        self._revision = 1
        self._attention = False
        self._tooltip = ("Coche", "")
        self._bus: Gio.DBusConnection | None = None
        self._name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self._registration = 0
        self._watch = 0

    def start(self) -> None:
        try:
            self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            info = Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0]
            self._registration = self._bus.register_object(self.PATH, info, self._on_call, self._on_get, None)
            menu_info = Gio.DBusNodeInfo.new_for_xml(MENU_XML).interfaces[0]
            self._menu_registration = self._bus.register_object(self.MENU_PATH, menu_info, self._on_menu_call,
                                                                self._on_menu_get, None)
            Gio.bus_own_name_on_connection(self._bus, self._name, Gio.BusNameOwnerFlags.NONE, None, None)
            self._watch = Gio.bus_watch_name_on_connection(
                self._bus, WATCHER, Gio.BusNameWatcherFlags.NONE, self._watcher_appeared, None)
        except GLib.Error as exc:
            log.warning("no tray icon: %s", exc.message)

    def _watcher_appeared(self, connection: Gio.DBusConnection, _name: str, _owner: str) -> None:
        connection.call(WATCHER, "/StatusNotifierWatcher", WATCHER, "RegisterStatusNotifierItem",
                        GLib.Variant("(s)", (self._name,)), None, Gio.DBusCallFlags.NONE, -1, None, None, None)

    def _on_call(self, _conn, _sender, _path, _iface, method: str, _params, invocation) -> None:
        if method in ("Activate", "SecondaryActivate", "ContextMenu"):
            GLib.idle_add(lambda: (self._on_activate(), False)[1])
        invocation.return_value(None)

    def _on_get(self, _conn, _sender, _path, _iface, prop: str):
        icon = ATTENTION_ICON if self._attention else NORMAL_ICON
        values = {
            "Category": GLib.Variant("s", "ApplicationStatus"),
            "Id": GLib.Variant("s", "coche"),
            "Title": GLib.Variant("s", "Coche"),
            "Status": GLib.Variant("s", "NeedsAttention" if self._attention else "Active"),
            "IconName": GLib.Variant("s", icon),
            "AttentionIconName": GLib.Variant("s", ATTENTION_ICON),
            "IconThemePath": GLib.Variant("s", ICON_DIR),
            "ToolTip": GLib.Variant("(sa(iiay)ss)", (icon, [], self._tooltip[0], self._tooltip[1])),
            "ItemIsMenu": GLib.Variant("b", False),
            "Menu": GLib.Variant("o", self.MENU_PATH),
        }
        return values.get(prop)

    # --- dbusmenu (right click) ---------------------------------------------------------------------

    def _props(self, index: int, item: MenuItem) -> dict:
        if item.label is None:
            return {"type": GLib.Variant("s", "separator")}
        return {"label": GLib.Variant("s", item.label.replace("_", "__")),
                "enabled": GLib.Variant("b", item.action is not None)}

    def _layout(self) -> GLib.Variant:
        self._items = self._menu_provider()
        children = [GLib.Variant("(ia{sv}av)", (index + 1, self._props(index, item), []))
                    for index, item in enumerate(self._items)]
        root = (0, {"children-display": GLib.Variant("s", "submenu")}, children)
        return GLib.Variant("(u(ia{sv}av))", (self._revision, root))

    def _on_menu_call(self, _conn, _sender, _path, _iface, method: str, params, invocation) -> None:
        if method == "GetLayout":
            invocation.return_value(self._layout())
        elif method == "GetGroupProperties":
            ids = params.unpack()[0]
            props = [(i, self._props(i - 1, self._items[i - 1])) for i in ids if 0 < i <= len(self._items)]
            invocation.return_value(GLib.Variant("(a(ia{sv}))", (props,)))
        elif method == "GetProperty":
            invocation.return_value(GLib.Variant("(v)", (GLib.Variant("s", ""),)))
        elif method == "Event":
            item_id, event = params.unpack()[0], params.unpack()[1]
            if event == "clicked" and 0 < item_id <= len(self._items) and self._items[item_id - 1].action:
                action = self._items[item_id - 1].action
                GLib.idle_add(lambda: (action(), False)[1])
            invocation.return_value(None)
        elif method == "EventGroup":
            for item_id, event, _data, _ts in params.unpack()[0]:
                if event == "clicked" and 0 < item_id <= len(self._items) and self._items[item_id - 1].action:
                    action = self._items[item_id - 1].action
                    GLib.idle_add(lambda a=action: (a(), False)[1])
            invocation.return_value(GLib.Variant("(ai)", ([],)))
        elif method == "AboutToShow":
            invocation.return_value(GLib.Variant("(b)", (True,)))  # rebuild: tasks change all the time
        elif method == "AboutToShowGroup":
            invocation.return_value(GLib.Variant("(aiai)", (params.unpack()[0], [])))
        else:
            invocation.return_value(None)

    def _on_menu_get(self, _conn, _sender, _path, _iface, prop: str):
        return {"Version": GLib.Variant("u", 3), "TextDirection": GLib.Variant("s", "ltr"),
                "Status": GLib.Variant("s", "normal"), "IconThemePath": GLib.Variant("as", [ICON_DIR])}.get(prop)

    def menu_changed(self) -> None:
        self._revision += 1
        if self._bus:
            self._bus.emit_signal(None, self.MENU_PATH, "com.canonical.dbusmenu", "LayoutUpdated",
                                  GLib.Variant("(ui)", (self._revision, 0)))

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
            self._emit("NewStatus", GLib.Variant("(s)", ("NeedsAttention" if attention else "Active",)))

    def stop(self) -> None:
        if self._bus and self._registration:
            self._bus.unregister_object(self._registration)
        if self._watch:
            Gio.bus_unwatch_name(self._watch)
