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


class TrayIcon:
    PATH = "/StatusNotifierItem"

    def __init__(self, on_activate: Callable[[], None]) -> None:
        self._on_activate = on_activate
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
            "Menu": GLib.Variant("o", "/NO_DBUSMENU"),
        }
        return values.get(prop)

    def _emit(self, signal: str, params: GLib.Variant | None = None) -> None:
        if self._bus:
            self._bus.emit_signal(None, self.PATH, "org.kde.StatusNotifierItem", signal, params)

    def update(self, attention: bool, title: str, body: str) -> None:
        changed = attention != self._attention
        self._attention = attention
        self._tooltip = (title, body)
        self._emit("NewToolTip")
        if changed:
            self._emit("NewIcon")
            self._emit("NewStatus", GLib.Variant("(s)", ("NeedsAttention" if attention else "Active",)))

    def stop(self) -> None:
        if self._bus and self._registration:
            self._bus.unregister_object(self._registration)
        if self._watch:
            Gio.bus_unwatch_name(self._watch)
