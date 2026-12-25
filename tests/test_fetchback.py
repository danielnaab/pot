"""pot review RUN --fetch (pot.fetch_back) from staging it did not make itself, and a recovery that stays pending.

The staging's layout is marked (staging/layout, written when the staging is made): a marked run's scions are found
under their keys only (pins.scion_key), an unmarked one's (an older pot's) under the old names only, and an old name
two scions share is refused, never guessed. Branch names come over as they are: a branch named `detached` is that
branch, and a detached HEAD whose destination another ref takes is refused before the fetch is recorded. A backend
whose after exits 75 leaves the run's after pending: no after event, the run recovering with the backend's line, and
--discard still the way out. Run with the other unit tests (pot-unit); needs git."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout

import compose as C
import pins as P
import pot

GIT = shutil.which("git")
ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_COUNT": "1",
       "GIT_CONFIG_KEY_0": "protocol.file.allow", "GIT_CONFIG_VALUE_0": "always"}


def git(cwd, *args, inp=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG")}
    r = subprocess.run([GIT, "-C", cwd, *args], capture_output=True, input=inp, env={**env, **ENV})
    if r.returncode:
        raise AssertionError(f"git {' '.join(args)}: {r.stderr.decode()}")
    return r.stdout.decode().strip()


class Base(unittest.TestCase):
    SUBS = ("sub",)

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        saved = {k: os.environ.get(k) for k in ENV}
        os.environ.update(ENV)
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])
        d = self.d
        prov = os.path.join(d, "prov")
        git(d, "init", "-q", "-b", "main", prov)
        git(prov, "commit", "-q", "--allow-empty", "-m", "prov")
        self.src = os.path.join(d, "src")
        git(d, "init", "-q", "-b", "main", self.src)
        for path in self.SUBS:
            git(self.src, "submodule", "add", "-q", prov, path)
        git(self.src, "commit", "-q", "-m", "base")
        self.base = git(self.src, "rev-parse", "HEAD")
        self.seed = git(prov, "rev-parse", "HEAD")
        self.state = os.path.join(d, "state")
        self.rd = os.path.join(self.state, "runs", "abcd")
        os.makedirs(os.path.join(self.rd, "staging"))
        self.host = types.SimpleNamespace(git=GIT, home=os.path.join(d, "home"), state=self.state, root={})

    def mark(self):
        P.mark_staging(self.rd)

    def staging(self, name, objects):
        sd = os.path.join(self.rd, "staging", f"{name}.git")
        git(self.d, "init", "-q", "--bare", sd)
        with open(os.path.join(sd, "objects", "info", "alternates"), "w") as f:
            f.write(objects + "\n")
        return sd

    def commit(self, sd, parent, msg):
        tree = git(self.d, "--git-dir", sd, "rev-parse", f"{parent}^{{tree}}")
        return git(self.d, "--git-dir", sd, "commit-tree", tree, "-p", parent, "-m", msg)

    def scion(self, name, path, refs):
        """A scion's staging under NAME: REFS {ref: message} (refs/pot/head: the seed when its message is None)."""
        sd = self.staging(name, os.path.join(self.src, ".git", "modules", path, "objects"))
        out = {}
        for ref, msg in refs.items():
            c = self.seed if msg is None else self.commit(sd, self.seed, msg)
            git(self.d, "--git-dir", sd, "update-ref", ref, c)
            out[ref] = c
        return out

    def rec(self, staged, tips=True):
        """A scion's after record from what scion() staged: its commits, and (TIPS) its moved refs' tips."""
        moved = {r: c for r, c in staged.items() if c != self.seed}
        out = {"commits": [c[:12] for c in moved.values()]}
        return {**out, "tips": moved} if tips else out

    def fetch(self, after):
        start = {"ev": "start", "mode": "clone", "pid": 1, "pidStart": -1, "time": "2026-12-14T10:00:00",
                 "clone": {"base": self.base, "branch": "main"}, "workspace": [{"path": self.src}]}
        with open(os.path.join(self.rd, "log.jsonl"), "w") as f:
            for e in (start, {"ev": "exit", "status": 0}, {"ev": "after", "by": "host", **after}):
                f.write(json.dumps(e) + "\n")
        rec, ev = pot.load_record(self.host, "abcd", self.rd, recover=False)
        out, errs = io.StringIO(), io.StringIO()
        refused = None
        with redirect_stdout(out), redirect_stderr(errs):
            try:
                pot.fetch_back(self.host, rec, ev, self.rd)
            except C.Refusal as e:
                refused = str(e)
        fetched = any(json.loads(l).get("ev") == "fetch" for l in open(os.path.join(self.rd, "log.jsonl")))
        return refused, errs.getvalue(), fetched

    def remote(self, path, name):
        r = subprocess.run([GIT, "-C", os.path.join(self.src, path), "rev-parse", "--verify", "--quiet",
                            f"refs/remotes/pot-abcd/{name}"], capture_output=True, text=True)
        return r.stdout.strip() or None


@unittest.skipUnless(GIT, "needs git")
class FetchBack(Base):
    # ------------------------------------------------------------------ literal names, destinations

    def test_a_scion_branch_named_detached(self):
        self.mark()
        c = self.scion(P.scion_key("sub"), "sub", {"refs/heads/detached": "d", "refs/heads/side": "s"})
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"sub": self.rec(c)}})
        self.assertIsNone(refused, errs)
        self.assertTrue(fetched)
        self.assertEqual(self.remote("sub", "detached"), c["refs/heads/detached"])
        self.assertEqual(self.remote("sub", "side"), c["refs/heads/side"])

    def nested_gone(self):
        """0.15.1: a nested scion's repository is the one the clone recorded (launch.json clone.scions, its name below
        .git/modules), not one git derives from the source's module dirs: those need the parent's worktree."""
        self.mark()
        leaf = os.path.join(self.d, "leaf")
        git(self.d, "init", "-q", "-b", "main", leaf)
        git(leaf, "commit", "-q", "--allow-empty", "-m", "leaf")
        git(os.path.join(self.src, "sub"), "submodule", "add", "-q", leaf, "inner")
        gd = os.path.join(self.src, ".git", "modules", "sub", "modules", "inner")
        seed = git(gd, "rev-parse", "HEAD")
        shutil.rmtree(os.path.join(self.src, "sub"))       # the parent's worktree is gone; its module dirs stay
        sd = self.staging(P.scion_key("sub/inner"), os.path.join(gd, "objects"))
        tree = git(self.d, "--git-dir", sd, "rev-parse", f"{seed}^{{tree}}")
        c = git(self.d, "--git-dir", sd, "commit-tree", tree, "-p", seed, "-m", "nested")
        git(self.d, "--git-dir", sd, "update-ref", "refs/pot/head", c)
        with open(os.path.join(self.rd, "launch.json"), "w") as f:
            json.dump({"clone": {"base": self.base, "scions": [
                {"name": "sub", "path": "sub", "commit": self.seed, "objects": "/x"},
                {"name": "sub/modules/inner", "path": "sub/inner", "commit": seed, "objects": os.path.join(gd, "objects")}]}}, f)
        return gd, c

    def test_a_nested_scion_by_the_clones_record_with_its_parents_worktree_gone(self):
        gd, c = self.nested_gone()
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"sub/inner": {"commits": [c[:12]], "tips": {"refs/pot/head": c}}}})
        self.assertIsNone(refused, errs)
        self.assertTrue(fetched, errs)
        self.assertEqual(git(gd, "--git-dir", gd, "--work-tree", gd, "rev-parse", "refs/remotes/pot-abcd/detached"), c)

    def test_an_older_record_of_a_nested_scion_with_its_parents_worktree_gone(self):
        # no tips: --fetch checks with rev-list in the module dir that every recorded commit came, as it fetched
        gd, c = self.nested_gone()
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"sub/inner": {"commits": [c[:12]]}}})
        self.assertIsNone(refused, errs)
        self.assertTrue(fetched, errs)

    def test_recorded_scions_take_sha1_and_sha256_ids(self):
        ok = [{"name": "a", "path": "a", "commit": "1" * 40}, {"name": "a/modules/b", "path": "a/b", "commit": "2" * 64}]
        bad = [{"name": "c", "path": "c", "commit": "3" * 50}, {"name": "d", "path": "d", "commit": "D" * 40}]
        self.assertEqual(pot.recorded_scions(ok + bad), ok)

    def test_a_recorded_scion_name_that_leaves_the_module_dirs_is_refused(self):
        self.mark()
        c = self.scion(P.scion_key("sub"), "sub", {"refs/pot/head": "x"})
        with open(os.path.join(self.rd, "launch.json"), "w") as f:
            json.dump({"clone": {"base": self.base, "scions": [
                {"name": "../../elsewhere", "path": "sub", "commit": self.seed, "objects": "/x"}]}}, f)
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"sub": self.rec(c)}})
        self.assertIn("sub: no submodule repository", errs)
        self.assertFalse(fetched)

    def test_a_scion_head_at_the_seed_is_not_fetched(self):
        self.mark()
        c = self.scion(P.scion_key("sub"), "sub", {"refs/heads/side": "s", "refs/pot/head": None})
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"sub": self.rec(c)}})
        self.assertIsNone(refused, errs)
        self.assertEqual(self.remote("sub", "side"), c["refs/heads/side"])
        self.assertIsNone(self.remote("sub", "detached"))

    def test_a_scion_detached_head_and_a_branch_named_detached_collide(self):
        self.mark()
        c = self.scion(P.scion_key("sub"), "sub", {"refs/heads/detached": "d", "refs/pot/head": "h"})
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"sub": self.rec(c)}})
        self.assertIn("stays in review", refused or "")
        self.assertIn("sub: a branch named detached and the detached HEAD both", errs)
        self.assertFalse(fetched)
        self.assertIsNone(self.remote("sub", "detached"))

    def test_the_tops_detached_head_and_a_branch_named_detached_collide(self):
        self.mark()
        sd = self.staging("top", os.path.join(self.src, ".git", "objects"))
        h, b = self.commit(sd, self.base, "h"), self.commit(sd, self.base, "b")
        git(self.d, "--git-dir", sd, "update-ref", "refs/pot/head", h)
        git(self.d, "--git-dir", sd, "update-ref", "refs/heads/detached", b)
        refused, errs, fetched = self.fetch({"refs": {"detached": h[:12]}, "commits": [h[:12]], "scions": {}})
        self.assertIn("a branch named detached and the detached HEAD both", errs)
        self.assertFalse(fetched)

    def test_the_tops_branch_named_detached(self):
        self.mark()
        sd = self.staging("top", os.path.join(self.src, ".git", "objects"))
        b = self.commit(sd, self.base, "b")
        git(self.d, "--git-dir", sd, "update-ref", "refs/heads/detached", b)
        git(self.d, "--git-dir", sd, "update-ref", "refs/pot/head", b)
        refused, errs, fetched = self.fetch({"refs": {"detached": b[:12]}, "commits": [b[:12]], "scions": {}})
        self.assertIsNone(refused, errs)
        self.assertEqual(self.remote(".", "detached"), b)

    def test_a_recorded_tip_gone_from_staging_fails(self):
        self.mark()
        c = self.scion(P.scion_key("sub"), "sub", {"refs/heads/a": "a", "refs/heads/b": "b"})
        git(self.d, "--git-dir", os.path.join(self.rd, "staging", f"{P.scion_key('sub')}.git"), "update-ref", "-d",
            "refs/heads/b")
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"sub": self.rec(c)}})
        self.assertIn("sub: refs/heads/b: not in the run's staging", errs)
        self.assertFalse(fetched)

    def test_an_older_record_whose_commit_is_gone_fails(self):
        self.mark()
        c = self.scion(P.scion_key("sub"), "sub", {"refs/heads/a": "a", "refs/heads/b": "b"})
        git(self.d, "--git-dir", os.path.join(self.rd, "staging", f"{P.scion_key('sub')}.git"), "update-ref", "-d",
            "refs/heads/b")
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"sub": self.rec(c, tips=False)}})
        self.assertIn("sub: 1 of its commits are not in the run's staging", errs)
        self.assertFalse(fetched)

    def test_an_older_record_whose_commits_are_all_there(self):
        self.mark()
        c = self.scion(P.scion_key("sub"), "sub", {"refs/heads/a": "a", "refs/heads/b": "b"})
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"sub": self.rec(c, tips=False)}})
        self.assertIsNone(refused, errs)
        self.assertTrue(fetched)

    def test_a_scion_staging_with_no_refs_fails(self):
        self.mark()
        self.scion(P.scion_key("sub"), "sub", {})
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"sub": {"commits": ["x"], "tips": {}}}})
        self.assertIn("sub: its staging holds no refs", errs)
        self.assertFalse(fetched)


@unittest.skipUnless(GIT, "needs git")
class Layout(Base):
    """Scions foo and scion-foo (an older pot staged them as foo.git and scion-foo.git), and a/b beside a-b."""
    SUBS = ("foo", "scion-foo", "a/b", "a-b")

    def test_a_legacy_run_finds_each_scion_by_its_old_name(self):
        c1 = self.scion("foo", "foo", {"refs/pot/head": "foo's"})
        c2 = self.scion("scion-foo", "scion-foo", {"refs/pot/head": "scion-foo's"})
        # an older pot's record: no tips
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"foo": self.rec(c1, False), "scion-foo": self.rec(c2, False)}})
        self.assertIsNone(refused, errs)
        self.assertEqual(self.remote("foo", "detached"), c1["refs/pot/head"])
        self.assertEqual(self.remote("scion-foo", "detached"), c2["refs/pot/head"])

    def test_a_marked_run_reads_new_keys_only(self):
        self.mark()
        c1 = self.scion("foo", "foo", {"refs/pot/head": "a legacy name"})
        c = self.scion(P.scion_key("scion-foo"), "scion-foo", {"refs/pot/head": "new"})
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"foo": self.rec(c1), "scion-foo": self.rec(c)}})
        self.assertIn("foo: not in the run's staging", errs)
        self.assertEqual(self.remote("scion-foo", "detached"), c["refs/pot/head"])
        self.assertIsNone(self.remote("foo", "detached"))
        self.assertFalse(fetched)

    def test_a_legacy_name_two_scions_share_is_refused(self):
        self.scion("a-b", "a-b", {"refs/pot/head": "shared"})
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"a/b": {"commits": ["x"]}}})
        self.assertIn("a/b: an older pot staged a/b and a-b together (a-b.git)", errs)
        self.assertIsNone(self.remote("a/b", "detached"))
        self.assertFalse(fetched)


@unittest.skipUnless(GIT, "needs git")
class Pending(unittest.TestCase):
    """A backend's after that exits 75 (busy, or a recovery to retry): no after event, the run recovering with the
    backend's line, and --discard still removes its clone."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        self.state = os.path.join(self.d, "state")
        self.rd = os.path.join(self.state, "runs", "a7a7")
        os.makedirs(os.path.join(self.rd, "clone"))
        os.makedirs(os.path.join(self.rd, "staging", "top.git"))
        prog = os.path.join(self.d, "backend")
        self.calls = os.path.join(self.d, "calls")
        with open(prog, "w") as f:
            f.write(f"#!{sys.executable} -I\n" + textwrap.dedent(f"""\
                import sys
                open({self.calls!r}, "a").write(" ".join(sys.argv[1:]) + "\\n")
                if sys.argv[1] == "after":
                    print("pot (vm): the msb backend's after: msb ls failed (exit 1): recovery left for later", file=sys.stderr)
                    sys.exit(75)
                if sys.argv[1] == "cleanup":
                    try:
                        code = int(open({self.d + "/cleanup-exit"!r}).read())
                    except OSError:
                        code = 0
                    if code:
                        print("pot (vm): kept the VM: msb stop failed", file=sys.stderr)
                    sys.exit(code)
                """))
        os.chmod(prog, 0o755)
        self.host = types.SimpleNamespace(git=GIT, home=self.d, state=self.state,
                                          root={"backends": {"msb": {"program": prog}}})
        start = {"ev": "start", "mode": "clone", "backend": "msb", "pid": os.getpid(), "pidStart": -1,
                 "time": "2026-12-14T10:00:00", "clone": {"base": "0" * 40, "branch": "main"}}
        with open(os.path.join(self.rd, "log.jsonl"), "w") as f:
            f.write(json.dumps(start) + "\n")
        with open(os.path.join(self.rd, "launch.json"), "w") as f:
            json.dump({}, f)

    def events(self):
        return [json.loads(l)["ev"] for l in open(os.path.join(self.rd, "log.jsonl"))]

    def test_pending_shows_the_backends_line(self):
        errs = io.StringIO()
        with redirect_stderr(errs):
            rec, ev = pot.load_record(self.host, "a7a7", self.rd)
            text = "\n".join(pot.record_text(rec, ev, self.rd))
        self.assertEqual((rec["state"], rec.get("recovering")), ("running", True))
        self.assertNotIn("after", self.events())
        self.assertIn("note       recovering: msb ls failed (exit 1): recovery left for later; pot runs a7a7 again", text)
        self.assertIn("pot: run a7a7: recovery pending: msb ls failed (exit 1): recovery left for later", errs.getvalue())
        self.assertNotIn("cleanup", open(self.calls).read())

    def test_discard_is_the_way_out(self):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            rec, ev = pot.load_record(self.host, "a7a7", self.rd)
            self.assertEqual(pot.discard(self.host, rec, ev, self.rd), 0)
        self.assertFalse(os.path.exists(os.path.join(self.rd, "clone")))
        self.assertIn("discard", self.events())
        self.assertIn("cleanup", open(self.calls).read())

    def test_discard_waits_for_a_backend_run_that_holds_the_run(self):
        import fcntl
        os.makedirs(os.path.join(self.rd, "msb"))
        fd = os.open(os.path.join(self.rd, "msb", "run.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rec, ev = pot.load_record(self.host, "a7a7", self.rd)
            with self.assertRaises(C.Refusal) as e:
                pot.discard(self.host, rec, ev, self.rd)
        self.assertIn("its backend's run still holds it", str(e.exception))
        self.assertTrue(os.path.exists(os.path.join(self.rd, "clone")))

    def cleanup_exits(self, code):
        with open(os.path.join(self.d, "cleanup-exit"), "w") as f:
            f.write(str(code))

    def discard(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rec, ev = pot.load_record(self.host, "a7a7", self.rd)
            with self.assertRaises(C.Refusal) as e:
                pot.discard(self.host, rec, ev, self.rd)
        return str(e.exception)

    def test_discard_keeps_everything_when_cleanup_fails(self):
        self.cleanup_exits(1)
        os.makedirs(os.path.join(self.rd, "msb", "home"))
        why = self.discard()
        self.assertIn("kept: its backend's cleanup failed (exit 1); pot review a7a7 --discard again", why)
        for d in ("clone", "staging", "msb/home"):
            self.assertTrue(os.path.exists(os.path.join(self.rd, d)), d)
        self.assertNotIn("discard", self.events())

    def test_discard_refused_when_cleanup_says_the_run_holds_it(self):
        self.cleanup_exits(75)
        self.assertIn("kept: its backend's run still holds it", self.discard())
        self.assertTrue(os.path.exists(os.path.join(self.rd, "clone")))


@unittest.skipUnless(GIT, "needs git")
class FinishedRuns(Pending):
    """A finished run (its after logged): --discard and pruning delete nothing of it unless its backend's cleanup
    exited 0."""

    def setUp(self):
        super().setUp()
        with open(os.path.join(self.rd, "log.jsonl"), "a") as f:
            for e in ({"ev": "exit", "status": 0, "time": "2026-12-14T10:01:00"},
                      {"ev": "after", "by": "host", "commits": [], "refs": {}, "scions": {}}):
                f.write(json.dumps(e) + "\n")

    def test_pending_shows_the_backends_line(self):
        pass

    def test_discard_is_the_way_out(self):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            rec, ev = pot.load_record(self.host, "a7a7", self.rd)
            self.assertEqual(pot.discard(self.host, rec, ev, self.rd), 0)
        self.assertFalse(os.path.exists(os.path.join(self.rd, "clone")))
        self.assertIn("cleanup", open(self.calls).read())

    def test_discard_waits_for_a_backend_run_that_holds_the_run(self):
        pass

    def prune(self):
        import clones as CL
        errs = io.StringIO()
        with redirect_stderr(errs):
            CL.prune(self.state, {"keepDays": 0}, pot.log, lambda s: False, cleanup=lambda rid, rd: pot.removable(self.host, rid, rd))
        return errs.getvalue()

    def test_pruning_keeps_a_run_whose_cleanup_fails(self):
        self.cleanup_exits(1)
        errs = self.prune()
        self.assertTrue(os.path.exists(os.path.join(self.rd, "clone")))
        self.assertNotIn("discard", self.events())
        self.assertIn("pot: kept run a7a7's clone: its backend's cleanup failed (exit 1)", errs)

    def test_pruning_removes_once_cleanup_succeeds(self):
        self.prune()
        self.assertFalse(os.path.exists(os.path.join(self.rd, "clone")))
        self.assertIn("discard", self.events())
        # plain cleanup: it removes no uncollected commits, so pruning never deletes them
        self.assertEqual(open(self.calls).read().splitlines()[-1], f"cleanup {self.rd}")

    def test_discard_asks_msb_to_discard(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rec, ev = pot.load_record(self.host, "a7a7", self.rd)
            pot.discard(self.host, rec, ev, self.rd)
        self.assertEqual(open(self.calls).read().splitlines()[-1], f"cleanup --discard {self.rd}")

    def test_pruning_keeps_a_run_whose_backend_is_busy(self):
        self.cleanup_exits(75)
        errs = self.prune()
        self.assertTrue(os.path.exists(os.path.join(self.rd, "clone")))
        self.assertIn("pot: kept run a7a7's clone: its backend's run still holds it", errs)

    def test_another_backend_gets_plain_cleanup_on_discard(self):
        self.host.root["backends"] = {"bubblewrap": self.host.root["backends"]["msb"]}
        with open(os.path.join(self.rd, "log.jsonl")) as f:
            lines = f.read().replace('"backend": "msb"', '"backend": "bubblewrap"')
        with open(os.path.join(self.rd, "log.jsonl"), "w") as f:
            f.write(lines)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rec, ev = pot.load_record(self.host, "a7a7", self.rd)
            pot.discard(self.host, rec, ev, self.rd)
        self.assertEqual(open(self.calls).read().splitlines()[-1], f"cleanup {self.rd}")


if __name__ == "__main__":
    unittest.main()
