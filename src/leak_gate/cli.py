"""leak-gate: alert when a term from your private list lands in a commit.

  leak-gate scan [--staged | --all | --push [REMOTE [URL]]] [--repo DIR]
  leak-gate watch [--since DATE]
  leak-gate alerts
  leak-gate ack

Exit codes: 0 clean, 1 hits, 2 cannot scan.
"""
import argparse
import os
import subprocess
import sys
from pathlib import Path

from . import __version__, rules, watch
from .scan import ID, ScanError, Scanner, commit_of, git, settle, shown


def _home(env, default):
    return Path(os.environ.get(env) or Path.home() / default) / "leak-gate"


def settings(args):
    """Each path: the flag, then the environment, then the default under the user's config folder."""
    config, state = _home("XDG_CONFIG_HOME", ".config"), _home("XDG_STATE_HOME", ".local/state")
    allow = args.allow or os.environ.get("LEAK_GATE_ALLOW")
    if not allow and (config / "allow.txt").is_file():
        allow = config / "allow.txt"
    return {
        "list": args.list or os.environ.get("LEAK_GATE_LIST") or config / "terms.txt",
        "allow": allow,
        "repos": args.repos or os.environ.get("LEAK_GATE_REPOS") or config / "repos.txt",
        "state": args.state or os.environ.get("LEAK_GATE_STATE") or state,
    }


def remote_holds(repo, remote, url):
    """The commits of this clone that the place a push goes to holds now, asked of that place itself
    (`git ls-remote`). None when it cannot be asked. The clone's remote-tracking refs are never read:
    they say what a remote held at the last fetch, perhaps under another URL.
    git can turn a URL into another one (`url.<base>.insteadOf`, and `pushInsteadOf` for a push alone),
    so a URL is asked only when git says it asks that URL as written. url is the one the push goes to,
    as git gives it to the hook, or the push URL git names for the remote."""
    named = True
    if not url and remote:
        r = subprocess.run(["git", "-C", str(repo), "remote", "get-url", "--push", "--all", remote],
                           capture_output=True, text=True)
        named = r.returncode == 0                                         # no such name: git was given a URL
        urls = r.stdout.splitlines() if named else [remote]
        url = urls[0] if len(urls) == 1 else None
    if not url:
        return None
    if not named:                          # a push turns this URL into another one: that one is not known here
        r = subprocess.run(["git", "-C", str(repo), "config", "-z", "--get-regexp", r"^url\..*\.pushinsteadof$"],
                           capture_output=True)
        starts = [rule.partition(b"\n")[2] for rule in r.stdout.split(b"\0") if rule]
        if r.returncode not in (0, 1) or any(os.fsencode(url).startswith(start) for start in starts):
            return None
    r = subprocess.run(["git", "-C", str(repo), "ls-remote", "--get-url", "--", url], capture_output=True, text=True)
    if r.returncode != 0 or r.stdout != url + "\n":                       # ls-remote would ask another place
        return None
    r = subprocess.run(["git", "-C", str(repo), "ls-remote", "--", url], capture_output=True, text=True,
                       env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    if r.returncode != 0:
        return None
    ids = {line.split("\t")[0] for line in r.stdout.splitlines() if line}
    if not all(ID.fullmatch(i) for i in ids):
        return None
    known = git(repo, "cat-file", "--batch-check=%(objecttype) %(objectname)", stdin="".join("%s\n" % i for i in ids))
    return [line.split()[1] for line in known.splitlines() if line.startswith("commit ")]


def push_revs(repo, lines):
    """What a push sends, from the lines git gives a pre-push hook on stdin, one per ref:
    `<local ref> <local id> <remote ref> <remote id>`. Returns (tips, held): the commit each sent ref
    names, and the commits git says the remote has under those refs, when this clone holds them."""
    tips, held = [], []
    for line in lines:
        parts = line.split()
        if not parts:
            continue
        if len(parts) != 4 or not ID.fullmatch(parts[1]) or not ID.fullmatch(parts[3]):
            raise ScanError("a line of the push cannot be read")
        if set(parts[1]) == {"0"}:         # a ref is deleted: nothing leaves
            continue
        tip, there = commit_of(repo, parts[1]), commit_of(repo, parts[3])
        if not tip:
            raise ScanError("a ref of the push does not point at a commit: it cannot be scanned")
        tips.append(tip)
        if there:                          # all zeros (a new ref) and a commit this clone lacks name none
            held.append(there)
    return tips, held


def scan(args, cfg):
    notes = []
    try:
        terms = rules.load_terms(cfg["list"])
        allow = rules.load_allow(cfg["allow"]) if cfg["allow"] else []
        scanner = Scanner(terms, allow)
        settle(args.repo or ".", args.repo is not None)
        args.repo = args.repo or "."
        if args.push is not None:
            if len(args.push) > 2:
                raise ScanError("--push takes a remote name and a URL, no more")
            tips, held = push_revs(args.repo, sys.stdin.read().splitlines())
            there = remote_holds(args.repo, *(args.push + ["", ""])[:2]) if tips else []
            if there is None:
                notes.append("the remote cannot be asked what it holds: each commit it is not known to hold is scanned")
            if not tips:
                notes.append("no ref is sent: nothing to scan")
            what = "%d commit(s) to push" % (scanner.commits(args.repo, tips, held + (there or [])) if tips else 0)
        else:
            what = "%d %s file(s)" % (scanner.index(args.repo, args.all), "indexed" if args.all else "staged")
    except (rules.ListError, ScanError) as e:
        print("leak-gate: %s" % e)
        return 2
    for note in notes:
        print("leak-gate: %s" % note)
    for sha, path, n in scanner.hits:
        where = "" if args.push is None else "commit %s " % sha
        print("leak-gate: %s%s:%s: a term on the list" % (where, shown(path), n))
    print("leak-gate: %s, %d term(s), %d hit(s)%s" % (what, len(terms), len(scanner.hits), scanner.skipped()))
    return 1 if scanner.hits else 0


def main(argv=None):
    paths = argparse.ArgumentParser(add_help=False)
    paths.add_argument("--list", help="the term list (LEAK_GATE_LIST; default <config>/leak-gate/terms.txt)")
    paths.add_argument("--allow", help="the allow file (LEAK_GATE_ALLOW; default <config>/leak-gate/allow.txt when present)")
    paths.add_argument("--repos", help="the repos file of watch (LEAK_GATE_REPOS; default <config>/leak-gate/repos.txt)")
    paths.add_argument("--state", help="the state folder of watch (LEAK_GATE_STATE; default <state>/leak-gate)")
    ap = argparse.ArgumentParser(prog="leak-gate", description=__doc__.split("\n\n")[0],
                                 epilog="Exit codes: 0 clean, 1 hits, 2 cannot scan.")
    ap.add_argument("--version", action="version", version="leak-gate " + __version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", parents=[paths], help="scan what is about to leave this repo")
    mode = s.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true", help="the staged files, each whole (the default)")
    mode.add_argument("--all", action="store_true", help="every file in the index (an audit)")
    mode.add_argument("--push", nargs="*", metavar=("REMOTE", "URL"),
                      help="the commits a push sends; reads the pre-push hook's lines on stdin")
    s.add_argument("--repo", help="a folder of the repo (default: the current folder)")
    w = sub.add_parser("watch", parents=[paths], help="fetch the listed repos and scan each new commit")
    w.add_argument("--since", metavar="DATE",
                   help="first run of a repo: scan the tree, then every commit except the first commit of the default branch that is older than DATE (YYYY-MM-DD) and the commits it reaches (default: every commit)")
    sub.add_parser("alerts", parents=[paths], help="print the open alerts (exit 1 when there are any)")
    sub.add_parser("ack", parents=[paths], help="acknowledge the open alerts")
    args = ap.parse_args(argv)
    cfg = settings(args)
    if args.cmd == "scan":
        return scan(args, cfg)
    if args.cmd == "watch":
        return watch.run(cfg["list"], cfg["allow"], cfg["repos"], cfg["state"], args.since)
    if args.cmd == "alerts":
        return watch.alerts(cfg["state"])
    return watch.ack(cfg["state"])
