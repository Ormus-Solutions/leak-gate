# Contributing

## The gate

```bash
bash scripts/check.sh
```

It needs `python3` and `git`, installs nothing and writes only under a temporary folder. A change is ready when the gate ends with `GATE OK` on the commit you propose. Read the test count it prints, not only the exit code.

There is no hosted CI. Run the gate before you open a pull request and paste its last lines in the description.

## Rules for a change

- **Standard library only.** No dependency, at run time or for the tests.
- **A term is never printed.** No output, alert, status field, log line or error message may hold a term, an allow rule or a line of a scanned file. The tests check every output and state file for the invented terms; a new output path needs the same check.
- **Invented fixtures only.** Tests and examples use made-up words and names under reserved domains (`.invalid`, `example.org`). Never a real client, person, host or address.
- **Fail closed.** When the list or the content cannot be read, the exit code is 2. A change must not turn a failure into a clean result.
- **A behavior change ships with its test** in the same commit: one that fails before the change and passes after.
- **One change per pull request.** Keep it small.

## Commits

`type(scope): summary` in the imperative, 72 characters at most, no period at the end. Types: `feat`, `fix`, `refactor`, `perf`, `docs`, `test`, `style`, `chore`, `build`. The body says why. No emojis and no tool footers.
