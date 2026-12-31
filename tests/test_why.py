"""pot why --json's answer (contract run-env/1): what a host, host:port or git URL reaches, from a
policy. Run with the other unit tests (pot-unit)."""
import unittest

import pot

POLICY = {"context": "work", "items": [
    {"kind": "network", "class": "reach", "effective": True, "value": "github.com:443"},
    {"kind": "network", "class": "reach", "effective": False, "value": "pypi.org:443"},
    {"kind": "network", "class": "reach", "effective": True, "value": "*.example.org:443"}],
    "bindings": [{"capability": "git.fetch", "remotes": ["ssh://forgejo@platform-vm:2222/*"]}]}


class Reach(unittest.TestCase):
    def test_targets(self):
        for t, want in [
            ("github.com", ("network", "github.com:443", True)),
            ("GitHub.com:443", ("network", "github.com:443", True)),
            ("github.com:22", ("network", "github.com:22", False)),
            ("pypi.org", ("network", "pypi.org:443", False)),          # requested, not effective
            ("https://github.com/o/r.git", ("network", "github.com:443", True)),
            ("https://u@a.example.org/x", ("network", "a.example.org:443", True)),
            ("http://github.com/o/r", ("network", "github.com:80", False)),
            ("ssh://forgejo@platform-vm:2222/daniel/graft.git", ("git.fetch", "platform-vm:2222/daniel/graft", True)),
            ("git@github.com:o/r.git", ("git.fetch", "github.com/o/r", False)),
            # as the broker allows it: the user and the port are the binding's (msb network review 1, finding 1)
            ("ssh://bob@platform-vm:2222/daniel/graft.git", ("git.fetch", "platform-vm:2222/daniel/graft", False)),
            ("ssh://platform-vm:2222/daniel/graft.git", ("git.fetch", "platform-vm:2222/daniel/graft", False)),
            ("forgejo@platform-vm:daniel/graft.git", ("git.fetch", "platform-vm/daniel/graft", False)),
            ("file:///", ("file", "/", None)),     # a path: why_json answers it from the policy
        ]:
            self.assertEqual(pot.reach_of(POLICY, t), want, t)

    def test_any_remote_and_conflicting_keys(self):
        # the policy's `*` (a git.fetch request with no remote) is any remote; bindings with different keys that both
        # allow a fetch refuse it, in pot why as in the broker (msb network review 2, findings 7 and 8)
        pol = dict(POLICY, bindings=[{"capability": "git.fetch", "remotes": ["*"], "key": {"agent": True}},
                                     {"capability": "git.fetch", "remotes": ["ssh://git@a.example/t/*"], "key": {"file": "/k"}}])
        self.assertEqual(pot.reach_of(pol, "ssh://git@b.example/x"), ("git.fetch", "b.example/x", True))
        self.assertEqual(pot.reach_of(pol, "ssh://git@a.example/t/x"), ("git.fetch", "a.example/t/x", False))
        self.assertEqual(pot.answer_why(pol, "ssh://git@a.example/t/x", "/home/u", {}),
                         "pot (work): a.example/t/x matches 2 git.fetch bindings with different keys, so a fetch from "
                         "it is refused (its account would be a guess): narrow their remotes")

    def test_not_a_target(self):
        for t in ("bash", "HOME", "./x"):
            self.assertIsNone(pot.reach_of(POLICY, t))


def fixture_home():
    """The fixtures' home is /home/u. On macOS /home is an automount (realpath gives
    /System/Volumes/Data/home/…): keep it as written, as on Linux."""
    import os.path
    import sys
    from unittest import mock
    real = os.path.realpath
    if sys.platform != "darwin":
        return mock.patch.object(os.path, "realpath", real)
    return mock.patch.object(os.path, "realpath", lambda p, *a, **k: p if str(p).startswith("/home/") else real(p, *a, **k))


class Classify(unittest.TestCase):
    def setUp(self):
        p = fixture_home()
        p.start()
        self.addCleanup(p.stop)

    """F10: one classification for pot why's text and --json; a git URL is never a path."""

    def test_kinds(self):
        for t, k in [("ssh://git@h/x.git", "url"), ("git@github.com:o/r.git", "url"), ("https://h/x", "url"),
                     ("file:///tmp", "url"), ("/etc/passwd", "path"), ("~/.ssh", "path"), ("a/b", "path"),
                     ("HOME", "var"), ("pypi.org", "host"), ("h:22", "host"), ("bash", "program")]:
            self.assertEqual(pot.classify(t), k, t)

    def test_command_first(self):
        # a root kit command is a command for text and --json alike, even when a path of that name exists (R5)
        self.assertEqual(pot.classify("nix", {"nix": ["k"]}), "command")
        self.assertEqual(pot.classify("compose.py"), "path")    # an existing name with a dot is a path, not a host

    def test_requested_not_in_run(self):
        pol = dict(POLICY, workspace=[], access="write", backend={"proved": []},
                   items=[{"kind": "read", "value": "~/src/s", "class": "reach", "effective": False, "path": "/home/u/src/s",
                           "why": "not in this run", "sources": [{"kit": "root:cc@flexion", "as": "request"}]}])
        t, reached = pot.path_answer(pol, "/home/u/src/s", "~/src/s", "pot (work):", "/home/u", {}, lambda i: "cc@flexion")
        self.assertEqual((t, reached), ("pot (work): ~/src/s is requested (read) by an instance of cc, not in this run", False))

    def test_text_and_json_agree(self):
        import io, contextlib, json
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = pot.why_json(POLICY, "ssh://git@fake.example/x.git", lambda x: pot.answer_why(POLICY, x, "/home/u", {}), "/home/u")
        j = json.loads(out.getvalue())
        self.assertEqual((rc, j["kind"], j["reached"]), (1, "git.fetch", False))
        self.assertEqual(j["text"], pot.answer_why(POLICY, "ssh://git@fake.example/x.git", "/home/u", {}))
        self.assertNotIn("not in this run: pot --read", j["text"])

    def test_path_from_policy(self):
        import io, contextlib, json
        pol = dict(POLICY, items=POLICY["items"] + [{"kind": "hidden", "value": "~/.ssh", "class": "limits", "effective": True,
                                                       "sources": [{"root": "default"}], "paths": ["/home/u/.ssh"]}],
                   workspace=[], access="write", backend={"proved": []})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = pot.why_json(pol, "/home/u/.ssh/id", lambda x: pot.answer_why(pol, x, "/home/u", {}), "/home/u")
        j = json.loads(out.getvalue())
        self.assertEqual((rc, j["kind"], j["reach"], j["reached"]), (1, "file", "/home/u/.ssh/id", False))   # reach: the path as given (N-a)
        self.assertIn("is hidden by your root", j["text"])


class MissingPath(unittest.TestCase):
    def test_not_reached(self):
        import io, contextlib, json
        for t in ("nope/x.nix", "./flake.nix-not-here"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = pot.why_json(dict(POLICY, workspace=[], access="write", backend={"proved": []}), t,
                                  lambda x: pot.answer_why(dict(POLICY, workspace=[], access="write", backend={"proved": []}), x, "/home/u", {}),
                                  "/home/u", {})
            j = json.loads(out.getvalue())
            self.assertEqual((rc, j["kind"], j["reached"]), (1, "file", False), t)
            self.assertIn("no such path here", j["text"], t)


class Agree(unittest.TestCase):
    """R3-1: pot why's text and its --json come from one classification: an existing bare name (flake.nix, a
    folder), a root kit command, a host and an ssh URL, on the host and in a run."""

    def test_text_and_json_agree(self):
        import io, contextlib, json, os, tempfile
        d = tempfile.mkdtemp()
        cwd = os.getcwd()
        try:
            os.chdir(d)
            open("flake.nix", "w").close()
            os.mkdir("nix")
            pol = dict(POLICY, workspace=[{"id": "repo:x", "path": os.path.realpath(d)}], access="write",
                       backend={"proved": []}, items=[dict(i, sources=[{"kit": "root:daniel", "grant": "g"}]) for i in POLICY["items"]])
            facts = {"commands": {"claude": ["claude-code@personal"]}}
            for on_host in (True, False):
                text = lambda x: pot.answer_why(pol, x, "/home/u", facts, on_host=on_host)
                for target, kind in [("flake.nix", "file"), ("nix", "file"), ("github.com", "network"),
                                     ("ssh://forgejo@platform-vm:2222/daniel/graft.git", "git.fetch")]:
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        pot.why_json(pol, target, text, "/home/u", facts)
                    j = json.loads(out.getvalue())
                    self.assertEqual(j["kind"], kind, target)
                    self.assertEqual(j["text"], text(target), target)
                    self.assertNotIn("one run: pot --package", j["text"], target)
                    if kind == "file":
                        self.assertIn("is in the workspace", j["text"], target)
                # a root kit command: a command in the text, and not a --json target
                self.assertTrue(text("claude").startswith("claude is claude-code@personal's command"))
                with self.assertRaises(pot.Usage):
                    pot.why_json(pol, "claude", text, "/home/u", facts)
        finally:
            os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()


class Capability(unittest.TestCase):
    """pot why NAME for a capability name: answered from the policy's items (in effect, withheld, not granted, no
    binding), never as a host (git.sign) or a program (mcp)."""

    def compose(self, context, bindings=True, grants=True):
        import compose as C
        from test_compose import granted, inp, root
        r = root(kits={"cc": {"commands": {"claude": {"requests": {
            "capabilities": [{"name": "git.sign"}, {"name": "mcp", "server": "m"}]}}}}},
            contexts={"reviewer": {"extends": "dispatch", "access": "read", "withhold": ["git.sign", "mcp"]},
                      "researcher": {"extends": "inspect"}, "offline": {"network": "none"}},
            bindings={"git.sign": {"*": {"key": {"file": "~/.ssh/agent_signing"}}},
                      "mcp": {"m": {"url": "https://mcp.example.com/mcp", "env": "MK", "from": {"file": "~/.config/mk"}}}} if bindings else {})
        g = granted(("root:cc", ["capability git.sign", "capability mcp m"])) if grants else None
        p, rep = C.compose(inp(r=r, context=context, argv=["claude"], grants=g))
        return p, pot.why_facts(p, rep, r)

    def test_classify(self):
        for t in ("git.sign", "mcp", "credential", "status.relay", "git.push"):
            self.assertEqual(pot.classify(t), "capability", t)
        self.assertEqual(pot.classify("nix"), "program")     # nix keeps its own answer (the relay, or the program)

    def test_in_effect(self):
        p, f = self.compose("work")
        self.assertEqual(pot.answer_why(p, "git.sign", "/home/u", f),
                         'git.sign is in this run: host signing relay (commits of this run\'s only), key '
                         '~/.ssh/agent_signing (bindings.git.sign."*")')
        self.assertTrue(pot.answer_why(p, "git.sign", "/home/u", f, on_host=True).startswith("git.sign is in a run here: "))
        self.assertTrue(pot.answer_why(p, "mcp", "/home/u", f).endswith('(bindings.mcp."m")'))

    def test_withheld(self):
        p, f = self.compose("reviewer")
        self.assertEqual(pot.answer_why(p, "git.sign", "/home/u", f),
                         "pot (reviewer): git.sign is withheld by context reviewer (contexts.reviewer.withhold); "
                         "cc's grant holds it in other contexts")
        p, f = self.compose("reviewer", grants=False)
        self.assertEqual(pot.answer_why(p, "mcp", "/home/u", f),
                         "pot (reviewer): mcp is withheld by context reviewer (contexts.reviewer.withhold)")
        p, f = self.compose("researcher")
        self.assertEqual(pot.answer_why(p, "git.sign", "/home/u", f),
                         "pot (researcher): git.sign is withheld by context researcher (the inspect view); "
                         "cc's grant holds it in other contexts")

    def test_not_granted_and_no_binding(self):
        p, f = self.compose("work", grants=False)
        self.assertEqual(pot.answer_why(p, "git.sign", "/home/u", f),
                         "pot (work): git.sign is requested by cc, not granted: pot grant cc")
        p, f = self.compose("work", bindings=False)
        self.assertEqual(pot.answer_why(p, "git.sign", "/home/u", f),
                         "pot (work): git.sign is granted to cc, with no binding: bindings.git.sign")
        p, f = self.compose("work")
        self.assertEqual(pot.answer_why(p, "git.push", "/home/u", f),
                         "pot (work): git.push is not in this run: no kit here requests it")

    def test_carried_withheld(self):
        # a withheld MCP's variable is not carried: pot why VAR says so from the run's context
        p, f = self.compose("work")
        self.assertIn("MK", f["carried"])
        p, f = self.compose("reviewer")
        self.assertNotIn("MK", f["carried"])

    def test_var_of_a_withheld_capability(self):
        # pot why VAR follows the run's context as pot why CAPABILITY does: a variable a withheld capability would
        # carry is answered with why (the context, or inspect's view), never as an unknown variable with an --env fix
        # (which would hand the run the key the context keeps out)
        for context, want in (
                ("researcher", 'pot (researcher): MK would be carried by cc\'s mcp (bindings.mcp."m"), withheld by '
                               "context researcher (the inspect view)"),
                ("inspect", 'pot (inspect): MK would be carried by cc\'s mcp (bindings.mcp."m"), withheld by '
                            "context inspect (the inspect view)"),
                ("reviewer", 'pot (reviewer): MK would be carried by cc\'s mcp (bindings.mcp."m"), withheld by '
                             "context reviewer (contexts.reviewer.withhold)"),
                ("offline", 'pot (offline): MK would be carried by cc\'s mcp (bindings.mcp."m"), not delivered: '
                            "context offline has no network")):
            p, f = self.compose(context)
            with self.subTest(context=context):
                self.assertEqual(pot.answer_why(p, "MK", "/home/u", f), want)
                self.assertEqual(pot.answer_why(p, "MK", "/home/u", f, on_host=True), want)
        p, f = self.compose("researcher", bindings=False)
        self.assertEqual(pot.answer_why(p, "MK", "/home/u", f).split("\n")[0], "pot (researcher): MK is not in this run.")
        self.assertTrue(pot.answer_why(self.compose("work")[0], "MK", "/home/u", self.compose("work")[1])
                        .startswith("MK is carried by cc's mcp"))


class Nix(unittest.TestCase):
    """Review of c610aa5, finding 2: pot why nix gives the nix capability's answer (in effect, withheld, not granted,
    no binding) as well as the program's, which stays where it applies."""

    def compose(self, context="work", bindings=True, grants=True, request=True):
        import compose as C
        from test_compose import granted, inp, root
        r = root(kits={"cc": {"commands": {"claude": {"requests": {
            "capabilities": [{"name": "nix"}] if request else []}}}}},
            contexts={"reader": {"withhold": ["nix"]}},
            bindings={"nix": {"*": {"via": "daemon-untrusted", "trustDaemon": True}}} if bindings else {})
        g = granted(("root:cc", ["capability nix"])) if grants and request else None
        p, rep = C.compose(inp(r=r, context=context, argv=["claude"], grants=g))
        return p, pot.why_facts(p, rep, r)

    def test_in_effect(self):
        p, f = self.compose()
        self.assertEqual(pot.answer_why(p, "nix", "/home/u", f),
                         "nix is in this run: the host's nix, through the nix capability's relay")

    def test_withheld(self):
        p, f = self.compose("reader")
        lines = pot.answer_why(p, "nix", "/home/u", f).split("\n")
        self.assertEqual(lines[0], "pot (reader): nix is withheld by context reader (contexts.reader.withhold); "
                                   "cc's grant holds it in other contexts")
        self.assertEqual(lines[1], "pot (reader): nix is not in this run.")     # and the program's answer, as before
        self.assertIn("--package PKG", lines[2])

    def test_not_granted_and_no_binding(self):
        p, f = self.compose(grants=False)
        self.assertEqual(pot.answer_why(p, "nix", "/home/u", f).split("\n")[:2],
                         ["pot (work): nix is requested by cc, not granted: pot grant cc", "pot (work): nix is not in this run."])
        p, f = self.compose(bindings=False)
        self.assertEqual(pot.answer_why(p, "nix", "/home/u", f).split("\n")[0],
                         "pot (work): nix is granted to cc, with no binding: bindings.nix")

    def test_no_request(self):
        # nothing requests the capability and nothing withholds it: the program's answer alone, as before
        p, f = self.compose(request=False)
        self.assertEqual(pot.answer_why(p, "nix", "/home/u", f).split("\n")[0], "pot (work): nix is not in this run.")

    def test_a_nix_folder_here(self):
        # re-review of c610aa5..a43f4c7: from a folder holding nix/ (pot's own checkout), `nix` classifies as a path;
        # the capability's answer still comes first, then the path's, unchanged
        import os
        import tempfile
        d = tempfile.mkdtemp()
        os.mkdir(os.path.join(d, "nix"))
        cwd = os.getcwd()
        os.chdir(d)
        try:
            self.assertEqual(pot.classify("nix"), "path")
            p, f = self.compose("reader")
            lines = pot.answer_why(p, "nix", "/home/u", f).split("\n")
            self.assertEqual(lines[0], "pot (reader): nix is withheld by context reader (contexts.reader.withhold); "
                                       "cc's grant holds it in other contexts")
            path = os.path.realpath("nix")
            self.assertEqual(lines[1:], pot.path_answer(p, path, path, "pot (reader):", "/home/u", f,
                                                        lambda i: "pot")[0].split("\n"))
            p, f = self.compose(grants=False)
            self.assertEqual(pot.answer_why(p, "nix", "/home/u", f).split("\n")[0],
                             "pot (work): nix is requested by cc, not granted: pot grant cc")
            p, f = self.compose(bindings=False)
            self.assertEqual(pot.answer_why(p, "nix", "/home/u", f).split("\n")[0],
                             "pot (work): nix is granted to cc, with no binding: bindings.nix")
            # in effect, or nothing requests it: the path's answer alone, as before
            for p, f in (self.compose(), self.compose(request=False)):
                self.assertNotIn("bindings.nix", pot.answer_why(p, "nix", "/home/u", f))
                self.assertNotIn("withheld", pot.answer_why(p, "nix", "/home/u", f))
        finally:
            os.chdir(cwd)
