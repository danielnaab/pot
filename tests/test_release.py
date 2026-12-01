"""pot without Nix (phase 2, plan step 7): pot's core runs on a plain python3. Every module of core/ imports only
Python's standard library and core's own modules, and names no store path of its own: a CI host with python3, git
and a container engine runs it from the release tarball (packages.pot-release, docs/reference/release.md). The one
exception is tiocsti.py, which imports libseccomp's bindings and runs only when a root is built (bubblewrap's
TIOCSTI filter), never at run time. The floor, Python 3.11, is checked by running these tests under it
(checks.pot-unit-python311).

Run from `nix flake check` (pot-unit), or: cd core && python3 -m unittest discover -s ../tests -t ../tests"""
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

import compose as C
import pot
import release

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


def export(d, kits=(), grants=None):
    """A fake exported root at D (passthru.export's layout), its store copies under store/."""
    os.makedirs(os.path.join(d, "store", "k-kits", "bin"), exist_ok=True)
    m = {"version": 1, "name": "t", "stateDir": "~/.local/state/pot", "grantsFile": "./grants.json" if grants else "~/g.json",
         "machine": "ci", "git": "/nix/store/g-git/bin/git", "backends": {}, "defaultBackend": "container",
         "potBin": "/nix/store/p-pot/bin", "closure": "/nix/store/c-closure",
         "export": {"version": 1, "image": "./image.json", "imagePaths": "./image-paths", "imageBins": "./image-bins",
                    "hostStore": "./store", "kits": "./kits.json", "config": "./container.json"}}
    files = {
        "root.json": json.dumps(m),
        "container.json": json.dumps({"store": "image", "imagePaths": "./image-paths", "hostStore": "./store",
                                      "imageId": "sha256:" + "ab" * 32, "imageLayers": ["sha256:1"],
                                      "image": "pot-root-t:1", "shim": "/nix/store/p-pot/shim.py"}),
        "image.json": "{}", "image-paths": "/nix/store/p-pot\n",
        "image-bins": "/nix/store/p-pot/bin/pot\n/nix/store/h-hello/bin/hello\n",
        "kits.json": json.dumps(list(kits)),
        "store/k-kits/kit.json": json.dumps({"version": 1}),
    }
    if grants:
        files["grants.json"] = json.dumps(grants)
    for n, t in files.items():
        with open(os.path.join(d, n), "w") as f:
            f.write(t)
    return d


class ExportedRoot(unittest.TestCase):
    """pot phase 2, step 7: the release's bin/pot runs an exported root with the host's programs, given by path."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.root = export(os.path.join(self.d, "root"), grants={"version": 1, "grants": {}, "machines": {"ci": {}}})
        self.bin = os.path.join(self.d, "bin")
        os.makedirs(self.bin)
        for n in ("docker", "podman", "git", "pot-container"):
            with open(os.path.join(self.bin, n), "w") as f:
                f.write("#!/bin/sh\n")
        self.env = {"POT_ENGINE_PROGRAM": f"{self.bin}/docker", "POT_GIT_PROGRAM": f"{self.bin}/git", "HOME": self.d}

    def tearDown(self):
        self.tmp.cleanup()

    def resolve(self, **env):
        return release.resolve(self.root, dict(self.env, **env), lib="/rel/lib/pot", container=f"{self.bin}/pot-container",
                               python="/usr/bin/python3")

    def test_the_exports_paths_and_the_hosts_programs_are_named(self):
        m, cfg, container = self.resolve()
        root = os.path.realpath(self.root)
        self.assertEqual(m["grantsFile"], f"{root}/grants.json")
        self.assertEqual(m["machine"], "ci")
        self.assertEqual(m["git"], f"{self.bin}/git")
        self.assertEqual(m["export"]["hostStore"], f"{root}/store")
        self.assertEqual(m["backends"]["container"]["engine"], "docker")
        self.assertIn("closure-store", m["usualGuarantees"])
        self.assertEqual(cfg["engine"], "docker")
        self.assertEqual(cfg["docker"], f"{self.bin}/docker")
        self.assertEqual((cfg["python"], cfg["proxy"], cfg["broker"], cfg["pins"]),
                         ("/usr/bin/python3", "/rel/lib/pot/proxy.py", "/rel/lib/pot/broker.py", "/rel/lib/pot/pins.py"))
        self.assertEqual((cfg["imagePaths"], cfg["hostStore"]), (f"{root}/image-paths", f"{root}/store"))
        self.assertEqual(cfg["shim"], "/nix/store/p-pot/shim.py")
        self.assertNotIn("imageStore", cfg)
        _, cfg, _ = self.resolve(POT_ENGINE_PROGRAM=f"{self.bin}/podman")
        self.assertEqual(cfg["imageStore"], f"{self.d}/.local/share/containers/storage")
        _, cfg, _ = self.resolve(POT_ENGINE_PROGRAM=f"{self.bin}/podman", POT_IMAGE_STORE="/s")
        self.assertEqual(cfg["imageStore"], "/s")

    def test_a_program_is_never_taken_from_path(self):
        for env, says in [({"POT_ENGINE_PROGRAM": ""}, "POT_ENGINE_PROGRAM is unset"),
                          ({"POT_ENGINE_PROGRAM": "docker"}, "absolute path"),
                          ({"POT_GIT_PROGRAM": "git"}, "absolute path"),
                          ({"POT_GIT_PROGRAM": "/nonexistent/git"}, "no such file"),
                          ({"POT_ENGINE_PROGRAM": f"{self.bin}/git"}, "set POT_ENGINE")]:
            with self.assertRaises(release.ReleaseError) as e:
                self.resolve(**env)
            self.assertIn(says, str(e.exception))

    def test_a_root_that_is_not_exported_is_refused(self):
        with open(os.path.join(self.root, "root.json"), "w") as f:
            json.dump({"name": "t"}, f)
        with self.assertRaises(release.ReleaseError) as e:
            self.resolve()
        self.assertIn("not an exported root", str(e.exception))

    def test_placed_in_pots_state_and_run_by_the_core(self):
        m, cfg, container = self.resolve()
        path = release.place(m, cfg, container, self.d)
        with open(path) as f:
            placed = json.load(f)
        prog = placed["backends"]["container"]["program"]
        self.assertTrue(prog.startswith(f"{self.d}/.local/state/pot/release/"))
        with open(prog) as f:
            self.assertIn(f"--config '{os.path.dirname(prog)}/container.json'", f.read())
        self.assertTrue(os.access(prog, os.X_OK))
        # the grants file's machines entry is the export's machine's
        host = pot.Host(placed)
        self.assertEqual(host.machine, "ci")
        self.assertEqual(host.grants_path, f"{os.path.realpath(self.root)}/grants.json")
        with open(host.grants_path) as f:
            self.assertEqual(C.grant_entry(dict(json.load(f), machines={"ci": {"k": {"requests": []}}}), "k", host.machine)[1],
                             "machines.ci")

    def test_the_core_reads_the_hosts_copies_and_the_images_programs(self):
        m, _, _ = self.resolve()
        root = os.path.realpath(self.root)
        self.assertEqual(pot.host_file(m, "/nix/store/k-kits/kit.json"), f"{root}/store/k-kits/kit.json")
        self.assertEqual(pot.host_file(m, "/etc/x"), "/etc/x")
        self.assertEqual(pot.host_file({}, "/nix/store/k-kits/kit.json"), "/nix/store/k-kits/kit.json")
        self.assertTrue(pot.store_x(m, "/nix/store/h-hello/bin/hello"))
        self.assertFalse(pot.store_x(m, "/nix/store/h-hello/bin/other"))


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "-C", cwd, *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class ResolvedKits(unittest.TestCase):
    """The export's resolved kits are used only for the tree they were built from; anything else is refused, and pot
    never builds a kit (no nix: the root names none that exists)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(os.path.join(self.repo, "nix"))
        git(self.repo, "init", "-q")
        for n in ("nix/flake.nix", "README.md"):
            with open(os.path.join(self.repo, n), "w") as f:
                f.write("x\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "one")
        self.tree = git(self.repo, "rev-parse", "HEAD:nix")

    def tearDown(self):
        self.tmp.cleanup()

    def host(self, kits):
        root = export(os.path.join(self.tmp.name, "root"), kits)
        m, _, _ = release.resolve(root, {"POT_ENGINE_PROGRAM": "/bin/sh", "POT_ENGINE": "docker",
                                         "POT_GIT_PROGRAM": subprocess.run(["sh", "-c", "command -v git"], capture_output=True,
                                                                           text=True).stdout.strip()},
                                  container="/bin/sh", python="/usr/bin/python3")
        m["nix"] = "/nonexistent/nix"
        h = pot.Host(m)
        h.state = os.path.join(self.tmp.name, "state")
        return h

    def kit(self, host):
        w = {"top": self.repo}
        return pot.repo_kit(host, w, "nix", "work")

    def test_the_kits_of_the_exports_tree_are_used(self):
        h = self.host([{"tree": self.tree, "out": "/nix/store/k-kits"}])
        self.assertEqual(self.kit(h), ("/nix/store/k-kits", "pot-kits"))
        self.assertEqual(pot.read_bundle(h, "/nix/store/k-kits", "pot-kits", self.repo, "work").get("version"), 1)
        # a tree the export resolved with no pot-kits: none, never built
        h = self.host([{"tree": self.tree, "out": None}])
        self.assertEqual(self.kit(h), (None, None))
        # the rest of the repository may change
        with open(os.path.join(self.repo, "README.md"), "w") as f:
            f.write("y\n")
        h = self.host([{"tree": self.tree, "out": "/nix/store/k-kits"}])
        self.assertEqual(self.kit(h), ("/nix/store/k-kits", "pot-kits"))

    def test_another_tree_or_a_changed_one_is_refused_never_built(self):
        h = self.host([{"tree": "0" * 40, "out": "/nix/store/k-kits"}])
        with self.assertRaises(C.Refusal) as e:
            self.kit(h)
        self.assertIn("is not the tree the exported root's kits were built from", e.exception.message)
        self.assertIn("build a new export", e.exception.message)
        h = self.host([{"tree": self.tree, "out": "/nix/store/k-kits"}])
        with open(os.path.join(self.repo, "nix", "flake.nix"), "w") as f:
            f.write("changed\n")
        with self.assertRaises(C.Refusal) as e:
            self.kit(h)
        self.assertIn("its files differ from the commit's", e.exception.message)
        git(self.repo, "checkout", "-q", "--", "nix/flake.nix")
        with open(os.path.join(self.repo, "nix", "new.nix"), "w") as f:
            f.write("new\n")
        with self.assertRaises(C.Refusal):
            self.kit(h)


if __name__ == "__main__":
    unittest.main()
