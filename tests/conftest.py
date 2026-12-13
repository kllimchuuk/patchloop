import docker
import pytest
from support.projects import make_buggy_project

from patchloop.config import Config


@pytest.fixture(scope="module")
def docker_client():
    """A live Docker client with the default base image present; skips when there is none."""
    try:
        client = _connect_docker()
    except docker.errors.DockerException as exc:
        pytest.skip(f"Docker is not available: {exc}")
    return client


def _connect_docker() -> docker.DockerClient:
    client = docker.from_env()
    client.ping()
    client.images.pull(Config().sandbox.base_image)
    return client


@pytest.fixture
def buggy_project(tmp_path):
    return make_buggy_project(tmp_path / "proj")
