"""The repo kit's store copy of its flake directory (repo_kit): asked of nix with `nix flake prefetch --json`, whose
`storePath` names the copy whether or not nix's lazy trees are on. Up to 0.13.0 pot read `path` from
`nix flake metadata --json`, which lazy trees (Determinate Nix's default) leave out, so every run in a repository with
a flake refused (`could not be copied into the store`). Run with the other unit tests (pot-unit)."""
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

import pot

FDIR = "/home/u/src/repo"
LOCKED = {"path": FDIR, "type": "path"}
# nix flake metadata --json under lazy trees: no "path"
LAZY_METADATA = {"locked": dict(LOCKED, __final=True), "locks": {"nodes": {"root": {}}, "root": "root", "version": 7},
                 "original": LOCKED, "originalUrl": f"path:{FDIR}", "resolved": LOCKED, "resolvedUrl": f"path:{FDIR}",
                 "url": f"path:{FDIR}"}


def fake_nix(store):
    """A subprocess.run standing in for nix 2.33 with lazy trees on: metadata without `path`, prefetch with
    `storePath` (STORE, a folder standing in for the copy)."""
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        if argv[1:3] == ["flake", "metadata"]:
            out = LAZY_METADATA
        elif argv[1:3] == ["flake", "prefetch"]:
            out = {"hash": "sha256-JXJWLZohkBMbEV7hSeEtDkfFFfT45EPTdng6Bt4zOzw=", "locked": LOCKED, "original": LOCKED,
                   "storePath": store}
        else:
            return subprocess.CompletedProcess(argv, 1, "", "")
        return subprocess.CompletedProcess(argv, 0, json.dumps(out), "")
    return run, calls


class StoreCopy(unittest.TestCase):
    def test_lazy_trees(self):
        with tempfile.TemporaryDirectory() as t:
            store = os.path.join(t, "x0hrbv5ypmvrz3432rcg8gc9q62ipkl9-source")
            os.mkdir(store)
            run, calls = fake_nix(store)
            with mock.patch.object(pot.subprocess, "run", run):
                self.assertEqual(pot.flake_store_copy("nix", FDIR), store)
            self.assertEqual(calls, [["nix", "flake", "prefetch", "--json", f"path:{FDIR}"]])

    def test_refusals(self):
        with tempfile.TemporaryDirectory() as t:
            gone = os.path.join(t, "gone-source")
            for code, out in [(0, json.dumps({"storePath": gone})),           # not a folder
                              (0, json.dumps({"storePath": "relative"})),
                              (0, json.dumps({"storePath": 3})),
                              (0, json.dumps(LAZY_METADATA)),                 # no storePath
                              (0, json.dumps([t])), (0, "not json"), (0, ""),
                              (1, json.dumps({"storePath": t}))]:             # nix failed
                with mock.patch.object(pot.subprocess, "run", lambda a, **kw: subprocess.CompletedProcess(a, code, out, "")):
                    self.assertIsNone(pot.flake_store_copy("nix", FDIR), out)


if __name__ == "__main__":
    unittest.main()
