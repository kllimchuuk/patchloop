"""Environment checks behind `patchloop check`. Each check returns a result, never raises."""

import json
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

import docker
from docker import DockerClient
from docker.errors import DockerException
from requests.exceptions import RequestException

from patchloop.config import Config

MIN_PYTHON = (3, 12)  # requires-python in pyproject.toml (decision 17)


@dataclass(frozen=True)
class CheckItem:
    name: str
    ok: bool
    detail: str
    hint: str = ""


def check_python(version: tuple[int, ...] = tuple(sys.version_info[:3])) -> CheckItem:
    text = ".".join(str(part) for part in version)
    if tuple(version[:2]) >= MIN_PYTHON:
        return CheckItem("Python", True, text)
    return CheckItem("Python", False, text, "patchloop needs Python 3.12 or newer")


def _connect(timeout: float) -> DockerClient:
    return docker.from_env(timeout=int(max(timeout, 1)))


def _docker_version(connect: Callable[[float], DockerClient], timeout: float) -> str:
    return str(connect(timeout).version().get("Version", "?"))


def check_docker(config: Config, connect: Callable[[float], DockerClient] = _connect) -> CheckItem:
    """Ask the daemon through docker-py, the client `fix` uses: the `docker` command may talk to
    another endpoint (a CLI context) than the one docker-py finds."""
    hint = "start Docker Desktop (or the Docker daemon) and try again"
    try:
        version = _docker_version(connect, config.check_timeout_s)
    except (DockerException, RequestException, OSError) as exc:
        return CheckItem("Docker", False, f"daemon is not reachable ({exc})", hint)
    return CheckItem("Docker", True, version)


def _http_get_json(url: str, timeout: float) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.load(response)


def _model_name(litellm_model: str) -> str:
    return litellm_model.split("/", 1)[1] if "/" in litellm_model else litellm_model


def check_ollama(
    config: Config, http_get: Callable[[str, float], dict] = _http_get_json
) -> list[CheckItem]:
    base = config.llm.base_url.rstrip("/")
    try:
        tags = http_get(f"{base}/api/tags", config.check_timeout_s)
    except (OSError, urllib.error.URLError, ValueError) as exc:
        hint = "install Ollama (https://ollama.com) and start it"
        return [CheckItem("Ollama", False, f"not reachable at {base} ({exc})", hint)]
    items = [CheckItem("Ollama", True, base)]
    wanted = _model_name(config.llm.model)
    installed = {entry.get("name", "") for entry in tags.get("models", [])}
    present = wanted in installed or f"{wanted}:latest" in installed
    if present:
        items.append(CheckItem("Model", True, wanted))
    else:
        detail = f"{wanted} is not installed"
        items.append(CheckItem("Model", False, detail, f"ollama pull {wanted}"))
    return items


def check_environment(config: Config) -> list[CheckItem]:
    return [check_python(), check_docker(config), *check_ollama(config)]
