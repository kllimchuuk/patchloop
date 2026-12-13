"""Real-container checks. Opt-in: `uv run pytest -m docker`. Needs a running Docker daemon."""

import pytest
from support.sandbox import workspace

from patchloop.config import Config, SandboxConfig
from patchloop.sandbox import SandboxError, ensure_image, make_workspace, run_in_sandbox

pytestmark = pytest.mark.docker

BASE = Config().sandbox.base_image


def sandbox(docker_client, tmp_path, **limits):
    config = SandboxConfig(base_image=BASE, **limits)
    project = tmp_path / "proj"
    project.mkdir()
    (project / "a.txt").write_text("original\n", encoding="utf-8")
    image = ensure_image(docker_client, config, {"requirements.txt": b""}, "")
    return config, image, project, make_workspace(project, parent=tmp_path)


def test_workspace_written_in_the_container_can_be_removed(docker_client, tmp_path):
    config, image, project, _ = sandbox(docker_client, tmp_path)
    code = "import os; os.makedirs('__pycache__/x'); open('__pycache__/x/f','w').write('1')"
    with workspace(project, parent=tmp_path) as work:
        result = run_in_sandbox(docker_client, config, image, work, py(code))
        assert result.exit_code == 0, result.stderr
    assert not work.exists()


def py(code):
    return ["python", "-c", code]


def test_prepared_image_is_labelled(docker_client, tmp_path):
    _, image, _, _ = sandbox(docker_client, tmp_path)
    assert docker_client.images.get(image).labels.get("patchloop") == "env"


def test_build_memory_limit_is_enforced(docker_client):
    config = SandboxConfig(base_image=BASE, build_memory_mb=256)
    hog = "python -c 'bytearray(600_000_000)'"
    with pytest.raises(SandboxError, match="build failed"):
        ensure_image(docker_client, config, {}, hog)


def test_network_is_unreachable(docker_client, tmp_path):
    config, image, _, work = sandbox(docker_client, tmp_path)
    code = "import socket; socket.create_connection(('1.1.1.1', 80), timeout=3)"
    result = run_in_sandbox(docker_client, config, image, work, py(code))
    assert result.exit_code != 0 and "unreachable" in result.stderr.lower()


def test_runs_as_non_root_and_can_write_the_workspace(docker_client, tmp_path):
    config, image, project, work = sandbox(docker_client, tmp_path)
    code = "import os; open('b.txt','w').write(str(os.getuid()))"  # like a pytest cache
    result = run_in_sandbox(docker_client, config, image, work, py(code))
    assert result.exit_code == 0, result.stderr
    assert (work / "b.txt").read_text(encoding="utf-8") != "0"
    assert not (project / "b.txt").exists()  # the original is untouched


def test_root_filesystem_is_read_only_but_tmp_is_writable(docker_client, tmp_path):
    config, image, _, work = sandbox(docker_client, tmp_path)
    code = (
        "import getpass, tempfile; tempfile.NamedTemporaryFile(dir='/tmp').write(b'x');"
        "print(getpass.getuser()); open('/usr/x', 'w')"
    )
    result = run_in_sandbox(docker_client, config, image, work, py(code))
    assert result.exit_code != 0 and "Read-only file system" in result.stderr
    assert result.stdout.strip() == "patchloop"


def test_large_files_are_refused(docker_client, tmp_path):
    config, image, _, work = sandbox(docker_client, tmp_path, max_file_mb=1)
    code = "open('big', 'wb').write(b'x' * 2_000_000)"
    result = run_in_sandbox(docker_client, config, image, work, py(code))
    assert result.exit_code != 0 and "File too large" in result.stderr


def test_timeout_kills_the_container(docker_client, tmp_path):
    config, image, _, work = sandbox(docker_client, tmp_path, run_timeout_s=3)
    result = run_in_sandbox(docker_client, config, image, work, py("while True: pass"))
    assert result.timed_out and result.duration_s < 15


def test_memory_limit_is_enforced(docker_client, tmp_path):
    config, image, _, work = sandbox(docker_client, tmp_path, memory_mb=64)
    result = run_in_sandbox(docker_client, config, image, work, py("x = bytearray(400_000_000)"))
    assert result.exit_code != 0 and (result.oom_killed or result.exit_code == 137)


def test_no_leftover_containers(docker_client, tmp_path):
    config, image, _, work = sandbox(docker_client, tmp_path)
    run_in_sandbox(docker_client, config, image, work, py("print('hi')"))
    assert docker_client.containers.list(all=True, filters={"label": "patchloop"}) == []
