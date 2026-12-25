# leak-gate

Alert when a client name or an internal hostname lands in a commit. The terms come from a list on your machine, and the list never leaves it.

A key scanner knows the shape of a key. It does not know the name of your client, the codename of a project or the hostname of your database. leak-gate knows only what you list, and it reports where a term was found, never the term itself.

Two modes, one rule set:

- `leak-gate scan` checks what is about to leave a repo: the staged files, or the commits of a push. Use it in a git hook.
- `leak-gate watch` fetches every branch of the repos you name into its own bare clones and scans each commit once: the lines it adds and its message. Use it from cron for repos where a hook cannot be trusted to run.

Python standard library only. It needs `python3` and `git`.

## Install

```bash
python3 -m pip install git+https://github.com/Ormus-Solutions/leak-gate
```

Then write the list (one term per line) and, for `watch`, the repos file:

```bash
mkdir -p ~/.config/leak-gate
$EDITOR ~/.config/leak-gate/terms.txt
$EDITOR ~/.config/leak-gate/repos.txt
```

[`examples/`](examples) has one of each file, with invented terms.

Some systems ship `python3` with no `pip` module, or refuse an install outside a virtual environment. There, install into one and call the tool by its path:

```console
$ python3 -m venv ~/.venvs/leak-gate
$ ~/.venvs/leak-gate/bin/python3 -m pip install git+https://github.com/Ormus-Solutions/leak-gate
$ ~/.venvs/leak-gate/bin/leak-gate --version
leak-gate 0.1.0
```

## Example

Two scratch repos, each with a bare remote, and the two invented terms of [`examples/terms.example.txt`](examples/terms.example.txt). This is the output of a run in an empty home folder.

The first run scans what is there:

```console
$ leak-gate watch
leak-gate: site: ok, 0 hit(s), main 882fe87ba878
leak-gate: tools: ok, 0 hit(s), main 882fe87ba878
```

Someone pushes a commit to `site` that adds a listed word on line 3 of `docs/setup.md`. The next run exits 1:

```console
$ leak-gate watch
leak-gate: ALERT site: listed term at docs/setup.md:3 in commit f0ae630bec6e
leak-gate: site: ok, 1 hit(s), main f0ae630bec6e
leak-gate: tools: ok, 0 hit(s), main 882fe87ba878
```

A commit is scanned once, so the run after that raises nothing new and exits 0. The alert stays open until a person acknowledges it:

```console
$ leak-gate watch
leak-gate: site: ok, 0 hit(s), main f0ae630bec6e
leak-gate: tools: ok, 0 hit(s), main 882fe87ba878
leak-gate: open alerts in /tmp/leak-gate-demo/.local/state/leak-gate/ALERT (leak-gate alerts, then leak-gate ack)
$ leak-gate alerts
[2026-12-25 03:03:02 CST] site: listed term at docs/setup.md:3 in commit f0ae630bec6e
$ leak-gate ack
leak-gate: alerts acknowledged, kept in /tmp/leak-gate-demo/.local/state/leak-gate/ALERT.acked-20261225-030302
$ leak-gate alerts
leak-gate: no open alerts
```

With the pre-commit hook below, a staged file that holds a term stops the commit:

```console
$ git commit -m "add deploy"
leak-gate: deploy.sh:2: a term on the list
leak-gate: 1 staged file(s), 2 term(s), 1 hit(s)
```

With the pre-push hook, a commit whose message holds a term stops the push:

```console
$ git push origin main
leak-gate: commit f1dc688c4728 (commit message):1: a term on the list
leak-gate: 1 commit(s) to push, 2 term(s), 1 hit(s)
error: failed to push some refs to '/tmp/leak-gate-demo/site.git'
```

## Hooks

Pre-commit, in `.git/hooks/pre-commit` ([`examples/hooks/pre-commit`](examples/hooks/pre-commit)). It scans each staged file whole, as staged:

```sh
#!/bin/sh
exec leak-gate scan --staged
```

Pre-push, in `.git/hooks/pre-push` ([`examples/hooks/pre-push`](examples/hooks/pre-push)). It scans the commits the push sends: added lines and messages.

```sh
#!/bin/sh
exec leak-gate scan --push "$1"
```

Make the file executable (`chmod +x`). `leak-gate scan --all` scans every file in the index: an audit of a repo, not a gate.

## Cron

Every 15 minutes, with the output kept in a log:

```cron
*/15 * * * * /full/path/to/leak-gate watch >> "$HOME/.local/state/leak-gate/watch.log" 2>&1
```

`command -v leak-gate` prints the full path. Cron's `PATH` is short, so the full path is the safe form. The state folder exists after the first run by hand. The examples above were run by hand; the cron line itself was not run under cron for this README.

`watch` sends nothing. An alert is a line in the `ALERT` file of the state folder, the exit code of that run, and `"alert_open": true` in `status.json`. Point your own notifier at one of those. Only `watch` writes `status.json`: after `leak-gate ack` it still says `true` until the next run.

## How it works

### The term list

One term per line.

- Blank lines and lines that start with `#` are ignored.
- A line with one of the characters `\ | * + ? [ ] ( ) { } ^ $` is a regex.
- Any other line is a whole word: it matches only with no letter, digit or underscore on either side. A dot alone does not make a regex, so `db01.corp.example` is a literal.
- Every term is case-insensitive.
- A line may start with `people:`. The prefix is dropped and the rest is the term. The scripts this tool comes from read lists that mark names of people that way; here such a term gets no other treatment.

### The allow file

Some uses of a term are public on purpose: a credit, a public URL. An allow rule removes that context from a line before the terms are tested, so only a term outside it counts.

- A plain line is a regex. It is removed from every scanned line.
- `strip=<regex>` followed by any of `path=<regex>`, `file=<regex>`, `line=<regex>`, separated by TABs, removes the match only when every condition holds: `path` is tested on the file's path in the repo (case-sensitive), `file` on the whole file's text, `line` on the line.

The allow file is used when it exists. See [`examples/allow.example.txt`](examples/allow.example.txt).

### Settings

Each path comes from the flag, then the environment variable, then the default.

| What | Flag | Environment | Default |
|---|---|---|---|
| Term list | `--list` | `LEAK_GATE_LIST` | `~/.config/leak-gate/terms.txt` |
| Allow file | `--allow` | `LEAK_GATE_ALLOW` | `~/.config/leak-gate/allow.txt`, when present |
| Repos file | `--repos` | `LEAK_GATE_REPOS` | `~/.config/leak-gate/repos.txt` |
| State folder | `--state` | `LEAK_GATE_STATE` | `~/.local/state/leak-gate` |

`XDG_CONFIG_HOME` and `XDG_STATE_HOME` move the two defaults.

The repos file has one repo per line: a URL, or a name and a URL. The name defaults to the last part of the URL.

### What `watch` does on each run

1. Takes a lock on the state folder. A second run at the same moment prints a line and exits 0.
2. Loads the list. A list that is missing, unreadable, empty or holds a regex that does not compile writes a `blind` alert and exits 2. This alert is written again on every run until the list is back.
3. For each repo: clones it bare on the first run, then fetches every branch.
4. First run of a repo: scans every text file at the default branch, then every commit of every branch. `--since DATE` limits the commits to those after the last commit of the default branch before that date. A date git cannot read limits nothing.
5. Later runs: scans each commit that is reachable from a branch now and was not reachable from a branch at the last run. For each commit: the message, and the lines it adds (for a merge, against its first parent).
6. Writes one alert per hit: repo, `file:line`, commit. Then it records the branch tips, so those commits are not scanned again.

Other alerts:

- **A rewritten default branch.** When the last seen commit of the default branch is no longer part of it (a force-push), one alert names the old and the new commit.
- **Fetch failing.** On the fourth failed fetch in a row for a repo, one alert. Each failed run exits 2 and says so; the count starts again after a fetch that works.
- **Scan failing.** When git cannot give the content, one alert per run; the tips are not recorded, so the next run tries again.

`leak-gate alerts` prints the open alerts and exits 1 when there are any. `leak-gate ack` moves the alert file to `ALERT.acked-<time>` in the state folder.

### Exit codes

| Code | `scan` | `watch` |
|---|---|---|
| 0 | no hit | every repo scanned, no new alert |
| 1 | at least one hit | this run wrote an alert |
| 2 | cannot scan: no list, no repo, git failed, a diff it cannot read or that lacks a changed file | cannot scan: no list, no repos file, a clone, fetch or scan failed |

## Limits: what it does not catch

- **Anything you did not list.** It knows only your terms. It is not a key scanner: it has no rules for the shapes of API keys, tokens or private keys. Use [gitleaks](https://github.com/gitleaks/gitleaks) for those, beside this.
- **File names.** Only file content and commit messages are tested. A term in a path is not a hit. A hit line prints the path as it is, or in double quotes with escapes (`"new\nline.txt"`) when the path holds a control character or a byte that is not UTF-8.
- **Binary files.** A file with a NUL byte in its first 8000 bytes is skipped. A text file that a git attribute marks as binary (`binary`, `-diff`, a diff driver) is scanned like any other text file.
- **Author names and e-mails, branch names, tag names and tag messages.** `watch` fetches branches only, so a commit that only a tag reaches is not scanned.
- **Text outside git.** Issues, pull request text, release notes and wikis are not read.
- **A hook that does not run.** `git commit --no-verify` and `git push --no-verify` skip the hooks, and a hook lives in one clone. `watch` is the second line for that, and it reports after the commit is public: it alerts, it cannot take the commit back.
- **A repo that never clones.** A failed first clone shows in the run's output and exit code 2 on every run, with no line in the alert file.
- **A default branch that changes.** The default branch is read once, at the first clone. The rewrite alert follows that branch only; a force-push to another branch raises no alert (its new commits are still scanned).

More things to know:

- `scan --staged` tests the whole staged file, not only the changed lines. A file that already holds a term blocks every later commit of it until the term goes or an allow rule covers it. A file whose kind changes (a symbolic link that becomes a regular file, or the reverse) is a staged file like any other; a symbolic link is tested as one line, its target path.
- A plain term matches between any two characters that are not a letter, digit or underscore. The term `acme` matches in `acme-corp` and `acme.example.org`, not in `acmeworks`.
- `scan --push` and `watch` read each commit with their own diff options. These git settings were tested and do not change what is scanned: `diff.relative`, `diff.noprefix`, `diff.mnemonicPrefix`, `diff.context`, `diff.interHunkContext`, `diff.orderFile`, `diff.renames`, `diff.external`, `diff.submodule`, `color.ui`, `log.showRoot`, `log.showSignature`, `i18n.logOutputEncoding`, `core.attributesFile`, and a diff driver with `textconv`, `binary` or `command`. `scan --staged` was tested with `diff.relative`.
- Each diff is checked against the list of files git says the commit changes (`git diff-tree -z`). A changed file with no section, a section under another name, or a line the reader does not know ends as exit code 2, never as 0 hits.
- Every mode reads the objects as they are (`git --no-replace-objects`). A replace ref (`git replace`) stays in the clone and a commit or a push carries the real object, so it does not change what is scanned.
- A file that is renamed with no change adds no line: git's rename detection is on (`-M`). When git does not pair the two names, the whole new file counts as added.

Run with Python 3.14.7 and git 2.55.0 on Linux. The lock uses `fcntl`, so Windows is not supported; macOS was not tested.

## Development

```bash
bash scripts/check.sh
```

The gate checks that each file parses, runs the tests (62, on an invented term list and scratch repos under a temporary folder) and greps the tracked files for home paths, private addresses and mail addresses. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT. See [LICENSE](LICENSE).
