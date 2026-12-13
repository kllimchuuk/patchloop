"""Runtime configuration: defaults below, overridden by `patchloop.yml` files (SPEC §6).

Two files, with different rights (decision 34). The one given with `--config` belongs to the user
and may set anything. The one in the project may set only how the project is built and checked
(`PROJECT_KEYS`): a cloned repository must not be able to send its code to another model server
or loosen the sandbox. Unknown keys are an error, so a typo never passes silently.
"""

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

CONFIG_FILE = "patchloop.yml"
PROJECT_KEYS = ("image", "install", "build", "test", "lint", "env")


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LlmConfig(_Section):
    model: str = "ollama_chat/qwen3.5:9b-q4_K_M"  # LiteLLM name: <provider>/<model>
    base_url: str = "http://localhost:11434"
    timeout_s: float = Field(120.0, gt=0)
    num_ctx: int = Field(16384, ge=2048)  # Ollama default (4096) is too small
    thinking: bool = False  # the model's reasoning mode: slower, not better on small tasks


class SandboxConfig(_Section):
    base_image: str = "python:3.12-slim"
    image_repository: str = "patchloop-env"  # prepared images are tagged <repository>:<hash>
    user: str | None = Field(None, pattern=r"^\d+(:\d+)?$")  # "uid[:gid]"; None = the host user
    memory_mb: int = Field(1024, ge=64)
    cpus: float = Field(1.0, gt=0)
    pids_limit: int = Field(256, ge=16)
    tmp_mb: int = Field(256, ge=16)  # tmpfs at /tmp; the root filesystem is read-only
    max_open_files: int = Field(1024, ge=64)
    max_file_mb: int = Field(512, ge=1)  # largest file a process may write
    run_timeout_s: float = Field(120.0, gt=0)  # one container run, not the whole task
    prepare_timeout_s: float = Field(900.0, gt=0)  # image build, with network
    build_memory_mb: int = Field(2048, ge=256)  # the build runs dependency install code too
    output_limit_bytes: int = Field(200_000, ge=1024)  # the tail is kept
    copy_env: bool = False  # copy the project's .env into the sandbox (it may hold real secrets)


class LoopConfig(_Section):
    total_timeout_s: float = Field(1800.0, gt=0)  # whole run, not one container (SPEC §8)
    tail_lines: int = Field(40, ge=5)  # lines of raw output kept when the parser finds nothing
    context_chars: int = Field(24_000, ge=2000)  # code shown to the Programmer in one prompt
    max_file_chars: int = Field(12_000, ge=500)  # a bigger file is shown as an excerpt only
    excerpt_lines: int = Field(40, ge=5)  # lines on each side of the failing line in an excerpt


class Config(_Section):
    language: str = "en"  # language of explanations returned by the system
    max_attempts: int = Field(4, ge=1, le=10)  # Programmer attempts (SPEC §8)
    max_test_attempts: int = Field(3, ge=1, le=3)  # Tester attempts, then on without a test (§9)
    llm: LlmConfig = LlmConfig()
    sandbox: SandboxConfig = SandboxConfig()
    loop: LoopConfig = LoopConfig()
    # Per-project overrides of the language profile defaults (SPEC §6); None = keep the default.
    image: str | None = None
    install: str | None = None
    build: str | None = None
    test: str | None = None
    lint: str | None = None
    git_timeout_s: float = Field(30.0, gt=0)  # one git call in `patchloop apply`
    check_timeout_s: float = Field(10.0, gt=0)  # one probe of `patchloop check` (Docker, Ollama)
    # Tools the profile installs next to the project's dependencies, pinned: their output is
    # parsed and ruff's default rules change between versions (decision 34).
    tool_versions: dict[str, str] = {
        "pytest": "9.2.0",
        "ruff": "0.17.7",
        "pytest-django": "4.14.0",
        "httpx": "0.29.0",
    }
    runs_dir: Path = Path("~/.patchloop/runs")  # run records until the database (step 7)
    env: dict[str, str] = {}  # only these variables reach the container, never the host's


class ConfigError(ValueError):
    """The configuration file is unreadable or invalid."""


def _read_mapping(path: Path) -> dict:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")
    return raw


def _validate(path: Path, raw: dict) -> Config:
    try:
        return Config.model_validate(raw)
    except ValueError as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def load_config(path: Path | None = None) -> Config:
    """The user's configuration from `path` (`--config`), or the defaults.

    A `patchloop.yml` in the current directory is not read: it may be a project's file, which
    has fewer rights (see `with_project`).
    """
    if path is None:
        return Config()
    return _validate(path, _read_mapping(path))


def with_project(config: Config, project: Path) -> Config:
    """`config` with the project keys from `<project>/patchloop.yml` filled in.

    The order is: profile defaults < the project's file < the user's `--config`. `env` is merged
    the same way, key by key. Any other key in the project's file is an error.
    """
    path = project / CONFIG_FILE
    if path.is_symlink():
        raise ConfigError(f"{path} is a symbolic link; a project's file must be a regular file")
    if not path.is_file():
        return config
    raw = _read_mapping(path)
    foreign = sorted(set(raw) - set(PROJECT_KEYS))
    if foreign:
        raise ConfigError(
            f"{path}: a project may set only {', '.join(PROJECT_KEYS)}; "
            f"move {', '.join(foreign)} to the file given with --config"
        )
    own = _validate(path, raw)
    update = {key: getattr(own, key) for key in raw if key not in config.model_fields_set}
    update["env"] = {**own.env, **config.env}
    return config.model_copy(update=update)
