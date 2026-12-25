"""Scan git content against the rules. A hit is (commit, file, line number): never the term."""
import re
import subprocess

from . import rules

MESSAGE = "(commit message)"
STAGED = "(staged)"


class ScanError(Exception):
    """git could not give the content to scan."""


def git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), "-c", "core.quotePath=false"] + list(args), capture_output=True)
    if r.returncode != 0:
        raise ScanError("git %s failed" % args[0])
    return r.stdout.decode("utf-8", "replace")


def _blob(repo, spec, strict=False):
    """The text of a blob, or None when it is binary or (unless strict) git cannot show it."""
    r = subprocess.run(["git", "-C", str(repo), "show", spec], capture_output=True)
    if r.returncode != 0 and strict:
        raise ScanError("git show failed")
    if r.returncode != 0 or b"\0" in r.stdout[:8000]:
        return None
    return r.stdout.decode("utf-8", "replace")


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
        """Every commit `git rev-list <revargs>` returns: its message and the lines it adds."""
        shas = git(repo, "rev-list", "--reverse", *revargs).split()
        for sha in shas:
            for n, line in enumerate(git(repo, "log", "-1", "--format=%B", sha).splitlines(), 1):
                self.test(sha, MESSAGE, n, line)
            diff = git(repo, "show", "--format=", "-U0", "--no-color", "--no-ext-diff",
                       "--diff-merges=first-parent", sha)
            path, n, header, texts = None, 0, True, {}

            def filetext(p):
                if p not in texts:
                    texts[p] = _blob(repo, "%s:%s" % (sha, p)) or ""
                return texts[p]

            for line in diff.splitlines():
                if line.startswith("diff --git "):
                    path, header = None, True
                elif header and line.startswith("+++ "):
                    path = line[6:] if line.startswith("+++ b/") else None
                elif line.startswith("@@"):
                    m = re.search(r"\+(\d+)", line)
                    n, header = (int(m.group(1)) if m else 0), False
                elif line.startswith("+") and path and not header:
                    self.test(sha, path, n, line[1:], lambda p=path: filetext(p))
                    n += 1
        return len(shas)

    def index(self, repo, every=False):
        """The staged text files (added, copied, modified, renamed), each whole, as staged.
        every=True takes each file in the index instead (an audit)."""
        cmd = ["ls-files", "-z"] if every else ["diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR"]
        links = {e.split("\t", 1)[1] for e in git(repo, "ls-files", "-s", "-z").split("\0")
                 if e.startswith("160000 ")}   # submodules: a commit id, no text
        files = [f for f in git(repo, *cmd).split("\0") if f and f not in links]
        for path in files:
            text = _blob(repo, ":" + path, strict=True)
            for n, line in enumerate((text or "").splitlines(), 1):
                self.test(STAGED, path, n, line, text)
        return len(files)
