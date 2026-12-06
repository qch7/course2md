"""命令行和环境配置优先级。"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from course2md import cli, config, pipeline
from course2md.asr.formats import Segment
from course2md.config import load_env_file


@pytest.mark.parametrize("choice", ["none", "builtin", ""])
def test_explicit_builtin_agent_keeps_tuning_without_launch_command(monkeypatch, choice):
    monkeypatch.setenv("COURSE2MD_AGENT", "dsh")
    monkeypatch.setenv("COURSE2MD_AGENT_TIMEOUT", "420")
    agent = config.default_agent(choice)
    assert agent.resolved_command() == []
    assert agent.timeout == 420


def test_environment_none_selects_builtin(monkeypatch):
    monkeypatch.setenv("COURSE2MD_AGENT", "none")
    assert config.default_agent().resolved_command() == []


def test_explicit_model_precedes_environment(monkeypatch):
    monkeypatch.setenv("COURSE2MD_WHISPER_MODEL", "environment-model")
    assert config.find_model("explicit-model") == "explicit-model"
    assert config.find_model() == "environment-model"


def test_run_keeps_environment_tuning_and_explicit_cpu_model(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COURSE2MD_DEVICE", "cuda")
    monkeypatch.setenv("COURSE2MD_COMPUTE_TYPE", "int8_float16")
    monkeypatch.setenv("COURSE2MD_WHISPER_MODEL", "environment-model")
    monkeypatch.setenv("COURSE2MD_LANGUAGE", "en")
    monkeypatch.setenv("COURSE2MD_BEAM_SIZE", "7")
    monkeypatch.setenv("COURSE2MD_CHUNK_CHARS", "4321")
    monkeypatch.setenv("COURSE2MD_DETAIL", "0")
    monkeypatch.setenv("COURSE2MD_FRAMES", "0")
    monkeypatch.setenv("COURSE2MD_FRAME_SELECTOR", "classroom")
    args = cli.build_parser().parse_args(
        [
            "run",
            "lecture.mp4",
            "--device",
            "cpu",
            "--model",
            "explicit-model",
            "--agent",
            "dsh",
            "--frame-selector",
            "general",
        ]
    )
    result = pipeline.JobResult(
        output_dir=tmp_path,
        transcripts_by_media={
            "one": {"srt": tmp_path / "one.srt"},
            "two": {"srt": tmp_path / "two.srt"},
        },
    )
    run = Mock(return_value=result)
    monkeypatch.setattr(pipeline, "run_job", run)

    monkeypatch.setattr("course2md.agents.dsh.dsh_prefix", lambda: ["fake-dsh"])
    assert cli.cmd_run(args) == 0
    options = run.call_args.args[0]
    assert options.asr.model == "explicit-model"
    assert options.asr.device == "cpu"
    assert options.asr.compute_type == "int8"
    assert options.asr.language == "en"
    assert options.asr.beam_size == 7
    assert options.llm.chunk_chars == 4321
    assert (options.detail, options.frames) == (False, False)
    assert options.frame_selector == "general"
    output = capsys.readouterr().out
    assert "one.srt" in output and "two.srt" in output


def test_codex_environment_selection_keeps_runtime_tuning(monkeypatch):
    monkeypatch.setenv("COURSE2MD_AGENT", "codex")
    monkeypatch.setenv("COURSE2MD_AGENT_TIMEOUT", "300")
    chosen = config.default_agent()
    assert chosen.preset == "codex"
    assert chosen.timeout == 300


@pytest.mark.parametrize("backend", ["codex", "none"])
def test_refine_writes_stage_timings(tmp_path, monkeypatch, backend):
    from course2md.asr.formats import to_srt
    from course2md.refine import lesson

    transcript = tmp_path / "lecture.srt"
    transcript.write_text(to_srt([Segment(0, 2, "课堂内容")]), encoding="utf-8")
    output = tmp_path / "nested" / "notes.md"
    args = cli.build_parser().parse_args(
        [
            "refine",
            str(transcript),
            "--agent",
            backend,
            "-o",
            str(output),
            "--no-frames",
        ]
    )
    monkeypatch.setattr("course2md.agents.codex.codex_prefix", lambda: ["fake-codex"])
    monkeypatch.setattr(
        lesson,
        "build_note_pair",
        lambda *args, **kwargs: lesson.NotePair("# 课程笔记\n", "# 缩略版\n", timings={"organize": 3}),
    )
    ticks = iter([10, 15])
    monkeypatch.setattr(cli, "time", SimpleNamespace(perf_counter=lambda: next(ticks)))
    assert cli.cmd_refine(args) == 0

    record = json.loads(output.with_suffix(".timings.json").read_text(encoding="utf-8"))
    assert record["backend"] == ("codex" if backend == "codex" else "builtin")
    assert record["segments"] == 1
    assert record["model_calls"] == 1
    assert record["images_used"] == 0
    assert record["timings_seconds"] == {"organize": 3, "total": 5}
    assert output.read_text(encoding="utf-8") == "# 课程笔记\n"
    assert "缩略版" in output.with_name("notes_缩略笔记.md").read_text(encoding="utf-8")


def test_default_worker_dir_prefers_env_then_cwd(tmp_path, monkeypatch):
    from course2md.config import default_worker_dir

    monkeypatch.delenv("COURSE2MD_WORKER_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    assert default_worker_dir() == (tmp_path / "course2md-worker").resolve()

    monkeypatch.setenv("COURSE2MD_WORKER_DIR", str(tmp_path / "elsewhere"))
    assert default_worker_dir() == (tmp_path / "elsewhere").resolve()


def test_home_dir_defaults_to_cwd_and_anchors_relative_paths_when_set(tmp_path, monkeypatch):
    from course2md.config import default_out_dir, default_worker_dir, home_dir

    monkeypatch.delenv("COURSE2MD_HOME", raising=False)
    monkeypatch.delenv("COURSE2MD_OUT_DIR", raising=False)
    monkeypatch.delenv("COURSE2MD_WORKER_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    # 未设置时保持旧行为：输出目录仍是相对路径，节点目录在当前目录下
    assert home_dir() == tmp_path
    assert default_out_dir() == "course2md-output"
    assert default_worker_dir() == (tmp_path / "course2md-worker").resolve()

    data = tmp_path / "data"
    monkeypatch.setenv("COURSE2MD_HOME", str(data))
    assert default_out_dir() == str(data.resolve() / "course2md-output")
    assert default_worker_dir() == (data / "course2md-worker").resolve()

    # 显式给出的绝对路径不受根目录影响
    elsewhere = tmp_path / "elsewhere"
    monkeypatch.setenv("COURSE2MD_OUT_DIR", str(elsewhere))
    assert default_out_dir() == str(elsewhere)


@pytest.mark.parametrize(
    ("raw", "expected"), [("off", False), ("False", False), ("NO", False), (" 0 ", False), ("On", True), ("", True)]
)
def test_switches_accept_every_spelling_the_validator_accepts(monkeypatch, raw, expected):
    """校验认可 on/off 与大写，读取处也必须认：之前 COURSE2MD_DETAIL=off 通过校验却关不掉。"""
    from course2md.config.schema import BY_ENV, validate_value

    monkeypatch.setenv("COURSE2MD_DETAIL", raw)
    assert validate_value(BY_ENV["COURSE2MD_DETAIL"], raw) is None
    assert config.default_detail() is expected


def test_insecure_tls_needs_an_explicit_true_value(monkeypatch):
    from course2md.resolvers.base import tls_verify

    for raw, verify in (("ON", False), ("off", True), ("maybe", True), ("", True)):
        monkeypatch.setenv("COURSE2MD_INSECURE_TLS", raw)
        assert tls_verify() is verify


def test_env_file_saved_with_a_bom_still_sets_its_first_variable(tmp_path, monkeypatch):
    """Windows 记事本保存的 .env 带 BOM：第一行的变量名不能变成 \ufeffCOURSE2MD_...。"""
    env_file = tmp_path / ".env"
    env_file.write_text("COURSE2MD_TEST_FIRST=1" + chr(10) + "COURSE2MD_TEST_SECOND=2" + chr(10), encoding="utf-8-sig")
    monkeypatch.delenv("COURSE2MD_TEST_FIRST", raising=False)
    monkeypatch.delenv("COURSE2MD_TEST_SECOND", raising=False)
    config.load_env_file(env_file)
    assert config.env("COURSE2MD_TEST_FIRST") == "1"
    assert config.env("COURSE2MD_TEST_SECOND") == "2"
    monkeypatch.delenv("COURSE2MD_TEST_FIRST")
    monkeypatch.delenv("COURSE2MD_TEST_SECOND")


def test_env_file_strips_export_prefix_only(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("export COURSE2MD_X_ONE=1\nproxy_token=2\nexported_name=3\n", encoding="utf-8")
    for key in ("COURSE2MD_X_ONE", "proxy_token", "exported_name"):
        monkeypatch.delenv(key, raising=False)
    load_env_file(env)
    import os

    assert (os.environ["COURSE2MD_X_ONE"], os.environ["proxy_token"], os.environ["exported_name"]) == ("1", "2", "3")
    for key in ("COURSE2MD_X_ONE", "proxy_token", "exported_name"):
        monkeypatch.delenv(key)
