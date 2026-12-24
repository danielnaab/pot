"""The msb backend on macOS runs packages built for its guest's system (aarch64-linux), never the host's (the composition
slice, decided 2026-12-17). The root manifest names that system on the backend (`backends.msb.system`) and the guest's
own packages (`guest.<system>`: `standard`, `closure`, `tools`); pot's core resolves the context's system before any
host fact and every source of a run's packages for it: the repo kit's and workspace bundle's `packages.<system>.pot-kits`,
`--package NAME` from `legacyPackages.<system>`, the root's guest tools realised from their derivations. A run for a
guest system gets `policy.system`, a `launch.closure` of Linux builds alone, and a guest store built from that closure
(`launch.guestStore`). Without a Linux builder, a failed build says so (from Nix's configuration, never its error text).
Linux runs are unchanged, byte for byte. Run with the other unit tests (pot-unit). No test here runs a VM or a guest
script."""
import hashlib
import json
import os
import subprocess
import tempfile
import types
import unittest
from unittest import mock

import compose as C
import pot
import test_compose as T

DARWIN = "aarch64-darwin"
LINUX = "aarch64-linux"
S = "/nix/store/"


def sp(name, h="a"):
    return f"{S}{h * 32}-{name}"


def mac_root(tmp, **kw):
    """A darwin root of the fixed shape (lead decisions, 2026-12-18) with the msb backend."""
    gclosure = os.path.join(tmp, "guest-closure")
    with open(gclosure, "w") as f:
        f.write("\n".join([sp("bash-linux", "b"), sp("guest-base", "c")]) + "\n")
    rclosure = os.path.join(tmp, "root-closure")
    with open(rclosure, "w") as f:
        f.write(sp("bash-darwin", "d") + "\n" + sp("ripgrep-darwin", "e") + "\n")
    r = T.root(system=DARWIN, closure=rclosure, nix="nix", nixpkgs=tmp,
               standard=[sp("bash-darwin", "d")], tools=[sp("ripgrep-darwin", "e")],
               backends={"seatbelt": {"kind": "seatbelt", "program": "/bin/seatbelt"},
                         "msb": {"kind": "msb", "program": "/bin/pot-msb", "system": LINUX,
                                 "guestStoreExpr": sp("pot-guest-store.nix", "f")}},
               defaultBackend="seatbelt",
               guest={LINUX: {"standard": [sp("bash-linux", "b")], "closure": gclosure,
                              "tools": [{"name": "ripgrep", "drv": sp("ripgrep.drv", "g"), "out": sp("ripgrep-linux", "h")}]}})
    r["stateDir"] = os.path.join(tmp, "state")
    r["grantsFile"] = os.path.join(tmp, "grants.json")
    r["git"] = "git"
    r.update(kw)
    return r


def host_of(root):
    return types.SimpleNamespace(root=root, state=root["stateDir"], home="/h", user="u", uid=1000, gid=1000, group="u",
                                 git="git", grants_path=root["grantsFile"])


def fake_run(answers):
    """subprocess.run standing in for nix: ANSWERS maps a predicate over argv to (code, stdout); calls are recorded."""
    calls = []

    def run(argv, **kw):
        calls.append(list(argv))
        for pred, (code, out) in answers:
            if pred(argv):
                return subprocess.CompletedProcess(argv, code, out, "")
        return subprocess.CompletedProcess(argv, 1, "", "unexpected")
    return run, calls


class Tmp(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.tmp = self.t.name

    def tearDown(self):
        self.t.cleanup()


class CtxSystem(Tmp):
    def test_backend_system_else_roots(self):
        r = mac_root(self.tmp)
        self.assertEqual(pot.ctx_system(r, "msb"), LINUX)
        self.assertEqual(pot.ctx_system(r, "seatbelt"), DARWIN)
        self.assertEqual(pot.ctx_system(r, "none-such"), DARWIN)
        self.assertEqual(pot.ctx_system(T.root(system="x86_64-linux", backends={"msb": {"kind": "msb"}}), "msb"),
                         "x86_64-linux")

    def test_run_system_follows_the_backend_chosen(self):
        r = mac_root(self.tmp)
        h = host_of(r)
        ctx = C.resolve_context(r, "work")
        self.assertEqual(pot.run_system(h, ctx, {}), DARWIN)
        self.assertEqual(pot.run_system(h, ctx, {"backend": "msb"}), LINUX)
        # a backend this root does not offer: the root's (the run itself is refused elsewhere)
        self.assertEqual(pot.run_system(h, ctx, {"backend": "container"}), DARWIN)


class RepoKit(Tmp):
    def kit(self, system):
        r = mac_root(self.tmp)
        h = host_of(r)
        fdir = os.path.join(self.tmp, "repo")
        os.makedirs(fdir)
        open(os.path.join(fdir, "flake.lock"), "w").close()
        src = os.path.join(self.tmp, "src")
        os.makedirs(src)
        out = os.path.join(self.tmp, "kits-out")
        os.makedirs(out)
        open(os.path.join(out, "kit.json"), "w").close()
        run, calls = fake_run([(lambda a: a[1:2] == ["eval"], (0, '["pot-kits"]')),
                               (lambda a: a[1:2] == ["build"] and "--print-out-paths" in a, (0, out + "\n")),
                               (lambda a: a[1:2] == ["build"], (0, ""))])
        with mock.patch.object(pot, "tree_hash", return_value="sha256-tree"), \
                mock.patch.object(pot, "source_tree", return_value="tree"), \
                mock.patch.object(pot, "flake_store_copy", return_value=src), \
                mock.patch.object(pot.subprocess, "run", run), mock.patch.object(pot, "say"):
            got = pot.repo_kit(h, {"top": fdir, "id": "repo:x"}, "", "work", system=system)
        return got, calls, h, out

    def test_guest_system_attribute_and_cache(self):
        got, calls, h, out = self.kit(LINUX)
        self.assertEqual(got, (out, "pot-kits"))
        ev = next(c for c in calls if c[1] == "eval")
        self.assertIn(f"ps.{LINUX} or", ev[-1])
        b = next(c for c in calls if c[1] == "build" and "--print-out-paths" in c)
        self.assertTrue(b[-1].endswith(f"#packages.{LINUX}.pot-kits"), b)
        cdir = os.path.join(h.state, "cache", "kits")
        self.assertEqual(sorted(f for f in os.listdir(cdir) if f.endswith(".json")), [f"sha256-tree.{LINUX}.json"])
        # keep_roots' identity carries the system: the host's bundle and the guest's are kept side by side
        links = [c[3] for c in calls if c[1] == "build" and "--out-link" in c]
        key = hashlib.sha256(f"{LINUX} repo:x".encode()).hexdigest()[:16]
        self.assertEqual(sorted(os.path.basename(x) for x in links), [f"{key}-out", f"{key}-src"])

    def test_host_system_unchanged(self):
        got, calls, h, out = self.kit(None)
        b = next(c for c in calls if c[1] == "build" and "--print-out-paths" in c)
        self.assertTrue(b[-1].endswith(f"#packages.{DARWIN}.pot-kits"), b)
        cdir = os.path.join(h.state, "cache", "kits")
        self.assertEqual(sorted(f for f in os.listdir(cdir) if f.endswith(".json")), ["sha256-tree.json"])
        key = hashlib.sha256(b"repo:x").hexdigest()[:16]
        self.assertIn(f"{key}-out", [os.path.basename(c[3]) for c in calls if "--out-link" in c])

    def test_guest_build_without_a_builder(self):
        r = mac_root(self.tmp)
        h = host_of(r)
        fdir = os.path.join(self.tmp, "repo")
        os.makedirs(fdir)
        open(os.path.join(fdir, "flake.lock"), "w").close()
        cfg = {"system": DARWIN, "extra-platforms": "x86_64-darwin", "builders": "", "external-builders": "[]"}
        run, calls = fake_run([(lambda a: a[1:2] == ["eval"], (0, '["pot-kits"]'))])     # the build fails
        run = config_run(cfg, run)
        with mock.patch.object(pot, "tree_hash", return_value="sha256-tree"), \
                mock.patch.object(pot, "source_tree", return_value="tree"), \
                mock.patch.object(pot, "flake_store_copy", return_value=self.tmp), \
                mock.patch.object(pot.subprocess, "run", run), mock.patch.object(pot, "say"):
            with self.assertRaises(C.Refusal) as e:
                pot.repo_kit(h, {"top": fdir, "id": "repo:x"}, "", "work", system=LINUX)
        self.assertEqual(e.exception.message.split(" needs builds")[0], f"pot (work): the repo kit (path:{fdir}#packages.{LINUX}.pot-kits)")
        self.assertIn("this Nix has no Linux builder: set one up (docs/guides/linux-builder.md), or run on the host",
                      e.exception.message)

    def test_exported_root_refuses_a_guest_bundle(self):
        r = mac_root(self.tmp, export={"kits": "/nonexistent"})
        h = host_of(r)
        with mock.patch.object(pot, "tree_hash", return_value="t"), mock.patch.object(pot, "source_tree", return_value="t"), \
                mock.patch.object(pot.subprocess, "run", side_effect=AssertionError("nothing runs")):
            with self.assertRaises(C.Refusal) as e:
                pot.repo_kit(h, {"top": self.tmp}, "", "work", system=LINUX)
        self.assertIn(f"an exported root's kits are built for {DARWIN}, not {LINUX}", e.exception.message)


def config_run(cfg, inner):
    """INNER, with `nix config show KEY` answered from CFG (a key missing: nix fails)."""
    def run(argv, **kw):
        if "config" in argv and "show" in argv:
            k = argv[-1]
            return subprocess.CompletedProcess(argv, 0 if k in cfg else 1, (cfg.get(k) or "") + "\n", "")
        return inner(argv, **kw)
    return run


class Package(Tmp):
    def test_guest_attribute(self):
        r = mac_root(self.tmp)
        h = host_of(r)
        run, calls = fake_run([(lambda a: True, (0, sp("hello-linux") + "\n"))])
        with mock.patch.object(pot.subprocess, "run", run), mock.patch.object(pot, "say"):
            self.assertEqual(pot.build_package(h, "hello", LINUX), [sp("hello-linux")])
            self.assertEqual(calls[-1][-1], f"path:{self.tmp}#legacyPackages.{LINUX}.hello")
            pot.build_package(h, "hello")
            self.assertEqual(calls[-1][-1], f"path:{self.tmp}#hello")
            pot.build_package(h, "hello", DARWIN)
            self.assertEqual(calls[-1][-1], f"path:{self.tmp}#hello")


class Builder(Tmp):
    def cap(self, cfg):
        run = config_run(cfg, lambda a, **kw: subprocess.CompletedProcess(a, 1, "", ""))
        with mock.patch.object(pot.subprocess, "run", run):
            return pot.builder_capability("nix", LINUX)["can"]

    def test_capability(self):
        base = {"system": DARWIN, "extra-platforms": "x86_64-darwin", "builders": "", "external-builders": "[]"}
        self.assertIs(self.cap(base), False)
        self.assertIs(self.cap(dict(base, system=LINUX)), True)
        self.assertIs(self.cap(dict(base, **{"extra-platforms": f"x86_64-darwin {LINUX}"})), True)
        self.assertIs(self.cap(dict(base, builders=f"ssh-ng://b {LINUX},x86_64-linux /k 4")), True)
        self.assertIs(self.cap(dict(base, builders="ssh-ng://b x86_64-linux /k 4; ssh://c - - 1")), False)
        machines = os.path.join(self.tmp, "machines")
        with open(machines, "w") as f:
            f.write(f"# a comment\nssh-ng://builder@linux-builder {LINUX} /etc/nix/key 4 1 kvm,big-parallel - -\n")
        self.assertIs(self.cap(dict(base, builders=f"@{machines}")), True)
        self.assertIs(self.cap(dict(base, builders=f"@{machines}.gone")), False)
        ext = json.dumps([{"systems": [LINUX, "x86_64-linux"], "program": "/usr/local/bin/determinate-nixd", "args": []}])
        self.assertIs(self.cap(dict(base, **{"external-builders": ext})), True)
        self.assertIs(self.cap(dict(base, **{"external-builders": "not json"})), None)
        # a Nix without external-builders (not Determinate's): none there
        self.assertIs(self.cap({k: v for k, v in base.items() if k != "external-builders"}), False)
        # a key nix can't show: unknown, and Nix's own error stands
        self.assertIs(self.cap({k: v for k, v in base.items() if k != "builders"}), None)

    def test_never_reads_the_whole_configuration(self):
        seen = []

        def run(argv, **kw):
            seen.append(argv)
            return subprocess.CompletedProcess(argv, 0, "\n", "")
        with mock.patch.object(pot.subprocess, "run", run):
            pot.builder_capability("nix", LINUX)
        for a in seen:
            self.assertNotIn("--json", a)
            self.assertIn(a[-1], ("system", "extra-platforms", "builders", "external-builders"))


class GuestTools(Tmp):
    def guest(self, **entry):
        drv = os.path.join(self.tmp, "ripgrep.drv")       # stands in for the .drv in the store
        open(drv, "w").close()
        out = os.path.join(self.tmp, "ripgrep-out")
        t = dict({"name": "ripgrep", "drv": drv, "out": out}, **entry)
        return {"tools": [t]}, t

    def test_realised(self):
        h = host_of(mac_root(self.tmp))
        g, t = self.guest()
        run, calls = fake_run([(lambda a: a[1:2] == ["build"], (0, t["out"] + "\n"))])
        with mock.patch.object(pot.subprocess, "run", run):
            self.assertEqual(pot.guest_tools(h, g, LINUX, "work"), [t["out"]])
        self.assertEqual(calls, [["nix", "build", "--no-link", "--print-out-paths", t["drv"] + "^out"]])
        # already in the store: nothing built
        os.makedirs(t["out"])
        with mock.patch.object(pot.subprocess, "run", side_effect=AssertionError("built")):
            self.assertEqual(pot.guest_tools(h, g, LINUX, "work"), [t["out"]])

    def test_multi_output(self):
        # curl's default output is bin: built as DRV^bin, and the root's out is that output's path
        h = host_of(mac_root(self.tmp))
        g, t = self.guest(name="curl", output="bin")
        run, calls = fake_run([(lambda a: a[1:2] == ["build"], (0, t["out"] + "\n"))])
        with mock.patch.object(pot.subprocess, "run", run):
            self.assertEqual(pot.guest_tools(h, g, LINUX, "work"), [t["out"]])
        self.assertEqual(calls[0][-1], t["drv"] + "^bin")

    def test_another_path_built_is_refused(self):
        h = host_of(mac_root(self.tmp))
        g, t = self.guest()
        run, _ = fake_run([(lambda a: a[1:2] == ["build"], (0, sp("other") + "\n"))])
        with mock.patch.object(pot.subprocess, "run", run):
            with self.assertRaises(C.Refusal) as e:
                pot.guest_tools(h, g, LINUX, "work")
        self.assertIn(f"nix built {sp('other')}, and the root names {t['out']}: rebuild the root", e.exception.message)

    def test_gap_and_gone_derivation(self):
        h = host_of(mac_root(self.tmp))
        g = {"tools": [{"name": "libiconv", "gap": f"not available for {LINUX} (meta.platforms)"}]}
        with mock.patch.object(pot.subprocess, "run", side_effect=AssertionError("built")):
            with self.assertRaises(C.Refusal) as e:
                pot.guest_tools(h, g, LINUX, "work")
        self.assertEqual(e.exception.message, f"pot (work): the root's guest tool libiconv is not available for {LINUX} "
                         "(meta.platforms): take it out of msb.guestTools, or run on the host")
        # the derivation gone and its output in no binary cache: refused once substitution by path fails
        gone = sp("ripgrep.drv", "g")
        out = sp("ripgrep-linux", "h")
        g = {"tools": [{"name": "ripgrep", "drv": gone, "out": out}]}
        run, calls = fake_run([])
        with mock.patch.object(pot.subprocess, "run", run):
            with self.assertRaises(C.Refusal) as e:
                pot.guest_tools(h, g, LINUX, "work")
        self.assertEqual(calls, [["nix", "build", "--no-link", "--print-out-paths", out]])
        self.assertEqual(e.exception.message, f"pot (work): msb.guestTools ripgrep: its derivation ({gone}) is gone and "
                         f"its output ({out}) is in no binary cache: evaluate the root again, which writes it (nix build "
                         "--no-eval-cache, or home-manager switch after a configuration change), or take the tool out of "
                         "msb.guestTools")

    def test_gone_derivation_substituted(self):
        # review round 1, M1: the .drv collected, the output in a binary cache: substituted by its path, not refused
        h = host_of(mac_root(self.tmp))
        out = sp("ripgrep-linux", "h")
        g = {"tools": [{"name": "ripgrep", "drv": sp("ripgrep.drv", "g"), "out": out}]}
        run, calls = fake_run([(lambda a: a[-1] == out, (0, out + "\n"))])
        with mock.patch.object(pot.subprocess, "run", run):
            self.assertEqual(pot.guest_tools(h, g, LINUX, "work"), [out])
        self.assertEqual(calls, [["nix", "build", "--no-link", "--print-out-paths", out]])
        # another path from substitution is no match: refused
        run, _ = fake_run([(lambda a: a[-1] == out, (0, sp("other") + "\n"))])
        with mock.patch.object(pot.subprocess, "run", run):
            with self.assertRaises(C.Refusal):
                pot.guest_tools(h, g, LINUX, "work")

    def test_failed_build_then_substituted(self):
        # the derivation's build fails (an input's .drv collected, say), its output substitutes by path: taken
        h = host_of(mac_root(self.tmp))
        g, t = self.guest()
        run, calls = fake_run([(lambda a: a[-1] == t["out"], (0, t["out"] + "\n"))])
        with mock.patch.object(pot.subprocess, "run", run):
            self.assertEqual(pot.guest_tools(h, g, LINUX, "work"), [t["out"]])
        self.assertEqual([c[-1] for c in calls], [t["drv"] + "^out", t["out"]])

    def test_failed_build(self):
        h = host_of(mac_root(self.tmp))
        g, _ = self.guest()
        for cfg, want in [({"system": DARWIN, "extra-platforms": "", "builders": "", "external-builders": "[]"},
                           "the root's guest tool ripgrep needs builds for aarch64-linux, and this Nix has no Linux builder"),
                          ({"system": DARWIN, "extra-platforms": LINUX, "builders": "", "external-builders": "[]"},
                           "the root's guest tool ripgrep did not build (nix build")]:
            run = config_run(cfg, lambda a, **kw: subprocess.CompletedProcess(a, 1, "", ""))
            with mock.patch.object(pot.subprocess, "run", run):
                with self.assertRaises(C.Refusal) as e:
                    pot.guest_tools(h, g, LINUX, "work")
            self.assertIn(want, e.exception.message)


def items(policy_items):
    return {"items": policy_items}


class LaunchClosure(Tmp):
    def policy(self, system=None):
        dar_kit = sp("kit-tool-darwin", "k")
        dar_hook = sp("hook-darwin", "m")
        its = [
            {"kind": "package", "value": sp("bash-linux", "b"), "effective": True, "sources": [{"root": "standard"}]},
            {"kind": "package", "value": sp("ripgrep-linux", "h"), "effective": True, "sources": [{"root": "tools"}]},
            {"kind": "package", "value": sp("hello-linux", "p"), "effective": True, "sources": [{"flag": "--package"}]},
            {"kind": "package", "value": dar_kit, "effective": True, "sources": [{"kit": "root:k", "file": "f", "as": "see"}]},
            {"kind": "file", "value": "~/.hook", "source": dar_hook, "effective": True,
             "sources": [{"kit": "root:k", "file": "f", "as": "see"}]},
            {"kind": "dir", "value": "~/d", "effective": True, "links": [["x", sp("dirlink-darwin", "n")]],
             "sources": [{"root": "x"}]},
        ]
        p = {"items": its}
        if system:
            p["system"] = system
        return p

    def facts(self, r, policy, argv=("x",)):
        bclosure = os.path.join(self.tmp, "bundle-closure")
        with open(bclosure, "w") as f:
            f.write(sp("kits-linux", "q") + "\n")
        # the bundle itself (its bin/, the wrappers): a package item of its own, outside its closure file
        ws = [{"top": self.tmp, "closure": bclosure, "tools": sp("pot-kits-linux", "t")}]
        h = host_of(r)
        asked = []

        def closure_of(paths, host):
            asked.append(sorted(paths))
            return sorted(paths) + [p + "-dep" for p in paths]
        with mock.patch.object(pot, "closure_of", closure_of), \
                mock.patch.object(pot, "run_git", return_value=types.SimpleNamespace(stdout="")):
            return pot.launch_facts(h, r, policy, ws, {}, list(argv), {}), asked

    def test_guest_closure_holds_no_darwin_path(self):
        r = mac_root(self.tmp)
        launch, asked = self.facts(r, self.policy(LINUX), argv=["x", sp("argv-darwin", "r")])
        want = {sp("bash-linux", "b"), sp("guest-base", "c"), sp("kits-linux", "q"),
                sp("ripgrep-linux", "h"), sp("ripgrep-linux", "h") + "-dep",
                sp("hello-linux", "p"), sp("hello-linux", "p") + "-dep",
                sp("pot-kits-linux", "t"), sp("pot-kits-linux", "t") + "-dep"}
        self.assertEqual(set(launch["closure"]), want)
        self.assertFalse([p for p in launch["closure"] if "darwin" in p])
        self.assertEqual(asked, [sorted([sp("ripgrep-linux", "h"), sp("hello-linux", "p"), sp("pot-kits-linux", "t")])])

    def test_guest_bundle_store_strings_closed_over(self):
        # review round 1, L2: a guest bundle's kit names a package and a file's source by plain store-path strings
        # (kitsFor leaves their closure to pot, lib/kit.nix): their closures are in the run's, as on Linux. A kit
        # path the bundle's kit.json does not name (the root's repoKits, darwin builds merged into the repo kit)
        # stays out: gapped by the backend
        r = mac_root(self.tmp)
        kpkg, kfile, dar = sp("kitpkg-linux", "u"), sp("kitfile-linux", "v"), sp("repokits-darwin", "w")
        with open(os.path.join(self.tmp, "kit.json"), "w") as f:
            json.dump({"self": {"packages": [kpkg], "files": {"~/.x": {"source": kfile + "/etc/x"}}}}, f)
        p = self.policy(LINUX)
        p["items"] += [
            {"kind": "package", "value": kpkg, "effective": True, "sources": [{"kit": "repo:x", "file": "f", "as": "see"}]},
            {"kind": "file", "value": "~/.x", "source": kfile + "/etc/x", "effective": True,
             "sources": [{"kit": "repo:x", "file": "f", "as": "see"}]},
            {"kind": "package", "value": dar, "effective": True, "sources": [{"kit": "repo:x", "file": "f", "as": "see"}]},
        ]
        launch, asked = self.facts(r, p)
        for q in (kpkg, kpkg + "-dep", kfile, kfile + "-dep"):
            self.assertIn(q, launch["closure"])
        self.assertFalse([q for q in launch["closure"] if "darwin" in q])

    def test_host_system_unchanged(self):
        # the root's closure, the bundles', --package's, and the kits' files and links, as before
        r = mac_root(self.tmp)
        launch, _ = self.facts(r, self.policy())
        for p in (sp("bash-darwin", "d"), sp("kits-linux", "q"), sp("hello-linux", "p") + "-dep",
                  sp("kit-tool-darwin", "k") + "-dep", sp("hook-darwin", "m") + "-dep", sp("dirlink-darwin", "n") + "-dep"):
            self.assertIn(p, launch["closure"])
        self.assertNotIn("guestStore", launch)


class GuestStore(Tmp):
    def test_built_once_per_closure_then_linked(self):
        r = mac_root(self.tmp)
        h = host_of(r)
        os.makedirs(h.state)
        closure = [sp("bash-linux", "b"), sp("guest-base", "c")]
        out = os.path.join(self.tmp, "store-out")
        os.makedirs(out)
        rd1 = os.path.join(self.tmp, "run1")
        os.makedirs(rd1)
        run, calls = fake_run([(lambda a: a[1:2] == ["build"], (0, out + "\n"))])
        with mock.patch.object(pot.subprocess, "run", run):
            self.assertEqual(pot.guest_store(h, r, "msb", closure, rd1, "work"), out)
        lst = os.path.join(rd1, "msb-store.list")
        expr = sp("pot-guest-store.nix", "f")
        self.assertEqual(calls, [["nix", "build", "--impure", "--out-link", os.path.join(rd1, "msb-store"),
                                  "--print-out-paths", "--expr", f'import {expr} {{ list = /. + "{lst}"; }}']])
        with open(lst) as f:
            self.assertEqual(f.read(), "\n".join(closure) + "\n")
        # the same closure again: no evaluation, only the run's GC root
        rd2 = os.path.join(self.tmp, "run2")
        os.makedirs(rd2)
        calls.clear()
        with mock.patch.object(pot.subprocess, "run", run):
            self.assertEqual(pot.guest_store(h, r, "msb", list(reversed(closure)), rd2, "work"), out)
        self.assertEqual(calls, [["nix", "build", "--out-link", os.path.join(rd2, "msb-store"), out]])
        # another closure: built
        calls.clear()
        with mock.patch.object(pot.subprocess, "run", run):
            pot.guest_store(h, r, "msb", closure + [sp("hello-linux", "p")], rd2, "work")
        self.assertIn("--expr", calls[0])

    def test_refusals(self):
        r = mac_root(self.tmp)
        h = host_of(r)
        rd = os.path.join(self.tmp, "run")
        os.makedirs(rd)
        with mock.patch.object(pot.subprocess, "run", lambda a, **kw: subprocess.CompletedProcess(a, 1, "", "")):
            with self.assertRaises(C.Refusal) as e:
                pot.guest_store(h, r, "msb", [sp("x")], rd, "work")
        self.assertIn("the run's guest store did not build", e.exception.message)
        r["backends"]["msb"].pop("guestStoreExpr")
        with self.assertRaises(C.Refusal) as e:
            pot.guest_store(h, r, "msb", [sp("x")], rd, "work")
        self.assertIn("names no guest store", e.exception.message)


class PolicySystem(unittest.TestCase):
    def test_written_only_when_it_differs(self):
        r = T.root(system="x86_64-linux")
        plain, _ = C.compose(T.inp(r=r))
        same, _ = C.compose(dict(T.inp(r=r), system="x86_64-linux"))
        # a Linux run's policy is byte-identical
        self.assertEqual(json.dumps(plain, indent=1), json.dumps(same, indent=1))
        self.assertNotIn("system", plain)
        other, _ = C.compose(dict(T.inp(r=dict(r, system=DARWIN)), system=LINUX))
        self.assertEqual(other["system"], LINUX)


class Gather(Tmp):
    """gather resolves the system from the chosen backend before any host fact, and serves every source with it."""

    def setUp(self):
        super().setUp()
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        self.cwd = os.getcwd()
        os.chdir(self.repo)

    def tearDown(self):
        os.chdir(self.cwd)
        super().tearDown()

    class Stop(Exception):
        pass

    def seen(self, flags):
        r = mac_root(self.tmp)
        h = host_of(r)
        got = {}

        def wf(host, paths, ctx, cache, clones=None, system=None):
            got["ws"] = system
            return []

        def bp(host, name, system=None):
            got["pkg"] = system
            raise self.Stop()
        with mock.patch.object(pot, "workspace_facts", wf), mock.patch.object(pot, "build_package", bp), \
                mock.patch.object(pot, "load_grants", return_value=({}, "")), \
                mock.patch.object(pot, "repo_of", return_value={"top": self.repo, "originKey": None}):
            with self.assertRaises(self.Stop):
                pot.gather(h, r, "work", dict(flags, package=["hello"]), ["x"])
        return got

    def test_msb_context_uses_the_guest_system(self):
        self.assertEqual(self.seen({"backend": "msb"}), {"ws": LINUX, "pkg": LINUX})
        self.assertEqual(self.seen({}), {"ws": DARWIN, "pkg": DARWIN})


class Callers(Tmp):
    def listing(self, kit, overlay):
        """pot grant's listing (all_kit_status) of one workspace: its perSystem kit and one repoKits match."""
        r = mac_root(self.tmp)
        w = {"id": "repo:example.com/o/r", "top": "/x", "repoKit": {"manifest": kit, "file": "flake.nix (perSystem)"},
             "rootRepoKits": [(overlay, 'programs.pot.repoKits."example.com/o/r"')], "scions": [], "source": None}
        with mock.patch.object(pot, "workspace_facts", return_value=[w]), mock.patch.object(pot, "narrowed"), \
                mock.patch.object(pot, "repo_of", return_value={"top": "/x"}), \
                mock.patch.object(pot, "load_grants", return_value=(C.parse_grants(None), "")):
            h = host_of(r)
            h.machine = "m1"
            return [s for s in pot.all_kit_status(h, r, "work", {}) if s["kit"] == w["id"]]

    def test_grant_listing_merged_repo_kit(self):
        # a 1.2 kit with a hook, and a version-less repoKits entry: listed at 1.2, with the entry's request
        kit = {"version": "1.2", "commands": {"nb": {"program": "/nix/store/x-nb/bin/nb", "hook": "pre-commit"}}}
        [st] = self.listing(kit, {"requests": {"network": ["x.org"]}})
        self.assertIn("network x.org:443", st["requests"])
        # each manifest is checked as written, as at run start: 1.0's fixedDirs in a 1.2 kit is refused
        bad = dict(kit, commands={"nb": {"program": "/nix/store/x-nb/bin/nb", "fixedDirs": {"~/.a": "~/.a"}}})
        with self.assertRaisesRegex(C.KitError, r"^flake\.nix \(perSystem\) \(repo:example\.com/o/r\): commands\.nb\.fixedDirs "
                                    r"is not a command field"):
            self.listing(bad, {})

    def test_grant_listing_and_recipe(self):
        r = mac_root(self.tmp, contexts={"vm": {"extends": "dispatch", "backend": "msb"}})
        h = host_of(r)
        got = []

        def wf(host, paths, ctx, cache, clones=None, system=None):
            got.append(system)
            return []
        with mock.patch.object(pot, "workspace_facts", wf), mock.patch.object(pot, "repo_of", return_value={"top": "/x"}), \
                mock.patch.object(pot, "load_grants", return_value=({}, "")):
            pot.all_kit_status(h, r, "vm", {})
            pot.all_kit_status(h, r, "work", {})
        self.assertEqual(got, [LINUX, DARWIN])
        seen = []

        def rk(host, w, rel, ctxname="work", system=None):
            seen.append(system)
            return None, None
        with mock.patch.object(pot, "repo_kit", rk), mock.patch.object(pot, "flake_dir", return_value=""), \
                mock.patch.object(C, "recipe_plan", return_value={"argv": ["x"]}):
            pot.recipe_cmd(h, "vm", {"path": "/x"}, "r", LINUX)
        self.assertEqual(seen, [LINUX])

    def test_host_command_keeps_the_hosts_system(self):
        r = mac_root(self.tmp)
        h = host_of(r)
        seen = []

        def rk(host, w, rel, ctxname="work", system=None):
            seen.append(system)
            return None, None
        with mock.patch.object(pot, "repo_kit", rk), mock.patch.object(pot, "flake_dir", return_value=""), \
                mock.patch.object(pot, "repo_of", return_value={"top": self.tmp}):
            pot.bundle_command(h, {"name": "vm", "backend": "msb"}, "no-such-command-here")
        self.assertEqual(seen, [None])


class SourceRecord(Tmp):
    """Review round 1, L1: the repo kit's as-built record is keyed by its tree and, for a guest system, that system,
    so Seatbelt and msb runs of one repository keep a record each (a Linux root's key, the tree alone, unchanged)."""
    def test_keyed_by_system(self):
        r = mac_root(self.tmp)
        h = host_of(r)

        def ws(manifest):
            return [{"id": "repo:x", "source": "tree1", "repoKit": {"manifest": manifest}}]
        report = {"kits": [{"kit": "repo:x", "status": "match", "entry": {"source": {"tree": "tree1"}}}]}
        pot.record_sources(h, ws({"a": 1}), report)
        pot.record_sources(h, ws({"b": 2}), report, system=LINUX)
        pot.record_sources(h, ws({"a": 1}), report, system=DARWIN)     # the root's own system: the tree alone
        got = pot.read_sources(h, "repo:x")
        self.assertEqual(got, {"tree1": pot.manifest_sha({"a": 1}), f"tree1 {LINUX}": pot.manifest_sha({"b": 2})})

    def test_narrowed_reads_its_systems_record(self):
        r = mac_root(self.tmp)
        h = host_of(r)
        h.machine = "m"
        pot.record_source(h, "repo:x", "old", pot.manifest_sha({"a": 1}))
        pot.record_source(h, "repo:x", f"old {LINUX}", pot.manifest_sha({"b": 2}))
        seen = []

        def why(system, manifest):
            w = {"id": "repo:x", "top": self.tmp, "source": "new", "repoKit": {"manifest": manifest}}
            with mock.patch.object(pot, "scion_accepts"), \
                    mock.patch.object(C, "grant_entry", return_value=({"source": {"tree": "old"}}, None)), \
                    mock.patch.object(pot, "object_env", return_value={}), \
                    mock.patch.object(pot, "releases_of", return_value=None), \
                    mock.patch.object(pot, "edge_pairs", return_value=None), \
                    mock.patch.object(pot.subprocess, "run",
                                      lambda a, **kw: subprocess.CompletedProcess(a, 0, "", "")):
                pot.narrowed(h, w, {}, system=system)
            seen.append(w["sourceAccepts"])
        why(None, {"a": 1})
        why(LINUX, {"b": 2})
        why(LINUX, {"a": 1})        # the host's bundle as the guest's: a changed kit, asked again
        self.assertEqual(seen, [[{"tree": "old"}], [{"tree": "old"}], []])


class PythonBackendsSystem(Tmp):
    """Review round 1, L3: bubblewrap and Seatbelt (core/bwrap.py, core/seatbelt.py) run the host's packages only: a
    policy naming another system, or a launch naming a guest store, is refused at load, as the container backend
    refuses it (policy-1: a backend that runs another system than the one named refuses the run)."""
    def write(self, system=None, guest_store=None):
        p = {"context": "work", "items": [], "mounts": {"run": "/run/pot"}}
        if system:
            p["system"] = system
        lj = {"argv": ["a"]}
        if guest_store:
            lj["guestStore"] = guest_store
        with open(os.path.join(self.tmp, "policy.json"), "w") as f:
            json.dump(p, f)
        with open(os.path.join(self.tmp, "launch.json"), "w") as f:
            json.dump(lj, f)

    def test_refused(self):
        import bwrap as B
        import seatbelt as SB
        host = B.host_system()
        self.assertRegex(host, r"^(aarch64|x86_64)-(linux|darwin)$")
        other = "riscv64-linux"
        for load, name in ((B.load, "bubblewrap"), (SB.load, "Seatbelt")):
            self.write()
            load(self.tmp)
            self.write(system=host)
            load(self.tmp)
            self.write(system=other)
            with self.assertRaises(B.Stop) as e:
                load(self.tmp)
            self.assertEqual(str(e.exception), f"the {name} backend runs packages built for this host ({host}), not {other}")
            self.write(guest_store=sp("pot-guest-store"))
            with self.assertRaises(B.Stop) as e:
                load(self.tmp)
            self.assertEqual(str(e.exception), f"launch.json names a guestStore, which the {name} backend does not use")
        # the refusal's own message reads the policy without the check (its context)
        self.write(system=other)
        self.assertEqual(B.load(self.tmp, check=False)[0]["context"], "work")


class DarwinPackages(Tmp):
    """Review round 2, L2: a darwin build that reaches a guest-system run's closure (a producer's kit.json naming it, a
    bundle's closure) would be in the run's store, so pot-msb's gap never fires and it fails in the VM. Core reads the
    first bytes of each `package` item's bin/ entries (links followed within the store only) before building the store:
    a Mach-O file refuses the run with the backend's gap. Nothing here is executed."""
    def pkg(self, store, name, files):
        d = os.path.join(store, name)
        os.makedirs(os.path.join(d, "bin"))
        for f, head in files.items():
            with open(os.path.join(d, "bin", f), "wb") as h:
                h.write(head)
        return d

    def policy(self, *items):
        return {"context": "vm", "system": LINUX, "backend": {"name": "msb"},
                "items": [{"kind": "package", "value": v, "effective": eff, "sources": src} for v, src, eff in items]}

    def test_macho_magic(self):
        for m in ("feedface", "feedfacf", "cefaedfe", "cffaedfe"):
            self.assertTrue(pot.is_macho(bytes.fromhex(m) + b"\0\0\0\0"), m)
        self.assertTrue(pot.is_macho(bytes.fromhex("cafebabe00000002")))
        self.assertTrue(pot.is_macho(bytes.fromhex("cafebabf00000001")))
        # a Java class file: cafebabe, then its version (45 or more)
        self.assertFalse(pot.is_macho(bytes.fromhex("cafebabe00000034")))
        self.assertFalse(pot.is_macho(bytes.fromhex("cafebabe")))
        self.assertFalse(pot.is_macho(b"\x7fELF\x02\x01\x01\x00"))
        self.assertFalse(pot.is_macho(b"#!/bin/sh\n"))
        self.assertFalse(pot.is_macho(b""))

    def test_a_darwin_program_refuses_the_run(self):
        store = os.path.join(self.tmp, "store")
        elf = b"\x7fELF\x02\x01\x01\x00rest"
        linux = self.pkg(store, "hello-linux", {"hello": elf, "script": b"#!/bin/sh\n"})
        mac = self.pkg(store, "tool-darwin", {"a-script": b"#!/bin/sh\n", "tool": bytes.fromhex("cffaedfe0c000001")})
        fat = self.pkg(store, "fat-darwin", {"tool": bytes.fromhex("cafebabe00000002")})
        java = self.pkg(store, "java-linux", {"Main.class": bytes.fromhex("cafebabe00000034")})
        kit = [{"kit": "repo:x", "file": "kit.json", "as": "see"}, {"flag": "--package"}]
        # Linux builds, a Java class file, a non-effective darwin item: nothing refused
        pot.refuse_darwin_packages(self.policy((linux, kit, True), (java, kit, True), (mac, kit, False)), store=store)
        with self.assertRaises(C.Refusal) as e:
            pot.refuse_darwin_packages(self.policy((linux, kit, True), (mac, kit, True),
                                                   (fat, [{"root": "tools"}], True)), store=store)
        tail = "not in the run's Linux store (the msb backend on macOS runs packages built for aarch64-linux only)"
        self.assertEqual(e.exception.message,
                         f"pot (vm): the msb backend does not carry out yet: a package built for macOS ({mac}, from kit "
                         f"repo:x, --package): {tail}; a package built for macOS ({fat}, from the root's tools): {tail}")
        self.assertEqual(e.exception.status, 1)

    def test_an_unreadable_bin_or_a_missing_package_refuses(self):
        """Review round 3: a bin/ that can't be listed, or a package not in this host's store, is refused naming it,
        never skipped (a darwin build could pass unseen) and never a traceback."""
        store = os.path.join(self.tmp, "store")
        shut = self.pkg(store, "shut", {"tool": b"#!/bin/sh\n"})
        src = [{"kit": "repo:x"}]
        os.chmod(os.path.join(shut, "bin"), 0)
        try:
            with self.assertRaises(C.Refusal) as e:
                pot.refuse_darwin_packages(self.policy((shut, src, True)), store=store)
        finally:
            os.chmod(os.path.join(shut, "bin"), 0o755)
        self.assertIn(f"a package whose bin/ could not be read ({shut}, from kit repo:x)", e.exception.message)
        gone = os.path.join(store, "gone")
        with self.assertRaises(C.Refusal) as e:
            pot.refuse_darwin_packages(self.policy((gone, src, True)), store=store)
        self.assertIn(f"a package not in this host's store ({gone}, from kit repo:x)", e.exception.message)
        # a package with no bin/ at all is fine
        os.makedirs(os.path.join(store, "data", "share"))
        pot.refuse_darwin_packages(self.policy((os.path.join(store, "data"), src, True)), store=store)

    def test_links_followed_within_the_store_only(self):
        store = os.path.join(self.tmp, "store")
        out = os.path.join(self.tmp, "outside")
        os.makedirs(out)
        with open(os.path.join(out, "tool"), "wb") as h:
            h.write(bytes.fromhex("cffaedfe0c000001"))
        target = self.pkg(store, "tool-darwin", {"tool": bytes.fromhex("cffaedfe0c000001")})
        env = os.path.join(store, "env")
        os.makedirs(os.path.join(env, "bin"))
        os.symlink(os.path.join(out, "tool"), os.path.join(env, "bin", "outside"))
        os.symlink(os.path.join(env, "bin", "gone"), os.path.join(env, "bin", "dangling"))
        src = [{"kit": "repo:x"}]
        pot.refuse_darwin_packages(self.policy((env, src, True)), store=store)
        os.symlink(os.path.join(target, "bin", "tool"), os.path.join(env, "bin", "tool"))
        with self.assertRaises(C.Refusal) as e:
            pot.refuse_darwin_packages(self.policy((env, src, True)), store=store)
        self.assertIn(f"a package built for macOS ({env}, from kit repo:x)", e.exception.message)
        # a bin/ that is a link out of the store is not read
        env2 = os.path.join(store, "env2")
        os.makedirs(env2)
        os.symlink(out, os.path.join(env2, "bin"))
        pot.refuse_darwin_packages(self.policy((env2, src, True)), store=store)

    def test_a_host_run_is_not_checked(self):
        store = os.path.join(self.tmp, "store")
        mac = self.pkg(store, "tool-darwin", {"tool": bytes.fromhex("cffaedfe0c000001")})
        p = self.policy((mac, [{"kit": "root:k"}], True))
        del p["system"]
        pot.refuse_darwin_packages(p, store=store)


if __name__ == "__main__":
    unittest.main()
