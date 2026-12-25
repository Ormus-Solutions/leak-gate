"""Tests on an invented term list and scratch repos. Nothing here is a real name or host."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from leak_gate import rules  # noqa: E402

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


class Watching(Case):
    def test_first_run_on_clean_repos_is_clean(self):
        self.watched("one", "two")
        rc, out = self.gate("watch")
        self.assertEqual(rc, 0, out)
        self.assertIn("one: ok, 0 hit(s), main", out)
        self.assertIn("two: ok, 0 hit(s), main", out)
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

    def test_a_second_run_at_the_same_moment_steps_aside(self):
        import fcntl
        self.watched("one")
        self.gate("watch")
        with open(self.state / ".lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            rc, out = self.gate("watch")
            self.assertEqual(rc, 0)
            self.assertIn("another run holds the state folder", out)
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


if __name__ == "__main__":
    unittest.main()
