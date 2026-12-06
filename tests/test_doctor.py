"""环境自检：每类问题给出正确的严重程度，汇总与退出码一致。"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from course2md import doctor
from course2md.config import AsrConfig, ConfigError, LlmConfig


def _by_name(checks: list[doctor.Check]) -> dict[str, doctor.Check]:
    return {check.name: check for check in checks}


def test_symbols_separate_fatal_problems_from_hints():
    assert doctor.Check("a", True, "").symbol == doctor.OK
    assert doctor.Check("a", False, "", fatal=True).symbol == doctor.BAD
    assert doctor.Check("a", False, "").symbol == doctor.WARN


def test_broken_config_file_and_invalid_settings_are_fatal(monkeypatch):
    monkeypatch.setattr(doctor, "load_env_file", lambda: None)

    def broken():
        raise ConfigError("config.toml 第 3 行格式错误")

    monkeypatch.setattr(doctor, "load_config_file", broken)
    monkeypatch.setattr(doctor, "validate_environment", lambda env: ["COURSE2MD_BEAM_SIZE 必须是整数"])
    checks = doctor._check_config_files()
    names = _by_name(checks)
    assert names[".env"].ok is False and not names[".env"].fatal  # .env 可选
    assert names["配置文件"].fatal and "第 3 行" in names["配置文件"].detail
    assert names["配置项"].fatal and "BEAM_SIZE" in names["配置项"].detail


def test_missing_whisper_is_fatal_and_cuda_failure_is_only_a_hint(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "bootstrap_runtime", list)
    monkeypatch.setattr(doctor, "find_model", lambda name: str(tmp_path))
    monkeypatch.setattr(AsrConfig, "from_env", classmethod(lambda cls: cls(device="cuda")))
    monkeypatch.setitem(sys.modules, "faster_whisper", None)

    def no_driver():
        raise RuntimeError("CUDA driver version is insufficient")

    monkeypatch.setitem(sys.modules, "ctranslate2", SimpleNamespace(get_cuda_device_count=no_driver))
    names = _by_name(doctor._check_asr_runtime())
    assert names["faster-whisper"].fatal and not names["faster-whisper"].ok
    assert not names["GPU"].ok and not names["GPU"].fatal and "--cpu" in names["GPU"].detail
    assert names["模型文件"].ok and names["模型文件"].detail == str(tmp_path)


def test_cpu_mode_skips_the_gpu_probe_and_reports_a_missing_model(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "bootstrap_runtime", list)
    monkeypatch.setattr(doctor, "find_model", lambda name: str(tmp_path / "missing"))
    monkeypatch.setattr(AsrConfig, "from_env", classmethod(lambda cls: cls(device="cpu", model="small")))
    monkeypatch.setitem(sys.modules, "ctranslate2", None)  # 不应被导入
    names = _by_name(doctor._check_asr_runtime())
    assert names["GPU"].ok and "跳过" in names["GPU"].detail
    assert not names["模型文件"].ok and "small" in names["模型文件"].detail


@pytest.mark.parametrize(("key", "ok"), [("sk-test", True), ("", False)])
def test_llm_key_is_optional(monkeypatch, key, ok):
    monkeypatch.setattr(LlmConfig, "resolved_key", lambda self: key)
    check = doctor._check_llm()
    assert check.ok is ok and not check.fatal
    assert ("只能转写" in check.detail) is not ok


def test_writable_output_dir_leaves_no_probe_file(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "default_out_dir", lambda: str(tmp_path / "out"))
    monkeypatch.setattr("course2md.util.winacl.acl_grant_problem", lambda path: None)
    names = _by_name(doctor._check_output_dir())
    assert names["输出目录"].ok
    assert list((tmp_path / "out").iterdir()) == []
    if sys.platform == "win32":
        assert names["Agent 沙箱授权"].ok


def test_unwritable_output_dir_is_fatal(tmp_path, monkeypatch):
    blocker = tmp_path / "out"
    blocker.write_text("不是目录", encoding="utf-8")
    monkeypatch.setattr(doctor, "default_out_dir", lambda: str(blocker))
    names = _by_name(doctor._check_output_dir())
    assert names["输出目录"].fatal and not names["输出目录"].ok
    assert "Agent 沙箱授权" not in names  # 目录不可写时不必再查授权


def test_resolver_plugin_failures_are_listed_as_hints(monkeypatch):
    monkeypatch.setattr("course2md.resolvers.load_errors", lambda: ["broken-plugin：导入失败"])
    checks = doctor._check_resolvers()
    assert checks[0].name == "来源解析器" and "local" in checks[0].detail
    assert [(c.ok, c.fatal, c.detail) for c in checks[1:]] == [(False, False, "broken-plugin：导入失败")]


def test_report_and_exit_code_follow_fatal_checks(monkeypatch, capsys):
    hint = doctor.Check("大模型", False, "未配置 Key")
    assert doctor.report([doctor.Check("Python", True, "3.12"), hint]) is True
    assert "环境就绪（1 项提示可忽略）" in capsys.readouterr().out

    monkeypatch.setattr(doctor, "run_checks", lambda: [hint, doctor.Check("输出目录", False, "不可写", fatal=True)])
    assert doctor.main() == 1
    assert "有 1 项必须修复：输出目录" in capsys.readouterr().out
    monkeypatch.setattr(doctor, "run_checks", lambda: [hint])
    assert doctor.main() == 0
