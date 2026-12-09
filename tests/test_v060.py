"""0.6.0: pin moves to signed release tags. With the root's releaseSigners (an allowed_signers file), a kit whose
source changed only by moving pins (flake.lock inputs, flake.nix's release tag literals, gitlinks) to release tags
that a release signer signed keeps its grant; anything else asks, as before, and so does every change with no
releaseSigners. The tags come from each input's URL into pot's state; a fetch that fails asks. Throwaway SSH keys,
made here. Run with the other unit tests (pot-unit), on any system with git and ssh-keygen."""
import atexit
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import zlib
from unittest import mock

import compose as C
import pot
import releases as RL
import test_output as T
from test_v2210 import GIT, ENV, Env, git

KEYGEN = shutil.which("ssh-keygen")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def built(src):
    """The flake directory SRC as a path: flake's store copy holds it, which the bundle is built from (repo_kit):
    links and .git files kept."""
    d = tempfile.mkdtemp()
    atexit.register(shutil.rmtree, d, True)
    dst = os.path.join(d, "source")
    shutil.copytree(src, dst, symlinks=True)
    return dst


def check_out(top, path, url, rev):
    """The submodule at PATH (its gitlink already in TOP's index) checked out at REV and staged, as `git submodule
    update` then `git add` leave it: release_moves compares the gitlink with the checked-out commit (after 0.11.0)."""
    sub = os.path.join(top, path)
    if not os.path.isdir(os.path.join(sub, ".git")):
        git(top, "clone", "-q", url, path)
    git(sub, "checkout", "-q", rev)
    git(top, "add", path)


def node(url, rev, ref, narhash="sha256-x", inputs=None):
    n = {"locked": {"type": "git", "url": url, "rev": rev, "narHash": narhash},
         "original": {"type": "git", "url": url, "ref": ref}}
    if inputs:
        n["inputs"] = inputs
    return n


def lock(nodes, root_inputs):
    return json.dumps({"nodes": {**nodes, "root": {"inputs": root_inputs}}, "root": "root", "version": 7}, indent=2) + "\n"


NIXPKGS = lambda rev: {"locked": {"type": "github", "owner": "NixOS", "repo": "nixpkgs", "rev": rev, "narHash": "sha256-" + rev[:4]},  # noqa: E731
                       "original": {"type": "github", "owner": "NixOS", "repo": "nixpkgs", "ref": "nixos-25.05"}}


class Pure(unittest.TestCase):
    def test_flake_nix_release_literals_alone(self):
        a = b'inputs.t.url = "github:o/t/v0.3.0";\ninputs.p.url = "github:o/p/v1.2.3";\n'
        self.assertTrue(RL.flake_nix_same(a, a.replace(b"v0.3.0", b"v0.4.0").replace(b"v1.2.3", b"v1.10.0")))
        self.assertFalse(RL.flake_nix_same(a, a + b"# a comment\n"))
        self.assertFalse(RL.flake_nix_same(a, a.replace(b"github:o/t", b"github:evil/t")))
        self.assertFalse(RL.flake_nix_same(a, a.replace(b"v0.3.0", b"main")))
        # a version that is not a tag literal (no v) is code, not a pin
        self.assertFalse(RL.flake_nix_same(b'x = "0.3.0";', b'x = "0.4.0";'))

    def test_lock_url(self):
        self.assertEqual(RL.lock_url({"locked": {"type": "github", "owner": "o", "repo": "r", "rev": "a"}}),
                         "https://github.com/o/r.git")
        self.assertEqual(RL.lock_url({"locked": {"type": "github", "owner": "o", "repo": "r", "rev": "a", "host": "g.example"}}),
                         "https://g.example/o/r.git")
        self.assertEqual(RL.lock_url({"locked": {"type": "git", "url": "ssh://h/r.git", "rev": "a"}}), "ssh://h/r.git")
        self.assertIsNone(RL.lock_url({"locked": {"type": "tarball", "url": "https://x/y.tgz"}}))
        self.assertIsNone(RL.lock_url({"locked": {"type": "github", "owner": "o", "repo": "r"}}))
        self.assertIsNone(RL.lock_url("x"))

    def test_lock_changes(self):
        old = lock({"t": node("u", "a" * 40, "v0.1.0"), "nixpkgs": NIXPKGS("1" * 40)}, {"t": "t", "nixpkgs": "nixpkgs"})
        new = lock({"t": node("u", "b" * 40, "v0.2.0"), "nixpkgs": NIXPKGS("1" * 40)}, {"t": "t", "nixpkgs": "nixpkgs"})
        self.assertEqual([n for n, _ in RL.lock_changes(old, new)], ["t"])
        self.assertEqual(RL.lock_changes(old, old), [])
        # the root node, the version, a lock that does not parse: not a change of nodes alone
        self.assertIsNone(RL.lock_changes(old, lock({"t": node("u", "a" * 40, "v0.1.0")}, {"t": "t"})))
        self.assertIsNone(RL.lock_changes(old, new.replace('"version": 7', '"version": 8')))
        self.assertIsNone(RL.lock_changes(old, "{"))
        # a removed node is no new code; a new one is a change
        gone = lock({"t": node("u", "a" * 40, "v0.1.0"), "nixpkgs": NIXPKGS("1" * 40), "x": NIXPKGS("2" * 40)},
                    {"t": "t", "nixpkgs": "nixpkgs"})
        self.assertEqual(RL.lock_changes(gone, old), [])
        self.assertEqual([n for n, _ in RL.lock_changes(old, gone)], ["x"])

    def test_move_text(self):
        self.assertEqual(C.release_move_text({"url": "https://github.com/danielnaab/tuteur.git", "tag": "v0.3.0",
                                              "signer": "daniel@person"}),
                         "release move to tuteur v0.3.0, signed by daniel@person")


@unittest.skipUnless(GIT and KEYGEN, "needs git and ssh-keygen")
class Fixture(unittest.TestCase):
    """A provider repository with release tags: v0.1.0 and v0.2.0 signed by the person key (the release signer),
    v0.3.0 by another key, v0.4.0 lightweight, and its own flake.lock and lib/default.nix at each."""

    def setUp(self):
        Env(self, GIT_INDEX_FILE=None, GIT_DIR=None, GIT_WORK_TREE=None)
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        for k in ("person", "other"):
            subprocess.run([KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", k, "-f", os.path.join(self.d, k)], check=True)
        with open(os.path.join(self.d, "person.pub")) as f:
            pub = " ".join(f.read().split()[:2])
        self.signers = os.path.join(self.d, "release_signers")
        write(self.signers, f'daniel@person namespaces="git" {pub}\n')
        self.prov = os.path.join(self.d, "prov")
        git(self.d, "init", "-q", "prov")
        git(self.prov, "config", "commit.gpgsign", "false")
        self.url = "file://" + self.prov
        self.rev = {}
        for i, (tag, key) in enumerate([("v0.1.0", "person"), ("v0.2.0", "person"), ("v0.3.0", "other"), ("v0.4.0", None)], 1):
            write(os.path.join(self.prov, "flake.lock"), lock({"nixpkgs": NIXPKGS(str(i) * 40)}, {"nixpkgs": "nixpkgs"}))
            write(os.path.join(self.prov, "lib", "default.nix"), f"{{ version = \"{tag}\"; }}\n")
            git(self.prov, "add", ".")
            git(self.prov, "commit", "-qm", tag)
            self.rev[tag] = git(self.prov, "rev-parse", "HEAD")
            if key:
                git(self.prov, "-c", "gpg.format=ssh", "-c", f"user.signingkey={os.path.join(self.d, key)}",
                    "tag", "-s", tag, "-m", tag)
            else:
                git(self.prov, "tag", tag)
        self.state = os.path.join(self.d, "state")
        os.makedirs(self.state)
        self.releases = RL.Releases(GIT, self.state, KEYGEN, self.signers)


class Signed(Fixture):
    def test_signed_by_a_release_signer(self):
        got = self.releases.signed(self.url, self.rev["v0.2.0"], "v0.2.0", "flake.lock")
        self.assertEqual((got["tag"], got["signer"]), ("v0.2.0", "daniel@person"))
        self.assertIn(b"2222222222", got["lock"])

    def test_the_tag_found_by_its_commit(self):
        self.assertEqual(self.releases.signed(self.url, self.rev["v0.1.0"])["tag"], "v0.1.0")

    def test_another_key(self):
        self.assertIn("not signed by a release signer", self.releases.signed(self.url, self.rev["v0.3.0"], "v0.3.0")["why"])

    def test_lightweight_tag(self):
        self.assertIn("why", self.releases.signed(self.url, self.rev["v0.4.0"], "v0.4.0"))
        self.assertIn("why", self.releases.signed(self.url, self.rev["v0.4.0"]))

    def test_tag_of_another_commit(self):
        self.assertIn("why", self.releases.signed(self.url, self.rev["v0.1.0"], "v0.2.0"))

    def test_not_a_release_tag(self):
        self.assertIn("not a release tag", self.releases.signed(self.url, self.rev["v0.1.0"], "main")["why"])

    def test_unreachable_fails_closed(self):
        got = self.releases.signed("file://" + os.path.join(self.d, "gone"), self.rev["v0.1.0"], "v0.1.0")
        self.assertIn("why", got)
        got = self.releases.signed("file://" + os.path.join(self.d, "gone"), self.rev["v0.1.0"])
        self.assertIn("did not answer", got["why"])

    def test_cached_offline(self):
        self.releases.signed(self.url, self.rev["v0.2.0"], "v0.2.0")
        os.rename(self.prov, self.prov + ".away")
        fresh = RL.Releases(GIT, self.state, KEYGEN, self.signers)
        self.assertEqual(fresh.signed(self.url, self.rev["v0.2.0"], "v0.2.0")["signer"], "daniel@person")
        # the signers are read each time: a key taken out of releaseSigners no longer verifies a cached tag
        write(self.signers, "")
        self.assertIn("why", RL.Releases(GIT, self.state, KEYGEN, self.signers).signed(self.url, self.rev["v0.2.0"], "v0.2.0"))

    def test_another_namespace(self):
        # a signature over the same bytes in another namespace (a file signature) is not a git one
        obj = git(self.prov, "cat-file", "tag", "v0.2.0").encode() + b"\n"
        fields, (payload, _) = RL.split_tag(obj)
        p = os.path.join(self.d, "payload")
        with open(p, "wb") as f:
            f.write(payload)
        subprocess.run([KEYGEN, "-Y", "sign", "-q", "-n", "file", "-f", os.path.join(self.d, "person"), p], check=True,
                       capture_output=True)
        with open(p + ".sig", "rb") as f:
            sig = f.read()
        self.assertIsNone(RL.verify_signature(KEYGEN, self.signers, payload, sig, self.d))
        self.assertEqual(fields["tag"], "v0.2.0")


class RepoKit(Fixture):
    """A consumer whose flake directory ws/ takes the provider as input tool (and nixpkgs as its own), granted at
    v0.1.0."""

    def setUp(self):
        super().setUp()
        self.top = os.path.join(self.d, "r")
        git(self.d, "init", "-q", "r")
        git(self.top, "config", "commit.gpgsign", "false")
        self.flake = 'inputs.tool.url = "git+{url}?ref=v0.1.0";\ninputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-25.05";\n'
        write(os.path.join(self.top, "ws", "flake.nix"), self.flake.format(url=self.url))
        self.set_lock("v0.1.0")
        write(os.path.join(self.top, "ws", "other.nix"), "{ }\n")
        os.makedirs(os.path.join(self.top, "ws", "sub"))
        git(self.top, "add", ".")
        git(self.top, "update-index", "--add", "--cacheinfo", f"160000,{self.rev['v0.1.0']},ws/sub")
        git(self.top, "commit", "-qm", "init")
        self.host = types.SimpleNamespace(git=GIT, state=self.state, machine="m", home=self.d,
                                          root={"releaseSigners": self.signers, "sshKeygen": KEYGEN})
        self.old = pot.source_tree(self.host, self.top, "ws")
        self.grants = {"grants": {"repo:x": {"requests": ["capability nix"], "digest": C.digest(["capability nix"]),
                                             "source": {"tree": self.old}}}, "machines": {}}

    def set_lock(self, tag, nixpkgs="9", own=None):
        """flake.lock with tool at TAG, tool's nixpkgs as TAG's own lock has it (or OWN), the root's nixpkgs NIXPKGS."""
        i = {"v0.1.0": "1", "v0.2.0": "2", "v0.3.0": "3", "v0.4.0": "4"}[tag]
        write(os.path.join(self.top, "ws", "flake.lock"),
              lock({"tool": node(self.url, self.rev[tag], tag, inputs={"nixpkgs": "nixpkgs_2"}),
                    "nixpkgs": NIXPKGS(nixpkgs * 40), "nixpkgs_2": NIXPKGS((own or i) * 40)},
                   {"tool": "tool", "nixpkgs": "nixpkgs"}))

    def move(self, tag="v0.2.0", flake_extra="", **kw):
        write(os.path.join(self.top, "ws", "flake.nix"), self.flake.format(url=self.url).replace("v0.1.0", tag) + flake_extra)
        self.set_lock(tag, **kw)

    def w(self, scions=()):
        w = {"id": "repo:x", "top": self.top, "flakeDir": "ws", "repoKit": {"manifest": {}},
             "source": pot.source_tree(self.host, self.top, "ws"), "scions": list(scions),
             "flakeStore": built(os.path.join(self.top, "ws"))}
        pot.narrowed(self.host, w, self.grants)
        return w

    def test_a_signed_release_move_is_accepted(self):
        self.move()
        w = self.w()
        self.assertEqual(w["sourceAccepts"], [{"tree": self.old}])
        self.assertEqual(w["releaseMoves"], [{"input": "tool", "url": self.url, "commit": self.rev["v0.2.0"], "tag": "v0.2.0",
                                              "signer": "daniel@person"}])

    def test_without_release_signers_it_asks(self):
        self.move()
        self.host.root = {}
        w = self.w()
        self.assertEqual(w["sourceAccepts"], [])
        self.assertNotIn("release", w["sourceWhy"])

    def test_another_lock_move_asks(self):
        self.move(nixpkgs="8")
        w = self.w()
        self.assertEqual(w["sourceAccepts"], [])
        self.assertIn("flake.lock input nixpkgs moved, and is no signed release's", w["sourceWhy"]["release"])

    def test_a_transitive_input_not_the_release_lock_asks(self):
        self.move(own="7")
        self.assertIn("nixpkgs_2", self.w()["sourceWhy"]["release"])

    def test_a_tag_by_another_key_asks(self):
        self.move("v0.3.0")
        w = self.w()
        self.assertEqual(w["sourceAccepts"], [])
        self.assertIn("not signed by a release signer", w["sourceWhy"]["release"])

    def test_a_branch_or_commit_pin_asks(self):
        self.move()
        with open(os.path.join(self.top, "ws", "flake.lock")) as f:
            text = f.read()
        # main is not a release tag, though v0.2.0 names the same commit: a branch pin asks
        write(os.path.join(self.top, "ws", "flake.lock"), text.replace('"ref": "v0.2.0"', '"ref": "main"'))
        self.assertIn("moved, and is no signed release's", self.w()["sourceWhy"]["release"])
        git(self.prov, "commit", "-q", "--allow-empty", "-m", "unreleased")
        write(os.path.join(self.top, "ws", "flake.lock"), text.replace(self.rev["v0.2.0"], git(self.prov, "rev-parse", "HEAD")))
        self.assertIn("flake.lock input tool", self.w()["sourceWhy"]["release"])

    def test_flake_nix_beyond_tags_asks(self):
        self.move(flake_extra="# more\n")
        self.assertIn("flake.nix", self.w()["sourceWhy"]["release"])

    def test_another_file_asks(self):
        self.move()
        write(os.path.join(self.top, "ws", "other.nix"), "{ x = 1; }\n")
        self.assertIn("other.nix", self.w()["sourceWhy"]["release"])

    def test_offline_and_uncached_asks(self):
        self.move()
        os.rename(self.prov, self.prov + ".away")
        self.assertEqual(self.w()["sourceAccepts"], [])

    def test_an_unmoved_submodules_files_as_built_are_its_gitlinks(self):
        # a flake.lock move with ws/sub checked out at its unmoved gitlink: its files are built too
        check_out(self.top, "ws/sub", self.url, self.rev["v0.1.0"])
        self.move()
        self.assertEqual(self.w()["sourceAccepts"], [{"tree": self.old}])
        write(os.path.join(self.top, "ws", "sub", "evil.nix"), "unsigned\n")
        w = self.w()
        self.assertEqual(w["sourceAccepts"], [])
        self.assertIn("sub: the submodule's files are not its gitlink's commit (evil.nix is not in the commit), and the "
                      "bundle was built from them", w["sourceWhy"]["release"])

    def test_the_copy_gone_asks(self):
        # collected since the build: never the disk instead
        self.move()
        w = {"id": "repo:x", "top": self.top, "flakeDir": "ws", "repoKit": {"manifest": {}}, "tree": "sha256-gone",
             "source": pot.source_tree(self.host, self.top, "ws"), "scions": []}
        os.makedirs(os.path.join(self.state, "cache", "kits"), exist_ok=True)
        with open(os.path.join(self.state, "cache", "kits", "sha256-gone.json"), "w") as f:
            json.dump({"out": "/x", "flake": "ws", "bundle": "pot-kits", "src": os.path.join(self.d, "collected")}, f)
        pot.narrowed(self.host, w, self.grants)
        self.assertEqual(w["sourceAccepts"], [])
        self.assertIn("the store copy the bundle was built from is gone", w["sourceWhy"]["release"])
        # an exported root has no copy: its kits were built elsewhere from a clean commit, and the disk is judged
        self.host.root["export"] = {"kits": "/x"}
        pot.narrowed(self.host, w, self.grants)
        self.assertEqual(w["sourceAccepts"], [{"tree": self.old}])

    def test_a_gitlink_release_move(self):
        check_out(self.top, "ws/sub", self.url, self.rev["v0.2.0"])
        git(self.top, "commit", "-qm", "sub")
        sc = {"path": "ws/sub", "url": self.url, "commit": self.rev["v0.2.0"], "tag": "v0.2.0", "verified": True,
              "identity": "scion:x/sub"}
        w = self.w([sc])
        self.assertEqual([m.get("submodule") for m in w["releaseMoves"]], ["ws/sub"])
        # to an unsigned tag: asks
        check_out(self.top, "ws/sub", self.url, self.rev["v0.4.0"])
        git(self.top, "commit", "-qm", "sub")
        self.assertEqual(self.w([dict(sc, commit=self.rev["v0.4.0"], tag="v0.4.0")])["sourceAccepts"], [])

    def test_a_submodule_kit(self):
        self.grants["grants"]["scion:x/sub"] = {"requests": ["capability nix"], "digest": C.digest(["capability nix"]),
                                                "source": {"commit": self.rev["v0.1.0"], "tag": "v0.1.0"}}
        sc = {"path": "ws/sub", "url": self.url, "commit": self.rev["v0.2.0"], "tag": "v0.2.0", "verified": True,
              "identity": "scion:x/sub"}
        self.w([sc])
        self.assertEqual(sc["sourceAccepts"], [{"commit": self.rev["v0.1.0"], "tag": "v0.1.0"}])
        self.assertEqual(sc["releaseMoves"][0]["signer"], "daniel@person")
        sc3 = dict(sc, commit=self.rev["v0.3.0"], tag="v0.3.0")
        self.w([sc3])
        self.assertEqual(sc3["sourceAccepts"], [])



class StagedGitlink(Fixture):
    """A gitlink move before its commit (after 0.11.0). A consumer whose flake directory ws/ holds the provider as a
    submodule (ws/sub, checked out at v0.1.0, granted there); its scions as pot reads them (scions_of: .gitmodules
    and gitlinks at HEAD). In a pre-commit hook the tree is the index's, so the moved gitlink is the one being
    committed, never HEAD's gitlink; the submodule's files on disk (what the bundle is built from) must be that
    commit's tree, its objects each checked against its id."""

    def setUp(self):
        super().setUp()
        self.top = os.path.join(self.d, "r")
        git(self.d, "init", "-q", "r")
        git(self.top, "config", "commit.gpgsign", "false")
        write(os.path.join(self.top, "ws", "flake.nix"), "{ outputs = _: { }; }\n")
        git(self.top, "-c", "protocol.file.allow=always", "submodule", "add", "-q", self.url, "ws/sub")
        self.sub = os.path.join(self.top, "ws", "sub")
        git(self.sub, "checkout", "-q", self.rev["v0.1.0"])
        git(self.top, "add", ".")
        git(self.top, "commit", "-qm", "init")
        self.host = types.SimpleNamespace(git=GIT, state=self.state, machine="m", home=self.d,
                                          root={"releaseSigners": self.signers, "sshKeygen": KEYGEN})
        self.old = pot.source_tree(self.host, self.top, "ws")
        self.grants = {"grants": {"repo:x": {"requests": ["capability nix"], "digest": C.digest(["capability nix"]),
                                             "source": {"tree": self.old}}}, "machines": {}}

    def checkout(self, tag, stage=True):
        git(self.sub, "checkout", "-q", self.rev[tag])
        if stage:
            git(self.top, "add", "ws/sub")

    def hook(self):
        """As git runs a pre-commit hook: the index git gives it."""
        Env(self, GIT_INDEX_FILE=os.path.join(self.top, ".git", "index"))

    def w(self, clone=None):
        at = clone or self.top
        w = {"id": "repo:x", "top": self.top, "flakeDir": "ws", "repoKit": {"manifest": {}},
             "source": pot.source_tree(self.host, at, "ws", worktree=not clone), "scions": pot.scions_of(self.host, at),
             "flakeStore": built(os.path.join(at, "ws"))}
        if clone:
            w["clone"] = clone
        pot.narrowed(self.host, w, self.grants)
        return w

    def accepted(self, tag):
        w = self.w()
        self.assertEqual(w["sourceAccepts"], [{"tree": self.old}], (w.get("sourceWhy") or {}).get("release"))
        self.assertEqual(w["releaseMoves"], [{"submodule": "ws/sub", "url": self.url, "commit": self.rev[tag], "tag": tag,
                                              "signer": "daniel@person"}])

    def asks(self, why):
        w = self.w()
        self.assertEqual(w["sourceAccepts"], [])
        self.assertIn(why, w["sourceWhy"]["release"])

    def test_staged_in_a_commit_hook(self):
        self.checkout("v0.2.0")
        self.hook()
        self.accepted("v0.2.0")

    def test_before_the_commit_unstaged(self):
        # the tree is the next commit's (git add -u takes the checked-out submodule's commit)
        self.checkout("v0.2.0", stage=False)
        self.accepted("v0.2.0")

    def test_after_the_commit(self):
        self.checkout("v0.2.0")
        git(self.top, "commit", "-qm", "sub")
        self.accepted("v0.2.0")

    def test_staged_but_not_checked_out_asks(self):
        # the gitlink committed is a signed release, but the bundle is built from the submodule on disk
        git(self.top, "update-index", "--cacheinfo", f"160000,{self.rev['v0.2.0']},ws/sub")
        self.hook()
        self.asks("sub: the submodule's files are not its gitlink's commit")

    def test_checked_out_but_another_gitlink_staged_asks(self):
        self.checkout("v0.2.0")
        git(self.sub, "checkout", "-q", self.rev["v0.1.0"])
        self.hook()
        self.asks("sub: the submodule's files are not its gitlink's commit")

    def test_staged_to_a_tag_by_another_key_asks(self):
        self.checkout("v0.3.0")
        self.hook()
        self.asks("not signed by a release signer")

    def test_staged_to_a_lightweight_tag_asks(self):
        self.checkout("v0.4.0")
        self.hook()
        self.assertEqual(self.w()["sourceAccepts"], [])

    # ---- the submodule's files on disk, not its HEAD (review of #29)

    def test_an_added_file_asks(self):
        self.checkout("v0.2.0")
        write(os.path.join(self.sub, "evil.nix"), "unsigned\n")
        self.hook()
        self.asks("sub: the submodule's files are not its gitlink's commit (evil.nix is not in the commit)")

    def test_an_added_file_in_a_new_folder_asks(self):
        self.checkout("v0.2.0")
        write(os.path.join(self.sub, "extra", "evil.nix"), "unsigned\n")
        self.hook()
        self.asks("(extra is not in the commit)")
        os.unlink(os.path.join(self.sub, "extra", "evil.nix"))
        write(os.path.join(self.sub, "lib", "evil.nix"), "unsigned\n")
        self.asks("(lib/evil.nix is not in the commit)")

    def test_an_empty_folder_is_no_code(self):
        self.checkout("v0.2.0")
        os.makedirs(os.path.join(self.sub, "empty", "deeper"))
        self.hook()
        self.accepted("v0.2.0")

    def test_a_modified_file_asks(self):
        self.checkout("v0.2.0")
        write(os.path.join(self.sub, "flake.lock"), "tampered\n")
        self.hook()
        self.asks("(flake.lock differs)")

    def test_an_executable_bit_asks(self):
        self.checkout("v0.2.0")
        os.chmod(os.path.join(self.sub, "flake.lock"), 0o755)
        self.hook()
        self.asks("(flake.lock differs in its executable bit)")

    def test_a_file_made_a_link_asks(self):
        self.checkout("v0.2.0")
        os.unlink(os.path.join(self.sub, "flake.lock"))
        os.symlink("/etc/hostname", os.path.join(self.sub, "flake.lock"))
        self.hook()
        self.asks("(flake.lock is not a regular file)")

    def test_head_rewritten_with_its_objects_absent_asks(self):
        # a repository of its own whose HEAD names the signed commit, its objects absent, other files on disk
        self.checkout("v0.2.0")
        shutil.rmtree(self.sub)
        os.makedirs(self.sub)
        git(self.sub, "init", "-q")
        write(os.path.join(self.sub, ".git", "HEAD"), self.rev["v0.2.0"] + "\n")
        write(os.path.join(self.sub, "anything"), "unsigned\n")
        self.hook()
        self.asks(f"(its commit {self.rev['v0.2.0'][:12]} is not in its repository as that commit)")

    def test_a_forged_loose_object_asks(self):
        # git trusts a loose object's file name: an object file at the signed commit's id that holds another commit
        self.checkout("v0.2.0")
        shutil.rmtree(self.sub)
        os.makedirs(self.sub)
        git(self.sub, "init", "-q")
        write(os.path.join(self.sub, "anything"), "unsigned\n")
        git(self.sub, "add", ".")
        tree = git(self.sub, "write-tree")
        body = f"tree {tree}\nauthor a <a> 0 +0000\ncommitter a <a> 0 +0000\n\nforged\n".encode()
        rev = self.rev["v0.2.0"]
        f = os.path.join(self.sub, ".git", "objects", rev[:2], rev[2:])
        os.makedirs(os.path.dirname(f), exist_ok=True)
        with open(f, "wb") as fh:
            fh.write(zlib.compress(b"commit %d\0" % len(body) + body))
        write(os.path.join(self.sub, ".git", "HEAD"), rev + "\n")
        self.assertIn(b"forged", subprocess.run([GIT, "-C", self.sub, "cat-file", "commit", rev], capture_output=True).stdout)
        self.hook()
        self.asks(f"(its commit {rev[:12]} is not in its repository as that commit)")

    def test_a_replace_ref_asks(self):
        # v0.2.0 replaced by v0.4.0's commit, then checked out: HEAD and submodule status both say v0.2.0
        self.checkout("v0.2.0")
        git(self.sub, "replace", self.rev["v0.2.0"], self.rev["v0.4.0"])
        git(self.sub, "checkout", "-q", "-f", self.rev["v0.2.0"])
        self.assertEqual(git(self.sub, "rev-parse", "HEAD"), self.rev["v0.2.0"])
        self.hook()
        self.asks("(flake.lock differs)")

    def test_a_symbolic_link_for_the_submodule_asks(self):
        # a checkout of the signed commit elsewhere, linked in: the realpath check (a path: build copies the link)
        self.checkout("v0.2.0")
        other = os.path.join(self.d, "elsewhere")
        git(self.d, "clone", "-q", self.url, "elsewhere")
        git(other, "checkout", "-q", self.rev["v0.2.0"])
        shutil.rmtree(self.sub)
        os.symlink(other, self.sub)
        self.hook()
        self.asks("(its folder is a symbolic link, or under one)")

    def test_an_empty_folder_for_the_submodule_reads_nothing_of_the_superprojects(self):
        # no .git in the folder: git -C there would find the superproject, whose objects never stand in for the files
        git(self.top, "submodule", "deinit", "-q", "-f", "ws/sub")
        git(self.top, "update-index", "--cacheinfo", f"160000,{self.rev['v0.2.0']},ws/sub")
        self.hook()
        self.asks("(its commit")

    def test_the_hooks_git_variables_are_not_the_submodules(self):
        # git commit can give its hook GIT_DIR (the superproject's): the submodule's objects are its own
        self.checkout("v0.2.0")
        self.hook()
        os.environ["GIT_DIR"] = os.path.join(self.top, ".git")
        self.addCleanup(os.environ.pop, "GIT_DIR", None)
        self.assertIsNone(pot.submodule_why(GIT, self.top, "ws/sub", self.rev["v0.2.0"]))
        with mock.patch.object(pot, "GIT_HOOK_VARS", ()):
            self.assertIn("is not in its repository", pot.submodule_why(GIT, self.top, "ws/sub", self.rev["v0.2.0"]))

    def test_after_the_commit_a_modified_file_asks(self):
        self.checkout("v0.2.0")
        git(self.top, "commit", "-qm", "sub")
        write(os.path.join(self.sub, "evil.nix"), "unsigned\n")
        self.asks("(evil.nix is not in the commit)")

    def test_in_a_clone(self):
        self.checkout("v0.2.0")
        git(self.top, "commit", "-qm", "sub")
        clone = os.path.join(self.d, "clone")
        git(self.d, "clone", "-q", self.top, "clone")
        git(clone, "-c", "protocol.file.allow=always", "submodule", "update", "-q", "--init")
        self.assertEqual(self.w(clone)["sourceAccepts"], [{"tree": self.old}])
        write(os.path.join(clone, "ws", "sub", "evil.nix"), "unsigned\n")
        w = self.w(clone)
        self.assertEqual(w["sourceAccepts"], [])
        self.assertIn("(evil.nix is not in the commit)", w["sourceWhy"]["release"])

    def test_gitmodules_url_staged_apart_from_heads(self):
        # .gitmodules is outside the flake directory: the move is judged at HEAD's URL, staged changes to it not read;
        # the files on disk are the signed commit's either way. After the commit, a grant's tree that predates it is
        # judged at the new URL.
        self.checkout("v0.2.0")
        git(self.top, "config", "-f", ".gitmodules", "submodule.ws/sub.url", "file:///nowhere")
        git(self.top, "add", ".gitmodules")
        self.hook()
        self.accepted("v0.2.0")
        git(self.top, "commit", "-qm", "sub elsewhere")
        Env(self, GIT_INDEX_FILE=None)
        w = self.w()
        self.assertEqual(w["sourceAccepts"], [])
        self.assertIn("file:///nowhere", w["sourceWhy"]["release"])

    def test_the_bundle_key_follows_the_submodules_files(self):
        # status says "modified" for any change in a submodule: the key must not stay the same across two of them
        self.checkout("v0.2.0")
        clean = pot.tree_hash(self.host, self.top, "ws")
        write(os.path.join(self.sub, "evil.nix"), "one\n")
        one = pot.tree_hash(self.host, self.top, "ws")
        write(os.path.join(self.sub, "evil.nix"), "two\n")
        two = pot.tree_hash(self.host, self.top, "ws")
        os.unlink(os.path.join(self.sub, "evil.nix"))
        write(os.path.join(self.sub, "flake.lock"), "x\n")
        git(self.sub, "checkout", "-q", "--", "flake.lock")
        back = pot.tree_hash(self.host, self.top, "ws")
        self.assertEqual(len({clean, one, two, back}), 4)
        self.assertEqual(back, pot.tree_hash(self.host, self.top, "ws"))

    def test_a_deleted_folder_asks(self):
        # a folder of the signed tree is code too: only a nested submodule's may be absent (not checked out)
        self.checkout("v0.2.0")
        shutil.rmtree(os.path.join(self.sub, "lib"))
        self.hook()
        self.asks("(lib is missing)")

    def test_an_unreadable_folder_asks(self):
        self.checkout("v0.2.0")
        d = os.path.join(self.sub, "hid")
        write(os.path.join(d, "evil.nix"), "unsigned\n")
        os.chmod(d, 0)
        self.addCleanup(os.chmod, d, 0o755)
        if os.access(d, os.R_OK):
            self.skipTest("runs as root")
        self.assertTrue(pot.has_files(d))
        self.hook()
        os.chmod(d, 0o755)
        store = self.store_copy()
        os.chmod(os.path.join(store, "sub", "hid"), 0)
        self.addCleanup(os.chmod, os.path.join(store, "sub", "hid"), 0o755)
        os.chmod(d, 0)
        self.assertIn("(hid is not in the commit)", self.w_built(store)["sourceWhy"]["release"])
        # nor is the bundle key one a cached bundle could have
        self.assertNotEqual(pot.stat_digest(self.sub), pot.stat_digest(self.sub))

    def test_a_fifo_asks(self):
        self.checkout("v0.2.0")
        store = self.store_copy()
        os.mkfifo(os.path.join(store, "sub", "pipe"))
        self.hook()
        self.assertIn("(pipe is not in the commit)", self.w_built(store)["sourceWhy"]["release"])

    def store_copy(self, name="store"):
        """The flake directory as nix copies a path: flake (links kept, .git files too)."""
        dst = os.path.join(self.d, name)
        shutil.copytree(os.path.join(self.top, "ws"), dst, symlinks=True)
        return dst

    def w_built(self, store):
        w = {"id": "repo:x", "top": self.top, "flakeDir": "ws", "repoKit": {"manifest": {}}, "flakeStore": store,
             "source": pot.source_tree(self.host, self.top, "ws"), "scions": pot.scions_of(self.host, self.top)}
        pot.narrowed(self.host, w, self.grants)
        return w

    def test_the_files_the_bundle_was_built_from_are_judged(self):
        # unsigned bytes copied for the build, the signed ones back on disk before the check: the copy is judged
        self.checkout("v0.2.0")
        write(os.path.join(self.sub, "lib", "default.nix"), "unsigned\n")
        store = self.store_copy()
        git(self.sub, "checkout", "-q", "--", "lib")
        self.hook()
        w = self.w_built(store)
        self.assertEqual(w["sourceAccepts"], [])
        self.assertIn("(lib/default.nix differs)", w["sourceWhy"]["release"])
        # and the other way: the copy is the signed tree, whatever the disk holds after it
        store = self.store_copy("store2")
        write(os.path.join(self.sub, "evil.nix"), "unsigned\n")
        self.assertEqual(self.w_built(store)["sourceAccepts"], [{"tree": self.old}])

    def test_a_tracked_file_built_apart_from_the_tree_asks(self):
        # in a commit's hook: flake.nix changed on disk, not staged; the bundle was built from the disk
        self.checkout("v0.2.0")
        write(os.path.join(self.top, "ws", "flake.nix"), "{ outputs = _: { evil = 1; }; }\n")
        store = self.store_copy()
        self.hook()
        w = self.w_built(store)
        self.assertEqual(w["sourceAccepts"], [])
        self.assertIn("flake.nix, as the bundle was built from it, is not the tree's", w["sourceWhy"]["release"])
        # untracked files are no part of a source, built or not
        git(self.top, "checkout", "-q", "--", "ws/flake.nix")
        write(os.path.join(self.top, "ws", "notes.txt"), "untracked\n")
        self.assertEqual(self.w_built(self.store_copy("store2"))["sourceAccepts"], [{"tree": self.old}])

    def test_the_copy_is_found_by_the_bundles_cache_entry(self):
        # production: the copy is never in the facts (launch.json/1 carries them); the kits cache names it by the key
        self.checkout("v0.2.0")
        write(os.path.join(self.sub, "evil.nix"), "unsigned\n")
        store = self.store_copy()
        os.unlink(os.path.join(self.sub, "evil.nix"))
        os.makedirs(os.path.join(self.state, "cache", "kits"))
        with open(os.path.join(self.state, "cache", "kits", "sha256-k.json"), "w") as f:
            json.dump({"out": "/x", "flake": "ws", "bundle": "pot-kits", "src": store}, f)
        self.hook()
        w = {"id": "repo:x", "top": self.top, "flakeDir": "ws", "repoKit": {"manifest": {}}, "tree": "sha256-k",
             "source": pot.source_tree(self.host, self.top, "ws"), "scions": pot.scions_of(self.host, self.top)}
        self.assertEqual(pot.flake_store(self.host, w), store)
        pot.narrowed(self.host, w, self.grants)
        self.assertIn("(evil.nix is not in the commit)", w["sourceWhy"]["release"])

    def test_a_link_in_the_copy_for_the_submodule_asks(self):
        self.checkout("v0.2.0")
        store = self.store_copy()
        shutil.rmtree(os.path.join(store, "sub"))
        os.symlink(self.sub, os.path.join(store, "sub"))
        self.hook()
        self.assertIn("(its folder is not a folder)", self.w_built(store)["sourceWhy"]["release"])

    def test_git_commit_runs_the_hook(self):
        """git commit itself: a pre-commit hook that decides as a hook command's start does (scions_of, source_tree,
        narrowed), and fails the commit when the grant would not hold (pot's 125)."""
        out, cfg = os.path.join(self.d, "hook-why"), os.path.join(self.d, "hook.json")
        with open(cfg, "w") as f:
            json.dump({"top": self.top, "state": self.state, "signers": self.signers, "keygen": KEYGEN, "git": GIT,
                       "grants": self.grants, "out": out}, f)
        code = os.path.join(self.d, "hook.py")
        write(code, f"""import json, os, shutil, sys, tempfile, types
sys.path.insert(0, {os.path.dirname(os.path.abspath(pot.__file__))!r})
import pot
c = json.load(open({cfg!r}))
host = types.SimpleNamespace(git=c["git"], state=c["state"], machine="m", home="/",
                             root={{"releaseSigners": c["signers"], "sshKeygen": c["keygen"]}})
w = {{"id": "repo:x", "top": c["top"], "flakeDir": "ws", "repoKit": {{"manifest": {{}}}},
     "source": pot.source_tree(host, c["top"], "ws"), "scions": pot.scions_of(host, c["top"])}}
w["flakeStore"] = os.path.join(tempfile.mkdtemp(), "source")
shutil.copytree(os.path.join(c["top"], "ws"), w["flakeStore"], symlinks=True)
pot.narrowed(host, w, c["grants"])
open(c["out"], "w").write((w.get("sourceWhy") or {{}}).get("release") or "accepted")
sys.exit(0 if w["sourceAccepts"] else 125)
""")
        write(os.path.join(self.top, ".git", "hooks", "pre-commit"), f"#!/bin/sh\nexec {sys.executable} -I {code}\n")
        os.chmod(os.path.join(self.top, ".git", "hooks", "pre-commit"), 0o755)
        # a signed release staged with the submodule still checked out at the old one fails the commit
        git(self.top, "update-index", "--cacheinfo", f"160000,{self.rev['v0.2.0']},ws/sub")
        with self.assertRaises(subprocess.CalledProcessError):
            git(self.top, "commit", "-qm", "sub v0.2.0")
        with open(out) as f:
            self.assertEqual(f.read(), "sub: the submodule's files are not its gitlink's commit (flake.lock differs)")
        # checked out there too: the commit is made (0.11.0 and earlier: "the gitlink is not the committed submodule")
        self.checkout("v0.2.0")
        git(self.top, "commit", "-qm", "sub v0.2.0")
        with open(out) as f:
            self.assertEqual(f.read(), "accepted")
        self.assertEqual(git(self.top, "rev-parse", "HEAD:ws/sub"), self.rev["v0.2.0"])

    def test_a_submodule_not_checked_out_asks(self):
        git(self.top, "submodule", "deinit", "-q", "-f", "ws/sub")
        git(self.top, "update-index", "--cacheinfo", f"160000,{self.rev['v0.2.0']},ws/sub")
        self.hook()
        self.asks("sub: the submodule's files are not its gitlink's commit")


class Composed(unittest.TestCase):
    """compose: a source held by release moves is a match with its moves (the run record's start kits and pot
    explain); requests that grow still ask."""

    MOVE = {"input": "graft", "url": "https://github.com/danielnaab/tuteur.git", "commit": "c" * 40, "tag": "v0.3.0",
            "signer": "daniel@person"}

    def report(self, accepts, moves, extra_request=False):
        kit = copy.deepcopy(T.REPO_KIT)
        if extra_request:
            kit["requests"]["network"] = ["more.example"]
        real = C.compose

        def patched(inp):
            inp["workspace"][0].update({"sourceAccepts": accepts, "releaseMoves": moves, "source": "t2"})
            return real(inp)
        with mock.patch.object(T, "REPO_KIT", kit), mock.patch.object(C, "compose", patched):
            g = T.granted("root:claude-code@flexion-bedrock", "root:daniel")
            C.write_grant(g, "repo:platform-vm:2222/daniel/flexion-assistant", ["capability nix"], {"tree": "t"}, "m1", "today", False)
            policy, rep = T.compose("flexion-bedrock", g)
        return policy, rep, next(k for k in rep["kits"] if k["kind"] == "repo")

    def test_accepted(self):
        policy, rep, st = self.report([{"tree": "t"}], [self.MOVE])
        self.assertEqual((st["status"], st["accepted"]), ("match", [self.MOVE]))
        self.assertIn("accepted   release move to tuteur v0.3.0, signed by daniel@person (flexion-assistant)",
                      C.explain_text(policy, rep, T.ROOT))

    def test_not_accepted(self):
        _, _, st = self.report([], [])
        self.assertEqual(st["status"], "source")
        self.assertNotIn("accepted", st)

    def test_grown_still_asks(self):
        _, _, st = self.report([{"tree": "t"}], [self.MOVE], extra_request=True)
        self.assertEqual(st["status"], "grown")
        self.assertNotIn("accepted", st)


if __name__ == "__main__":
    unittest.main()
