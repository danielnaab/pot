"""Unit tests for pot's composition (core/compose.py): identity, normalisation, digests,
grants, merge rules, contexts, and policy.json v1's shape. Run from `nix flake check` (pot-unit), or
here: cd core && python3 -m unittest discover -s ../tests -t ."""
import copy
import json
import unittest

import compose as C

HOME = "/home/u"


def root(**kw):
    r = {"version": 1, "name": "t", "grantsFile": "/state/grants.json", "stateDir": "/state/pot", "kits": {},
         "contexts": {}, "hidden": [], "standard": ["/nix/store/aaa-bash"], "tools": [], "rootRepos": [],
         "repoKits": {}, "bindings": {}, "defaultContext": "work",
         # root.nix's floor (nix/root.nix): agents' folders and credential stores
         "baseHidden": ["~/.claude", "~/.claude.json", "~/.pi/agent/auth.json", "~/.codex/auth.json",
                        "~/.local/share/opencode/auth.json"],
         "baseProtect": ["**/.claude", "**/.pi", "**/.codex"], "agentMarkers": ["CODEX_SANDBOX"],
         "sealedProtect": ["**/.pi"]}
    r.update(kw)
    return r


def ws(ident="repo:example.com/o/r", top="/home/u/src/r", kit=None, scions=(), tree="sha256-t"):
    return {"id": ident, "top": top, "common": top + "/.git", "origin": None, "originKey": None,
            "repoKit": {"manifest": kit, "file": "flake.nix (perSystem)"} if kit is not None else None,
            "rootRepoKits": [], "scions": list(scions), "tree": tree, "flakeDir": None}


def inp(r=None, context="work", argv=(), flags=None, workspace=None, grants=None, env=None, probe=None):
    return {"root": r or root(), "context": context, "argv": list(argv), "flags": flags or {},
            "workspace": [ws()] if workspace is None else workspace,
            "grants": grants or C.parse_grants(None), "machine": "m1", "run": "abcd",
            "probe": probe if probe is not None else ["closure-store", "own-netns", "own-pidns", "no-tiocsti",
                                                      "protected-as-mounts", "in-place", "root-files"],
            "backendName": "bubblewrap", "stateDir": "/state/pot",
            "host": {"home": HOME, "user": "u", "env": env or {}, "resolve": {}, "hidden": {}, "tz": "UTC"}}


def granted(*pairs):
    g = C.parse_grants(None)
    for ident, reqs in pairs:
        C.write_grant(g, ident, reqs, None, "m1", "today", False)
    return g


class Normalise(unittest.TestCase):
    # first checks, item 12
    CASES = [
        ("git@github.com:danielnaab/notebook-kit.git", "github.com/danielnaab/notebook-kit"),
        ("ssh://git@github.com/danielnaab/notebook-kit", "github.com/danielnaab/notebook-kit"),
        ("ssh://git@github.com:22/danielnaab/notebook-kit.git", "github.com/danielnaab/notebook-kit"),
        ("https://GitHub.com/DanielNaab/Notebook-Kit/", "github.com/danielnaab/notebook-kit"),
        ("https://github.com:443/danielnaab/notebook-kit.git/", "github.com/danielnaab/notebook-kit"),
        ("https://user:TOKEN@github.com/danielnaab/notebook-kit.git", "github.com/danielnaab/notebook-kit"),
        ("https://github.com/GSA-TTS/agentic-coding-quickstart.git", "github.com/gsa-tts/agentic-coding-quickstart"),
        ("ssh://forgejo@platform-vm:2222/daniel/graft.git", "platform-vm:2222/daniel/graft"),
        ("https://platform-vm:3000/daniel/graft.git", "platform-vm:3000/daniel/graft"),
        ("forgejo@platform-vm:daniel/graft.git", "platform-vm/daniel/graft"),
        ("ssh://forgejo@platform-vm:2222/daniel/Graft.git", "platform-vm:2222/daniel/Graft"),
        ("https://example.org//a//b.git?x=1#f", "example.org/a/b"),
    ]

    def test_table(self):
        for url, key in self.CASES:
            self.assertEqual(C.normalise_origin(url), key, url)

    def test_local(self):
        self.assertIsNone(C.normalise_origin("/home/u/src/garden"))
        self.assertIsNone(C.normalise_origin("file:///srv/x.git"))

    def test_no_token_anywhere(self):
        self.assertNotIn("TOKEN", C.repo_identity("https://u:TOKEN@x.org/a.git", "m", "/c"))
        self.assertNotIn("TOKEN", C.scion_identity("https://u:TOKEN@x.org/a"))

    def test_identity_forms(self):
        self.assertEqual(C.repo_identity("ssh://forgejo@platform-vm:2222/daniel/flexion-assistant.git", "m", "/c"),
                         "repo:platform-vm:2222/daniel/flexion-assistant")
        self.assertEqual(C.repo_identity(None, "platform-vm", "/home/u/scratch/.git"),
                         "repo:platform-vm:/home/u/scratch/.git")
        self.assertTrue(C.is_local_identity("repo:platform-vm:/home/u/scratch/.git"))
        self.assertFalse(C.is_local_identity("repo:platform-vm:2222/daniel/x"))
        self.assertEqual(C.scion_identity("https://github.com/danielnaab/meeting-kit"),
                         "git:https://github.com/danielnaab/meeting-kit")


class Requests(unittest.TestCase):
    def reqs(self, r):
        return C.parse_requests(r, "k", HOME)

    def test_canonical_paths(self):
        a = self.reqs({"read": ["/home/u/src/agent-skills/"], "write": ["~/x//y/./z"]})
        self.assertEqual([x.canonical for x in a], ["read ~/src/agent-skills", "write ~/x/y/z"])

    def test_dotdot_refused(self):
        with self.assertRaisesRegex(C.KitError, r"\.\."):
            self.reqs({"read": ["~/a/../b"]})

    def test_relative_refused(self):
        with self.assertRaises(C.KitError):
            self.reqs({"read": ["src"]})

    def test_network(self):
        a = self.reqs({"network": ["api.anthropic.com", "x.org:8443", "*.npmjs.org"]})
        self.assertEqual([(x.canonical, x.cls) for x in a], [
            ("network api.anthropic.com:443", "ordinary"), ("network x.org:8443", "ordinary"),
            ("network *.npmjs.org:443", "powerful")])
        for bad in ("https://x", "x:0", "x:70000", "host-loopback:80", {"host": "x", "via": "forward"}):
            with self.assertRaises(C.KitError, msg=bad):
                self.reqs({"network": [bad]})

    def test_classes(self):
        a = self.reqs({"read": ["~/r"], "write": ["~/w"], "socket": ["~/s"], "env": ["A", {"name": "B", "secret": True}],
                       "state": [{"name": "c", "at": "~/.c"}, {"name": "d", "shared": True}], "unsandboxed": True,
                       "capabilities": [{"name": "status.relay"}, {"name": "git.fetch", "remote": "ssh://h/*"},
                                        {"name": "credential", "host": "api.anthropic.com", "env": "T"},
                                        {"name": "mcp", "server": "metamcp"}, {"name": "nix"}]})
        got = {x.canonical: x.cls for x in a}
        self.assertEqual(got, {
            "read ~/r": "ordinary", "write ~/w": "powerful", "socket ~/s": "powerful", "env A": "ordinary",
            "env B": "ordinary", "state c": "ordinary", "state d shared": "powerful", "unsandboxed": "powerful",
            "capability status.relay": "ordinary", "capability git.fetch ssh://h/*": "ordinary",
            "capability credential api.anthropic.com env=T": "powerful", "capability mcp metamcp": "powerful",
            "capability nix": "powerful"})

    def test_unknown_kind_and_field(self):
        with self.assertRaisesRegex(C.KitError, "not a request kind"):
            self.reqs({"paths": []})
        with self.assertRaisesRegex(C.KitError, "unknown to this version"):
            self.reqs({"capabilities": [{"name": "nix", "store": "x"}]})
        with self.assertRaisesRegex(C.KitError, "not a capability"):
            self.reqs({"capabilities": [{"name": "git.pull"}]})

    def test_reserved_capabilities_parse(self):
        for c in ("git.push", "git.sign", "ops.read", "delegate"):
            self.assertEqual(self.reqs({"capabilities": [{"name": c}]})[0].cls, "powerful")


class Kits(unittest.TestCase):
    def test_unknown_field(self):
        with self.assertRaisesRegex(C.KitError, "not a kit field"):
            C.validate_kit({"sandbox": {}}, "f", HOME)

    def test_owned_env(self):
        for n in ("PATH", "HOME", "TZ", "GRAFT_SANDBOX_X", "POT", "POT_X", "HTTPS_PROXY", "NIX_REMOTE", "BASH_ENV", "SSL_CERT_FILE"):
            with self.assertRaisesRegex(C.KitError, "pot's own", msg=n):
                C.validate_kit({"env": {"set": {n: "x"}}}, "f", HOME)

    def test_protect_forms(self):
        C.validate_kit({"protect": ["a/b", "**/x", ".githooks"]}, "f", HOME)
        for bad in ("/abs", "~/x", "a/../b", "a*", "**/a/b"):
            with self.assertRaises(C.KitError, msg=bad):
                C.validate_kit({"protect": [bad]}, "f", HOME)

    def test_command_requests_counted(self):
        r = C.validate_kit({"requests": {"read": ["~/a"]}, "commands": {"c": {"requests": {"network": ["x.org"]}}}}, "f", HOME)
        self.assertEqual([(x.canonical, x.command) for x in r], [("read ~/a", None), ("network x.org:443", "c")])


class Digests(unittest.TestCase):
    def test_order_and_duplicates(self):
        self.assertEqual(C.digest(["b", "a", "a"]), C.digest(["a", "b"]))
        self.assertTrue(C.digest(["a"]).startswith("sha256-"))
        self.assertNotEqual(C.digest(["a"]), C.digest(["a", "b"]))

    def test_machine_independent(self):
        a = C.parse_requests({"read": ["/home/u/src/x"]}, "k", "/home/u")
        b = C.parse_requests({"read": ["/Users/u/src/x"]}, "k", "/Users/u")
        self.assertEqual(C.digest([x.canonical for x in a]), C.digest([x.canonical for x in b]))


class Grants(unittest.TestCase):
    def test_parse_errors(self):
        for bad in ("{", '{"version": 2, "canonical": 1}', '{"version": 1, "canonical": 1, "x": 1}',
                    '{"version":1,"canonical":1,"grants":{"root:a":{"digest":"sha256-x","requests":["a"]}}}'):
            with self.assertRaisesRegex(C.Refusal, "every run stops"):
                C.parse_grants(bad)

    def test_round_trip(self):
        g = granted(("root:a", ["network x:443"]))
        self.assertEqual(C.parse_grants(C.grants_dump(g)), g)

    def test_status(self):
        g = granted(("root:a", ["network x:443", "read ~/r"]))
        st = lambda reqs, **kw: C.grant_status("root:a", "root", reqs, False, None, g, "m1", **kw)["status"]
        self.assertEqual(st(["network x:443"]), "match")          # asking for less needs no approval
        self.assertEqual(st(["network y:443"]), "grown")
        self.assertEqual(st([]), "none")
        self.assertEqual(C.grant_status("root:b", "root", ["x"], False, None, g, "m1")["status"], "never")
        self.assertEqual(C.grant_status("git:u", "scion", ["x"], False, None, g, "m1", verified=False)["status"], "unverified")

    def test_source(self):
        g = C.parse_grants(None)
        C.write_grant(g, "git:u", ["capability nix"], {"commit": "c1", "tag": "v1.0.0"}, "m1", "t", False)
        s = lambda src, powerful=True: C.grant_status("git:u", "scion", ["capability nix"], powerful, src, g, "m1")["status"]
        self.assertEqual(s({"commit": "c1", "tag": "v1.0.0"}), "match")
        self.assertEqual(s({"commit": "c2", "tag": "v1.1.0"}), "source")
        self.assertEqual(s({"commit": "c2", "tag": "v1.1.0"}, powerful=False), "match")   # ordinary: digest alone
        # root kits carry no source (§7.4)
        C.write_grant(g, "root:k", ["capability nix"], None, "m1", "t", False)
        self.assertEqual(C.grant_status("root:k", "root", ["capability nix"], True, {"x": 1}, g, "m1")["status"], "match")

    def test_machine_sections(self):
        g = C.parse_grants(None)
        self.assertEqual(C.write_grant(g, "root:c", ["network api.anthropic.com:443"], None, "m1", "t", False), "grants")
        # a superset on m1: the shared entry (a run only gets what its own machine's kit asks for)
        self.assertEqual(C.write_grant(g, "root:c", ["network api.anthropic.com:443", "env A"], None, "m1", "t", False), "grants")
        self.assertEqual(g["grants"]["root:c"]["requests"], ["env A", "network api.anthropic.com:443"])
        # asking for less needs no approval: m2's smaller set matches the shared entry
        self.assertEqual(C.grant_status("root:c", "root", ["network api.anthropic.com:443"], False, None, g, "m2")["status"], "match")
        # diverging sets (Bedrock on m2): m2's section, the shared entry unchanged
        shared = copy.deepcopy(g["grants"]["root:c"])
        self.assertEqual(C.write_grant(g, "root:c", ["network bedrock:443"], None, "m2", "t", False), "machines.m2")
        self.assertEqual(g["grants"]["root:c"], shared)
        self.assertEqual(C.grant_status("root:c", "root", ["network bedrock:443"], False, None, g, "m2")["status"], "match")
        self.assertEqual(C.grant_status("root:c", "root", ["network bedrock:443"], False, None, g, "m1")["status"], "grown")
        # m2 later asks for a superset of the shared entry: back to the shared section, m2's entry gone
        self.assertEqual(C.write_grant(g, "root:c", ["network api.anthropic.com:443", "env A", "network bedrock:443"], None, "m2", "t", False), "grants")
        self.assertNotIn("m2", g["machines"])
        # no remote: its machine's section
        self.assertEqual(C.write_grant(g, "repo:m1:/s/.git", ["read ~/x"], None, "m1", "t", True), "machines.m1")
        self.assertEqual(C.revoke_grant(g, "root:c", "m2"), "grants")
        self.assertIsNone(C.revoke_grant(g, "root:c", "m2"))

    def test_arrived(self):
        a = granted(("root:a", ["x"]))
        b = copy.deepcopy(a)
        C.write_grant(b, "root:a", ["x", "y"], None, "m1", "t", False)
        C.write_grant(b, "root:b", ["z"], None, "m1", "t", False)
        self.assertEqual(C.arrived(a, b), ["root:a", "root:b"])
        self.assertEqual(C.arrived(a, a), [])


class Contexts(unittest.TestCase):
    def test_builtin_and_extends(self):
        r = root(contexts={"readonly": {"extends": "work", "access": "read"}})
        c = C.resolve_context(r, "readonly")
        self.assertEqual((c["mode"], c["access"], c["view"]), ("in-place", "read", None))
        self.assertEqual(C.resolve_context(r, "inspect")["view"], "inspect")

    def test_errors(self):
        with self.assertRaises(C.Refusal):
            C.resolve_context(root(), "nope")
        with self.assertRaises(C.Refusal):
            C.resolve_context(root(contexts={"a": {"extends": "b"}, "b": {"extends": "a"}}), "a")
        with self.assertRaises(C.Refusal):
            C.resolve_context(root(contexts={"a": {"grants": []}}), "a")
        with self.assertRaises(C.KitError):
            C.validate_root(root(contexts={"why": {}}))

    # withhold: a context keeps named capabilities out of its runs (a limit; grants and digests do not move)
    def withholding(self, bindings=True, grants=True, **ctx):
        contexts = {"reviewer": {"extends": "dispatch", "access": "read", "withhold": ["git.sign", "mcp"], **ctx}}
        r = root(kits={"cc": {"commands": {"claude": {"requests": {
            "network": ["api.example.com"],
            "capabilities": [{"name": "git.sign"}, {"name": "mcp", "server": "m"}]}}}}},
            contexts=contexts,
            bindings={"git.sign": {"*": {"key": {"file": "~/.ssh/agent_signing"}}},
                      "mcp": {"m": {"url": "https://mcp.example.com/mcp", "env": "MK", "from": {"file": "~/.config/mk"}}}} if bindings else {})
        g = granted(("root:cc", ["network api.example.com:443", "capability git.sign", "capability mcp m"])) \
            if grants else None
        return r, g

    def test_withhold_resolved(self):
        r, _ = self.withholding()
        self.assertEqual(C.resolve_context(r, "reviewer")["withhold"], ["git.sign", "mcp"])
        self.assertEqual(C.resolve_context(r, "work")["withhold"], [])
        # reserved names that no release binds yet are accepted (a context may withhold git.push before it ships)
        r = root(contexts={"a": {"withhold": ["git.push", "ops.read", "delegate"]}})
        self.assertEqual(C.resolve_context(r, "a")["withhold"], ["delegate", "git.push", "ops.read"])

    def test_withhold_overrides_along_extends(self):
        r = root(contexts={"a": {"withhold": ["git.sign"]}, "b": {"extends": "a", "withhold": ["mcp"]},
                           "c": {"extends": "a"}, "d": {"extends": "a", "withhold": []}})
        self.assertEqual(C.resolve_context(r, "b")["withhold"], ["mcp"])
        self.assertEqual(C.resolve_context(r, "c")["withhold"], ["git.sign"])
        self.assertEqual(C.resolve_context(r, "d")["withhold"], [])

    def test_withhold_inspect_floor(self):
        # inspect's view withholds mcp and git.sign whatever the field says: a context extending inspect, or a root
        # changing inspect itself, can't regain them
        r = root(contexts={"researcher": {"extends": "inspect", "withhold": []},
                           "inspect": {"withhold": ["nix"]}})
        self.assertEqual(C.resolve_context(r, "researcher")["withhold"], ["git.sign", "mcp"])
        self.assertEqual(C.resolve_context(r, "inspect")["withhold"], ["git.sign", "mcp", "nix"])
        self.assertEqual(C.resolve_context(root(), "inspect")["withhold"], ["git.sign", "mcp"])
        rr, g = self.withholding()
        rr["contexts"]["researcher"] = {"extends": "inspect", "withhold": []}
        p, rep = C.compose(inp(r=rr, context="researcher", argv=["claude"], grants=g))
        caps = {i["value"]: (i["effective"], i.get("why")) for i in p["items"] if i["kind"] == "capability"}
        self.assertEqual(caps, {"git.sign": (False, "withheld by context researcher"),
                                "mcp": (False, "withheld by context researcher")})
        self.assertEqual((p["bindings"], rep["bindingFiles"]), ([], []))

    def test_withhold_refusals(self):
        with self.assertRaisesRegex(C.Refusal, r"pot: context a: withhold: git\.pull is not a capability \(status\.relay, git\.fetch"):
            C.resolve_context(root(contexts={"a": {"withhold": ["git.pull"]}}), "a")
        with self.assertRaisesRegex(C.Refusal, "pot: context a: withhold: a list of capability names"):
            C.resolve_context(root(contexts={"a": {"withhold": "git.sign"}}), "a")
        for c in ({"host": {"withhold": ["git.sign"]}}, {"h2": {"extends": "host", "withhold": ["mcp"]}}):
            n = next(iter(c))
            with self.subTest(c=c), self.assertRaisesRegex(
                    C.Refusal, f"pot: context {n}: withhold: a host context runs no sandbox, so it has nothing to withhold"):
                C.resolve_context(root(contexts=c), n)
        with self.assertRaises(C.Refusal):
            C.validate_root(root(contexts={"a": {"withhold": ["nope"]}}))
        # inspect's floor is checked too: a root that makes inspect (or a context extending it) a host context is
        # refused, whatever its own field says (review of c610aa5, finding 1)
        for c, n in (({"inspect": {"mode": "none", "withhold": []}}, "inspect"),
                     ({"inspect": {"mode": "none"}}, "inspect"),
                     ({"r": {"extends": "inspect", "mode": "none"}}, "r")):
            with self.subTest(c=c), self.assertRaisesRegex(
                    C.Refusal, f"pot: context {n}: withhold: a host context runs no sandbox, so it has nothing to withhold "
                               r"\(inspect's view withholds git\.sign mcp\)"):
                C.resolve_context(root(contexts=c), n)
            with self.subTest(c=c), self.assertRaises(C.Refusal):
                C.validate_root(root(contexts=c))
        C.validate_root(root(contexts={"h2": {"extends": "host", "withhold": []}}))

    def test_withhold_compose(self):
        r, g = self.withholding()
        p, rep = C.compose(inp(r=r, context="work", argv=["claude"], grants=g))
        self.assertEqual(sorted(b["capability"] for b in p["bindings"]), ["git.sign", "mcp"])
        self.assertEqual([f["capability"] for f in rep["bindingFiles"]], ["mcp"])
        self.assertEqual(rep["withheld"], [])
        work_grants = p["grants"]
        p, rep = C.compose(inp(r=r, context="reviewer", argv=["claude"], grants=g))
        caps = {i["value"]: (i["effective"], i.get("why"), i.get("binding")) for i in p["items"] if i["kind"] == "capability"}
        self.assertEqual(caps, {"git.sign": (False, "withheld by context reviewer", None),
                                "mcp": (False, "withheld by context reviewer", None)})
        self.assertEqual(p["bindings"], [])
        self.assertEqual(rep["bindingFiles"], [])      # a missing key file of a withheld binding stops nothing
        self.assertEqual(rep["noBinding"], [])
        self.assertEqual([(k, r.value) for k, r in rep["withheld"]], [("root:cc", "git.sign"), ("root:cc", "mcp")])
        # grants are untouched: same digests, same status
        self.assertEqual(p["grants"], work_grants)
        self.assertTrue(all(x["match"] for x in p["grants"]))
        self.assertEqual({k["kit"]: k["status"] for k in rep["kits"]}["root:cc"], "match")

    def test_withhold_before_the_binding(self):
        # review of c610aa5, finding 4: withholding is decided before the binding lookup. A withheld request is never
        # bound; the one lookup left asks only, for a granted request, whether the run would otherwise have had it
        # (the startup note). An ungranted withheld request is never looked up at all.
        from unittest import mock
        real, seen = C.find_binding, []

        def spy(bindings, r, kit_id):
            seen.append(r.value)
            return real(bindings, r, kit_id)
        for grants, looked in ((False, []), (True, ["git.sign", "mcp"])):
            r, g = self.withholding(grants=grants)
            seen.clear()
            with mock.patch.object(C, "find_binding", spy):
                p, rep = C.compose(inp(r=r, context="reviewer", argv=["claude"], grants=g))
            with self.subTest(grants=grants):
                self.assertEqual(seen, looked)
                self.assertEqual(p["bindings"], [])
                self.assertNotIn("binding", str([i for i in p["items"] if i["kind"] == "capability"]))

    def test_withhold_precedence(self):
        # withheld comes before "not granted" and "no binding"; and only a capability the run would have had is noted
        for bindings, grants in ((False, True), (True, False), (False, False)):
            r, g = self.withholding(bindings=bindings, grants=grants)
            p, rep = C.compose(inp(r=r, context="reviewer", argv=["claude"], grants=g))
            caps = {i["value"]: (i["effective"], i.get("why")) for i in p["items"] if i["kind"] == "capability"}
            with self.subTest(bindings=bindings, grants=grants):
                self.assertEqual(caps, {"git.sign": (False, "withheld by context reviewer"),
                                        "mcp": (False, "withheld by context reviewer")})
                self.assertEqual((rep["noBinding"], rep["withheld"], rep["bindingFiles"]), ([], [], []))

    def test_withhold_startup_and_explain(self):
        import pot
        r, g = self.withholding()
        p, rep = C.compose(inp(r=r, context="reviewer", argv=["claude"], grants=g))
        line = pot.startup_line(p, rep, [], r)
        self.assertIn(" · git.sign mcp withheld (context reviewer) · ", line)
        t = C.explain_text(p, rep, r)
        self.assertIn("context    reviewer: clone (scratch), access read, bubblewrap; withholds git.sign mcp", t)
        self.assertRegex(t, r"capability +git\.sign +cc: withheld by context reviewer")
        # nothing removed that the run would have had: no note, though the context row still says it withholds
        r, g = self.withholding(bindings=False)
        p, rep = C.compose(inp(r=r, context="reviewer", argv=["claude"], grants=g))
        self.assertNotIn("withheld", pot.startup_line(p, rep, [], r))
        self.assertIn("; withholds git.sign mcp", C.explain_text(p, rep, r))
        # inspect's floor shows on its row
        p, rep = C.compose(inp(context="inspect"))
        self.assertIn("context    inspect: in-place, access read, bubblewrap; withholds git.sign mcp", C.explain_text(p, rep, root()))
        p, rep = C.compose(inp())
        self.assertNotIn("withholds", C.explain_text(p, rep, root()))

    def test_no_network_no_mcp(self):
        # a context with network "none" can't reach an MCP server, so its key is not delivered: the request is not in
        # effect (why: no network), never bound, its key file not checked; the startup line and pot explain say so
        import pot
        r, g = self.withholding(withhold=[])
        r["contexts"]["offline"] = {"network": "none"}
        p, rep = C.compose(inp(r=r, context="offline", argv=["claude"], grants=g))
        caps = {i["value"]: (i["effective"], i.get("why")) for i in p["items"] if i["kind"] == "capability"}
        self.assertEqual(caps["mcp"], (False, "context offline has no network"))
        self.assertTrue(caps["git.sign"][0])      # only what needs the network is off
        self.assertEqual([b["capability"] for b in p["bindings"]], ["git.sign"])
        self.assertEqual(rep["bindingFiles"], [])
        self.assertIn(" · mcp: no network (context offline) · ", pot.startup_line(p, rep, [], r))
        rep["notHere"] = rep["notHere"] * 2      # two servers: one note
        self.assertEqual(pot.startup_line(p, rep, [], r).count("mcp: no network"), 1)
        self.assertRegex(C.explain_text(p, rep, r), r"capability +mcp m +cc: context offline has no network")
        f = pot.why_facts(p, rep, r)
        self.assertNotIn("MK", f["carried"])
        self.assertEqual(pot.answer_why(p, "mcp", "/home/u", f),
                         "pot (offline): mcp is requested by cc, not in this run (context offline has no network)")
        # not granted, or no binding: nothing the run would have had, so no startup note
        for bindings, grants in ((False, True), (True, False)):
            r, g = self.withholding(withhold=[], bindings=bindings, grants=grants)
            r["contexts"]["offline"] = {"network": "none"}
            p, rep = C.compose(inp(r=r, context="offline", argv=["claude"], grants=g))
            with self.subTest(bindings=bindings, grants=grants):
                self.assertNotIn("mcp:", pot.startup_line(p, rep, [], r))
                self.assertEqual(rep["bindingFiles"], [])

    def test_clone_read_explain(self):
        # P1b: a clone context with read access works in a writable scratch clone; the person's checkout is not in it
        r = root(contexts={"reviewer": {"extends": "dispatch", "access": "read"}})
        p, rep = C.compose(inp(r=r, context="reviewer"))
        t = C.explain_text(p, rep, r)
        self.assertIn("context    reviewer: clone (scratch), access read, bubblewrap", t)
        self.assertIn("workspace  repo:example.com/o/r (scratch clone, writable; your checkout is not in the run; "
                      "siblings run read, and the clone is discarded at the end if it left nothing) /home/u/src/r", t)
        self.assertNotIn("the workspace is read-only", t)
        self.assertIn("limits     access read in a scratch clone: the clone is writable, nothing in it protected; siblings run read", t)
        p, rep = C.compose(inp(context="dispatch"))
        t = C.explain_text(p, rep, root())
        self.assertIn("context    dispatch: clone (scratch), access write, bubblewrap", t)
        self.assertIn("workspace  repo:example.com/o/r (scratch clone, writable; your checkout is not in the run) /home/u/src/r", t)
        p, rep = C.compose(inp(r=root(contexts={"readonly": {"extends": "work", "access": "read"}}), context="readonly"))
        self.assertIn("workspace  repo:example.com/o/r (read) /home/u/src/r", C.explain_text(p, rep, root()))
        import pot
        p, rep = C.compose(inp(context="dispatch", flags={"access": "read"}))
        self.assertIn(" · access read (scratch clone) · ", pot.startup_line(p, rep, [], root()))


class Compose(unittest.TestCase):
    def test_sealed(self):
        # v2.19.1: the root's sealedProtect, where it is also protected, for every workspace and every access
        p, _ = C.compose(inp())
        self.assertEqual(p["workspace"][0]["sealed"], ["**/.pi"])
        p, _ = C.compose(inp(r=root(sealedProtect=["**/.pi", "not-protected"])))
        self.assertEqual(p["workspace"][0]["sealed"], ["**/.pi"])
        p, _ = C.compose(inp(r=root(sealedProtect=[])))
        self.assertEqual(p["workspace"][0]["sealed"], [])
        p, rep = C.compose(inp())
        self.assertIn("sealed: **/.pi (pot): read-only entries; a new one lasts for the run", C.explain_text(p, rep, root()))
        i = inp(); i["backendName"] = "seatbelt"
        try:
            p, rep = C.compose(i)
        except C.Refusal:
            return
        self.assertIn("sealed: none (seatbelt cannot: **/.pi stays read-only)", C.explain_text(p, rep, root()))

    def test_shape(self):
        p, r = C.compose(inp())
        self.assertEqual(set(p), {"version", "run", "context", "mode", "access", "backend", "workspace", "items",
                                  "mounts", "bindings", "children", "grants"})
        self.assertEqual(p["version"], 1)
        self.assertEqual(set(p["backend"]), {"name", "requires", "proved"})
        self.assertEqual(set(p["workspace"][0]), {"id", "path", "common", "protected", "sealed", "proposal", "clone"})
        self.assertEqual(set(p["mounts"]), {"state", "run", "launcher"})
        self.assertEqual(p["mounts"]["run"], "/run/pot")
        self.assertEqual(p["children"], {})
        for i in p["items"]:
            self.assertTrue({"kind", "value", "class", "sources", "effective"} <= set(i), i)
            self.assertIn(i["class"], ("see", "limits", "reach"))
        json.dumps(p)

    def test_base_protect_and_hidden(self):
        p, _ = C.compose(inp())
        prot = [i["value"] for i in p["items"] if i["kind"] == "protect"]
        for x in ("**/flake.nix", "**/.gitmodules", "**/.envrc", "**/justfile", "**/.claude", ".githooks"):
            self.assertIn(x, prot)
        # a producer's own files come from its bundle's protect, not from pot's list
        self.assertNotIn("**/graft.nix", prot)
        self.assertEqual(C.label(next(i for i in p["items"] if i["value"] == "**/flake.nix")["sources"][0]), "pot")
        w = ws(kit={})
        w["bundleProtect"] = ["**/graft.nix", "nix/tools/.scions"]
        w["flakeDir"] = "nix/tools"
        p, _ = C.compose(inp(workspace=[w]))
        got = {i["value"]: C.label(i["sources"][0]) for i in p["items"] if i["kind"] == "protect"}
        self.assertEqual((got["**/graft.nix"], got["nix/tools/.scions"], got["nix/tools"]), ("repo", "repo", "pot"))
        hid = [i["value"] for i in p["items"] if i["kind"] == "hidden"]
        for x in ("~/.ssh", "~/.claude", "/state/grants.json", "/state/pot"):
            self.assertIn(x, hid)
        # podman's own configuration (containers.conf, mounts.conf, storage.conf): a run that could change it
        # could widen a later container run
        for x in ("~/.docker/config.json", "~/.config/containers"):
            self.assertIn(x, hid)

    def test_repo_kit_reach_needs_grant(self):
        kit = {"requests": {"network": ["pypi.org"]}, "packages": ["/nix/store/p-x"], "env": {"set": {"A": "1"}}}
        p, r = C.compose(inp(workspace=[ws(kit=kit)]))
        self.assertEqual([s["status"] for s in r["stale"]], ["never"])
        net = [i for i in p["items"] if i["kind"] == "network"]
        self.assertFalse(net[0]["effective"])
        # the repo kit's packages reach every run; its env.set only its own commands (§4.2)
        self.assertIn("/nix/store/p-x", [i["value"] for i in p["items"] if i["kind"] == "package"])
        self.assertNotIn("A=1", [i["value"] for i in p["items"] if i["kind"] == "env.set"])
        g = granted(("repo:example.com/o/r", ["network pypi.org:443"]))
        p, r = C.compose(inp(workspace=[ws(kit=kit)], grants=g))
        self.assertEqual(r["stale"], [])
        net = [i for i in p["items"] if i["kind"] == "network"][0]
        self.assertTrue(net["effective"])
        self.assertEqual(net["sources"][1]["digest"], C.digest(["network pypi.org:443"]))
        self.assertEqual(p["grants"], [{"id": "repo:example.com/o/r", "digest": C.digest(["network pypi.org:443"]), "match": True}])

    def test_grown_stops_only_its_runs(self):
        g = granted(("git:https://x/sk", ["network a.org:443"]))
        sc = {"name": "sk", "path": "scions/sk", "identity": "git:https://x/sk", "url": "https://x/sk", "commit": "c",
              "tag": "v1.0.0", "verified": True, "manifest": {"requests": {"network": ["a.org", "b.org"]},
                                                              "protect": ["sk.yaml"]}}
        p, r = C.compose(inp(workspace=[ws(scions=[sc])], grants=g))
        self.assertEqual(r["stale"], [])                       # a scion's reach applies only when its command runs
        self.assertIn("sk asks for more: pot grant", r["notes"])
        self.assertIn("sk.yaml", p["workspace"][0]["protected"])   # its limits apply

    def test_command_kit_and_include(self):
        r = root(kits={"cc": {"commands": {"claude": {"requests": {"network": ["api.anthropic.com"]}}},
                              "env": {"set": {"DISABLE_AUTOUPDATER": "1"}}},
                       "daniel": {"requests": {"network": ["pypi.org"]}}},
                 contexts={"work": {"include": ["daniel"]}})
        g = granted(("root:cc", ["network api.anthropic.com:443"]), ("root:daniel", ["network pypi.org:443"]))
        p, rep = C.compose(inp(r=r, argv=["claude"], grants=g))
        self.assertEqual(rep["command"], {"kit": "root:cc", "name": "claude", "instance": None, "defaultInstance": None})
        eff = sorted(i["value"] for i in p["items"] if i["kind"] == "network" and i["effective"])
        self.assertEqual(eff, ["api.anthropic.com:443", "pypi.org:443"])
        self.assertIn("DISABLE_AUTOUPDATER=1", [i["value"] for i in p["items"] if i["kind"] == "env.set"])
        # another program: no command kit, so no claude reach, but the included kit's
        p, rep = C.compose(inp(r=r, argv=["bash"], grants=g))
        eff = sorted(i["value"] for i in p["items"] if i["kind"] == "network" and i["effective"])
        self.assertEqual(eff, ["pypi.org:443"])

    def test_instances(self):
        r = root(kits={"cc@personal": {"commands": {"claude": {}}}, "cc@flexion": {"commands": {"claude": {}}}},
                 defaultInstance={"cc": "personal"})
        _, rep = C.compose(inp(r=r, argv=["claude"]))
        self.assertEqual(rep["command"]["kit"], "root:cc@personal")
        _, rep = C.compose(inp(r=r, argv=["claude"], flags={"instance": "flexion"}))
        self.assertEqual(rep["command"]["kit"], "root:cc@flexion")
        self.assertIn("instance flexion", rep["notes"])
        # the form the person typed is the one echoed (F9, C10)
        with self.assertRaisesRegex(C.Refusal, "pot: --instance nope: this root declares cc@flexion, cc@personal"):
            C.compose(inp(r=r, argv=["claude"], flags={"instance": "nope", "instanceForm": "--instance"}))
        with self.assertRaisesRegex(C.Refusal, "pot: claude@nope: this root declares cc@flexion, cc@personal"):
            C.compose(inp(r=r, argv=["claude"], flags={"instance": "nope", "instanceForm": "@"}))
        r1 = root(kits={"one": {"commands": {"x": {}}}})
        with self.assertRaisesRegex(C.Refusal, "pot: x@a names an instance, and one has none"):
            C.compose(inp(r=r1, argv=["x"], flags={"instance": "a", "instanceForm": "@"}))
        r["defaultInstance"] = {}
        with self.assertRaisesRegex(C.Refusal, "cc has the instances flexion, personal: choose one with claude@NAME"):
            C.compose(inp(r=r, argv=["claude"]))

    def test_selection_by_variables(self):
        sel = lambda **e: {"commands": {"claude": {}}, "version": "1.1", "agent": {"select": {"env": e}}}
        r = root(kits={"cc@personal": sel(CFG="~/.claude"), "cc@flexion": sel(CFG="~/.ca/flexion"),
                       "cc@bedrock": sel(CFG="~/.ca/flexion", BEDROCK="1"), "cc@other": sel(CFG="~/.ca/flexion")},
                 defaultInstance={"cc": "personal"})
        same = lambda a, b: C.expand(a, HOME) == C.expand(b, HOME)
        m = lambda env: C.select_matches(r, "claude", env, same)
        pick = lambda env: C.compose(inp(r=r, argv=["claude"], flags={"envMatch": m(env)}))[1]["command"]["kit"]
        self.assertEqual(pick({}), "root:cc@personal")
        self.assertEqual(pick({"CFG": "/home/u/.claude"}), "root:cc@personal")
        self.assertEqual(pick({"CFG": "/home/u/.ca/flexion", "BEDROCK": "1"}), "root:cc@bedrock")   # most specific
        with self.assertRaisesRegex(C.Refusal, "the caller's variables match cc@flexion and cc@other equally"):
            pick({"CFG": "~/.ca/flexion"})
        r["defaultInstance"] = {"cc": "other"}
        self.assertEqual(pick({"CFG": "~/.ca/flexion"}), "root:cc@other")   # a tie goes to the default
        # @NAME and --instance come first
        self.assertEqual(C.compose(inp(r=r, argv=["claude"], flags={"instance": "flexion", "envMatch": m({"CFG": "~/.claude"})}))[1]
                         ["command"]["kit"], "root:cc@flexion")

    def test_agent_markers(self):
        r = root(kits={"cc": {"version": "1.1", "agent": {"markers": ["CLAUDECODE"]}}})
        self.assertEqual(C.agent_markers(r), ["CLAUDECODE", "CODEX_SANDBOX", "POT"])

    def test_two_kits_one_name(self):
        r = root(kits={"a": {"commands": {"x": {}}}, "b": {"commands": {"x": {}}}})
        with self.assertRaisesRegex(C.Refusal, "pot KIT:x"):
            C.compose(inp(r=r, argv=["x"]))
        _, rep = C.compose(inp(r=r, argv=["b:x"]))
        self.assertEqual(rep["command"]["kit"], "root:b")

    def test_workspace_may_not_shadow(self):
        r = root(kits={"a": {"commands": {"x": {}}}}, standardNames=["git"])
        for name in ("x", "git", "pot"):
            with self.assertRaisesRegex(C.Refusal, "a workspace kit may not"):
                C.compose(inp(r=r, workspace=[ws(kit={"commands": {name: {}}})]))

    def test_m2_conflicts(self):
        r = root(kits={"a": {"commands": {"x": {}}, "env": {"set": {"V": "1"}}}, "d": {"env": {"set": {"V": "2"}}}},
                 contexts={"work": {"include": ["d"]}})
        with self.assertRaisesRegex(C.Refusal, "two values"):
            C.compose(inp(r=r, argv=["x"]))
        r = root(kits={"a": {"commands": {"x": {}}, "files": {"~/f": {"source": "/nix/store/1-a"}}},
                       "d": {"files": {"~/f": {"source": "/nix/store/2-b"}}}}, contexts={"work": {"include": ["d"]}})
        with self.assertRaisesRegex(C.Refusal, "two different files"):
            C.compose(inp(r=r, argv=["x"]))

    def test_m3_hidden_reach_refused(self):
        r = root(kits={"d": {"requests": {"read": ["~/.ssh/config"]}}}, contexts={"work": {"include": ["d"]}})
        g = granted(("root:d", ["read ~/.ssh/config"]))
        i = inp(r=r, grants=g)
        i["host"]["hidden"] = {"~/.ssh": ["/home/u/.ssh"]}
        with self.assertRaisesRegex(C.Refusal, "hidden path"):
            C.compose(i)
        # a link that resolves into a hidden path
        r = root(kits={"d": {"requests": {"read": ["~/innocent"]}}}, contexts={"work": {"include": ["d"]}})
        g = granted(("root:d", ["read ~/innocent"]))
        i = inp(r=r, grants=g)
        i["host"]["hidden"] = {"~/.ssh": ["/home/u/.ssh"]}
        i["host"]["resolve"] = {"~/innocent": "/home/u/.ssh"}
        with self.assertRaisesRegex(C.Refusal, "hidden path"):
            C.compose(i)
        # the state directory is pot's alone (M4)
        with self.assertRaisesRegex(C.Refusal, "pot's own state"):
            C.compose(inp(flags={"read": ["/state/pot/runs"]}))

    def test_flags(self):
        p, rep = C.compose(inp(flags={"net": ["x.org"], "read": ["~/r"], "env": ["V"]}, env={"V": True}))
        f = {(i["kind"], i["value"]) for i in p["items"] if any("flag" in s for s in i["sources"])}
        self.assertEqual(f, {("network", "x.org:443"), ("read", "~/r"), ("env", "V")})
        self.assertEqual(len(rep["oneRun"]), 3)
        with self.assertRaises(C.Refusal):
            C.compose(inp(flags={"env": ["PATH"]}))
        with self.assertRaisesRegex(C.Refusal, "widen"):
            C.compose(inp(context="inspect", flags={"access": "write"}))
        p, _ = C.compose(inp(flags={"access": "read"}))
        self.assertEqual(p["access"], "read")
        self.assertEqual(p["workspace"][0]["protected"], [])

    def test_proposal(self):
        # v2.19.1: in a clone, the floor's agent configuration is writable (a proposal) and nothing is sealed; in place
        # it stays protected and sealed; a pattern that a repo kit protects too stays protected in the clone
        full = ["closure-store", "own-netns", "own-pidns", "no-tiocsti", "protected-as-mounts", "in-place",
                "same-path-clone", "root-files"]
        ac = ["**/.claude", "**/.mcp.json", "**/.pi", "**/.codex", "**/.vscode"]
        p, rep = C.compose(inp(context="dispatch", probe=full))
        w = p["workspace"][0]
        self.assertEqual(w["proposal"], ac)
        self.assertEqual(w["sealed"], [])
        self.assertFalse(set(ac) & set(w["protected"]))
        self.assertIn(".githooks", w["protected"])
        t = C.explain_text(p, rep, root())
        self.assertIn("           agent config: **/.claude **/.mcp.json **/.pi **/.codex **/.vscode (a clone's proposal)\n", t)
        self.assertNotIn("sealed:", t)
        p, rep = C.compose(inp(probe=full))
        w = p["workspace"][0]
        self.assertEqual((w["proposal"], w["sealed"]), ([], ["**/.pi"]))
        self.assertTrue(set(ac) <= set(w["protected"]))
        self.assertNotIn("a clone's proposal", C.explain_text(p, rep, root()))
        p, _ = C.compose(inp(context="dispatch", probe=full, workspace=[ws(kit={"protect": ["**/.pi", "AGENTS.md"]})]))
        w = p["workspace"][0]
        self.assertEqual(w["proposal"], ["**/.claude", "**/.mcp.json", "**/.codex", "**/.vscode"])
        self.assertIn("**/.pi", w["protected"])
        self.assertIn("AGENTS.md", w["protected"])

    def test_clone_mode(self):
        # v2.17.0: clone mode composes; it requires same-path-clone where the backend proves it. Seatbelt can't: its
        # clone runs at its own path, said on the startup line; a context that requires same-path-clone stops (125)
        p, rep = C.compose(inp(context="dispatch"))
        self.assertEqual(p["mode"], "clone")
        self.assertNotIn("same-path-clone", p["backend"]["requires"])
        self.assertIn("clone at its own path", rep["notes"])
        r = root(contexts={"dispatch": {"requires": ["same-path-clone"]}})
        with self.assertRaisesRegex(C.Refusal, "requires same-path-clone") as e:
            C.compose(inp(r=r, context="dispatch"))
        self.assertEqual(e.exception.status, C.EXIT_GRANT)
        full = ["closure-store", "own-netns", "own-pidns", "no-tiocsti", "protected-as-mounts", "in-place",
                "same-path-clone", "root-files"]
        i = inp(context="dispatch", probe=full)
        i["workspace"][0]["clone"] = "/s/runs/9b0e/clone"
        p, _ = C.compose(i)
        self.assertEqual(p["mode"], "clone")
        w = p["workspace"][0]
        self.assertEqual((w["clone"], w["common"]), ("/s/runs/9b0e/clone", w["path"] + "/.git"))
        self.assertIn("same-path-clone", p["backend"]["requires"])
        p, _ = C.compose(inp(flags={"mode": "clone"}, probe=full))
        self.assertEqual(p["mode"], "clone")
        p, _ = C.compose(inp(probe=full))
        self.assertEqual((p["mode"], p["workspace"][0]["clone"]), ("in-place", None))

    def test_inspect(self):
        r = root(kits={"cc": {"commands": {"claude": {"requests": {
            "network": ["api.anthropic.com"], "write": ["~/w"],
            "capabilities": [{"name": "mcp", "server": "m"}]}}}},
            "daniel": {"requests": {"network": ["pypi.org"]}}}, contexts={"inspect": {"include": ["daniel"]}},
            inspect={"home": ["~/src", "~/.workstation"]}, bindings={"mcp": {"m": {}}})
        g = granted(("root:cc", ["network api.anthropic.com:443", "write ~/w", "capability mcp m"]),
                    ("root:daniel", ["network pypi.org:443"]))
        p, _ = C.compose(inp(r=r, context="inspect", argv=["claude"], grants=g))
        eff = {(i["kind"], i["value"]) for i in p["items"] if i["effective"] and i["class"] == "reach"}
        self.assertIn(("network", "api.anthropic.com:443"), eff)
        self.assertNotIn(("network", "pypi.org:443"), eff)     # the command kit's model API only
        self.assertNotIn(("write", "~/w"), eff)
        self.assertNotIn(("capability", "mcp"), eff)
        view = [i for i in p["items"] if i["kind"] == "view"][0]
        self.assertEqual(view["home"], ["~/src", "~/.workstation"])
        self.assertNotIn("closure-store", p["backend"]["proved"])
        self.assertEqual(p["access"], "read")

    def test_requires(self):
        r = root(contexts={"strict": {"extends": "work", "requires": ["separate-kernel"]}})
        with self.assertRaises(C.Refusal) as e:
            C.compose(inp(r=r, context="strict"))
        self.assertEqual(e.exception.status, 125)
        self.assertIn("requires separate-kernel; bubblewrap proves", e.exception.message)

    def test_state_key(self):
        r = root(kits={"cc": {"commands": {"claude": {"requests": {"state": [{"name": "claude", "at": "~/.claude"}]}}}}})
        g = granted(("root:cc", ["state claude"]))
        p, _ = C.compose(inp(r=r, argv=["claude"], grants=g))
        s = p["mounts"]["state"][0]
        self.assertEqual(s["key"], ["root:cc", "repo:example.com/o/r", "work"])
        self.assertTrue(s["dir"].startswith("/state/pot/state/"))
        p2, _ = C.compose(inp(r=r, argv=["claude"], grants=g, context="inspect"))
        self.assertNotEqual(p2["mounts"]["state"][0]["dir"], s["dir"])
        p3, _ = C.compose(inp(r=r, argv=["claude"], grants=g, workspace=[]))
        self.assertEqual(p3["mounts"]["state"][0]["key"][1], "none")

    def test_capability_without_binding(self):
        r = root(kits={"d": {"requests": {"capabilities": [{"name": "nix"}]}}}, contexts={"work": {"include": ["d"]}})
        g = granted(("root:d", ["capability nix"]))
        p, rep = C.compose(inp(r=r, grants=g))
        c = [i for i in p["items"] if i["kind"] == "capability"][0]
        self.assertEqual((c["effective"], c["why"]), (False, "no binding"))
        self.assertEqual(len(rep["noBinding"]), 1)

    def test_git_sign_bound(self):
        # 0.17.0: git.sign is carried out (the host's signing relay); its binding names the root's key, a reference only
        r = root(kits={"d": {"requests": {"capabilities": [{"name": "git.sign"}]}}}, contexts={"work": {"include": ["d"]}},
                 bindings={"git.sign": {"*": {"key": {"file": "~/.ssh/agent_signing"}}}})
        g = granted(("root:d", ["capability git.sign"]))
        p, rep = C.compose(inp(r=r, grants=g))
        c = [i for i in p["items"] if i["kind"] == "capability"][0]
        self.assertEqual((c["effective"], c.get("why")), (True, None))
        self.assertEqual(p["bindings"], [{"capability": "git.sign", "selector": "*", "kit": "root:d",
                                          "request": "capability git.sign", "socket": "/run/pot/sign.sock",
                                          "see": ["signer shim (gpg.ssh.program)"],
                                          "key": {"file": "~/.ssh/agent_signing"}}])
        self.assertIn("~/.ssh/agent_signing", C.binding_files(r))     # the private key is hidden from every run
        self.assertEqual(C.binding_desc("git.sign", {"key": {"file": "~/.ssh/agent_signing"}}),
                         "host signing relay (commits of this run's only), key ~/.ssh/agent_signing")

    def test_git_sign_without_binding(self):
        r = root(kits={"d": {"requests": {"capabilities": [{"name": "git.sign"}]}}}, contexts={"work": {"include": ["d"]}})
        g = granted(("root:d", ["capability git.sign"]))
        p, rep = C.compose(inp(r=r, grants=g))
        c = [i for i in p["items"] if i["kind"] == "capability"][0]
        self.assertEqual((c["effective"], c["why"]), (False, "no binding"))
        self.assertEqual(p["bindings"], [])

    def test_git_sign_binding_needs_a_key(self):
        # review of PR #59, finding 5: key.file with key.public too is refused (which public key would be a guess)
        for key in ({}, {"agent": True}, {"file": "~/k", "agent": True}, {"file": "~/k", "public": "ssh-ed25519 AAAA"}):
            r = root(kits={"d": {"requests": {"capabilities": [{"name": "git.sign"}]}}}, contexts={"work": {"include": ["d"]}},
                     bindings={"git.sign": {"*": {"key": key}}})
            with self.subTest(key=key), self.assertRaisesRegex(C.Refusal, 'bindings.git.sign."\\*" needs key.file, or key.agent = true with key.public'):
                C.compose(inp(r=r, grants=granted(("root:d", ["capability git.sign"]))))

    def test_git_sign_under_the_container_and_msb_backends(self):
        # their shims and broker are rendered in Rust: git.sign is bound under bubblewrap and Seatbelt only, for now
        for kind in ("container", "msb"):
            r = root(kits={"d": {"requests": {"capabilities": [{"name": "git.sign"}]}}}, contexts={"work": {"include": ["d"]}},
                     bindings={"git.sign": {"*": {"key": {"file": "~/.ssh/agent_signing"}}}},
                     backends={kind: {"kind": kind, "program": "/x"}})
            i = inp(r=r, grants=granted(("root:d", ["capability git.sign"])))
            i["backendName"] = kind
            p, rep = C.compose(i)
            c = [x for x in p["items"] if x["kind"] == "capability"][0]
            with self.subTest(kind=kind):
                self.assertEqual((c["effective"], c["why"]),
                                 (False, "git.sign is bound under bubblewrap and Seatbelt only in this release"))
                self.assertEqual(p["bindings"], [])
                self.assertEqual([(k, why) for k, _, why in rep["notHere"]],
                                 [("root:d", "git.sign is bound under bubblewrap and Seatbelt only in this release")])

    def unverified(self, **extra):
        return {"name": "sk", "path": "s/sk", "identity": "git:u", "url": "u", "commit": "c", "tag": None,
                "verified": False, "manifest": {"requests": {"network": ["sk.example"]},
                                                "commands": {"skc": {"program": "/nix/store/x-skc/bin/skc"}}}, **extra}

    def test_unverified_scion_note(self):
        # architecture §4: one start note, no 125; its kit's reach is not in the run (v2.17.0)
        note = "sk: gitlink is not a release tag at its URL; its kit is unverified and its grant does not apply"
        _, rep = C.compose(inp(argv=["bash"], workspace=[ws(scions=[self.unverified()])]))
        self.assertIn(note, rep["notes"])
        self.assertEqual(rep["stale"], [])
        p, rep = C.compose(inp(argv=["skc"], workspace=[ws(scions=[self.unverified()])]))
        self.assertEqual(rep["stale"], [])
        self.assertEqual(rep["notes"].count(note), 1)
        self.assertEqual([i["effective"] for i in p["items"] if i["kind"] == "network" and i["value"] == "sk.example:443"], [False])
        self.assertEqual(rep["argv"][0], "/nix/store/x-skc/bin/skc")   # it runs, with its see items

    def test_unverified_scion_offline(self):
        _, rep = C.compose(inp(argv=["bash"], workspace=[ws(scions=[self.unverified(unreachable=True)])]))
        self.assertIn("sk: its URL did not answer, so its kit is unverified and its grant does not apply", rep["notes"])

    def test_no_note_without_requests(self):
        sc = dict(self.unverified(), manifest={"commands": {"skc": {}}})
        _, rep = C.compose(inp(argv=["bash"], workspace=[ws(scions=[sc])]))
        self.assertFalse([n for n in rep["notes"] if "unverified" in n])

    def test_root_repos(self):
        self.assertEqual(C.root_repo_match("/home/u/.workstation", None, ["~/.workstation"], HOME), "~/.workstation")
        self.assertEqual(C.root_repo_match("/x", "platform-vm:2222/daniel/homelab",
                                           ["ssh://forgejo@platform-vm:2222/daniel/homelab"], HOME),
                         "ssh://forgejo@platform-vm:2222/daniel/homelab")
        self.assertIsNone(C.root_repo_match("/home/u/src/x", "github.com/a/b", ["~/.workstation"], HOME))

    def test_repo_kits_for(self):
        rk = {"platform-vm:2222/daniel/graft": {"requests": {"capabilities": [{"name": "nix"}]}}}
        self.assertEqual(len(C.repo_kits_for("platform-vm:2222/daniel/graft", "repo:platform-vm:2222/daniel/graft", rk)), 1)
        self.assertEqual(C.repo_kits_for("github.com/a/b", "repo:github.com/a/b", rk), [])

    def test_merge_manifests(self):
        m = C.merge_manifests([({"protect": ["a"], "requests": {"network": ["x"]}}, "f"),
                               ({"protect": ["b", "a"], "requests": {"network": ["y"]}}, "g")])
        self.assertEqual(m, {"protect": ["a", "b"], "requests": {"network": ["x", "y"]}})

    def test_merge_manifests_null_is_not_given(self):
        # as validate_kit reads it, a null is a field not given: a later manifest's null leaves the earlier value,
        # and an earlier null takes the later one
        m = C.merge_manifests([({"protect": ["a"], "requests": {"network": ["x"], "read": None},
                                 "commands": {"c": {"program": "/nix/store/p", "requests": {"network": ["z"]}}}}, "f"),
                               ({"protect": None, "env": None, "requests": {"network": None, "read": ["~/r"]},
                                 "commands": {"c": {"requests": None}}}, "g")])
        self.assertEqual(m, {"protect": ["a"], "requests": {"network": ["x"], "read": ["~/r"]},
                             "commands": {"c": {"program": "/nix/store/p", "requests": {"network": ["z"]}}}})
        m = C.merge_manifests([({"protect": None}, "f"), ({"protect": ["b"]}, "g")])
        self.assertEqual(m, {"protect": ["b"]})

    def test_explain_text(self):
        p, rep = C.compose(inp(flags={"net": ["x.org"]}))
        t = C.explain_text(p, rep, root())
        for s in ("context    work", "limits     protect:", "  network    x.org:443", "backend    bubblewrap proves",
                  "standard tools (1)", "runs under its own policy, from the children table"):
            self.assertIn(s, t)

    def test_permanent_fix(self):
        r = root(name="home-manager", kits={"daniel": {}}, contexts={"work": {"include": ["daniel"]}})
        _, rep = C.compose(inp(r=r, flags={"net": ["x.org"]}, workspace=[ws(kit={})]))
        self.assertEqual(C.permanent_fix("--net", "x.org:443", rep, r),
                         "requests.network in the repo kit (flake.nix, perSystem)\nor programs.pot.kits.daniel.requests.network, "
                         "for every repository (home-manager switch)")
        # the kit's home is named only as its bundle reports it
        w = ws(kit={})
        w["repoKit"]["file"] = "kits.nix (somewhere)"
        _, rep = C.compose(inp(r=root(), flags={"net": ["x.org"]}, workspace=[w]))
        self.assertEqual(C.permanent_fix("--net", "x.org:443", rep, root()),
                         "requests.network in the repo kit (kits.nix, somewhere)")
        # an mkRoot root, a repository that is not a consumer, no included kit
        r = root()
        _, rep = C.compose(inp(r=r, flags={"net": ["x.org"]}))
        self.assertEqual(C.permanent_fix("--net", "x.org:443", rep, r),
                         'repoKits."example.com/o/r".requests.network (rebuild the root)')
        self.assertEqual(C.denial_text("work", "x.org:443", "F"),
                         "pot (work): the run tried x.org:443 (not in this run).\n  one run:   pot --net x.org …\n  permanent: F")
        self.assertEqual(C.denial_text("work", "x.org:80", "F\nor G", 3),
                         "pot (work): the run tried x.org:80 (not in this run, 3x).\n  one run:   pot --net x.org:80 …\n"
                         "  permanent: F\n             or G")


class MergeVersion(unittest.TestCase):
    """A repo kit merged from its perSystem kit and the root's repoKits matches is read at the newest of their
    versions (a 1.0 kit using 1.0's dir fields counts as 1.1, its normalised form); 1.0's dir fields with a 1.1
    or 1.2 kit are a conflict."""

    OVERLAY = 'programs.pot.repoKits."example.com/o/r"'
    NET = {"requests": {"network": ["x.org"]}}

    def kit12(self, **k):
        return {"version": "1.2", "commands": {"nb": {"program": "/nix/store/x-nb/bin/nb", "hook": "pre-commit"}}, **k}

    def compose(self, kit, *overlays):
        w = ws(kit=kit)
        w["rootRepoKits"] = [(o, self.OVERLAY) for o in overlays]
        p, rep = C.compose(inp(workspace=[w]))
        return p, rep, w["kit"]            # compose's repo kit, as it read it

    def test_hook_with_overlay(self):
        p, rep, k = self.compose(self.kit12(), self.NET)
        self.assertEqual(k["manifest"]["version"], "1.2")
        self.assertEqual(k["manifest"]["commands"]["nb"]["hook"], "pre-commit")
        self.assertEqual(k["manifest"]["requests"]["network"], ["x.org"])
        self.assertIn("x.org:443", [i["value"] for i in p["items"] if i["kind"] == "network"])
        self.assertEqual([k["hooks"] for k in rep["kitObjs"] if k["id"] == "repo:example.com/o/r"], [{"nb": "pre-commit"}])

    def test_recipes_attrs_with_overlay(self):
        kit = self.kit12(commands={"nb": {"program": "/nix/store/x-nb/bin/nb"}}, recipes={"r": {"run": "nb", "description": "d"}})
        _, _, k = self.compose(kit, self.NET)
        self.assertEqual(k["manifest"]["recipes"], {"r": {"run": "nb", "description": "d"}})
        self.assertEqual(k["manifest"]["version"], "1.2")

    def test_single_manifest_unchanged(self):
        m = self.kit12(recipes={"r": {"run": "nb", "description": "d"}})
        self.assertEqual(C.merge_manifests([(copy.deepcopy(m), "f")]), m)
        _, _, k = self.compose(self.kit12())
        self.assertEqual(k["manifest"]["version"], "1.2")
        self.assertEqual(k["manifest"]["commands"]["nb"]["hook"], "pre-commit")

    def test_single_old_dirs(self):
        # a lone 1.0 kit with 1.0's dir fields is read as its normalised form, 1.1: by compose and by pot grant's
        # listing (all_kit_status checks each kit, then merge_manifests' kit)
        old = {"commands": {"nb": {"program": "/nix/store/x-nb/bin/nb", "fixedDirs": {"~/.a": "~/.a"}}}}
        _, _, k = self.compose(copy.deepcopy(old))
        self.assertEqual(k["manifest"]["version"], "1.1")
        self.assertIn("dirs", k["manifest"]["commands"]["nb"])
        m = C.merge_manifests([(copy.deepcopy(old), "f")])
        C.validate_kit(m, "f", HOME, root=False)
        self.assertEqual(m["version"], "1.1")

    def test_listing_path(self):
        # pot grant's listing checks each manifest as written, merges them, then validates the merged kit
        m = C.merge_manifests([(self.kit12(), "flake.nix (perSystem)"), (self.NET, self.OVERLAY)])
        self.assertEqual([r.canonical for r in C.validate_kit(m, "repo:example.com/o/r", HOME, root=False)],
                         [r.canonical for r in C.validate_kit(self.NET, "o", HOME, root=False)])

    def test_old_dirs_with_newer_kit_conflict(self):
        old = {"commands": {"nb": {"fixedDirs": {"~/.a": "~/.a"}}}}
        with self.assertRaisesRegex(C.KitError, r'^programs\.pot\.repoKits\."example\.com/o/r": commands\.nb\.fixedDirs '
                                    r"is kit 1\.0's, and flake\.nix \(perSystem\) is kit 1\.2: write it as commands\.nb\.dirs "
                                    r'\(version = "1\.1"\)$'):
            self.compose(self.kit12(), old)
        # skillDirs or realDirs alone give no dirs: the remedy is to remove them
        for f in ("skillDirs", "realDirs"):
            with self.assertRaisesRegex(C.KitError, rf"^g\.nix: commands\.nb\.{f} is kit 1\.0's, and f\.nix is kit 1\.2: "
                                        r"remove it \(without fixedDirs it gives no dirs\)$"):
                C.merge_manifests([(self.kit12(), "f.nix"), ({"commands": {"nb": {f: ["~/.a"]}}}, "g.nix")])
        # with fixedDirs beside them, the first field named is fixedDirs, and dirs is the remedy
        with self.assertRaisesRegex(C.KitError, r"commands\.nb\.fixedDirs is kit 1\.0's, .*: write it as commands\.nb\.dirs"):
            C.merge_manifests([(self.kit12(), "f.nix"),
                               ({"commands": {"nb": {"fixedDirs": {"~/.a": "~/.a"}, "skillDirs": ["x"]}}}, "g.nix")])
        # an empty dir field is no conflict (only a given one counts)
        self.compose(self.kit12(), {"commands": {"nb": {"fixedDirs": {}}}})
        for newer in (self.kit12(), {"version": "1.1", "commands": {"nb": {"dirs": {"~/.b": {}}}}}):
            with self.assertRaises(C.KitError) as e:
                C.merge_manifests([(newer, "f.nix"), (old, "g.nix")])
            for s in ("f.nix", "g.nix", "commands.nb.fixedDirs"):
                self.assertIn(s, e.exception.message)

    def test_old_dirs_with_old_overlay(self):
        _, _, k = self.compose({"commands": {"nb": {"program": "/nix/store/x-nb/bin/nb",
                                                    "fixedDirs": {"~/.a": "~/.a"}}}}, self.NET)
        self.assertIn("dirs", k["manifest"]["commands"]["nb"])
        self.assertNotIn("fixedDirs", k["manifest"]["commands"]["nb"])
        self.assertEqual(k["manifest"]["requests"]["network"], ["x.org"])
        self.assertEqual(k["manifest"]["version"], "1.1")

    def test_recipe_forms_conflict(self):
        # one recipe as a line in one kit and as { run; } in another: two values, either order
        line = {"commands": {"nb": {"program": "/nix/store/x-nb/bin/nb"}}, "recipes": {"r": "nb"}}
        attrs = {"version": "1.2", "recipes": {"r": {"run": "nb"}}}
        for ms in ([(line, "f"), (attrs, "g")], [(attrs, "g"), (line, "f")]):
            with self.assertRaisesRegex(C.KitError, r"recipes\.r has two values"):
                C.merge_manifests(copy.deepcopy(ms))

    def test_not_a_kit(self):
        with self.assertRaisesRegex(C.KitError, r"^g: a kit is an attribute set$"):
            C.merge_manifests([({}, "f"), ([], "g")])

    def test_newest_version(self):
        m = C.merge_manifests([({"version": "1.1", "protect": ["a"]}, "f"), ({"protect": ["b"]}, "g")])
        self.assertEqual(m["version"], "1.1")
        self.assertEqual(m["protect"], ["a", "b"])
        m = C.merge_manifests([({"version": "1.0", "protect": ["a"]}, "f"), ({"protect": ["b"]}, "g")])
        self.assertNotIn("version", m)
        m = C.merge_manifests([({"protect": ["a"]}, "f"), ({"version": "1.2", "protect": ["b"]}, "g")])
        self.assertEqual(m["version"], "1.2")


class Bundle(unittest.TestCase):
    """pot-kits/1's kit.json, as pot.lib.kitsFor writes it and pot reads it."""

    def ok(t, **kw):
        b = {"version": 1, "self": {"requests": {"capabilities": [{"name": "nix"}]}, "file": "flake.nix (perSystem)"},
             "scions": {"k": {"protect": ["x"], "file": ".scions/k/graft.nix"}}, "protect": ["**/graft.nix", ".scions"]}
        b.update({k.rstrip("_"): v for k, v in kw.items()})
        return b

    def test_valid(self):
        C.validate_bundle(self.ok())
        C.validate_bundle(self.ok(self_=None, scions={}, protect=[]))

    def test_refusals(self):
        for b, msg in [(self.ok(version=2), "kit.json is version 2, and this pot reads version 1"),
                       (self.ok(dir="scions"), "dir is not a pot-kits field"),
                       (self.ok(protect=["/abs"]), "a path in the repository"),
                       (self.ok(self_={"requests": {}}), "self is not a kit with its file"),
                       (self.ok(self_={"packages": [], "bogus": 1, "file": "f.nix"}), "f.nix: bogus is not a kit field")]:
            with self.assertRaises(C.KitError) as e:
                C.validate_bundle(b)
            self.assertIn(msg, e.exception.message)


class Kit12(unittest.TestCase):
    """kit 1.2 (v2.17.0 reads it; producers write it from v2.18.0): a command's hook, and recipes as attrs."""

    def kit(self, **k):
        return {"version": "1.2", "commands": {"mk": {"program": "/nix/store/x-mk/bin/mk"}}, **k}

    def test_hook(self):
        C.validate_kit(self.kit(commands={"pc": {"program": "/nix/store/x/bin/pc", "hook": "pre-commit"}}), "k", HOME)
        with self.assertRaisesRegex(C.KitError, "k: commands.pc.hook: one of pre-commit, commit-msg, prepare-commit-msg, "
                                                "pre-push, post-checkout, post-merge"):
            C.validate_kit(self.kit(commands={"pc": {"program": "/nix/store/x/bin/pc", "hook": "post-receive"}}), "k", HOME)
        with self.assertRaisesRegex(C.KitError, "commands.pc.hook is not a command field"):
            C.validate_kit({"version": "1.1", "commands": {"pc": {"hook": "pre-commit"}}}, "k", HOME)

    def test_recipes(self):
        C.validate_kit(self.kit(recipes={"run": "mk run", "check": {"run": "mk check --all", "description": "Check it"}}), "k", HOME)
        with self.assertRaisesRegex(C.KitError, r"k: recipes.x: runs other, which is not one of this kit's commands \(mk\)"):
            C.validate_kit(self.kit(recipes={"x": "other run"}), "k", HOME)
        lit = r"k: recipes.x: literal words only \(letters, digits and \. _ / = : , @ \+ % -, one space apart\)"
        # F1 (v2.18.0): shell syntax, quotes and runs of spaces, in every version
        for bad in ("mk {{x}}", "mk `id`", "mk $HOME", "mk a|sh", "mk ;id", "mk 'x'", "mk  a", "mk a\\b", "mk >f"):
            with self.assertRaisesRegex(C.KitError, lit, msg=bad):
                C.validate_kit(self.kit(recipes={"x": bad}), "k", HOME)
        with self.assertRaisesRegex(C.KitError, r"k: recipes.x: \{ run; description; \}"):
            C.validate_kit(self.kit(recipes={"x": {"run": "mk", "shell": "sh"}}), "k", HOME)
        # F1: a 1.0 or 1.1 kit's recipes get the same checks (the producer writes them into kits.just too)
        with self.assertRaisesRegex(C.KitError, lit):
            C.validate_kit({"recipes": {"x": "other $HOME"}}, "k", HOME)
        with self.assertRaisesRegex(C.KitError, r"recipes.x: runs \.\./\.\./sh, which is not one of this kit's commands \(none\)"):
            C.validate_kit({"recipes": {"x": "../../sh -c"}}, "k", HOME)
        with self.assertRaisesRegex(C.KitError, "recipes.x: { run; description; } \\(kit 1.2\\), or one line"):
            C.validate_kit({"recipes": {"x": {"run": "mk"}}}, "k", HOME)
        for name in ('x"\n    echo injected\n\nzz', "a b", "-x", "x:"):
            with self.assertRaisesRegex(C.KitError, "a recipe's name is letters, digits, _ and -", msg=name):
                C.validate_kit(self.kit(recipes={name: "mk"}), "k", HOME)

    def test_not_requests(self):
        # hook and recipes change no canonical item
        a = [r.canonical for r in C.validate_kit(self.kit(), "k", HOME)]
        b = [r.canonical for r in C.validate_kit(self.kit(commands={"mk": {"program": "/nix/store/x-mk/bin/mk", "hook": "pre-push"}},
                                                          recipes={"r": {"run": "mk", "description": "d"}}), "k", HOME)]
        self.assertEqual(a, b)


class Kit11(unittest.TestCase):
    """kit 1.1: versions, tools, dirs, agent (only in root kits), and 1.0's command fields as dirs."""

    def test_versions(self):
        C.validate_kit({}, "k", HOME)
        C.validate_kit({"version": "1.0"}, "k", HOME)
        C.validate_kit({"version": "1.1", "agent": {}}, "k", HOME)
        with self.assertRaisesRegex(C.KitError, r"k: kit version 1.4 is newer than this pot reads \(1.0, 1.1, 1.2, 1.3\): take a newer pot"):
            C.validate_kit({"version": "1.4", "anything": 1}, "k", HOME)
        with self.assertRaisesRegex(C.KitError, "kit version '2.0': this pot reads kit 1.0, 1.1, 1.2 and 1.3"):
            C.validate_kit({"version": "2.0"}, "k", HOME)
        with self.assertRaisesRegex(C.KitError, "agent is not a kit field"):
            C.validate_kit({"agent": {}}, "k", HOME)
        with self.assertRaisesRegex(C.KitError, r"commands.c.fixedDirs is not a command field \(kit 1.1: dirs\)"):
            C.validate_kit({"version": "1.1", "commands": {"c": {"fixedDirs": {}}}}, "k", HOME)

    def test_version_number(self):
        with self.assertRaisesRegex(C.KitError, 'k: version is a string: "1.1"'):
            C.validate_kit({"version": 1.1}, "k", HOME)

    def test_marker_floor(self):
        # the floor is the root's (nix/ data), whatever kits it has
        self.assertEqual(C.agent_markers({"baseAgentMarkers": ["CODEX_SANDBOX", "CLAUDECODE"], "kits": {}}),
                         ["CODEX_SANDBOX", "CLAUDECODE", "POT"])

    def test_permanent_fix_pi(self):
        # I2 (v2.19.0): a pi run reaches what its providers name, so its first fix is the root's pi kit
        r = root(name="home-manager", kits={"daniel": {}}, contexts={"work": {"include": ["daniel"]}})
        _, rep = C.compose(inp(r=r, flags={"net": ["x.org"]}, workspace=[ws(kit={})]))
        rep = dict(rep, command={"name": "pi", "kit": "root:pi"})
        self.assertEqual(C.permanent_fix("--net", "x.org:443", rep, r),
                         "a provider or endpoint in programs.pot.kits.pi (pot.kits.pi; home-manager switch)\n"
                         "or requests.network in the repo kit (flake.nix, perSystem)\n"
                         "or programs.pot.kits.daniel.requests.network, for every repository (home-manager switch)")
        rep = dict(rep, command={"name": "pi", "kit": "root:pi@work"})
        self.assertTrue(C.permanent_fix("--net", "x.org:443", rep, root()).startswith(
            'a provider or endpoint in kits."pi@work" (pot.kits.pi; rebuild the root)\nor '))
        # other flags, and other root kits, are as before
        self.assertFalse(C.permanent_fix("--read", "/x", rep, r).startswith("a provider"))
        rep = dict(rep, command={"name": "claude", "kit": "root:claude-code@personal"})
        self.assertFalse(C.permanent_fix("--net", "x.org:443", rep, r).startswith("a provider"))

    def test_fixes_name_tools_and_only_known_files(self):
        r = root()
        w = ws(kit={})
        _, rep = C.compose(inp(r=r, workspace=[w]))
        self.assertEqual(C.permanent_fix("--package", "", rep, r), "tools (rebuild the root)\nor tools in the repo kit (flake.nix, perSystem)")
        # a bundle with self: null names no file, only the flake pot evaluated (F8)
        w = ws(kit={})
        w["repoKit"]["file"] = None
        w["flakeDir"] = "nix/agent-tools"
        _, rep = C.compose(inp(r=r, workspace=[w]))
        self.assertEqual(C.permanent_fix("--net", "x:443", rep, r),
                         "requests.network in a repo kit for nix/agent-tools (the flake pot evaluated)")

    def test_tools(self):
        C.validate_kit({"tools": ["/nix/store/x"]}, "k", HOME)
        with self.assertRaisesRegex(C.KitError, "tools and packages are one field"):
            C.validate_kit({"tools": [], "packages": []}, "k", HOME)
        self.assertEqual(C.normalise_kit({"packages": ["/p"]}), {"tools": ["/p"]})

    def test_agent_only_in_root_kits(self):
        with self.assertRaisesRegex(C.KitError, "agent: only a root's kit may declare it"):
            C.validate_kit({"version": "1.1", "agent": {}}, "flake.nix", HOME, root=False)
        p, _ = C.compose(inp())
        with self.assertRaisesRegex(C.Refusal, "only a root's kit may declare it"):
            C.compose(inp(workspace=[ws(kit={"version": "1.1", "agent": {"markers": ["X"]}})]))

    def test_dirs(self):
        ok = {"~/.c/skills": {"from": "~/.cfg/skills", "real": ["synced"]}, "~/.c/plugins": {"from": None, "real": True},
              "~/.c/projects/{workspace}/memory": {"mode": "mirror", "from": "~/.cfg/projects/{workspace}/memory",
                                                   "copy": ["MEMORY.md"], "label": "memory"}}
        C.validate_kit({"version": "1.1", "commands": {"c": {"dirs": ok}}}, "k", HOME)
        for bad, msg in [({"/abs": {}}, "must be in the run's HOME"), ({"~/x": {"mode": "bind"}}, "links or mirror"),
                         ({"~/x/{workspace}": {}}, "is a mirror's"), ({"~/x": {"copy": []}}, "are a mirror's"),
                         ({"~/x": {"mode": "mirror", "label": "Two Words"}}, "one lowercase word")]:
            with self.assertRaisesRegex(C.KitError, msg):
                C.validate_kit({"version": "1.1", "commands": {"c": {"dirs": bad}}}, "k", HOME)

    def test_one_point_oh_as_dirs(self):
        k = C.normalise_kit({"commands": {"c": {"fixedDirs": {"~/.c/skills": "~/.cfg/skills", "~/.c/plugins": "~/.cfg/plugins"},
                                                "skillDirs": ["synced"], "realDirs": ["~/.c/plugins"],
                                                "memory": {"at": "~/.c/projects", "host": "~/.cfg/projects"}}}})
        self.assertEqual(k["commands"]["c"]["dirs"], {
            "~/.c/skills": {"from": "~/.cfg/skills", "mode": "links", "real": ["synced"]},
            "~/.c/plugins": {"from": "~/.cfg/plugins", "mode": "links", "real": True},
            "~/.c/projects/{workspace}/memory": {"from": "~/.cfg/projects/{workspace}/memory", "mode": "mirror",
                                                 "copy": ["MEMORY.md"], "label": "memory"}})
        C.validate_kit({**k, "version": "1.1"}, "k", HOME)

    def test_one_point_oh_memory_malformed(self):
        # a kit 1.0 memory that is not { at; host; } is a manifest error naming the kit and the field, not a KeyError
        # in normalise_kit, at run start (compose) as in pot grant (validate_kit, then merge_manifests)
        for bad in [{"at": "~/.c/projects"}, {"host": "~/.cfg/projects"}, "~/.c/projects", [],
                    {"at": "~/.c/projects", "host": "~/.cfg/projects", "label": "x"},
                    {"at": 1, "host": "~/.cfg/projects"}, {"at": "/abs", "host": "~/.cfg/projects"}]:
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(C.KitError, r"^k: commands\.c\.memory: "):
                    C.validate_kit({"commands": {"c": {"memory": bad}}}, "k", HOME)
                with self.assertRaisesRegex(C.Refusal, r"flake\.nix \(perSystem\) \(repo:example\.com/o/r\): commands\.c\.memory: "):
                    C.compose(inp(workspace=[ws(kit={"commands": {"c": {"memory": bad}}})]))
        C.validate_kit({"commands": {"c": {"memory": None}}}, "k", HOME)


if __name__ == "__main__":
    unittest.main()


class WithholdHostSide(unittest.TestCase):
    """Review of c610aa5, finding 3: what the host does from the root's bindings and a run's requests, outside the
    policy, respects the context's withhold."""

    def test_holds_pane(self):
        import pot
        r = root(kits={"relay": {"commands": {"rt": {"requests": {"capabilities": [{"name": "status.relay"}]}}}}},
                 contexts={"quiet": {"withhold": ["status.relay"]}},
                 bindings={"status.relay": {"*": {"workmux": True}}})
        g = granted(("root:relay", ["capability status.relay"]))
        _, rep = C.compose(inp(r=r, argv=["rt"], grants=g))
        self.assertTrue(pot.holds_pane(r, rep))
        # not granted (a 125's case): the pane is still held, as before
        _, rep = C.compose(inp(r=r, argv=["rt"]))
        self.assertTrue(pot.holds_pane(r, rep))
        for g2 in (g, None):
            _, rep = C.compose(inp(r=r, argv=["rt"], grants=g2, context="quiet"))
            self.assertFalse(pot.holds_pane(r, rep))
