"""pot phase 2: pot chooses the run's backend from the root (select_backend): --backend NAME, else the context's
backend, else the root's defaultBackend; a sibling runs under its caller's. A backend pot has not, or one the root
does not offer, is refused (exit 2); a container backend whose probe proves nothing (its engine missing) is refused
naming the engine's error and the way out; pot explain says why. Run with the other unit tests (pot-unit)."""
import os
import stat
import tempfile
import types
import unittest
from unittest import mock

import compose as C
import pot

ROOT = {"backends": {"bubblewrap": {"kind": "bwrap", "program": "/b/bwrap"},
                     "container": {"kind": "container", "program": "/b/container", "engine": "podman"}},
        "defaultBackend": "container", "contexts": {"onbw": {"extends": "work", "backend": "bubblewrap"}}}
MSB = {"kind": "msb", "program": "/b/msb"}
ROOT_MSB = {**ROOT, "backends": {**ROOT["backends"], "msb": MSB},
            "contexts": {**ROOT["contexts"], "vm": {"extends": "dispatch", "backend": "msb"}}}


def host(root=ROOT):
    return types.SimpleNamespace(root=root)


def ctx(name="work"):
    return C.resolve_context(ROOT, name)


class Select(unittest.TestCase):
    def test_the_roots_default(self):
        b = pot.select_backend(host(), {}, ctx())
        self.assertEqual((b["name"], b["kind"], b["engine"], b["why"]), ("container", "container", "podman", "the root's default"))

    def test_auto_is_the_roots_default(self):
        self.assertEqual(pot.select_backend(host(), {"backend": "auto"}, ctx())["name"], "container")

    def test_the_contexts_backend_over_the_roots_default(self):
        b = pot.select_backend(host(), {}, ctx("onbw"))
        self.assertEqual((b["name"], b["why"]), ("bubblewrap", 'context onbw (backend = "bubblewrap")'))

    def test_the_flag_over_the_contexts(self):
        b = pot.select_backend(host(), {"backend": "container"}, ctx("onbw"))
        self.assertEqual((b["name"], b["why"]), ("container", "--backend container"))

    def test_a_sibling_says_its_callers(self):
        b = pot.select_backend(host(), {"backend": "bubblewrap", "siblingOf": {}}, ctx())
        self.assertEqual((b["name"], b["why"]), ("bubblewrap", "its caller's backend (a sibling runs under it)"))

    def test_an_unknown_backend(self):
        with self.assertRaises(C.Refusal) as e:
            pot.select_backend(host(), {"backend": "lxc"}, ctx())
        self.assertEqual(e.exception.message, "pot (work): --backend lxc: pot has no backend lxc (its backends: bubblewrap, container, msb, seatbelt)")
        self.assertEqual(e.exception.status, 2)

    def test_a_backend_not_offered(self):
        root = {"backends": {"bubblewrap": ROOT["backends"]["bubblewrap"]}, "defaultBackend": "bubblewrap"}
        with self.assertRaises(C.Refusal) as e:
            pot.select_backend(host(root), {"backend": "container"}, ctx())
        self.assertEqual(e.exception.message, "pot (work): --backend container: this root does not offer the container backend "
                         "(it offers bubblewrap); a root offers it with pot.lib.mkRoot's container = { engine = \"podman\"; } "
                         "(programs.pot.container)")
        self.assertEqual(e.exception.status, 2)

    def test_msb_not_offered(self):
        with self.assertRaises(C.Refusal) as e:
            pot.select_backend(host(), {"backend": "msb"}, ctx())
        self.assertEqual(e.exception.message, "pot (work): --backend msb: this root does not offer the msb backend "
                         "(it offers bubblewrap, container); a root offers it with pot.lib.mkRoot's msb = { } "
                         "(programs.pot.msb)")
        self.assertEqual(e.exception.status, 2)

    def test_msb_is_a_backend_pot_has(self):
        b = pot.select_backend(host(ROOT_MSB), {}, C.resolve_context(ROOT_MSB, "vm"))
        self.assertEqual((b["name"], b["kind"], b["why"]), ("msb", "msb", 'context vm (backend = "msb")'))
        self.assertIn("msb", pot.BACKENDS)

    def test_a_roots_default_not_offered(self):
        root = {"backends": {"bubblewrap": ROOT["backends"]["bubblewrap"]}, "defaultBackend": "seatbelt"}
        with self.assertRaises(C.Refusal) as e:
            pot.select_backend(host(root), {}, ctx())
        self.assertIn("the root's defaultBackend = \"seatbelt\": this root does not offer the seatbelt backend", e.exception.message)


class Probe(unittest.TestCase):
    def test_a_container_engine_missing(self):
        with tempfile.TemporaryDirectory() as d:
            prog = os.path.join(d, "backend")
            with open(prog, "w") as f:
                f.write("#!/bin/sh\necho '{\"error\":\"podman: can'\"'\"'t run /x/podman: not found\",\"guarantees\":[]}'\n")
            os.chmod(prog, stat.S_IRWXU)
            b = pot.select_backend(host(), {}, ctx())
            with self.assertRaises(C.Refusal) as e:
                pot.probe_now(prog, d, b, host())
        self.assertEqual(e.exception.message,
                         "pot (work): the container backend (podman, the root's default) proves nothing here: podman: can't run "
                         "/x/podman: not found. No run starts under it, and pot never runs one unsandboxed: --backend bubblewrap "
                         "chooses another of this root's backends, pot host CMD runs unsandboxed; pot doctor shows each backend.")


    def test_a_container_probe_is_never_cached(self):
        # container.md: the probe's answer depends on the caller and the engine's state (and, with no program named,
        # on PATH), so pot probes it for every run: a working engine once never vouches for a missing one later
        with tempfile.TemporaryDirectory() as d:
            prog = os.path.join(d, "backend")

            def says(out):
                with open(prog, "w") as f:
                    f.write("#!/bin/sh\necho '" + out + "'\n")
                os.chmod(prog, stat.S_IRWXU)
            h = types.SimpleNamespace(root=ROOT, state=d)
            b = pot.select_backend(h, {}, ctx())
            says('{"guarantees":["own-netns"]}')
            self.assertEqual(pot.probe(prog, d, h, b), ["own-netns"])
            says('{"error":"podman: gone","guarantees":[]}')
            with self.assertRaises(C.Refusal) as e:
                pot.probe(prog, d, h, b)
            self.assertIn("proves nothing here: podman: gone", e.exception.message)

    def test_bubblewraps_probe_is_cached_per_build(self):
        with tempfile.TemporaryDirectory() as d:
            prog = os.path.join(d, "backend")
            with open(prog, "w") as f:
                f.write("#!/bin/sh\necho '{\"guarantees\":[\"own-netns\"]}'\n")
            os.chmod(prog, stat.S_IRWXU)
            h = types.SimpleNamespace(root=ROOT, state=d)
            b = pot.select_backend(h, {"backend": "bubblewrap"}, ctx())
            self.assertEqual(pot.probe(prog, d, h, b), ["own-netns"])
            os.remove(prog)
            self.assertEqual(pot.probe(prog, d, h, b), ["own-netns"])

    def says(self, d, out):
        prog = os.path.join(d, "backend")
        with open(prog, "w") as f:
            f.write("#!/bin/sh\necho '" + out + "'\n")
        os.chmod(prog, stat.S_IRWXU)
        return prog

    def test_an_msb_probe_is_never_cached(self):
        # KVM's and msb's state change under a build (the kvm group, /dev/kvm, msb's own state): probed every run
        with tempfile.TemporaryDirectory() as d:
            h = types.SimpleNamespace(root=ROOT_MSB, state=d)
            b = pot.select_backend(h, {}, C.resolve_context(ROOT_MSB, "vm"))
            prog = self.says(d, '{"guarantees":["separate-kernel","own-netns"]}')
            self.assertEqual(pot.probe(prog, d, h, b), ["separate-kernel", "own-netns"])
            self.assertFalse(os.path.exists(os.path.join(d, "cache")))
            self.says(d, '{"error":"/dev/kvm: permission denied","guarantees":[]}')
            with self.assertRaises(C.Refusal) as e:
                pot.probe(prog, d, h, b)
        self.assertEqual(e.exception.message,
                         "pot (vm): the msb backend (context vm (backend = \"msb\")) proves nothing here: /dev/kvm: "
                         "permission denied. No run starts under it, and pot never runs one unsandboxed: --backend bubblewrap "
                         "chooses another of this root's backends, pot host CMD runs unsandboxed; pot doctor shows each backend.")


class MsbCloneOnly(unittest.TestCase):
    """The msb backend runs dispatch clones only: an in-place run under it is refused (exit 2) before any clone or
    run folder exists."""

    def refused(self, context, flags):
        h = types.SimpleNamespace(root=ROOT_MSB, state="/nonexistent", home="/nonexistent")
        with mock.patch.object(pot, "inside_run", return_value=False), \
                mock.patch.object(pot, "tidy_lost", side_effect=AssertionError("tidy_lost")), \
                mock.patch.object(pot, "new_run_id", side_effect=AssertionError("a run folder")), \
                mock.patch.object(pot, "prepare_clone", side_effect=AssertionError("a clone")):
            with self.assertRaises(C.Refusal) as e:
                pot.run(h, ROOT_MSB, context, flags, ["true"])
        return e.exception

    def test_work_under_msb(self):
        e = self.refused("work", {"backend": "msb"})
        self.assertEqual((e.message, e.status), ("pot (work): the msb backend runs dispatch clones only: pot dispatch CMD, "
                                                 "or pot --clone CMD", 2))

    def test_in_place_in_a_clone_context(self):
        e = self.refused("vm", {"mode": "in-place"})
        self.assertEqual(e.status, 2)

    def test_a_clone_under_msb_goes_on(self):
        # past the check: the next step (the run folder) is reached
        h = types.SimpleNamespace(root=ROOT_MSB, state="/nonexistent", home="/nonexistent")
        with mock.patch.object(pot, "inside_run", return_value=False), mock.patch.object(pot, "tidy_lost"), \
                mock.patch.object(pot, "new_run_id", side_effect=RuntimeError("reached")):
            with self.assertRaises(RuntimeError):
                pot.run(h, ROOT_MSB, "vm", {}, ["true"])


class Uncommitted(unittest.TestCase):
    """An msb run's working tree stays in its VM, which is gone at its end: its uncommitted changes are counted and
    said to be discarded, where bubblewrap's stay in the clone."""

    def record(self, backend):
        import runs as R
        start = {"ev": "start", "by": "host", "run": "9b0e", "context": "vm", "mode": "clone", "backend": backend,
                 "argv": ["sh"], "kits": [], "invoker": "person", "time": "2026-12-14T10:00:00", "pid": 1, "pidStart": 1,
                 "boot": "b", "workspace": [{"id": "repo:h/x", "path": "/home/u/x", "name": "x"}],
                 "command": {"name": "sh"}, "pane": None, "detached": False, "parent": None, "oneRun": [],
                 "clone": {"base": "c9996c5aaaa", "branch": "main", "path": "/s/runs/9b0e/clone"}}
        after = {"ev": "after", "by": "host", "commits": [], "unsigned": 0, "refs": {}, "base": "c9996c5aaaa",
                 "uncommitted": 2, "signs": False}
        ev = [start, {"ev": "exit", "by": "host", "status": 0, "time": "2026-12-14T10:01:00"}, after]
        return pot.record_text(R.record("9b0e", ev, lambda s: False), ev)

    def test_msb_discards_them(self):
        line = next(l for l in self.record("msb") if l.startswith("clone"))
        self.assertIn("2 uncommitted (discarded with the VM)", line)
        line = next(l for l in self.record("bubblewrap") if l.startswith("clone"))
        self.assertIn("2 uncommitted (they stay in the clone)", line)


class Validate(unittest.TestCase):
    def test_a_contexts_backend_the_root_does_not_offer(self):
        root = {"backends": {"bubblewrap": {}}, "contexts": {"ci": {"extends": "work", "backend": "container"}}}
        with self.assertRaises(C.KitError) as e:
            C.validate_root(root)
        self.assertIn('the root\'s contexts: ci: backend = "container": the root offers bubblewrap', e.exception.message)

    def test_an_msb_context_is_clone_mode(self):
        C.validate_root(ROOT_MSB)
        for c in ({"extends": "work", "backend": "msb"}, {"extends": "dispatch", "backend": "msb", "mode": "in-place"}):
            root = {**ROOT_MSB, "contexts": {"vm": c}}
            with self.assertRaises(C.KitError) as e:
                C.validate_root(root)
            self.assertEqual(e.exception.message, 'the root\'s contexts: vm: backend = "msb" runs dispatch clones only: '
                             'give mode = "clone" (or extends = "dispatch")')


if __name__ == "__main__":
    unittest.main()
