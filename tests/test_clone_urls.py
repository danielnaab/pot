"""pot's clone (core/clones.py) carries no credential in a URL it generates (msb network review 1, finding 5):
`git submodule init` copies each URL in the tracked .gitmodules into the clone's .git/config, and pot then strips
those (submodule.NAME.url) as it strips the origin's (without_credentials). The tracked .gitmodules is the run's
content and stays as it is. Run with the other unit tests (pot-unit); needs git."""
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
SECRET = "https://user:sekrit-token@forge.example/u/sub.git?sig=sekrit-q#sekrit-f"


def git(cwd, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG")}
    r = subprocess.run([GIT, "-C", cwd, *args], capture_output=True, env={**env, **ENV})
    if r.returncode:
        raise AssertionError(f"git {' '.join(args)}: {r.stderr.decode()}")
    return r.stdout.decode().strip()


@unittest.skipUnless(GIT, "no git")
class SubmoduleUrls(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        saved = {k: os.environ.get(k) for k in ENV}
        os.environ.update(ENV)
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])

    def make(self, url, checked_out=True):
        prov = os.path.join(self.d, "prov")
        git(self.d, "init", "-q", "-b", "main", prov)
        with open(os.path.join(prov, "lib.txt"), "w") as f:
            f.write("lib\n")
        git(prov, "add", "-A")
        git(prov, "commit", "-qm", "prov")
        src = os.path.join(self.d, "src")
        git(self.d, "init", "-q", "-b", "main", src)
        git(src, "submodule", "add", "-q", prov, "sub")
        if not checked_out:
            git(src, "submodule", "deinit", "-q", "-f", "sub")
            shutil.rmtree(os.path.join(src, ".git", "modules", "sub"))
        git(src, "config", "-f", ".gitmodules", "submodule.sub.url", url)
        git(src, "add", "-A")
        git(src, "commit", "-qm", "base")
        base = git(src, "rev-parse", "HEAD")
        rd = os.path.join(self.d, "runs", "abcd")
        os.makedirs(rd)
        info = CL.make_clone(GIT, src, os.path.join(src, ".git"), None, os.path.join(rd, "clone"), base, "main",
                             "abcd", {})
        return info["path"]

    def config(self, clone):
        with open(os.path.join(clone, ".git", "config")) as f:
            return f.read()

    def test_stripped(self):
        clone = self.make(SECRET)
        cfg = self.config(clone)
        self.assertNotIn("sekrit", cfg)
        self.assertEqual(git(clone, "config", "submodule.sub.url"), "https://forge.example/u/sub.git")
        # the scion's origin, as before
        self.assertEqual(git(os.path.join(clone, "sub"), "remote", "get-url", "origin"), "https://forge.example/u/sub.git")
        # the tracked .gitmodules is the run's content, as it is
        with open(os.path.join(clone, ".gitmodules")) as f:
            self.assertIn(SECRET, f.read())

    def test_stripped_when_not_checked_out(self):
        # a submodule the source never checked out is still initialised, its URL still stripped
        clone = self.make(SECRET, checked_out=False)
        self.assertNotIn("sekrit", self.config(clone))
        self.assertEqual(git(clone, "config", "submodule.sub.url"), "https://forge.example/u/sub.git")

    def test_others_unchanged(self):
        clone = self.make("ssh://git@forge.example/u/sub.git")
        self.assertEqual(git(clone, "config", "submodule.sub.url"), "ssh://git@forge.example/u/sub.git")


if __name__ == "__main__":
    unittest.main()
