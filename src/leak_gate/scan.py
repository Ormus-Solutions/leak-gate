"""Scan git content against the rules. A hit is (commit, file, line number): never the term."""
import os
import re
import subprocess

from . import rules

MESSAGE = "(commit message)"
ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")      # a full object id
STAGED = "(staged)"


class ScanError(Exception):
    """git could not give the content to scan."""


def _raw(text):
    """The bytes of a name git gave. A byte that is not UTF-8 travels as a lone surrogate."""
    return text.encode("utf-8", "surrogateescape")


def _git(repo, *args, stdin=None):
    """git on the objects as they are: a replace ref (git replace) stays in the clone, a push sends the real object."""
    return subprocess.run([b"git", b"--no-replace-objects", b"-C", _raw(str(repo))] + [_raw(a) for a in args],
                          capture_output=True, input=None if stdin is None else _raw(stdin))


def git(repo, *args, stdin=None):
    r = _git(repo, "-c", "core.quotePath=false", "-c", "log.showRoot=true", *args, stdin=stdin)
    if r.returncode != 0:
        raise ScanError("git %s failed" % args[0])
    return r.stdout.decode("utf-8", "surrogateescape")


def commit_of(repo, rev):
    """The id of the commit rev names (a tag is followed to its commit), or None when it names none here."""
    r = _git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", rev + "^{commit}")
    return r.stdout.decode("ascii", "replace").strip() if r.returncode == 0 else None


# The names in the environment by which git is told a repo, a work tree, an index or an object store.
# git reads them before the folder it runs in, and gives some of them to each hook it starts.
_NAMED = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR")


def git_names():
    """Every name in the environment that changes which repo a git command reads: the ones git lists
    (`git rev-parse --local-env-vars`) and GIT_NAMESPACE, which hides the branches of a local repo."""
    try:
        r = subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True)
    except OSError:
        raise ScanError("git cannot be run")
    names = r.stdout.split()
    if r.returncode != 0 or not set(_NAMED) <= set(names):
        raise ScanError("git does not list the names of its environment")
    return names + ["GIT_NAMESPACE"]


def _where(repo, env=None):
    """The repo git finds from a folder: its git folder, its common folder, its object store and its
    index file, each as a real path. None when git finds no repo there."""
    r = subprocess.run([b"git", b"-C", _raw(str(repo)), b"rev-parse", b"--path-format=absolute", b"--git-dir",
                        b"--git-common-dir", b"--git-path", b"objects", b"--git-path", b"index"],
                       capture_output=True, env=env)
    if r.returncode != 0:
        return None
    paths = r.stdout.split(b"\n")
    if len(paths) != 5 or paths[4] or not all(paths[:4]):
        raise ScanError("the folders of the repo cannot be read")
    return [os.path.realpath(p) for p in paths[:4]]


def _own_index(index, own):
    """Is index the index of this work tree? own is the path git uses for it with GIT_INDEX_FILE taken out
    of the environment. Beside it git writes two files and names them for a hook: `index.lock` for
    `git commit -a`, `next-index-<number>.lock` for `git commit <file>`. They count when they exist.
    Another file of the git folder does not: the index of a linked work tree or of a submodule lies there too."""
    if index == own:
        return True
    name = os.path.basename(index)
    return (os.path.dirname(index) == os.path.dirname(own) and os.path.isfile(index)
            and (index == own + b".lock" or re.fullmatch(rb"next-index-[0-9]+\.lock", name) is not None))


def settle(repo, named):
    """Stop a run when the environment of git and the folder do not name one repo. named: --repo was given.
    The repo git finds with its environment must be the one it finds from the folder alone, and the index
    must be the one git itself uses for this work tree (see _own_index).
    A folder that is in no repo leaves the choice to the environment (`git --git-dir=... commit`),
    unless --repo names that folder."""
    found = _where(repo)
    if found is None:
        raise ScanError("git rev-parse failed")
    names = git_names()
    plain = {k: v for k, v in os.environ.items() if k not in names}
    if len(plain) == len(os.environ):
        return
    alone = _where(repo, plain)
    told = ", ".join(n for n in _NAMED if n in os.environ) or "its settings"
    if alone is None and named:
        raise ScanError("--repo names no repo, and the environment of git (%s) names one: nothing scanned" % told)
    own = _where(repo, {k: v for k, v in os.environ.items() if k != "GIT_INDEX_FILE"})
    if (alone is not None and alone[:3] != found[:3]) or own is None or not _own_index(found[3], own[3]):
        raise ScanError("the environment of git (%s) names another repo or index than the folder: nothing scanned; "
                        "run it without those names" % told)


def top(repo):
    """The top folder of the work tree around repo. Every list of files is taken there, so it does not
    depend on the folder the run was started in or on the folder --repo names. The top folder must be
    in the same repo: GIT_WORK_TREE and core.worktree can name a folder of another one."""
    r = _git(repo, "rev-parse", "--show-toplevel")
    path = r.stdout.decode("utf-8", "surrogateescape")
    if r.returncode != 0 or len(path) < 2 or not path.endswith("\n"):
        raise ScanError("no work tree here: the index of a work tree is what --staged and --all scan")
    if _where(path[:-1]) != _where(repo):
        raise ScanError("the top folder git names for the work tree (GIT_WORK_TREE, core.worktree) "
                        "is in another repo: nothing scanned")
    return path[:-1]


def _reaches(repo, held, tip):
    """Does one of the held commits reach tip? Asked with `git merge-base`, not with the `git rev-list`
    that made the list of commits to scan."""
    held = list(held)
    for i in range(0, len(held), 500):
        r = _git(repo, "merge-base", tip, *held[i:i + 500])
        if r.returncode == 0 and r.stdout.decode("ascii", "replace").strip() == tip:
            return True
    return False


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
        self.binary = self.submodules = 0       # files of the index that were not scanned

    def test(self, sha, path, n, line, filetext=None):
        line = rules.apply_allow(self.allow, line, path, filetext)
        if any(rx.search(line) for rx in self.terms):
            self.hits.append((sha[:12], path, n))

    def skipped(self):
        """The files that were listed and not scanned, for the last line of a run."""
        kinds = ["%d %s" % (n, kind) for n, kind in ((self.binary, "binary file(s)"), (self.submodules, "submodule(s)")) if n]
        return "; not scanned: " + ", ".join(kinds) if kinds else ""

    def tree(self, repo, rev):
        """Every text file at rev (a baseline). Returns how many files were scanned; self.binary and
        self.submodules count the ones that were not. A file git cannot give raises ScanError, and so does
        an empty list of files for a tree that is not the empty tree."""
        sha, files, listed = git(repo, "rev-parse", rev).strip(), 0, False
        for entry in git(repo, "ls-tree", "-r", "-z", "--full-tree", rev).split("\0"):
            m = re.fullmatch(r"[0-7]{6} (\w+) ([0-9a-f]+)\t(.+)", entry, re.S)
            if entry and not m:
                raise ScanError("a list of files cannot be read")
            if not entry:
                continue
            listed = True
            if m.group(1) != "blob":        # a submodule: a commit id, no text
                self.submodules += 1
                continue
            text, path = _blob(repo, m.group(2), strict=True), m.group(3)
            if text is None:
                self.binary += 1
                continue
            files += 1
            for n, line in enumerate(text.splitlines(), 1):
                self.test(sha, path, n, line, text)
        if not listed and git(repo, "rev-parse", rev + "^{tree}") != git(repo, "hash-object", "-t", "tree", "--stdin", stdin=""):
            raise ScanError("a list of files cannot be read")
        return files

    def commits(self, repo, tips, held=()):
        """Every commit that one of the tips reaches and none of the held commits reaches: its message and
        the lines it adds. tips and held are full commit ids. Returns how many commits were scanned.
        A diff that cannot be read, or that differs from the list of files the commit changes, raises ScanError.
        So does a tip that is not on the list of commits and that no held commit reaches."""
        held = set(held)
        shas = git(repo, "rev-list", "--reverse", "--stdin",
                   stdin="".join("%s\n" % t for t in tips) + "".join("^%s\n" % h for h in held)).split()
        for tip in set(tips) - set(shas) - held:
            if not _reaches(repo, held, tip):
                raise ScanError("a commit to scan was not scanned")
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
        every=True takes each file in the index instead (an audit).
        Returns how many files were scanned; self.binary and self.submodules count the ones that were not.

        Both lists come from the top of the work tree, with full paths, and each file is read by the id the
        index holds for it. The staged files are the index entries that differ from the commit HEAD names;
        each file `git diff --cached` names must be among them, and each file of that commit must be in
        the index unless `git diff --cached` says it is deleted, or the run is an error."""
        repo, index, head = top(repo), {}, {}
        for entry in git(repo, "ls-files", "-s", "-z", "--full-name").split("\0"):
            m = re.fullmatch(r"([0-7]{6}) ([0-9a-f]+) ([0-3])\t(.+)", entry, re.S)
            if entry and not m:
                raise ScanError("the index cannot be read")
            if m and m.group(3) != "0":
                raise ScanError("the index holds a file with a merge conflict: settle it first")
            if m:
                index[m.group(4)] = (m.group(1), m.group(2))
        if commit_of(repo, "HEAD"):
            for entry in git(repo, "ls-tree", "-r", "-z", "--full-tree", "HEAD").split("\0"):
                m = re.fullmatch(r"([0-7]{6}) \w+ ([0-9a-f]+)\t(.+)", entry, re.S)
                if entry and not m:
                    raise ScanError("a list of files cannot be read")
                if m:
                    head[m.group(3)] = (m.group(1), m.group(2))
        diff = git(repo, "diff", "--cached", "--name-status", "-z", "--no-renames", "--no-relative",
                   "--ignore-submodules=none").split("\0")
        gone = {path for status, path in zip(diff[::2], diff[1::2]) if status == "D"}
        for status, path in zip(diff[::2], diff[1::2]):
            if status != "D" and (path not in index or index[path] == head.get(path)):
                raise ScanError("a staged file is missing from the index")
        if set(head) - gone - set(index):
            raise ScanError("a file of the last commit is missing from the index")
        files = 0
        for path, (mode, blob) in index.items():
            if not every and head.get(path) == (mode, blob):
                continue
            if mode == "160000":            # a submodule: a commit id, no text
                self.submodules += 1
                continue
            text = _blob(repo, blob, strict=True)
            if text is None:
                self.binary += 1
                continue
            files += 1
            for n, line in enumerate(text.splitlines(), 1):
                self.test(STAGED, path, n, line, text)
        return files
