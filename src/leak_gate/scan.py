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


def _git(repo, *args):
    """git on the objects as they are: a replace ref (git replace) stays in the clone, a push sends the real object."""
    return subprocess.run([b"git", b"--no-replace-objects", b"-C", _raw(str(repo))] + [_raw(a) for a in args],
                          capture_output=True)


def git(repo, *args):
    r = _git(repo, "-c", "core.quotePath=false", "-c", "log.showRoot=true", *args)
    if r.returncode != 0:
        raise ScanError("git %s failed" % args[0])
    return r.stdout.decode("utf-8", "surrogateescape")


def _blob(repo, spec, strict=False):
    """The text of a blob, or None when it is binary or (unless strict) git cannot show it."""
    r = _git(repo, "show", spec)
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


# The same pairing of files, and the same order, in the diff and in the list of changed files.
_PAIRS = ("-M", "-O/dev/null", "--diff-merges=first-parent")
# The options that fix the form of a diff against the git settings and file attributes the tests name.
_DIFF = ("show", "--format=", "--no-show-signature", "--patch", "-U0", "--inter-hunk-context=0", "--no-color",
         "--no-ext-diff", "--no-textconv", "--text", "--no-relative", "--src-prefix=a/", "--dst-prefix=b/",
         "--submodule=short") + _PAIRS
_CHANGED = ("diff-tree", "-r", "--root", "-z", "--raw", "--no-abbrev", "--no-commit-id", "--no-relative") + _PAIRS
_HEADERS = ("index ", "old mode ", "new mode ", "deleted file mode ", "new file mode ", "similarity index ",
            "dissimilarity index ", "rename from ", "rename to ", "copy from ", "copy to ", "--- ")


def _changed(repo, sha):
    """One (path, blob) for each section `git show` writes for the commit, in the same order.
    path is None for a section that removes a file; blob is None there and for a submodule.
    `git diff-tree -z` quotes no name; diff.relative, diff.orderFile and log.showRoot did not change
    its list when measured."""
    out = git(repo, *_CHANGED, sha).split("\0")
    if out.pop():
        raise ScanError("a list of changed files cannot be read")
    found, i = [], 0
    while i < len(out):
        m = re.fullmatch(r":([0-7]{6}) ([0-7]{6}) [0-9a-f]+ ([0-9a-f]+) ([A-Z])[0-9]*", out[i])
        i += 3 if m and m.group(4) in "RC" else 2
        if not m or i > len(out):
            raise ScanError("a list of changed files cannot be read")
        old, new = int(m.group(1), 8) >> 12, int(m.group(2), 8) >> 12       # the kind: file, link, submodule
        if old and new and old != new:
            found.append((None, None))      # git writes a change of kind as two sections: one removes, one adds
        found.append((out[i - 1] if new else None, m.group(3) if new not in (0, 0o16) else None))
    return found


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
        A diff that cannot be read, or that differs from the list of files the commit changes, raises ScanError."""
        shas = git(repo, "rev-list", "--reverse", *revargs).split()
        for sha in shas:
            message = git(repo, "log", "-1", "--format=%B", "--encoding=UTF-8", "--no-show-signature", sha)
            for n, line in enumerate(message.splitlines(), 1):
                self.test(sha, MESSAGE, n, line)
            todo, texts = _changed(repo, sha), {}
            lines = git(repo, *_DIFF, sha).split("\n")
            if lines.pop():
                raise ScanError("a part of a diff cannot be read")

            def text(blob):
                """The text of a changed file, or None for a binary one."""
                if blob not in texts:
                    texts[blob] = _blob(repo, blob, strict=True)
                return texts[blob]

            # Every line must be one this loop knows, and every changed file must have its section:
            # a part it cannot read is an error, never a clean scan.
            part = path = blob = None       # part: None before the first section, then "header" or "hunk"
            n, named = 0, False
            for line in lines:
                if line.startswith("diff --git "):
                    if not todo:
                        raise ScanError("a part of a diff cannot be read")
                    (path, blob), part, named = todo.pop(0), "header", False
                elif part == "header" and line.startswith("+++ "):
                    if named or _new_path(line[4:]) != path:
                        raise ScanError("a file name in a diff cannot be read")
                    named = True
                elif part and line.startswith("@@"):
                    m = re.match(r"@@ -\S+ \+(\d+)", line)
                    if not m or not named:
                        raise ScanError("a part of a diff cannot be read")
                    n, part = int(m.group(1)), "hunk"
                elif part == "header":
                    if not line.startswith(_HEADERS):
                        raise ScanError("a part of a diff cannot be read")
                elif part == "hunk" and line.startswith("+") and path is not None:
                    was = len(self.hits)
                    for piece in (line[1:].splitlines() or [""]) if blob else ():   # one line for git can hold a bare CR
                        self.test(sha, path, n, piece, lambda b=blob: text(b) or "")
                    if len(self.hits) > was and text(blob) is None:
                        del self.hits[was:]                                         # a binary file is not scanned
                    n += 1
                elif part != "hunk" or not line.startswith(("-", "\\")):
                    raise ScanError("a part of a diff cannot be read")
            if todo:
                raise ScanError("a changed file is missing from a diff")
        return len(shas)

    def index(self, repo, every=False):
        """The staged text files (added, copied, modified, renamed, or of a changed kind), each whole, as staged.
        A link is scanned as the text of its target.
        every=True takes each file in the index instead (an audit)."""
        cmd = ["ls-files", "-z"] if every else ["diff", "--cached", "--name-only", "-z", "--diff-filter=ACMRT",
                                                "--no-relative"]
        links = {e.split("\t", 1)[1] for e in git(repo, "ls-files", "-s", "-z").split("\0")
                 if e.startswith("160000 ")}   # submodules: a commit id, no text
        files = [f for f in git(repo, *cmd).split("\0") if f and f not in links]
        for path in files:
            text = _blob(repo, ":0:" + path, strict=True)
            for n, line in enumerate((text or "").splitlines(), 1):
                self.test(STAGED, path, n, line, text)
        return len(files)
