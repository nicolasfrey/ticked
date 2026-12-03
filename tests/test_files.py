# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import stat

import pytest

from ticked.files import attachment_path, write_private


@pytest.mark.parametrize("name", ["../../../.config/autostart/x.desktop", "/etc/passwd", "..", ".", "",
                                  "..\\..\\evil.desktop", "a/b/c.txt"])
def test_server_names_cannot_escape_the_cache(tmp_path, name):
    target = attachment_path(tmp_path, "AAMk-id", name)
    assert target.parent.parent == tmp_path
    assert "/" not in target.name and target.name not in ("", ".", "..")


def test_same_id_same_folder_and_private_files(tmp_path):
    first = attachment_path(tmp_path, "id-1", "report.pdf")
    assert first == attachment_path(tmp_path, "id-1", "report.pdf") != attachment_path(tmp_path, "id-2", "report.pdf")
    write_private(first, b"x")
    assert stat.S_IMODE(os.stat(first).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(first.parent).st_mode) == 0o700
