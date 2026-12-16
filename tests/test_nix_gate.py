"""The nix binding, gated on the host nix daemon's sandbox (msb network review 3, finding 3): the relay hands a run's
builds to the host's daemon, which with `sandbox` off or relaxed, or allowed to fall back, lets a build read host files
the build user can. pot reads `sandbox` and `sandbox-fallback` once per start, as the daemon reads them and as the
caller's nix configuration sets them, and refuses the binding, on every Linux backend, when either is not sandboxed or
can't be read. Run with the other unit tests (pot-unit)."""
import os
import stat
import tempfile
import unittest

import compose as C
import pot
import test_compose as T

OK = {"sandbox": "true", "sandbox-fallback": "false"}
NIXPOL = {"context": "work", "items": [], "bindings": [{"capability": "nix", "selector": "*"}]}

# a fake host nix: `nix --extra-experimental-features nix-command config show KEY`. Its daemon's view (no NIX_CONFIG)
# is FAKE_DAEMON_SANDBOX; the caller's adds NIX_CONFIG's word. Never prints anything else.
FAKE = """#!/bin/sh
[ "$1 $2 $3 $4" = "--extra-experimental-features nix-command config show" ] || exit 2
[ $# -eq 5 ] || exit 2
echo "$5" >> "$FAKE_LOG"
case "$5" in
  sandbox) if [ -n "${NIX_CONFIG:-}" ]; then echo "${NIX_CONFIG#sandbox = }"; else echo "${FAKE_DAEMON_SANDBOX:-true}"; fi ;;
  sandbox-fallback) [ -n "${FAKE_NO_FALLBACK:-}" ] && exit 1; echo false ;;
  *) exit 1 ;;
esac
"""


class Gap(unittest.TestCase):
    def test_sandboxed(self):
        self.assertIsNone(pot.nix_sandbox_gap([("", OK), (", in your nix configuration", OK)]))

    def test_each_setting(self):
        for s, want in [
            ({"sandbox": "false"}, "the host's nix daemon builds without its sandbox: sandbox = false"),
            ({"sandbox": "relaxed"}, "the host's nix daemon lets a build out of its sandbox: sandbox = relaxed"),
            ({"sandbox-fallback": "true"},
             "the host's nix daemon builds without its sandbox where it can't make one: sandbox-fallback = true"),
            ({"sandbox": "maybe"}, "the host's nix daemon builds without its sandbox: sandbox = maybe"),
        ]:
            self.assertEqual(pot.nix_sandbox_gap([("", {**OK, **s})]), want, s)

    def test_unreadable_gates(self):
        # fail closed: a setting pot can't read is a refusal, never a pass
        self.assertEqual(pot.nix_sandbox_gap([("", {"sandbox": None, "sandbox-fallback": "false"})]),
                         "pot can't read the host nix's sandbox setting")
        self.assertEqual(pot.nix_sandbox_gap([("", {"sandbox": "true", "sandbox-fallback": None})]),
                         "pot can't read the host nix's sandbox-fallback setting")
        self.assertEqual(pot.nix_sandbox_gap([("", {})]), "pot can't read the host nix's sandbox setting")

    def test_the_callers_configuration(self):
        # a trusted caller's relay passes its own settings to the daemon: the caller's view gates too
        self.assertEqual(pot.nix_sandbox_gap([("", OK), (", in your nix configuration", {**OK, "sandbox": "false"})]),
                         "the host's nix daemon builds without its sandbox: sandbox = false, in your nix configuration")

    def test_refusal_text(self):
        self.assertEqual(
            pot.nix_gate_text("work", "the host's nix daemon builds without its sandbox: sandbox = false"),
            "pot (work): the nix binding is refused (the host's nix daemon builds without its sandbox: sandbox = false):"
            " a build the run asks for could read the host's files. Set sandbox = true and sandbox-fallback = false in"
            " the daemon's nix.conf (NixOS: nix.settings), restart it, and start the run again")


class Read(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.nix = os.path.join(self.d, "nix")
        with open(self.nix, "w") as f:
            f.write(FAKE)
        os.chmod(self.nix, stat.S_IRWXU)
        self.log = os.path.join(self.d, "log")
        self.env = {"PATH": "/usr/bin:/bin", "FAKE_LOG": self.log}

    def keys(self):
        with open(self.log) as f:
            return f.read().split()

    def test_one_key_at_a_time(self):
        # never the whole configuration, which can hold access-tokens
        self.assertEqual(pot.nix_settings(self.nix, self.env), OK)
        self.assertEqual(self.keys(), ["sandbox", "sandbox-fallback"])

    def test_unreadable(self):
        self.assertEqual(pot.nix_settings(self.nix, {**self.env, "FAKE_NO_FALLBACK": "1"}),
                         {"sandbox": "true", "sandbox-fallback": None})
        self.assertEqual(pot.nix_settings(os.path.join(self.d, "missing"), self.env),
                         {"sandbox": None, "sandbox-fallback": None})

    def test_the_daemons_view_drops_the_callers_configuration(self):
        env = {**self.env, "NIX_CONFIG": "sandbox = false", "NIX_CONF_DIR": "/x", "NIX_USER_CONF_FILES": "/y"}
        d = pot.nix_daemon_env(env)
        for k in ("NIX_CONFIG", "NIX_CONF_DIR"):
            self.assertNotIn(k, d)
        self.assertEqual(d["NIX_USER_CONF_FILES"], "")
        self.assertEqual(pot.nix_settings(self.nix, d)["sandbox"], "true")

    def test_gate(self):
        self.assertIsNone(pot.nix_gate(NIXPOL, self.nix, self.env))
        self.assertEqual(pot.nix_gate(NIXPOL, self.nix, {**self.env, "FAKE_DAEMON_SANDBOX": "false"}),
                         "the host's nix daemon builds without its sandbox: sandbox = false")
        self.assertEqual(pot.nix_gate(NIXPOL, self.nix, {**self.env, "NIX_CONFIG": "sandbox = relaxed"}),
                         "the host's nix daemon lets a build out of its sandbox: sandbox = relaxed, in your nix configuration")
        self.assertEqual(pot.nix_gate(NIXPOL, os.path.join(self.d, "missing"), self.env),
                         "pot can't read the host nix's sandbox setting")

    def test_no_binding_no_reading(self):
        self.assertIsNone(pot.nix_gate({"items": [], "bindings": []}, self.nix, self.env))
        self.assertFalse(os.path.exists(self.log))
        # no host nix: the relay's own message (needs nix on the host's PATH) stops the run
        self.assertIsNone(pot.nix_gate(NIXPOL, None, self.env))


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


if __name__ == "__main__":
    unittest.main()
