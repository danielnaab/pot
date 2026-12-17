"""pot's broker (core/broker.py): opt-in limits on host processes (pot-msb, network slice §5). With `--max-fetches N`
or `--max-status N`, a request that is read and allowed while N of its kind are running is answered
`ERR busy: …` and closed, before any ssh or workmux starts; without the flags there is no limit (bubblewrap, the
container)."""
import json
import os
import shutil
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

# a fake host workmux or ssh: it records that it started, then waits until the test lets it go
FAKE = """import os, sys, time
d = os.path.dirname(os.path.abspath(__file__))
if "-G" in sys.argv:
    real = open(os.path.join(d, "real-ssh")).read().strip()
    os.execv(real, [real] + sys.argv[1:])
open(os.path.join(d, "started"), "a").write("x\\n")
while not os.path.exists(os.path.join(d, "release")):
    time.sleep(0.02)
"""


@unittest.skipUnless(REAL_SSH, "no ssh on PATH: the broker asks ssh -G")
@unittest.skipUnless(hasattr(os, "waitid"), "no os.waitid in this Python (macOS before 3.13): broker.py refuses to start "
                     "(test_broker_fetch.Refused)")
class Broker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.fake = os.path.join(self.dir, "fake")
        with open(self.fake, "w") as f:
            f.write(f"#!{sys.executable}\n{FAKE}")
        os.chmod(self.fake, 0o700)
        with open(os.path.join(self.dir, "real-ssh"), "w") as f:
            f.write(REAL_SSH)  # the fake's -G: what host ssh resolves (the broker asks it first)
        self.socks = []
        self.proc = None

    def tearDown(self):
        open(os.path.join(self.dir, "release"), "w").close()
        for s in self.socks:
            s.close()
        if self.proc:
            self.proc.terminate()
            self.proc.wait(5)
            self.proc.stdout.close()
        time.sleep(0.1)  # the fakes see release and exit
        self.tmp.cleanup()

    def start(self, *extra):
        argv = [sys.executable, "-I", BROKER, "--context", "work", "--denials", "denials",
                "--status", "relay.sock", "--workmux", self.fake, "--pane", "%1",
                "--git", "git.sock", "--ssh", self.fake, "--binding", "--remote", "ssh://git@forge.example/u/*",
                *extra]
        self.proc = subprocess.Popen(argv, cwd=self.dir, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     env={**os.environ, "HOME": self.dir})  # no ssh config of the caller's
        self.assertEqual(self.proc.stdout.readline(), b"LISTENING\n")

    def connect(self, sock, head):
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(5)
        s.connect(os.path.join(self.dir, sock))
        s.sendall(json.dumps(head).encode() + b"\n")
        self.socks.append(s)
        return s

    def answer(self, s):
        with s.makefile("rb") as f:
            return f.readline().decode()

    def count(self):
        path = os.path.join(self.dir, "started")
        if not os.path.exists(path):
            return 0
        with open(path) as f:
            return len(f.read().splitlines())

    def started(self, n):
        for _ in range(250):
            if self.count() >= n:
                return True
            time.sleep(0.02)
        return False

    def fetch(self, repo="repo"):
        return self.connect("git.sock", {"argv": ["git@forge.example", f"git-upload-pack '/u/{repo}'"], "protocol": ""})

    def status(self):
        return self.connect("relay.sock", ["set-window-status", "working"])

    def test_max_fetches(self):
        self.start("--max-fetches", "2")
        a, b = self.fetch(), self.fetch()
        self.assertEqual((self.answer(a), self.answer(b)), ("OK\n", "OK\n"))
        self.assertTrue(self.started(2))
        c = self.fetch()
        self.assertEqual(self.answer(c), "ERR busy: 2 fetches at once\n")
        self.assertEqual(c.recv(1), b"")  # closed
        time.sleep(0.1)
        self.assertEqual(self.count(), 2)  # no third ssh

    def test_refused_before_busy(self):
        # a request that is not allowed is refused as before, and takes no place
        self.start("--max-fetches", "1")
        a = self.fetch()
        self.assertEqual(self.answer(a), "OK\n")
        bad = self.connect("git.sock", {"argv": ["git@other.example", "git-upload-pack '/x'"], "protocol": ""})
        self.assertIn("not a bound git.fetch remote", self.answer(bad))

    def test_fetch_place_freed(self):
        self.start("--max-fetches", "1")
        a = self.fetch()
        self.assertEqual(self.answer(a), "OK\n")
        self.assertTrue(self.started(1))
        open(os.path.join(self.dir, "release"), "w").close()
        a.shutdown(socket.SHUT_WR)
        with a.makefile("rb") as f:
            self.assertEqual(f.read(), b"")  # the fetch ends
        os.unlink(os.path.join(self.dir, "release"))
        for _ in range(100):  # the broker frees its place once ssh has exited
            b = self.fetch()
            line = self.answer(b)
            if line == "OK\n":
                break
            time.sleep(0.05)
        self.assertEqual(line, "OK\n")

    def test_max_status(self):
        self.start("--max-status", "1")
        a = self.status()
        self.assertTrue(self.started(1))
        b = self.status()
        self.assertEqual(self.answer(b), "ERR busy: 1 status updates at once\n")
        self.assertEqual(b.recv(1), b"")
        time.sleep(0.1)
        self.assertEqual(self.count(), 1)
        open(os.path.join(self.dir, "release"), "w").close()
        self.assertEqual(self.answer(a), "OK\n")

    def test_refused_status_takes_no_place(self):
        self.start("--max-status", "1")
        self.status()
        self.assertTrue(self.started(1))
        bad = self.connect("relay.sock", ["kill-server"])
        self.assertEqual(self.answer(bad), "ERR only set-window-status and register-agent are relayed\n")

    def test_no_limit_without_the_flags(self):
        self.start()
        fetches = [self.fetch() for _ in range(5)]
        self.assertEqual([self.answer(s) for s in fetches], ["OK\n"] * 5)
        for _ in range(5):
            self.status()
        self.assertTrue(self.started(10))


if __name__ == "__main__":
    unittest.main()
