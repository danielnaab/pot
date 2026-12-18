"""pot doctor --json (doctor/1): the same facts as pot doctor's text, as one JSON document. A scratch home, root,
grants file and state folder made here; a backend whose probe is a script. Binding files by path, mode and
presence, never their contents. Run with the other unit tests (pot-unit)."""
import contextlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

import pot
from test_v2210 import GIT, Env, git


def write(path, text, mode=0o600):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, mode)


@unittest.skipUnless(GIT, "needs git")
class DoctorJson(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.home = os.path.join(t, "home")
        os.makedirs(self.home)
        probe = os.path.join(t, "probe")
        write(probe, "#!/bin/sh\necho '{\"guarantees\": [\"closure-store\", \"own-netns\"]}'\n", 0o755)
        vm = os.path.join(t, "vm")
        write(vm, "#!/bin/sh\necho '{\"guarantees\": [\"separate-kernel\", \"own-netns\", \"same-path-clone\"]}'\n", 0o755)
        self.vm = vm
        broken = os.path.join(t, "broken")
        write(broken, "#!/bin/sh\necho 'podman: not found' >&2\nexit 1\n", 0o755)
        self.secret = "SECRET-VALUE-doctor"
        write(os.path.join(self.home, "token"), self.secret + "\n", 0o600)
        self.root = {
            "version": 1, "name": "scratch", "grantsFile": "~/grants/grants.json", "stateDir": "~/state", "git": GIT,
            "backends": {"bubblewrap": {"program": probe}, "container": {"kind": "container", "engine": "podman", "program": broken}},
            "defaultBackend": "bubblewrap", "defaultContext": "work", "contexts": {}, "kits": {},
            "bindings": {"credential": {"api.example": {"via": "file", "from": {"file": "~/token"}},
                                        "api.missing.example": {"via": "file", "from": {"file": "~/gone"}, "refresh": "make-token"}}},
        }
        self.manifest = os.path.join(t, "root.json")
        write(self.manifest, json.dumps(self.root), 0o644)
        self.host = types.SimpleNamespace(home=self.home, machine="testhost", root=self.root, git=GIT,
                                          state=os.path.join(self.home, "state"),
                                          grants_path=os.path.join(self.home, "grants", "grants.json"))
        self.cwd = os.getcwd()
        os.chdir(self.home)     # no repository: no workspace row
        Env(self, HOME=self.home)

    def tearDown(self):
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def doctor(self, as_json):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(pot, "scope_for", return_value={"argv": ["systemd-run"], "limits": "MemoryMax=1G TasksMax=512"}):
            rc = pot.doctor(self.host, self.root, self.manifest, as_json=as_json)
        return rc, out.getvalue()

    def test_guest_builder_line(self):
        # the msb backend's guest system on macOS: whether this Nix can build for it, an information line (never marked,
        # not in --json); none on Linux, and none for a root whose backends all run its own system
        self.root.update(system="aarch64-darwin", backends=dict(self.root["backends"], msb={
            "kind": "msb", "program": self.vm, "system": "aarch64-linux"}))
        for plat, cap, want in [("darwin", {"can": False, "how": "no builder for aarch64-linux (…)"},
                                 "builder    aarch64-linux: none (no builder for aarch64-linux (…)); what no cache has "
                                 "can't be built (docs/guides/linux-builder.md)"),
                                ("darwin", {"can": True, "how": "a remote builder for aarch64-linux (builders)"},
                                 "builder    aarch64-linux: builds here (a remote builder for aarch64-linux (builders))"),
                                ("linux", None, None)]:
            with mock.patch.object(pot.sys, "platform", plat), \
                    mock.patch.object(pot, "builder_capability", return_value=cap) as bc:
                rc, out = self.doctor(False)
                rcj, outj = self.doctor(True)
            lines = [l for l in out.splitlines() if l.startswith("builder")]
            self.assertEqual(lines, [want] if want else [])
            self.assertNotIn("builder", outj.replace('"builder"', ""))
            self.assertEqual(bc.call_args[0][1] if want else None, "aarch64-linux" if want else None)

    def test_shape(self):
        rc, out = self.doctor(True)
        d = json.loads(out)
        self.assertEqual(d["version"], 1)
        self.assertEqual(d["pot"], pot.VERSION)
        self.assertEqual(d["root"], {"name": "scratch", "manifest": self.manifest})
        self.assertEqual(d["machine"], "testhost")
        # a missing binding file is marked: not ok, exit 1, as the text
        self.assertFalse(d["ok"])
        self.assertEqual(rc, 1)
        self.assertEqual(rc, self.doctor(False)[0])
        # the backends: the one pot CMD runs under first; the container's engine is missing, and only --backend selects it
        bw, ct = d["backends"]
        self.assertEqual((bw["name"], bw["works"], bw["proves"], bw["selected"], bw["marked"]),
                         ("bubblewrap", True, ["closure-store", "own-netns"], True, False))
        self.assertIn("resource-limits", bw["lacks"])
        self.assertEqual((ct["name"], ct["kind"], ct["engine"], ct["works"], ct["proves"], ct["selected"], ct["marked"]),
                         ("container", "container", "podman", False, [], False, False))
        self.assertIn("podman: not found", ct["error"])
        self.assertEqual(d["runsUnder"], {"backend": "bubblewrap", "why": "the root's default", "context": "work"})
        # no grants file
        self.assertEqual({k: d["grants"][k] for k in ("path", "present", "parses", "kits", "marked")},
                         {"path": self.host.grants_path, "present": False, "parses": None, "kits": None, "marked": False})
        # bindings by path, mode and presence
        b = {x["selector"]: x for x in d["bindings"]}
        self.assertEqual({k: b["api.example"][k] for k in ("capability", "via", "file", "present", "mode", "marked")},
                         {"capability": "credential", "via": "file", "file": os.path.join(self.home, "token"),
                          "present": True, "mode": "0600", "marked": False})
        self.assertEqual({k: b["api.missing.example"][k] for k in ("present", "mode", "fix", "marked")},
                         {"present": False, "mode": None, "fix": "make-token, saved with mode 600", "marked": True})
        self.assertEqual(d["instances"], [])
        self.assertIsNone(d["workspace"])
        self.assertEqual({k: d["state"][k] for k in ("path", "runs", "clones", "maxSize", "keepDays", "overMaxSize")},
                         {"path": self.host.state, "runs": 0, "clones": 0, "maxSize": "20G", "keepDays": 14, "overMaxSize": False})
        # no launcher: pot is not on for this host
        self.assertEqual({k: d["launcher"][k] for k in ("path", "present", "thisPot")},
                         {"path": os.path.join(self.home, ".config", "pot", "launcher"), "present": False, "thisPot": False})
        self.assertFalse(d["active"])

    def test_never_contents(self):
        _, out = self.doctor(True)
        self.assertNotIn(self.secret, out)

    def test_loose_key_file_and_launcher(self):
        os.chmod(os.path.join(self.home, "token"), 0o644)
        write(os.path.join(self.home, "missing-made"), "x")
        os.rename(os.path.join(self.home, "missing-made"), os.path.join(self.home, "gone"))
        # the launcher names this root: pot is on
        write(os.path.join(self.home, ".config", "pot", "launcher"), f"#!/bin/sh\nexec pot-core {self.manifest} \"$@\"\n", 0o755)
        rc, out = self.doctor(True)
        d = json.loads(out)
        b = {x["selector"]: x for x in d["bindings"]}
        self.assertEqual((b["api.example"]["mode"], b["api.example"]["marked"]), ("0644", True))
        self.assertEqual((b["api.missing.example"]["present"], b["api.missing.example"]["marked"]), (True, False))
        self.assertTrue(d["launcher"]["present"] and d["launcher"]["thisPot"] and d["active"])
        self.assertEqual((d["ok"], rc), (False, 1))
        os.chmod(os.path.join(self.home, "token"), 0o600)
        rc, out = self.doctor(True)
        self.assertEqual((json.loads(out)["ok"], rc), (True, 0))

    def test_grants_and_workspace(self):
        write(self.host.grants_path, json.dumps({"version": 1, "canonical": 1, "grants": {}, "machines": {}}), 0o644)
        repo = os.path.join(self.home, "src", "r")
        os.makedirs(repo)
        repo = os.path.realpath(repo)   # as the working folder reads it (macOS's /tmp is /private/tmp)
        git(repo, "init", "-q")
        git(repo, "commit", "-q", "--allow-empty", "-m", "init")
        os.chdir(repo)
        with mock.patch.object(pot, "workspace_facts", return_value=[
                {"top": repo, "id": "repo:example/r", "name": "r", "repoKit": None, "flakeDir": None, "scions": []}]):
            _, out = self.doctor(True)
        d = json.loads(out)
        self.assertEqual({k: d["grants"][k] for k in ("present", "parses", "kits", "machineKits", "tracked")},
                         {"present": True, "parses": True, "kits": 0, "machineKits": 0, "tracked": None})
        w = d["workspace"]
        self.assertEqual({k: w[k] for k in ("path", "id", "repoKit", "scions", "marked")},
                         {"path": repo, "id": "repo:example/r", "repoKit": None, "scions": [], "marked": False})
        # a grants file that does not parse is marked, with the error as its text
        write(self.host.grants_path, "{", 0o644)
        os.chdir(self.home)
        rc, out = self.doctor(True)
        g = json.loads(out)["grants"]
        self.assertEqual((g["present"], g["parses"], g["marked"], rc), (True, False, True, 1))
        self.assertIn("does not parse", g["text"])

    def test_agent_binding_depends_on_the_shell(self):
        # the pot review's finding 16: a git.fetch binding whose key is the ssh agent reads SSH_AUTH_SOCK, a variable
        # of the shell pot doctor runs in. Unset there, its row is a note naming the binding, not a mark: ok stays true.
        del self.root["bindings"]["credential"]["api.missing.example"]
        self.root["bindings"]["git.fetch"] = {"ssh://git@forge.example/*": {"broker": "git", "key": {"agent": True}}}
        Env(self, SSH_AUTH_SOCK=None)
        rc, out = self.doctor(True)
        d = json.loads(out)
        b = {x["selector"]: x for x in d["bindings"]}["ssh://git@forge.example/*"]
        self.assertEqual((b["capability"], b["file"], b["fix"], b["marked"]), ("git.fetch", None, None, False))
        self.assertIn("SSH_AUTH_SOCK unset in this shell", b["text"])
        self.assertEqual((d["ok"], rc), (True, 0))
        rc, text = self.doctor(False)
        line = next(x for x in text.splitlines() if "git.fetch" in x)
        self.assertFalse(line.lstrip().startswith("!"))
        self.assertIn("git.fetch ssh://git@forge.example/*: ssh agent (SSH_AUTH_SOCK unset in this shell", line)
        self.assertEqual(rc, 0)
        # set, the row says so
        Env(self, SSH_AUTH_SOCK=os.path.join(self.home, "agent.sock"))
        b = {x["selector"]: x for x in json.loads(self.doctor(True)[1])["bindings"]}["ssh://git@forge.example/*"]
        self.assertEqual((b["marked"], "SSH_AUTH_SOCK set" in b["text"]), (False, True))
        # a key file, not the agent: SSH_AUTH_SOCK is not its business, set or unset
        self.root["bindings"]["git.fetch"]["ssh://git@forge.example/*"]["key"] = {"file": "~/.ssh/forge"}
        for sock in (None, os.path.join(self.home, "agent.sock")):
            Env(self, SSH_AUTH_SOCK=sock)
            rc, out = self.doctor(True)
            b = {x["selector"]: x for x in json.loads(out)["bindings"]}["ssh://git@forge.example/*"]
            self.assertEqual((b["marked"], rc), (False, 0))
            self.assertEqual(b["text"], "git.fetch ssh://git@forge.example/*: key file ~/.ssh/forge (not the ssh agent)")

    def test_the_msb_rows_words(self):
        # on macOS the msb backend runs under Hypervisor.framework: its row never names KVM
        self.assertEqual(pot.msb_works("linux"), "KVM and msb work")
        self.assertEqual(pot.msb_works("darwin"), "Hypervisor.framework and msb work")

    def test_the_msb_row(self):
        self.root["backends"]["msb"] = {"kind": "msb", "program": self.vm}
        rc, text = self.doctor(False)
        line = next(x for x in text.splitlines() if "msb:" in x)
        self.assertIn(f"msb: {pot.msb_works(sys.platform)}; proves separate-kernel own-netns same-path-clone; lacks closure-store", line)
        self.assertNotIn("(", line.split("msb:")[0])
        m = next(b for b in json.loads(self.doctor(True)[1])["backends"] if b["name"] == "msb")
        self.assertEqual((m["kind"], m["engine"], m["works"], m["proves"], m["selected"]),
                         ("msb", None, True, ["separate-kernel", "own-netns", "same-path-clone"], False))
        # KVM unusable: its probe's error, and no run starts under it
        write(self.vm, "#!/bin/sh\necho '{\"guarantees\": [], \"error\": \"/dev/kvm: permission denied\"}'\n", 0o755)
        rc, text = self.doctor(False)
        line = next(x for x in text.splitlines() if "msb:" in x)
        self.assertIn("msb: /dev/kvm: permission denied; no run starts under it (only --backend msb selects it)", line)
        m = next(b for b in json.loads(self.doctor(True)[1])["backends"] if b["name"] == "msb")
        self.assertEqual((m["works"], m["error"]), (False, "/dev/kvm: permission denied"))

    def test_the_nix_binding_trusted(self):
        # msb network review 5, finding 2: a nix binding without trustDaemon = true is refused at every run's start
        self.root["bindings"]["nix"] = {"*": {"via": "daemon-untrusted"}}
        with mock.patch("shutil.which", return_value="/bin/nix"):
            rc, text = self.doctor(False)
            line = next(x for x in text.splitlines() if "nix *:" in x)
            self.assertIn("! nix *: daemon-untrusted (nix on PATH); the root doesn't trust the host's nix daemon "
                          "(trustDaemon = true): runs with nix are refused", line)
            b = json.loads(self.doctor(True)[1])["bindings"]
            n = next(x for x in b if x["capability"] == "nix")
            self.assertEqual((n["marked"], n["fix"]), (True, "trustDaemon = true on the binding, if you trust the "
                                                       "daemon with the runs' builds (pot.md: the nix capability)"))
            self.root["bindings"]["nix"]["*"]["trustDaemon"] = True
            rc, text = self.doctor(False)
            line = next(x for x in text.splitlines() if "nix *:" in x)
            self.assertIn("nix *: daemon-untrusted, the daemon trusted (nix on PATH)", line)
            self.assertNotIn("!", line)

    def test_flag(self):
        self.assertEqual(pot.parse(["doctor", "--json"], self.root)[2].get("json"), True)


if __name__ == "__main__":
    unittest.main()
