"""check/1 (0.15.0): a clone lists every gitlink of the base's tree it has no checkout of (clones.make_clone's
`missing`): a submodule the source never checked out, a gitlink .gitmodules does not name, and each nested one (a
clone checks out the first level only). check_fact writes no line then (no_fact "submodules missing"). Needs git."""
import os
import shutil
import subprocess
import tempfile
import unittest

import clones as CL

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
class Missing(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        saved = {k: os.environ.get(k) for k in ENV}
        os.environ.update(ENV)
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])

    def repo(self, name, sub=None):
        p = os.path.join(self.d, name)
        git(self.d, "init", "-q", "-b", "main", p)
        with open(os.path.join(p, "f.txt"), "w") as f:
            f.write(name + "\n")
        if sub:
            git(p, "submodule", "add", "-q", sub, "inner")
        git(p, "add", "-A")
        git(p, "commit", "-qm", name)
        return p

    def clone(self, src):
        base = git(src, "rev-parse", "HEAD")
        rd = os.path.join(self.d, "runs", "abcd")
        os.makedirs(rd, exist_ok=True)
        return CL.make_clone(GIT, src, os.path.join(src, ".git"), None, os.path.join(rd, "clone"), base, "main", "abcd", {})

    def test_all_checked_out(self):
        src = self.repo("src", sub=self.repo("lib"))
        self.assertEqual(self.clone(src)["missing"], [])

    def test_no_submodules(self):
        self.assertEqual(self.clone(self.repo("src"))["missing"], [])

    def test_one_the_source_never_checked_out(self):
        src = self.repo("src", sub=self.repo("lib"))
        git(src, "submodule", "deinit", "-q", "-f", "inner")
        shutil.rmtree(os.path.join(src, ".git", "modules", "inner"))
        self.assertEqual(self.clone(src)["missing"], ["inner"])

    def test_a_gitlink_gitmodules_does_not_name(self):
        src = self.repo("src")
        lib = self.repo("lib")
        git(src, "update-index", "--add", "--cacheinfo", f"160000,{git(lib, 'rev-parse', 'HEAD')},vendored")
        git(src, "commit", "-qm", "a bare gitlink")
        self.assertEqual(self.clone(src)["missing"], ["vendored"])

    def test_a_tree_git_cannot_list_is_missing(self):
        src = self.repo("src", sub=self.repo("lib"))
        self.assertIsNone(CL.gitlinks(GIT, src, "0" * 40))
        real = CL.gitlinks
        CL.gitlinks = lambda *a: None
        try:
            self.assertEqual(self.clone(src)["missing"], [".", "inner"])
        finally:
            CL.gitlinks = real

    def test_a_nested_one(self):
        mid = self.repo("mid", sub=self.repo("leaf"))
        src = os.path.join(self.d, "src")
        git(self.d, "init", "-q", "-b", "main", src)
        git(src, "submodule", "add", "-q", mid, "mid")
        git(src, "submodule", "update", "-q", "--init", "--recursive")
        git(src, "commit", "-qm", "base")
        self.assertEqual(self.clone(src)["missing"], ["mid/inner"])


if __name__ == "__main__":
    unittest.main()
