# Security

## What counts

- A term, an allow rule or a line of a scanned file that shows in any output: a printed line, the alert file, `status.json`, an error message.
- A failure that ends as a clean result: exit code 0 when the list or the content could not be read.
- A commit or a file that is in the "Scanned" list below and is not scanned, while the run prints 0 hits and exits 0. The cases the tool does not cover are listed under "Limits" in the [README](README.md); those are not reports.

## What is scanned

The [README](README.md) has the detail under "What each mode scans".

- `scan --staged`: each file in the index that differs from the commit `HEAD` names, whole, from any folder of the work tree. Not the commit message.
- `scan --all`: each file in the index, whole, from any folder of the work tree. Not the history.
- `scan --push`: for each ref on the hook's stdin, each commit the ref reaches, except the commits the remote holds: the one git names on that line, and the ones the remote names when asked. The remote is asked only at the URL the push goes to: when a rule of git (`url.<base>.insteadOf`, `pushInsteadOf`) would send the question to another URL, it is not asked. Never the clone's remote-tracking refs. Not a tag message.
- `watch`: each commit of each branch, once, fetched from the URL in the repos file as git resolves it (a `url.<base>.insteadOf` rule sends the fetch to the other URL; README, Limits); on the first run also each file at the default branch. Not a commit that only a tag reaches, not an old commit against a term added later, and with `--since DATE` not the first commit of the default branch with an older commit date and no commit it reaches, whatever their dates (README, step 4). A run that starts while another one holds the state folder scans nothing and exits 2.
- Which repo: the one git finds from the folder of the run or of `--repo`. The environment of git (`GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, `GIT_OBJECT_DIRECTORY`, `GIT_COMMON_DIR`) may name the same repo, and the index git itself uses for that work tree or the `index.lock` or `next-index-<number>.lock` file git writes beside it for a commit, as git does for a hook; when it names another repo or any other index file, `scan` exits 2. `watch` reads its own clones and takes those names out of its environment.
- No mode scans a binary file (a NUL byte in its first 8000 bytes) or the content of a submodule. `scan --staged`, `scan --all` and the first run of `watch` count both on their last line; a binary file that a commit changes is not counted.
- Every term of the list is used as it is written. A list that cannot be used as written ends the run with exit code 2: a file that is not UTF-8 text, a term with a character that does not show. A byte order mark at the start of the list, the allow file or the repos file is dropped.

A run that cannot tell what to scan must end with exit code 2.

## How to report

Do not put the detail in a public issue.

If the Security tab of this repo shows "Report a vulnerability", use it. If it does not, open an issue that says only that you have a security report, with no detail, and wait for a private channel.

Never send a real term list, a real client name or a real hostname. Rebuild the case with invented terms, as the tests do.

## Versions

There are no releases. A fix lands on `main`.
