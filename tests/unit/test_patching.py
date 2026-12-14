import os

import pytest
from support.projects import write_files

from patchloop.patching import (
    PatchError,
    apply_patch,
    make_diff,
    patch_hash,
    read_text,
    restore_files,
)
from patchloop.schemas import Patch


def test_normal_write(tmp_path):
    (tmp_path / "a.py").write_text("old\n", encoding="utf-8")
    patch = Patch(files={"a.py": "new\n", "pkg/sub/b.py": "x = 1\n"}, explanation="e")
    apply_patch(tmp_path, patch)
    assert (tmp_path / "a.py").read_text() == "new\n"
    assert (tmp_path / "pkg" / "sub" / "b.py").read_text() == "x = 1\n"


def test_newlines_and_unicode_are_written_as_given(tmp_path):
    apply_patch(tmp_path, Patch(files={"a.txt": "ž\r\nč\n"}, explanation="e"))
    assert (tmp_path / "a.txt").read_bytes() == "ž\r\nč\n".encode()


def test_symlinked_file_is_refused_and_target_untouched(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("keep\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    os.symlink(secret, work / "a.py")
    with pytest.raises(PatchError, match="symlink"):
        apply_patch(work, Patch(files={"a.py": "pwned\n"}, explanation="e"))
    assert secret.read_text() == "keep\n"


def test_symlinked_directory_is_refused(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    os.symlink(outside, work / "pkg")
    with pytest.raises(PatchError, match="symlink"):
        apply_patch(work, Patch(files={"pkg/a.py": "x\n"}, explanation="e"))
    assert list(outside.iterdir()) == []


def test_a_bad_path_writes_nothing(tmp_path):
    (tmp_path / "dir").mkdir()
    patch = Patch(files={"good.py": "x\n", "dir": "y\n"}, explanation="e")
    with pytest.raises(PatchError, match="directory"):
        apply_patch(tmp_path, patch)
    assert not (tmp_path / "good.py").exists()


def test_lone_surrogate_is_not_valid_text(tmp_path):
    with pytest.raises(PatchError, match="valid text"):
        apply_patch(tmp_path, Patch(files={"a.py": "\ud800"}, explanation="e"))


def test_hash_ignores_file_order_and_explanation():
    a = Patch(files={"a.py": "1", "b.py": "2"}, explanation="one")
    b = Patch(files={"b.py": "2", "a.py": "1"}, explanation="two")
    assert patch_hash(a) == patch_hash(b)
    assert len(patch_hash(a)) == 64


def test_hash_changes_with_content():
    a = Patch(files={"a.py": "1"}, explanation="x")
    b = Patch(files={"a.py": "2"}, explanation="x")
    assert patch_hash(a) != patch_hash(b)


def test_hash_does_not_confuse_where_a_name_ends_and_content_starts():
    a = Patch(files={"a": "bc"}, explanation="x")
    b = Patch(files={"ab": "c"}, explanation="x")
    assert patch_hash(a) != patch_hash(b)


def _trees(tmp_path):
    """An original tree and a changed copy of it, both empty."""
    original, changed = tmp_path / "orig", tmp_path / "work"
    original.mkdir()
    changed.mkdir()
    return original, changed


def test_diff_of_modified_and_new_files(tmp_path):
    original, changed = _trees(tmp_path)
    (original / "a.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
    (changed / "a.py").write_text("x = 1\ny = 3\n", encoding="utf-8")
    (changed / "new.py").write_text("z = 0\n", encoding="utf-8")
    diff = make_diff(original, changed, ["new.py", "a.py"])
    assert diff == (
        "--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,2 @@\n x = 1\n-y = 2\n+y = 3\n"
        "--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+z = 0\n"
    )


def test_unchanged_and_absent_files_are_left_out(tmp_path):
    original, changed = _trees(tmp_path)
    (original / "same.py").write_text("x\n", encoding="utf-8")
    (changed / "same.py").write_text("x\n", encoding="utf-8")
    assert make_diff(original, changed, ["same.py", "gone.py", "never.py"]) == ""


def test_missing_final_newline_is_marked(tmp_path):
    original, changed = _trees(tmp_path)
    (original / "a.txt").write_text("a", encoding="utf-8")
    (changed / "a.txt").write_text("b", encoding="utf-8")
    diff = make_diff(original, changed, ["a.txt"])
    assert diff.endswith("-a\n\\ No newline at end of file\n+b\n\\ No newline at end of file\n")


def test_diff_refuses_symlinks(tmp_path):
    original, changed = _trees(tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("token\n", encoding="utf-8")
    os.symlink(secret, changed / "a.py")
    with pytest.raises(PatchError, match="symlink"):
        make_diff(original, changed, ["a.py"])


def test_diff_refuses_binary_files(tmp_path):
    original, changed = _trees(tmp_path)
    (changed / "b.bin").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(PatchError, match="UTF-8"):
        make_diff(original, changed, ["b.bin"])


def test_restore_puts_files_back_and_removes_new_ones(tmp_path):
    original, work = _trees(tmp_path)
    (original / "a.py").write_text("old\n", encoding="utf-8")
    (work / "a.py").write_text("patched\n", encoding="utf-8")
    (work / "pkg").mkdir()
    (work / "pkg" / "new.py").write_text("x\n", encoding="utf-8")
    restore_files(original, work, ["a.py", "pkg/new.py", "never.py"])
    assert (work / "a.py").read_text() == "old\n"
    assert not (work / "pkg" / "new.py").exists()


def test_restore_replaces_a_symlink_without_touching_its_target(tmp_path):
    original, work = _trees(tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("keep\n", encoding="utf-8")
    (original / "a.py").write_text("old\n", encoding="utf-8")
    os.symlink(secret, work / "a.py")
    restore_files(original, work, ["a.py"])
    assert (work / "a.py").read_text() == "old\n" and not (work / "a.py").is_symlink()
    assert secret.read_text() == "keep\n"


def test_restore_refuses_a_symlinked_directory(tmp_path):
    original, work = _trees(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "new.py").write_text("keep\n", encoding="utf-8")
    os.symlink(outside, work / "pkg")
    with pytest.raises(PatchError, match="symlink"):
        restore_files(original, work, ["pkg/new.py"])
    assert (outside / "new.py").read_text() == "keep\n"


def test_a_file_where_a_directory_is_needed_is_a_patch_error(tmp_path):
    (tmp_path / "tests").write_text("i am a file\n", encoding="utf-8")
    with pytest.raises(PatchError, match="not a directory"):
        apply_patch(tmp_path, Patch(files={"tests/test_x.py": "x\n"}, explanation="e"))


def test_an_empty_new_file_is_a_git_block_the_plain_diff_cannot_express(tmp_path):
    from patchloop.patching import make_diff

    old = write_files(tmp_path / "old", {"a.py": "x\n"})
    new = write_files(tmp_path / "new", {"a.py": "x\n", "pkg/__init__.py": ""})
    diff = make_diff(old, new, ["a.py", "pkg/__init__.py"])
    assert diff == "diff --git a/pkg/__init__.py b/pkg/__init__.py\nnew file mode 100644\n"


def test_the_final_newline_of_the_original_is_kept(tmp_path):
    from patchloop.patching import keep_final_newline

    root = write_files(tmp_path, {"a.py": "x\n", "b.py": "y", "e.py": "z\n"})
    files = {"a.py": "x = 1", "b.py": "y = 1", "e.py": "", "new.py": "n", "c.py": "c\n"}
    crlf = write_files(tmp_path / "crlf", {"w.py": "a\r\nb\r\n"})
    assert keep_final_newline(crlf, {"w.py": "a\r\nb"}) == {"w.py": "a\r\nb\r\n"}
    assert keep_final_newline(root, files) == {
        "a.py": "x = 1\n",  # the original ended with a newline, the model dropped it
        "b.py": "y = 1",  # the original had none: left as the model wrote it
        "e.py": "",  # an emptied file stays empty
        "new.py": "n",  # a new file has no original to follow
        "c.py": "c\n",
    }


def test_a_path_below_an_existing_file_is_refused_before_anything_is_written(tmp_path):
    write_files(tmp_path, {"pkg/calc.py": "x = 1\n"})
    with pytest.raises(PatchError, match="not a directory"):
        read_text(tmp_path, "pkg/calc.py/x.py")
    patch = Patch(files={"a.py": "a\n", "pkg/calc.py/x.py": "b\n"}, explanation="e")
    with pytest.raises(PatchError, match="not a directory"):
        apply_patch(tmp_path, patch)
    assert not (tmp_path / "a.py").exists()
