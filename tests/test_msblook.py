"""The msb backend's host look (core/msblook.py): a run's commits come back from its VM as bundles, which msblook
validates and stages into RUNDIR/staging exactly as bubblewrap's clone_after would have staged them from the clone.

The equivalence test makes a host clone (clones.make_clone), copies it for the guest, works in the copy (commits on two
branches, a scion commit and its gitlink, a dirty file, a new git directory), then compares bubblewrap's clone_after on
the copy with msblook on what the guest gives back (the files pot-msb's collect writes: status.txt, gits.z, the
bundles, collect.json). The hostile cases each break one input and expect a fetch failure, never "no commits", and no
`staged` marker. Run with the other unit tests (pot-unit); needs git and find."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

import bwrap as B
import clones as CL
import pins as P

GIT = shutil.which("git")
FIND = shutil.which("find")
WAITID = hasattr(os, "waitid")
NO_WAITID = "no os.waitid in this Python (macOS before 3.13): msblook refuses to run (MsbLook.test_no_waitid_is_refused)"
HERE = os.path.dirname(os.path.abspath(B.__file__))
ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_COUNT": "1",
       "GIT_CONFIG_KEY_0": "protocol.file.allow", "GIT_CONFIG_VALUE_0": "always"}
PROTECT = ["AGENTS.md", ".envrc", "**/.envrc"]
FIELDS = ("refs", "refCommits", "commits", "scions", "gitlinks", "touches_host_run", "agent_config", "uncommitted",
          "new_git_metadata", "unsigned", "base", "repo_kit_change", "root_attention")


def git(cwd, *args, inp=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG")}
    r = subprocess.run([GIT, "-C", cwd, *args], capture_output=True, input=inp, env={**env, **ENV})
    if r.returncode:
        raise AssertionError(f"git {' '.join(args)}: {r.stderr.decode()}")
    return r.stdout.decode().strip()


def running(pid):
    """PID runs (a zombie, or no such process, does not): /proc on Linux, ps elsewhere (macOS has no /proc)."""
    if sys.platform.startswith("linux"):
        try:
            with open(f"/proc/{pid}/stat") as f:
                return f.read().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False
    r = subprocess.run([shutil.which("ps") or "/bin/ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return r.returncode == 0 and r.stdout.strip() != "" and not r.stdout.strip().startswith("Z")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


class Fixture(unittest.TestCase):
    """A source with a submodule at each of SUBS, its host clone and the guest's copy, and the two looks."""
    SUBS = ("sub",)
    ORIGIN = None
    MODULE_ORIGIN = None

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        self.saved = {k: os.environ.get(k) for k in ENV}
        os.environ.update(ENV)
        self.addCleanup(self.restore)
        d = self.d
        # a provider for the submodule, and the source repository with it
        prov = os.path.join(d, "prov")
        git(d, "init", "-q", "-b", "main", prov)
        write(os.path.join(prov, "lib.txt"), "lib\n")
        git(prov, "add", "-A")
        git(prov, "commit", "-qm", "prov")
        self.src = os.path.join(d, "src")
        git(d, "init", "-q", "-b", "main", self.src)
        for n, t in (("AGENTS.md", "# agents\n"), (".envrc", "use nix\n"), ("notes.md", "notes\n")):
            write(os.path.join(self.src, n), t)
        for path in self.SUBS:
            git(self.src, "submodule", "add", "-q", prov, path)
        git(self.src, "add", "-A")
        git(self.src, "commit", "-qm", "base")
        self.base = git(self.src, "rev-parse", "HEAD")
        if self.MODULE_ORIGIN:
            for path in self.SUBS:
                git(os.path.join(self.src, path), "remote", "set-url", "origin", self.MODULE_ORIGIN)
        # the host clone (msb's seed; it never changes on the host)
        self.rd = os.path.join(d, "state", "runs", "abcd")
        os.makedirs(self.rd)
        self.info = CL.make_clone(GIT, self.src, os.path.join(self.src, ".git"), self.ORIGIN,
                                  os.path.join(self.rd, "clone"), self.base, "main", "abcd", {})
        self.clone = self.info["path"]
        self.assertEqual(len(self.info["scions"]), len(self.SUBS))
        # the guest's copy: the VM's disk, where the run works
        self.guest = os.path.join(d, "guest")
        shutil.copytree(self.clone, self.guest, symlinks=True)

    def restore(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # ------------------------------------------------------------------ the run's work, in the guest's copy

    def work(self):
        g = self.guest
        write(os.path.join(g, "AGENTS.md"), "# changed\n")
        write(os.path.join(g, "deep", ".envrc"), "x\n")
        git(g, "add", "-A")
        git(g, "commit", "-qm", "top: agents")
        # a scion commit, and the top's gitlink to it
        write(os.path.join(g, "sub", "lib.txt"), "changed\n")
        git(os.path.join(g, "sub"), "commit", "-qam", "scion: lib")
        git(g, "add", "sub")
        git(g, "commit", "-qm", "top: move sub")
        # another branch
        git(g, "switch", "-q", "-c", "feature")
        write(os.path.join(g, "feature.txt"), "f\n")
        git(g, "add", "-A")
        git(g, "commit", "-qm", "feature")
        git(g, "switch", "-q", "main")
        # left behind: a dirty file and a new git directory
        write(os.path.join(g, "notes.md"), "dirty\n")
        git(self.d, "init", "-q", os.path.join(g, "nested"))

    # ------------------------------------------------------------------ the run folders

    def run_dir(self, name, clone):
        rd = os.path.join(self.d, "state", "runs", name) if name != "abcd" else self.rd
        os.makedirs(rd, exist_ok=True)
        w = {"id": "repo:x", "path": self.src, "common": os.path.join(self.src, ".git"), "protected": PROTECT,
             "sealed": [], "proposal": ["**/.envrc"], "clone": clone}
        policy = {"version": 1, "run": name, "context": "dispatch", "mode": "clone", "access": "write",
                  "backend": {"name": "msb", "requires": [], "proved": []}, "workspace": [w], "items": [],
                  "mounts": {"state": [], "run": "/run/pot"}, "bindings": [], "children": {}, "grants": []}
        launch = {"argv": ["true"], "cwd": self.src, "home": "/home/nobody-pot-test",
                  "clone": {"base": self.base, "branch": "main", "path": clone, "scions": self.info["scions"],
                            "objects": self.info["objects"]}}
        # before.json as pins.py before writes it: the seed's git entries (the host clone's, the guest's copy's
        # before the run: the same)
        gits = [clone + g[len(self.clone):] for g in P.walk_named(self.clone, [])[0]]
        before = {"clones": [{"top": self.src, "clone": clone, "gits": gits}]}
        for n, v in (("policy.json", policy), ("launch.json", launch), ("before.json", before)):
            with open(os.path.join(rd, n), "w") as f:
                json.dump(v, f)
        return rd, policy, launch, before

    def collect(self, rd, items=None):
        """What pot-msb's collect writes into RUNDIR/msb/look, from the guest's copy, as design §3's table runs it."""
        look = os.path.join(rd, "msb", "look")
        os.makedirs(look, exist_ok=True)
        g = self.guest
        st = {}
        with open(os.path.join(look, "status.txt"), "wb") as f:
            f.write(subprocess.run([GIT, "-C", g, "--no-optional-locks", "status", "--porcelain", "--ignore-submodules=dirty"],
                                   capture_output=True, check=True).stdout)
        st["status.txt"] = "ok"
        with open(os.path.join(look, "gits.z"), "wb") as f:
            f.write(subprocess.run([FIND, ".", "-xdev", "-iname", ".git", "-prune", "-print0"], cwd=g,
                                   capture_output=True, check=True).stdout)
        st["gits.z"] = "ok"
        st["top.bundle"] = self.bundle(os.path.join(g, ".git"), self.base, os.path.join(look, "top.bundle"))
        for m in self.info["scions"]:
            key = P.scion_key(m["path"])        # pot-msb's name: look/KEY.bundle
            st[f"{key}.bundle"] = self.bundle(os.path.join(g, ".git", "modules", m["name"]), m["commit"],
                                              os.path.join(look, f"{key}.bundle"))
        st.update(items or {})
        with open(os.path.join(look, "collect.json"), "w") as f:
            json.dump({"kernel": "6.12.118", "bootIdDiffers": True, "items": st, "vm": "stopped"}, f)
        return look

    def bundle(self, gd, base, out, extra=()):
        n = int(git(self.d, "--git-dir", gd, "rev-list", "--count", "--branches", "HEAD", *extra, "--not", base) or 0)
        if not n:
            return "none"
        with open(out, "wb") as f:
            f.write(subprocess.run([GIT, "--git-dir", gd, "bundle", "create", "-", "HEAD", "--branches", *extra, "--not", base],
                                   capture_output=True, check=True, env={**os.environ, **ENV}).stdout)
        return "ok"

    # ------------------------------------------------------------------ the two looks

    def bwrap_look(self):
        """bubblewrap's own clone_after on the guest's copy, its sandboxed git plain git (/clone mapped to the copy)."""
        rd, policy, launch, before = self.run_dir("bw00", self.guest)

        def sandboxed_git(cfg, rundir, clone, args, cwd="/clone", timeout=600):
            mapped = [clone + a[len("/clone"):] if a.startswith("/clone") else a for a in args]
            return [GIT, "-C", clone + cwd[len("/clone"):], "-c", "safe.directory=*", "-c", "core.hooksPath=/dev/null"] + mapped
        ev = {"commits": [], "unsigned": 0, "touches_host_run": [], "repo_kit_change": [], "root_repo_change": False,
              "new_git_metadata": [], "agent_config": []}
        with mock.patch.object(B, "sandboxed_git", sandboxed_git), mock.patch.object(B, "FETCH_FAILED", []):
            B.clone_after({"git": GIT}, rd, policy, launch, before["clones"][0], ev)
            self.assertEqual(B.FETCH_FAILED, [])
        return ev

    def msb_look(self, rd=None, ok=True):
        rd = rd or self.rd
        r = subprocess.run([sys.executable, "-I", "-S", os.path.join(HERE, "msblook.py"), GIT, rd],
                           capture_output=True, text=True, env={**os.environ, **ENV}, stdin=subprocess.DEVNULL)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)
        return r

    def msb_look_copying(self, rd=None):
        """msb_look with msblook's macOS way to hand git a bundle (pot's private copy), on any host."""
        rd = rd or self.rd
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import msblook as M; M.DEV_FD_SHARES_OFFSET = True; "
                "sys.exit(M.main(sys.argv[2:]))")
        r = subprocess.run([sys.executable, "-I", "-S", "-c", code, HERE, GIT, rd], capture_output=True, text=True,
                           env={**os.environ, **ENV}, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def staged(self, rd=None):
        return os.path.lexists(os.path.join(rd or self.rd, "msb", "look", "staged"))


@unittest.skipUnless(GIT and FIND, "needs git and find")
class MsbLook(Fixture):
    def setUp(self):
        if not WAITID and self._testMethodName != "test_no_waitid_is_refused":
            self.skipTest(NO_WAITID)
        super().setUp()

    def test_no_waitid_is_refused(self):
        # run_bounded sees a git call's exit without reaping it: with no os.waitid (macOS's Python before 3.13) it
        # could not, so msblook does not start, and writes nothing
        self.one_commit()
        code = ("import os, sys; os.__dict__.pop('waitid', None); sys.path.insert(0, sys.argv[1]); import msblook as M; "
                "sys.exit(M.main(sys.argv[2:]))")
        r = subprocess.run([sys.executable, "-I", "-S", "-c", code, HERE, GIT, self.rd], capture_output=True, text=True,
                           env={**os.environ, **ENV}, stdin=subprocess.DEVNULL)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertEqual(r.stderr, "msblook.py: this Python has no os.waitid (on macOS it needs Python 3.13 or later)\n")
        self.assertFalse(self.staged())
        self.assertFalse(os.path.exists(os.path.join(self.rd, "staging")))

    # ------------------------------------------------------------------ equivalence

    def test_the_look_is_bubblewraps(self):
        self.work()
        want = self.bwrap_look()
        self.run_dir("abcd", self.clone)
        self.collect(self.rd)
        got = self.msb_look()
        for k in FIELDS:
            self.assertEqual(got.get(k), want.get(k), k)
        # the facts themselves, so equal is not equally empty
        self.assertEqual(set(got["refs"]), {"main", "feature"})
        self.assertEqual(got["refCommits"], {"main": 2, "feature": 3})
        self.assertEqual(list(got["scions"]), ["sub"])
        self.assertEqual(set(got["gitlinks"]), {"sub"})     # once per moved ref that moves it, as bwrap lists it
        self.assertEqual(got["touches_host_run"], ["AGENTS.md", "deep/.envrc"])
        self.assertEqual(got["agent_config"], ["deep/.envrc"])
        self.assertEqual(got["uncommitted"], 2)     # notes.md, and nested/
        self.assertEqual(got["new_git_metadata"], ["nested/.git"])
        self.assertNotIn("fetch_failed", got)
        self.assertTrue(self.staged())
        # staged as bubblewrap stages: a bare repository per git directory, with the source's objects as alternates
        self.assertEqual(git(self.d, "--git-dir", os.path.join(self.rd, "staging", "top.git"), "rev-parse", "refs/heads/feature"),
                         git(self.guest, "rev-parse", "feature"))
        self.assertTrue(os.path.isdir(os.path.join(self.rd, "staging", "scion-sub.git")))
        # the host clone was never touched
        self.assertEqual(git(self.clone, "rev-parse", "HEAD"), self.base)

    def test_no_commits(self):
        want = self.bwrap_look()
        self.run_dir("abcd", self.clone)
        look = self.collect(self.rd)
        self.assertFalse(os.path.exists(os.path.join(look, "top.bundle")))
        got = self.msb_look()
        for k in FIELDS:
            self.assertEqual(got.get(k), want.get(k), k)
        self.assertEqual((got["commits"], got["refs"], got["uncommitted"]), ([], {}, 0))
        self.assertNotIn("fetch_failed", got)
        self.assertTrue(self.staged())

    def test_a_detached_commit(self):
        git(self.guest, "switch", "-q", "--detach")
        write(os.path.join(self.guest, "x.txt"), "x\n")
        git(self.guest, "add", "-A")
        git(self.guest, "commit", "-qm", "detached")
        want = self.bwrap_look()
        self.run_dir("abcd", self.clone)
        self.collect(self.rd)
        got = self.msb_look()
        self.assertEqual(list(got["refs"]), ["detached"])
        for k in FIELDS:
            self.assertEqual(got.get(k), want.get(k), k)

    # ------------------------------------------------------------------ hostile inputs

    def failed(self, got, text):
        self.assertIn(text, got.get("fetch_failed") or "")
        self.assertEqual(got["commits"], [])
        self.assertFalse(self.staged())

    def one_commit(self):
        write(os.path.join(self.guest, "x.txt"), "x\n")
        git(self.guest, "add", "-A")
        git(self.guest, "commit", "-qm", "one")
        self.run_dir("abcd", self.clone)
        return self.collect(self.rd)

    def test_a_tag_is_not_a_branch(self):
        git(self.guest, "tag", "v1")
        write(os.path.join(self.guest, "x.txt"), "x\n")
        git(self.guest, "add", "-A")
        git(self.guest, "commit", "-qm", "one")
        git(self.guest, "tag", "v2")
        self.run_dir("abcd", self.clone)
        look = self.collect(self.rd)
        self.bundle(os.path.join(self.guest, ".git"), self.base, os.path.join(look, "top.bundle"), extra=("--tags",))
        self.failed(self.msb_look(), "a ref the run's bundle names is not a branch: refs/tags/v2")

    def rewrite_header(self, look, old, new):
        p = os.path.join(look, "top.bundle")
        with open(p, "rb") as f:
            data = f.read()
        head, sep, pack = data.partition(b"\n\n")
        self.assertIn(old, head)
        with open(p, "wb") as f:
            f.write(head.replace(old, new) + sep + pack)

    def test_a_malformed_branch_name(self):
        look = self.one_commit()
        self.rewrite_header(look, b"refs/heads/main", b"refs/heads/a..b")
        self.failed(self.msb_look(), "a ref the run's bundle names is not a branch: refs/heads/a..b")

    def test_a_control_character_in_a_branch_name_is_shown_visible(self):
        look = self.one_commit()
        self.rewrite_header(look, b"refs/heads/main", b"refs/heads/\x1b[31m")
        got = self.msb_look()
        self.failed(got, "not a branch: refs/heads/\\x1b[31m")
        self.assertNotIn("\x1b", json.dumps(got, ensure_ascii=False))

    def test_a_missing_prerequisite(self):
        # the bundle needs a commit the host never had (the guest's own first commit)
        write(os.path.join(self.guest, "x.txt"), "x\n")
        git(self.guest, "add", "-A")
        git(self.guest, "commit", "-qm", "one")
        first = git(self.guest, "rev-parse", "HEAD")
        write(os.path.join(self.guest, "y.txt"), "y\n")
        git(self.guest, "add", "-A")
        git(self.guest, "commit", "-qm", "two")
        self.run_dir("abcd", self.clone)
        look = self.collect(self.rd)
        self.bundle(os.path.join(self.guest, ".git"), first, os.path.join(look, "top.bundle"))
        got = self.msb_look()
        self.failed(got, "verifying the run's bundle")

    def test_a_corrupt_object(self):
        # a tree with a duplicate entry: fsck refuses it
        blob = git(self.guest, "hash-object", "-w", "--stdin", inp=b"y\n")
        ent = b"100644 a\0" + bytes.fromhex(blob)
        tree = git(self.guest, "hash-object", "-t", "tree", "-w", "--literally", "--stdin", inp=ent + ent)
        c = git(self.guest, "commit-tree", tree, "-p", self.base, "-m", "bad")
        git(self.guest, "update-ref", "refs/heads/main", c)
        self.run_dir("abcd", self.clone)
        self.collect(self.rd)
        got = self.msb_look()
        self.failed(got, "duplicateEntries")
        self.assertFalse(os.path.exists(os.path.join(self.rd, "staging", "top.git", "refs", "heads", "main")))

    def test_a_bundle_that_is_a_link(self):
        look = self.one_commit()
        os.rename(os.path.join(look, "top.bundle"), os.path.join(self.d, "elsewhere.bundle"))
        os.symlink(os.path.join(self.d, "elsewhere.bundle"), os.path.join(look, "top.bundle"))
        self.failed(self.msb_look(), "the run's bundle is not a regular file")

    def test_a_look_folder_that_is_a_link(self):
        look = self.one_commit()
        os.rename(look, os.path.join(self.d, "elsewhere"))
        os.symlink(os.path.join(self.d, "elsewhere"), look)
        r = self.msb_look(ok=False)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
        self.assertIn("msblook.py", r.stderr)

    def test_over_cap_and_failed_items(self):
        look = self.one_commit()
        os.unlink(os.path.join(look, "top.bundle"))
        self.collect(self.rd, {"top.bundle": "over cap (2147483649 bytes)"})
        os.unlink(os.path.join(look, "top.bundle"))
        self.failed(self.msb_look(), "the run's bundle was over cap (2147483649 bytes)")
        self.collect(self.rd, {"top.bundle": "failed: git exit 128"})
        os.unlink(os.path.join(look, "top.bundle"))
        self.failed(self.msb_look(), "the run's bundle failed: git exit 128")

    def test_a_failed_scion_keeps_the_tops_commits(self):
        self.work()
        self.run_dir("abcd", self.clone)
        look = self.collect(self.rd, {"scion-sub.bundle": "failed: timed out"})
        os.unlink(os.path.join(look, "scion-sub.bundle"))
        # the failure names the scion by its path, never its key
        got = self.msb_look()
        self.assertIn("sub the run's bundle failed: timed out", got["fetch_failed"])
        self.assertEqual(got["refCommits"], {"main": 2, "feature": 3})
        self.assertEqual(got["scions"], {})
        self.assertFalse(self.staged())

    def test_no_collect_is_a_failed_look(self):
        self.one_commit()
        os.unlink(os.path.join(self.rd, "msb", "look", "collect.json"))
        got = self.msb_look()
        self.failed(got, "the run's VM gave nothing back")

    def test_a_missing_status_is_unknown_uncommitted(self):
        look = self.one_commit()
        os.unlink(os.path.join(look, "status.txt"))
        self.collect(self.rd, {"status.txt": "failed: git exit 128"})
        os.unlink(os.path.join(look, "status.txt"))
        got = self.msb_look()
        self.assertIsNone(got["uncommitted"])
        self.assertEqual(len(got["commits"]), 1)

    def test_a_git_list_outside_the_clone_fails_the_look(self):
        look = self.one_commit()
        with open(os.path.join(look, "gits.z"), "wb") as f:
            f.write(b"./.git\0../../etc/.git\0")
        got = self.msb_look()
        self.assertIn("the host's look failed", got.get("fetch_failed") or "")
        self.assertFalse(self.staged())

    def test_it_writes_only_staging_and_staged(self):
        self.work()
        self.run_dir("abcd", self.clone)
        self.collect(self.rd)

        def files():
            return sorted(os.path.relpath(os.path.join(dp, f), self.rd) for dp, ds, fs in os.walk(self.rd) for f in fs + ds
                          if not os.path.relpath(os.path.join(dp, f), self.rd).startswith(("staging", "clone")))
        was = files()
        self.msb_look()
        self.assertEqual(sorted(set(files()) - set(was)), ["msb/look/staged"])

    def test_the_bundle_reaches_git_from_the_file_pot_opened(self):
        # Linux's /dev/fd/N opens the file anew; macOS's shares pot's one offset, and git opens a bundle more than once
        # (its fetch reads the header, then the pack): there msblook hands git a private copy instead
        p = os.path.join(self.d, "f")
        write(p, "0123456789")
        fd = os.open(p, os.O_RDONLY)
        try:
            a = os.open(f"/dev/fd/{fd}", os.O_RDONLY)
            os.read(a, 4)
            os.close(a)
            shared = os.lseek(fd, 0, os.SEEK_CUR) == 4
        finally:
            os.close(fd)
        import msblook as M
        self.assertEqual(M.DEV_FD_SHARES_OFFSET, shared)
        self.assertEqual(shared, sys.platform == "darwin")
        # the copy, on any host: the same look, the same files written, and the copy gone
        self.work()
        want = self.bwrap_look()
        self.run_dir("abcd", self.clone)
        self.collect(self.rd)
        got = self.msb_look_copying()
        for k in FIELDS:
            self.assertEqual(got.get(k), want.get(k), k)
        self.assertNotIn("fetch_failed", got)
        self.assertTrue(self.staged())
        left = [os.path.join(dp, f) for dp, _, fs in os.walk(os.path.join(self.rd, "staging")) for f in fs
                if f == "pot-run.bundle"]
        self.assertEqual(left, [])

    def test_a_corrupt_object_in_the_copy(self):
        # the copy is fetched as the file is: every object fscked
        blob = git(self.guest, "hash-object", "-w", "--stdin", inp=b"y\n")
        ent = b"100644 a\0" + bytes.fromhex(blob)
        tree = git(self.guest, "hash-object", "-t", "tree", "-w", "--literally", "--stdin", inp=ent + ent)
        git(self.guest, "update-ref", "refs/heads/main", git(self.guest, "commit-tree", tree, "-p", self.base, "-m", "bad"))
        self.run_dir("abcd", self.clone)
        self.collect(self.rd)
        self.failed(self.msb_look_copying(), "duplicateEntries")
        self.assertFalse(os.path.exists(os.path.join(self.rd, "staging", "top.git", "refs", "heads", "main")))
        self.assertFalse(os.path.exists(os.path.join(self.rd, "staging", "top.git", "pot-run.bundle")))

    # ------------------------------------------------------------------ one budget for the run's bundles

    def test_a_header_past_its_bound(self):
        # a ref name of 2 MiB: refused from the header, before git reads it
        look = self.one_commit()
        self.rewrite_header(look, b"refs/heads/main", b"refs/heads/" + b"x" * (2 << 20))
        self.failed(self.msb_look(), "the run's bundle header is over")

    def test_too_many_refs_in_one_bundle(self):
        look = self.one_commit()
        head = git(self.guest, "rev-parse", "HEAD")
        self.rewrite_header(look, f"{head} HEAD\n".encode(),
                            b"".join(f"{head} refs/heads/b{i}\n".encode() for i in range(1001)))
        self.failed(self.msb_look(), "names more than 1000 refs")

    def test_too_many_refs_across_the_bundles(self):
        # 600 branches at the top and 600 in the scion: each bundle under the bound, the two together over it
        self.work()
        sub = os.path.join(self.guest, "sub")
        for repo in (self.guest, sub):
            head = git(repo, "rev-parse", "HEAD")
            git(repo, "update-ref", "--stdin", inp="".join(f"create refs/heads/m{i} {head}\n" for i in range(600)).encode())
        self.run_dir("abcd", self.clone)
        self.collect(self.rd)
        got = self.msb_look()
        self.assertIn("more than 1000 refs", got.get("fetch_failed") or "")
        self.assertFalse(self.staged())

    def test_one_fetch_validates_the_whole_pack(self):
        # a good main beside a branch whose commit fsck refuses: neither is installed
        write(os.path.join(self.guest, "x.txt"), "x\n")
        git(self.guest, "add", "-A")
        git(self.guest, "commit", "-qm", "good")
        blob = git(self.guest, "hash-object", "-w", "--stdin", inp=b"y\n")
        ent = b"100644 a\0" + bytes.fromhex(blob)
        tree = git(self.guest, "hash-object", "-t", "tree", "-w", "--literally", "--stdin", inp=ent + ent)
        c = git(self.guest, "commit-tree", tree, "-p", self.base, "-m", "bad")
        git(self.guest, "update-ref", "refs/heads/bad", c)
        self.run_dir("abcd", self.clone)
        self.collect(self.rd)
        got = self.msb_look()
        self.failed(got, "duplicateEntries")
        heads = os.path.join(self.rd, "staging", "top.git")
        self.assertEqual(subprocess.run([GIT, "--git-dir", heads, "for-each-ref"], capture_output=True, text=True).stdout, "")

    def test_a_bounded_run(self):
        import time
        import msblook as M
        # its output kept to its cap, the rest read and dropped
        r = M.run_bounded([sys.executable, "-c", "import sys; sys.stdout.write('x' * (8 << 20))"], time.monotonic() + 60)
        self.assertEqual((r.returncode, len(r.stdout)), (0, M.OUTPUT_MAX))
        # the run's one deadline, not a fresh timeout for each call
        t = time.monotonic()
        self.assertIsNone(M.run_bounded([sys.executable, "-c", "import time; time.sleep(30)"], t + 0.5))
        self.assertLess(time.monotonic() - t, 10)
        self.assertIsNone(M.run_bounded([sys.executable, "-c", "pass"], t - 1))
        # git's whole process tree: a child it leaves running is killed with it at the deadline
        pidf = os.path.join(self.d, "child.pid")
        t = time.monotonic()
        self.assertIsNone(M.run_bounded(["sh", "-c", f"sleep 60 & echo $! > {pidf}; wait"], t + 1))
        child = int(open(pidf).read())
        for _ in range(50):
            if not running(child):
                break
            time.sleep(0.1)
        else:
            self.fail("the child outlived the deadline")
        # and limits on what it may spend: CPU time and the size of a file it writes
        r = M.run_bounded([sys.executable, "-c", "import resource as r; print(r.getrlimit(r.RLIMIT_CPU)[0], "
                           "r.getrlimit(r.RLIMIT_FSIZE)[0])"], time.monotonic() + 30, fsize=1 << 30)
        cpu, fsize = map(int, r.stdout.split())
        self.assertTrue(0 < cpu <= 31, cpu)
        self.assertEqual(fsize, 1 << 30)

    def test_the_group_is_signalled_before_its_leader_is_reaped(self):
        # the leader stays unreaped (a zombie, holding its process group's id) until the group's SIGKILL is sent, so
        # that id can never name another group by then
        import time
        import msblook as M
        seen = []
        real = os.killpg

        def killpg(pgid, sig):
            # the leader still ours, unreaped (WNOWAIT: this look reaps nothing): running, or a zombie
            try:
                os.waitid(os.P_PID, pgid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                seen.append("unreaped")
            except ChildProcessError:
                seen.append("reaped")
            return real(pgid, sig)
        with mock.patch.object(os, "killpg", killpg):
            r = M.run_bounded([sys.executable, "-c", "pass"], time.monotonic() + 30)
            self.assertEqual(r.returncode, 0)
            self.assertIsNone(M.run_bounded([sys.executable, "-c", "import time; time.sleep(30)"], time.monotonic() + 0.5))
        self.assertTrue(seen)
        self.assertNotIn("reaped", seen)

    def test_sigchld_ignored_by_the_caller(self):
        # inherited SIGCHLD=SIG_IGN would make the kernel reap the leader at once (its group id free for reuse):
        # run_bounded restores the default, in pot and in git, before it starts one
        code = textwrap.dedent(f"""\
            import signal, sys, time
            sys.path.insert(0, {HERE!r})
            signal.signal(signal.SIGCHLD, signal.SIG_IGN)
            import msblook as M
            r = M.run_bounded([sys.executable, "-I", "-S", "-c", "import signal, sys; "
                               "print(signal.getsignal(signal.SIGCHLD) == signal.SIG_IGN); sys.exit(3)"],
                              time.monotonic() + 30)
            print(r.returncode, r.stdout.decode().strip(), signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL)
            """)
        r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.split(), ["3", "False", "True"], r.stderr)

    def test_no_group_signal_without_the_leader(self):
        # waitid's ECHILD: the leader's ownership is not established, so its numeric group is never signalled
        import time
        import msblook as M
        sent = []

        def waitid(*a):
            raise ChildProcessError(10, "No child processes")
        with mock.patch.object(os, "waitid", waitid), mock.patch.object(os, "killpg", lambda *a: sent.append(a)):
            M.run_bounded([sys.executable, "-c", "pass"], time.monotonic() + 30)
        self.assertEqual(sent, [])

    def test_the_look_after_the_staging_keeps_the_deadline(self):
        import time
        import msblook as M
        saved = dict(M.BUDGET)
        self.addCleanup(M.BUDGET.update, saved)
        M.BUDGET["deadline"] = time.monotonic() + 30
        r = M.look_git_run([GIT, "--version"])
        self.assertEqual((r.returncode, r.stdout.startswith("git version")), (0, True))
        M.BUDGET["deadline"] = time.monotonic() - 1
        with self.assertRaises(M.OverBudget):
            M.look_git_run([GIT, "--version"])

    def test_a_signed_commit_is_not_unsigned(self):
        # a commit with a gpgsig header (its signature not checked here): both looks count it signed, read in one call
        write(os.path.join(self.guest, "x.txt"), "x\n")
        git(self.guest, "add", "-A")
        git(self.guest, "commit", "-qm", "one")
        raw = git(self.guest, "cat-file", "commit", "HEAD").encode()
        head, _, body = raw.partition(b"\n\n")
        signed = head + b"\ngpgsig -----BEGIN PGP SIGNATURE-----\n -----END PGP SIGNATURE-----\n\n" + body \
            + b"\n\ngpgsig in the message is no header\n"
        c = git(self.guest, "hash-object", "-t", "commit", "-w", "--stdin", inp=signed)
        git(self.guest, "update-ref", "refs/heads/main", c)
        git(self.guest, "commit", "-q", "--allow-empty", "-m", "unsigned on top")
        want = self.bwrap_look()
        self.run_dir("abcd", self.clone)
        self.collect(self.rd)
        got = self.msb_look()
        self.assertEqual((want["unsigned"], got["unsigned"], len(got["commits"])), (1, 1, 2))

    def test_an_interrupted_legacy_staging_is_never_reused(self):
        # an older pot staged into staging/ (unmarked) and died before its after: a branch of its in top.git, and
        # a scion's under the old name. The new look stages afresh, and the old staging is set aside, whole
        old = os.path.join(self.rd, "staging")
        git(self.d, "init", "-q", "--bare", os.path.join(old, "top.git"))
        git(self.d, "init", "-q", "--bare", os.path.join(old, "scion-sub.git"))
        git(self.d, "--git-dir", os.path.join(old, "top.git"), "fetch", "-q", self.src, "+HEAD:refs/heads/stale")
        self.one_commit()
        got = self.msb_look()
        self.assertNotIn("fetch_failed", got)
        self.assertTrue(P.staging_marked(self.rd))
        heads = git(self.d, "--git-dir", os.path.join(old, "top.git"), "for-each-ref", "--format=%(refname)")
        self.assertNotIn("refs/heads/stale", heads)
        self.assertIn("refs/heads/main", heads)
        self.assertTrue(os.path.isdir(os.path.join(self.rd, "staging.legacy", "top.git")))
        self.assertTrue(os.path.isdir(os.path.join(self.rd, "staging.legacy", "scion-sub.git")))
        # removed with the clone
        CL.remove_clone(os.path.join(self.d, "state"), self.rd)
        self.assertFalse(os.path.exists(os.path.join(self.rd, "staging.legacy")))

    def test_an_interrupted_migration_is_finished(self):
        # pot died after setting the old staging aside: an empty unmarked staging (or a staging.new holding only its
        # marker) beside staging.legacy is its own unfinished replacement, completed, never refused
        legacy = os.path.join(self.rd, "staging.legacy")
        git(self.d, "init", "-q", "--bare", os.path.join(legacy, "top.git"))
        os.makedirs(os.path.join(self.rd, "staging"))
        self.one_commit()
        got = self.msb_look()
        self.assertNotIn("fetch_failed", got)
        self.assertTrue(P.staging_marked(self.rd))
        self.assertTrue(os.path.isdir(os.path.join(legacy, "top.git")))

    def test_a_replacement_interrupted_before_its_rename(self):
        legacy = os.path.join(self.rd, "staging.legacy")
        git(self.d, "init", "-q", "--bare", os.path.join(legacy, "top.git"))
        os.makedirs(os.path.join(self.rd, "staging.new"))
        with open(os.path.join(self.rd, "staging.new", "layout"), "w") as f:
            f.write(P.LAYOUT)
        self.one_commit()
        got = self.msb_look()
        self.assertNotIn("fetch_failed", got)
        self.assertTrue(P.staging_marked(self.rd))
        self.assertFalse(os.path.exists(os.path.join(self.rd, "staging.new")))

    def test_an_unmarked_staging_with_repositories_beside_a_legacy_one_is_refused(self):
        git(self.d, "init", "-q", "--bare", os.path.join(self.rd, "staging.legacy", "top.git"))
        git(self.d, "init", "-q", "--bare", os.path.join(self.rd, "staging", "top.git"))
        self.one_commit()
        got = self.msb_look()
        self.assertIn("staging.legacy", got.get("fetch_failed") or "")
        self.assertFalse(self.staged())

    def test_usage(self):
        r = subprocess.run([sys.executable, "-I", "-S", os.path.join(HERE, "msblook.py")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr.strip(), "usage: msblook.py GIT RUNDIR")


@unittest.skipUnless(GIT and FIND, "needs git and find")
class ScionKeys(Fixture):
    """Scions at a/b, a-b and top: three keys (scion-a%2Fb, scion-a-b, scion-top), none the top-level repository's."""
    SUBS = ("a/b", "a-b", "top")

    def test_keys(self):
        self.assertEqual([P.scion_key(p) for p in ("a/b", "a-b", "top", "50%")],
                         ["scion-a%2Fb", "scion-a-b", "scion-top", "scion-50%25"])
        for p in ("a/b", "a-b", "top", "a%2Fb", "%/%25"):
            self.assertEqual(P.scion_path(P.scion_key(p)), p)
        self.assertIsNone(P.scion_path("top"))

    @unittest.skipUnless(WAITID, NO_WAITID)
    def test_each_scion_staged_apart(self):
        g = self.guest
        for path in self.SUBS:
            write(os.path.join(g, path, "lib.txt"), f"{path}\n")
            git(os.path.join(g, path), "commit", "-qam", f"scion {path}")
        write(os.path.join(g, "x.txt"), "x\n")
        git(g, "add", "x.txt")
        git(g, "commit", "-qm", "top")
        want = self.bwrap_look()
        self.run_dir("abcd", self.clone)
        self.collect(self.rd)
        got = self.msb_look()
        for k in FIELDS:
            self.assertEqual(got.get(k), want.get(k), k)
        self.assertNotIn("fetch_failed", got)
        self.assertEqual(sorted(got["scions"]), ["a-b", "a/b", "top"])
        self.assertTrue(all(len(v["commits"]) == 1 for v in got["scions"].values()))
        self.assertEqual(got["refCommits"], {"main": 1})
        self.assertEqual(sorted(os.listdir(os.path.join(self.rd, "staging"))),
                         ["layout", "scion-a%2Fb.git", "scion-a-b.git", "scion-top.git", "top.git"])


@unittest.skipUnless(GIT and FIND, "needs git and find")
class NoCredentials(Fixture):
    """The host clone (bubblewrap's clone, and pot-msb's seed) carries no credential of the source's remote URLs."""
    ORIGIN = "https://user:s3cr3t-token@example.invalid/x.git"

    # the source's own submodule repository names a credential too (its config, which a clone never copies)
    MODULE_ORIGIN = "https://u2:m0dule-token@example.invalid/sub.git"

    def test_no_token_anywhere_in_the_clone(self):
        found = []
        for d, _, fs in os.walk(self.clone):
            for f in fs:
                with open(os.path.join(d, f), "rb") as fh:
                    data = fh.read()
                if b"s3cr3t-token" in data or b"m0dule-token" in data:
                    found.append(os.path.relpath(os.path.join(d, f), self.clone))
        self.assertEqual(found, [])
        self.assertEqual(git(self.clone, "remote", "get-url", "origin"), "https://example.invalid/x.git")

    def test_urls(self):
        for url, want in (("https://user:tok@example.invalid/x.git", "https://example.invalid/x.git"),
                          ("https://tok@github.com/o/r", "https://github.com/o/r"),
                          ("http://u:p@host:8080/r", "http://host:8080/r"),
                          ("ssh://git@host/r.git", "ssh://git@host/r.git"),
                          ("ssh://git:pw@host/r.git", "ssh://host/r.git"),
                          ("git@github.com:o/r.git", "git@github.com:o/r.git"),
                          ("/srv/repos/r.git", "/srv/repos/r.git"),
                          ("file:///srv/r.git", "file:///srv/r.git"),
                          ("https://example.invalid/x.git", "https://example.invalid/x.git"),
                          ("https://host/r.git?X-Amz-Signature=abc&t=1", "https://host/r.git"),
                          ("https://u:p@host/r.git#frag", "https://host/r.git"),
                          ("https://host/r.git#?x", "https://host/r.git"),
                          ("ssh://git@host/r.git?x=1", "ssh://git@host/r.git"),
                          ("https://host?tok=1", "https://host")):
            self.assertEqual(CL.without_credentials(url), want, url)


class RemoveClone(unittest.TestCase):
    """clones.remove_clone (pot review --discard, prune) removes an msb run's msb/ folder too (its VM's state and the
    bundles), never following a link, and leaves the run's other files."""

    def test_msb_folder_removed_links_never_followed(self):
        with tempfile.TemporaryDirectory() as d:
            rd = os.path.join(d, "state", "runs", "abcd")
            outside = os.path.join(d, "outside")
            os.makedirs(outside)
            write(os.path.join(outside, "keep"), "x")
            for p in ("clone/a", "staging/top.git/HEAD", "msb/look/top.bundle", "msb/home/db/msb.db", "log.jsonl"):
                write(os.path.join(rd, p), "x")
            os.symlink(outside, os.path.join(rd, "msb", "home", "out"))
            os.chmod(os.path.join(rd, "msb", "home", "db"), 0o500)    # a folder left unwritable
            CL.remove_clone(os.path.join(d, "state"), rd)
            self.assertEqual(sorted(os.listdir(rd)), ["log.jsonl"])
            self.assertTrue(os.path.exists(os.path.join(outside, "keep")))
            # msb/ itself a link: the link goes, never what it names
            os.symlink(outside, os.path.join(rd, "msb"))
            CL.remove_clone(os.path.join(d, "state"), rd)
            self.assertFalse(os.path.lexists(os.path.join(rd, "msb")))
            self.assertTrue(os.path.exists(os.path.join(outside, "keep")))


if __name__ == "__main__":
    unittest.main()
