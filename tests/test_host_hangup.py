"""pot host, hung up or terminated (a closed terminal pane): HUP and TERM to pot go on to the command, and pot stays
to log its exit and the after look, so the run is ended, not lost, and the command is not left running. Under a pty
(pty.fork: pot leads a new session, as `rex window new -- pot host CMD` does) and off a terminal. Run with the other
unit tests (pot-unit); needs git, and a pty for the terminal cases."""
import json
import os
import pty
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

import fg
import pot
import runs as R
from test_v2210 import GIT, Env, git

# the command: writes its pid, then sleeps; HUP and TERM at their defaults, or trapped (an agent ending on its own,
# deaf to the repeats a closed pane sends: the terminal's, then the shell's through pot's relay; one that is not may
# die of the repeat and log 129, which made this test flaky)
SLEEPER = ("import os, signal, sys, time\n"
           "def end(*_):\n"
           "    signal.signal(signal.SIGHUP, signal.SIG_IGN)\n"
           "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
           "    sys.exit(0)\n"
           "if sys.argv[2] == 'trap':\n"
           "    signal.signal(signal.SIGHUP, end)\n"
           "    signal.signal(signal.SIGTERM, end)\n"
           "open(sys.argv[1] + '.tmp', 'w').write(str(os.getpid()))\n"
           "os.rename(sys.argv[1] + '.tmp', sys.argv[1])\n"
           "time.sleep(60)\n")


def gone(pid, wait=5.0):
    """Whether PID has exited (or is a zombie: ended, awaiting its parent's wait) within WAIT seconds."""
    end = time.time() + wait
    while time.time() < end:
        try:
            with open(f"/proc/{pid}/stat") as f:
                if f.read().rsplit(")", 1)[1].split()[0] == "Z":
                    return True
        except FileNotFoundError:
            return True
        except OSError:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
        time.sleep(0.05)
    return False


@unittest.skipUnless(GIT, "needs git")
class Hangup(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        Env(self, POT_QUIET="1", POT_STATUS="0")
        self.repo = os.path.join(self.d, "r")
        git(self.d, "init", "-q", "-b", "main", self.repo)
        git(self.repo, "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "base")
        self.script = os.path.join(self.d, "sleeper.py")
        with open(self.script, "w") as f:
            f.write(SLEEPER)
        self.pidfile = os.path.join(self.d, "cmd.pid")
        self.root = {"stateDir": os.path.join(self.d, "state"), "grantsFile": os.path.join(self.d, "grants.json"),
                     "git": GIT}

    def body(self, mode):
        """In the child: pot host CMD in the repository, its status in a file."""
        os.chdir(self.repo)
        host = pot.Host(self.root)
        status = pot.host_run(host, self.root, {"name": "t"}, {}, [sys.executable, "-I", self.script, self.pidfile, mode],
                              quiet_line=True, shows=False)
        with open(os.path.join(self.d, "status"), "w") as f:
            f.write(str(status))

    def child_pid(self):
        for _ in range(200):
            if os.path.exists(self.pidfile):
                with open(self.pidfile) as f:
                    return int(f.read())
            time.sleep(0.05)
        self.fail("the command never started")

    def run_record(self):
        rd = os.path.join(self.root["stateDir"], "runs")
        (rid,) = os.listdir(rd)
        events = R.read_log(os.path.join(rd, rid, "log.jsonl"))
        return [e["ev"] for e in events], R.record(rid, events, R.process_alive), events

    def under_pty(self, signal_pot, mode="default"):
        """pot in a new session on a pty; SIGNAL_POT(pot's pid, the pty's master) ends it as a closed pane would.
        pot's own wait status."""
        try:
            pid, fd = pty.fork()
        except OSError as e:
            raise unittest.SkipTest(f"no pty: {e}")
        if pid == 0:
            code = 70
            try:
                self.body(mode)
                code = 0
            finally:
                os._exit(code)
        try:
            cmd = self.child_pid()
            signal_pot(pid, fd, cmd)
            for _ in range(200):
                got, st = os.waitpid(pid, os.WNOHANG)
                if got:
                    break
                try:
                    os.read(fd, 4096)       # drain whatever pot writes, while the pty is open
                except OSError:
                    time.sleep(0.05)
            else:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                self.fail("pot never ended")
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
        self.assertTrue(gone(cmd), "the command was left running")
        return st, cmd

    def assert_ended(self, status):
        evs, rec, events = self.run_record()
        self.assertEqual(evs[0], "start")
        self.assertIn("exit", evs)
        self.assertIn("after", evs)
        self.assertEqual(rec["state"], "exited")
        self.assertFalse(rec["lost"])
        self.assertEqual(rec["exit"], status)
        with open(os.path.join(self.d, "status")) as f:
            self.assertEqual(f.read(), str(status))
        return events

    def test_hup_to_pot_alone_reaches_the_command(self):
        # (c): only pot is signalled; the command, in its own group at the terminal, used to be orphaned
        st, _ = self.under_pty(lambda p, fd, c: os.kill(p, signal.SIGHUP))
        self.assertTrue(os.WIFEXITED(st) and os.WEXITSTATUS(st) == 0, st)
        self.assert_ended(128 + signal.SIGHUP)

    def test_term_to_pot_alone_reaches_the_command(self):
        st, _ = self.under_pty(lambda p, fd, c: os.kill(p, signal.SIGTERM))
        self.assertTrue(os.WIFEXITED(st) and os.WEXITSTATUS(st) == 0, st)
        self.assert_ended(128 + signal.SIGTERM)

    def test_a_closed_pane(self):
        # the pane closes: the terminal is gone (writes fail with EIO), its foreground group, the command's, is hung
        # up, and so is pot (here the session leader; at a shell, through the shell's own hang-up)
        def close(p, fd, c):
            os.close(fd)
            # closing the terminal may already have hung up and ended the command's group, or pot: a signal to one
            # that is gone is no error (it raced the kernel's own hang-up)
            for send, target in ((os.killpg, c), (os.kill, p)):
                try:
                    send(target, signal.SIGHUP)
                except ProcessLookupError:
                    pass
        st, _ = self.under_pty(close)
        self.assert_ended(128 + signal.SIGHUP)

    def test_an_agent_that_ends_on_its_own_hang_up(self):
        # (d): the command traps HUP and exits 0; pot, hung up too, logs that 0
        def close(p, fd, c):
            os.close(fd)
            os.killpg(c, signal.SIGHUP)
            os.kill(p, signal.SIGHUP)
        self.under_pty(close, mode="trap")
        self.assert_ended(0)

    def test_off_a_terminal(self):
        # a script's pot host: the command runs in pot's group; TERM to pot alone still reaches it, once
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(r)
            os.setsid()
            nul = os.open(os.devnull, os.O_RDWR)
            for i in (0, 1, 2):
                os.dup2(nul, i)
            code = 70
            try:
                self.body("default")
                code = 0
            finally:
                os._exit(code)
        os.close(w)
        os.close(r)
        cmd = self.child_pid()
        os.kill(pid, signal.SIGTERM)
        _, st = os.waitpid(pid, 0)
        self.assertTrue(os.WIFEXITED(st) and os.WEXITSTATUS(st) == 0, st)
        self.assertTrue(gone(cmd))
        self.assert_ended(128 + signal.SIGTERM)


class Relay(unittest.TestCase):
    def test_once_per_signal_and_handlers_restored(self):
        before = signal.getsignal(signal.SIGHUP)
        p = subprocess.Popen([sys.executable, "-c",
                              "import signal, sys, time\n"
                              "n = []\n"
                              "signal.signal(signal.SIGHUP, lambda *_: n.append(1))\n"
                              "print('ready', flush=True)\n"
                              "time.sleep(1.5)\n"
                              "print(len(n), flush=True)\n"],
                             stdout=subprocess.PIPE, text=True)
        self.assertEqual(p.stdout.readline().strip(), "ready")
        with fg.Relay() as relay:
            relay.attach(p, False)
            os.kill(os.getpid(), signal.SIGHUP)
            os.kill(os.getpid(), signal.SIGHUP)
            out = p.communicate()[0]
        self.assertEqual(out.strip(), "1")
        self.assertEqual(relay.got, [signal.SIGHUP, signal.SIGHUP])
        self.assertIs(signal.getsignal(signal.SIGHUP), before)

    def test_before_the_command_starts(self):
        with fg.Relay() as relay:
            os.kill(os.getpid(), signal.SIGTERM)
            p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            relay.attach(p, False)
            self.assertEqual(p.wait(10), -signal.SIGTERM)

    def test_after_the_command_ended(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        with fg.Relay() as relay:
            relay.attach(p, False)
            os.kill(os.getpid(), signal.SIGHUP)     # recorded, and no signal to a pid that may be another's now
        self.assertEqual(relay.got, [signal.SIGHUP])
        self.assertEqual(relay.sent, set())


class DeadTerminal(unittest.TestCase):
    def test_err_on_a_dead_terminal(self):
        class Dead:
            def write(self, _):
                raise OSError(5, "Input/output error")

            def flush(self):
                pass
        was = sys.stderr
        sys.stderr = Dead()
        try:
            pot.err("pot: host run ab12 · 1 commit on HEAD")
            pot.err("again")
            self.assertEqual(sys.stderr.name, os.devnull)
        finally:
            if sys.stderr is not was:
                sys.stderr.close()
            sys.stderr = was


if __name__ == "__main__":
    unittest.main()
