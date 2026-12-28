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

# Anything that installs or runs Briefcase by package name.
INVOCATION = re.compile(
    r"(?P<how>uvx\s+--from|uvx|pip\s+install)\s+[\"']?briefcase"
    r"(?P<spec>(?:@|==)\$\{\{ env\.BRIEFCASE_VERSION \}\}|[@=][^\s\"']*)?"
)


def pinned_version() -> str:
    found = re.findall(r'(?m)^  BRIEFCASE_VERSION:\s*"([^"]+)"\s*$', CI.read_text())
    assert len(found) == 1, "ci.yml should set BRIEFCASE_VERSION once, at workflow level"
    return found[0]


def scanned_files() -> list[Path]:
    files = [
        *sorted((ROOT / ".github" / "workflows").glob("*.yml")),
        *sorted((ROOT / "scripts").glob("*")),
        *sorted((ROOT / "docs").glob("*.md")),
        *sorted((ROOT / "packaging").rglob("*.py")),
        ROOT / "README.md",
        ROOT / "CONTRIBUTING.md",
    ]
    return [f for f in files if f.is_file()]


def test_the_pin_is_an_exact_version():
    assert re.fullmatch(r"\d+\.\d+\.\d+", pinned_version())


def test_every_briefcase_invocation_uses_the_pin():
    version = pinned_version()
    allowed = {
        f"@{version}",
        f"=={version}",
        "@${{ env.BRIEFCASE_VERSION }}",
        "==${{ env.BRIEFCASE_VERSION }}",
    }
    stray = []
    for path in scanned_files():
        for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            for m in INVOCATION.finditer(line):
                if m["spec"] not in allowed:
                    stray.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()}")
    assert not stray, "Briefcase not pinned to BRIEFCASE_VERSION:\n" + "\n".join(stray)


@pytest.mark.parametrize(
    ("job_text", "count"),
    [
        ("uvx briefcase@${{ env.BRIEFCASE_VERSION }} ", 3),  # the .deb job
        ('pip install "briefcase==${{ env.BRIEFCASE_VERSION }}"', 2),  # msi, macos-app
    ],
)
def test_ci_builds_every_installer_with_the_pin(job_text, count):
    assert CI.read_text().count(job_text) == count


def test_build_deb_uses_the_pin():
    script = (ROOT / "scripts" / "build_deb.sh").read_text()
    assert f'briefcase="briefcase@{pinned_version()}"' in script
    runs = re.findall(r"uvx\s+(\S+)\s+(?:create|build|package)\b", script)
    assert runs, "build_deb.sh no longer runs Briefcase through uvx"
    assert set(runs) <= {'"$briefcase"', f"briefcase@{pinned_version()}"}
