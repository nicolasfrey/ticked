# Ticked

**A native Linux client for Microsoft To Do**, built with GTK 4 and libadwaita.

Website: **[ticked.nfrey.com](https://ticked.nfrey.com/)** ([en français](https://ticked.nfrey.com/fr/))

![Ticked main window](data/screenshots/main.png)

| A list | Dark style |
|---|---|
| ![A list in Ticked](data/screenshots/list.png) | ![Ticked in dark style](data/screenshots/dark.png) |

Ticked keeps your Microsoft To Do lists on the GNOME desktop: it syncs both ways with your Microsoft account
(phone, web and Windows apps see the same tasks), works offline, and rings your reminders even when its window is
closed.

Ticked is an independent project. It is not affiliated with, endorsed by or sponsored by Microsoft.
"Microsoft To Do" is a trademark of Microsoft Corporation.

## Features

![Typing “Call Paul tomorrow 9am #work !” creates the task with its reminder, list and star](data/screenshots/quick-entry.gif)

- Lists and tasks with **steps**, **notes**, **due dates**, **reminders**, **repeats** (daily, weekdays, weekly,
  monthly, yearly, custom) and **importance**; files up to 3 MB.
- Computed views: **Today** (due today, overdue, reminders of the day), **Important**, **Next 7 days**,
  **Next 30 days**, **Planned**, **All**; search across titles, notes and steps.
- **Quick entry that understands you**: “Call Paul tomorrow 9am #work !” sets the reminder, the list and the star.
  French and English (“demain 9h”, “ce soir”, “dans 2h”, “lundi 10h”…), with list suggestions after `#`.
- Due date shortcuts: end of the day, of the week, of the weekend, of next week, of the month.
- **Reminders as desktop notifications** with *Done*, *In 10 minutes* and *In 1 hour* buttons, an optional alarm
  sound, and a status icon next to the clock (with the AppIndicator extension) that shows what rang and today's tasks.
  A task completed on your phone takes its notification away here at the next sync.
- Reminder shortcuts that follow the time of day (this evening becomes tomorrow evening once it has passed),
  with configurable times and your own shortcuts.
- **Offline first**: every change is applied at once and sent when the network is back; changes Microsoft refuses
  are kept, so you can retry or abandon them.
- **Several accounts**: personal and work or school, one shown at a time.
- Sync right after each change, when you come back to the window, and periodically (configurable).
- Light, dark or system style. English and French.

“My Day” is not available: Microsoft does not expose it to third-party apps. Ticked offers the **Today** view instead.

## Install

Download the `.flatpak` file for your machine (`x86_64` for most PCs, `aarch64` for ARM) from the
[latest release](https://github.com/nicolasfrey/ticked/releases/latest) and run:

```bash
flatpak install --user ticked-x86_64.flatpak
```

The GNOME 51 runtime is installed from Flathub if you do not have it yet.

The status icon next to the clock needs the *AppIndicator and KStatusNotifierItem Support* GNOME extension
(installed by default on Ubuntu).

## Privacy

- Ticked talks only to Microsoft (`login.microsoftonline.com` to sign in, `graph.microsoft.com` for your tasks).
  No analytics, no other server.
- Your sign-in token is stored in the system keyring (GNOME Keyring / Secret Service).
- A cache of your tasks is kept on your computer (`~/.var/app/io.github.nicolasfrey.Ticked/` with Flatpak, readable
  by you only) so Ticked works offline.
- Personal Microsoft accounts and work or school accounts; for a work account, your organisation may have to approve
  Ticked first (Microsoft then asks an administrator).

## Development

Requirements: Python ≥ 3.11, GTK ≥ 4.14, libadwaita ≥ 1.6, PyGObject, libsecret; Python packages `msal` and `httpx`.

```bash
# run from the source tree, using the system GTK and a local virtual environment
python3 -m venv --system-site-packages .venv
.venv/bin/pip install msal httpx
PYTHONPATH=src .venv/bin/python -m ticked

# try the interface on made-up data, without a Microsoft account
PYTHONPATH=src .venv/bin/python tools/demo.py

# tests and lint, in a container
docker build -f docker/Dockerfile.test -t ticked-test .
docker run --rm -v "$PWD":/src -w /src ticked-test sh -c "pytest -q -p no:cacheprovider && ruff check src tests tools"

# the Flatpak
flatpak-builder --user --install --force-clean build-dir build-aux/flatpak/io.github.nicolasfrey.Ticked.yml
```

Store screenshots: `PYTHONPATH=src .venv/bin/python tools/demo.py --shots data/screenshots`; the quick entry animation: see
[tools/quick_entry_gif.py](tools/quick_entry_gif.py).

Design notes (in French) are in [docs/dev](docs/dev). Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md).

## Use of generative AI

Ticked is written with the help of an AI coding assistant (Anthropic's Claude, through Claude Code). The maintainer
chose the features and the design, reviewed the changes, and tested the app on a real Microsoft account; the assistant
wrote most of the code. Concretely:

- **Code and tests**: most of `src/` and `tests/` was generated by the assistant, then reviewed and corrected.
- **Documentation**: this README, `CONTRIBUTING.md`, the design notes in `docs/dev` and the French translation were
  largely drafted by the assistant.
- **Packaging**: the Flatpak manifest in `build-aux/flatpak`, the AppStream metainfo, the desktop entry and the GitHub
  workflows were written by the assistant.
- **Artwork**: the app and tray icons (SVG) were drawn by the assistant; the screenshots come from `tools/demo.py`,
  which shows made-up data.

Commits made with the assistant carry a `Co-Authored-By: Claude` trailer, so `git log` shows which changes are
concerned (52 of the first 55 commits).

## License

Ticked is free software, released under the **GNU General Public License v3.0 or later**. See [LICENSE](LICENSE).
