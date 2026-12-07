"""Terminal status (status.py): OSC 7501 program-status reports from the host's view of a run, written to the
controlling terminal in Rex (or with POT_STATUS=on), never to a run's output. Run with the other unit tests
(pot-unit)."""
import base64
import os
import signal
import termios
import unittest

import status as S


def b64(s):
    return base64.b64encode(s.encode()).decode()


class Sequence(unittest.TestCase):
    def test_working(self):
        self.assertEqual(S.sequence("working", title="claude", msg="run 7f3a · work · team-kb"),
                         f"\x1b]7501;state=working:id=pot:app=pot:title={b64('claude')}:"
                         f"msg={b64('run 7f3a · work · team-kb')}\x1b\\")

    def test_blocked_permission(self):
        seq = S.sequence("blocked", kind="permission", title="claude", msg="grant: meeting-kit")
        self.assertIn(":kind=permission:", seq)

    def test_kind_only_with_blocked(self):
        self.assertNotIn("kind=", S.sequence("done", kind="permission"))

    def test_no_title_no_msg(self):
        self.assertEqual(S.sequence("idle"), "\x1b]7501;state=idle:id=pot:app=pot\x1b\\")

    def test_unknown_state_refused(self):
        with self.assertRaises(ValueError):
            S.sequence("paused")

    def test_control_characters_dropped(self):
        # the spec refuses a whole report whose decoded text has a control character: pot sends none
        seq = S.sequence("error", msg="exit 1\nsecond\tline\x1b[31m")
        msg = seq.split("msg=")[1].split("\x1b\\")[0]
        self.assertEqual(base64.b64decode(msg).decode(), "exit 1 second line[31m")

    def test_undecodable_argv(self):
        # a command name from bytes that are not UTF-8 (Python's surrogate escapes) is sent, never an exception
        seq = S.sequence("done", title="caf\udce9")
        title = base64.b64decode(seq.split("title=")[1].split("\x1b\\")[0]).decode()
        self.assertTrue(title.startswith("caf"))

    def test_limits(self):
        seq = S.sequence("working", title="t" * 500, msg="é" * 3000)
        title = base64.b64decode(seq.split("title=")[1].split(":")[0]).decode()
        msg = base64.b64decode(seq.split("msg=")[1].split("\x1b\\")[0]).decode()
        self.assertLessEqual(len(title.encode()), 192)
        self.assertLessEqual(len(msg.encode()), 2048)
        self.assertLess(len(seq.encode()), 4096)


class Block(unittest.TestCase):
    """The Rex pane a run was started from (runs/1's start event, rexBlock)."""
    def test_in_rex(self):
        self.assertEqual(S.rex_block({"REX_BLOCK": "block:01a2-b"}), "block:01a2-b")

    def test_outside_rex(self):
        self.assertIsNone(S.rex_block({}))
        self.assertIsNone(S.rex_block({"REX_BLOCK": ""}))

    def test_none_under_tmux(self):
        # a tmux server keeps the REX_BLOCK of the pane that started it: not the pane the run is in
        self.assertIsNone(S.rex_block({"REX_BLOCK": "block:01", "TMUX": "/tmp/tmux-1000/default,1,0"}))

    def test_whatever_status_says(self):
        self.assertEqual(S.rex_block({"REX_BLOCK": "block:01", "POT_STATUS": "off"}), "block:01")

    def test_not_a_block_id(self):
        # later a program passes it to rex: only an id's own characters, at a bounded length
        for v in ("--help", "block:01 x", "block:01\n", "block:", "block:\x1b[31m", "block:" + "a" * 200, "caf\udce9"):
            self.assertIsNone(S.rex_block({"REX_BLOCK": v}), v)


class Enabled(unittest.TestCase):
    def test_auto_in_rex(self):
        self.assertTrue(S.enabled({"REX_BLOCK": "block:01"}))

    def test_auto_elsewhere(self):
        self.assertFalse(S.enabled({}))

    def test_auto_tmux_in_rex(self):
        # tmux drops an OSC it doesn't know: auto stays off under tmux, even inside a Rex pane
        self.assertFalse(S.enabled({"REX_BLOCK": "block:01", "TMUX": "/tmp/tmux-1000/default,1,0"}))

    def test_on_and_off(self):
        self.assertTrue(S.enabled({"POT_STATUS": "on"}))
        self.assertFalse(S.enabled({"REX_BLOCK": "block:01", "POT_STATUS": "off"}))


class Ending(unittest.TestCase):
    def test_exit_0(self):
        self.assertEqual(S.ending(0), ("done", None))

    def test_interrupted(self):
        self.assertEqual(S.ending(130), ("idle", None))

    def test_failed(self):
        self.assertEqual(S.ending(2), ("error", "exit 2"))


class Emit(unittest.TestCase):
    def test_writes_when_enabled(self):
        r, w = os.pipe()
        S.emit("done", msg="run 7f3a", env={"POT_STATUS": "on"}, fd=w)
        os.close(w)
        self.assertTrue(os.read(r, 4096).startswith(b"\x1b]7501;state=done:id=pot"))
        os.close(r)

    def test_silent_when_disabled(self):
        r, w = os.pipe()
        S.emit("done", env={}, fd=w)
        os.close(w)
        self.assertEqual(os.read(r, 4096), b"")
        os.close(r)

    def test_no_terminal_is_quiet(self):
        # no fd and no /dev/tty (a detached run, a builder): nothing raised
        S.emit("done", env={"POT_STATUS": "on"}, tty="/nonexistent/tty")


class Foreground(unittest.TestCase):
    """emit writes to the terminal only from its foreground group: from a background job, under stty tostop, the
    write would stop pot (SIGTTOU)."""

    def on_pty(self, body):
        """BODY in a child whose controlling terminal is a new pty: its exit code, and what reached the terminal."""
        try:
            pid, master = os.forkpty()
        except OSError as e:
            self.skipTest(f"no pty here: {e}")
        if pid == 0:
            try:
                code = body()
            except BaseException:
                code = 99
            os._exit(code)
        out = b""
        while True:
            try:
                b = os.read(master, 4096)
            except OSError:         # EIO: every holder of the terminal is gone
                break
            if not b:
                break
            out += b
        _, st = os.waitpid(pid, 0)
        os.close(master)
        return os.waitstatus_to_exitcode(st), out

    def test_foreground_writes(self):
        def body():
            S.emit("done", env={"POT_STATUS": "on"})
            return 0
        code, out = self.on_pty(body)
        self.assertEqual(code, 0)
        self.assertIn(b"\x1b]7501;state=done:id=pot", out)

    def test_background_writes_nothing_and_never_stops(self):
        def body():
            a = termios.tcgetattr(0)
            a[3] |= termios.TOSTOP
            termios.tcsetattr(0, termios.TCSANOW, a)
            pid = os.fork()
            if pid == 0:
                os.setpgid(0, 0)    # a background job of this terminal
                S.emit("done", env={"POT_STATUS": "on"})
                os._exit(0)
            _, st = os.waitpid(pid, os.WUNTRACED)
            if os.WIFSTOPPED(st):
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                return 1
            return os.waitstatus_to_exitcode(st)
        code, out = self.on_pty(body)
        self.assertEqual(code, 0, "the background write stopped it (SIGTTOU)")
        self.assertNotIn(b"7501", out)


if __name__ == "__main__":
    unittest.main()
