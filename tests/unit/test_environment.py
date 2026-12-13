import urllib.error

from docker.errors import DockerException

from patchloop.config import Config
from patchloop.environment import check_docker, check_ollama, check_python


class FakeDockerClient:
    def __init__(self, version: dict | Exception):
        self._version = version

    def version(self) -> dict:
        if isinstance(self._version, Exception):
            raise self._version
        return self._version


def test_python_version():
    assert check_python((3, 12, 1)).ok
    assert not check_python((3, 11, 9)).ok


def test_docker_is_checked_through_the_same_client_the_run_uses():
    seen = {}

    def connect(timeout):
        seen["timeout"] = timeout
        return FakeDockerClient({"Version": "28.5.1"})

    item = check_docker(Config(check_timeout_s=7), connect)
    assert (item.ok, item.detail, seen["timeout"]) == (True, "28.5.1", 7)


def test_docker_down_is_a_fail_not_a_crash():
    def refused(timeout):
        raise DockerException("Error while fetching server API version")

    assert not check_docker(Config(), refused).ok
    assert not check_docker(Config(), lambda timeout: FakeDockerClient(DockerException("x"))).ok


def test_the_ollama_probe_uses_the_configured_timeout():
    seen = []
    check_ollama(Config(check_timeout_s=3), lambda url, timeout: seen.append(timeout) or {})
    assert seen == [3]


def test_ollama_unreachable_is_a_fail():
    def get(url, timeout):
        raise urllib.error.URLError("refused")

    items = check_ollama(Config(), get)
    assert [i.ok for i in items] == [False]
    assert "ollama.com" in items[0].hint


def test_ollama_model_present_and_missing():
    present = check_ollama(
        Config(), lambda url, timeout: {"models": [{"name": "qwen3.5:9b-q4_K_M"}]}
    )
    assert all(i.ok for i in present)
    missing = check_ollama(Config(), lambda url, timeout: {"models": [{"name": "other:1b"}]})
    assert missing[1].ok is False and missing[1].hint == "ollama pull qwen3.5:9b-q4_K_M"
