#!/usr/bin/env python3
"""Fail if any shipped file still carries text in a non-Latin script.

This tool was translated from Persian, and a leftover glyph is easy to miss:
one survived a whole pass by hiding inside a test assertion. Checking for
scripts rather than for "non-ASCII" is the point — em dashes, arrows and the
box-drawing characters used as section rules are deliberate English
typography and must not be flagged.
"""

import os
import sys
import unicodedata

# Ranges whose presence means text was left untranslated, rather than
# punctuation that happens to sit outside ASCII.
BLOCKS = (
    (0x0590, 0x05FF, "Hebrew"),
    (0x0600, 0x06FF, "Arabic/Persian"),
    (0x0700, 0x074F, "Syriac"),
    (0x0750, 0x077F, "Arabic Supplement"),
    (0x08A0, 0x08FF, "Arabic Extended-A"),
    (0x0400, 0x04FF, "Cyrillic"),
    (0x4E00, 0x9FFF, "CJK"),
    (0x3040, 0x30FF, "Kana"),
    (0xAC00, 0xD7AF, "Hangul"),
    (0xFB50, 0xFDFF, "Arabic Presentation Forms-A"),
    (0xFE70, 0xFEFF, "Arabic Presentation Forms-B"),
    (0x200C, 0x200D, "zero-width joiner/non-joiner"),
)

SUFFIXES = (".py", ".md", ".sh", ".ps1", ".cmd", ".yml", ".yaml", ".txt")
SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules"}


def script_of(char):
    code = ord(char)
    for low, high, name in BLOCKS:
        if low <= code <= high:
            return name
    return None


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    problems = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if not name.endswith(SUFFIXES):
                continue
            path = os.path.join(base, name)
            relative = os.path.relpath(path, root)
            try:
                with open(path, encoding="utf-8") as handle:
                    for number, line in enumerate(handle, 1):
                        for char in line:
                            script = script_of(char)
                            if script:
                                problems.append(
                                    (relative, number, script,
                                     unicodedata.name(char, "?"),
                                     line.strip()[:60]))
                                break
            except (OSError, UnicodeDecodeError):
                continue

    if problems:
        print("Untranslated text in %d place(s):\n" % len(problems))
        for relative, number, script, char_name, excerpt in problems[:40]:
            print("  %s:%d  [%s] %s" % (relative, number, script, excerpt))
            print("      first offending character: %s" % char_name)
        return 1

    print("Clean: no untranslated text in any shipped file.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
