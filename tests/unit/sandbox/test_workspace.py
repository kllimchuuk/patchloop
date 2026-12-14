import pytest
from support.projects import write_files
from support.sandbox import workspace

from patchloop.sandbox import make_workspace, remove_workspace


def test_copy_skips_ignored_and_leaves_original(tmp_path):
    project = tmp_path / "proj"
    (project / ".git").mkdir(parents=True)
    (project / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    (project / ".venv").mkdir()
    (project / "pkg" / "__pycache__").mkdir(parents=True)
    (project / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")

    work = make_workspace(project, parent=tmp_path)

    assert (work / "pkg" / "mod.py").read_text(encoding="utf-8") == "x = 1\n"
    assert not (work / ".git").exists()
    assert not (work / ".venv").exists()
    assert not (work / "pkg" / "__pycache__").exists()
    (work / "pkg" / "mod.py").write_text("x = 2\n", encoding="utf-8")
    assert (project / "pkg" / "mod.py").read_text(encoding="utf-8") == "x = 1\n"


def test_symlinks_are_copied_as_links_not_followed(tmp_path):
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "key").write_text("private", encoding="utf-8")
    project = tmp_path / "proj"
    project.mkdir()
    (project / "outside").symlink_to(secret)
    (project / "loop").symlink_to(project)
    (project / "dangling").symlink_to(tmp_path / "missing")

    work = make_workspace(project, parent=tmp_path)

    assert (work / "outside").is_symlink() and (work / "loop").is_symlink()
    assert (work / "dangling").is_symlink()


def test_workspace_is_removed_after_use(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    with workspace(project, parent=tmp_path) as work:
        assert work.is_dir()
    assert not work.exists()
    assert project.is_dir()


def test_remove_refuses_directories_it_did_not_create(tmp_path):
    lookalike = tmp_path / "patchloop-demo"  # a user project with the same prefix
    lookalike.mkdir()
    with pytest.raises(ValueError):
        remove_workspace(lookalike)
    assert lookalike.exists()


def test_env_files_are_left_out_by_default(tmp_path):
    project = tmp_path / "proj"
    (project / "sub").mkdir(parents=True)
    for name in (".env", ".env.local", "sub/.env", ".env.example"):
        (project / name).write_text("SECRET=1\n", encoding="utf-8")

    work = make_workspace(project, parent=tmp_path)
    assert not (work / ".env").exists() and not (work / ".env.local").exists()
    assert not (work / "sub" / ".env").exists()
    assert (work / ".env.example").exists()

    with_env = make_workspace(project, parent=tmp_path, copy_env=True)
    assert (with_env / ".env").exists() and (with_env / "sub" / ".env").exists()


def test_missing_project_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        make_workspace(tmp_path / "nope")


def test_directories_made_read_only_in_the_sandbox_are_removed(tmp_path):
    project = write_files(tmp_path / "proj", {"a.py": "x = 1\n"})
    work = make_workspace(project, parent=tmp_path)
    locked = work / "locked" / "deeper"
    locked.mkdir(parents=True)
    (locked / "f.txt").write_text("x")
    locked.chmod(0o555)
    (work / "locked").chmod(0)  # not even listable
    remove_workspace(work)
    assert not work.exists()


def test_a_failed_copy_leaves_no_temp_directory(tmp_path):
    project = write_files(tmp_path / "proj", {"a.py": "x = 1\n", "b.py": "y = 2\n"})
    (project / "b.py").chmod(0)
    parent = tmp_path / "ws"
    parent.mkdir()
    with pytest.raises(OSError):
        make_workspace(project, parent=parent)
    (project / "b.py").chmod(0o644)
    assert list(parent.iterdir()) == []


@pytest.mark.parametrize("name", [".envrc", ".netrc", ".pypirc", "secrets.env", "prod.env"])
def test_secret_files_beyond_dotenv_are_left_out_by_default(tmp_path, name):
    project = write_files(tmp_path / "proj", {"a.py": "x = 1\n", name: "TOKEN=1\n"})
    work = make_workspace(project, parent=tmp_path)
    assert not (work / name).exists()
    remove_workspace(work)


def test_removal_never_changes_the_mode_of_a_linked_directory_outside(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    outside.chmod(0o555)
    project = write_files(tmp_path / "proj", {"a.py": "x = 1\n"})
    work = make_workspace(project, parent=tmp_path)
    (work / "link").symlink_to(outside, target_is_directory=True)
    remove_workspace(work)
    assert oct(outside.stat().st_mode & 0o777) == oct(0o555)
    outside.chmod(0o755)


def test_a_failed_cleanup_after_a_failed_copy_keeps_the_copy_error(tmp_path, monkeypatch):
    import patchloop.sandbox.workspace as workspace_module

    project = write_files(tmp_path / "proj", {"a.py": "x = 1\n"})

    def broken_copy(project, root, copy_env):
        raise OSError("disk full")

    def stuck(path):
        raise PermissionError("cannot remove")

    monkeypatch.setattr(workspace_module, "_copy", broken_copy)
    monkeypatch.setattr(workspace_module, "remove_workspace", stuck)
    with pytest.raises(OSError, match="disk full") as raised:
        make_workspace(project, parent=tmp_path)
    assert any("was not removed" in note for note in raised.value.__notes__)
