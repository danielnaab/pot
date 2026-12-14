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
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"sub": {"commits": ["x", "y"]}}})
        self.assertIsNone(refused, errs)
        self.assertTrue(fetched)
        self.assertEqual(self.remote("sub", "detached"), c["refs/heads/detached"])
        self.assertEqual(self.remote("sub", "side"), c["refs/heads/side"])

    def test_a_scion_head_at_the_seed_is_not_fetched(self):
        self.mark()
        c = self.scion(P.scion_key("sub"), "sub", {"refs/heads/side": "s", "refs/pot/head": None})
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"sub": {"commits": ["x"]}}})
        self.assertIsNone(refused, errs)
        self.assertEqual(self.remote("sub", "side"), c["refs/heads/side"])
        self.assertIsNone(self.remote("sub", "detached"))

    def test_a_scion_detached_head_and_a_branch_named_detached_collide(self):
        self.mark()
        self.scion(P.scion_key("sub"), "sub", {"refs/heads/detached": "d", "refs/pot/head": "h"})
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"sub": {"commits": ["x", "y"]}}})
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

    def test_a_scion_staging_with_no_refs_fails(self):
        self.mark()
        self.scion(P.scion_key("sub"), "sub", {})
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"sub": {"commits": ["x"]}}})
        self.assertIn("sub: its staging holds no refs", errs)
        self.assertFalse(fetched)


@unittest.skipUnless(GIT, "needs git")
class Layout(Base):
    """Scions foo and scion-foo (an older pot staged them as foo.git and scion-foo.git), and a/b beside a-b."""
    SUBS = ("foo", "scion-foo", "a/b", "a-b")

    def test_a_legacy_run_finds_each_scion_by_its_old_name(self):
        c1 = self.scion("foo", "foo", {"refs/pot/head": "foo's"})
        c2 = self.scion("scion-foo", "scion-foo", {"refs/pot/head": "scion-foo's"})
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"foo": {"commits": ["x"]}, "scion-foo": {"commits": ["y"]}}})
        self.assertIsNone(refused, errs)
        self.assertEqual(self.remote("foo", "detached"), c1["refs/pot/head"])
        self.assertEqual(self.remote("scion-foo", "detached"), c2["refs/pot/head"])

    def test_a_marked_run_reads_new_keys_only(self):
        self.mark()
        self.scion("foo", "foo", {"refs/pot/head": "a legacy name"})
        c = self.scion(P.scion_key("scion-foo"), "scion-foo", {"refs/pot/head": "new"})
        refused, errs, fetched = self.fetch({"refs": {}, "scions": {"foo": {"commits": ["x"]}, "scion-foo": {"commits": ["y"]}}})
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
                open({self.calls!r}, "a").write(sys.argv[1] + "\\n")
                if sys.argv[1] == "after":
                    print("pot (vm): the msb backend's after: msb ls failed (exit 1): recovery left for later", file=sys.stderr)
                    sys.exit(75)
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


if __name__ == "__main__":
    unittest.main()
