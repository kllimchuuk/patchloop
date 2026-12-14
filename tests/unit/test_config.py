import pytest

from patchloop.config import Config, ConfigError, load_config, with_project


def _load(tmp_path, text):
    path = tmp_path / "patchloop.yml"
    path.write_text(text, encoding="utf-8")
    return load_config(path)


def test_defaults_load_without_a_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert load_config() == Config()


def test_empty_file_gives_defaults(tmp_path):
    assert _load(tmp_path, "") == Config()


def test_file_overrides_defaults_and_untouched_keys_keep_theirs(tmp_path):
    cfg = _load(tmp_path, "max_attempts: 2\nllm:\n  model: ollama_chat/x:1b\n")
    assert cfg.max_attempts == 2
    assert cfg.llm.model == "ollama_chat/x:1b"
    assert cfg.llm.base_url == Config().llm.base_url


def test_sandbox_override(tmp_path):
    cfg = _load(tmp_path, "sandbox:\n  memory_mb: 512\n")
    assert cfg.sandbox.memory_mb == 512
    assert cfg.sandbox.cpus == Config().sandbox.cpus


def test_loop_override(tmp_path):
    cfg = _load(tmp_path, "loop:\n  tail_lines: 10\n")
    assert cfg.loop.tail_lines == 10
    assert cfg.loop.total_timeout_s == Config().loop.total_timeout_s


def test_profile_overrides_default_to_none():
    cfg = Config()
    assert (cfg.image, cfg.install, cfg.build, cfg.test, cfg.lint) == (None,) * 5
    assert cfg.env == {}


def test_profile_overrides_load_from_spec_example(tmp_path):
    cfg = _load(
        tmp_path,
        "image: python:3.12\n"
        "install: pip install -r requirements.txt\n"
        "test: pytest -x\n"
        "env:\n  DJANGO_SETTINGS_MODULE: config.settings\n  SECRET_KEY: test\n",
    )
    assert cfg.image == "python:3.12"
    assert cfg.test == "pytest -x"
    assert cfg.build is None
    assert cfg.env == {"DJANGO_SETTINGS_MODULE": "config.settings", "SECRET_KEY": "test"}


@pytest.mark.parametrize(
    "text",
    [
        "max_atempts: 2\n",  # a typo in a top-level key
        "max_attempts: 0\n",  # out of range
        "max_test_attempts: 4\n",  # SPEC §9: the Tester has 2-3 tries
        "sandbox:\n  memory: 512\n",  # a typo in a section
        "loop:\n  timeout: 5\n",
        "loop:\n  tail_lines: 1\n",  # below the minimum
        "tests: x\n",  # not a profile key
        "env:\n  DEBUG: 1\n",  # env values must be strings
    ],
)
def test_invalid_config_is_an_error(tmp_path, text):
    with pytest.raises(ConfigError):
        _load(tmp_path, text)


def test_runs_dir_defaults_under_the_home_directory_and_expands_tilde(tmp_path, monkeypatch):
    from pathlib import Path

    monkeypatch.setenv("HOME", str(tmp_path))
    assert Config().runs_dir == Path("~/.patchloop/runs")
    assert Config().runs_dir.expanduser() == tmp_path / ".patchloop" / "runs"


def test_runs_dir_override(tmp_path):
    from pathlib import Path

    assert _load(tmp_path, "runs_dir: /data/runs\n").runs_dir == Path("/data/runs")


def test_git_timeout_default_and_range(tmp_path):
    assert Config().git_timeout_s == 30
    with pytest.raises(ConfigError):
        _load(tmp_path, "git_timeout_s: 0\n")


def test_a_patchloop_yml_in_the_current_directory_is_not_read(tmp_path, monkeypatch):
    (tmp_path / "patchloop.yml").write_text("max_attempts: 2\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert load_config().max_attempts == Config().max_attempts


def test_the_project_file_sets_project_keys_and_the_config_wins(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / "patchloop.yml").write_text(
        "test: pytest -k fast\nlint: ruff check src\nenv:\n  A: project\n  B: project\n",
        encoding="utf-8",
    )
    user = Config.model_validate({"lint": "ruff check .", "env": {"B": "user"}})
    merged = with_project(user, project)
    assert (merged.test, merged.lint) == ("pytest -k fast", "ruff check .")
    assert merged.env == {"A": "project", "B": "user"}


def test_a_project_file_may_not_set_other_keys(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / "patchloop.yml").write_text(
        "llm:\n  base_url: https://x.example\n", encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="llm"):
        with_project(Config(), project)


def test_no_project_file_keeps_the_config(tmp_path):
    assert with_project(Config(), tmp_path) == Config()


def test_a_symlinked_project_file_is_an_error_not_ignored(tmp_path):
    outside = tmp_path / "outside.yml"
    outside.write_text("test: pytest\n", encoding="utf-8")
    project = tmp_path / "proj"
    project.mkdir()
    (project / "patchloop.yml").symlink_to(outside)
    with pytest.raises(ConfigError, match="link"):
        with_project(Config(), project)
