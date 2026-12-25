"""bwrap's stage (the after step's staging, for bwrap, seatbelt and the container backend) never takes a fetch that
exits 0 without its ref for a staged ref: git rejects a commit from a shallow clone ("shallow roots are not allowed
to be updated") and still exits 0. So a run's commit in a shallow submodule is a staging failure, said (fetch_failed),
never silently left out; and check/1 writes no line then. Run with the other unit tests (pot-unit); needs git."""
import os
import shutil
import subprocess
import tempfile
import unittest

import bwrap as B
import clones as CL
import pins as P

GIT = shutil.which("git")
ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_COUNT": "1",
       "GIT_CONFIG_KEY_0": "protocol.file.allow", "GIT_CONFIG_VALUE_0": "always"}


def git(cwd, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG")}
    r = subprocess.run([GIT, "-C", cwd, *args], capture_output=True, env={**env, **ENV})
    if r.returncode:
        raise AssertionError(f"git {' '.join(args)}: {r.stderr.decode()}")
    return r.stdout.decode().strip()


@unittest.skipUnless(GIT, "no git")
class ShallowStaging(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        saved = {k: os.environ.get(k) for k in ENV}
        os.environ.update(ENV)
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])
        real = B.upload_pack
        up = os.path.join(self.d, "upload-pack")
        with open(up, "w") as f:
            f.write(f'#!/bin/sh\nexec "{GIT}" upload-pack --strict "$@"\n')      # unsandboxed here
        os.chmod(up, 0o700)
        B.upload_pack = lambda cfg, rundir, clone, gitdir, name: up
        self.addCleanup(lambda: setattr(B, "upload_pack", real))
        B.FETCH_FAILED.clear()
        self.addCleanup(B.FETCH_FAILED.clear)
        lib = os.path.join(self.d, "lib")
        git(self.d, "init", "-q", "-b", "main", lib)
        for i in range(3):
            git(lib, "commit", "-q", "--allow-empty", "-m", f"lib {i}")
        self.src = os.path.join(self.d, "src")
        git(self.d, "init", "-q", "-b", "main", self.src)
        git(self.src, "submodule", "add", "-q", "--depth", "1", "file://" + lib, "sub")
        git(self.src, "commit", "-qm", "base")
        self.rd = os.path.join(self.d, "runs", "abcd")
        os.makedirs(self.rd)
        base = git(self.src, "rev-parse", "HEAD")
        self.info = CL.make_clone(GIT, self.src, os.path.join(self.src, ".git"), None, os.path.join(self.rd, "clone"),
                                  base, "main", "abcd", {})
        self.clone = self.info["path"]
        self.m = self.info["scions"][0]

    def stage(self):
        gd = os.path.join(self.clone, ".git", "modules", self.m["name"])
        return B.stage({"git": GIT}, self.rd, self.clone, gd, P.scion_key(self.m["path"]), self.m["objects"])

    def test_a_run_that_committed_nothing_stages_its_seed(self):
        sd = self.stage()
        self.assertIsNotNone(sd)
        self.assertEqual(B.FETCH_FAILED, [])
        self.assertEqual(git(self.d, "--git-dir", sd, "rev-parse", "refs/pot/head"), self.m["commit"])

    def test_a_commit_in_a_shallow_submodule_is_a_staging_failure(self):
        git(os.path.join(self.clone, "sub"), "commit", "-q", "--allow-empty", "-m", "the run's")
        self.assertIsNone(self.stage())
        self.assertEqual(len(B.FETCH_FAILED), 1, B.FETCH_FAILED)
        self.assertTrue(B.FETCH_FAILED[0].startswith("sub HEAD: "), B.FETCH_FAILED)
        self.assertIn("shallow", B.FETCH_FAILED[0])


class QuotedLine(unittest.TestCase):
    def test_a_rejected_ref_quotes_gits_fatal_line_before_its_warning(self):
        lines = ["error: Could not read x", "warning: rejected refs/pot/head because shallow roots are not allowed",
                 "fatal: the remote end hung up"]
        self.assertEqual(B.quoted_line(lines, ("fatal:", "warning: rejected")), "fatal: the remote end hung up")
        self.assertEqual(B.quoted_line(lines[:2], ("fatal:", "warning: rejected")), lines[1])
        self.assertEqual(B.quoted_line(lines, ("error:",)), lines[0])
        self.assertEqual(B.quoted_line(["plain"], ("error:",)), "plain")
        self.assertIsNone(B.quoted_line([], ("error:",)))


@unittest.skipUnless(GIT, "no git")
class Sha256Staging(ShallowStaging):
    """a sha256 repository's staging is a sha256 repository too (bwrap's stage, msblook's staging_repo): one of the
    default sha1 can't take its commits, so every sha256 run failed to stage."""
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        saved = {k: os.environ.get(k) for k in ENV}
        os.environ.update(ENV)
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])
        up = os.path.join(self.d, "upload-pack")
        with open(up, "w") as f:
            f.write(f'#!/bin/sh\nexec "{GIT}" upload-pack --strict "$@"\n')
        os.chmod(up, 0o700)
        real = B.upload_pack
        B.upload_pack = lambda cfg, rundir, clone, gitdir, name: up
        self.addCleanup(lambda: setattr(B, "upload_pack", real))
        B.FETCH_FAILED.clear()
        self.addCleanup(B.FETCH_FAILED.clear)
        self.src = os.path.join(self.d, "src")
        git(self.d, "init", "-q", "-b", "main", "--object-format=sha256", self.src)
        git(self.src, "commit", "-q", "--allow-empty", "-m", "base")
        self.rd = os.path.join(self.d, "runs", "abcd")
        os.makedirs(self.rd)
        self.info = CL.make_clone(GIT, self.src, os.path.join(self.src, ".git"), None, os.path.join(self.rd, "clone"),
                                  git(self.src, "rev-parse", "HEAD"), "main", "abcd", {})
        self.clone = self.info["path"]

    def test_a_sha256_run_stages(self):
        git(self.clone, "commit", "-q", "--allow-empty", "-m", "the run's")
        sd = B.stage({"git": GIT}, self.rd, self.clone, os.path.join(self.clone, ".git"), "top", self.info["objects"])
        self.assertEqual(B.FETCH_FAILED, [])
        self.assertIsNotNone(sd)
        self.assertEqual(git(self.d, "--git-dir", sd, "rev-parse", "refs/heads/main"), git(self.clone, "rev-parse", "HEAD"))
        self.assertEqual(git(self.d, "--git-dir", sd, "rev-parse", "--show-object-format"), "sha256")

    def test_msblooks_staging_repo_takes_the_format(self):
        import time
        import msblook as M
        M.BUDGET["deadline"] = time.monotonic() + 60
        sd = M.staging_repo({"git": GIT}, self.rd, "top", self.info["objects"])
        self.assertEqual(git(self.d, "--git-dir", sd, "rev-parse", "--show-object-format"), "sha256")

    test_a_run_that_committed_nothing_stages_its_seed = None
    test_a_commit_in_a_shallow_submodule_is_a_staging_failure = None


if __name__ == "__main__":
    unittest.main()
