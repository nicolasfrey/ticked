# Contributing to Ticked

Thanks for your interest! Bug reports, translations and pull requests are welcome.

- **Bugs and ideas**: open an issue with what you did, what you expected and what happened. Logs help: run
  `flatpak run io.github.nicolasfrey.Ticked` from a terminal and copy the output (it never contains your password or
  token, but check it for task titles you would rather not share).
- **Code**: branch from `develop`, keep changes focused, add tests for anything that is not pure UI
  (`docker run --rm -v "$PWD":/app ticked-test pytest -q` must pass), and open the pull request against `develop`.
  The CI runs the tests and `ruff` on Python 3.11, 3.13 and 3.14, and builds the Flatpak for x86_64 and aarch64.
- **Translations**: copy `src/ticked/po/fr.po` to `src/ticked/po/<language>.po` and translate the `msgstr` lines. A test checks that every
  interface string is translated and that `{placeholders}` are kept.
- Source files carry an SPDX header; new files should too.

## Releasing (maintainers)

1. On `develop`, set the version in `pyproject.toml` and add a `<release>` (version and date) to
   `data/io.github.nicolasfrey.Ticked.metainfo.xml`; the screenshot links there point to the new tag.
2. Merge `develop` into `main`, tag `vX.Y.Z` on `main` and push the tag.
3. The Flatpak workflow checks that the tag matches both files, builds both architectures and publishes a GitHub
   release with the two `.flatpak` bundles and their `SHA256SUMS`.
4. Update the Flathub repository (`io.github.nicolasfrey.Ticked`) to the new tag.

By contributing you agree that your contribution is licensed under GPL-3.0-or-later.
