"""check/1's notes writer (core/facts.py, contracts/check-1.md): append only, on the commit's tree, git's own fan-out,
a notes commit signed as the repository signs, and a lost race read again and appended again. Run with the other
unit tests (pot-unit)."""
import json
import os
import re
import subprocess
import tempfile
import unittest
from unittest import mock

import facts as F

ISOLATE = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
DIGEST = "sha256-RBNvo1WzZ4oRRq0W9+hknpT7T8If536DEMBg9hyq/4o="
KEYS = ["contract", "producer", "export", "kit", "params_digest", "host", "run", "outcome", "exit", "started_at",
        "ended_at"]
TIME = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")


def env():
    e = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return {**e, **ISOLATE}


def git(cwd, *a, input=None):
    r = subprocess.run(["git", "-C", cwd, *a], capture_output=True, env=env(), input=input)
    if r.returncode != 0:
        raise AssertionError(f"git {' '.join(a)}: {r.stderr.decode()}")
    return r.stdout.decode()


def make_repo(d, name="r"):
    top = os.path.join(d, name)
    os.makedirs(top)
    git(top, "init", "-q", "-b", "main")
    git(top, "config", "user.name", "Tester")
    git(top, "config", "user.email", "t@example.org")
    with open(os.path.join(top, "a"), "w") as f:
        f.write("a\n")
    git(top, "add", "a")
    git(top, "commit", "-qm", "one")
    return top


def line(run="7c1e", exit_status=0, host="platform-vm"):
    return F.check_line("0.15.0", "gate", "self", DIGEST, host, run, exit_status, F.utc(1798106531),
                        F.utc(1798106620))


def valid(obj):
    """check-1.schema.json, by hand (no jsonschema here)."""
    if list(obj) != KEYS or obj["contract"] != "check/1":
        return False
    p = obj["producer"]
    if list(p) != ["tool", "version"] or p["tool"] != "pot" or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", p["version"]):
        return False
    return (re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", obj["export"]) and re.fullmatch(r"self|scions\.[^/\s]+", obj["kit"])
            and re.fullmatch(r"sha256-[A-Za-z0-9+/]{43}=", obj["params_digest"]) and obj["host"]
            and re.fullmatch(r"[0-9a-f]{4}", obj["run"]) and isinstance(obj["exit"], int)
            and obj["outcome"] == ("pass" if obj["exit"] == 0 else "fail")
            and TIME.match(obj["started_at"]) and TIME.match(obj["ended_at"])) is not None


class Facts(unittest.TestCase):
    def setUp(self):
        self.patch = mock.patch.dict(os.environ, ISOLATE)
        self.patch.start()
        for k in [k for k in os.environ if k.startswith(("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))
                  or k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")]:
            del os.environ[k]       # restored with the rest by the patch's stop: the repositories' own config decides
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.repo = make_repo(self.d)
        self.head = git(self.repo, "rev-parse", "HEAD").strip()

    def tearDown(self):
        self.tmp.cleanup()
        self.patch.stop()

    def write(self, ln, commit=None, tmpname="t1", repo=None):
        commit = commit or self.head
        return F.write_check("git", repo or self.repo, commit, ln, F.message("gate", "abc", "def", "pass", "7c1e",
                                                                                 "platform-vm"), tmpname)

    def show(self, rev="HEAD"):
        r = subprocess.run(["git", "-C", self.repo, "notes", "--ref", F.NOTES_REF, "show", f"{rev}^{{tree}}"],
                           capture_output=True, env=env())
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def no_tmp(self):
        self.assertEqual(git(self.repo, "for-each-ref", F.TMP_PREFIX), "")
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".git", "logs", "refs", "notes", "pot-tmp")))

    def test_utc_and_line(self):
        self.assertEqual(F.utc(0), "1970-01-01T00:00:00Z")
        ln = line()
        self.assertNotIn("\n", ln)
        self.assertNotIn(" ", ln)
        obj = json.loads(ln)
        self.assertTrue(valid(obj), obj)
        self.assertEqual(obj["outcome"], "pass")
        bad = json.loads(line(exit_status=2))
        self.assertTrue(valid(bad))
        self.assertEqual((bad["outcome"], bad["exit"]), ("fail", 2))
        self.assertEqual(F.message("gate", "1a2b3c4", "5d6e7f8", "fail", "7c1e", "vm"),
                         "check/1: gate on tree 1a2b3c4 of 5d6e7f8 (fail), run 7c1e on vm")

    def test_fixture_lines_validate(self):
        fx = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "contracts", "fixtures", "check-1")
        if not os.path.isdir(fx):
            self.skipTest("fixtures not beside the test")
        for n in ("pass.jsonl", "hosts.jsonl", "params.jsonl"):
            with open(os.path.join(fx, n)) as f:
                for ln in f:
                    self.assertTrue(valid(json.loads(ln)), (n, ln))

    def test_first_and_second_line(self):
        first = self.write(line())
        self.assertEqual(git(self.repo, "rev-parse", F.NOTES_REF).strip(), first)
        self.assertEqual(self.show(), (line() + "\n").encode())
        second = self.write(line(run="0001", exit_status=1))
        self.assertEqual(self.show(), (line() + "\n" + line(run="0001", exit_status=1) + "\n").encode())
        self.assertEqual(git(self.repo, "rev-parse", f"{second}^").strip(), first)
        self.assertEqual(git(self.repo, "log", "-1", "--format=%s", second).strip(),
                         "check/1: gate on tree abc of def (pass), run 7c1e on platform-vm")
        self.assertEqual(git(self.repo, "log", "-1", "--format=%an %ae|%cn %ce", second).strip(),
                         "Tester t@example.org|Tester t@example.org")
        for ln in self.show().decode().splitlines():
            self.assertTrue(valid(json.loads(ln)))
        # the commit itself has no note: the tree does
        r = subprocess.run(["git", "-C", self.repo, "notes", "--ref", F.NOTES_REF, "show", "HEAD"], capture_output=True,
                           env=env())
        self.assertNotEqual(r.returncode, 0)
        self.no_tmp()

    def test_old_note_without_newline(self):
        blob = git(self.repo, "hash-object", "-w", "--stdin", input=b"legacy").strip()
        git(self.repo, "notes", "--ref", F.NOTES_REF, "add", "-C", blob, "HEAD^{tree}")
        self.write(line())
        self.assertEqual(self.show(), b"legacy\n" + line().encode() + b"\n")

    def test_shared_tree_is_one_note(self):
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "two")
        second = git(self.repo, "rev-parse", "HEAD").strip()
        self.write(line(), commit=self.head)
        self.write(line(run="0002"), commit=second)
        want = (line() + "\n" + line(run="0002") + "\n").encode()
        self.assertEqual(self.show(self.head), want)
        self.assertEqual(self.show(second), want)
        self.assertEqual(git(self.repo, "notes", "--ref", F.NOTES_REF, "list").count("\n"), 1)

    def test_worktree_path(self):
        wt = os.path.join(self.d, "wt")
        git(self.repo, "worktree", "add", "-q", "--detach", wt)
        self.write(line(), repo=wt)
        self.assertEqual(self.show(), (line() + "\n").encode())

    def test_unsigned(self):
        c = self.write(line())
        self.assertNotIn("gpgsig", git(self.repo, "cat-file", "commit", c))

    def ssh_key(self):
        key = os.path.join(self.d, "key")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", key], check=True,
                       capture_output=True)
        git(self.repo, "config", "gpg.format", "ssh")
        git(self.repo, "config", "commit.gpgsign", "true")
        return key

    def test_signed_ssh(self):
        key = self.ssh_key()
        git(self.repo, "config", "user.signingkey", key)
        c = self.write(line())
        self.assertIn("gpgsig -----BEGIN SSH SIGNATURE-----", git(self.repo, "cat-file", "commit", c))
        self.write(line(run="0003"))
        self.assertIn("gpgsig", git(self.repo, "cat-file", "commit", F.NOTES_REF))

    def test_signing_failure(self):
        self.write(line())
        before = git(self.repo, "rev-parse", F.NOTES_REF).strip()
        self.ssh_key()
        git(self.repo, "config", "user.signingkey", os.path.join(self.d, "missing"))
        with self.assertRaises(F.FactError) as e:
            self.write(line(run="0004"))
        self.assertNotIn("\n", str(e.exception))
        self.assertTrue(str(e.exception))
        self.assertEqual(git(self.repo, "rev-parse", F.NOTES_REF).strip(), before)
        self.no_tmp()

    def test_the_hosts_identity_from_the_environment(self):
        git(self.repo, "config", "--unset", "user.name")
        git(self.repo, "config", "--unset", "user.email")
        git(self.repo, "config", "user.useConfigOnly", "true")
        # the host commits with GIT_AUTHOR_* and GIT_COMMITTER_*: the notes commit does too
        with mock.patch.dict(os.environ, {"GIT_COMMITTER_NAME": "x", "GIT_COMMITTER_EMAIL": "x@x",
                                          "GIT_AUTHOR_NAME": "x", "GIT_AUTHOR_EMAIL": "x@x"}):
            self.write(line())
        self.assertEqual(git(self.repo, "log", "-1", "--format=%an %ae %cn %ce", F.NOTES_REF).strip(), "x x@x x x@x")
        self.no_tmp()

    def test_no_identity(self):
        git(self.repo, "config", "--unset", "user.name")
        git(self.repo, "config", "--unset", "user.email")
        git(self.repo, "config", "user.useConfigOnly", "true")
        with self.assertRaises(F.FactError) as e:
            self.write(line())
        self.assertNotIn("\n", str(e.exception))
        self.assertEqual(subprocess.run(["git", "-C", self.repo, "rev-parse", "--verify", "-q", F.NOTES_REF],
                                        env=env(), capture_output=True).returncode, 1)
        self.no_tmp()

    def test_replace_refs_never_choose_the_tree(self):
        real = git(self.repo, "rev-parse", "HEAD^{tree}").strip()
        other = git(self.repo, "commit-tree", git(self.repo, "mktree", input=b"").strip(), "-m", "other").strip()
        git(self.repo, "replace", self.head, other)
        self.write(line())
        self.assertEqual(git(self.repo, "--no-replace-objects", "notes", "--ref", F.NOTES_REF, "list").split(),
                         [git(self.repo, "--no-replace-objects", "notes", "--ref", F.NOTES_REF, "list", real).strip(), real])

    def test_lost_race(self):
        real = F._git
        fired = []

        def racing(gitbin, repo, *args, **kw):
            if args[:1] == ("update-ref",) and args[-3:-2] == (F.NOTES_REF,) and not fired:
                fired.append(1)
                F.write_check(gitbin, repo, self.head, line(run="beef", host="other"), "other host", "t2")
            return real(gitbin, repo, *args, **kw)

        with mock.patch.object(F, "_git", racing):
            c = self.write(line())
        self.assertEqual(fired, [1])
        self.assertEqual(self.show(), (line(run="beef", host="other") + "\n" + line() + "\n").encode())
        self.assertEqual(git(self.repo, "log", "-1", "--format=%s", f"{c}^").strip(), "other host")
        self.no_tmp()

    def test_always_losing(self):
        real = F._git

        def racing(gitbin, repo, *args, **kw):
            if args[:1] == ("update-ref",) and args[-3:-2] == (F.NOTES_REF,):
                with mock.patch.object(F, "_git", real):
                    F.write_check(gitbin, repo, self.head, line(run="beef"), "other", "t2")
            return real(gitbin, repo, *args, **kw)

        with mock.patch.object(F, "_git", racing):
            with self.assertRaises(F.FactError) as e:
                F.write_check("git", self.repo, self.head, line(), "m", "t1", attempts=3)
        # git words a lost race as "cannot lock ref" too: a ref that moved is a race, never a held lock
        self.assertEqual(str(e.exception), f"{F.NOTES_REF} kept moving: 3 attempts lost to other writers")
        self.assertEqual(self.show().count(b"\n"), 3)
        self.no_tmp()

    def test_a_stale_lock_is_named_and_keeps_the_lines(self):
        self.write(line())
        lock = os.path.join(self.repo, ".git", "refs", "notes", "facts", "check-1.lock")
        os.makedirs(os.path.dirname(lock), exist_ok=True)
        open(lock, "w").close()
        with self.assertRaises(F.FactError) as e:
            F.write_check("git", self.repo, self.head, line(run="beef"), "m", "t1", attempts=2)
        self.assertIn("cannot lock ref", str(e.exception))
        os.remove(lock)
        self.assertEqual(self.show().count(b"\n"), 1)
        self.no_tmp()

    def test_a_note_lookup_that_fails_is_no_empty_note(self):
        self.write(line())
        real = F._git

        def broken(gitbin, repo, *args, **kw):
            if args[:1] == ("notes",) and "list" in args:
                return subprocess.CompletedProcess(args, 128, b"", b"fatal: broken")
            return real(gitbin, repo, *args, **kw)
        with mock.patch.object(F, "_git", broken):
            with self.assertRaises(F.FactError) as e:
                F.write_check("git", self.repo, self.head, line(run="beef"), "m", "t1")
        self.assertEqual(str(e.exception), "fatal: broken")
        self.assertEqual(self.show().count(b"\n"), 1)
        self.no_tmp()

    def test_fanout_matches_git(self):
        plain = make_repo(self.d, "plain")
        trees = []
        for i in range(300):
            blob = git(self.repo, "hash-object", "-w", "--stdin", input=f"{i}\n".encode()).strip()
            tree = git(self.repo, "mktree", input=f"100644 blob {blob}\tf\n".encode()).strip()
            git(plain, "hash-object", "-w", "--stdin", input=f"{i}\n".encode())
            self.assertEqual(git(plain, "mktree", input=f"100644 blob {blob}\tf\n".encode()).strip(), tree)
            trees.append(tree)
        for i, t in enumerate(trees):
            ln = line(run=f"{i:04x}")
            F.write_check("git", self.repo, t, ln, "m", "t1")
            git(plain, "notes", "--ref", F.NOTES_REF, "add", "-C",
                git(plain, "hash-object", "-w", "--stdin", input=(ln + "\n").encode()).strip(), t)
        ours = git(self.repo, "rev-parse", f"{F.NOTES_REF}^{{tree}}").strip()
        theirs = git(plain, "rev-parse", f"{F.NOTES_REF}^{{tree}}").strip()
        self.assertEqual(ours, theirs)
        self.assertIn(" tree ", git(self.repo, "ls-tree", F.NOTES_REF))  # 300 notes are fanned out
        self.no_tmp()


if __name__ == "__main__":
    unittest.main()
