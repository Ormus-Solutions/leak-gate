"""Tests on an invented term list and scratch repos. Nothing here is a real name or host."""
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from leak_gate import cli, rules, scan, watch  # noqa: E402

WORD = "frobnicorp"                      # a whole-word term
HOST = "db-07.qzx.invalid"               # matches the regex term below
TERMS = "# invented terms\n%s\ndb-\\d+\\.qzx\\.invalid\n" % WORD
SECRETS = (WORD, "qzx")


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="leak-gate-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.cfg = self.home / ".config" / "leak-gate"
        self.state = self.home / ".local" / "state" / "leak-gate"
        self.cfg.mkdir(parents=True)
        (self.cfg / "terms.txt").write_text(TERMS)
        self.env = {"HOME": str(self.home), "PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT / "src"),
                    "GIT_AUTHOR_NAME": "tester", "GIT_AUTHOR_EMAIL": "tester",
                    "GIT_COMMITTER_NAME": "tester", "GIT_COMMITTER_EMAIL": "tester",
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        self.seen = ""

    def git(self, repo, *args, ok=True):
        r = subprocess.run(["git", "-C", str(repo)] + list(args), env=self.env, capture_output=True, text=True)
        if ok and r.returncode:
            self.fail("git %s: %s" % (args[0], r.stderr))
        return r

    def gate(self, *args, cwd=None, stdin=""):
        r = subprocess.run([sys.executable, "-m", "leak_gate"] + list(args), env=self.env, cwd=cwd,
                           input=stdin, capture_output=True, text=True)
        self.seen += r.stdout + r.stderr
        return r.returncode, r.stdout + r.stderr

    def setting(self, key, value):
        """A line of the user's own git config, read by every git the tool starts."""
        self.env["GIT_CONFIG_GLOBAL"] = str(self.tmp / "gitconfig")
        subprocess.run(["git", "config", "--global", key, value], env=self.env, check=True)

    def scratch(self, name):
        """A work tree with one clean commit and a bare remote it pushes to."""
        remote, work = self.tmp / (name + ".git"), self.tmp / name
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], env=self.env, check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(work)], env=self.env, check=True)
        self.git(work, "remote", "add", "origin", str(remote))
        self.commit(work, "README.md", "a clean file\n", "first commit")
        return work, remote

    def commit(self, work, path, text, message, push=True):
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text(text)
        self.git(work, "add", path)
        self.git(work, "commit", "-q", "-m", message)
        if push:
            self.git(work, "push", "-q", "origin", "HEAD")
        return self.git(work, "rev-parse", "HEAD").stdout.strip()

    def watched(self, *names):
        made = [self.scratch(n) for n in names]
        (self.cfg / "repos.txt").write_text("".join("%s\n" % remote for _, remote in made))
        return made

    def alerts(self):
        f = self.state / "ALERT"
        return f.read_text().splitlines() if f.is_file() else []

    def tearDown(self):
        """No output, alert or status of any test may hold a term."""
        text = self.seen.lower()
        if self.state.is_dir():
            text += "".join(p.read_text().lower() for p in self.state.iterdir() if p.is_file())
        for secret in SECRETS:
            self.assertNotIn(secret, text)


class Terms(Case):
    def one(self, line):
        p = self.tmp / "one.txt"
        p.write_text(line + "\n")
        return rules.load_terms(p)[0]

    def test_plain_term_is_a_whole_word_any_case(self):
        rx = self.one("acme")
        self.assertTrue(rx.search("call ACME now"))
        self.assertTrue(rx.search("(acme)"))
        self.assertFalse(rx.search("acmeworks"))
        self.assertFalse(rx.search("my_acme"))

    def test_regex_characters_make_a_regex(self):
        rx = self.one(r"host-\d+")
        self.assertTrue(rx.search("xhost-12y"))
        self.assertFalse(rx.search("host-x"))

    def test_a_dot_alone_stays_literal(self):
        rx = self.one("a.b")
        self.assertTrue(rx.search("see a.b here"))
        self.assertFalse(rx.search("see axb here"))

    def test_people_prefix_is_dropped(self):
        rx = self.one("people: Ann Example")
        self.assertTrue(rx.search("thanks ann example!"))
        self.assertFalse(rx.search("people:"))

    def test_comments_and_blanks_are_ignored(self):
        p = self.tmp / "t.txt"
        p.write_text("# note\n\n  one  \n# two\n")
        self.assertEqual(len(rules.load_terms(p)), 1)

    def test_the_example_files_load(self):
        from leak_gate import watch
        ex = ROOT / "examples"
        self.assertEqual(len(rules.load_terms(ex / "terms.example.txt")), 2)
        self.assertEqual(len(rules.load_allow(ex / "allow.example.txt")), 2)
        self.assertEqual(sorted(watch.load_repos(ex / "repos.example.txt")), ["site", "your-repo"])

    def test_allow_plain_and_conditional(self):
        p = self.tmp / "allow.txt"
        p.write_text("# reviewed\nacme\\.example\\.org\nstrip=acme labs\tpath=^docs/\tline=credit\n")
        allow = rules.load_allow(p)
        self.assertNotIn("acme", rules.apply_allow(allow, "see acme.example.org"))
        self.assertNotIn("acme", rules.apply_allow(allow, "credit: Acme Labs", "docs/a.md"))
        self.assertIn("Acme", rules.apply_allow(allow, "credit: Acme Labs", "src/a.md"))
        self.assertIn("Acme", rules.apply_allow(allow, "by Acme Labs", "docs/a.md"))


class Scan(Case):
    def test_staged_term_is_a_hit(self):
        work, _ = self.scratch("one")
        (work / "notes.txt").write_text("line one\nmeet %s on monday\n" % WORD.upper())
        self.git(work, "add", "notes.txt")
        rc, out = self.gate("scan", "--staged", cwd=work)
        self.assertEqual(rc, 1)
        self.assertIn("notes.txt:2: a term on the list", out)
        self.assertIn("1 staged file(s), 2 term(s), 1 hit(s)", out)

    def test_staged_clean_passes_and_a_longer_word_is_no_hit(self):
        work, _ = self.scratch("one")
        (work / "notes.txt").write_text("the %sish style\n" % WORD)
        self.git(work, "add", "notes.txt")
        rc, out = self.gate("scan", cwd=work)
        self.seen = ""          # the longer word holds the term on purpose; it was not printed:
        self.assertNotIn(WORD, out)
        self.assertEqual(rc, 0)
        self.assertIn("0 hit(s)", out)

    def test_staged_scans_only_what_is_staged(self):
        work, _ = self.scratch("one")
        (work / "loose.txt").write_text("%s\n" % WORD)
        rc, _ = self.gate("scan", "--staged", cwd=work)
        self.assertEqual(rc, 0)

    def test_all_scans_every_indexed_file(self):
        work, _ = self.scratch("one")
        self.commit(work, "old.txt", "host %s\n" % HOST, "add a file", push=False)
        self.assertEqual(self.gate("scan", "--staged", cwd=work)[0], 0)
        rc, out = self.gate("scan", "--all", "--repo", str(work))
        self.assertEqual(rc, 1)
        self.assertIn("old.txt:1:", out)

    def test_pre_commit_hook_blocks_the_commit(self):
        work, _ = self.scratch("one")
        hook = work / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text('#!/bin/sh\nexec "%s" -m leak_gate scan --staged\n' % sys.executable)
        hook.chmod(0o755)
        (work / "notes.txt").write_text("%s\n" % WORD)
        self.git(work, "add", "notes.txt")
        before = self.git(work, "rev-parse", "HEAD").stdout
        r = self.git(work, "commit", "-q", "-m", "add notes", ok=False)
        self.seen += r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.git(work, "rev-parse", "HEAD").stdout, before)
        (work / "notes.txt").write_text("nothing here\n")
        self.git(work, "add", "notes.txt")
        self.git(work, "commit", "-q", "-m", "add notes")

    def test_push_mode_scans_added_lines_and_messages(self):
        work, _ = self.scratch("one")
        tip = self.git(work, "rev-parse", "HEAD").stdout.strip()
        self.commit(work, "a.txt", "fine\nhost %s\n" % HOST, "add a", push=False)
        new = self.commit(work, "b.txt", "fine\n", "thanks to %s" % WORD, push=False)
        rc, out = self.gate("scan", "--push", "origin", cwd=work,
                            stdin="refs/heads/main %s refs/heads/main %s\n" % (new, tip))
        self.assertEqual(rc, 1)
        self.assertIn("a.txt:2: a term on the list", out)
        self.assertIn("%s (commit message):1:" % new[:12], out)
        self.assertIn("2 commit(s) to push, 2 term(s), 2 hit(s)", out)

    def test_pre_push_hook_blocks_the_push(self):
        work, remote = self.scratch("one")
        hook = work / ".git" / "hooks" / "pre-push"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text('#!/bin/sh\nexec "%s" -m leak_gate scan --push "$1"\n' % sys.executable)
        hook.chmod(0o755)
        before = self.git(remote, "rev-parse", "main").stdout
        self.commit(work, "a.txt", "%s\n" % WORD, "add a", push=False)
        r = self.git(work, "push", "-q", "origin", "HEAD", ok=False)
        self.seen += r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.git(remote, "rev-parse", "main").stdout, before)

    def test_push_of_a_new_branch_scans_only_its_new_commits(self):
        work, _ = self.scratch("one")
        self.git(work, "checkout", "-q", "-b", "topic")
        new = self.commit(work, "t.txt", "fine\n", "topic work", push=False)
        rc, out = self.gate("scan", "--push", "origin", cwd=work,
                            stdin="refs/heads/topic %s refs/heads/topic %s\n" % (new, "0" * 40))
        self.assertEqual(rc, 0)
        self.assertIn("1 commit(s) to push", out)

    def test_allow_rule_removes_a_hit(self):
        work, _ = self.scratch("one")
        (work / "notes.txt").write_text("docs at https://%s.example.org/start\n" % WORD)
        self.git(work, "add", "notes.txt")
        self.assertEqual(self.gate("scan", cwd=work)[0], 1)
        (self.cfg / "allow.txt").write_text("https://%s\\.example\\.org\n" % WORD)
        self.assertEqual(self.gate("scan", cwd=work)[0], 0)

    def test_missing_list_exits_2(self):
        work, _ = self.scratch("one")
        (self.cfg / "terms.txt").unlink()
        rc, out = self.gate("scan", "--staged", cwd=work)
        self.assertEqual(rc, 2)
        self.assertIn("cannot read the term list", out)

    def test_empty_list_exits_2(self):
        work, _ = self.scratch("one")
        (self.cfg / "terms.txt").write_text("# nothing yet\n")
        self.assertEqual(self.gate("scan", cwd=work)[0], 2)

    def test_bad_regex_exits_2_and_is_not_printed(self):
        work, _ = self.scratch("one")
        (self.cfg / "terms.txt").write_text("%s\n(%s\n" % (WORD, WORD))
        rc, out = self.gate("scan", cwd=work)
        self.assertEqual(rc, 2)
        self.assertIn("line 2 of the term list", out)

    def test_not_a_repo_exits_2(self):
        self.assertEqual(self.gate("scan", "--repo", str(self.tmp))[0], 2)

    def test_list_from_flag_and_from_env(self):
        work, _ = self.scratch("one")
        other = self.tmp / "other.txt"
        other.write_text("clean\n")
        (work / "notes.txt").write_text("%s and a clean word\n" % WORD)
        self.git(work, "add", "notes.txt")
        self.assertEqual(self.gate("scan", cwd=work)[0], 1)
        rc, out = self.gate("scan", "--list", str(other), cwd=work)
        self.assertEqual(rc, 1)
        self.assertIn("1 term(s)", out)
        self.env["LEAK_GATE_LIST"] = str(other)
        self.assertEqual(self.gate("scan", cwd=work)[0], 1)
        (work / "notes.txt").write_text("%s only\n" % WORD)
        self.git(work, "add", "notes.txt")
        self.assertEqual(self.gate("scan", cwd=work)[0], 0)


# File names git writes in quotes in a diff header, or that a command line could misread,
# with the form a hit line shows for each.
NAMES = [
    (b'we"ird.txt', 'we"ird.txt'),                 # a double quote
    (b"a\\b.txt", "a\\b.txt"),                     # a backslash
    (b"ta\tb.txt", '"ta\\tb.txt"'),                # a tab
    (b"new\nline.txt", '"new\\nline.txt"'),        # a newline
    (b"lat\xffin.txt", '"lat\\xffin.txt"'),        # a byte that is not UTF-8
    (b" lead.txt", " lead.txt"),                   # a leading space
    (b"-dash.txt", "-dash.txt"),                   # a leading dash
    (b"my file.txt", "my file.txt"),               # a space: git adds a tab after the name
    (b"1:x.txt", "1:x.txt"),                       # reads as a stage number after a colon
    (b'a "b\t', '"a \\"b\\t"'),                     # in quotes, and the tab git adds after them
]


class Names(Case):
    def put(self, work, name, text):
        with open(os.fsencode(str(work)) + b"/" + name, "w") as fh:
            fh.write(text)
        self.git(work, "add", "-A")

    def commit_all(self, work, message, push=True):
        self.git(work, "commit", "-q", "-m", message)
        if push:
            self.git(work, "push", "-q", "origin", "HEAD")
        return self.git(work, "rev-parse", "HEAD").stdout.strip()

    def push_scan(self, work, new, old):
        return self.gate("scan", "--push", "origin", cwd=work,
                         stdin="refs/heads/main %s refs/heads/main %s\n" % (new, old))

    def test_staged_scans_every_file_name(self):
        work, _ = self.scratch("one")
        for name, shown in NAMES:
            with self.subTest(name=name):
                self.put(work, name, "ask %s\n" % WORD)
                rc, out = self.gate("scan", "--staged", cwd=work)
                self.assertEqual(rc, 1, out)
                self.assertIn("leak-gate: %s:1: a term on the list\n" % shown, out)
                self.assertIn("1 staged file(s), 2 term(s), 1 hit(s)", out)
                self.commit_all(work, "add one", push=False)
        rc, out = self.gate("scan", "--all", cwd=work)
        self.assertEqual(rc, 1, out)
        self.assertIn("%d hit(s)" % len(NAMES), out)

    def test_push_scans_every_file_name(self):
        work, _ = self.scratch("one")
        for name, shown in NAMES:
            with self.subTest(name=name):
                old = self.git(work, "rev-parse", "HEAD").stdout.strip()
                self.put(work, name, "ask %s\n" % WORD)
                new = self.commit_all(work, "add one", push=False)
                rc, out = self.push_scan(work, new, old)
                self.assertEqual(rc, 1, out)
                self.assertIn("leak-gate: commit %s %s:1: a term on the list\n" % (new[:12], shown), out)
                self.assertIn("1 commit(s) to push, 2 term(s), 1 hit(s)", out)

    def test_watch_scans_every_file_name_in_a_new_commit(self):
        (one, _), = self.watched("one")
        self.assertEqual(self.gate("watch")[0], 0)
        for n, (name, shown) in enumerate(NAMES, 1):
            with self.subTest(name=name):
                self.put(one, name, "ask %s\n" % WORD)
                sha = self.commit_all(one, "add one")
                rc, out = self.gate("watch")
                self.assertEqual(rc, 1, out)
                self.assertEqual(len(self.alerts()), n)
                self.assertTrue(self.alerts()[-1].endswith(
                    "one: listed term at %s:1 in commit %s" % (shown, sha[:12])), self.alerts()[-1])

    def test_watch_first_run_scans_every_file_name_in_the_tree(self):
        work, remote = self.scratch("one")
        for name, _ in NAMES:
            self.put(work, name, "ask %s\n" % WORD)
        self.commit_all(work, "add all")
        (self.cfg / "repos.txt").write_text("%s\n" % remote)
        rc, out = self.gate("watch", "--since", "2099-01-01")
        self.assertEqual(rc, 1, out)
        self.assertEqual(len(self.alerts()), len(NAMES))
        for _, shown in NAMES:
            self.assertEqual(len([a for a in self.alerts() if "listed term at %s:1 in commit" % shown in a]), 1)

    def test_push_path_rule_applies_to_a_name_with_a_space(self):
        work, _ = self.scratch("one")
        old = self.git(work, "rev-parse", "HEAD").stdout.strip()
        (self.cfg / "allow.txt").write_text("strip=%s\tpath=file\\.txt$\n" % WORD)
        self.put(work, b"my file.txt", "ask %s\n" % WORD)
        new = self.commit_all(work, "add one", push=False)
        rc, out = self.push_scan(work, new, old)
        self.assertEqual(rc, 0, out)

    def test_push_scans_when_git_is_set_to_write_no_prefix(self):
        work, _ = self.scratch("one")
        old = self.git(work, "rev-parse", "HEAD").stdout.strip()
        self.git(work, "config", "diff.noprefix", "true")
        new = self.commit(work, "a.txt", "ask %s\n" % WORD, "add a", push=False)
        rc, out = self.push_scan(work, new, old)
        self.assertEqual(rc, 1, out)
        self.assertIn("a.txt:1: a term on the list", out)

    def test_push_scans_the_text_after_a_bare_carriage_return(self):
        work, _ = self.scratch("one")
        old = self.git(work, "rev-parse", "HEAD").stdout.strip()
        new = self.commit(work, "a.txt", "fine\nfine\r%s\x0c%s\n" % (WORD, HOST), "add a", push=False)
        rc, out = self.push_scan(work, new, old)
        self.assertEqual(rc, 1, out)
        self.assertIn("a.txt:2: a term on the list", out)
        self.assertIn("2 hit(s)", out)

    def test_push_reads_a_submodule_change_in_any_format_git_is_set_to(self):
        work, _ = self.scratch("one")
        old = self.git(work, "rev-parse", "HEAD").stdout.strip()
        self.git(work, "config", "diff.submodule", "log")
        (work / "a.txt").write_text("fine\n")
        self.git(work, "add", "a.txt")
        self.git(work, "update-index", "--add", "--cacheinfo", "160000,%s,sub" % old)
        new = self.commit_all(work, "add a submodule", push=False)
        rc, out = self.push_scan(work, new, old)
        self.assertEqual(rc, 0, out)

    X = ":100644 100644 %s %s M\0x\0" % ("1" * 40, "2" * 40)        # git diff-tree -z: x is modified

    def fake(self, diff, raw):
        def git(repo, *args, **kw):
            return {"rev-list": "0" * 40 + "\n", "show": diff, "diff-tree": raw}.get(args[0], "")
        return mock.patch.multiple(scan, git=git, _blob=lambda *a, **k: "some text\n")

    def unreadable(self, diff, raw=X):
        """A diff that cannot be read ends as an error, never as a clean scan."""
        scanner = scan.Scanner(rules.load_terms(self.cfg / "terms.txt"))
        with self.fake(diff, raw):
            with self.assertRaises(scan.ScanError):
                scanner.commits(self.tmp, ["0" * 40])
        self.assertEqual(scanner.hits, [])

    def test_a_diff_section_that_cannot_be_read_is_an_error(self):
        head = "diff --git a/x b/x\nindex 1..2 100644\n--- a/x\n"
        self.unreadable(head + "+++ c/x\n@@ -0,0 +1 @@\n+fine\n")              # an unknown prefix
        self.unreadable(head + '+++ "b/x\\q"\n@@ -0,0 +1 @@\n+fine\n')         # an unknown escape
        self.unreadable(head + '+++ "b/x\n@@ -0,0 +1 @@\n+fine\n')             # a quote that never ends
        self.unreadable(head + "@@ -0,0 +1 @@\n+fine\n")                       # lines with no file name
        self.unreadable(head + "+++ /dev/null\n@@ -1 +0,0 @@\n+fine\n")        # an added line in a deleted file
        self.unreadable(head + "+++ b/x\n@@ what @@\n+fine\n")                 # no line number
        self.unreadable(head + "+++ b/x\n@@ -0,0 +1 @@\n+fine\nwhat is this\n")  # an unknown line
        self.unreadable("@@ -0,0 +1 @@\n+fine\n")                              # lines before any section
        self.unreadable(head + "+++ b/x\n@@ -0,0 +1 @@\n+fine")                 # an end in the middle of a line

    def test_a_header_line_git_does_not_write_is_an_error(self):
        head = "diff --git a/x b/x\nindex 1..2 100644\n"
        self.unreadable(head + "Binary files a/x and b/x differ\n")            # a file git did not show as text
        self.unreadable(head + "what is this\n")
        self.unreadable("what is this\n" + head + "--- a/x\n+++ b/x\n@@ -0,0 +1 @@\n+fine\n")
        self.unreadable("-what is this\n" + head + "--- a/x\n+++ b/x\n@@ -0,0 +1 @@\n+fine\n")
        self.unreadable(head + "--- a/x\n+++ b/x\n+++ b/x\n@@ -0,0 +1 @@\n+fine\n")   # two names for one section

    def test_a_diff_that_differs_from_the_list_of_changed_files_is_an_error(self):
        x = "diff --git a/x b/x\nindex 1..2 100644\n--- a/x\n+++ b/x\n@@ -0,0 +1 @@\n+fine\n"
        y = x.replace("/x", "/y")
        self.unreadable("")                                                     # a changed file with no section
        self.unreadable(x, self.X + self.X.replace("x", "y"))                   # the second file has no section
        self.unreadable(x + y)                                                  # a section for a file not on the list
        self.unreadable(y)                                                      # a section under another name
        self.unreadable(x, self.X.replace(" M", " D").replace("2" * 40, "0" * 40).replace(" 100644 1", " 000000 1"))
        self.unreadable(x, self.X[:-1])                                         # a list that ends in the middle
        self.unreadable(x, "what is this\0x\0")                                 # a list in an unknown form

    def test_a_readable_diff_is_scanned(self):
        diff = ("diff --git a/x b/x\ndeleted file mode 100644\nindex 1..0\n--- a/x\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n"
                'diff --git "a/y\\303\\251\\t" "b/y\\303\\251\\t"\nindex 1..2 100644\n--- "a/y\\303\\251\\t"\n'
                '+++ "b/y\\303\\251\\t"\n@@ -3 +3,2 @@\n-old\n+fine\n+ask %s\n\\ No newline at end of file\n' % WORD)
        raw = (":100644 000000 %s %s D\0x\0" % ("1" * 40, "0" * 40)) + self.X.replace("x", "y\u00e9\t")
        scanner = scan.Scanner(rules.load_terms(self.cfg / "terms.txt"))
        with self.fake(diff, raw):
            self.assertEqual(scanner.commits(self.tmp, ["0" * 40]), 1)
        self.assertEqual(scanner.hits, [("0" * 12, "y\u00e9\t", 4)])


class Settings(Case):
    """What the user's git config and the repo's attributes say must not hide a line or a message."""
    put, commit_all, push_scan = Names.put, Names.commit_all, Names.push_scan

    def first(self, name="one"):
        work, _ = self.scratch(name)
        return work, self.git(work, "rev-parse", "HEAD").stdout.strip()

    def hit(self, work, old, path="a.txt", cwd=None):
        new = self.git(work, "rev-parse", "HEAD").stdout.strip()
        rc, out = self.gate("scan", "--push", "origin", cwd=cwd or work,
                            stdin="refs/heads/main %s refs/heads/main %s\n" % (new, old))
        self.assertEqual(rc, 1, out)
        self.assertIn("leak-gate: commit %s %s:1: a term on the list\n" % (new[:12], path), out)
        self.assertIn("1 commit(s) to push, 2 term(s), 1 hit(s)", out)

    def watch_hit(self, path="a.txt"):
        rc, out = self.gate("watch")
        self.assertEqual(rc, 1, out)
        self.assertEqual(len(self.alerts()), 1)
        self.assertIn("listed term at %s:1 in commit" % path, self.alerts()[0])

    def test_push_scans_a_text_file_the_repo_marks_as_no_diff_or_binary(self):
        for n, (rule, path) in enumerate([("*.json -diff", "lock.json"), ("*.svg binary", "a.svg")]):
            with self.subTest(rule=rule):
                work, old = self.first("repo%d" % n)
                (work / ".gitattributes").write_text(rule + "\n")
                self.git(work, "add", ".gitattributes")
                self.commit(work, path, "ask %s\n" % WORD, "add a file", push=False)
                self.hit(work, old, path)
                work, old = self.first("info%d" % n)
                (work / ".git" / "info").mkdir(exist_ok=True)
                (work / ".git" / "info" / "attributes").write_text(rule + "\n")
                self.commit(work, path, "ask %s\n" % WORD, "add a file", push=False)
                self.hit(work, old, path)

    def test_push_and_watch_scan_a_text_file_the_user_marks_as_binary(self):
        (one, _), = self.watched("one")
        old = self.git(one, "rev-parse", "HEAD").stdout.strip()
        self.assertEqual(self.gate("watch")[0], 0)
        (self.tmp / "attributes").write_text("*.json -diff\n")
        self.setting("core.attributesFile", str(self.tmp / "attributes"))
        self.commit(one, "lock.json", "ask %s\n" % WORD, "add a file", push=False)
        self.hit(one, old, "lock.json")
        self.git(one, "push", "-q", "origin", "HEAD")
        self.watch_hit("lock.json")

    def test_push_and_watch_scan_under_a_diff_driver(self):
        for n, (key, value) in enumerate([("diff.quiet.textconv", "true"), ("diff.quiet.binary", "true"),
                                          ("diff.quiet.command", "true")]):
            with self.subTest(key=key):
                self.state = self.home / ("state%d" % n)
                self.env["LEAK_GATE_STATE"] = str(self.state)
                (one, _), = self.watched("driver%d" % n)
                old = self.git(one, "rev-parse", "HEAD").stdout.strip()
                self.assertEqual(self.gate("watch")[0], 0)
                (self.tmp / "attributes").write_text("*.txt diff=quiet\n")
                self.setting("core.attributesFile", str(self.tmp / "attributes"))
                self.setting(key, value)
                self.commit(one, "a.txt", "ask %s\n" % WORD, "add a file", push=False)
                self.hit(one, old)
                self.git(one, "push", "-q", "origin", "HEAD")
                self.watch_hit()
                (self.tmp / "gitconfig").unlink()

    def test_a_file_with_a_nul_byte_stays_skipped(self):
        (one, _), = self.watched("one")
        old = self.git(one, "rev-parse", "HEAD").stdout.strip()
        self.assertEqual(self.gate("watch")[0], 0)
        self.put(one, b"a.bin", "ask %s\n\0\n" % WORD)
        self.assertEqual(self.gate("scan", "--staged", cwd=one)[0], 0)
        new = self.commit_all(one, "add a binary file", push=False)
        rc, out = self.push_scan(one, new, old)
        self.assertEqual(rc, 0, out)
        self.assertIn("1 commit(s) to push, 2 term(s), 0 hit(s)", out)
        self.git(one, "push", "-q", "origin", "HEAD")
        self.assertEqual(self.gate("watch")[0], 0)

    def test_push_and_watch_scan_a_first_commit_when_git_hides_root_diffs(self):
        self.setting("log.showRoot", "false")
        remote, work = self.tmp / "one.git", self.tmp / "one"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], env=self.env, check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(work)], env=self.env, check=True)
        self.git(work, "remote", "add", "origin", str(remote))
        self.commit(work, "a.txt", "ask %s\n" % WORD, "first commit", push=False)
        self.hit(work, "0" * 40)
        (two, _), = self.watched("two")
        self.assertEqual(self.gate("watch")[0], 0)
        self.git(two, "checkout", "-q", "--orphan", "fresh")
        self.commit(two, "a.txt", "ask %s\n" % WORD, "a new root")
        self.watch_hit()

    def test_push_from_a_subfolder_scans_the_whole_commit_under_diff_relative(self):
        work, old = self.first()
        self.setting("diff.relative", "true")
        (work / "sub").mkdir()
        self.commit(work, "a.txt", "ask %s\n" % WORD, "add a file", push=False)
        self.hit(work, old, cwd=work / "sub")

    def test_staged_from_a_subfolder_scans_every_staged_file_under_diff_relative(self):
        work, _ = self.first()
        self.setting("diff.relative", "true")
        (work / "sub").mkdir()
        (work / "a.txt").write_text("ask %s\n" % WORD)
        self.git(work, "add", "a.txt")
        rc, out = self.gate("scan", "--staged", cwd=work / "sub")
        self.assertEqual(rc, 1, out)
        self.assertIn("leak-gate: a.txt:1: a term on the list\n", out)
        self.assertIn("1 staged file(s), 2 term(s), 1 hit(s)", out)

    def test_push_and_watch_scan_a_message_in_any_output_encoding(self):
        (one, _), = self.watched("one")
        old = self.git(one, "rev-parse", "HEAD").stdout.strip()
        self.assertEqual(self.gate("watch")[0], 0)
        self.setting("i18n.logOutputEncoding", "UTF-16")
        self.commit(one, "a.txt", "fine\n", "thanks to %s" % WORD, push=False)
        self.hit(one, old, "(commit message)")
        self.git(one, "push", "-q", "origin", "HEAD")
        self.watch_hit("(commit message)")

    def test_push_scans_a_signed_commit_when_git_is_set_to_show_signatures(self):
        work, old = self.first()
        self.commit(work, "a.txt", "ask %s\n" % WORD, "thanks to %s" % WORD, push=False)
        head, body = self.git(work, "cat-file", "commit", "HEAD").stdout.split("\n\n", 1)
        signed = head + "\ngpgsig -----BEGIN SSH SIGNATURE-----\n AAAA\n -----END SSH SIGNATURE-----\n\n" + body
        new = subprocess.run(["git", "-C", str(work), "hash-object", "-t", "commit", "-w", "--stdin"], env=self.env,
                             input=signed, capture_output=True, text=True, check=True).stdout.strip()
        self.git(work, "reset", "-q", "--hard", new)
        self.setting("log.showSignature", "true")
        rc, out = self.push_scan(work, new, old)
        self.assertEqual(rc, 1, out)
        self.assertIn("%s (commit message):1: a term on the list" % new[:12], out)
        self.assertIn("%s a.txt:1: a term on the list" % new[:12], out)
        self.assertIn("1 commit(s) to push, 2 term(s), 2 hit(s)", out)

    def test_push_scans_two_near_changes_under_any_context_setting(self):
        work, _ = self.first()
        old = self.commit(work, "a.txt", "1\n2\n3\n4\n5\n", "add a file", push=False)
        self.setting("diff.interHunkContext", "5")
        self.setting("diff.context", "7")
        (self.tmp / "order").write_text("z*\n")
        self.setting("diff.orderFile", str(self.tmp / "order"))
        self.setting("diff.renames", "copies")
        self.setting("diff.mnemonicPrefix", "true")
        self.setting("diff.external", "true")
        self.setting("color.ui", "always")
        new = self.commit(work, "a.txt", "one\n2\n3\n4\nask %s\n" % WORD, "change a file", push=False)
        rc, out = self.push_scan(work, new, old)
        self.assertEqual(rc, 1, out)
        self.assertIn("a.txt:5: a term on the list", out)

    @contextlib.contextmanager
    def replaced(self, work, obj, by):
        self.git(work, "replace", obj, by)
        try:
            yield
        finally:
            self.git(work, "replace", "-d", obj)

    def test_push_and_staged_scan_the_real_objects_under_git_replace(self):
        """A replace ref stays in the clone: a commit and a push carry the real blob and the real commit."""
        work, old = self.first()
        self.put(work, b"a.txt", "ask %s\n" % WORD)
        new = self.commit_all(work, "add a", push=False)
        (self.tmp / "clean.txt").write_text("nothing here\n")
        clean = self.git(work, "hash-object", "-w", str(self.tmp / "clean.txt")).stdout.strip()
        blob = self.git(work, "rev-parse", "HEAD:a.txt").stdout.strip()
        with self.subTest("a replaced blob in a commit"), self.replaced(work, blob, clean):
            self.hit(work, old)
        empty = self.git(work, "commit-tree", old + "^{tree}", "-p", old, "-m", "add a").stdout.strip()
        with self.subTest("a replaced commit"), self.replaced(work, new, empty):
            self.hit(work, old)
        self.put(work, b"b.txt", "tell %s\n" % WORD)
        blob = self.git(work, "rev-parse", ":b.txt").stdout.strip()
        for mode, total in (("--staged", "1 staged file(s), 2 term(s), 1 hit(s)"),
                            ("--all", "3 indexed file(s), 2 term(s), 2 hit(s)")):
            with self.subTest("a replaced blob in the index", mode=mode), self.replaced(work, blob, clean):
                rc, out = self.gate("scan", mode, cwd=work)
                self.assertEqual(rc, 1, out)
                self.assertIn("leak-gate: b.txt:1: a term on the list\n", out)
                self.assertIn(total, out)

    def test_staged_scans_a_file_whose_kind_changes(self):
        work, _ = self.first()
        os.symlink("README.md", work / "link")
        (work / "plain").write_text("fine\n")
        self.git(work, "add", "-A")
        self.commit_all(work, "set up", push=False)
        (work / "link").unlink()
        (work / "link").write_text("ask %s\n" % WORD)          # a link becomes a file
        (work / "plain").unlink()
        os.symlink("%s.txt" % WORD, work / "plain")             # a file becomes a link: its target is the content
        self.git(work, "add", "-A")
        self.assertEqual(self.git(work, "diff", "--cached", "--name-status").stdout, "T\tlink\nT\tplain\n")
        rc, out = self.gate("scan", "--staged", cwd=work)
        self.assertEqual(rc, 1, out)
        self.assertIn("leak-gate: link:1: a term on the list\n", out)
        self.assertIn("leak-gate: plain:1: a term on the list\n", out)
        self.assertIn("2 staged file(s), 2 term(s), 2 hit(s)", out)

    def test_every_kind_of_change_is_read(self):
        work, old = self.first()
        (work / "keep.txt").write_text("ask %s\nmore\n" % WORD)
        (work / "mode.sh").write_text("fine\n")
        (work / "gone.txt").write_text("fine\n")
        (work / "kind").write_text("fine\n")
        (work / "sub").mkdir()
        self.git(work, "add", "-A")
        self.git(work, "update-index", "--add", "--cacheinfo", "160000,%s,module" % old)
        base = self.commit_all(work, "set up", push=False)
        self.git(work, "mv", "keep.txt", "moved.txt")                   # a rename with no change: no added line
        self.git(work, "update-index", "--chmod=+x", "mode.sh")         # a mode alone
        self.git(work, "rm", "-q", "gone.txt")                          # a removed file
        (work / "kind").unlink()
        os.symlink("moved.txt", str(work / "kind"))                     # a file that becomes a link
        (work / "empty.txt").write_text("")                             # a new empty file
        (work / "sub" / "new.txt").write_text("fine\nhost %s\n" % HOST)
        self.git(work, "add", "-A")
        self.git(work, "update-index", "--add", "--cacheinfo", "160000,%s,module" % base)
        new = self.commit_all(work, "every kind of change", push=False)
        rc, out = self.push_scan(work, new, base)
        self.assertEqual(rc, 1, out)
        self.assertIn("sub/new.txt:2: a term on the list", out)
        self.assertIn("1 commit(s) to push, 2 term(s), 1 hit(s)", out)
        self.git(work, "checkout", "-q", "-b", "topic", base)
        self.commit(work, "topic.txt", "ask %s\n" % WORD, "topic work", push=False)
        self.git(work, "checkout", "-q", "main")
        self.git(work, "merge", "-q", "--no-ff", "-m", "merge topic", "topic")
        merge = self.git(work, "rev-parse", "HEAD").stdout.strip()
        rc, out = self.gate("scan", "--push", "origin", cwd=work,
                            stdin="refs/heads/main %s refs/heads/main %s\n" % (merge, new))
        self.assertEqual(rc, 1, out)
        self.assertIn("2 commit(s) to push, 2 term(s), 2 hit(s)", out)      # the topic commit, and the merge


class Watching(Case):
    def test_first_run_on_clean_repos_is_clean(self):
        self.watched("one", "two")
        rc, out = self.gate("watch")
        self.assertEqual(rc, 0, out)
        self.assertIn("one: ok, 1 file(s), 1 commit(s), 0 hit(s), main", out)
        self.assertIn("two: ok, 1 file(s), 1 commit(s), 0 hit(s), main", out)
        self.assertEqual(self.alerts(), [])
        self.assertEqual(self.gate("alerts")[0], 0)

    def test_added_line_alerts_once_then_ack_clears_it(self):
        (one, _), _ = self.watched("one", "two")
        self.assertEqual(self.gate("watch")[0], 0)
        sha = self.commit(one, "src/notes.txt", "fine\nfine\nask %s first\n" % WORD, "add notes")
        rc, out = self.gate("watch")
        self.assertEqual(rc, 1)
        self.assertEqual(len(self.alerts()), 1)
        self.assertIn("one: listed term at src/notes.txt:3 in commit %s" % sha[:12], self.alerts()[0])
        rc, out = self.gate("watch")
        self.assertEqual(rc, 0)
        self.assertIn("open alerts", out)
        self.assertEqual(len(self.alerts()), 1)
        self.assertEqual(self.gate("alerts")[0], 1)
        rc, out = self.gate("ack")
        self.assertEqual(rc, 0)
        self.assertEqual(self.alerts(), [])
        self.assertEqual(self.gate("alerts")[0], 0)
        self.assertEqual(len(list(self.state.glob("ALERT.acked-*"))), 1)
        self.assertEqual(self.gate("watch")[0], 0)
        self.assertEqual(self.alerts(), [])

    def test_commit_message_alerts(self):
        (one, _), = self.watched("one")
        self.gate("watch")
        sha = self.commit(one, "a.txt", "fine\n", "fix the build\n\nfound on %s" % HOST)
        self.assertEqual(self.gate("watch")[0], 1)
        self.assertEqual(len(self.alerts()), 1)
        self.assertIn("(commit message):3 in commit %s" % sha[:12], self.alerts()[0])

    def test_first_run_scans_the_tree_and_the_history(self):
        work, remote = self.scratch("one")
        old = self.commit(work, "a.txt", "%s\n" % WORD, "add a")
        self.commit(work, "a.txt", "gone\n", "clean a")
        self.commit(work, "b.txt", "x\n%s\n" % HOST, "add b")
        (self.cfg / "repos.txt").write_text("%s\n" % remote)
        self.assertEqual(self.gate("watch")[0], 1)
        text = "\n".join(self.alerts())
        self.assertIn("a.txt:1 in commit %s" % old[:12], text)       # only in history
        self.assertIn("b.txt:2", text)                               # in the tree

    def test_since_bounds_the_first_run_to_the_tree(self):
        work, remote = self.scratch("one")
        self.commit(work, "a.txt", "%s\n" % WORD, "add a")
        self.commit(work, "a.txt", "gone\n", "clean a")
        (self.cfg / "repos.txt").write_text("%s\n" % remote)
        self.assertEqual(self.gate("watch", "--since", "2099-01-01")[0], 0)

    def test_other_branch_is_scanned(self):
        (one, _), = self.watched("one")
        self.gate("watch")
        self.git(one, "checkout", "-q", "-b", "topic")
        self.commit(one, "t.txt", "%s\n" % WORD, "topic work")
        self.assertEqual(self.gate("watch")[0], 1)
        self.assertIn("t.txt:1", self.alerts()[0])

    def test_allow_rule_removes_a_hit(self):
        (one, _), = self.watched("one")
        self.gate("watch")
        (self.cfg / "allow.txt").write_text("strip=%s\tpath=^docs/\n" % WORD)
        self.commit(one, "docs/credits.md", "built with %s\n" % WORD, "add credits")
        self.assertEqual(self.gate("watch")[0], 0)
        self.commit(one, "src/x.txt", "built with %s\n" % WORD, "add x")
        self.assertEqual(self.gate("watch")[0], 1)
        self.assertEqual(len(self.alerts()), 1)

    def test_a_line_that_looks_like_a_diff_header_hides_nothing(self):
        (one, _), = self.watched("one")
        self.gate("watch")
        self.commit(one, "a.txt", "++ b/other\n%s\n" % WORD, "add a")
        self.assertEqual(self.gate("watch")[0], 1)
        self.assertIn("a.txt:2", self.alerts()[0])

    def test_missing_list_alerts_and_exits_2(self):
        self.watched("one")
        (self.cfg / "terms.txt").unlink()
        rc, out = self.gate("watch")
        self.assertEqual(rc, 2)
        self.assertIn("blind: cannot read the term list", self.alerts()[0])
        self.assertIn('"ok": false', (self.state / "status.json").read_text())

    def test_missing_repos_file_exits_2(self):
        self.assertEqual(self.gate("watch")[0], 2)

    def test_fetch_failure_alerts_on_the_fourth_run_only(self):
        (_, remote), = self.watched("one")
        self.gate("watch")
        remote.rename(self.tmp / "moved.git")
        for n in range(1, 6):
            rc, out = self.gate("watch")
            self.assertEqual(rc, 2)
            self.assertIn("fetch failed x%d" % n, out)
            self.assertEqual(len(self.alerts()), 1 if n >= 4 else 0)
        self.assertIn("one: fetch failing for 4 runs", self.alerts()[0])
        (self.tmp / "moved.git").rename(remote)
        self.assertEqual(self.gate("watch")[0], 0)
        self.assertFalse((self.state / "one.fetchfails").exists())

    def test_clone_failure_exits_2_without_an_alert(self):
        (self.cfg / "repos.txt").write_text("%s\n" % (self.tmp / "nowhere.git"))
        rc, out = self.gate("watch")
        self.assertEqual(rc, 2)
        self.assertIn("clone failed", out)
        self.assertEqual(self.alerts(), [])

    def test_rewritten_main_alerts(self):
        (one, _), = self.watched("one")
        gone = self.commit(one, "a.txt", "one\n", "add a")
        self.gate("watch")
        self.git(one, "reset", "-q", "--hard", "HEAD~1")
        self.commit(one, "b.txt", "two\n", "add b", push=False)
        self.git(one, "push", "-q", "--force", "origin", "HEAD")
        rc, out = self.gate("watch")
        self.assertEqual(rc, 1)
        self.assertEqual(len(self.alerts()), 1)
        self.assertIn("one: main was rewritten (force-push): %s is no longer in" % gone[:12], self.alerts()[0])
        self.assertEqual(self.gate("watch")[0], 0)

    def test_status_names_each_repo(self):
        import json
        self.watched("one", "two")
        self.gate("watch")
        status = json.loads((self.state / "status.json").read_text())
        self.assertEqual(sorted(status["repos"]), ["one", "two"])
        self.assertTrue(status["ok"])
        self.assertFalse(status["alert_open"])

    def test_a_second_run_at_the_same_moment_scans_nothing_and_exits_2(self):
        import fcntl
        self.watched("one")
        self.gate("watch")
        with open(self.state / ".lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            rc, out = self.gate("watch")
            self.assertEqual(rc, 2)
            self.assertIn("another run holds the state folder: nothing scanned", out)
            self.assertEqual(self.gate("ack")[0], 2)
        self.assertIn("one: ok", self.gate("watch")[1])

    def test_named_repo_and_state_flag(self):
        _, remote = self.scratch("one")
        (self.cfg / "repos.txt").write_text("# watched\nsite %s\n" % remote)
        other = self.tmp / "elsewhere"
        rc, out = self.gate("watch", "--state", str(other))
        self.assertEqual(rc, 0)
        self.assertIn("site: ok", out)
        self.assertTrue((other / "clones" / "site").is_dir())
        self.assertFalse(self.state.exists())


class Reach(Case):
    """What decides the content a run looks at: the folder it is started in, the refs of a push, the state
    of a watch. Each case is scanned, or the run ends with exit code 2. It never ends as a clean scan."""

    def tip(self, repo, rev="HEAD"):
        return self.git(repo, "rev-parse", rev).stdout.strip()

    def push(self, work, local, there="0" * 40, ref="refs/heads/main", *more, cwd=None):
        return self.gate("scan", "--push", "origin", *more, cwd=cwd or work,
                         stdin="%s %s %s %s\n" % (ref, local, ref, there))

    def hooks(self, work):
        """The two example hooks as they are, with a leak-gate command on the PATH."""
        bin_ = self.tmp / "bin"
        bin_.mkdir(exist_ok=True)
        (bin_ / "leak-gate").write_text('#!/bin/sh\nexec "%s" -m leak_gate "$@"\n' % sys.executable)
        (bin_ / "leak-gate").chmod(0o755)
        self.env["PATH"] = "%s%s%s" % (bin_, os.pathsep, os.environ["PATH"])
        to = work / ".git" / "hooks"
        to.mkdir(exist_ok=True)
        for name in ("pre-commit", "pre-push"):
            shutil.copy(ROOT / "examples" / "hooks" / name, to / name)
            (to / name).chmod(0o755)

    def bare(self, name):
        remote = self.tmp / (name + ".git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], env=self.env, check=True)
        return remote

    def inside(self, *args, stdin=""):
        """One run in this process, so a test can change what git answers."""
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch("sys.stdin", io.StringIO(stdin)), \
                contextlib.redirect_stdout(out):
            rc = cli.main(list(args))
        self.seen += out.getvalue()
        return rc, out.getvalue()

    @staticmethod
    def blind(command):
        """git answers nothing to one command."""
        real = scan.git

        def git(repo, *args, **kw):
            return "" if args[0] == command else real(repo, *args, **kw)
        return mock.patch.object(scan, "git", git)

    # --- a push

    def test_pre_push_hook_scans_after_the_remote_moves(self):
        work, _ = self.scratch("one")
        self.commit(work, "a.txt", "ask %s\n" % WORD, "add a")        # the old place holds it
        self.hooks(work)
        new = self.bare("moved")
        self.git(work, "remote", "set-url", "origin", str(new))
        r = self.git(work, "push", "origin", "main", ok=False)
        self.seen += r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("2 commit(s) to push, 2 term(s), 1 hit(s)", r.stdout + r.stderr)
        self.assertEqual(self.git(new, "for-each-ref").stdout, "")

    def test_push_does_not_trust_the_remote_tracking_refs(self):
        work, _ = self.scratch("one")
        old = self.tip(work)
        new = self.commit(work, "a.txt", "ask %s\n" % WORD, "add a", push=False)
        self.git(work, "update-ref", "refs/remotes/origin/main", new)   # the clone says the remote has it
        rc, out = self.push(work, new, old)
        self.assertEqual(rc, 1, out)
        self.assertIn("1 commit(s) to push, 2 term(s), 1 hit(s)", out)
        rc, out = self.push(work, new, ref="refs/heads/topic")
        self.assertEqual(rc, 1, out)
        self.assertIn("1 commit(s) to push, 2 term(s), 1 hit(s)", out)

    def test_push_of_a_new_ref_scans_every_commit_when_the_remote_cannot_be_asked(self):
        work, _ = self.scratch("one")
        new = self.commit(work, "a.txt", "ask %s\n" % WORD, "add a")
        self.git(work, "remote", "set-url", "origin", str(self.tmp / "nowhere.git"))
        rc, out = self.push(work, new)
        self.assertEqual(rc, 1, out)
        self.assertIn("the remote cannot be asked", out)
        self.assertIn("2 commit(s) to push, 2 term(s), 1 hit(s)", out)

    def test_push_asks_the_place_the_push_goes_to(self):
        work, _ = self.scratch("one")
        new = self.commit(work, "a.txt", "ask %s\n" % WORD, "add a")
        there = self.bare("moved")
        self.git(work, "config", "remote.origin.pushurl", str(there))  # fetch from one place, push to another
        rc, out = self.push(work, new)
        self.assertEqual(rc, 1, out)
        self.assertIn("2 commit(s) to push", out)
        self.git(work, "config", "--unset", "remote.origin.pushurl")
        rc, out = self.push(work, new, "0" * 40, "refs/heads/main", str(there))   # the URL git gives the hook
        self.assertEqual(rc, 1, out)
        self.assertIn("2 commit(s) to push", out)
        self.assertEqual(self.push(work, new)[0], 0)                   # the remote that holds the commit

    def places(self, work, *names):
        """A bare repo `p.git` in a folder of each name, so a rule of git can turn one into the other.
        origin is the first one."""
        made = []
        for name in names:
            (self.tmp / name).mkdir()
            made.append(self.tmp / name / "p.git")
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(made[-1])], env=self.env, check=True)
        self.git(work, "remote", "set-url", "origin", str(made[0]))
        self.git(work, "push", "-q", "origin", "main")
        return made

    def kept_out(self, work, place, old, hook=True):
        """The push through the example hook stops with the hit, and the place it goes to keeps its commit.
        So do the hook's line by hand and the older hook line, which gives the name alone."""
        new = self.tip(work)
        if hook:
            self.hooks(work)
            r = self.git(work, "push", "origin", "main", ok=False)
            self.seen += r.stdout + r.stderr
            self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("1 commit(s) to push, 2 term(s), 1 hit(s)", r.stdout + r.stderr)
            self.assertEqual(self.tip(place, "main"), old)
        for more in ((), (str(place),)):
            rc, out = self.push(work, new, old, "refs/heads/main", *more)
            self.assertEqual(rc, 1, out)
            self.assertIn("the remote cannot be asked", out)
            self.assertIn("1 commit(s) to push, 2 term(s), 1 hit(s)", out)
            rc, out = self.push(work, new, "0" * 40, "refs/heads/topic", *more)   # a new ref: nothing is known there
            self.assertEqual(rc, 1, out)
            self.assertIn("2 commit(s) to push, 2 term(s), 1 hit(s)", out)

    def test_push_scans_when_git_fetches_from_a_mirror(self):
        work, _ = self.scratch("one")
        old = self.tip(work)
        real, mirror = self.places(work, "real", "mirror")
        self.commit(work, "a.txt", "ask %s\n" % WORD, "add a", push=False)
        self.git(work, "push", "-q", str(mirror), "main")              # the mirror holds it, the real place does not
        self.setting("url.%s/.insteadOf" % mirror.parent, "%s/" % real.parent)
        self.setting("url.%s/.pushInsteadOf" % real.parent, "%s/" % real.parent)
        self.kept_out(work, real, old)

    def test_push_scans_when_two_linesof_git_follow_each_other(self):
        work, _ = self.scratch("one")
        old = self.tip(work)
        first, real, mirror = self.places(work, "first", "real", "mirror")
        self.git(work, "push", "-q", str(real), "main")
        self.commit(work, "a.txt", "ask %s\n" % WORD, "add a", push=False)
        self.git(work, "push", "-q", str(mirror), "main")
        self.setting("url.%s/.insteadOf" % real.parent, "%s/" % first.parent)     # origin: first becomes real
        self.setting("url.%s/.insteadOf" % mirror.parent, "%s/" % real.parent)    # a second look: real becomes mirror
        self.kept_out(work, real, old)

    def test_push_scans_when_the_rule_is_in_the_config_of_the_repo(self):
        work, _ = self.scratch("one")
        old = self.tip(work)
        real, mirror = self.places(work, "real", "mirror")
        self.commit(work, "a.txt", "ask %s\n" % WORD, "add a", push=False)
        self.git(work, "push", "-q", str(mirror), "main")
        lines = ("url.%s/.insteadOf" % mirror.parent, "%s/" % real.parent,
                  "url.%s/.pushInsteadOf" % real.parent, "%s/" % real.parent)
        for i in (0, 2):
            self.git(work, "config", lines[i], lines[i + 1])
        self.kept_out(work, real, old)
        for i in (0, 2):                                               # the same rules in a file the config includes
            self.git(work, "config", "--unset", lines[i])
            self.git(work, "config", "--file", str(self.tmp / "more"), lines[i], lines[i + 1])
        self.git(work, "config", "include.path", str(self.tmp / "more"))
        self.kept_out(work, real, old, hook=False)

    def test_push_to_a_url_that_git_turns_into_another_for_a_push(self):
        work, _ = self.scratch("one")
        old = self.tip(work)
        real, mirror = self.places(work, "real", "mirror")
        new = self.commit(work, "a.txt", "ask %s\n" % WORD, "add a", push=False)
        self.git(work, "push", "-q", str(mirror), "main")
        self.setting("url.%s/.pushInsteadOf" % real.parent, "%s/" % mirror.parent)   # `git push <mirror>` goes to real
        self.hooks(work)
        (work / ".git" / "hooks" / "pre-push").write_text('#!/bin/sh\nexec leak-gate scan --push "$1"\n')   # the older line
        r = self.git(work, "push", str(mirror), "main", ok=False)
        self.seen += r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("the remote cannot be asked", r.stdout + r.stderr)
        self.assertIn("1 commit(s) to push, 2 term(s), 1 hit(s)", r.stdout + r.stderr)
        self.assertEqual(self.tip(real, "main"), old)
        rc, out = self.gate("scan", "--push", str(mirror), cwd=work,
                            stdin="refs/heads/topic %s refs/heads/topic %s\n" % (new, "0" * 40))
        self.assertEqual(rc, 1, out)
        self.assertIn("2 commit(s) to push, 2 term(s), 1 hit(s)", out)

    def test_push_asks_the_remote_under_a_rule_that_leaves_its_url_alone(self):
        work, _ = self.scratch("one")
        real, = self.places(work, "real")
        new = self.commit(work, "a.txt", "fine\n", "add a")            # the real place holds it
        self.setting("url.%s/.insteadOf" % real.parent, "%s/" % (self.tmp / "short"))
        self.git(work, "remote", "set-url", "origin", str(self.tmp / "short" / "p.git"))
        for more in ((), (str(real),)):                                # git turns short into real once, and no further
            rc, out = self.push(work, new, "0" * 40, "refs/heads/topic", *more)
            self.assertEqual(rc, 0, out)
            self.assertNotIn("cannot be asked", out)
            self.assertIn("0 commit(s) to push", out)

    def test_push_over_a_commit_this_clone_lacks_scans_the_new_commits(self):
        work, remote = self.scratch("one")
        other = self.tmp / "other"
        subprocess.run(["git", "clone", "-q", str(remote), str(other)], env=self.env, check=True)
        theirs = self.commit(other, "b.txt", "fine\n", "their work")
        new = self.commit(work, "a.txt", "ask %s\n" % WORD, "add a", push=False)
        rc, out = self.push(work, new, theirs)                         # a forced push: theirs is not fetched
        self.assertEqual(rc, 1, out)                                   # so no commit is known to be there
        self.assertIn("2 commit(s) to push, 2 term(s), 1 hit(s)", out)
        self.git(other, "push", "-q", "origin", "HEAD~1:refs/heads/kept")
        rc, out = self.push(work, new, theirs)                         # the remote names a commit this clone holds
        self.assertEqual(rc, 1, out)
        self.assertIn("1 commit(s) to push, 2 term(s), 1 hit(s)", out)

    def test_push_of_a_rewritten_branch_scans_the_new_commits(self):
        work, _ = self.scratch("one")
        old = self.commit(work, "a.txt", "fine\n", "add a")
        (work / "a.txt").write_text("ask %s\n" % WORD)
        self.git(work, "commit", "-q", "-a", "--amend", "-m", "add a")
        rc, out = self.push(work, self.tip(work), old)
        self.assertEqual(rc, 1, out)
        self.assertIn("1 commit(s) to push, 2 term(s), 1 hit(s)", out)

    def test_push_of_a_merge_scans_the_commits_of_the_merged_branch(self):
        work, _ = self.scratch("one")
        old = self.tip(work)
        self.git(work, "checkout", "-q", "-b", "side")
        side = self.commit(work, "s.txt", "ask %s\n" % WORD, "side work", push=False)
        self.git(work, "checkout", "-q", "main")
        self.commit(work, "m.txt", "fine\n", "main work", push=False)
        self.git(work, "merge", "-q", "--no-ff", "-m", "merge side", "side")
        rc, out = self.push(work, self.tip(work), old)
        self.assertEqual(rc, 1, out)
        self.assertIn("commit %s s.txt:1:" % side[:12], out)
        self.assertIn("3 commit(s) to push", out)

    def test_push_of_a_tag_scans_the_commits_it_reaches(self):
        work, _ = self.scratch("one")
        self.commit(work, "a.txt", "ask %s\n" % WORD, "add a", push=False)
        self.git(work, "tag", "light")
        self.git(work, "tag", "-a", "-m", "a release", "noted")
        for tag in ("light", "noted"):
            with self.subTest(tag=tag):
                rc, out = self.push(work, self.tip(work, tag), ref="refs/tags/" + tag)
                self.assertEqual(rc, 1, out)
                self.assertIn("1 commit(s) to push, 2 term(s), 1 hit(s)", out)

    def test_push_of_a_ref_that_is_no_commit_exits_2(self):
        work, _ = self.scratch("one")
        (work / "a.txt").write_text("ask %s\n" % WORD)
        blob = self.git(work, "hash-object", "-w", "a.txt").stdout.strip()
        self.git(work, "tag", "file", blob)
        rc, out = self.push(work, blob, ref="refs/tags/file")
        self.assertEqual(rc, 2, out)
        self.assertIn("does not point at a commit", out)

    def test_push_that_deletes_a_ref_or_sends_none_says_so(self):
        work, _ = self.scratch("one")
        for lines in ("(delete) %s refs/heads/main %s\n" % ("0" * 40, self.tip(work)), ""):
            with self.subTest(lines=lines):
                rc, out = self.gate("scan", "--push", "origin", cwd=work, stdin=lines)
                self.assertEqual(rc, 0, out)
                self.assertIn("no ref is sent", out)
                self.assertIn("0 commit(s) to push", out)

    def test_push_line_that_cannot_be_read_exits_2(self):
        work, _ = self.scratch("one")
        new = self.commit(work, "a.txt", "ask %s\n" % WORD, "add a", push=False)
        for lines in ("refs/heads/main %s refs/heads/main\n" % new, "what is this\n",
                      "refs/heads/main main refs/heads/main %s\n" % ("0" * 40),
                      "refs/heads/main %s refs/heads/main %s extra\n" % (new, "0" * 40)):
            with self.subTest(lines=lines):
                rc, out = self.gate("scan", "--push", "origin", cwd=work, stdin=lines)
                self.assertEqual(rc, 2, out)
                self.assertIn("a line of the push cannot be read", out)

    def test_push_from_a_detached_head(self):
        work, _ = self.scratch("one")
        self.git(work, "checkout", "-q", "--detach")
        new = self.commit(work, "a.txt", "ask %s\n" % WORD, "add a", push=False)
        rc, out = self.gate("scan", "--push", "origin", cwd=work,
                            stdin="HEAD %s refs/heads/topic %s\n" % (new, "0" * 40))
        self.assertEqual(rc, 1, out)
        self.assertIn("1 commit(s) to push, 2 term(s), 1 hit(s)", out)

    def test_push_from_a_shallow_clone_scans_what_the_clone_holds(self):
        work, remote = self.scratch("one")
        self.commit(work, "a.txt", "ask %s\n" % WORD, "add a")
        self.commit(work, "b.txt", "fine\n", "add b")
        shallow = self.tmp / "shallow"
        subprocess.run(["git", "clone", "-q", "--depth", "1", "file://%s" % remote, str(shallow)],
                       env=self.env, check=True)
        self.git(shallow, "remote", "set-url", "origin", str(self.bare("moved")))
        rc, out = self.push(shallow, self.tip(shallow))
        self.assertEqual(rc, 1, out)                # the one commit it holds is read as a first commit
        self.assertIn("a.txt:1: a term on the list", out)
        self.assertIn("1 commit(s) to push, 2 term(s), 1 hit(s)", out)

    def test_push_from_a_bare_repo(self):
        work, remote = self.scratch("one")
        new = self.commit(work, "a.txt", "ask %s\n" % WORD, "add a")
        rc, out = self.gate("scan", "--push", cwd=remote, stdin="refs/heads/main %s refs/heads/main %s\n" % (new, "0" * 40))
        self.assertEqual(rc, 1, out)
        self.assertIn("2 commit(s) to push, 2 term(s), 1 hit(s)", out)

    def test_push_that_scans_no_commit_where_one_is_sent_exits_2(self):
        work, _ = self.scratch("one")
        old = self.tip(work)
        new = self.commit(work, "a.txt", "ask %s\n" % WORD, "add a", push=False)
        line = "refs/heads/main %s refs/heads/main %s\n" % (new, old)
        with self.blind("rev-list"):
            rc, out = self.inside("scan", "--push", "origin", "--repo", str(work), stdin=line)
        self.assertEqual(rc, 2, out)
        self.assertIn("a commit to scan was not scanned", out)
        rc, out = self.inside("scan", "--push", "origin", "--repo", str(work), stdin=line)
        self.assertEqual(rc, 1, out)
        self.assertIn("1 commit(s) to push", out)

    # --- the index

    def test_all_from_a_subfolder_scans_the_whole_index(self):
        work, _ = self.scratch("one")
        self.commit(work, "sub/README.md", "ask %s\n" % WORD, "add sub", push=False)
        self.commit(work, "top.txt", "host %s\n" % HOST, "add top", push=False)
        self.commit(work, "sub/only.txt", "fine\n", "add only", push=False)
        for args, cwd in ((["--all"], work / "sub"), (["--all", "--repo", "sub"], work),
                          (["--all", "--repo", str(work / "sub")], self.tmp), (["--all"], work)):
            with self.subTest(args=args, cwd=cwd):
                rc, out = self.gate("scan", *args, cwd=cwd)
                self.assertEqual(rc, 1, out)
                self.assertIn("leak-gate: sub/README.md:1: a term on the list\n", out)
                self.assertIn("leak-gate: top.txt:1: a term on the list\n", out)
                self.assertIn("4 indexed file(s), 2 term(s), 2 hit(s)", out)

    def test_staged_with_repo_set_to_a_subfolder(self):
        work, _ = self.scratch("one")
        (work / "sub").mkdir()
        (work / "top.txt").write_text("ask %s\n" % WORD)
        self.git(work, "add", "top.txt")
        for args, cwd in ((["--repo", "sub"], work), (["--repo", str(work / "sub")], self.tmp), ([], work / "sub")):
            with self.subTest(args=args):
                rc, out = self.gate("scan", "--staged", *args, cwd=cwd)
                self.assertEqual(rc, 1, out)
                self.assertIn("leak-gate: top.txt:1: a term on the list\n", out)
                self.assertIn("1 staged file(s), 2 term(s), 1 hit(s)", out)

    def test_pre_commit_hook_scans_what_commit_stages_itself(self):
        work, _ = self.scratch("one")
        self.commit(work, "sub/b.txt", "fine\n", "add b", push=False)
        self.hooks(work)
        before = self.tip(work)
        (work / "README.md").write_text("ask %s\n" % WORD)
        for args, cwd in ((["-a"], work), (["README.md"], work), (["-a"], work / "sub"), (["../README.md"], work / "sub")):
            with self.subTest(args=args, cwd=cwd):
                r = self.git(cwd, "commit", "-q", "-m", "change it", *args, ok=False)
                self.seen += r.stdout + r.stderr
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("README.md:1: a term on the list", r.stdout + r.stderr)
                self.assertEqual(self.tip(work), before)

    def test_staged_scans_a_renamed_file(self):
        work, _ = self.scratch("one")
        self.commit(work, "old.txt", "one\ntwo\nask %s\n" % WORD, "add a file", push=False)
        self.git(work, "mv", "old.txt", "new.txt")
        rc, out = self.gate("scan", "--staged", cwd=work)
        self.assertEqual(rc, 1, out)
        self.assertIn("leak-gate: new.txt:3: a term on the list\n", out)
        self.assertIn("1 staged file(s), 2 term(s), 1 hit(s)", out)

    def test_a_file_that_is_not_scanned_is_counted_as_such(self):
        work, _ = self.scratch("one")
        with open(work / "a.bin", "w") as fh:
            fh.write("ask %s\n\0\n" % WORD)
        self.git(work, "add", "a.bin")
        self.git(work, "update-index", "--add", "--cacheinfo", "160000,%s,sub" % self.tip(work))
        rc, out = self.gate("scan", "--staged", cwd=work)
        self.assertEqual(rc, 0, out)
        self.assertIn("0 staged file(s), 2 term(s), 0 hit(s); not scanned: 1 binary file(s), 1 submodule(s)", out)
        rc, out = self.gate("scan", "--all", cwd=work)
        self.assertEqual(rc, 0, out)
        self.assertIn("1 indexed file(s), 2 term(s), 0 hit(s); not scanned: 1 binary file(s), 1 submodule(s)", out)

    def test_an_index_with_a_conflict_exits_2(self):
        work, _ = self.scratch("one")
        self.git(work, "checkout", "-q", "-b", "side")
        self.commit(work, "README.md", "ask %s\n" % WORD, "side", push=False)
        self.git(work, "checkout", "-q", "main")
        self.commit(work, "README.md", "another line\n", "main", push=False)
        self.git(work, "merge", "-q", "side", ok=False)
        for mode in ("--staged", "--all"):
            with self.subTest(mode=mode):
                rc, out = self.gate("scan", mode, cwd=work)
                self.assertEqual(rc, 2, out)
                self.assertIn("conflict", out)

    def test_staged_and_all_in_a_bare_repo_exit_2(self):
        _, remote = self.scratch("one")
        for mode in ("--staged", "--all"):
            with self.subTest(mode=mode):
                rc, out = self.gate("scan", mode, "--repo", str(remote))
                self.assertEqual(rc, 2, out)
                self.assertIn("no work tree", out)
                rc, out = self.gate("scan", mode, cwd=self.tmp / "one" / ".git")
                self.assertEqual(rc, 2, out)

    def test_a_linked_work_tree_is_scanned_from_any_folder(self):
        work, _ = self.scratch("one")
        tree = self.tmp / "tree"
        self.git(work, "worktree", "add", "-q", "-b", "topic", str(tree))
        (tree / "sub").mkdir()
        (tree / "top.txt").write_text("ask %s\n" % WORD)
        self.git(tree, "add", "top.txt")
        rc, out = self.gate("scan", "--staged", cwd=tree / "sub")
        self.assertEqual(rc, 1, out)
        self.assertIn("1 staged file(s), 2 term(s), 1 hit(s)", out)
        rc, out = self.gate("scan", "--all", "--repo", str(tree / "sub"))
        self.assertEqual(rc, 1, out)
        self.assertIn("2 indexed file(s), 2 term(s), 1 hit(s)", out)
        self.git(tree, "commit", "-q", "-m", "topic work")
        rc, out = self.push(tree, self.tip(tree), ref="refs/heads/topic", cwd=tree / "sub")
        self.assertEqual(rc, 1, out)
        self.assertIn("1 commit(s) to push, 2 term(s), 1 hit(s)", out)

    def test_a_submodule_is_scanned_from_inside_and_counted_from_outside(self):
        lib, lib_remote = self.scratch("lib")
        self.commit(lib, "deep/lib.txt", "ask %s\n" % WORD, "add lib")
        work, _ = self.scratch("one")
        self.git(work, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib_remote), "sub")
        rc, out = self.gate("scan", "--all", cwd=work / "sub" / "deep")
        self.assertEqual(rc, 1, out)
        self.assertIn("leak-gate: deep/lib.txt:1: a term on the list\n", out)
        self.assertIn("2 indexed file(s), 2 term(s), 1 hit(s)", out)
        rc, out = self.gate("scan", "--all", cwd=work)
        self.assertEqual(rc, 0, out)
        self.assertIn("2 indexed file(s), 2 term(s), 0 hit(s); not scanned: 1 submodule(s)", out)

    def test_a_staged_file_the_index_list_lacks_exits_2(self):
        work, _ = self.scratch("one")
        (work / "a.txt").write_text("ask %s\n" % WORD)
        self.git(work, "add", "a.txt")
        for mode in ("--staged", "--all"):
            with self.subTest(mode=mode):
                with self.blind("ls-files"):
                    rc, out = self.inside("scan", mode, "--repo", str(work))
                self.assertEqual(rc, 2, out)
                self.assertIn("a staged file is missing from the index", out)
        rc, out = self.inside("scan", "--staged", "--repo", str(work))
        self.assertEqual(rc, 1, out)
        self.assertIn("1 staged file(s)", out)

    # --- watch

    def test_watch_follows_the_url_in_the_repos_file(self):
        self.watched("site")
        self.assertEqual(self.gate("watch")[0], 0)
        moved, there = self.scratch("moved")
        self.commit(moved, "a.txt", "ask %s\n" % WORD, "add a")
        (self.cfg / "repos.txt").write_text("site %s\n" % there)
        rc, out = self.gate("watch")
        self.assertEqual(rc, 1, out)
        self.assertTrue([a for a in self.alerts() if "site: listed term at a.txt:1 in commit" in a], self.alerts())

    def test_watch_prints_how_much_it_scanned(self):
        (one, _), = self.watched("one")
        self.commit(one, "b.txt", "fine\n", "add b")
        self.assertIn("one: ok, 2 file(s), 2 commit(s), 0 hit(s), main", self.gate("watch")[1])
        self.assertIn("one: ok, 0 commit(s), 0 hit(s), main", self.gate("watch")[1])
        self.commit(one, "c.txt", "fine\n", "add c")
        self.assertIn("one: ok, 1 commit(s), 0 hit(s), main", self.gate("watch")[1])

    def test_watch_scans_again_when_the_recorded_tips_are_unknown(self):
        (one, _), = self.watched("one")
        self.commit(one, "a.txt", "ask %s\n" % WORD, "add a")
        self.assertEqual(self.gate("watch")[0], 1)
        self.assertEqual(self.gate("ack")[0], 0)
        (self.state / "one.tips").write_text("%s\nwhat is this\n" % ("1" * 40))
        rc, out = self.gate("watch")
        self.assertEqual(rc, 1, out)
        self.assertIn("one: ok, 2 commit(s), 1 hit(s)", out)

    def test_watch_first_run_reads_a_tree_with_a_submodule(self):
        (one, _), = self.watched("one")
        self.git(one, "update-index", "--add", "--cacheinfo", "160000,%s,sub" % self.tip(one))
        self.commit(one, "a.txt", "ask %s\n" % WORD, "add a")
        rc, out = self.gate("watch")
        self.assertEqual(rc, 1, out)
        self.assertIn("one: ok, 2 file(s), 2 commit(s), 2 hit(s)", out)
        self.assertIn("; not scanned: 1 submodule(s)\n", out)

    def test_watch_that_scans_no_commit_where_one_is_new_exits_2(self):
        (one, _), = self.watched("one")
        self.assertEqual(self.gate("watch")[0], 0)
        self.commit(one, "a.txt", "ask %s\n" % WORD, "add a")
        said = []
        with mock.patch.dict(os.environ, self.env, clear=True), self.blind("rev-list"):
            rc = watch.run(self.cfg / "terms.txt", None, self.cfg / "repos.txt", self.state, say=said.append)
        self.seen += "\n".join(said)
        self.assertEqual(rc, 2, said)
        self.assertIn("one: scan failed; tips not advanced, will retry", self.alerts()[-1])
        self.assertEqual(self.gate("watch")[0], 1)                     # the next run scans the commit

    def test_watch_since_that_is_no_date_exits_2(self):
        import json
        (one, _), = self.watched("one")
        old = self.commit(one, "a.txt", "ask %s\n" % WORD, "add a")
        self.commit(one, "a.txt", "gone\n", "clean a")
        for since in ("not-a-date", "garbage", "32/13/2026", "2026-13-32", "20260101", "yesterday", "0000-01-01", ""):
            with self.subTest(since=since):
                rc, out = self.gate("watch", "--since", since)
                self.assertEqual(rc, 2, out)
                self.assertIn("--since takes a date as YYYY-MM-DD", out)
                self.assertFalse((self.state / "one.tips").exists())
                self.assertFalse(json.loads((self.state / "status.json").read_text())["ok"])
        rc, out = self.gate("watch", "--since", "2000-01-01")
        self.assertEqual(rc, 1, out)
        self.assertIn("one: ok, 2 file(s), 3 commit(s), 1 hit(s)", out)
        self.assertIn("a.txt:1 in commit %s" % old[:12], self.alerts()[-1])

    def test_watch_since_counts_from_the_start_of_that_day(self):
        self.env["GIT_COMMITTER_DATE"] = "2021-05-31T23:59:59"
        (one, _), = self.watched("one")
        self.commit(one, "a.txt", "host %s\n" % HOST, "add a")
        self.commit(one, "a.txt", "gone\n", "clean a")
        self.env["GIT_COMMITTER_DATE"] = "2021-06-01T00:00:01"
        new = self.commit(one, "b.txt", "ask %s\n" % WORD, "add b")
        self.commit(one, "b.txt", "gone\n", "clean b")
        rc, out = self.gate("watch", "--since", "2021-06-01")
        self.assertEqual(rc, 1, out)
        self.assertIn("one: ok, 3 file(s), 2 commit(s), 1 hit(s)", out)
        self.assertEqual(len(self.alerts()), 1)
        self.assertIn("b.txt:1 in commit %s" % new[:12], self.alerts()[0])

    def test_watch_counts_a_file_of_the_tree_it_did_not_scan(self):
        (one, _), = self.watched("one")
        self.commit(one, "a.bin", "ask %s\n\0\n" % WORD, "add a")
        rc, out = self.gate("watch")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"one: ok, 1 file\(s\), 2 commit\(s\), 0 hit\(s\), main \w+; not scanned: 1 binary file\(s\)\n")

    def test_watch_takes_relative_paths_from_the_folder_it_runs_in(self):
        one, _ = self.scratch("one")
        (self.tmp / "repos.txt").write_text("site one.git\n")
        for _ in range(2):
            rc, out = self.gate("watch", "--repos", "repos.txt", "--state", "st", cwd=self.tmp)
            self.assertEqual(rc, 0, out)
            self.assertIn("site: ok", out)
        self.assertTrue((self.tmp / "st" / "clones" / "site").is_dir())
        self.commit(one, "a.txt", "ask %s\n" % WORD, "add a")
        self.assertEqual(self.gate("watch", "--repos", "repos.txt", "--state", "st", cwd=self.tmp)[0], 1)
        self.assertIn("site: listed term at a.txt:1", (self.tmp / "st" / "ALERT").read_text())

    def test_watch_reads_a_repos_file_with_a_byte_order_mark(self):
        _, remote = self.scratch("one")
        (self.cfg / "repos.txt").write_text("\ufeff%s\n" % remote, encoding="utf-8")
        rc, out = self.gate("watch")
        self.assertEqual(rc, 0, out)
        self.assertIn("one: ok, 1 file(s), 1 commit(s)", out)

    # --- the lists

    def staged(self):
        work, _ = self.scratch("one")
        (work / "a.txt").write_text("ask %s\n" % WORD)
        self.git(work, "add", "a.txt")
        return work

    def test_a_list_with_a_byte_order_mark_keeps_its_first_term(self):
        work = self.staged()
        for n, text in enumerate(("\ufeff%s\nother\n" % WORD, "\ufeff%s\n" % WORD, "\ufeff# a comment\n%s\n" % WORD)):
            with self.subTest(n=n):
                (self.cfg / "terms.txt").write_text(text, encoding="utf-8")
                rc, out = self.gate("scan", "--staged", cwd=work)
                self.assertEqual(rc, 1, out)
                self.assertIn("a.txt:1: a term on the list", out)
        self.assertIn("1 staged file(s), 1 term(s), 1 hit(s)", out)      # the marked comment is no term

    def test_an_allow_file_with_a_byte_order_mark_keeps_its_first_rule(self):
        work = self.staged()
        (self.cfg / "allow.txt").write_text("\ufeffstrip=ask \\w+\tpath=^a\\.txt$\n", encoding="utf-8")
        rc, out = self.gate("scan", "--staged", cwd=work)
        self.assertEqual(rc, 0, out)

    def test_a_list_in_another_encoding_exits_2(self):
        work = self.staged()
        for name in ("terms.txt", "allow.txt"):
            for encoding in ("utf-16", "utf-16-le", "utf-16-be", "utf-32-le"):
                with self.subTest(name=name, encoding=encoding):
                    (self.cfg / name).write_bytes(TERMS.encode(encoding))
                    rc, out = self.gate("scan", "--staged", cwd=work)
                    self.assertEqual(rc, 2, out)
                    self.assertIn("leak-gate: cannot read the %s" % ("term list" if name == "terms.txt" else "allow file"), out)
            (self.cfg / name).write_text(TERMS)
        (self.cfg / "allow.txt").unlink()
        self.assertEqual(self.gate("scan", "--staged", cwd=work)[0], 1)

    def test_a_term_with_a_character_that_does_not_show_exits_2(self):
        work = self.staged()
        for mark in ("\u200b", "\u200e", "\u00ad", "\u2060", "\ufeff", "\x08"):
            with self.subTest(mark=ascii(mark)):
                (self.cfg / "terms.txt").write_text("fine\n%s%s%s\n" % (WORD[:4], mark, WORD[4:]), encoding="utf-8")
                rc, out = self.gate("scan", "--staged", cwd=work)
                self.assertEqual(rc, 2, out)
                self.assertIn("line 2 of the term list holds a character that does not show (U+%04X)" % ord(mark), out)
        # U+200C and U+200D join letters in some scripts: such a term stays, and matches the same text
        joined = "\u0645\u06cc\u200c\u062e"
        (self.cfg / "terms.txt").write_text("%s\n" % joined, encoding="utf-8")
        (work / "a.txt").write_text("see %s here\n" % joined, encoding="utf-8")
        self.git(work, "add", "a.txt")
        rc, out = self.gate("scan", "--staged", cwd=work)
        self.assertEqual(rc, 1, out)

    def test_an_allow_rule_that_matches_no_text_removes_nothing(self):
        work = self.staged()
        for rule in ("x*", "(?=n)", "|", "strip=q?\tpath=a"):
            with self.subTest(rule=rule):
                (self.cfg / "allow.txt").write_text(rule + "\n")
                rc, out = self.gate("scan", "--staged", cwd=work)
                self.assertEqual(rc, 1, out)
                self.assertIn("a.txt:1: a term on the list", out)

    # --- git's environment

    def under(self, **env):
        """The next runs get these names in their environment, as a hook of git or a script would set them."""
        return mock.patch.dict(self.env, env)

    def two(self):
        """A clean repo, and another one with a listed word staged."""
        mine, _ = self.scratch("mine")
        other, _ = self.scratch("other")
        (other / "z.txt").write_text("ask %s\n" % WORD)
        self.git(other, "add", "z.txt")
        return mine, other

    def hook(self, work, line):
        """A pre-commit hook of one line, with a leak-gate command on the PATH."""
        self.hooks(work)
        (work / ".git" / "hooks" / "pre-push").unlink()
        (work / ".git" / "hooks" / "pre-commit").write_text("#!/bin/sh\n%s\n" % line)

    def stopped(self, cwd, *args, repo=None):
        """A commit that the hook must stop. Returns what git and the hook printed."""
        before = self.tip(repo or cwd)
        r = self.git(cwd, *args, ok=False)
        self.seen += r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.tip(repo or cwd), before)
        return r.stdout + r.stderr

    def test_repo_flag_is_not_overruled_by_the_environment_of_git(self):
        mine, other = self.two()
        cases = {"GIT_DIR": mine / ".git", "GIT_WORK_TREE": mine, "GIT_INDEX_FILE": mine / ".git" / "index",
                 "GIT_OBJECT_DIRECTORY": mine / ".git" / "objects", "GIT_COMMON_DIR": mine / ".git"}
        for mode in ("--all", "--staged"):
            rc, out = self.gate("scan", mode, "--repo", str(other), cwd=self.tmp)
            self.assertEqual(rc, 1, out)
            for name, value in cases.items():
                with self.subTest(mode=mode, name=name), self.under(**{name: str(value)}):
                    rc, out = self.gate("scan", mode, "--repo", str(other), cwd=self.tmp)
                    self.assertEqual(rc, 2, out)
                    self.assertNotIn(" hit(s)", out)
                    self.assertIn("nothing scanned", out)
                    self.assertIn(name, out)
        self.git(other, "commit", "-q", "-m", "add z")
        sent = self.tip(other)
        with self.under(GIT_DIR=str(mine / ".git")):
            rc, out = self.push(self.tmp, sent, "0" * 40, "refs/heads/main", "--repo", str(other))
        self.assertEqual(rc, 2, out)
        self.assertNotIn(" hit(s)", out)

    def test_repo_flag_that_names_no_repo_exits_2_under_the_environment_of_git(self):
        mine, other = self.two()
        (self.tmp / "empty").mkdir()
        for mode in ("--all", "--staged"):
            with self.subTest(mode=mode), self.under(GIT_DIR=str(other / ".git")):
                rc, out = self.gate("scan", mode, "--repo", str(self.tmp / "empty"), cwd=self.tmp)
                self.assertEqual(rc, 2, out)
                self.assertNotIn(" hit(s)", out)
                self.assertIn("--repo names no repo", out)

    def test_a_run_in_one_repo_under_an_environment_that_names_another_exits_2(self):
        mine, other = self.two()
        for name, value in (("GIT_DIR", mine / ".git"), ("GIT_INDEX_FILE", mine / ".git" / "index"),
                            ("GIT_WORK_TREE", mine)):
            for mode in ("--all", "--staged"):
                with self.subTest(name=name, mode=mode), self.under(**{name: str(value)}):
                    rc, out = self.gate("scan", mode, cwd=other)
                    self.assertEqual(rc, 2, out)
                    self.assertNotIn(" hit(s)", out)
                    self.assertIn(name, out)

    def test_a_hook_that_names_another_repo_never_passes_on_the_wrong_one(self):
        """git gives a hook GIT_INDEX_FILE, and in a linked work tree GIT_DIR: both name the repo of the commit."""
        mine, other = self.two()
        tree = self.tmp / "tree"
        self.git(mine, "worktree", "add", "-q", "-b", "topic", str(tree))
        self.hook(mine, 'leak-gate scan --all --repo "%s"' % other)
        (mine / "README.md").write_text("changed, and clean\n")
        (tree / "README.md").write_text("changed, and clean\n")
        for cwd, args in ((tree, ["-a"]), (mine, ["-a"]), (mine, ["README.md"])):
            with self.subTest(cwd=cwd.name, args=args):
                out = self.stopped(cwd, "commit", "-q", "-m", "a clean change", *args)
                self.assertNotIn(" hit(s)", out)
                self.assertIn("leak-gate: the environment of git (", out)
        self.git(mine, "add", "README.md")
        out = self.stopped(mine, "commit", "-q", "-m", "a clean change")       # here git names the index as .git/index
        self.assertIn("leak-gate: z.txt:1: a term on the list", out)
        self.git(mine, "reset", "-q")
        self.hook(mine, 'env -u GIT_DIR -u GIT_INDEX_FILE leak-gate scan --all --repo "%s"' % other)
        for cwd, args in ((tree, ["-a"]), (mine, ["-a"]), (mine, ["README.md"])):
            with self.subTest(cwd=cwd.name, args=args, without="the two names"):
                out = self.stopped(cwd, "commit", "-q", "-m", "a clean change", *args)
                self.assertIn("leak-gate: z.txt:1: a term on the list", out)
                self.assertIn("2 indexed file(s), 2 term(s), 1 hit(s)", out)

    def test_a_hook_that_names_its_own_repo_scans_what_the_commit_holds(self):
        mine, _ = self.scratch("mine")
        self.commit(mine, "sub/b.txt", "fine\n", "add b", push=False)
        tree = self.tmp / "tree"
        self.git(mine, "worktree", "add", "-q", "-b", "topic", str(tree))
        for line in ("leak-gate scan --staged --repo .", "leak-gate scan --staged --repo sub", "leak-gate scan --staged",
                     "cd sub && leak-gate scan --staged", 'leak-gate scan --staged --repo "$(pwd)"'):
            self.hook(mine, line)
            for work in (mine, tree):
                (work / "README.md").write_text("ask %s\n" % WORD)
                for cwd, args in ((work, ["-a"]), (work / "sub", ["../README.md"])):
                    with self.subTest(line=line, work=work.name, args=args):
                        out = self.stopped(cwd, "commit", "-q", "-m", "change it", *args)
                        self.assertIn("README.md:1: a term on the list", out)
                        self.assertIn("1 staged file(s), 2 term(s), 1 hit(s)", out)
            with self.subTest(line=line, form="--git-dir and --work-tree"):
                out = self.stopped(self.tmp, "--git-dir=%s" % (mine / ".git"), "--work-tree=%s" % mine,
                                   "commit", "-q", "-a", "-m", "change it", repo=mine)
                self.assertIn("1 staged file(s), 2 term(s), 1 hit(s)", out)

    def test_a_repo_that_only_the_environment_of_git_names_is_scanned(self):
        _, other = self.two()
        gitdir = self.tmp / "apart.git"
        (other / ".git").rename(gitdir)
        with self.under(GIT_DIR=str(gitdir), GIT_WORK_TREE=str(other)):
            for cwd in (other, self.tmp):
                with self.subTest(cwd=cwd.name):
                    rc, out = self.gate("scan", "--all", cwd=cwd)
                    self.assertEqual(rc, 1, out)
                    self.assertIn("2 indexed file(s), 2 term(s), 1 hit(s)", out)
        (other / ".git").symlink_to(gitdir)         # only to put the example hooks into the git folder
        self.hooks(other)
        (other / ".git").unlink()
        r = self.git(self.tmp, "--git-dir=%s" % gitdir, "--work-tree=%s" % other, "commit", "-q", "-m", "add z", ok=False)
        self.seen += r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("1 staged file(s), 2 term(s), 1 hit(s)", r.stdout + r.stderr)
        with self.under(GIT_DIR=str(gitdir), GIT_INDEX_FILE=str(self.tmp / "an-index")):
            rc, out = self.gate("scan", "--all", cwd=other)
            self.assertEqual(rc, 2, out)
            self.assertIn("GIT_INDEX_FILE) names another repo or index", out)

    def not_its_index(self, work, index):
        """A run under GIT_INDEX_FILE that names another file than the index of this work tree: exit 2,
        from the folder and with --repo. Without the name, the staged word is a hit."""
        for mode in ("--all", "--staged"):
            self.assertEqual(self.gate("scan", mode, cwd=work)[0], 1)
            for args, cwd in (([], work), (["--repo", str(work)], self.tmp)):
                with self.subTest(mode=mode, index=Path(index).name, args=len(args)), \
                        self.under(GIT_INDEX_FILE=str(index)):
                    rc, out = self.gate("scan", mode, *args, cwd=cwd)
                    self.assertEqual(rc, 2, out)
                    self.assertNotIn(" hit(s)", out)
                    self.assertIn("GIT_INDEX_FILE) names another repo or index", out)

    def test_the_index_of_a_linked_work_tree_is_not_the_index_of_the_main_one(self):
        _, other = self.two()
        self.git(other, "worktree", "add", "-q", "-b", "topic", str(self.tmp / "tree"))
        self.not_its_index(other, other / ".git" / "worktrees" / "tree" / "index")

    def test_the_index_of_a_submodule_is_not_the_index_of_the_repo_around_it(self):
        _, other = self.two()
        _, lib_remote = self.scratch("lib")
        self.git(other, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib_remote), "sub")
        self.not_its_index(other, other / ".git" / "modules" / "sub" / "index")

    def test_a_second_index_in_the_git_folder_is_not_scanned_for_the_first(self):
        _, other = self.two()
        second = other / ".git" / "second"
        with self.under(GIT_INDEX_FILE=str(second)):
            self.git(other, "read-tree", "HEAD")                       # a clean index, as a script would make one
        self.assertTrue(second.is_file())
        self.not_its_index(other, second)
        for own in (other / ".git" / "index", Path(".git") / "index"):  # the name git gives a hook: scanned
            with self.subTest(own=str(own)), self.under(GIT_INDEX_FILE=str(own)):
                rc, out = self.gate("scan", "--all", cwd=other)
                self.assertEqual(rc, 1, out)
                self.assertIn("2 indexed file(s), 2 term(s), 1 hit(s)", out)

    def test_an_index_file_that_does_not_exist_is_not_an_empty_index(self):
        _, other = self.two()
        for name in ("nope", "index.lock", "next-index-123.lock"):     # the last two: git names them for a hook
            self.assertFalse((other / ".git" / name).exists())         # and has written them by then
            self.not_its_index(other, other / ".git" / name)

    def test_a_work_tree_setting_that_points_into_another_repo_exits_2(self):
        mine, other = self.two()
        for mode in ("--all", "--staged"):
            with self.subTest(mode=mode, by="core.worktree"):
                self.git(other, "config", "core.worktree", str(mine))
                rc, out = self.gate("scan", mode, "--repo", str(other))
                self.git(other, "config", "--unset", "core.worktree")
                self.assertEqual(rc, 2, out)
                self.assertNotIn(" hit(s)", out)
                self.assertIn("is in another repo", out)

    def test_watch_reads_its_own_clones_whatever_the_environment_of_git_names(self):
        (work, remote), = self.watched("one")
        self.commit(work, "a.txt", "ask %s\n" % WORD, "add a")
        mine, _ = self.scratch("mine")
        self.git(mine, "update-ref", "refs/remotes/origin/keep", "HEAD")

        def state():
            return (mine / ".git" / "config").read_bytes(), self.git(mine, "for-each-ref").stdout, \
                self.git(mine, "status", "--porcelain").stdout

        before = state()
        cases = {"GIT_DIR": mine / ".git", "GIT_WORK_TREE": mine, "GIT_INDEX_FILE": mine / ".git" / "index",
                 "GIT_OBJECT_DIRECTORY": mine / ".git" / "objects", "GIT_COMMON_DIR": mine / ".git",
                 "GIT_NAMESPACE": "apart"}
        for n, (name, value) in enumerate(cases.items()):
            with self.subTest(name=name), self.under(**{name: str(value)}):
                rc, out = self.gate("watch", "--state", str(self.tmp / ("state%d" % n)), cwd=self.tmp)
                self.assertEqual(rc, 1, out)
                self.assertIn("one: ok, 2 file(s), 2 commit(s), 2 hit(s), main", out)
                self.assertEqual(state(), before)

    # --- the invariant

    def test_no_mode_passes_on_nothing_where_something_is(self):
        """Each mode prints how many files or commits it scanned. When the list of them comes back empty
        while a file or a commit is there, the run ends with exit code 2, never with a count of 0."""
        work, remote = self.scratch("one")
        (self.cfg / "repos.txt").write_text("%s\n" % remote)
        old = self.tip(work)
        repo = ["--repo", str(work)]

        def run(lister, *args, stdin=""):
            with self.blind(lister):
                rc, out = self.inside(*args, stdin=stdin)
            self.assertEqual(rc, 2, "%s without %s: %s" % (args, lister, out))
            self.assertNotIn(" hit(s)", out.replace("scan failed", ""))
            return self.inside(*args, stdin=stdin)

        self.assertIn("leak-gate: 1 indexed file(s), 2 term(s), 0 hit(s)\n", run("ls-files", "scan", "--all", *repo)[1])
        self.assertIn("leak-gate: 0 staged file(s), 2 term(s), 0 hit(s)\n", run("ls-files", "scan", "--staged", *repo)[1])
        (work / "b.txt").write_text("fine\n")
        self.git(work, "add", "b.txt")
        self.assertIn("leak-gate: 1 staged file(s), 2 term(s), 0 hit(s)\n", run("ls-files", "scan", "--staged", *repo)[1])
        self.assertIn("leak-gate: 2 indexed file(s), 2 term(s), 0 hit(s)\n", run("ls-files", "scan", "--all", *repo)[1])
        self.git(work, "commit", "-q", "-m", "add b")
        line = "refs/heads/main %s refs/heads/main %s\n" % (self.tip(work), old)
        self.assertIn("leak-gate: 1 commit(s) to push, 2 term(s), 0 hit(s)\n",
                      run("rev-list", "scan", "--push", "origin", *repo, stdin=line)[1])
        self.assertIn("one: ok, 1 file(s), 1 commit(s), 0 hit(s), main", run("ls-tree", "watch")[1])
        self.assertEqual(self.gate("ack")[0], 0)
        self.git(work, "push", "-q", "origin", "main")
        self.assertIn("one: ok, 1 commit(s), 0 hit(s), main", run("rev-list", "watch")[1])
        (self.state / "one.tips").unlink()
        self.assertEqual(self.gate("ack")[0], 0)
        self.assertIn("one: ok, 2 file(s), 2 commit(s), 0 hit(s), main", run("rev-list", "watch")[1])


if __name__ == "__main__":
    unittest.main()
