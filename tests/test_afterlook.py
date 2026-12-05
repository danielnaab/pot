"""Quieter after-looks: pot host's after look tells fetched commits apart from the run's own (by remote-tracking
reflogs: a fetch versus the run's own commits and pushes), and groups signatures by kind (an unknown signer once per
key, a bad signature as attention). Run with the other unit tests (pot-unit); needs git, and ssh-keygen for the
signature cases."""
import os
import shutil
import subprocess
import tempfile
import types
import unittest

import pot
import runs as R
from test_v2210 import ENV, GIT, Env, git

SSH_KEYGEN = shutil.which("ssh-keygen")


@unittest.skipUnless(GIT, "needs git")
class Fetched(unittest.TestCase):
    """A checkout with a bare "forge" remote; another clone stands in for the forge's own merges."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        Env(self)
        self.forge = os.path.join(self.d, "forge.git")
        git(self.d, "init", "-q", "--bare", "-b", "main", self.forge)
        self.repo = os.path.join(self.d, "r")
        git(self.d, "init", "-q", "-b", "main", self.repo)
        self.commit(self.repo, "base")
        git(self.repo, "remote", "add", "origin", self.forge)
        git(self.repo, "push", "-q", "-u", "origin", "main")
        self.other = os.path.join(self.d, "other")
        git(self.d, "clone", "-q", self.forge, self.other)
        self.host = types.SimpleNamespace(git=GIT)

    def commit(self, where, msg):
        git(where, "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", msg)
        return git(where, "rev-parse", "HEAD")

    def forge_merge(self, branch=None, msg="Merge pull request #1"):
        """The forge merges (another clone pushes a merge commit to main), unsigned as a forge's merge reads here."""
        git(self.other, "fetch", "-q", "origin")
        git(self.other, "reset", "-q", "--hard", "origin/main")
        if branch:
            git(self.other, "-c", "commit.gpgsign=false", "merge", "-q", "--no-ff", "-m", msg, f"origin/{branch}")
        else:
            git(self.other, "switch", "-q", "-c", "pr")
            self.commit(self.other, "their work")
            git(self.other, "switch", "-q", "main")
            git(self.other, "-c", "commit.gpgsign=false", "merge", "-q", "--no-ff", "-m", msg, "pr")
        git(self.other, "push", "-q", "origin", "main")
        return git(self.other, "rev-parse", "HEAD")

    def pull(self, *flags):
        git(self.repo, "-c", "commit.gpgsign=false", "pull", "-q", *flags, "origin", "main")

    def test_a_pulled_forge_merge_is_fetched_not_the_runs(self):
        b = pot.host_look_before(self.host, self.repo)
        m = self.forge_merge()
        self.pull("--ff-only")
        ev = pot.host_look_after(self.host, b)
        # still listed (commits, signatures), and marked fetched
        self.assertIn(m[:12], ev["commits"])
        self.assertEqual(len(ev["commits"]), 2)
        self.assertEqual(sorted(ev["fetched"]), sorted(ev["commits"]))
        self.assertEqual(len(ev["signatures"]), 2)
        # out of the count and attention
        self.assertEqual(ev["unsigned"], 0)
        self.assertEqual(R.attention(dict(ev, signs=True)), [])
        self.assertNotIn("no_reflog", ev)
        self.assertEqual(pot.host_after_lines("ab12", ev)[0], "pot: host run ab12 · 0 commits on HEAD · 2 fetched")

    def test_the_runs_pushed_commit_stays_its_own_after_the_forge_merges_it(self):
        b = pot.host_look_before(self.host, self.repo)
        git(self.repo, "switch", "-q", "-c", "agent/x")
        mine = self.commit(self.repo, "my work")
        git(self.repo, "push", "-q", "origin", "agent/x")
        m = self.forge_merge("agent/x")
        git(self.repo, "switch", "-q", "main")
        self.pull("--ff-only")
        ev = pot.host_look_after(self.host, b)
        self.assertEqual(sorted(ev["commits"]), sorted([mine[:12], m[:12]]))
        self.assertEqual(ev["fetched"], [m[:12]])
        self.assertEqual(ev["unsigned"], 1)
        lines = pot.host_after_lines("ab12", ev)
        self.assertEqual(lines[0], "pot: host run ab12 · 1 commit on HEAD · 1 fetched")
        self.assertTrue(any("my work" in l for l in lines[1:]))
        self.assertFalse(any("Merge pull request" in l for l in lines[1:]))

    def test_a_local_merge_counts(self):
        b = pot.host_look_before(self.host, self.repo)
        self.forge_merge()
        mine = self.commit(self.repo, "local")
        self.pull("--no-rebase", "--no-ff")
        merge = git(self.repo, "rev-parse", "HEAD")
        ev = pot.host_look_after(self.host, b)
        self.assertNotIn(merge[:12], ev["fetched"])
        self.assertNotIn(mine[:12], ev["fetched"])
        self.assertEqual(len(ev["fetched"]), 2)
        self.assertEqual(ev["unsigned"], 2)

    def test_pull_rebase_counts_the_rebased_commits(self):
        b = pot.host_look_before(self.host, self.repo)
        self.forge_merge()
        self.commit(self.repo, "local")
        self.pull("--rebase")
        rebased = git(self.repo, "rev-parse", "HEAD")
        ev = pot.host_look_after(self.host, b)
        self.assertNotIn(rebased[:12], ev["fetched"])
        self.assertEqual(len(ev["fetched"]), 2)
        self.assertEqual(ev["unsigned"], 1)

    def test_reflogs_off_keep_todays_count_and_say_so(self):
        # off: git writes no new reflog (an existing one is still appended to, so the setup's goes)
        git(self.repo, "config", "core.logAllRefUpdates", "false")
        for ref in ("main", "HEAD"):
            log = os.path.join(self.repo, ".git", "logs", "refs", "remotes", "origin", ref)
            if os.path.exists(log):
                os.remove(log)
        b = pot.host_look_before(self.host, self.repo)
        self.forge_merge()
        self.pull("--ff-only")
        ev = pot.host_look_after(self.host, b)
        self.assertEqual(ev.get("fetched", []), [])
        self.assertEqual(ev["unsigned"], 2)
        self.assertEqual(ev["no_reflog"], ["refs/remotes/origin/main"])
        lines = pot.host_after_lines("ab12", ev)
        self.assertEqual(lines[0], "pot: host run ab12 · 2 commits on HEAD")
        self.assertIn("pot: fetched commits not told apart (no reflog for refs/remotes/origin/main): "
                      "every new commit on HEAD counts as the run's", lines)

    def test_no_fetch_no_keys(self):
        b = pot.host_look_before(self.host, self.repo)
        self.commit(self.repo, "one")
        ev = pot.host_look_after(self.host, b)
        self.assertNotIn("fetched", ev)
        self.assertNotIn("no_reflog", ev)


@unittest.skipUnless(GIT and SSH_KEYGEN, "needs git and ssh-keygen")
class Signers(unittest.TestCase):
    """Three scratch signers: k1 listed in the signers file, k2 not, and none (unsigned)."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        Env(self)
        for k in ("k1", "k2"):
            subprocess.run([SSH_KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", k, "-f", os.path.join(self.d, k)],
                           check=True, env={**os.environ, **ENV})
        with open(os.path.join(self.d, "k1.pub")) as f:
            pub = " ".join(f.read().split()[:2])
        with open(os.path.join(self.d, "signers"), "w") as f:
            f.write(f"k1@t {pub}\n")
        self.repo = os.path.join(self.d, "r")
        git(self.d, "init", "-q", "-b", "main", self.repo)
        git(self.repo, "config", "gpg.format", "ssh")
        git(self.repo, "config", "gpg.ssh.allowedSignersFile", os.path.join(self.d, "signers"))
        git(self.repo, "config", "commit.gpgsign", "true")
        self.commit("base", "k1")
        self.host = types.SimpleNamespace(git=GIT)

    def commit(self, msg, key=None):
        if key:
            git(self.repo, "-c", f"user.signingkey={os.path.join(self.d, key)}", "commit", "-q", "--allow-empty", "-m", msg)
        else:
            git(self.repo, "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", msg)
        return git(self.repo, "rev-parse", "HEAD")

    def fingerprint(self, key):
        out = subprocess.run([SSH_KEYGEN, "-l", "-f", os.path.join(self.d, key + ".pub")], check=True,
                             capture_output=True, text=True).stdout
        return out.split()[1]

    def test_an_unknown_signer_is_one_item_per_key(self):
        b = pot.host_look_before(self.host, self.repo)
        self.commit("a", "k2")
        self.commit("b", "k2")
        self.commit("c", "k1")
        ev = pot.host_look_after(self.host, b)
        k2 = self.fingerprint("k2")
        self.assertEqual(ev["unknown_signers"], [{"key": k2, "commits": 2}])
        self.assertEqual(ev["unsigned"], 0)
        self.assertEqual(R.attention(ev), [f"unknown signer {k2}"])
        lines = pot.host_after_lines("ab12", ev)
        self.assertIn(f"  2 commits signed by {k2} (not in gpg.ssh.allowedSignersFile)", lines)
        # the per-commit lines leave the grouped ones out
        self.assertEqual([l for l in lines if l.startswith("  ") and " signed by " not in l][0].split()[1], "G")
        self.assertEqual(len([l for l in lines if l.startswith("  ") and " signed by " not in l]), 1)

    def test_listing_the_key_clears_it(self):
        b = pot.host_look_before(self.host, self.repo)
        self.commit("a", "k2")
        with open(os.path.join(self.d, "k2.pub")) as f:
            pub = " ".join(f.read().split()[:2])
        with open(os.path.join(self.d, "signers"), "a") as f:
            f.write(f"k2@t {pub}\n")
        ev = pot.host_look_after(self.host, b)
        self.assertNotIn("unknown_signers", ev)
        self.assertEqual(R.attention(ev), [])

    def test_an_unsigned_commit_is_still_unsigned(self):
        b = pot.host_look_before(self.host, self.repo)
        self.commit("u")
        ev = pot.host_look_after(self.host, b)
        self.assertEqual(ev["unsigned"], 1)
        self.assertNotIn("unknown_signers", ev)
        self.assertEqual(R.attention(dict(ev, signs=True)), ["1 unsigned"])

    def test_a_bad_signature_is_attention(self):
        b = pot.host_look_before(self.host, self.repo)
        self.commit("honest", "k1")
        raw = git(self.repo, "cat-file", "commit", "HEAD") + "\n"
        tampered = subprocess.run([GIT, "-C", self.repo, "hash-object", "-t", "commit", "-w", "--stdin"],
                                  input=raw.replace("\nhonest\n", "\ntampered\n"), check=True, capture_output=True,
                                  text=True, env={**os.environ, **ENV}).stdout.strip()
        git(self.repo, "update-ref", "HEAD", tampered)
        ev = pot.host_look_after(self.host, b)
        self.assertEqual(ev["bad"], 1)
        self.assertEqual(ev["unsigned"], 0)
        self.assertEqual(R.attention(ev), ["1 bad signature"])
        self.assertIn("1 bad signature", pot.host_after_lines("ab12", ev)[0])


class Attention(unittest.TestCase):
    """runs.attention on the new after-event keys, as a reader sees them in a log."""

    def test_keys(self):
        after = {"ev": "after", "by": "host", "commits": ["a" * 12, "b" * 12, "c" * 12], "unsigned": 0, "signs": True,
                 "fetched": ["b" * 12, "c" * 12],
                 "unknown_signers": [{"key": "SHA256:k2", "commits": 1}, {"key": "SHA256:k3", "commits": 4}],
                 "bad": 2}
        self.assertEqual(R.attention(after), ["2 bad signatures", "unknown signer SHA256:k2", "unknown signer SHA256:k3"])

    def test_pot_runs_id_shows_the_fetched(self):
        ev = [{"ev": "start", "by": "host", "run": "ab12", "mode": "none", "context": "host", "argv": ["claude"],
               "time": "2026-12-05T10:00:00"},
              {"ev": "exit", "by": "host", "status": 0, "time": "2026-12-05T10:01:00"},
              {"ev": "after", "by": "host", "commits": ["a" * 12, "b" * 12], "unsigned": 0, "signs": True,
               "fetched": ["b" * 12], "signatures": []}]
        rec = R.record("ab12", ev, lambda s: False)
        self.assertIn("commits    1 on HEAD · 1 fetched · pot runs ab12 --json", pot.record_text(rec, ev))
        ev[2] = dict(ev[2], fetched=[], no_reflog=["refs/remotes/origin/main"])
        self.assertIn("note       fetched commits not told apart (no reflog for refs/remotes/origin/main)",
                      pot.record_text(R.record("ab12", ev, lambda s: False), ev))

    def test_an_older_log(self):
        after = {"ev": "after", "by": "host", "commits": ["a" * 12], "unsigned": 1, "signs": True}
        self.assertEqual(R.attention(after), ["1 unsigned"])


if __name__ == "__main__":
    unittest.main()
