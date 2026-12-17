"""pot's proxy (core/proxy.py) and broker (core/broker.py) under a run that refuses without end (msb network review 1,
finding 4): what they keep and write on the host is bounded. The proxy remembers at most DENIED_MAX refused
destinations (and writes that many to --denials, then one line saying the rest are not listed), shows at most
NOTIFY_MAX pane messages in NOTIFY_WINDOW seconds (the rest summarised in one message when the window ends), and stops
its log at LOG_MAX bytes with one LOGFULL line; the after event's readers (bwrap's, pot_backend's) read a bounded
part of the log, count a bounded number of destinations, and say what went past either bound. Run with the other
unit tests (pot-unit)."""
import asyncio
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import bwrap
import compose
import pot
import proxy

HERE = os.path.dirname(os.path.abspath(__file__))
PROXY = next(p for p in (os.path.join(HERE, "proxy.py"), os.path.join(HERE, "..", "core", "proxy.py"))
             if os.path.exists(p))
BROKER = os.path.join(os.path.dirname(PROXY), "broker.py")

# a fake host tmux: each call appends its arguments' last one (the message) to a file beside it
FAKE_TMUX = """import os, sys
open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "shown"), "a").write(sys.argv[-1] + "\\n")
"""


def connect(path, host):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(5)
    s.connect(path)
    s.sendall(f"CONNECT {host} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
    with s.makefile("rb") as f:
        line = f.readline()
    s.close()
    return line


class ProxyProcess(unittest.TestCase):
    """The proxy as runs start it: many distinct refused destinations, fast."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.tmux = os.path.join(self.dir, "tmux")
        with open(self.tmux, "w") as f:
            f.write(f"#!{sys.executable}\n{FAKE_TMUX}")
        os.chmod(self.tmux, 0o700)
        self.log = open(os.path.join(self.dir, "proxy.log"), "w")
        self.proc = subprocess.Popen([sys.executable, "-I", "-S", PROXY, "proxy.sock", "--denials", "denials",
                                      "--context", "work", "--tmux", self.tmux, "--pane", "%1", "allowed.example:443"],
                                     cwd=self.dir, stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(300):
            if os.path.exists(os.path.join(self.dir, "proxy.sock")):
                break
            time.sleep(0.01)

    def tearDown(self):
        self.proc.terminate()
        self.proc.wait(5)
        self.log.close()
        self.tmp.cleanup()

    def read(self, name):
        p = os.path.join(self.dir, name)
        if not os.path.exists(p):
            return ""
        with open(p) as f:
            return f.read()

    def test_many_distinct_denials(self):
        n = proxy.DENIED_MAX + 44
        for i in range(n):
            self.assertTrue(connect(os.path.join(self.dir, "proxy.sock"), f"d{i}.example:443").startswith(b"HTTP/1.1 403"))
        time.sleep(0.3)  # the fake tmux calls end
        denials = self.read("denials")
        self.assertEqual(denials.count("(not in this run)"), proxy.DENIED_MAX)
        self.assertIn(f"pot (work): the run tried more than {proxy.DENIED_MAX} refused destinations: "
                      "the rest are not listed here.\n", denials)
        self.assertEqual(denials.count("more than"), 1)
        self.assertNotIn(f"d{proxy.DENIED_MAX}.example", denials)
        # the pane: at most NOTIFY_MAX messages in the window, however many were refused
        shown = self.read("shown").splitlines()
        self.assertLessEqual(len(shown), proxy.NOTIFY_MAX)
        self.assertEqual({l.split()[5] for l in shown}, {f"d{i}.example:443" for i in range(len(shown))}, shown)
        # the log still names every request (it is bounded by size, not by destinations)
        log = self.read("proxy.log")
        self.assertEqual(log.count("DENY "), n)
        # the after event's reader: DENIED_MAX destinations, the rest counted as (more)
        rd = self.dir
        ev = {}
        bwrap.proxy_refusals(os.path.join(rd, "proxy.log"), ev)
        self.assertEqual(len(ev["denials"]), proxy.DENIED_MAX + 1)
        self.assertEqual(ev["denials"][-1], {"host": "(more)", "count": 44})

    def test_repeats_shown_once(self):
        for _ in range(5):
            connect(os.path.join(self.dir, "proxy.sock"), "same.example:443")
        time.sleep(0.3)
        self.assertEqual(len(self.read("shown").splitlines()), 1)
        self.assertEqual(self.read("denials").count("(not in this run)"), 1)

    def test_long_host_is_malformed(self):
        # no DNS name is longer than 253: a longer one is never looked up, logged or written to the denials
        line = connect(os.path.join(self.dir, "proxy.sock"), "a" * 254 + ":443")
        self.assertTrue(line.startswith(b"HTTP/1.1 400"), line)
        self.assertNotIn("a" * 254, self.read("proxy.log") + self.read("denials"))


class InProcess(unittest.TestCase):
    """The proxy's bounds with small limits: its log's size and the pane's summary."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        saved = {k: getattr(proxy, k) for k in ("LOG", "LOG_MAX", "LOGGED", "FULL", "DENIED", "DENIALS", "CONTEXT",
                                                  "OPT", "RULES", "MORE", "NOTICES")}
        self.addCleanup(lambda: [setattr(proxy, k, v) for k, v in saved.items()])
        self.addCleanup(self.tmp.cleanup)
        proxy.LOG, proxy.LOG_MAX, proxy.LOGGED, proxy.FULL = io.StringIO(), 400, 0, False
        proxy.DENIED, proxy.MORE, proxy.DENIALS, proxy.CONTEXT, proxy.OPT = set(), 0, None, "work", {}
        proxy.RULES = []

    def drive(self, hosts):
        sock = os.path.join(self.tmp.name, "p.sock")

        async def go():
            server = await asyncio.start_unix_server(proxy.handle, sock)
            async with server:
                for h in hosts:
                    r, w = await asyncio.open_unix_connection(sock)
                    w.write(f"CONNECT {h} HTTP/1.1\r\n\r\n".encode())
                    await w.drain()
                    await r.read()
                    w.close()
        asyncio.run(go())

    def test_log_full(self):
        self.drive([f"h{i}.example:443" for i in range(50)])
        log = proxy.LOG.getvalue()
        self.assertLessEqual(len(log.encode()), 400)
        self.assertTrue(log.endswith("LOGFULL\n"), log)
        self.assertEqual(log.count("LOGFULL"), 1)
        self.assertTrue(log.startswith("DENY h0.example:443\n"))
        # the after event's reader says the log was full
        path = os.path.join(self.tmp.name, "proxy.log")
        with open(path, "w") as f:
            f.write(log)
        ev = {}
        bwrap.proxy_refusals(path, ev)
        self.assertEqual(ev["denials"][-1], {"host": "(log full)", "count": 1})
        self.assertEqual(ev["denials"][0], {"host": "h0.example:443", "count": 1})

    def test_notices_summarised(self):
        shown, timers, now = [], [], [0.0]
        n = proxy.Notices(shown.append, most=3, window=10, clock=lambda: now[0], later=lambda d, f: timers.append((d, f)))
        for i in range(8):
            n(f"m{i}")
        self.assertEqual(shown, ["m0", "m1", "m2"])
        self.assertEqual(len(timers), 1)  # one summary armed, however many were dropped
        self.assertEqual(timers[0][0], 10)
        now[0] = 10.0
        timers[0][1]()
        self.assertEqual(shown[3], "pot (work): the run tried 5 more refused destinations · the exit line lists them")
        self.assertEqual(len(shown), 4)
        timers[0][1]()  # a second firing with nothing dropped shows nothing
        self.assertEqual(len(shown), 4)


class Readers(unittest.TestCase):
    """bwrap's after reads a bounded part of proxy.log."""

    def test_read_capped(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "proxy.log")
            line = "DENY x.example:443\n"
            with open(path, "w") as f:
                f.write(line * (bwrap.PROXY_LOG_READ // len(line) + 10))
            ev = {}
            bwrap.proxy_refusals(path, ev)
            self.assertEqual(ev["denials"][0]["host"], "x.example:443")
            self.assertLessEqual(ev["denials"][0]["count"], bwrap.PROXY_LOG_READ // len(line))
            self.assertEqual(ev["denials"][-1], {"host": "(log full)", "count": 1})

    def test_loopback_bounded(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "proxy.log")
            with open(path, "w") as f:
                for i in range(proxy.DENIED_MAX + 3):
                    f.write(f"LOOPBACK l{i}:1 127.0.0.1\n")
            ev = {}
            bwrap.proxy_refusals(path, ev)
            self.assertEqual(len(ev["loopback"]), proxy.DENIED_MAX)
            self.assertEqual(ev["denials"], [{"host": "(more)", "count": 3}])

    def test_exit_lines(self):
        ev = {"denials": [{"host": "(more)", "count": 44}, {"host": "(log full)", "count": 1}]}
        with mock.patch.object(pot.C, "permanent_fix", return_value="FIX"):
            lines = pot.exit_lines(ev, {"context": "work"}, {"oneRun": []}, {})
        self.assertEqual(lines, ["pot (work): the run tried 44 more refused destinations (not listed)",
                                 "pot (work): the proxy's log is full: later requests are not counted"])
        self.assertEqual(pot.net_events(ev), [])


class ProxyErrors(unittest.TestCase):
    """msb network review 2, finding 6: whatever a request does, the proxy's log gets lines, never a traceback (which
    would go past LOG_MAX), and the proxy goes on serving."""
    setUp, tearDown, read = ProxyProcess.setUp, ProxyProcess.tearDown, ProxyProcess.read

    def send(self, raw, close_early=False):
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(5)
        s.connect(os.path.join(self.dir, "proxy.sock"))
        s.sendall(raw)
        if close_early:
            s.close()   # dropped mid-head
            return b""
        s.shutdown(socket.SHUT_WR)
        out = b""
        while c := s.recv(4096):
            out += c
        s.close()
        return out

    def test_no_request_line(self):
        for raw in (b"\r\n\r\n", b"\r\n\r\n\r\n\r\n", b"CONNECT\r\n\r\n", b"\xff\xfe x y z\r\n\r\n"):
            self.assertIn(b"400", self.send(raw), raw)
        for raw in (b"CONNECT a.example:4", b"GET http://a"):
            self.send(raw, close_early=True)
            self.send(raw)
        self.assertEqual(connect(os.path.join(self.dir, "proxy.sock"), "denied.example:443"),
                         b"HTTP/1.1 403 Forbidden (pot: not in this run)\r\n")
        time.sleep(0.2)
        log = self.read("proxy.log")
        self.assertNotIn("Traceback", log)
        self.assertTrue(all(l.split()[0] in ("DENY", "ALLOW", "ERROR") for l in log.splitlines() if l), log)
        self.assertIn("DENY denied.example:443", log)

    def test_the_loops_errors_are_log_lines(self):
        # an error past any request (a callback's) goes to the capped log too
        proxy.LOG, proxy.LOGGED, proxy.FULL = io.StringIO(), 0, False
        try:
            proxy.loop_error(None, {"message": "boom", "exception": RuntimeError("x")})
            self.assertEqual(proxy.LOG.getvalue(), "ERROR RuntimeError\n")
        finally:
            proxy.LOG = sys.stdout


@unittest.skipUnless(hasattr(os, "waitid"), "no os.waitid in this Python (macOS before 3.13): broker.py refuses to start "
                     "(test_broker_fetch.Refused)")
class Broker(unittest.TestCase):
    """The broker's denials: each refusal once, at most DENIED_MAX, then one line."""

    def test_denials_bounded(self):
        with tempfile.TemporaryDirectory() as d:
            p = subprocess.Popen([sys.executable, "-I", BROKER, "--context", "work", "--denials", "denials",
                                  "--git", "git.sock", "--ssh", "/nonexistent", "--binding", "--remote", "ssh://git@forge.example/u/*"],
                                 cwd=d, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            try:
                self.assertEqual(p.stdout.readline(), b"LISTENING\n")
                for i in list(range(proxy.DENIED_MAX + 5)) + [0, 0]:
                    s = socket.socket(socket.AF_UNIX)
                    s.settimeout(5)
                    s.connect(os.path.join(d, "git.sock"))
                    s.sendall(json.dumps({"argv": [f"git@other{i}.example", "git-upload-pack '/x'"],
                                          "protocol": ""}).encode() + b"\n")
                    with s.makefile("rb") as f:
                        self.assertIn(b"not a bound git.fetch remote", f.readline())
                    s.close()
            finally:
                p.terminate()
                p.wait(5)
                p.stdout.close()
            with open(os.path.join(d, "denials")) as f:
                text = f.read()
            self.assertEqual(text.count("not a bound git.fetch remote"), proxy.DENIED_MAX)
            self.assertEqual(text.count("more than"), 1)



class Listening(unittest.TestCase):
    """A helper's socket is at its path only once it listens: bwrap's wait_for, and the container's and pot-msb's
    launchers, wait for the path alone, so a socket bound there and not yet listening refused the run's first connect
    (seen on CI: git.sock, ECONNREFUSED)."""

    def check(self, listening):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "git.sock")
            old = socket.socket(socket.AF_UNIX)
            old.bind(path)  # a stale socket of an earlier helper: replaced
            old.close()
            s = listening(path)
            try:
                c = socket.socket(socket.AF_UNIX)
                c.connect(path)  # no accept yet: the backlog takes it
                c.close()
                self.assertEqual(os.listdir(d), ["git.sock"])
            finally:
                s.close()

    def test_the_broker(self):
        self.check(compose.listening)

    def test_the_proxy(self):
        self.check(proxy.listening)

if __name__ == "__main__":
    unittest.main()
