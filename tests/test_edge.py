"""0.8.0: edge moves, pin moves to signed commits on a provider's branch. With the root's edgeSigners (an
allowed_signers file) and edge (which consumer may follow which provider's branch), a repo kit whose source changed
only by moving pins to commits that are on the paired branch and whose commit objects an edge signer signed keeps its
grant; anything else asks, as before, and so does every change with no edgeSigners or no pairing. The branch comes
from each provider's URL into pot's state; a fetch that fails asks. Throwaway SSH keys, made here. Run with the other
unit tests (pot-unit), on any system with git and ssh-keygen."""
import copy
import os
import shutil
import subprocess
import tempfile
import types
import unittest
from unittest import mock

import compose as C
import pot
import releases as RL
import test_output as T
from test_v060 import KEYGEN, NIXPKGS, built, check_out, lock, node, write
from test_v2210 import GIT, Env, git

CONSUMER = "forge.example/daniel/consumer"


@unittest.skipUnless(GIT and KEYGEN, "needs git and ssh-keygen")
class Fixture(unittest.TestCase):
    """A provider whose main holds c0 and c1 (signed by edge signers: the person and agent keys), c2 (another key)
    and c3 (unsigned); a side branch holds s1 (the person's, not on main). v0.1.0 (c0) and v0.2.0 (c1) are release
    tags the person signed. Each commit has its own flake.lock (nixpkgs 1, 2, 3, 4; s1: 5)."""

    def setUp(self):
        Env(self, GIT_INDEX_FILE=None, GIT_DIR=None, GIT_WORK_TREE=None)
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        pubs = {}
        for k in ("person", "agent", "other"):
            subprocess.run([KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", k, "-f", os.path.join(self.d, k)], check=True)
            with open(os.path.join(self.d, k + ".pub")) as f:
                pubs[k] = " ".join(f.read().split()[:2])
        self.edge_signers = os.path.join(self.d, "edge_signers")
        write(self.edge_signers, f'daniel@person namespaces="git" {pubs["person"]}\n'
                                 f'agent@host namespaces="git" {pubs["agent"]}\n')
        self.release_signers = os.path.join(self.d, "release_signers")
        write(self.release_signers, f'daniel@person namespaces="git" {pubs["person"]}\n')
        self.prov = os.path.join(self.d, "prov")
        git(self.d, "init", "-q", "-b", "main", "prov")
        git(self.prov, "config", "commit.gpgsign", "false")
        self.url = "file://" + self.prov
        self.rev = {}
        for i, (name, key) in enumerate([("c0", "person"), ("c1", "agent"), ("c2", "other"), ("c3", None)], 1):
            self.commit(name, key, str(i))
        for tag, c in (("v0.1.0", "c0"), ("v0.2.0", "c1")):
            git(self.prov, "-c", "gpg.format=ssh", "-c", f"user.signingkey={os.path.join(self.d, 'person')}",
                "tag", "-s", tag, "-m", tag, self.rev[c])
        git(self.prov, "checkout", "-q", "-b", "side", self.rev["c1"])
        self.commit("s1", "person", "5")
        git(self.prov, "checkout", "-q", "main")
        self.state = os.path.join(self.d, "state")
        os.makedirs(self.state)

    def commit(self, name, key, i):
        write(os.path.join(self.prov, "flake.lock"), lock({"nixpkgs": NIXPKGS(i * 40)}, {"nixpkgs": "nixpkgs"}))
        git(self.prov, "add", ".")
        sign = ["-c", "gpg.format=ssh", "-c", f"user.signingkey={os.path.join(self.d, key)}"] if key else []
        git(self.prov, *sign, "commit", "-q", *(["-S"] if key else []), "-m", name)
        self.rev[name] = git(self.prov, "rev-parse", "HEAD")


class Edges(Fixture):
    def setUp(self):
        super().setUp()
        self.edges = RL.Edges(GIT, self.state, KEYGEN, self.edge_signers)

    def test_signed_on_the_branch(self):
        got = self.edges.signed(self.url, self.rev["c1"], "main", "flake.lock")
        self.assertEqual(got["signer"], "agent@host")
        self.assertIn(b"2222222222", got["lock"])

    def test_unsigned(self):
        self.assertIn("no SSH signature", self.edges.signed(self.url, self.rev["c3"], "main")["why"])

    def test_another_key(self):
        self.assertIn("not signed by an edge signer", self.edges.signed(self.url, self.rev["c2"], "main")["why"])

    def test_not_on_the_branch(self):
        self.assertIn("not on main", self.edges.signed(self.url, self.rev["s1"], "main")["why"])
        self.assertEqual(self.edges.signed(self.url, self.rev["s1"], "side")["signer"], "daniel@person")

    def test_not_a_branch_name(self):
        for b in ("-x", "a..b", "", "main.lock", "a b"):
            self.assertIn("why", self.edges.signed(self.url, self.rev["c1"], b))
        self.assertIn("why", self.edges.signed(self.url, "c1", "main"))

    def test_unreachable_fails_closed(self):
        self.assertIn("why", self.edges.signed("file://" + os.path.join(self.d, "gone"), self.rev["c1"], "main"))

    def test_cached_offline(self):
        self.edges.signed(self.url, self.rev["c1"], "main")
        os.rename(self.prov, self.prov + ".away")
        self.assertEqual(RL.Edges(GIT, self.state, KEYGEN, self.edge_signers).signed(self.url, self.rev["c1"], "main")["signer"],
                         "agent@host")
        # the signers are read each time
        write(self.edge_signers, "")
        self.assertIn("why", RL.Edges(GIT, self.state, KEYGEN, self.edge_signers).signed(self.url, self.rev["c1"], "main"))

    def test_split_commit(self):
        obj = subprocess.run([GIT, "-C", self.prov, "cat-file", "commit", self.rev["c1"]], capture_output=True).stdout
        payload, sig = RL.split_commit(obj)
        self.assertNotIn(b"gpgsig", payload)
        self.assertTrue(sig.startswith(RL.SIG_START))
        self.assertTrue(payload.endswith(b"\n\nc1\n"))
        unsigned = subprocess.run([GIT, "-C", self.prov, "cat-file", "commit", self.rev["c3"]], capture_output=True).stdout
        self.assertIsNone(RL.split_commit(unsigned))


class RepoKit(Fixture):
    """A consumer (forge.example/daniel/consumer) whose flake directory ws/ follows the provider's main as input tool
    and takes it at a release as input lib, granted with tool at c0 and lib at v0.1.0; the root pairs it with the
    provider's main."""

    def setUp(self):
        super().setUp()
        self.top = os.path.join(self.d, "r")
        git(self.d, "init", "-q", "r")
        git(self.top, "config", "commit.gpgsign", "false")
        self.flake = ('inputs.tool.url = "git+{url}?ref=main";\ninputs.lib.url = "git+{url}?ref=v0.1.0";\n'
                      'inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-25.05";\n')
        write(os.path.join(self.top, "ws", "flake.nix"), self.flake.format(url=self.url))
        self.set_lock("c0")
        write(os.path.join(self.top, "ws", "other.nix"), "{ }\n")
        os.makedirs(os.path.join(self.top, "ws", "sub"))
        git(self.top, "add", ".")
        git(self.top, "update-index", "--add", "--cacheinfo", f"160000,{self.rev['c0']},ws/sub")
        git(self.top, "commit", "-qm", "init")
        self.host = types.SimpleNamespace(git=GIT, state=self.state, machine="m", home=self.d,
                                          root={"edgeSigners": self.edge_signers, "sshKeygen": KEYGEN,
                                                "edge": {CONSUMER: [{"url": self.url, "branch": "main"}]}})
        self.old = pot.source_tree(self.host, self.top, "ws")
        self.grants = {"grants": {"repo:" + CONSUMER: {"requests": ["capability nix"], "digest": C.digest(["capability nix"]),
                                                       "source": {"tree": self.old}}}, "machines": {}}

    OWN = {"c0": "1", "c1": "2", "c2": "3", "c3": "4", "s1": "5"}

    def set_lock(self, c, ref="main", own=None, lib="v0.1.0"):
        """flake.lock with tool at commit C (original.ref REF), its nixpkgs as C's own lock has it (or OWN), and lib
        at the release LIB."""
        t = node(self.url, self.rev[c], ref, inputs={"nixpkgs": "nixpkgs_2"})
        if ref is None:
            del t["original"]["ref"]
        write(os.path.join(self.top, "ws", "flake.lock"),
              lock({"tool": t, "lib": node(self.url, self.rev[{"v0.1.0": "c0", "v0.2.0": "c1"}[lib]], lib),
                    "nixpkgs": NIXPKGS("9" * 40), "nixpkgs_2": NIXPKGS((own or self.OWN[c]) * 40)},
                   {"tool": "tool", "lib": "lib", "nixpkgs": "nixpkgs"}))

    def w(self, scions=()):
        w = {"id": "repo:" + CONSUMER, "top": self.top, "flakeDir": "ws", "repoKit": {"manifest": {}},
             "source": pot.source_tree(self.host, self.top, "ws"), "scions": list(scions),
             "flakeStore": built(os.path.join(self.top, "ws"))}
        pot.narrowed(self.host, w, self.grants)
        return w

    def asks(self, why=None):
        w = self.w()
        self.assertEqual(w["sourceAccepts"], [])
        if why is not None:
            self.assertIn(why, w["sourceWhy"]["release"])
        return w

    def test_a_signed_commit_on_the_branch_is_accepted(self):
        self.set_lock("c1")
        w = self.w()
        self.assertEqual(w["sourceAccepts"], [{"tree": self.old}])
        self.assertEqual(w["releaseMoves"], [{"input": "tool", "url": self.url, "commit": self.rev["c1"], "branch": "main",
                                              "signer": "agent@host"}])

    def test_an_unsigned_commit_asks(self):
        self.set_lock("c3")
        self.asks("no SSH signature")

    def test_a_commit_by_another_key_asks(self):
        self.set_lock("c2")
        self.asks("not signed by an edge signer")

    def test_a_commit_not_on_the_branch_asks(self):
        self.set_lock("s1")
        self.asks("not on main")

    def test_a_consumer_not_listed_asks(self):
        self.set_lock("c1")
        self.host.root["edge"] = {"forge.example/daniel/another": [{"url": self.url, "branch": "main"}]}
        w = self.asks()
        self.assertNotIn("release", w["sourceWhy"])
        # a repository cannot list itself: only the root's edge is read
        self.host.root["edge"] = {}
        self.asks()

    def test_a_provider_not_listed_asks(self):
        self.set_lock("c1")
        self.host.root["edge"] = {CONSUMER: [{"url": "file://" + os.path.join(self.d, "elsewhere"), "branch": "main"}]}
        self.asks("moved, and is no signed release's or edge commit's")

    def test_another_branch_asks(self):
        self.set_lock("c1", ref="side")
        self.asks("moved, and is no signed release")
        self.set_lock("c1")
        self.host.root["edge"] = {CONSUMER: [{"url": self.url, "branch": "side"}]}
        self.asks("moved, and is no signed release")

    def test_no_ref_asks(self):
        # an input with no ref follows the provider's default branch, which the provider chooses: strict, it asks
        self.set_lock("c1", ref=None)
        self.asks("moved, and is no signed release")

    def test_flake_nix_changed_asks(self):
        self.set_lock("c1")
        write(os.path.join(self.top, "ws", "flake.nix"), self.flake.format(url=self.url) + "# more\n")
        self.asks("flake.nix")

    def test_flake_nix_tag_literal_with_edge_moves_alone_asks(self):
        # a tag literal moves only with a release: an edge-only move keeps flake.nix byte for byte
        self.set_lock("c1")
        write(os.path.join(self.top, "ws", "flake.nix"), self.flake.format(url=self.url).replace("v0.1.0", "v0.2.0"))
        self.asks("flake.nix")

    def test_a_transitive_input_not_the_commits_lock_asks(self):
        self.set_lock("c1", own="7")
        self.asks("nixpkgs_2")

    def test_another_lock_move_asks(self):
        self.set_lock("c1")
        with open(os.path.join(self.top, "ws", "flake.lock")) as f:
            text = f.read()
        write(os.path.join(self.top, "ws", "flake.lock"), text.replace("9" * 40, "8" * 40))
        self.asks("flake.lock input nixpkgs")

    def test_without_edge_signers_it_asks(self):
        self.set_lock("c1")
        del self.host.root["edgeSigners"]
        w = self.asks()
        self.assertNotIn("release", w["sourceWhy"])

    def test_release_signers_are_not_edge_signers(self):
        # releaseSigners alone never accept a commit on a branch
        self.set_lock("c1")
        self.host.root = {"releaseSigners": self.release_signers, "sshKeygen": KEYGEN,
                          "edge": self.host.root["edge"]}
        self.asks("moved, and is no signed release")

    def test_offline_and_uncached_asks(self):
        self.set_lock("c1")
        os.rename(self.prov, self.prov + ".away")
        self.asks()

    def test_release_and_edge_moves_mixed(self):
        self.host.root["releaseSigners"] = self.release_signers
        self.set_lock("c1", lib="v0.2.0")
        write(os.path.join(self.top, "ws", "flake.nix"), self.flake.format(url=self.url).replace("v0.1.0", "v0.2.0"))
        w = self.w()
        self.assertEqual(w["sourceAccepts"], [{"tree": self.old}])
        self.assertEqual(sorted((m["input"], m.get("tag"), m.get("branch")) for m in w["releaseMoves"]),
                         [("lib", "v0.2.0", None), ("tool", None, "main")])

    def test_a_gitlink_edge_move(self):
        check_out(self.top, "ws/sub", self.url, self.rev["c1"])
        git(self.top, "commit", "-qm", "sub")
        sc = {"path": "ws/sub", "url": self.url, "commit": self.rev["c1"], "tag": None, "verified": False,
              "identity": "git:" + self.url}
        w = self.w([sc])
        self.assertEqual(w["releaseMoves"], [{"submodule": "ws/sub", "url": self.url, "commit": self.rev["c1"],
                                              "branch": "main", "signer": "agent@host"}])
        # a submodule kit is still verified by release tags alone: an edge gitlink leaves its kit unverified
        self.assertEqual(sc["sourceAccepts"], [])

    def test_a_gitlink_edge_move_staged_in_a_commit_hook(self):
        # before its commit: HEAD's gitlink (the scion as scions_of reads it) is still c0
        check_out(self.top, "ws/sub", self.url, self.rev["c1"])
        Env(self, GIT_INDEX_FILE=os.path.join(self.top, ".git", "index"))
        sc = {"path": "ws/sub", "url": self.url, "commit": self.rev["c0"], "tag": "v0.1.0", "verified": True,
              "identity": "git:" + self.url}
        w = self.w([sc])
        self.assertEqual(w["releaseMoves"], [{"submodule": "ws/sub", "url": self.url, "commit": self.rev["c1"],
                                              "branch": "main", "signer": "agent@host"}])
        # its files on disk are what the bundle is built from: one more file asks
        write(os.path.join(self.top, "ws", "sub", "evil.nix"), "unsigned\n")
        w = self.w([sc])
        self.assertEqual(w["sourceAccepts"], [])
        self.assertIn("evil.nix is not in the commit", w["sourceWhy"]["release"])

    def test_a_gitlink_not_on_the_branch_asks(self):
        check_out(self.top, "ws/sub", self.url, self.rev["s1"])
        git(self.top, "commit", "-qm", "sub")
        sc = {"path": "ws/sub", "url": self.url, "commit": self.rev["s1"], "tag": None, "verified": False,
              "identity": "git:" + self.url}
        w = self.w([sc])
        self.assertEqual(w["sourceAccepts"], [])
        self.assertIn("not on main", w["sourceWhy"]["release"])


class Pairs(unittest.TestCase):
    def test_provider_urls_compare_normalised(self):
        root = {"edgeSigners": "/s", "sshKeygen": "/k",
                "edge": {"github.com/o/consumer": [{"url": "https://github.com/danielnaab/Tuteur", "branch": "main"}]}}
        host = types.SimpleNamespace(root=root)
        pairs = pot.edge_pairs(host, {"id": "repo:github.com/o/consumer"})
        self.assertEqual(pot.edge_branches(pairs, "git@github.com:danielnaab/tuteur.git"), ["main"])
        self.assertEqual(pot.edge_branches(pairs, "https://github.com/danielnaab/tuteur.git"), ["main"])
        self.assertEqual(pot.edge_branches(pairs, "https://github.com/danielnaab/pot.git"), [])
        self.assertIsNone(pot.edge_pairs(host, {"id": "repo:github.com/o/another"}))
        self.assertIsNone(pot.edge_pairs(types.SimpleNamespace(root=dict(root, edgeSigners=None)), {"id": "repo:github.com/o/consumer"}))

    def test_validate_root(self):
        ok = {"edge": {"platform-vm:2222/daniel/potting-shed": [{"url": "https://github.com/danielnaab/pot", "branch": "main"}]}}
        C.validate_root(ok)
        for bad in ({"edge": []}, {"edge": {"x": {"url": "u", "branch": "main"}}}, {"edge": {"x": [{"url": "u"}]}},
                    {"edge": {"x": [{"url": "u", "branch": "-x"}]}}, {"edge": {"x": [{"url": "u", "branch": "main", "y": 1}]}},
                    {"edge": {"repo:x": [{"url": "u", "branch": "main"}]}}):
            with self.assertRaises(C.KitError):
                C.validate_root(bad)


class Composed(unittest.TestCase):
    """compose: a source held by edge moves is a match with its moves (the run record's start kits, pot explain and
    the startup line); requests that grow still ask."""

    MOVE = {"input": "pot", "url": "https://github.com/danielnaab/pot.git", "commit": "c" * 40, "branch": "main",
            "signer": "agent@host"}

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

    def test_move_text(self):
        self.assertEqual(C.release_move_text(self.MOVE), "edge move to pot main@cccccccccccc, signed by agent@host")

    def test_accepted(self):
        policy, rep, st = self.report([{"tree": "t"}], [self.MOVE])
        self.assertEqual((st["status"], st["accepted"]), ("match", [self.MOVE]))
        self.assertIn("accepted   edge move to pot main@cccccccccccc, signed by agent@host (flexion-assistant)",
                      C.explain_text(policy, rep, T.ROOT))
        self.assertIn(" · edge move to pot main@cccccccccccc, signed by agent@host (flexion-assistant) · ",
                      pot.startup_line(policy, rep, [], T.ROOT))

    def test_release_moves_stay_off_the_startup_line(self):
        rel = {"input": "graft", "url": "https://github.com/danielnaab/tuteur.git", "commit": "c" * 40, "tag": "v0.3.0",
               "signer": "daniel@person"}
        policy, rep, _ = self.report([{"tree": "t"}], [rel])
        self.assertNotIn("release move", pot.startup_line(policy, rep, [], T.ROOT))

    def test_grown_still_asks(self):
        _, _, st = self.report([{"tree": "t"}], [self.MOVE], extra_request=True)
        self.assertEqual(st["status"], "grown")
        self.assertNotIn("accepted", st)


if __name__ == "__main__":
    unittest.main()
