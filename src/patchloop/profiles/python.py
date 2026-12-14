"""Python profile: detection, manifests, default commands (SPEC §6)."""

import posixpath
import re
import shlex
import tomllib
from pathlib import Path
from typing import Literal

from patchloop.config import Config
from patchloop.context.files import is_test_path
from patchloop.patching import PatchError, resolve_inside
from patchloop.profiles.base import ProfileError, ProjectSetup, TestVerdict
from patchloop.profiles.python_errors import Stage, parse_check
from patchloop.sandbox.runner import WORKDIR, ExecResult
from patchloop.schemas import CheckResult

Variant = Literal["django", "fastapi", "generic"]
MAX_MANIFEST_BYTES = 1_000_000
# No -x: every failing test is counted and listed, so progress between attempts shows (SPEC §8).
DEFAULT_TEST = "pytest -q -p no:cacheprovider"
FILE_TEST = "pytest -x -q -p no:cacheprovider"  # one generated file: its first failure is enough
# A failed assertion is what a test of a bug should end with, wherever it is raised.
ASSERTION_MESSAGES = ("assert", "AssertionError", "Failed:")  # "Failed:" = pytest.fail, raises
GENERATED_REQUIREMENTS = ".patchloop/pyproject-requirements.txt"
TEST_GROUPS = {"dev", "test", "tests", "testing"}  # extras that usually hold pytest and plugins
# Phase 2 has no network, so the project is not installed: its files are put on the path.
# Bytecode goes to the per-container /tmp, never into the workspace: a stale .pyc (same size, same
# second as the patched source) would make the checks run the code from before the patch.
PYTHON_ENV = {
    "PYTHONPATH": f"{WORKDIR}:{WORKDIR}/src",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONPYCACHEPREFIX": "/tmp/pycache",
    # Without a terminal pytest assumes 80 columns and cuts the failure line of its summary to
    # "...", which hides what failed (the parser also reads the full message from the report).
    "COLUMNS": "1000",
}
SETTINGS_RE = re.compile(r"""DJANGO_SETTINGS_MODULE["']\s*,\s*["']([\w.]+)["']""")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*")
INCLUDE_RE = re.compile(r"^\s*(?:-r|--requirement|-c|--constraint)\s*=?\s*(\S+)")
MISSING_MODULE_RE = re.compile(r"No module named '([\w.]+)'")
# Files that configure the checks themselves; a patch that writes one could make them pass.
CHECK_CONFIG = {
    "conftest.py",
    "pytest.ini",
    ".pytest.ini",
    "pytest.toml",  # pytest 9 reads it first
    ".pytest.toml",
    "tox.ini",
    "setup.cfg",
    "pyproject.toml",
    "ruff.toml",
    ".ruff.toml",
    "sitecustomize.py",
    "usercustomize.py",
}


def _inside(project: Path, relative: str) -> Path | None:
    try:
        return resolve_inside(project, relative)
    except PatchError:
        return None


def _read(project: Path, relative: str) -> bytes | None:
    """Read a regular file inside the project; big files and a symlink anywhere in the path are
    ignored, since the image build that receives the file has network access."""
    path = _inside(project, relative)
    if path is None or not path.is_file() or path.stat().st_size > MAX_MANIFEST_BYTES:
        return None
    return path.read_bytes()


def _included_files(name: str, content: bytes) -> list[str]:
    """Files that a requirements file includes with -r, kept inside the project."""
    included = []
    for line in content.decode("utf-8", errors="replace").splitlines():
        match = INCLUDE_RE.match(line)
        if not match:
            continue
        path = posixpath.normpath(posixpath.join(posixpath.dirname(name), match.group(1)))
        if not (path.startswith("..") or posixpath.isabs(path)):
            included.append(path)
    return included


def _requirement_files(project: Path) -> dict[str, bytes]:
    """Top-level requirements*.txt plus the files they include with -r."""
    found: dict[str, bytes] = {}
    queue = sorted(p.name for p in project.glob("requirements*.txt"))
    while queue:
        name = queue.pop(0)
        if name in found:
            continue
        content = _read(project, name)
        if content is not None:
            found[name] = content
            queue += _included_files(name, content)
    return found


def _pyproject_requirements(content: bytes) -> list[str]:
    """Dependencies from pyproject.toml, without the project itself (PEP 621 and PEP 735)."""
    try:
        data = tomllib.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ProfileError(f"cannot parse pyproject.toml: {exc}") from exc
    project = data.get("project", {})
    requirements = [r for r in project.get("dependencies", []) if isinstance(r, str)]
    for name, group in project.get("optional-dependencies", {}).items():
        if name.lower() in TEST_GROUPS:
            requirements += [r for r in group if isinstance(r, str)]
    for name, group in data.get("dependency-groups", {}).items():
        if name.lower() in TEST_GROUPS:
            requirements += [r for r in group if isinstance(r, str)]  # skips include-group tables
    return requirements


def _dependency_names(manifests: dict[str, bytes], generated: list[str]) -> set[str]:
    lines = list(generated)
    for name, content in manifests.items():
        if name.endswith(".txt"):
            lines += content.decode("utf-8", errors="replace").splitlines()
    names = set()
    for line in lines:
        match = NAME_RE.match(line.strip())
        if match:
            names.add(re.sub(r"[-_.]+", "-", match.group(0)).lower())
    return names


def _add_pyproject_manifest(project: Path, manifests: dict[str, bytes]) -> list[str]:
    """Put the pyproject.toml dependencies into `manifests` as a generated requirements file."""
    pyproject = _read(project, "pyproject.toml")
    generated = _pyproject_requirements(pyproject) if pyproject is not None else []
    if generated:
        manifests[GENERATED_REQUIREMENTS] = ("\n".join(generated) + "\n").encode()
    return generated


def _pinned(tools: list[str], versions: dict[str, str]) -> list[str]:
    return [f"{tool}=={versions[tool]}" if tool in versions else tool for tool in tools]


def _exists_inside(workdir: Path, relative: str) -> bool:
    path = _inside(workdir, relative)
    return path is not None and path.exists()


def _is_project_module(workdir: Path, top: str) -> bool:
    """A package directory or a module file at the top level or under `src/` (PYTHONPATH)."""
    candidates = (f"{root}{top}{suffix}" for root in ("", "src/") for suffix in ("", ".py"))
    return any(_exists_inside(workdir, candidate) for candidate in candidates)


def _variant(project: Path, names: set[str]) -> tuple[Variant, dict[str, str], list[str]]:
    """Framework variant, its environment and the extra tools to install next to pytest."""
    env = dict(PYTHON_ENV)
    tools = ["pytest", "ruff"]  # what the profile itself runs
    manage = _read(project, "manage.py")
    if manage is not None:
        tools.append("pytest-django")
        match = SETTINGS_RE.search(manage.decode("utf-8", errors="replace"))
        if match:
            env["DJANGO_SETTINGS_MODULE"] = match.group(1)
        return "django", env, tools
    if "fastapi" in names:
        return "fastapi", env, [*tools, "httpx"]  # httpx is needed by fastapi.testclient
    return "generic", env, tools


class PythonProfile:
    name = "python"
    test_framework = "pytest"
    generated_test_path = "tests/test_patchloop_generated.py"

    def detect(self, project: Path) -> bool:
        if any((project / m).is_file() for m in ("pyproject.toml", "setup.py", "setup.cfg")):
            return True
        return any(project.glob("requirements*.txt")) or any(project.glob("*.py"))

    def setup(self, project: Path, config: Config) -> ProjectSetup:
        manifests = _requirement_files(project)
        generated = _add_pyproject_manifest(project, manifests)
        variant, env, tools = _variant(project, _dependency_names(manifests, generated))
        files = [f"-r {name}" for name in sorted(manifests)]
        tools = _pinned(tools, config.tool_versions)
        install = "pip install --no-cache-dir " + " ".join([*files, *tools])
        return ProjectSetup(
            profile=self.name,
            variant=variant,
            image=config.image or config.sandbox.base_image,
            manifests=manifests,
            install=config.install or install,
            build=config.build or "python -m compileall -q .",
            lint=config.lint or "ruff check --output-format=concise .",
            test=config.test or DEFAULT_TEST,
            env={**env, **config.env},
        )

    def parse_check(self, stage: Stage, result: ExecResult, tail_lines: int) -> CheckResult:
        return parse_check(stage, result, tail_lines)

    def test_file_command(self, setup: ProjectSetup, path: str) -> str:
        """Always plain pytest on one file: appending a path to a custom `test` command (a
        `make` target, `pytest tests/unit`) would not narrow it to that file."""
        return f"{FILE_TEST} {shlex.quote(path)}"

    def parse_test_file(self, result: ExecResult, tail_lines: int) -> CheckResult:
        return parse_check("tests", result, tail_lines, empty_ok=False)

    def missing_modules(self, results: list[CheckResult], workdir: Path) -> list[str]:
        names = {
            match.group(1).split(".")[0]
            for result in results
            for failure in result.failures
            for match in MISSING_MODULE_RE.finditer(f"{failure.message}\n{failure.raw_tail}")
        }
        return sorted(name for name in names if not _is_project_module(workdir, name))

    def refuses_change(self, path: str, exists: bool) -> str | None:
        name = path.rsplit("/", 1)[-1]
        if name in CHECK_CONFIG:
            return f"the patch writes {path}, which configures the checks"
        if exists and is_test_path(path):
            return f"the patch changes the existing test file {path}"
        return None

    def classify_test_run(self, result: CheckResult, path: str) -> TestVerdict:
        """`reproduces`: every failure is an assertion, or an exception raised inside the
        project's code (the bug itself). Anything else that happens in the test file (a missing
        name, attribute or fixture, a bad call), a collection error, a timeout or unparsed
        output means the test is wrong, not the code."""
        if result.passed:
            return "passes"
        if any(f.kind == "runtime" or f.symbol is None for f in result.failures):
            return "broken"  # symbol None: a collection error or output the parser cannot read
        for failure in result.failures:
            if failure.message.startswith(ASSERTION_MESSAGES):
                continue
            if failure.file is not None and failure.file != path:
                continue
            return "broken"
        return "reproduces"
