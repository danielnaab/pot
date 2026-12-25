"""check/1 (0.15.0): a clone lists every gitlink of the base's tree it has no checkout of (clones.make_clone's
`missing`): a submodule the source never checked out, a gitlink .gitmodules does not name, and each nested one the
source never initialised (since 0.15.1 a clone checks out nested ones, at any depth, by the top level's rules).
check_fact writes no line then (no_fact "submodules missing"). Needs git."""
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

    def three(self, init=True):
        """top -> a -> b (a tuteur consumer's shape: a kit that pins a kit that pins one), as git's own recursive
        checkout leaves it, or with b never initialised in the source."""
        leaf = self.repo("leaf")
        mid = self.repo("mid", sub=leaf)
        src = os.path.join(self.d, "src")
        git(self.d, "init", "-q", "-b", "main", src)
        git(src, "submodule", "add", "-q", mid, "a")
        if init:
            git(src, "submodule", "update", "-q", "--init", "--recursive")
        git(src, "commit", "-qm", "base")
        return src

    def test_a_nested_one(self):
        src = self.three()
        info = self.clone(src)
        self.assertEqual(info["missing"], [])
        self.assertEqual(info["nested"], [])
        dest = info["path"]
        self.assertEqual(git(dest, "-C", "a/inner", "rev-parse", "HEAD"), git(src, "-C", "a/inner", "rev-parse", "HEAD"))
        with open(os.path.join(dest, "a", "inner", "f.txt")) as f:
            self.assertEqual(f.read(), "leaf\n")
        # a scion like the first level's: its git directory absorbed under its parent's, staged and fetched by path
        self.assertEqual([(s["name"], s["path"]) for s in info["scions"]], [("a", "a"), ("a/modules/inner", "a/inner")])
        self.assertTrue(os.path.isfile(os.path.join(dest, ".git", "modules", "a", "modules", "inner", "HEAD")))
        self.assertEqual(info["scions"][1]["objects"], os.path.join(src, ".git", "modules", "a", "modules", "inner", "objects"))

    def test_three_levels(self):
        deep = self.repo("deep")
        leaf = self.repo("leaf", sub=deep)
        mid = self.repo("mid", sub=leaf)
        src = os.path.join(self.d, "src")
        git(self.d, "init", "-q", "-b", "main", src)
        git(src, "submodule", "add", "-q", mid, "a")
        git(src, "submodule", "update", "-q", "--init", "--recursive")
        git(src, "commit", "-qm", "base")
        info = self.clone(src)
        self.assertEqual(info["missing"], [])
        self.assertEqual([s["path"] for s in info["scions"]], ["a", "a/inner", "a/inner/inner"])
        self.assertTrue(os.path.isfile(os.path.join(info["path"], "a", "inner", "inner", "f.txt")))

    def test_a_nested_one_the_source_never_initialised(self):
        info = self.clone(self.three(init=False))
        self.assertEqual(info["missing"], ["a/inner"])
        self.assertEqual(info["nested"], ["a"])        # runs/2: the scions whose own submodules were not cloned

    def test_a_nested_one_initialised_only_in_a_linked_worktree(self):
        src = self.three(init=False)
        wt = os.path.join(self.d, "wt")
        git(src, "worktree", "add", "-q", "--detach", wt)
        git(wt, "submodule", "update", "-q", "--init", "--recursive")
        self.assertFalse(os.path.isdir(os.path.join(src, ".git", "modules", "a", "modules")))
        self.assertEqual(self.clone(src)["missing"], ["a/inner"])

    def test_a_nested_gitlink_the_source_module_dir_lacks(self):
        src = self.three()
        leaf = os.path.join(self.d, "leaf")
        git(leaf, "commit", "-q", "--allow-empty", "-m", "newer")
        newer = git(leaf, "rev-parse", "HEAD")
        a = os.path.join(src, "a")
        git(a, "update-index", "--cacheinfo", f"160000,{newer},inner")
        git(a, "commit", "-qm", "inner at a commit the source never fetched")
        git(src, "commit", "-qam", "bump a")
        info = self.clone(src)
        self.assertEqual(info["missing"], ["a/inner"])
        self.assertEqual(info["nested"], ["a"])
        self.assertLeftOut(info, "a/inner", ("a", "modules", "inner"))

    def assertLeftOut(self, info, rel, mod):
        """REL left out whole: its folder there and empty, no git directory or object of its module dir in the clone,
        and no scion for it (staging and --fetch never see it)."""
        wt = os.path.join(info["path"], rel)
        self.assertTrue(os.path.isdir(wt), rel)
        self.assertEqual(os.listdir(wt), [], rel)
        self.assertFalse(os.path.exists(os.path.join(info["path"], ".git", "modules", *mod)), rel)
        self.assertNotIn(rel, [m["path"] for m in info["scions"]])

    def test_a_blobless_submodule_is_left_out(self):
        """the documented limit: a module dir cloned --filter=blob:none lacks older commits' blobs, so upload-pack can't
        send the gitlink's commit alone; it is left out whole (no line)."""
        lib = os.path.join(self.d, "lib")
        git(self.d, "init", "-q", "-b", "main", lib)
        for i in range(3):
            with open(os.path.join(lib, "f.txt"), "w") as f:
                f.write(f"v{i}\n")
            git(lib, "add", "-A")
            git(lib, "commit", "-qm", f"v{i}")
        git(lib, "config", "uploadpack.allowFilter", "true")
        src = os.path.join(self.d, "src")
        git(self.d, "init", "-q", "-b", "main", src)
        git(src, "submodule", "add", "-q", "file://" + lib, "a")
        git(src, "commit", "-qm", "base")
        git(src, "submodule", "deinit", "-q", "-f", "a")
        shutil.rmtree(os.path.join(src, ".git", "modules", "a"))
        git(src, "submodule", "update", "-q", "--init", "--filter=blob:none", "a")
        self.assertEqual(git(os.path.join(src, "a"), "config", "remote.origin.promisor"), "true")
        os.rename(lib, lib + ".gone")      # its promisor out of reach, as from a run's clone
        info = self.clone(src)
        self.assertEqual(info["missing"], ["a"])
        self.assertLeftOut(info, "a", ("a",))

    def test_a_gitlink_the_module_dir_lacks_leaves_no_objects(self):
        src = self.repo("src", sub=self.repo("lib"))
        lib = os.path.join(self.d, "lib")
        git(lib, "commit", "-q", "--allow-empty", "-m", "newer")
        git(src, "update-index", "--cacheinfo", f"160000,{git(lib, 'rev-parse', 'HEAD')},inner")
        git(src, "commit", "-qm", "inner at a commit the source never fetched")
        info = self.clone(src)
        self.assertEqual(info["missing"], ["inner"])
        self.assertLeftOut(info, "inner", ("inner",))

    def test_a_name_that_is_another_submodules_module_dir(self):
        """a .gitmodules name is the run's content: one naming another scion's module directory (a/modules/inner, or
        one under it) is left out, never cloned twice into one git directory (review round 1)."""
        src = self.three()
        git(src, "config", "-f", ".gitmodules", "submodule.a/modules/inner.path", "other")
        git(src, "config", "-f", ".gitmodules", "submodule.a/modules/inner.url", "./x")
        leaf = git(os.path.join(src, "a"), "rev-parse", "HEAD:inner")
        git(src, "update-index", "--add", "--cacheinfo", f"160000,{leaf},other")
        git(src, "add", ".gitmodules")
        git(src, "commit", "-qm", "a name that is a's nested module dir")
        info = self.clone(src)
        self.assertEqual(info["missing"], ["other"])
        self.assertEqual([s["name"] for s in info["scions"]], ["a", "a/modules/inner"])
        self.assertTrue(os.path.isfile(os.path.join(info["path"], "a", "inner", ".git")))    # absorbed, a link

    def two_names(self, nested):
        """two .gitmodules sections with one path (a and zz): absorbgitdirs moves the git directory to the name git
        picks, which need not be the one recorded; a scion whose .git/modules/NAME is missing is never staged, so the
        clone is refused (lead's review)."""
        src = self.three()
        repo = os.path.join(src, "a") if nested else src
        path = "inner" if nested else "a"
        git(repo, "config", "-f", ".gitmodules", "submodule.zz.path", path)
        git(repo, "config", "-f", ".gitmodules", "submodule.zz.url", "./zz")
        mods = os.path.join(src, ".git", "modules", "a") if nested else os.path.join(src, ".git")
        shutil.copytree(os.path.join(mods, "modules", path), os.path.join(mods, "modules", "zz"))
        git(repo, "add", ".gitmodules")
        git(repo, "commit", "-qm", "two names, one path")
        if nested:
            git(src, "commit", "-qam", "bump a")
        with self.assertRaises(CL.CloneError):
            self.clone(src)

    def test_two_names_for_one_path_are_a_clone_error(self):
        self.two_names(nested=False)

    def test_two_names_for_one_nested_path_are_a_clone_error(self):
        self.two_names(nested=True)

    def test_a_failed_absorb_is_a_clone_error(self):
        src = self.three()
        real = CL.git
        def fake(gitbin, cwd, *args, check=False):
            if "absorbgitdirs" in args:
                r = real(gitbin, cwd, "rev-parse", "--verify", "--quiet", "no-such-ref")
                return r
            return real(gitbin, cwd, *args, check=check)
        CL.git = fake
        try:
            with self.assertRaises(CL.CloneError):
                self.clone(src)
        finally:
            CL.git = real

    def shallow_src(self):
        """a source whose submodule a is shallow (git submodule add --depth 1), a's own submodule inner shallow too."""
        leaf = self.repo("leaf")
        git(leaf, "commit", "-q", "--allow-empty", "-m", "leaf 2")
        mid = self.repo("mid", sub=leaf)
        git(mid, "commit", "-q", "--allow-empty", "-m", "mid 2")
        src = os.path.join(self.d, "src")
        git(self.d, "init", "-q", "-b", "main", src)
        git(src, "submodule", "add", "-q", "--depth", "1", "file://" + mid, "a")
        a = os.path.join(src, "a")
        git(a, "submodule", "init", "-q")
        git(a, "config", "submodule.inner.url", "file://" + leaf)      # a local path would ignore --depth
        git(a, "submodule", "update", "-q", "--depth", "1")
        git(src, "commit", "-qm", "base")
        for m in (("a",), ("a", "modules", "inner")):
            self.assertTrue(os.path.isfile(os.path.join(src, ".git", "modules", *m, "shallow")))
        return src

    def test_a_shallow_submodule_is_a_shallow_clone_git_can_read(self):
        info = self.clone(self.shallow_src())
        self.assertEqual(info["missing"], [])
        for rel in ("a", "a/inner"):
            wt = os.path.join(info["path"], rel)
            self.assertEqual(git(wt, "rev-parse", "--is-shallow-repository"), "true", rel)
            git(wt, "log", "--oneline")
            git(wt, "fsck", "--no-progress")
            git(wt, "gc", "-q")

    def test_sha256_repositories(self):
        def repo(name, sub=None):
            p = os.path.join(self.d, name)
            git(self.d, "init", "-q", "-b", "main", "--object-format=sha256", p)
            with open(os.path.join(p, "f.txt"), "w") as f:
                f.write(name + "\n")
            if sub:
                git(p, "submodule", "add", "-q", sub, "inner")
            git(p, "add", "-A")
            git(p, "commit", "-qm", name)
            return p
        src = repo("src", sub=repo("mid", sub=repo("leaf")))
        git(src, "submodule", "update", "-q", "--init", "--recursive")
        info = self.clone(src)
        self.assertEqual(info["missing"], [])
        self.assertEqual([len(m["commit"]) for m in info["scions"]], [64, 64])
        self.assertEqual(git(info["path"], "-C", "inner/inner", "rev-parse", "--show-object-format"), "sha256")

    def test_a_module_dir_that_is_no_git_dir_is_skipped(self):
        """names x and x/y: .git/modules/x is only x/y's parent folder; x, never initialised, is missing, and never
        blocks x/y (lead's review)."""
        lib = self.repo("lib")
        src = os.path.join(self.d, "src")
        git(self.d, "init", "-q", "-b", "main", src)
        git(src, "submodule", "add", "-q", "--name", "x/y", lib, "p1")
        git(src, "config", "-f", ".gitmodules", "submodule.x.path", "p0")
        git(src, "config", "-f", ".gitmodules", "submodule.x.url", "./x")
        git(src, "update-index", "--add", "--cacheinfo", f"160000,{git(lib, 'rev-parse', 'HEAD')},p0")
        git(src, "add", ".gitmodules")
        git(src, "commit", "-qm", "x and x/y")
        self.assertTrue(os.path.isdir(os.path.join(src, ".git", "modules", "x")))
        info = self.clone(src)
        self.assertEqual(info["missing"], ["p0"])
        self.assertEqual([(m["name"], m["path"]) for m in info["scions"]], [("x/y", "p1")])

    def test_nested_scions_keep_the_top_levels_restrictions(self):
        src = self.three()
        secret = "https://user:sekrit-token@forge.example/u/leaf.git?sig=sekrit-q#sekrit-f"
        a = os.path.join(src, "a")
        git(a, "config", "-f", ".gitmodules", "submodule.inner.url", secret)
        git(a, "add", ".gitmodules")
        git(a, "commit", "-qm", "a token in a's .gitmodules")
        git(src, "commit", "-qam", "bump a")
        # a hook in the source's nested module dir: never copied, never run
        hook = os.path.join(src, ".git", "modules", "a", "modules", "inner", "hooks", "post-checkout")
        planted = os.path.join(self.d, "PLANTED")
        with open(hook, "w") as f:
            f.write(f"#!/bin/sh\ntouch {planted}\n")
        os.chmod(hook, 0o755)
        # in each source module dir, at both levels: a tag, and an unpushed branch whose commit the gitlink never reaches
        secrets = {}
        for rel in ("a", "a/inner"):
            wt = os.path.join(src, rel)
            c = git(wt, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "unpushed")
            git(wt, "update-ref", "refs/heads/unpushed", c)
            git(wt, "tag", "t-" + rel.replace("/", "-"), "HEAD")
            secrets[rel] = c
        info = self.clone(src)
        self.assertEqual(info["missing"], [])
        for rel, c in secrets.items():
            wt = os.path.join(info["path"], rel)
            # only the gitlink's commit: no other ref (origin's branches, tags) and no other object
            self.assertEqual(git(wt, "for-each-ref", "--format=%(refname)"), "", rel)
            r = subprocess.run([GIT, "-C", wt, "cat-file", "-e", c], capture_output=True)
            self.assertNotEqual(r.returncode, 0, f"{rel}: the unpushed commit reached the clone")
            self.assertFalse(os.path.exists(os.path.join(info["path"], ".git", "modules", *rel.split("/")[:1],
                                                         *(["modules", "inner"] if rel == "a/inner" else []),
                                                         "objects", "info", "alternates")), rel)
        self.assertFalse(os.path.exists(planted))
        inner = os.path.join(info["path"], "a", "inner")
        self.assertFalse(os.path.exists(os.path.join(info["path"], ".git", "modules", "a", "modules", "inner", "hooks",
                                                     "post-checkout")))
        self.assertEqual(git(inner, "remote", "get-url", "origin"), "https://forge.example/u/leaf.git")
        cfg = git(os.path.join(info["path"], "a"), "config", "--local", "--list")
        self.assertNotIn("sekrit", cfg)
        self.assertEqual(git(inner, "for-each-ref", "--format=%(refname)", "refs/heads"), "")     # its gitlink only
        self.assertEqual(git(inner, "rev-parse", "--abbrev-ref", "HEAD"), "HEAD")

if __name__ == "__main__":
    unittest.main()
