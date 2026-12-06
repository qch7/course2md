from __future__ import annotations

import pytest

from course2md.config.schema import SETTINGS
from course2md.util.proc import PRIVATE_ENV, agent_env


def test_private_env_covers_every_secret_setting() -> None:
    assert {setting.env for setting in SETTINGS if setting.secret} == set(PRIVATE_ENV)


def test_agent_env_hides_course2md_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in PRIVATE_ENV:
        monkeypatch.setenv(name, "secret-value")
    monkeypatch.setenv("COURSE2MD_OUT_DIR", "kept")

    environment = agent_env({"EXTRA": "1"})

    assert not PRIVATE_ENV & set(environment)
    assert environment["COURSE2MD_OUT_DIR"] == "kept"
    assert environment["EXTRA"] == "1"


def test_agent_runner_starts_the_cli_without_secrets(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from course2md.agents import runner
    from course2md.agents.api import Invocation

    monkeypatch.setenv("COURSE2MD_SECRET_KEY", "hub-signing-key")
    seen: dict[str, dict[str, str]] = {}

    class _Stop(Exception):
        pass

    def fake_popen(*args, **kwargs):
        seen["env"] = kwargs["env"]
        raise _Stop

    monkeypatch.setattr(runner.subprocess, "Popen", fake_popen)
    with pytest.raises(_Stop):
        runner._start_process(Invocation(["agent"], None, {"PRESET": "x"}), tmp_path, piped=False)
    runner._STARTUP_LOCK.release()

    assert "COURSE2MD_SECRET_KEY" not in seen["env"]
    assert seen["env"]["PRESET"] == "x"
