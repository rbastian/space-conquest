"""Acceptance tests for scon-d8i: resolve existing ty check diagnostics.

Interface assumed by these tests
--------------------------------
* A plain ``uv run ty check`` from the repository root exits 0.
* ``.loop/`` is excluded from ty by configuration in ``pyproject.toml``.
* ``src/`` and ``tests/`` are fixed, not hidden: every ``.py`` file in them is
  still checked, with the same rules. A targeted suppression on one line is
  allowed; excluding files, ignoring rules, or suppressing a whole file is not.

Criterion 3 (the gate passes) is checked by running the gate itself.
"""

import re
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CHECKED_DIRS = ("src", "tests")

# One deliberate mistake for each kind of diagnostic found in src/ and tests/.
PROBE = """

class _TyProbeBase:
    def probe(self) -> None: ...


class _TyProbeChild(_TyProbeBase):
    def probe(self, extra: int) -> None: ...


def _ty_probe(maybe: str | None, number: int = None) -> None:
    wrong: int = "not an int"
    maybe.upper()
    len(5)
    sum(5)
    None <= 1
    (1).no_such_attribute
"""

DIAGNOSTIC = re.compile(r"^(?P<path>[^:\n]+\.py):\d+:\d+: \w+\[(?P<rule>[\w-]+)\]", re.M)


def _ty_check(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    # --project keeps uv on this repo's environment while ty checks `cwd`.
    return subprocess.run(
        ["uv", "run", "--project", str(REPO), "ty", "check", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=300,
    )


def _reported(cwd: Path) -> dict[str, set[str]]:
    """Map each file with diagnostics to the rules reported in it."""
    result = _ty_check(cwd, "--output-format", "concise")
    found: dict[str, set[str]] = {}
    for match in DIAGNOSTIC.finditer(result.stdout):
        found.setdefault(match["path"], set()).add(match["rule"])
    return found


def test_criterion_1_plain_ty_check_passes():
    result = _ty_check(REPO)

    assert result.returncode == 0, result.stdout + result.stderr


def test_criterion_2_loop_directory_is_excluded_from_ty(tmp_path):
    shutil.copy(REPO / "pyproject.toml", tmp_path)
    for directory in (".loop", "src"):
        (tmp_path / directory).mkdir()
        (tmp_path / directory / "probe.py").write_text(PROBE)

    reported = _reported(tmp_path)

    assert "src/probe.py" in reported, "the probe in src/ should be reported"
    assert ".loop/probe.py" not in reported


def test_criterion_2_src_and_tests_are_still_fully_checked(tmp_path):
    # The rules the probe triggers when no project configuration applies.
    baseline = tmp_path / "baseline"
    baseline.mkdir()
    (baseline / "pyproject.toml").write_text('[project]\nname = "p"\nversion = "0"\n')
    (baseline / "probe.py").write_text(PROBE)
    expected = _reported(baseline)["probe.py"]

    # A copy of the project with the probe appended to every checked file.
    copy = tmp_path / "copy"
    copy.mkdir()
    shutil.copy(REPO / "pyproject.toml", copy)
    probed = []
    for directory in CHECKED_DIRS:
        shutil.copytree(
            REPO / directory, copy / directory, ignore=shutil.ignore_patterns("__pycache__")
        )
        for path in sorted((copy / directory).rglob("*.py")):
            path.write_text(path.read_text() + PROBE)
            probed.append(path.relative_to(copy).as_posix())

    reported = _reported(copy)

    hidden = {
        path: sorted(expected - reported.get(path, set()))
        for path in probed
        if expected - reported.get(path, set())
    }
    assert not hidden, f"ty no longer reports these rules in these files: {hidden}"
