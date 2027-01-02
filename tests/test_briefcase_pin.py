"""Every installer, and every local build the docs describe, uses one Briefcase.

CI pins it once, as ``BRIEFCASE_VERSION`` in ci.yml (#632). A new Briefcase can
change the installed app from the inside, which the in-app update depends on,
so a bump has to be on purpose and land everywhere at once.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CI = ROOT / ".github" / "workflows" / "ci.yml"

# A line that installs or runs a package: uvx, uv tool/run/pip, pipx, pip.
INSTALLER = re.compile(r"\b(?:uvx|uv\s+(?:tool|run|pip)|pipx|pip3?)\b")
# The package named on such a line, with whatever version spec follows it.
# Not `$briefcase` (build_deb.sh's variable) or `briefcase-macOS-…` names.
PACKAGE = re.compile(
    r"(?<![\w$./-])briefcase(?![\w-])"
    r"(?P<spec>(?:@|==)(?:\$\{\{\s*env\.BRIEFCASE_VERSION\s*\}\}|[0-9][0-9A-Za-z.+!-]*))?"
)
FROM_CI = re.compile(r"\$\{\{\s*env\.BRIEFCASE_VERSION\s*\}\}")


def pinned_version() -> str:
    found = re.findall(r'(?m)^\s*BRIEFCASE_VERSION:\s*"([^"]+)"\s*$', CI.read_text())
    assert len(found) == 1, "ci.yml should set BRIEFCASE_VERSION once, at workflow level"
    assert re.search(r"(?m)^  BRIEFCASE_VERSION:", CI.read_text()), "not at workflow level"
    return found[0]


def scanned_files() -> list[Path]:
    github = ROOT / ".github"
    files = [
        *github.rglob("*.yml"),
        *github.rglob("*.yaml"),
        *(github / "scripts").rglob("*"),
        *(ROOT / "scripts").rglob("*"),
        *(ROOT / "docs").rglob("*.md"),
        *(ROOT / "packaging").rglob("*.py"),
        ROOT / "README.md",
        ROOT / "CONTRIBUTING.md",
        ROOT / "pyproject.toml",
    ]
    return sorted({f for f in files if f.is_file()})


def logical_lines(text: str):
    """Lines with shell continuations (a trailing backslash) joined up."""
    start, buf = 1, ""
    for n, line in enumerate(text.splitlines(), 1):
        if not buf:
            start = n
        if line.rstrip().endswith("\\"):
            buf += line.rstrip()[:-1] + " "
            continue
        yield start, buf + line
        buf = ""
    if buf:
        yield start, buf


def unpinned(text: str, version: str) -> list[tuple[int, str]]:
    stray = []
    for n, line in logical_lines(text):
        if not INSTALLER.search(line):
            continue
        for m in PACKAGE.finditer(line):
            spec = (m["spec"] or "").rstrip(".")
            if not (
                FROM_CI.fullmatch(spec[1:].lstrip("=")) or spec in (f"@{version}", f"=={version}")
            ):
                stray.append((n, line.strip()))
    return stray


def test_the_pin_is_an_exact_version():
    assert re.fullmatch(r"\d+\.\d+\.\d+", pinned_version())


def test_every_briefcase_install_uses_the_pin():
    version = pinned_version()
    stray = [
        f"{path.relative_to(ROOT)}:{n}: {line}"
        for path in scanned_files()
        for n, line in unpinned(path.read_text(errors="replace"), version)
    ]
    assert not stray, "Briefcase not pinned to BRIEFCASE_VERSION:\n" + "\n".join(stray)


@pytest.mark.parametrize(
    "line",
    [
        "python -m pip install briefcase",
        "python -m pip install -U briefcase",
        "pip install --upgrade briefcase",
        "pip3 install briefcase",
        'pip install "briefcase>=0.4"',
        "uvx briefcase create macOS app",
        "uvx briefcase@0.4.7 create macOS app",
        "uvx --python 3.13 briefcase create macOS app",
        "uvx --from=briefcase python -c 1",
        "uvx --from briefcase python -c 1",
        "uv tool install briefcase",
        "uv tool run briefcase create",
        "uv run --with briefcase briefcase create",
        "pipx install briefcase",
        "pipx run briefcase create",
        "uvx --python 3.13 \\\n  briefcase create macOS app",
    ],
)
def test_unpinned_forms_are_caught(line):
    assert unpinned(line, "0.4.8")


@pytest.mark.parametrize(
    "line",
    [
        "uvx briefcase@0.4.8 create macOS app",
        "uvx --python 3.13 briefcase@0.4.8 create macOS app",
        "uvx --from briefcase==0.4.8 python packaging/macos/package_dmg.py",
        'python -m pip install "briefcase==${{ env.BRIEFCASE_VERSION }}"',
        "pip install briefcase==${{env.BRIEFCASE_VERSION}}",
        "Run `pip install briefcase==0.4.8`.",
        'uvx "$briefcase" create linux system',
        'xcrun notarytool store-credentials "briefcase-macOS-$TEAM_ID"',
        "briefcase create macOS app --no-input",
    ],
)
def test_pinned_and_unrelated_forms_pass(line):
    assert not unpinned(line, "0.4.8")


CONSTRAINTS = ROOT / "packaging" / "briefcase-constraints.txt"
WITH_CONSTRAINTS = "-c packaging/briefcase-constraints.txt"


@pytest.mark.parametrize(
    ("job_text", "count"),
    [
        (f"uvx {WITH_CONSTRAINTS} briefcase@${{{{ env.BRIEFCASE_VERSION }}}} ", 3),  # the .deb job
        (
            f'pip install {WITH_CONSTRAINTS} "briefcase==${{{{ env.BRIEFCASE_VERSION }}}}"',
            2,
        ),  # msi, macos-app
    ],
)
def test_ci_builds_every_installer_with_the_pin(job_text, count):
    assert CI.read_text().count(job_text) == count


def test_ci_never_installs_briefcase_without_its_constraints():
    """Briefcase's own dependencies are pinned too (#639): dmgbuild lays out the .dmg."""
    for n, line in logical_lines(CI.read_text()):
        if INSTALLER.search(line) and PACKAGE.search(line):
            assert WITH_CONSTRAINTS in line, f"ci.yml:{n}: {line.strip()}"


def test_the_constraints_pin_the_same_briefcase():
    text = CONSTRAINTS.read_text()
    assert re.findall(r"(?m)^briefcase==(\S+)$", text) == [pinned_version()]
    pins = re.findall(r"(?m)^([A-Za-z0-9_.-]+)==", text)
    assert "dmgbuild" in pins, "the package that lays out the .dmg is the point"
    assert "pip" not in pins, "each job keeps its Python's own pip, as the releases did"


def test_build_deb_uses_the_pin():
    script = (ROOT / "scripts" / "build_deb.sh").read_text()
    assert f'briefcase="briefcase@{pinned_version()}"' in script
    assert 'constraints="$root/packaging/briefcase-constraints.txt"' in script
    runs = re.findall(r"uvx\s+(.+?)\s+(?:create|build|package)\b", script)
    assert runs, "build_deb.sh no longer runs Briefcase through uvx"
    # The script's own runs, and the one-liner its header gives for the bench.
    assert set(runs) <= {
        '-c "$constraints" "$briefcase"',
        f"{WITH_CONSTRAINTS} briefcase@{pinned_version()}",
    }
