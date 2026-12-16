"""The nix binding, gated on the host nix daemon's sandbox (msb network review 3, finding 3): the relay hands a run's
builds to the host's daemon, which with `sandbox` off or relaxed, or allowed to fall back, lets a build read host files
the build user can. pot reads `sandbox` and `sandbox-fallback` once per start, as the daemon reads them and as the
caller's nix configuration sets them, and refuses the binding, on every Linux backend, when either is not sandboxed or
can't be read. Review 4, finding 2: `sandbox-paths` beyond store paths, or a `pre-build-hook`, refuses too. Run with
the other unit tests (pot-unit).

Review 5: a store-shaped `sandbox-paths` source is judged where nix's bind lands (its parent components resolved, the
last one as nix treats it), against a temporary folder standing in for the store (`store=`); and the relay needs the
root's opt-in, `trustDaemon = true` on the nix binding, which says the host's daemon is trusted with the run's builds
(its environment, `impure-env`, remote `builders` and hooks), finding 2."""
import json
import os
import stat
import subprocess
import tempfile
import types
import unittest
from unittest import mock

import bwrap
import compose as C
import pot
import test_compose as T

H = "7mc37jxbh3hlsz63s6pf4qlj05h597ii"
H2 = "0c2j1x8kb6dn4v6n9rnqawm1i3sdywvl"
NIXPOL = {"context": "work", "items": [], "bindings": [{"capability": "nix", "selector": "*"}]}
TRUSTED = {"nix": {"*": {"via": "daemon-untrusted", "trustDaemon": True}}}


def fake_store(t):
    """A folder standing in for /nix/store under T (a test's temporary folder), with nix's /bin/sh in it, and a host
    folder beside it: (store, the /bin/sh entry, the host folder)."""
    store = os.path.join(os.path.realpath(t), "store")
    os.makedirs(os.path.join(store, f"{H}-busybox-1.37.0", "bin"))
    open(os.path.join(store, f"{H}-busybox-1.37.0", "bin", "busybox"), "w").close()
    host = os.path.join(os.path.realpath(t), "host")
    os.makedirs(host)
    open(os.path.join(host, "secret"), "w").close()
    return store, f"/bin/sh={store}/{H}-busybox-1.37.0/bin/busybox", host

# a fake host nix: `nix --extra-experimental-features nix-command config show KEY`. Its daemon's view (no NIX_CONFIG)
# is FAKE_DAEMON_SANDBOX, FAKE_SANDBOX_PATHS (else nix's /bin/sh) and FAKE_HOOK (else none); the caller's is NIX_CONFIG's
# `KEY = VALUE` for its one key. Never prints anything else.
FAKE = """#!/bin/sh
[ "$1 $2 $3 $4" = "--extra-experimental-features nix-command config show" ] || exit 2
[ $# -eq 5 ] || exit 2
echo "$5" >> "$FAKE_LOG"
case "$5" in
  sandbox|sandbox-paths|pre-build-hook|allowed-impure-host-deps) case "${NIX_CONFIG:-}" in "$5 = "*) echo "${NIX_CONFIG#"$5 = "}"; exit 0 ;; esac ;;
esac
case "$5" in
  sandbox) echo "${FAKE_DAEMON_SANDBOX:-true}" ;;
  sandbox-fallback) [ -n "${FAKE_NO_FALLBACK:-}" ] && exit 1; echo false ;;
  sandbox-paths) echo "${FAKE_SANDBOX_PATHS-/bin/sh=/nix/store/7mc37jxbh3hlsz63s6pf4qlj05h597ii-busybox-1.37.0/bin/busybox}" ;;
  pre-build-hook) [ -n "${FAKE_NO_HOOK_READ:-}" ] && exit 1; echo "${FAKE_HOOK:-}" ;;
  allowed-impure-host-deps) echo "${FAKE_IMPURE_DEPS:-}" ;;
  *) exit 1 ;;
esac
"""


class Gap(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.store, self.sh, self.host = fake_store(self.t.name)
        self.ok = {"sandbox": "true", "sandbox-fallback": "false", "sandbox-paths": self.sh, "pre-build-hook": "",
                   "allowed-impure-host-deps": ""}

    def tearDown(self):
        self.t.cleanup()

    def gap(self, views):
        return pot.nix_sandbox_gap(views, store=self.store)

    def test_sandboxed(self):
        self.assertIsNone(self.gap([("", self.ok), (", in your nix configuration", self.ok)]))

    def test_the_production_store(self):
        # without the test's store, the gate judges /nix/store: a source spelled in the fake store is the host's
        self.assertEqual(pot.nix_sandbox_gap([("", self.ok)]),
                         f"the host's nix daemon binds host paths into every build's sandbox: sandbox-paths has {self.sh}")

    def test_each_setting(self):
        for s, want in [
            ({"sandbox": "false"}, "the host's nix daemon builds without its sandbox: sandbox = false"),
            ({"sandbox": "relaxed"}, "the host's nix daemon lets a build out of its sandbox: sandbox = relaxed"),
            ({"sandbox-fallback": "true"},
             "the host's nix daemon builds without its sandbox where it can't make one: sandbox-fallback = true"),
            ({"sandbox": "maybe"}, "the host's nix daemon builds without its sandbox: sandbox = maybe"),
        ]:
            self.assertEqual(self.gap([("", {**self.ok, **s})]), want, s)

    def test_sandbox_paths_beyond_the_store(self):
        # review 4, finding 2: a path bound into every build's sandbox; only store paths (nix's own /bin/sh) pass
        S = self.store
        os.makedirs(f"{S}/{H2}-bash-5.2/bin")
        open(f"{S}/{H2}-bash-5.2/bin/bash", "w").close()
        os.makedirs(f"{S}/{H2}-coreutils-9.5/bin")
        open(f"{S}/{H2}-coreutils-9.5/bin/env", "w").close()
        for v in ["", self.sh, f"/bin/sh={S}/{H2}-bash-5.2/bin/bash",
                  f"{self.sh} /usr/bin/env={S}/{H2}-coreutils-9.5/bin/env?",
                  f"{S}/{H2}-bash-5.2"]:
            self.assertIsNone(self.gap([("", {**self.ok, "sandbox-paths": v})]), v)
        for v, bad in [
            (f"{self.sh} /etc", "/etc"),
            ("/home/daniel", "/home/daniel"),
            ("/src=/home/daniel/src", "/src=/home/daniel/src"),
            ("/dev/nvidiactl?", "/dev/nvidiactl?"),
            (S, S),
            (f"/x={S}/../../etc", f"/x={S}/../../etc"),
            (f"/x={S}/{H2}-a/../../../etc", f"/x={S}/{H2}-a/../../../etc"),
            ("/x=/nix/var/nix", "/x=/nix/var/nix"),
            (f"/x={S[1:]}/{H2}-a", f"/x={S[1:]}/{H2}-a"),
            (f"/bin/sh={S}/short-busybox", f"/bin/sh={S}/short-busybox"),
        ]:
            self.assertEqual(self.gap([("", {**self.ok, "sandbox-paths": v})]),
                             f"the host's nix daemon binds host paths into every build's sandbox: sandbox-paths has {bad}", v)

    def test_sandbox_paths_resolved(self):
        # review 5, finding 1: nix lstat()s the source and binds it (or copies it, a link), so the kernel follows every
        # link in its parent components: a store-shaped source whose parents lead out of the store binds a host path
        S, host = self.store, self.host
        os.makedirs(f"{S}/{H2}-a")
        os.symlink(host, f"{S}/{H2}-a/out")                       # an absolute link out of the store
        os.symlink("../..", f"{S}/{H2}-a/up")                     # a relative one, climbing out
        os.symlink(S, f"{S}/{H2}-a/store")                        # back to the store's root
        os.symlink(f"{S}/{H}-busybox-1.37.0/bin", f"{S}/{H2}-a/bin")   # into another store path
        os.symlink(f"{host}/secret", f"{S}/{H2}-a/sh")            # the last component: nix copies the link itself
        os.symlink(f"{S}/{H2}-a/out", f"{S}/{H2}-b")              # a store path that is a link out
        for v in [f"/s={S}/{H2}-a/bin/busybox", f"/bin/sh={S}/{H2}-a/sh", f"/s={S}/{H2}-a/store/{H}-busybox-1.37.0",
                  f"/s={S}/{H2}-b"]:
            self.assertIsNone(self.gap([("", {**self.ok, "sandbox-paths": v})]), v)
        for v, to in [
            (f"/x={S}/{H2}-a/out/secret", f"{host}/secret"),
            (f"/x={S}/{H2}-a/out/secret?", f"{host}/secret"),
            (f"{S}/{H2}-a/up/host", host),
            (f"/x={S}/{H2}-b/secret", f"{host}/secret"),
            (f"/x={S}/{H2}-a/store/{H2}-a/out/secret", f"{host}/secret"),
        ]:
            self.assertEqual(self.gap([("", {**self.ok, "sandbox-paths": f"{self.sh} {v}"})]),
                             f"the host's nix daemon binds host paths into every build's sandbox: sandbox-paths has {v},"
                             f" which leads to {to}", v)

    def test_sandbox_paths_unverifiable(self):
        # a source pot can't follow (missing, `?` ones too, unreadable, a loop) refuses: the gate fails closed
        S = self.store
        os.makedirs(f"{S}/{H2}-a")
        os.symlink(f"{S}/{H2}-a/loop", f"{S}/{H2}-a/loop")
        for v, why in [
            (f"/x={S}/{H2}-gone/bin/sh", "No such file or directory"),
            (f"/x={S}/{H2}-gone?", "No such file or directory"),
            (f"/x={S}/{H2}-a/nothing", "No such file or directory"),
            (f"/x={S}/{H2}-a/loop/x", "Too many levels of symbolic links"),
        ]:
            self.assertEqual(self.gap([("", {**self.ok, "sandbox-paths": v})]),
                             f"pot can't check where the host nix's sandbox-paths entry {v} leads ({why})", v)
        if os.geteuid() != 0:
            os.makedirs(f"{S}/{H2}-c/sub")
            os.chmod(f"{S}/{H2}-c", 0)
            try:
                v = f"/x={S}/{H2}-c/sub/x"
                self.assertEqual(self.gap([("", {**self.ok, "sandbox-paths": v})]),
                                 f"pot can't check where the host nix's sandbox-paths entry {v} leads (Permission denied)")
            finally:
                os.chmod(f"{S}/{H2}-c", 0o700)

    def test_a_pre_build_hook(self):
        # review 4, finding 2: the hook can add paths to any build's sandbox
        self.assertEqual(self.gap([("", {**self.ok, "pre-build-hook": "/etc/nix/hook"})]),
                         "the host's nix daemon runs a pre-build hook, which can bind host paths into a build's sandbox: "
                         "pre-build-hook = /etc/nix/hook")

    def test_allowed_impure_host_deps(self):
        # a derivation's __impureHostDeps under one of these prefixes is bound into its sandbox (nix 2.34.6
        # derivation-builder.cc getPathsInSandbox): the run's builds would choose host paths. Refused, with the opt-in too
        self.assertEqual(self.gap([("", {**self.ok, "allowed-impure-host-deps": "/usr/lib /etc"})]),
                         "the host's nix daemon lets a build bind host paths into its sandbox: "
                         "allowed-impure-host-deps = /usr/lib /etc")
        self.assertEqual(self.gap([("", self.ok), (", in your nix configuration", {**self.ok, "allowed-impure-host-deps": "/"})]),
                         "the host's nix daemon lets a build bind host paths into its sandbox: "
                         "allowed-impure-host-deps = /, in your nix configuration")

    def test_unreadable_gates(self):
        # fail closed: a setting pot can't read is a refusal, never a pass
        self.assertEqual(self.gap([("", {"sandbox": None, "sandbox-fallback": "false"})]),
                         "pot can't read the host nix's sandbox setting")
        self.assertEqual(self.gap([("", {"sandbox": "true", "sandbox-fallback": None})]),
                         "pot can't read the host nix's sandbox-fallback setting")
        self.assertEqual(self.gap([("", {})]), "pot can't read the host nix's sandbox setting")
        for k in ("sandbox-paths", "pre-build-hook", "allowed-impure-host-deps"):
            self.assertEqual(self.gap([("", {**self.ok, k: None})]), f"pot can't read the host nix's {k} setting")

    def test_the_callers_configuration(self):
        # a trusted caller's relay passes its own settings to the daemon: the caller's view gates too
        self.assertEqual(self.gap([("", self.ok), (", in your nix configuration", {**self.ok, "sandbox": "false"})]),
                         "the host's nix daemon builds without its sandbox: sandbox = false, in your nix configuration")

    def test_refusal_text(self):
        self.assertEqual(
            pot.nix_gate_text("work", "the host's nix daemon builds without its sandbox: sandbox = false"),
            "pot (work): the nix binding is refused (the host's nix daemon builds without its sandbox: sandbox = false):"
            " a build the run asks for could read the host's files. Set sandbox = true and sandbox-fallback = false,"
            " bind only store paths in sandbox-paths and set no pre-build-hook or allowed-impure-host-deps in the"
            " daemon's nix.conf (NixOS:"
            " nix.settings), restart the daemon (pot reads nix.conf, not the running daemon), and start the run again")

    def test_refusal_text_untrusted(self):
        # review 5, finding 2: what the opt-in means, and how to give it
        self.assertEqual(
            pot.nix_gate_text("work", 'bindings.nix."*" does not mark the host\'s nix daemon trusted (trustDaemon = true)'),
            "pot (work): the nix binding is refused (bindings.nix.\"*\" does not mark the host's nix daemon trusted"
            " (trustDaemon = true)): the run's builds run with that daemon's authority and environment: a fixed-output"
            " build can read the daemon's environment (a proxy's credentials, say) and its impure-env, remote builders"
            " build on other machines, and a post-build-hook or diff-hook acts on the build's outputs. If you trust"
            " the daemon with that, set trustDaemon = true on the nix binding (nix.\"*\" = { via = \"daemon-untrusted\";"
            " trustDaemon = true; }) and start the run again")


class Read(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.nix = os.path.join(self.d, "nix")
        with open(self.nix, "w") as f:
            f.write(FAKE)
        os.chmod(self.nix, stat.S_IRWXU)
        self.log = os.path.join(self.d, "log")
        self.store, self.sh, self.host = fake_store(self.d)
        self.ok = {"sandbox": "true", "sandbox-fallback": "false", "sandbox-paths": self.sh, "pre-build-hook": "",
                   "allowed-impure-host-deps": ""}
        self.env = {"PATH": "/usr/bin:/bin", "FAKE_LOG": self.log, "FAKE_SANDBOX_PATHS": self.sh}

    def gate(self, env, bindings=TRUSTED, policy=NIXPOL, nix=None):
        return pot.nix_gate(policy, nix or self.nix, env, bindings, store=self.store)

    def keys(self):
        with open(self.log) as f:
            return f.read().split()

    def test_one_key_at_a_time(self):
        # never the whole configuration, which can hold access-tokens
        self.assertEqual(pot.nix_settings(self.nix, self.env), self.ok)
        self.assertEqual(self.keys(), ["sandbox", "sandbox-fallback", "sandbox-paths", "pre-build-hook", "allowed-impure-host-deps"])

    def test_empty_lists_read_as_empty(self):
        # an empty sandbox-paths or pre-build-hook is a value (none), not an unreadable setting
        self.assertEqual(pot.nix_settings(self.nix, {**self.env, "FAKE_SANDBOX_PATHS": ""}),
                         {**self.ok, "sandbox-paths": ""})

    def test_unreadable(self):
        self.assertEqual(pot.nix_settings(self.nix, {**self.env, "FAKE_NO_FALLBACK": "1"}),
                         {**self.ok, "sandbox-fallback": None})
        self.assertEqual(pot.nix_settings(self.nix, {**self.env, "FAKE_NO_HOOK_READ": "1"}),
                         {**self.ok, "pre-build-hook": None})
        self.assertEqual(pot.nix_settings(os.path.join(self.d, "missing"), self.env),
                         {"sandbox": None, "sandbox-fallback": None, "sandbox-paths": None, "pre-build-hook": None,
                          "allowed-impure-host-deps": None})

    def test_the_daemons_view_drops_the_callers_configuration(self):
        env = {**self.env, "NIX_CONFIG": "sandbox = false", "NIX_CONF_DIR": "/x", "NIX_USER_CONF_FILES": "/y"}
        d = pot.nix_daemon_env(env)
        for k in ("NIX_CONFIG", "NIX_CONF_DIR"):
            self.assertNotIn(k, d)
        self.assertEqual(d["NIX_USER_CONF_FILES"], "")
        self.assertEqual(pot.nix_settings(self.nix, d)["sandbox"], "true")

    def test_gate(self):
        self.assertIsNone(self.gate(self.env))
        self.assertEqual(self.gate({**self.env, "FAKE_DAEMON_SANDBOX": "false"}),
                         "the host's nix daemon builds without its sandbox: sandbox = false")
        self.assertEqual(self.gate({**self.env, "NIX_CONFIG": "sandbox = relaxed"}),
                         "the host's nix daemon lets a build out of its sandbox: sandbox = relaxed, in your nix configuration")
        self.assertEqual(self.gate({**self.env, "FAKE_SANDBOX_PATHS": f"{self.sh} /home"}),
                         "the host's nix daemon binds host paths into every build's sandbox: sandbox-paths has /home")
        self.assertEqual(self.gate({**self.env, "FAKE_HOOK": "/etc/nix/hook"}),
                         "the host's nix daemon runs a pre-build hook, which can bind host paths into a build's sandbox: "
                         "pre-build-hook = /etc/nix/hook")
        self.assertEqual(self.gate({**self.env, "NIX_CONFIG": "sandbox-paths = /srv"}),
                         "the host's nix daemon binds host paths into every build's sandbox: sandbox-paths has /srv,"
                         " in your nix configuration")
        self.assertEqual(self.gate({**self.env, "NIX_CONFIG": "pre-build-hook = /x/hook"}),
                         "the host's nix daemon runs a pre-build hook, which can bind host paths into a build's sandbox: "
                         "pre-build-hook = /x/hook, in your nix configuration")
        self.assertEqual(self.gate(self.env, nix=os.path.join(self.d, "missing")),
                         "pot can't read the host nix's sandbox setting")
        # review 5, finding 1: a link in the source's parents, read from the daemon's nix.conf
        os.makedirs(f"{self.store}/{H2}-a")
        os.symlink(self.host, f"{self.store}/{H2}-a/out")
        v = f"/x={self.store}/{H2}-a/out/secret"
        self.assertEqual(self.gate({**self.env, "FAKE_SANDBOX_PATHS": v}),
                         f"the host's nix daemon binds host paths into every build's sandbox: sandbox-paths has {v},"
                         f" which leads to {self.host}/secret")

    def test_the_daemon_trusted(self):
        # review 5, finding 2 (Daniel: an explicit opt-in): without trustDaemon = true on every nix binding the relay is
        # refused, whatever the daemon's settings: pot can't read the daemon's environment, which a fixed-output build
        # can read, and remote builders, post-build-hook, diff-hook and impure-env are the daemon's to set
        why = 'bindings.nix."*" does not mark the host\'s nix daemon trusted (trustDaemon = true)'
        for bindings in [None, {}, {"nix": {"*": {"via": "daemon-untrusted"}}},
                         {"nix": {"*": {"via": "daemon-untrusted", "trustDaemon": "true"}}},
                         {"nix": {"*": {"via": "daemon-untrusted", "trustDaemon": False}}},
                         {"nix": {"other": {"trustDaemon": True}}}]:
            self.assertEqual(self.gate(self.env, bindings), why, bindings)
        self.assertIsNone(self.gate(self.env, TRUSTED))
        # the binding that matched, by its selector; every nix binding of the run must say it
        pol = {**NIXPOL, "bindings": [{"capability": "nix", "selector": "* kit=a@x"}, {"capability": "nix", "selector": "*"}]}
        self.assertEqual(self.gate(self.env, {"nix": {"*": {"trustDaemon": True}}}, pol),
                         'bindings.nix."* kit=a@x" does not mark the host\'s nix daemon trusted (trustDaemon = true)')
        self.assertIsNone(self.gate(self.env, {"nix": {"*": {"trustDaemon": True}, "* kit=a@x": {"trustDaemon": True}}}, pol))
        # the sandbox gate holds with the opt-in or without it, and goes first
        for b in (TRUSTED, {}):
            self.assertEqual(self.gate({**self.env, "FAKE_DAEMON_SANDBOX": "false"}, b),
                             "the host's nix daemon builds without its sandbox: sandbox = false")
            self.assertEqual(self.gate({**self.env, "FAKE_IMPURE_DEPS": "/etc"}, b),
                             "the host's nix daemon lets a build bind host paths into its sandbox: "
                             "allowed-impure-host-deps = /etc")

    def test_the_daemons_reach_with_the_opt_in(self):
        # with the opt-in, remote builders, post-build-hook, diff-hook and impure-env are the trusted daemon's: pot
        # reads only the sandbox's five settings (never impure-env, whose values can be credentials)
        self.assertIsNone(self.gate(self.env, TRUSTED))
        self.assertEqual(self.keys(), ["sandbox", "sandbox-fallback", "sandbox-paths", "pre-build-hook", "allowed-impure-host-deps"] * 2)

    def test_macos(self):
        # macOS's daemon builds unsandboxed by default (its own note): no sandbox settings read, the opt-in still needed
        self.assertEqual(pot.nix_gate(NIXPOL, self.nix, self.env, {}, sandbox=False),
                         'bindings.nix."*" does not mark the host\'s nix daemon trusted (trustDaemon = true)')
        self.assertIsNone(pot.nix_gate(NIXPOL, self.nix, self.env, TRUSTED, sandbox=False))
        self.assertFalse(os.path.exists(self.log))

    def test_no_binding_no_reading(self):
        self.assertIsNone(self.gate(self.env, policy={"items": [], "bindings": []}))
        self.assertFalse(os.path.exists(self.log))
        # no host nix: the relay's own message (needs nix on the host's PATH) stops a trusted binding's run
        self.assertIsNone(pot.nix_gate(NIXPOL, None, self.env, TRUSTED, store=self.store))
        self.assertFalse(os.path.exists(self.log))

    def test_the_opt_in_without_a_host_nix(self):
        # msb network review 6: the opt-in never depends on finding nix: a nix found later (a profile switch between
        # the gate and the launch) must not start a relay the root never trusted
        self.assertEqual(pot.nix_gate(NIXPOL, None, self.env, {}, store=self.store),
                         'bindings.nix."*" does not mark the host\'s nix daemon trusted (trustDaemon = true)')
        self.assertEqual(pot.nix_gate(NIXPOL, None, self.env, {}, store=self.store, sandbox=False),
                         'bindings.nix."*" does not mark the host\'s nix daemon trusted (trustDaemon = true)')


    def test_through_compose(self):
        # the opt-in as a root writes it, through compose's policy: the binding that matched names it
        kit = {"requests": {"capabilities": [{"name": "nix"}]}}
        g = T.granted(("repo:example.com/o/r", ["capability nix"]))
        for nixb, want in [({"via": "daemon-untrusted", "trustDaemon": True}, None),
                           ({"via": "daemon-untrusted"},
                            'bindings.nix."*" does not mark the host\'s nix daemon trusted (trustDaemon = true)')]:
            r = T.root(bindings={"nix": {"*": nixb}})
            p, _ = C.compose(T.inp(r=r, workspace=[T.ws(kit=kit)], grants=g))
            self.assertEqual([b["selector"] for b in p["bindings"] if b["capability"] == "nix"], ["*"])
            self.assertNotIn("trustDaemon", json.dumps(p))     # policy.json/1 is unchanged: the gate reads the root
            self.assertEqual(self.gate(self.env, r["bindings"], p), want)


class OneDiscovery(unittest.TestCase):
    """msb network review 6: the host's nix is found once per start, in gather: the gate reads that path's settings and
    launch.json's hostTools (the relay's argv, every backend) carries that same path, never a second look."""

    def test_launch_facts_takes_the_gated_tools(self):
        host = types.SimpleNamespace(home="/h", user="u", uid=1000, gid=1000, group="u", git="git")
        gated = {"nix": "/gated/bin/nix", "ssh": "/gated/bin/ssh"}
        with mock.patch.object(pot, "host_tools", side_effect=AssertionError("a second discovery")), \
                mock.patch.object(pot, "run_git", return_value=types.SimpleNamespace(stdout="")):
            launch = pot.launch_facts(host, {}, {"items": []}, [], {}, ["x"], gated)
        self.assertEqual(launch["hostTools"], gated)

    def test_found_once(self):
        # host_tools() has one caller, gather, whose result both the gate and launch_facts use
        with open(pot.__file__) as f:
            src = f.read()
        self.assertEqual(src.count("host_tools()") - src.count("def host_tools()"), 1)
        self.assertIn('report["hostTools"] = tools = host_tools()', src)
        self.assertEqual(src.count('launch_facts(host, root, policy, ws, flags, report["argv"], report["hostTools"])'), 2)


class Why(unittest.TestCase):
    def test_on_the_host(self):
        facts = {"nixGate": "the host's nix daemon builds without its sandbox: sandbox = false"}
        self.assertEqual(pot.command_answer(NIXPOL, "nix", "pot (work):", facts, lambda i: "pot", True),
                         "pot (work): nix is not in a run here: the nix binding is refused (the host's nix daemon builds"
                         " without its sandbox: sandbox = false)")
        self.assertEqual(pot.command_answer(NIXPOL, "nix", "pot (work):", {}, lambda i: "pot", True),
                         "nix is in this run: the host's nix, through the nix capability's relay")


class Explain(unittest.TestCase):
    def test_the_capability_row(self):
        kit = {"requests": {"capabilities": [{"name": "nix"}]}}
        r = T.root(bindings={"nix": {"*": {"via": "daemon-untrusted"}}})
        p, rep = C.compose(T.inp(r=r, workspace=[T.ws(kit=kit)], grants=T.granted(("repo:example.com/o/r", ["capability nix"]))))
        flat = lambda: " ".join(C.explain_text(p, rep, r).split())
        self.assertNotIn("refused", flat())
        rep["nixGate"] = "the host's nix daemon builds without its sandbox: sandbox = false"
        self.assertIn("capability nix: untrusted daemon relay: exposes the whole store read-only, drops closure-store; "
                      "refused, no run starts (the host's nix daemon builds without its sandbox: sandbox = false)", flat())



class RelayScript(unittest.TestCase):
    """msb network review 7: the nix relay's script runs the gated nix as one word, a folder with spaces included."""

    def test_a_nix_under_a_folder_with_spaces(self):
        with tempfile.TemporaryDirectory() as d:
            folder = os.path.join(d, "my nix's")
            os.mkdir(folder)
            nix = os.path.join(folder, "nix")
            with open(nix, "w") as f:
                f.write('#!/bin/sh\nprintf "%s\\n" "$0" "$@"\n')
            os.chmod(nix, 0o700)
            relay = os.path.join(d, "nix-relay")
            with open(relay, "w") as f:
                f.write(bwrap.nix_relay_script(nix))
            os.chmod(relay, 0o500)
            out = subprocess.run([relay], capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual(out[:3], [nix, "daemon", "--stdio"])
        self.assertIn("daemon-trust-override mounted-ssh-store", out)

if __name__ == "__main__":
    unittest.main()
