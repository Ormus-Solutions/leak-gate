"""leak-gate: alert when a term from your private list lands in a commit.

  leak-gate scan [--staged | --all | --push [REMOTE]] [--repo DIR]
  leak-gate watch [--since DATE]
  leak-gate alerts
  leak-gate ack

Exit codes: 0 clean, 1 hits, 2 cannot scan.
"""
import argparse
import os
import sys
from pathlib import Path

from . import __version__, rules, watch
from .scan import ScanError, Scanner, git, shown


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


def push_revs(repo, remote, lines):
    """The rev-list arguments for what a push sends, from the lines git gives a pre-push hook."""
    revs = []
    for line in lines:
        parts = line.split()
        if len(parts) != 4:
            continue
        local, there = parts[1], parts[3]
        if set(local) == {"0"}:            # a branch is deleted: nothing leaves
            continue
        revs.append(local)
        if set(there) != {"0"} and watch._is_commit(repo, there):
            revs.append("^" + there)
    if not revs:
        return []
    return revs + (["--not", "--remotes=" + remote] if remote else [])


def scan(args, cfg):
    try:
        terms = rules.load_terms(cfg["list"])
        allow = rules.load_allow(cfg["allow"]) if cfg["allow"] else []
        scanner = Scanner(terms, allow)
        git(args.repo, "rev-parse", "--git-dir")
        if args.push is not None:
            revs = push_revs(args.repo, args.push, sys.stdin.read().splitlines())
            what = "%d commit(s) to push" % (scanner.commits(args.repo, revs) if revs else 0)
        else:
            what = "%d %s file(s)" % (scanner.index(args.repo, args.all), "indexed" if args.all else "staged")
    except (rules.ListError, ScanError) as e:
        print("leak-gate: %s" % e)
        return 2
    for sha, path, n in scanner.hits:
        where = "" if args.push is None else "commit %s " % sha
        print("leak-gate: %s%s:%s: a term on the list" % (where, shown(path), n))
    print("leak-gate: %s, %d term(s), %d hit(s)" % (what, len(terms), len(scanner.hits)))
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
    mode.add_argument("--push", nargs="?", const="", metavar="REMOTE",
                      help="the commits a push sends; reads the pre-push hook's lines on stdin")
    s.add_argument("--repo", default=".", help="the work tree (default: the current folder)")
    w = sub.add_parser("watch", parents=[paths], help="fetch the listed repos and scan each new commit")
    w.add_argument("--since", metavar="DATE",
                   help="first run of a repo: scan the tree, then only commits after DATE (default: every commit)")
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
