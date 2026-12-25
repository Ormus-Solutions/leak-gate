"""Scan git content against the rules. A hit is (commit, file, line number): never the term."""
import re
import subprocess

from . import rules

MESSAGE = "(commit message)"
STAGED = "(staged)"


class ScanError(Exception):
    """git could not give the content to scan."""


def _raw(text):
    """The bytes of a name git gave. A byte that is not UTF-8 travels as a lone surrogate."""
    return text.encode("utf-8", "surrogateescape")


def git(repo, *args):
    r = subprocess.run([b"git", b"-C", _raw(str(repo)), b"-c", b"core.quotePath=false"] + [_raw(a) for a in args],
                       capture_output=True)
    if r.returncode != 0:
        raise ScanError("git %s failed" % args[0])
    return r.stdout.decode("utf-8", "surrogateescape")


def _blob(repo, spec, strict=False):
    """The text of a blob, or None when it is binary or (unless strict) git cannot show it."""
    r = subprocess.run([b"git", b"-C", _raw(str(repo)), b"show", _raw(spec)], capture_output=True)
    if r.returncode != 0 and strict:
        raise ScanError("git show failed")
    if r.returncode != 0 or b"\0" in r.stdout[:8000]:
        return None
    return r.stdout.decode("utf-8", "replace")


def shown(path):
    """A path for one line of output: as it is, or in double quotes with escapes when it holds
    a control character or a byte that is not UTF-8."""
    if path.isprintable():
        return path

    def esc(c):
        if c in '\\"':
            return "\\" + c
        if c.isprintable():
            return c
        if 0xDC80 <= ord(c) <= 0xDCFF:
            return "\\x%02x" % (ord(c) - 0xDC00)
        return c.encode("unicode_escape").decode("ascii")
    return '"%s"' % "".join(map(esc, path))


_QUOTED = re.compile(rb'"((?:[^"\\]|\\(?:[0-3][0-7]{2}|[abfnrtv"\\]))*)"', re.S)
_ESCAPES = {b"a": b"\a", b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t", b"v": b"\v",
            b'"': b'"', b"\\": b"\\"}


def _new_path(label):
    """The path in the `+++ ` line of a diff section; None for a deleted file.
    git writes a name with a double quote, a backslash or a control character in double quotes
    with C escapes, and puts a tab after a name with a space."""
    if " " in label and label.endswith("\t"):
        label = label[:-1]
    if label == "/dev/null":
        return None
    if label.startswith('"'):
        m = _QUOTED.fullmatch(_raw(label))
        if not m:
            raise ScanError("a file name in a diff cannot be read")
        label = re.sub(rb"\\([0-7]{3}|.)", lambda e: _ESCAPES.get(e.group(1)) or bytes([int(e.group(1), 8)]),
                       m.group(1), flags=re.S).decode("utf-8", "surrogateescape")
    if not label.startswith("b/") or len(label) < 3:
        raise ScanError("a file name in a diff cannot be read")
    return label[2:]


class Scanner:
    def __init__(self, terms, allow=()):
        self.terms, self.allow, self.hits = terms, list(allow), []

    def test(self, sha, path, n, line, filetext=None):
        line = rules.apply_allow(self.allow, line, path, filetext)
        if any(rx.search(line) for rx in self.terms):
            self.hits.append((sha[:12], path, n))

    def tree(self, repo, rev):
        """Every text file at rev (a baseline)."""
        sha = git(repo, "rev-parse", rev).strip()
        for path in git(repo, "ls-tree", "-r", "-z", "--name-only", rev).split("\0"):
            text = _blob(repo, "%s:%s" % (rev, path)) if path else None
            for n, line in enumerate((text or "").splitlines(), 1):
                self.test(sha, path, n, line, text)

    def commits(self, repo, revargs):
        """Every commit `git rev-list <revargs>` returns: its message and the lines it adds.
        A diff that cannot be read raises ScanError."""
        shas = git(repo, "rev-list", "--reverse", *revargs).split()
        for sha in shas:
            for n, line in enumerate(git(repo, "log", "-1", "--format=%B", sha).splitlines(), 1):
                self.test(sha, MESSAGE, n, line)
            diff = git(repo, "show", "--format=", "-U0", "--no-color", "--no-ext-diff",
                       "--src-prefix=a/", "--dst-prefix=b/", "--submodule=short",
                       "--diff-merges=first-parent", sha)
            path, n, header, named, texts = None, 0, True, False, {}

            def filetext(p):
                if p not in texts:
                    texts[p] = _blob(repo, "%s:%s" % (sha, p)) or ""
                return texts[p]

            # Every line must be one this loop knows: a part it cannot read is an error, never a clean scan.
            lines = diff.split("\n")
            if lines.pop():
                raise ScanError("a part of a diff cannot be read")
            for line in lines:
                if line.startswith("diff --git "):
                    path, header, named = None, True, False
                elif header and line.startswith("+++ "):
                    path, named = _new_path(line[4:]), True
                elif line.startswith("@@"):
                    m = re.match(r"@@ -\S+ \+(\d+)", line)
                    if not m or not named:
                        raise ScanError("a part of a diff cannot be read")
                    n, header = int(m.group(1)), False
                elif header:
                    continue
                elif line.startswith("+") and path is not None:
                    for part in line[1:].splitlines() or [""]:      # one line for git can hold a bare CR
                        self.test(sha, path, n, part, lambda p=path: filetext(p))
                    n += 1
                elif not line.startswith(("-", "\\")):
                    raise ScanError("a part of a diff cannot be read")
        return len(shas)

    def index(self, repo, every=False):
        """The staged text files (added, copied, modified, renamed), each whole, as staged.
        every=True takes each file in the index instead (an audit)."""
        cmd = ["ls-files", "-z"] if every else ["diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR"]
        links = {e.split("\t", 1)[1] for e in git(repo, "ls-files", "-s", "-z").split("\0")
                 if e.startswith("160000 ")}   # submodules: a commit id, no text
        files = [f for f in git(repo, *cmd).split("\0") if f and f not in links]
        for path in files:
            text = _blob(repo, ":0:" + path, strict=True)
            for n, line in enumerate((text or "").splitlines(), 1):
                self.test(STAGED, path, n, line, text)
        return len(files)
