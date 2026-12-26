"""A kit 1.0's malformed `memory` at pot's two entry points, run start (gather, which run calls to compose) and
`pot grant` (main): a manifest error naming the kit and the field, never a KeyError from normalise_kit. Only the host
facts (the workspace, its repository, the backend) are stood in for; the rest is pot's own path."""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest

import compose as C
import pot
from test_compose import root, ws

BAD = {"at": "~/.c/projects"}      # no host
WHERE = r"flake\.nix \(perSystem\) \(repo:example\.com/o/r\): commands\.c\.memory: "


class MalformedMemory(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        self.root = root(stateDir=os.path.join(self.d, "state"), grantsFile=os.path.join(self.d, "grants.json"),
                         git="git", agentMarkers=[])
        self.top = os.path.join(self.d, "r")
        os.makedirs(self.top)
        self.w = ws(top=self.top, kit={"commands": {"c": {"program": "/nix/store/p", "memory": BAD}}})
        stubs = {
            "inside_run": lambda: False,
            "agent_marker": lambda root: None,      # pot's own markers (POT, CLAUDECODE) are set where this runs
            "repo_of": lambda host, p: {"top": self.top, "originKey": None},
            "workspace_facts": lambda *a, **k: [json.loads(json.dumps(self.w))],
            "run_system": lambda *a, **k: None,
            "narrowed": lambda *a, **k: None,
            "select_backend": lambda *a, **k: {"name": "bubblewrap", "program": "/bin/true", "why": "", "kind": "bubblewrap"},
            "ctx_system": lambda *a, **k: None,
            "probe": lambda *a, **k: [],
        }
        for name, f in stubs.items():
            real = getattr(pot, name)
            setattr(pot, name, f)
            self.addCleanup(setattr, pot, name, real)

    def test_run_start(self):
        host = pot.Host(self.root)
        here = os.getcwd()
        os.chdir(self.top)
        self.addCleanup(os.chdir, here)
        with self.assertRaisesRegex(C.Refusal, WHERE):
            pot.gather(host, self.root, "work", {}, ["bash"], self.d, "abcd")

    def test_pot_grant(self):
        path = os.path.join(self.d, "root.json")
        with open(path, "w") as f:
            json.dump(self.root, f)
        e = io.StringIO()
        with contextlib.redirect_stderr(e), contextlib.redirect_stdout(io.StringIO()):
            rc = pot.main([path, "grant", "r"])
        self.assertNotEqual(rc, 0)
        self.assertRegex(e.getvalue(), WHERE)


if __name__ == "__main__":
    unittest.main()
