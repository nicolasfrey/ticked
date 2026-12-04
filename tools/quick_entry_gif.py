# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Frames of the quick entry at work, on the demo's made-up data, for the README's animation.

    PYTHONPATH=src .venv/bin/python tools/quick_entry_gif.py DIR

writes DIR/f0000.png… and DIR/frames.txt (an ffmpeg concat list with each frame's duration). Then, with ffmpeg in a
container, nothing installed on the host:

    docker run --rm -v "$PWD":/w -w /w/DIR linuxserver/ffmpeg -y -f concat -i frames.txt -fps_mode vfr \\
      -vf "scale=800:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=96[p];[b][p]paletteuse=dither=none" \\
      -loop 0 /w/data/screenshots/quick-entry.gif
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import demo  # noqa: E402  (fake account, temporary folders, English interface)
from demo import Adw, GLib, Graphene, Gtk  # noqa: E402

from ticked.tasks import NEXT_7  # noqa: E402

TYPED = "Call Paul tomorrow 9am #Wo"  # stops on a partial #tag: the list suggestion shows
APPENDED = " !"
KEYSTROKE_S = 0.09
SETTLE_MS = 160  # let GTK lay out and draw before reading the pixels


class Recorder:
    def __init__(self, window, folder: Path) -> None:
        self.window = window
        self.folder = folder
        self.frames: list[tuple[str, float]] = []

    def grab(self, seconds: float) -> None:
        """The window as drawn, plus the list suggestion: a popover is a surface of its own, absent from the window's
        paintable, so it is drawn where ListCompletion places it (under the start of the entry's text)."""
        window = self.window
        width, height = window.get_width(), window.get_height()
        snapshot = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(window).snapshot(snapshot, width, height)
        popover = window._list_completion._popover
        if popover.get_visible():
            _ok, entry = window.new_task.compute_bounds(window)
            corner = Graphene.Point()
            corner.init(entry.get_x() + 40 - popover.get_width() / 2, entry.get_y() + entry.get_height())
            snapshot.save()
            snapshot.translate(corner)
            Gtk.WidgetPaintable.new(popover).snapshot(snapshot, popover.get_width(), popover.get_height())
            snapshot.restore()
        bounds = Graphene.Rect().init(0, 0, width, height)
        name = f"f{len(self.frames):04d}.png"
        window.get_renderer().render_texture(snapshot.to_node(), bounds).save_to_png(str(self.folder / name))
        self.frames.append((name, seconds))

    def write_list(self) -> None:
        lines = [f"file '{name}'\nduration {seconds}\n" for name, seconds in self.frames]
        lines.append(f"file '{self.frames[-1][0]}'\n")  # ffmpeg ignores the last duration otherwise
        (self.folder / "frames.txt").write_text("".join(lines))


def scenario(window) -> list[tuple[float, object]]:
    """(seconds on screen, what to do before the frame)."""
    entry = window.new_task

    def put(text: str):
        return lambda: (entry.set_text(text), entry.set_position(-1))

    def append(suffix: str):
        return lambda: (entry.set_text(entry.get_text().rstrip() + suffix), entry.set_position(-1))

    steps: list[tuple[float, object]] = [(1.2, None)]
    steps += [(KEYSTROKE_S, put(TYPED[:i])) for i in range(1, len(TYPED) + 1)]
    steps.append((1.4, None))  # the suggestion
    steps.append((KEYSTROKE_S, lambda: window._list_completion._take(0)))  # Tab
    steps.append((0.8, None))
    steps += [(KEYSTROKE_S, append(APPENDED[:i])) for i in range(1, len(APPENDED) + 1)]
    steps.append((1.8, None))  # time to read the preview
    steps.append((0.3, lambda: entry.emit("activate")))
    steps.append((3.5, None))  # the new task and its details
    return steps


def main() -> int:
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True, exist_ok=True)
    demo.build_demo()
    application = demo.app_module.TickedApp()

    def ready() -> bool:
        window = application.window
        if window is None or not window.get_mapped():
            return GLib.SOURCE_CONTINUE
        settings = Gtk.Settings.get_default()
        settings.set_property("gtk-enable-animations", False)  # a window behind others gets no frames
        settings.set_property("gtk-cursor-blink", False)
        demo.stock_accent(window)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        window.set_default_size(1000, 640)  # smaller than usual: a lighter animation
        window.current = NEXT_7  # a new task gets tomorrow as due date here: it shows up in the list
        window.refresh()
        window._close_detail()
        window.new_task.grab_focus()
        recorder = Recorder(window, folder)
        steps = scenario(window)

        def run(index: int = 0) -> bool:
            if index == len(steps):
                recorder.write_list()
                print(f"wrote {len(recorder.frames)} frames to {folder}")
                application.quit()
                return GLib.SOURCE_REMOVE
            seconds, action = steps[index]
            if action:
                action()
            GLib.timeout_add(SETTLE_MS, lambda: (recorder.grab(seconds), run(index + 1), GLib.SOURCE_REMOVE)[-1])
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(600, run)
        return GLib.SOURCE_REMOVE

    GLib.timeout_add(1500, ready)
    return application.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
