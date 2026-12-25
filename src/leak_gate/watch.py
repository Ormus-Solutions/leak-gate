"""watch: fetch every branch of the listed repos into bare clones and scan each commit once.

State folder:
  clones/<name>      a bare clone, owned by leak-gate
  <name>.tips        the branch tips of the last scanned run
  <name>.main        the default branch's commit of the last scanned run
  <name>.fetchfails  how many fetches failed in a row
  ALERT              the open alerts; it stays until `leak-gate ack` moves it away
  status.json        the last run
"""
import datetime
import fcntl
import json
import os
import re
import subprocess
import time
from pathlib import Path

from . import rules
from .scan import ID, ScanError, Scanner, commit_of, git, git_names, shown

FETCH_FAILS = 4          # alert when this many fetches in a row failed
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class ReposError(Exception):
    """The repos file cannot be used."""


def load_repos(path):
    """One repo per line: `URL` or `NAME URL`. # lines ignored. The name defaults to the URL's last part."""
    try:
        lines = Path(path).expanduser().read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError) as e:
        raise ReposError("cannot read the repos file (%s)" % type(e).__name__)
    repos = {}
    for n, raw in enumerate(lines, 1):
        parts = raw.split()
        if not parts or parts[0].startswith("#"):
            continue
        if len(parts) > 2:
            raise ReposError("line %d of the repos file has more than a name and a URL" % n)
        url = parts[-1]
        name = parts[0] if len(parts) == 2 else re.sub(r"\.git$", "", url.rstrip("/")).rsplit("/", 1)[-1].rsplit(":", 1)[-1]
        if not NAME.match(name) or name in repos:
            raise ReposError("line %d of the repos file: the name is not usable or is used twice" % n)
        if "://" not in url and ":" not in url.split("/")[0]:      # a local path, as git reads it
            url = os.path.abspath(url)
        repos[name] = url
    if not repos:
        raise ReposError("the repos file names no repo")
    return repos


def day_start(text):
    """The first second of the day YYYY-MM-DD in local time, as seconds since 1970, or None when text is
    no such date. git is never given the text: it reads a date it does not know as now, without a word."""
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            return datetime.datetime.combine(datetime.date.fromisoformat(text), datetime.time()).timestamp()
    except (ValueError, OverflowError, OSError):
        pass
    return None


def lock(state):
    """Hold the state folder for this process. None when another run holds it."""
    state.mkdir(parents=True, exist_ok=True)
    fh = open(state / ".lock", "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def _ok(repo, *args):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    return subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, env=env).returncode == 0


class Watch:
    def __init__(self, state, say=print):
        self.state, self.say = Path(state), say
        self.alert_file = self.state / "ALERT"
        self.now = time.strftime("%Y-%m-%d %H:%M:%S %Z")
        self.raised = 0

    def alert(self, line):
        with open(self.alert_file, "a", encoding="utf-8") as fh:
            fh.write("[%s] %s\n" % (self.now, line))
        self.raised += 1
        self.say("leak-gate: ALERT %s" % line)

    def status(self, **fields):
        fields.update(tick=self.now, alert_file=str(self.alert_file),
                      alert_open=self.alert_file.is_file() and self.alert_file.stat().st_size > 0)
        tmp = self.state / "status.json.tmp"
        tmp.write_text(json.dumps(fields, indent=1) + "\n", encoding="utf-8")
        tmp.replace(self.state / "status.json")

    def repo(self, name, url, terms, allow, since):
        """Scan what is new in one repo. Returns (result text, could it be scanned)."""
        clone = self.state / "clones" / name
        tips_f, main_f, fails_f = (self.state / (name + ext) for ext in (".tips", ".main", ".fetchfails"))
        if not clone.is_dir():
            clone.parent.mkdir(parents=True, exist_ok=True)
            if not _ok(self.state, "clone", "-q", "--bare", url, str(clone)):
                return "clone failed", False
            git(clone, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
            git(clone, "config", "gc.auto", "0")   # keep objects of deleted branches so old tips stay resolvable
        # From the URL of the repos file, not the one the clone was made from: the file may name a new place.
        if not _ok(clone, "fetch", "-q", "--prune", "--end-of-options", url, "+refs/heads/*:refs/remotes/origin/*"):
            n = int(fails_f.read_text() or 0) + 1 if fails_f.is_file() else 1
            fails_f.write_text("%d\n" % n)
            if n == FETCH_FAILS:
                self.alert("%s: fetch failing for %d runs; commits are not being scanned" % (name, n))
            return "fetch failed x%d" % n, False
        fails_f.unlink(missing_ok=True)
        tips = sorted(set(git(clone, "for-each-ref", "--format=%(objectname)", "refs/remotes/origin/").split()))
        if not tips:
            return "no branches", True
        head = subprocess.run(["git", "-C", str(clone), "symbolic-ref", "-q", "--short", "HEAD"],
                              capture_output=True).stdout.decode().strip()
        main_ref = "refs/remotes/origin/" + head
        main_new = git(clone, "rev-parse", main_ref).strip() if head and _ok(clone, "rev-parse", "-q", "--verify", main_ref) else ""
        scanner, files = Scanner(terms, allow), None
        try:
            if not tips_f.is_file() or not tips_f.read_text().strip():
                base = ""
                if main_new:
                    files = scanner.tree(clone, main_new)
                    if since is not None:       # the first commit git lists that is older than since
                        dated = (line.split() for line in git(clone, "rev-list", "--timestamp", main_new).splitlines())
                        base = next((sha for stamp, sha in dated if int(stamp) < since), "")
                count = scanner.commits(clone, tips, [base] if base else [])
            else:
                old = [s for s in tips_f.read_text().split() if ID.fullmatch(s) and commit_of(clone, s)]
                main_old = main_f.read_text().strip() if main_f.is_file() else ""
                if main_old and main_new and commit_of(clone, main_old) \
                        and not _ok(clone, "merge-base", "--is-ancestor", main_old, main_new):
                    self.alert("%s: %s was rewritten (force-push): %s is no longer in %s"
                               % (name, head, main_old[:12], main_new[:12]))
                count = scanner.commits(clone, tips, old)
        except ScanError:
            self.alert("%s: scan failed; tips not advanced, will retry" % name)
            return "scan failed", False
        for sha, path, n in scanner.hits:
            self.alert("%s: listed term at %s:%s in commit %s" % (name, shown(path), n, sha))
        tips_f.write_text("\n".join(tips) + "\n")
        main_f.write_text(main_new + "\n")
        return "ok, %s%d commit(s), %d hit(s), %s %s%s" % (
            "" if files is None else "%d file(s), " % files, count, len(scanner.hits),
            head or "no default branch", main_new[:12], scanner.skipped()), True


def run(list_path, allow_path, repos_path, state, since=None, say=print):
    """One run. Exit code: 0 clean, 1 this run raised an alert, 2 something could not be scanned.
    since is a date as YYYY-MM-DD.
    The clones are the tool's own: a name in the environment by which git is told another repo, index
    or object store (a hook of git sets some) is taken out for this process and the git it starts."""
    try:
        for name in git_names():
            os.environ.pop(name, None)
    except ScanError as e:
        say("leak-gate: %s: nothing scanned" % e)
        return 2
    state = Path(state).resolve()
    held = lock(state)
    if held is None:
        say("leak-gate: another run holds the state folder: nothing scanned")
        return 2
    w = Watch(state, say)
    if since is not None:
        since = day_start(since)
        if since is None:
            reason = "--since takes a date as YYYY-MM-DD: nothing scanned"
            say("leak-gate: %s" % reason)
            w.status(ok=False, reason=reason)
            return 2
    try:
        terms = rules.load_terms(list_path)
        allow = rules.load_allow(allow_path) if allow_path else []
    except rules.ListError as e:
        w.alert("blind: %s; nothing scanned" % e)
        w.status(ok=False, reason=str(e))
        return 2
    try:
        repos = load_repos(repos_path)
    except ReposError as e:
        say("leak-gate: %s" % e)
        w.status(ok=False, reason=str(e))
        return 2
    results, scanned = {}, True
    for name, url in repos.items():
        try:
            results[name], ok = w.repo(name, url, terms, allow, since)
        except ScanError as e:
            results[name], ok = str(e), False
        scanned = scanned and ok
        say("leak-gate: %s: %s" % (name, results[name]))
    w.status(ok=scanned, repos=results)
    if w.alert_file.is_file() and w.alert_file.stat().st_size and not w.raised:
        say("leak-gate: open alerts in %s (leak-gate alerts, then leak-gate ack)" % w.alert_file)
    return 2 if not scanned else 1 if w.raised else 0


def alerts(state, say=print):
    """Print the open alerts. Exit 1 when there are any."""
    f = Path(state) / "ALERT"
    text = f.read_text(encoding="utf-8") if f.is_file() else ""
    say(text.rstrip("\n") if text.strip() else "leak-gate: no open alerts")
    return 1 if text.strip() else 0


def ack(state, say=print):
    """Acknowledge the open alerts: the file moves to ALERT.acked-<time>."""
    state = Path(state)
    held = lock(state)
    if held is None:
        say("leak-gate: a run holds the state folder; try again")
        return 2
    f = state / "ALERT"
    if f.is_file():
        to = state / ("ALERT.acked-" + time.strftime("%Y%m%d-%H%M%S"))
        f.rename(to)
        say("leak-gate: alerts acknowledged, kept in %s" % to)
    else:
        say("leak-gate: no open alerts")
    return 0
