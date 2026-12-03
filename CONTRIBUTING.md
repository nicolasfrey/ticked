# Contributing to Ticked

Thanks for your interest! Bug reports, translations and pull requests are welcome.

- **Bugs and ideas**: open an issue with what you did, what you expected and what happened. Logs help: run
  `flatpak run io.github.nicolasfrey.Ticked` from a terminal and copy the output (it never contains your password or
  token, but check it for task titles you would rather not share).
- **Code**: branch from `develop`, keep changes focused, add tests for anything that is not pure UI
  (`docker run --rm -v "$PWD":/app ticked-test pytest -q` must pass), and open the pull request against `develop`.
- **Translations**: copy `src/ticked/po/fr.po` to `src/ticked/po/<language>.po` and translate the `msgstr` lines. A test checks that every
  interface string is translated and that `{placeholders}` are kept.
- Source files carry an SPDX header; new files should too.

By contributing you agree that your contribution is licensed under GPL-3.0-or-later.
