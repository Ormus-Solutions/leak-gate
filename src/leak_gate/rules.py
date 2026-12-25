"""The term list and the allow file: the one rule set both modes use.

Term list, one term per line:
  - blank lines and lines that start with # are ignored
  - a line with a regex character (one of \\ | * + ? [ ] ( ) { } ^ $) is a regex
  - any other line is a whole word (no word character on either side)
  - every term is case-insensitive
  - a leading `people:` is dropped; the rest of the line is the term
  - a term with a character that does not show (a control or format character other than a tab,
    U+200C and U+200D) is an error: such a term matches nothing a person would type

Both files are UTF-8 text; a byte order mark at the start is dropped. A file with a NUL character
(UTF-16 or UTF-32 text) is an error.

Allow file, one rule per line, # comments:
  <regex>                                   strip it from every scanned line (a reviewed public context)
  strip=<regex>[TAB path=<rx>][TAB file=<rx>][TAB line=<rx>]
                                            strip it only when every given condition holds:
                                            path (repo-relative, case-sensitive), file (whole file
                                            text), line (the line). strip/file/line are case-insensitive.
The stripped text is replaced with a space; the terms are tested on what is left. A rule that matches
no text at some place (`x*`, a lookahead) strips nothing there.

No message from this module holds a term or a rule: only a line number and an error type.
"""
import re
import unicodedata
from pathlib import Path

RX_CHARS = set("\\|*+?[](){}^$")
PEOPLE = "people:"
JOINERS = "\t\u200c\u200d"          # a tab, and the two characters that join letters in some scripts


class ListError(Exception):
    """The term list or the allow file cannot be used."""


def _lines(path, what):
    try:
        text = Path(path).expanduser().read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as e:
        raise ListError("cannot read the %s (%s)" % (what, type(e).__name__))
    if "\0" in text:
        raise ListError("cannot read the %s (it is not UTF-8 text)" % what)
    return text.splitlines()


def load_terms(path):
    terms = []
    for n, t in enumerate(_lines(path, "term list"), 1):
        t = t.strip()
        if not t or t.startswith("#"):
            continue
        if t.lower().startswith(PEOPLE):
            t = t[len(PEOPLE):].strip()
            if not t:
                continue
        for c in t:
            if c not in JOINERS and unicodedata.category(c) in ("Cc", "Cf"):
                raise ListError("line %d of the term list holds a character that does not show (U+%04X)" % (n, ord(c)))
        rx = t if RX_CHARS & set(t) else r"(?<![\w])" + re.escape(t) + r"(?![\w])"
        try:
            terms.append(re.compile(rx, re.I))
        except re.error:
            raise ListError("line %d of the term list is not a valid regex" % n)
    if not terms:
        raise ListError("the term list has no terms")
    return terms


def load_allow(path):
    rules = []
    for n, raw in enumerate(_lines(path, "allow file"), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw.startswith("strip="):
            f = dict(x.split("=", 1) for x in raw.split("\t") if "=" in x)
        else:
            f = {"strip": raw.strip()}
        try:
            rules.append({
                "strip": re.compile(f["strip"], re.I),
                "path": re.compile(f["path"]) if f.get("path") else None,
                "file": re.compile(f["file"], re.I) if f.get("file") else None,
                "line": re.compile(f["line"], re.I) if f.get("line") else None,
            })
        except re.error:
            raise ListError("line %d of the allow file is not a valid regex" % n)
    return rules


def apply_allow(rules, line, rel="", filetext=None):
    """Return the line with every applicable allowed context removed. filetext may be a callable."""
    for r in rules:
        if r["path"] and not r["path"].search(rel):
            continue
        if r["file"]:
            ft = filetext() if callable(filetext) else filetext
            if not ft or not r["file"].search(ft):
                continue
        if r["line"] and not r["line"].search(line):
            continue
        line = r["strip"].sub(lambda m: " " if m.group() else "", line)
    return line
