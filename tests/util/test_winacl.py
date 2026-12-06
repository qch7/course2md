"""Windows ACL 授权探测。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest


def test_acl_probe_passes_for_normal_process(tmp_path):
    from course2md.util.winacl import acl_grant_problem

    assert acl_grant_problem(tmp_path) is None
    assert list(tmp_path.iterdir()) == []


def test_acl_probe_reports_failure(tmp_path, monkeypatch):
    import os

    from course2md.util import winacl

    if os.name != "nt":
        pytest.skip("仅 Windows 检查 ACL")
    monkeypatch.setattr(
        winacl.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=5, stdout="拒绝访问。".encode("mbcs", errors="replace")),
    )
    assert winacl.acl_grant_problem(tmp_path)
    assert list(tmp_path.iterdir()) == []
