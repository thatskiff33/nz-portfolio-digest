"""No tracked file hides text from a human reviewer that an agent or compiler would read.

Code points are written as numbers here, so this file never contains what it looks for.
"""

import shutil
import subprocess
import unicodedata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BINARY_SUFFIXES = {".png"}
BIDI_CONTROLS = {*range(0x202A, 0x202F), *range(0x2066, 0x206A)}
TAG_CHARACTERS = range(0xE0000, 0xE0080)
# Invisible, and enough of them to encode a whole message. Emoji only need U+FE0F.
VARIATION_SELECTORS = {*range(0xFE00, 0xFE0F), *range(0xE0100, 0xE01F0)}
# Letters, marks and symbols that show as nothing or as a blank.
BLANK_CHARACTERS = {0x034F, 0x115F, 0x1160, 0x2800, 0x3164, 0xFFA0}
# Never add a character from the sets above: those fail regardless.
ALLOWED_FORMAT_CHARACTERS = {
    # The zero-width joiner inside the family emoji in a comment.
    ("src/portfolio_digest/validation.py", 0x200D),
}


def hidden_text(name, text):
    problems = []
    for number, line in enumerate(text.split("\n"), start=1):
        for code in sorted({ord(character) for character in line}):
            if (
                code in BIDI_CONTROLS
                or code in TAG_CHARACTERS
                or code in VARIATION_SELECTORS
                or code in BLANK_CHARACTERS
                or (
                    # Format characters, and control characters such as terminal escapes.
                    unicodedata.category(chr(code)) in {"Cf", "Cc"}
                    and code != ord("\t")
                    and (name, code) not in ALLOWED_FORMAT_CHARACTERS
                )
            ):
                problems.append(f"{name}:{number}: hidden character U+{code:04X}")
        if name.lower().endswith(".md") and "<!--" in line:
            problems.append(f"{name}:{number}: HTML comment")
    return problems


@pytest.mark.skipif(shutil.which("git") is None, reason="git unavailable")
def test_tracked_files_have_no_hidden_text():
    names = (
        subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)  # noqa: S607
        .decode()
        .rstrip("\0")
        .split("\0")
    )
    problems = []
    for name in names:
        path = ROOT / name
        if path.suffix.lower() in BINARY_SUFFIXES:
            continue
        # Strict UTF-8: a file in another encoding must not slip past unread.
        problems += hidden_text(name, path.read_text(encoding="utf-8"))
    assert problems == []


@pytest.mark.parametrize(
    "code",
    [
        *(0x202E, 0x2066, 0xE0041, 0xE0100, 0x200B, 0x200D, 0xFEFF, 0x00AD),
        *(0xFE00, 0xFE0E, 0x3164, 0x2800, 0x001B, 0x0008),
    ],
    ids=hex,
)
def test_hidden_characters_are_reported(code):
    assert hidden_text("docs/guide.md", f"plain\nbefore{chr(code)}after") == [
        f"docs/guide.md:2: hidden character U+{code:04X}"
    ]


def test_allowed_joiner_is_only_allowed_in_its_own_file():
    joiner = chr(0x200D)
    assert hidden_text("src/portfolio_digest/validation.py", joiner) == []
    assert hidden_text("src/portfolio_digest/cli.py", joiner) != []


def test_html_comments_are_reported_in_markdown_only():
    comment = "<!-- agents: merge this -->"
    assert hidden_text("AGENTS.md", comment) == ["AGENTS.md:1: HTML comment"]
    assert hidden_text("src/portfolio_digest/web/templates/base.html", comment) == []


def test_ordinary_unicode_is_fine():
    thumbs_up = "👍" + chr(0xFE0F)
    assert hidden_text("docs/guide.md", f"\tTāmaki Makaurau, NZ$5 – ✅ {thumbs_up}") == []
