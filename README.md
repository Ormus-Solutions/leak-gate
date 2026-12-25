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
leak-gate: site: ok, 1 file(s), 1 commit(s), 0 hit(s), main 350a1541c5c0
leak-gate: tools: ok, 1 file(s), 1 commit(s), 0 hit(s), main f6f078b6ea37
```

Someone pushes a commit to `site` that adds a listed word on line 3 of `docs/setup.md`. The next run exits 1:

```console
$ leak-gate watch
leak-gate: ALERT site: listed term at docs/setup.md:3 in commit 00c05af9daf4
leak-gate: site: ok, 1 commit(s), 1 hit(s), main 00c05af9daf4
leak-gate: tools: ok, 0 commit(s), 0 hit(s), main f6f078b6ea37
```

A commit is scanned once, so the run after that raises nothing new and exits 0. The alert stays open until a person acknowledges it:

```console
$ leak-gate watch
leak-gate: site: ok, 0 commit(s), 0 hit(s), main 00c05af9daf4
leak-gate: tools: ok, 0 commit(s), 0 hit(s), main f6f078b6ea37
leak-gate: open alerts in /tmp/leak-gate-demo/.local/state/leak-gate/ALERT (leak-gate alerts, then leak-gate ack)
$ leak-gate alerts
[2026-12-25 15:43:14 CST] site: listed term at docs/setup.md:3 in commit 00c05af9daf4
$ leak-gate ack
leak-gate: alerts acknowledged, kept in /tmp/leak-gate-demo/.local/state/leak-gate/ALERT.acked-20261225-154314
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

Pre-push, in `.git/hooks/pre-push` ([`examples/hooks/pre-push`](examples/hooks/pre-push)). It scans the commits the push sends: added lines and messages. git gives the hook the name of the remote, the URL the push goes to, and one line per ref on stdin.

```sh
#!/bin/sh
exec leak-gate scan --push "$1" "$2"
```

Make the file executable (`chmod +x`). `leak-gate scan --all` scans every file in the index: an audit of a repo, not a gate.

## What each mode scans

| Mode | Scanned | Not scanned |
|---|---|---|
| `scan --staged` | Each file in the index that differs from the commit `HEAD` names, whole, as staged. Before the first commit: each file in the index. | The commit message. Changes that are not staged. Binary files and submodules. |
| `scan --all` | Each file in the index, whole, as staged. | Files outside the index (not tracked, ignored). The history. Binary files and submodules. |
| `scan --push` | For each ref the push sends: each commit the ref reaches and the remote does not hold. Per commit: the message and the lines it adds (for a merge, against its first parent). | Commits the remote holds. A ref the push deletes. Tag messages. Binary files and submodules. |
| `watch` | First run of a repo: each file at the default branch, then each commit of each branch. Later runs: each commit a branch reaches now and no branch reached at the last run. Per commit as for a push. | Commits that only a tag reaches. Commits scanned by an earlier run. With `--since DATE`, on the first run: the first commit of the default branch with an older commit date and every commit it reaches, whatever their dates (see step 4 below). Binary files and submodules. |

The last line of a run says how much it scanned: `1 staged file(s)`, `4 indexed file(s)`, `2 commit(s) to push`, and for each repo of `watch` `1 commit(s)` (on the first run also `1 file(s)`). A file of the index that was not scanned is counted on the same line: `0 staged file(s), 2 term(s), 0 hit(s); not scanned: 1 binary file(s), 1 submodule(s)`. The first run of `watch` counts the files at the default branch the same way: `1 file(s)` are the text files it scanned, and `; not scanned: 1 binary file(s)` ends the line. A binary file that a commit changes is skipped and not counted.

**The folder does not matter.** `scan --staged` and `scan --all` find the top of the work tree first (`git rev-parse --show-toplevel`), list the whole index there with full paths, and read each file by the id the index holds for it. A run from a subfolder, or with `--repo` set to one, scans the same files as a run from the top. A bare repo or the `.git` folder has no work tree: exit code 2.

**The environment of git does not pick another repo.** git reads `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, `GIT_OBJECT_DIRECTORY` and `GIT_COMMON_DIR` before the folder it runs in, and it sets some of them for a hook: `GIT_INDEX_FILE` for a pre-commit hook, and `GIT_DIR` too in a linked work tree (measured with git 2.55.0 for pre-commit, post-commit and pre-push). So `scan` asks git for the repo twice: with its environment, and without the names `git rev-parse --local-env-vars` lists and `GIT_NAMESPACE`. Both answers must be one repo (the same git folder, common folder and object store), and `GIT_INDEX_FILE` must name the index git itself uses for this work tree (`git rev-parse --git-path index` without that name), or one of the two files git writes beside it and names for a hook: `index.lock` for `git commit -a`, `next-index-<number>.lock` for `git commit <file>`. Those two count only when the file exists. Then the scan reads what the environment names, which is the index of the commit being made. In any other case the run scans nothing and ends with exit code 2:

- `--repo` names one repo and the environment another. A hook of one repo that scans a second one has to start it without those names: `env -u GIT_DIR -u GIT_INDEX_FILE leak-gate scan --all --repo <folder>`.
- The run has no `--repo`, starts in a folder of one repo, and the environment names another (a hook that goes to another repo with `cd`).
- `GIT_INDEX_FILE` names any other file: one outside the git folder, the index of a linked work tree (`.git/worktrees/<name>/index`) or of a submodule (`.git/modules/<name>/index`), a second index a script made, or a file that does not exist.
- `--repo` names a folder that is in no repo.
- The top folder git names for the work tree (`GIT_WORK_TREE`, the setting `core.worktree`) is in another repo.

A run without `--repo` in a folder that is in no repo scans the repo the environment names: a git folder that lies apart from its work tree (`git --git-dir=<git folder> --work-tree=<folder> commit`) starts its hooks that way. `watch` takes the same names out of its own environment before it starts git: its clones are its own, and no repo the environment names is read or written.

**What the remote holds.** `scan --push` takes it from two places, and from nothing else:

- the commit git says the remote has under the pushed ref (the fourth field of the hook's line), when this clone holds that commit;
- the commits the remote itself names when asked (`git ls-remote` on the URL of the push), when this clone holds them. This is one more connection to the remote for each push.

git can turn a URL into another one before it connects (`url.<base>.insteadOf`, and `url.<base>.pushInsteadOf` for a push alone), in any config file it reads. That is the set-up for "fetch from a mirror, push to the real place". The remote is asked only when git says it asks the URL of the push as written (`git ls-remote --get-url`); when a rule would turn that URL into another one, the remote is not asked, so a mirror never answers for the place the push goes to. A rule that only turns the remote's URL into the URL of the push changes nothing here.

The clone's remote-tracking refs (`origin/main`) are never read: they say what a remote held at the last fetch, and after `git remote set-url` they describe another place. When the remote cannot be asked, the run says so (`the remote cannot be asked what it holds`) and only the first source counts; for a new ref that means each commit the ref reaches. With the older hook line `exec leak-gate scan --push "$1"` the URL is the push URL of that remote; a remote with more than one push URL is not asked. When `$1` is a URL and not a name (`git push <url>`), the older line cannot tell where a `pushInsteadOf` rule sends the push, so under such a rule the remote is not asked.

**A run that cannot tell what to scan ends with exit code 2**, never with 0 hits:

- a line of the push that is not `<local ref> <local id> <remote ref> <remote id>`;
- a pushed ref that points at no commit (a tag on a file or a folder);
- a pushed ref or a branch of `watch` whose commit is not among the scanned commits, while no commit the remote holds (for `watch`: no branch of the last run) reaches it;
- a file `git diff --cached` names as staged that is not among the files to scan;
- a file of the commit `HEAD` names that is not in the index, while `git diff --cached` does not say it is deleted;
- an index with a merge conflict;
- an environment of git that names another repo or index than the folder or `--repo` (see "The environment of git does not pick another repo" above);
- a first run of `watch` that lists no file at the default branch, while the tree there is not empty;
- a `--since` value that is not a date as `YYYY-MM-DD`;
- a `watch` run while another run holds the state folder;
- a term list or an allow file that is not UTF-8 text, and a term with a character that does not show (see "The term list").

A push that sends no ref, or only deletes refs, prints `no ref is sent: nothing to scan` and exits 0.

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
- The file is UTF-8 text. A byte order mark at its start is dropped (some editors on Windows write one). A file saved as UTF-16 or UTF-32 is refused: exit code 2.
- A term with a control or format character in it is refused, with its line number and the code of the character: a zero-width space, a soft hyphen, a direction mark. Such a character comes with text copied from a page or a document, nobody sees it, and the term would match nothing. A tab and the two joiners U+200C and U+200D are allowed, because some scripts need them inside a word.

### The allow file

Some uses of a term are public on purpose: a credit, a public URL. An allow rule removes that context from a line before the terms are tested, so only a term outside it counts.

- A plain line is a regex. It is removed from every scanned line.
- `strip=<regex>` followed by any of `path=<regex>`, `file=<regex>`, `line=<regex>`, separated by TABs, removes the match only when every condition holds: `path` is tested on the file's path in the repo (case-sensitive), `file` on the whole file's text, `line` on the line.

A rule removes only text it matches. Where a rule matches no text at all (`x*` between two letters, a lookahead), nothing is removed and the line stays as it is. The allow file is UTF-8 text like the term list: a byte order mark is dropped, UTF-16 and UTF-32 are refused.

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

The repos file has one repo per line: a URL, or a name and a URL. The name defaults to the last part of the URL. A local path that is not absolute, and a state folder that is not absolute, count from the folder the run starts in. A byte order mark at the start of the file is dropped.

### What `watch` does on each run

1. Takes a lock on the state folder. A run that starts while another one holds it scans nothing, says so (`another run holds the state folder: nothing scanned`) and exits 2.
2. Loads the list. A list that is missing, unreadable, empty or holds a regex that does not compile writes a `blind` alert and exits 2. This alert is written again on every run until the list is back.
3. For each repo: clones it bare on the first run, then fetches every branch from the URL the repos file gives for that name, as git resolves it (see Limits for a `url.<base>.insteadOf` rule). A URL that changes in the file is followed on the next run.
4. First run of a repo: scans every text file at the default branch, then every commit of every branch. `--since DATE` limits the commits. DATE is a day as `YYYY-MM-DD`; any other value (`yesterday`, `2026/12/01`, an empty value) stops the run with exit code 2 before anything is scanned. The cut is the first commit that `git rev-list` lists from the default branch with a commit date before the first second of that day, local time. That commit and every commit it reaches are not scanned one by one; every other commit of every branch is, and so are the files at the default branch. A day later than the last commit skips every commit of the default branch: then only the files are scanned. `--since` counts on the first run of a repo only.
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
| 2 | cannot scan: no list, no repo, git failed, a diff it cannot read or that lacks a changed file, an environment of git that names another repo | cannot scan: no list, no repos file, a clone, fetch or scan failed, another run holds the state folder, `--since` is no date |

## Limits: what it does not catch

- **Anything you did not list.** It knows only your terms. It is not a key scanner: it has no rules for the shapes of API keys, tokens or private keys. Use [gitleaks](https://github.com/gitleaks/gitleaks) for those, beside this.
- **File names.** Only file content and commit messages are tested. A term in a path is not a hit. A hit line prints the path as it is, or in double quotes with escapes (`"new\nline.txt"`) when the path holds a control character or a byte that is not UTF-8.
- **Binary files.** A file with a NUL byte in its first 8000 bytes is skipped. A text file that a git attribute marks as binary (`binary`, `-diff`, a diff driver) is scanned like any other text file.
- **Author names and e-mails, branch names, tag names and tag messages.** `watch` fetches branches only, so a commit that only a tag reaches is not scanned. A repo with no branch prints `no branches` and counts as scanned. A repo that shows no branch looks the same: with the git setting `transfer.hideRefs` or `uploadpack.hideRefs` set to `refs/heads` in the user's git config, or `uploadpack.hideRefs` in the config of a repo that is listed by a local path, `watch` printed `no branches` and exit code 0 when measured.
- **A commit message, at commit time.** `scan --staged` reads files. The message is read by `scan --push` and by `watch`.
- **A merge that `git merge` commits.** git runs no pre-commit hook for it. Its commits are read by `scan --push`. The same holds for the commits `git cherry-pick`, `git revert`, `git rebase` and `git am` make: measured with git 2.55.0, none of them ran the pre-commit hook.
- **A hook git does not start.** A hook file that is not executable is skipped (git prints a hint), and so are the hooks in `.git/hooks` when `core.hooksPath` names another folder. In both cases the commit went through when measured. When the `leak-gate` command is not on the `PATH` of the hook, the hook fails and git stops the commit.
- **Text that is not UTF-8.** A UTF-16 file has NUL bytes and is skipped as binary. In a Latin-1 file a term of plain ASCII letters is found; a term with an accented letter is not. A term is also not found when the file writes the same letter in another Unicode form (`é` as one character in the list, as `e` plus a combining accent in the file).
- **The form git stores.** Every mode reads the file as git stores it. When a clean filter changes a file on its way into git, the stored form is what is tested, not the text in the work tree (measured with a filter that rewrites the letters).
- **A term you add later.** `watch` scans a commit once. A commit it scanned before the term was on the list is not read again. Delete `<name>.tips` in the state folder and the next run scans that repo as on its first run. `scan --all` reads the files of the index as they are now.
- **The content of a submodule.** The outer repo holds a commit id for it. Run the scan inside the submodule, or name its repo in the repos file.
- **Commits a shallow clone does not hold.** `scan --push` reads the commits the clone has; the oldest one is read as a first commit, each file whole.
- **Text outside git.** Issues, pull request text, release notes and wikis are not read.
- **A hook that does not run.** `git commit --no-verify` and `git push --no-verify` skip the hooks, and a hook lives in one clone. `watch` is the second line for that, and it reports after the commit is public: it alerts, it cannot take the commit back.
- **A fetch that git sends elsewhere.** `watch` fetches as git does. With a `url.<base>.insteadOf` rule in a config git reads, the fetch goes to the other URL, and a commit is scanned on the first run after that place holds it. While a mirror is behind, a commit that the URL of the repos file already holds gives no hit yet.
- **A repo that never clones.** A failed first clone shows in the run's output and exit code 2 on every run, with no line in the alert file.
- **A default branch that changes.** The default branch is read once, at the first clone. The rewrite alert follows that branch only; a force-push to another branch raises no alert (its new commits are still scanned).

More things to know:

- There is no size limit. A file is read whole: a term on the last line of a 36 MB text file was a hit when measured.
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

The gate checks that each file parses, runs the tests (120, on an invented term list and scratch repos under a temporary folder) and greps the tracked files for home paths, private addresses and mail addresses. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT. See [LICENSE](LICENSE).
