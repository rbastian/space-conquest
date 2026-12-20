"""Acceptance tests for scon-3r6.5: remove the LangChain/LangGraph/boto3 dependencies.

Interface assumed by these tests
--------------------------------
Only ``pyproject.toml`` and ``uv.lock`` at the repository root.

- AC1: no dependency list in pyproject.toml (runtime, extras, groups) names a
  removed package, and nothing imports one.
- AC3: uv.lock holds no removed package and matches pyproject.toml. The tests do
  not inspect .venv: ``uv run`` leaves old packages installed in other checkouts.
- AC4: whatever the tests need must come with the ``dev`` extra. In particular
  ``fastapi.testclient`` needs ``httpx`` (or ``httpx2``), which today arrives
  only through the packages being removed.
- AC5: ``uv run pytest`` and ``uv run ruff check`` are the gate itself.
  ``uv run ty check`` is not covered here.
"""

import ast
import re
import shutil
import subprocess
from pathlib import Path

import pytest

try:
    import tomllib  # ty: ignore[import-not-found]
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib  # ty: ignore[import-not-found]

ROOT = Path(__file__).resolve().parents[1]

# A package name (distribution or import spelling) that the bead removes.
REMOVED = re.compile(r"(langchain([-_].*)?|langgraph([-_].*)?|boto3|tenacity)")


def _toml(name):
    return tomllib.loads((ROOT / name).read_text(encoding="utf-8"))


def _name(requirement):
    match = re.match(r"\s*([A-Za-z0-9._-]+)", requirement)
    assert match, requirement
    return re.sub(r"[-_.]+", "-", match.group(1)).lower()


def _extras(requirement):
    match = re.match(r"[^\[;<>=!~]*\[([^\]]*)\]", requirement)
    return {e.strip() for e in match.group(1).split(",")} if match else set()


def _runtime_requirements():
    return {_name(r): r for r in _toml("pyproject.toml")["project"]["dependencies"]}


def _all_requirements():
    data = _toml("pyproject.toml")
    lists = [data["project"]["dependencies"]]
    lists += data["project"].get("optional-dependencies", {}).values()
    lists += data.get("dependency-groups", {}).values()
    return [r for group in lists for r in group if isinstance(r, str)]


def _locked_packages():
    return {p["name"]: p for p in _toml("uv.lock")["package"]}


def _installed_with_dev_extra():
    """Names of every locked package that the project plus its dev extra pulls in."""
    packages = _locked_packages()
    project = packages["space-conquest"]
    pending = [*project["dependencies"], *project["optional-dependencies"]["dev"]]
    seen = set()
    while pending:
        dependency = pending.pop()
        name = dependency["name"]
        for extra in [None, *dependency.get("extra", [])]:
            if (name, extra) in seen:
                continue
            seen.add((name, extra))
            package = packages[name]
            if extra is None:
                pending += package.get("dependencies", [])
            else:
                pending += package.get("optional-dependencies", {}).get(extra, [])
    return {name for name, _ in seen}


def test_ac1_pyproject_declares_no_removed_dependency():
    offenders = [r for r in _all_requirements() if REMOVED.fullmatch(_name(r))]

    assert offenders == []


def test_ac1_no_code_imports_a_removed_package():
    files = [*ROOT.glob("*.py")]
    for directory in ("src", "tests", "scripts", "examples"):
        files += (ROOT / directory).rglob("*.py")

    offenders = []
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                modules = [node.module or ""]
            else:
                continue
            offenders += [
                f"{path.relative_to(ROOT)}: {module}"
                for module in modules
                if REMOVED.fullmatch(module.split(".")[0])
            ]

    assert offenders == []


@pytest.mark.parametrize("name", ["pydantic", "textual", "fastapi", "uvicorn", "websockets"])
def test_ac2_runtime_dependency_is_retained(name):
    assert name in _runtime_requirements()


def test_ac2_uvicorn_keeps_the_standard_extra():
    assert "standard" in _extras(_runtime_requirements()["uvicorn"])


def test_ac3_lock_holds_no_removed_package():
    packages = _locked_packages()
    offenders = {name for name in packages if REMOVED.fullmatch(name)}

    # scon-h19: google-genai itself requires tenacity. Allow it only on that account.
    # (`_locked_packages` keeps one entry per name, so read every locked entry here.)
    dependents = set()
    for package in _toml("uv.lock")["package"]:
        groups = [package.get("dependencies", [])]
        groups += package.get("optional-dependencies", {}).values()
        groups += package.get("dev-dependencies", {}).values()
        if any(d["name"] == "tenacity" for group in groups for d in group):
            dependents.add(package["name"])
    if dependents == {"google-genai"}:
        offenders.discard("tenacity")

    assert sorted(offenders) == []


def test_ac3_lock_is_up_to_date_with_pyproject():
    uv = shutil.which("uv")
    assert uv, "uv is not on PATH"

    result = subprocess.run(
        [uv, "lock", "--check", "--offline"], cwd=ROOT, capture_output=True, text=True
    )

    assert result.returncode == 0, result.stderr


def test_ac4_python_floor_stays_3_10():
    assert _toml("pyproject.toml")["project"]["requires-python"] == ">=3.10"


def test_ac4_dev_extra_installs_the_test_runner():
    assert "pytest" in _installed_with_dev_extra()


def test_ac4_dev_extra_installs_the_http_client_the_server_tests_need():
    assert {"httpx", "httpx2"} & _installed_with_dev_extra()
