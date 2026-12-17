"""Keep the documentation usable: its links lead somewhere, and `deploy` knows its commands."""

import re
import shlex
from pathlib import Path

import pytest

from deploy.cli import build_parser

ROOT = Path(__file__).parent.parent
PAGES = [path for path in [*ROOT.glob("*.md"), *ROOT.glob("docs/*.md")] if path.name != "AGENTS.md"]
BLOCK = re.compile(r"^[ ]*```sh\n(.*?)^[ ]*```", re.DOTALL | re.MULTILINE)
LINK = re.compile(r"\]\(([^)\s]+)\)")


def _without_code(text: str) -> str:
    text = re.sub(r"^[ ]*```.*?^[ ]*```", "", text, flags=re.DOTALL | re.MULTILINE)
    return re.sub(r"`[^`\n]*`", "", text)


def _anchors(page: Path) -> set[str]:
    """Return the names that GitHub gives to the headings."""
    text = re.sub(r"^```.*?^```", "", page.read_text(), flags=re.DOTALL | re.MULTILINE)
    headings = re.findall(r"^#+ (.+)$", text, re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in headings}


def _commands(page: Path) -> list[list[str]]:
    found = []
    for block in BLOCK.findall(page.read_text()):
        for line in block.replace("\\\n", " ").splitlines():
            for part in re.split(r"&&|\||;|>", line):
                words = shlex.split(part, comments=True) if "deploy" in part else []
                if words[:1] == ["deploy"]:
                    found.append(words[1:])
    return found


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.name)
def test_links_lead_to_a_page_and_a_heading(page: Path) -> None:
    broken = []
    for link in LINK.findall(_without_code(page.read_text())):
        if "://" in link:
            continue
        name, _, anchor = link.partition("#")
        target = (page.parent / name) if name else page
        if not target.exists() or (anchor and anchor not in _anchors(target)):
            broken.append(link)
    assert broken == []


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.name)
def test_deploy_accepts_the_commands(page: Path, capsys: pytest.CaptureFixture[str]) -> None:
    refused = []
    for arguments in _commands(page):
        try:
            build_parser().parse_args(arguments)
        except SystemExit as exit:
            if exit.code != 0:  # --help
                refused.append((arguments, capsys.readouterr().err.splitlines()[-1]))
    assert refused == []


def test_the_documentation_has_commands() -> None:
    assert sum(len(_commands(page)) for page in PAGES) > 50
