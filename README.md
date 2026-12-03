# Ticked

**A native Linux client for Microsoft To Do**, built with GTK 4 and libadwaita.

![Ticked main window](data/screenshots/main.png)

Ticked keeps your Microsoft To Do lists on the GNOME desktop: it syncs both ways with your Microsoft account
(phone, web and Windows apps see the same tasks), works offline, and rings your reminders even when its window is
closed.

Ticked is an independent project. It is not affiliated with, endorsed by or sponsored by Microsoft.
"Microsoft To Do" is a trademark of Microsoft Corporation.

## Features

- Lists and tasks with **steps**, **notes**, **due dates**, **reminders**, **repeats** (daily, weekdays, weekly,
  monthly, yearly, custom) and **importance**; files up to 3 MB.
- Computed views: **Today** (due today, overdue, reminders of the day), **Important**, **Planned**, **All**;
  search across titles, notes and steps.
- **Quick entry that understands you**: “Call Paul tomorrow 9am #work !” sets the reminder, the list and the star.
  French and English (“demain 9h”, “ce soir”, “dans 2h”, “lundi 10h”…).
- **Reminders as desktop notifications** with *Done*, *In 10 minutes* and *In 1 hour* buttons, an optional alarm
  sound, and a status icon next to the clock (with the AppIndicator extension) that shows what rang and today's tasks.
- Reminder shortcuts that follow the time of day (this evening becomes tomorrow evening once it has passed),
  with configurable times and your own shortcuts.
- **Offline first**: every change is applied at once and sent when the network is back.
- Sync right after each change, when you come back to the window, and periodically (configurable).
- English and French.

“My Day” is not available: Microsoft does not expose it to third-party apps. Ticked offers the **Today** view instead.

## Install

Ticked will be published on Flathub. Until then, download the `.flatpak` file from the
[latest release](https://github.com/nicolasfrey/ticked/releases/latest) and run:

```bash
flatpak install --user ticked-*.flatpak
```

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

Store screenshots: `PYTHONPATH=src .venv/bin/python tools/demo.py --shots data/screenshots`.

Design notes (in French) are in [docs/dev](docs/dev). Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Ticked is free software, released under the **GNU General Public License v3.0 or later**. See [LICENSE](LICENSE).
