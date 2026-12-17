"""pot's broker (core/broker.py): `--worker-groups` (pot-msb on macOS, lead decision 7). With it, each worker leads a
process group of its own in the broker's session, not a new session, so the msb backend's supervisor, whose session
holds the broker, tears down whatever a worker left; the request's end still kills the worker's whole group. Without
it, each worker leads a session of its own, as before (bubblewrap, the container).

Every process this test signals is one it started (the broker), or one in a session it made (the broker's, started
with a session of its own) or the broker made for a worker; none is signalled by -1 or 0."""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BROKER = next(p for p in (os.path.join(HERE, "broker.py"), os.path.join(HERE, "..", "core", "broker.py"))
              if os.path.exists(p))
REAL_SSH = shutil.which("ssh")

# a fake host ssh: its -G is the real one's; else it writes its pid, group and session, starts a child that writes its
# own pid and waits (60 s at most, its stdin and stdout /dev/null, so ssh's output ends with ssh), and waits until the
# test lets it go
FAKE = """import os, sys, time
d = os.path.dirname(os.path.abspath(__file__))
if "-G" in sys.argv:
    real = open(os.path.join(d, "real-ssh")).read().strip()
    os.execv(real, [real] + sys.argv[1:])
if os.fork() == 0:
    null = os.open(os.devnull, os.O_RDWR)
    os.dup2(null, 0)
    os.dup2(null, 1)
    open(os.path.join(d, "child"), "w").write(str(os.getpid()))
    time.sleep(60)
    os._exit(0)
open(os.path.join(d, "worker"), "w").write("%d %d %d" % (os.getpid(), os.getpgid(0), os.getsid(0)))
while not os.path.exists(os.path.join(d, "release")):
    time.sleep(0.02)
"""


def alive(pid):
    """Whether PID is there (a zombie is not, on macOS), without signalling it."""
    try:
        os.getsid(pid)
        return True
    except ProcessLookupError:
        return False


@unittest.skipUnless(REAL_SSH, "no ssh on PATH: the broker asks ssh -G")
@unittest.skipUnless(hasattr(os, "waitid"), "no os.waitid in this Python (macOS before 3.13): broker.py refuses to start (Refused)")
class WorkerGroups(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.fake = os.path.join(self.dir, "fake")
        with open(self.fake, "w") as f:
            f.write(f"#!{sys.executable}\n{FAKE}")
        os.chmod(self.fake, 0o700)
        with open(os.path.join(self.dir, "real-ssh"), "w") as f:
            f.write(REAL_SSH)
        self.socks = []
        self.proc = None

    def tearDown(self):
        for s in self.socks:
            s.close()
        # anything of a fake's left: only in the broker's session or a worker's (both this test's)
        sessions = {self.proc.pid} if self.proc else set()
        worker = self.read("worker")
        if worker:
            sessions.add(int(worker.split()[0]))
        for name in ("worker", "child"):
            text = self.read(name)
            if not text:
                continue
            pid = int(text.split()[0])
            try:
                if pid > 1 and pid != os.getpid() and os.getsid(pid) in sessions:
                    os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if self.proc:
            self.proc.terminate()
            self.proc.wait(5)
            self.proc.stdout.close()
        self.tmp.cleanup()

    def read(self, name):
        path = os.path.join(self.dir, name)
        for _ in range(250):
            if os.path.exists(path):
                with open(path) as f:
                    text = f.read()
                if text:
                    return text
            time.sleep(0.02)
        return None

    def start(self, *extra):
        argv = [sys.executable, "-I", BROKER, "--context", "work", "--denials", "denials",
                "--git", "git.sock", "--ssh", self.fake, "--binding", "--remote", "ssh://git@forge.example/u/*",
                *extra]
        # a session of the test's own: the broker leads it
        self.proc = subprocess.Popen(argv, cwd=self.dir, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     env={**os.environ, "HOME": self.dir}, start_new_session=True)
        self.assertEqual(self.proc.stdout.readline(), b"LISTENING\n")

    def fetch(self):
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(5)
        s.connect(os.path.join(self.dir, "git.sock"))
        s.sendall(json.dumps({"argv": ["git@forge.example", "git-upload-pack '/u/repo'"], "protocol": ""}).encode()
                  + b"\n")
        self.socks.append(s)
        with s.makefile("rb") as f:
            self.assertEqual(f.readline(), b"OK\n")
        return s

    def worker(self):
        pid, pgid, sid = (int(x) for x in self.read("worker").split())
        return pid, pgid, sid, int(self.read("child"))

    def ended(self, *pids):
        """End the request: ssh exits, its output ended; then the worker's whole group is killed, its child too."""
        open(os.path.join(self.dir, "release"), "w").close()
        for _ in range(500):
            if not any(alive(p) for p in pids):
                return True
            time.sleep(0.02)
        return False

    def test_worker_groups(self):
        self.start("--worker-groups")
        self.fetch()
        pid, pgid, sid, child = self.worker()
        self.assertEqual(sid, self.proc.pid)  # the broker's session
        self.assertEqual(pgid, pid)           # a group of its own
        self.assertNotEqual(pgid, self.proc.pid)
        self.assertEqual(os.getsid(child), self.proc.pid)
        self.assertEqual(os.getpgid(child), pid)
        self.assertTrue(self.ended(pid, child))

    def test_without_worker_groups(self):
        self.start()
        self.fetch()
        pid, pgid, sid, child = self.worker()
        self.assertEqual((sid, pgid), (pid, pid))  # a session of its own, as before
        self.assertEqual(os.getsid(child), pid)
        self.assertTrue(self.ended(pid, child))

    def test_worker_groups_takes_no_value(self):
        # a flag, not an option: what follows is read as before
        self.start("--worker-groups", "--max-fetches", "1")
        self.fetch()
        pid, pgid, sid, child = self.worker()
        self.assertEqual(sid, self.proc.pid)
        self.assertTrue(self.ended(pid, child))


if __name__ == "__main__":
    unittest.main()
