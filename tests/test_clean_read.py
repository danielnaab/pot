"""A read-only clone run that leaves nothing in its clone (pot.clean_read) has its clone discarded at its end, by
--discard's steps (pot.drop_clone): the backend's cleanup first, the clone kept whole when it fails, and a discard
event whose why is clean. Anything the host's look found keeps it, as does write access or a recovered after. Run
with the other unit tests (pot-unit)."""
import io
import json
import os
import shutil
import sys
import tempfile
import textwrap
import types
import unittest
from contextlib import redirect_stderr

import pot

READ = {"access": "read"}
CLEAN = {"ev": "after", "by": "host", "commits": [], "refs": {}, "scions": {}, "uncommitted": 0, "refCommits": {},
         "signs": False, "gitlinks": [], "root_attention": []}


class CleanRead(unittest.TestCase):
    def test_a_read_only_run_that_left_nothing(self):
        self.assertTrue(pot.clean_read(CLEAN, READ))

    def test_write_access_keeps_it(self):
        self.assertFalse(pot.clean_read(CLEAN, {"access": "write"}))

    def test_an_unknown_uncommitted_count_keeps_it(self):
        # the look's git status failed (bwrap), or msb's status.txt never came back: None, or no count at all
        self.assertFalse(pot.clean_read({**CLEAN, "uncommitted": None}, READ))
        self.assertFalse(pot.clean_read({k: v for k, v in CLEAN.items() if k != "uncommitted"}, READ))

    def test_no_after_event_keeps_it(self):
        self.assertFalse(pot.clean_read(None, READ))
        self.assertFalse(pot.clean_read({"fetch_failed": "pending: pot runs a7a7"}, READ))

    def test_anything_the_look_found_keeps_it(self):
        for extra in ({"commits": [{"sha": "a"}]}, {"refCommits": {"main": 1}}, {"refs": {"new": "e91d2c7"}},
                      {"uncommitted": 1}, {"fetch_failed": "listing its refs: error: x"},
                      {"scions": {"sub": {"commits": [{"sha": "b"}]}}}, {"recovered": True},
                      {"denials": [{"host": "x.invalid", "port": 443, "count": 1}]}, {"new_git_metadata": [".git/x"]},
                      {"touches_host_run": ["x"]}):
            with self.subTest(extra=extra):
                self.assertFalse(pot.clean_read({**CLEAN, **extra}, READ))


class DropClone(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        self.state = os.path.join(self.d, "state")
        self.rd = os.path.join(self.state, "runs", "c1ea")
        os.makedirs(os.path.join(self.rd, "clone"))
        prog = os.path.join(self.d, "backend")
        with open(prog, "w") as f:
            f.write(f"#!{sys.executable} -I\n" + textwrap.dedent(f"""\
                import sys
                open({self.d + "/calls"!r}, "a").write(" ".join(sys.argv[1:-1]) + "\\n")
                try:
                    sys.exit(int(open({self.d + "/cleanup-exit"!r}).read()))
                except OSError:
                    sys.exit(0)
                """))
        os.chmod(prog, 0o755)
        self.host = types.SimpleNamespace(git=shutil.which("git") or "git", home=self.d, state=self.state,
                                          root={"backends": {"msb": {"program": prog}}})
        with open(os.path.join(self.rd, "log.jsonl"), "w") as f:
            for e in ({"ev": "start", "mode": "clone", "backend": "msb", "time": "2026-12-25T10:00:00",
                       "clone": {"base": "0" * 40, "branch": "main"}},
                      {"ev": "exit", "status": 1, "time": "2026-12-25T10:01:00"}, CLEAN):
                f.write(json.dumps(e) + "\n")
        with open(os.path.join(self.rd, "launch.json"), "w") as f:
            json.dump({}, f)

    def events(self):
        with open(os.path.join(self.rd, "log.jsonl")) as f:
            return [json.loads(l) for l in f]

    def test_discards_and_logs_clean(self):
        _, why = pot.drop_clone(self.host, "c1ea", self.rd, self.events(), "clean")
        self.assertIsNone(why)
        self.assertFalse(os.path.exists(os.path.join(self.rd, "clone")))
        last = self.events()[-1]
        self.assertEqual((last["ev"], last["by"], last["why"]), ("discard", "host", "clean"))
        rec, _ = pot.load_record(self.host, "c1ea", self.rd)
        self.assertEqual(rec["state"], "exited")
        self.assertTrue(rec["clone"]["discarded"])

    def calls(self):
        with open(os.path.join(self.d, "calls")) as f:
            return f.read().splitlines()

    def test_pots_own_discard_gives_plain_cleanup(self):
        # never msb's cleanup --discard, which may remove a VM's uncollected commits
        pot.drop_clone(self.host, "c1ea", self.rd, self.events(), "clean", discard=False)
        self.assertEqual(self.calls(), ["cleanup"])

    def test_the_persons_discard_gives_cleanup_discard(self):
        pot.drop_clone(self.host, "c1ea", self.rd, self.events(), "person")
        self.assertEqual(self.calls(), ["cleanup --discard"])

    def test_a_live_runs_pins_keep_it(self):
        # cleanup_run leaves a run whose pot still holds its placeholders' list: None, never False (which is 0)
        import fcntl
        fd = os.open(os.path.join(self.rd, pot.PINS_USED), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_SH)
        _, why = pot.drop_clone(self.host, "c1ea", self.rd, self.events(), "clean", discard=False)
        self.assertEqual(why, "it is still running")
        self.assertTrue(os.path.isdir(os.path.join(self.rd, "clone")))
        self.assertFalse(os.path.exists(os.path.join(self.d, "calls")))

    def test_kept_whole_when_the_cleanup_fails(self):
        with open(os.path.join(self.d, "cleanup-exit"), "w") as f:
            f.write("1")
        with redirect_stderr(io.StringIO()):
            _, why = pot.drop_clone(self.host, "c1ea", self.rd, self.events(), "clean")
        self.assertEqual(why, "its backend's cleanup failed (exit 1)")
        self.assertTrue(os.path.isdir(os.path.join(self.rd, "clone")))
        self.assertNotIn("discard", [e["ev"] for e in self.events()])


if __name__ == "__main__":
    unittest.main()
