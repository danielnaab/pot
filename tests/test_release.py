"""pot without Nix (phase 2, plan step 7): pot's core runs on a plain python3. Every module of core/ imports only
Python's standard library and core's own modules, and names no store path of its own: a CI host with python3, git
and a container engine runs it from the release tarball (packages.pot-release, docs/reference/release.md). The one
exception is tiocsti.py, which imports libseccomp's bindings and runs only when a root is built (bubblewrap's
TIOCSTI filter), never at run time. The floor, Python 3.11, is checked by running these tests under it
(checks.pot-unit-python311).

Run from `nix flake check` (pot-unit), or: cd core && python3 -m unittest discover -s ../tests -t ../tests"""
import ast
import os
import re
import sys
import unittest

import pot

CORE = os.path.dirname(os.path.abspath(pot.__file__))
# build-time only: nix/root.nix runs it to write bubblewrap's filter; no run, backend or verb imports it
BUILD_ONLY = {"tiocsti.py": {"seccomp"}}
STORE_PATH = re.compile(r"/nix/store/[0-9a-df-np-sv-z]{32}-")


def core_modules():
    """core's own .py files (the unit tests are copied beside them in pot-unit: not core's)."""
    return sorted(f for f in os.listdir(CORE)
                  if f.endswith(".py") and not f.startswith("test_") and f != "golden.py")


def imports(path):
    """The top-level names a module imports (absolute imports only; core has no packages)."""
    with open(path) as f:
        tree = ast.parse(f.read(), path)
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            names.update(a.name.split(".")[0] for a in n.names)
        elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
            names.add(n.module.split(".")[0])
    return names


class StdlibOnly(unittest.TestCase):
    def test_core_is_found(self):
        mods = core_modules()
        for m in ("pot.py", "compose.py", "proxy.py", "broker.py", "pins.py", "shim.py"):
            self.assertIn(m, mods)

    def test_imports_only_the_standard_library(self):
        own = {m[:-3] for m in core_modules()}
        for m in core_modules():
            other = imports(os.path.join(CORE, m)) - set(sys.stdlib_module_names) - own
            self.assertEqual(other, BUILD_ONLY.get(m, set()), f"core/{m} imports {sorted(other)}: pot's core is "
                             "stdlib-only, so the release runs on a plain python3")

    def test_build_only_modules_are_not_imported_by_core(self):
        own = {m[:-3] for m in core_modules()}
        for m in core_modules():
            used = imports(os.path.join(CORE, m)) & own
            for b in BUILD_ONLY:
                self.assertNotIn(b[:-3], used, f"core/{m} imports {b}, which only a root's build runs")

    def test_names_no_store_path(self):
        for m in core_modules():
            with open(os.path.join(CORE, m)) as f:
                found = STORE_PATH.findall(f.read())
            self.assertEqual(found, [], f"core/{m} names a store path: the release carries no store")


if __name__ == "__main__":
    unittest.main()
