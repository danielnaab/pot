"""pot's broker (core/broker.py), git.fetch (msb network review 1, findings 1 and 2).

Finding 1: a fetch is allowed by one binding, against the ssh destination and the path the broker will actually run
(the user exact, the path exact but for a trailing "/", and on the case-insensitive forges their own equivalences), and
it runs with that binding's key and only that key. Finding 2: each worker (host ssh, host workmux) runs in its own
process group and dies with the broker; a worker is killed and reaped before its place is freed, on every way out, and
the broker kills and reaps its workers when it is stopped (SIGTERM) or its parent is gone."""
import json
import os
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

# a fake host ssh (or workmux): records its pid and argv (one JSON line in calls), then acts as $FAKE_MODE in its
# folder says: "once" writes "pack" and exits; "stream" reads stdin to its end, then sends 20 chunks, 20 ms apart,
# and exits (a fetch that ssh is still sending after the guest's EOF); "forever" writes a chunk every 20 ms and never
# reads; "sleep" waits without a word
FAKE = """import json, os, sys, time
d = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(d, "calls"), "a") as f:
    f.write(json.dumps({"pid": os.getpid(), "pgid": os.getpgid(0), "argv": sys.argv[1:]}) + "\\n")
mode = open(os.path.join(d, "mode")).read().strip()
out = sys.stdout.buffer
if mode == "once":
    out.write(b"pack"); out.flush()
elif mode == "stream":
    while sys.stdin.buffer.read(65536):
        pass
    for i in range(20):
        out.write(b"chunk%02d" % i); out.flush(); time.sleep(0.02)
elif mode == "forever":
    while True:
        out.write(b"x" * 1024); out.flush(); time.sleep(0.02)
else:
    while True:
        time.sleep(0.05)
"""


def alive(pid):
    """PID runs (a zombie, or no such process, does not)."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


class Fetch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.fake = os.path.join(self.dir, "fake")
        with open(self.fake, "w") as f:
            f.write(f"#!{sys.executable}\n{FAKE}")
        os.chmod(self.fake, 0o700)
        self.mode("once")
        self.socks = []
        self.proc = None

    def tearDown(self):
        for s in self.socks:
            s.close()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(5)
        if self.proc:
            self.proc.stdout.close()
        for c in self.calls():  # a fake the broker left behind (a failed test): only the pids it recorded
            if alive(c["pid"]):
                os.kill(c["pid"], signal.SIGKILL)
        self.tmp.cleanup()

    def mode(self, m):
        with open(os.path.join(self.dir, "mode"), "w") as f:
            f.write(m)

    def start(self, *bindings, extra=()):
        """The broker with BINDINGS, each (patterns, key file or None)."""
        argv = [sys.executable, "-I", BROKER, "--context", "work", "--denials", "denials",
                "--status", "relay.sock", "--workmux", self.fake, "--pane", "%1",
                "--git", "git.sock", "--ssh", self.fake]
        for pats, key in bindings:
            argv.append("--binding")
            for p in pats:
                argv += ["--remote", p]
            if key:
                argv += ["--key-file", key]
        self.proc = subprocess.Popen([*argv, *extra], cwd=self.dir, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.assertEqual(self.proc.stdout.readline(), b"LISTENING\n")

    def connect(self, sock, head):
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(5)
        s.connect(os.path.join(self.dir, sock))
        s.sendall(json.dumps(head).encode() + b"\n")
        self.socks.append(s)
        return s

    def fetch(self, dest, path, port=None):
        argv = (["-p", port] if port else []) + [dest, f"git-upload-pack '{path}'"]
        return self.connect("git.sock", {"argv": argv, "protocol": ""})

    def answer(self, s):
        line = b""
        while not line.endswith(b"\n"):
            c = s.recv(1)
            if not c:
                break
            line += c
        return line.decode()

    def rest(self, s):
        out = b""
        while c := s.recv(65536):
            out += c
        return out

    def calls(self):
        try:
            with open(os.path.join(self.dir, "calls")) as f:
                return [json.loads(x) for x in f.read().splitlines()]
        except OSError:
            return []

    def wait_calls(self, n):
        for _ in range(250):
            if len(self.calls()) >= n:
                return self.calls()
            time.sleep(0.02)
        self.fail(f"{n} workers did not start")

    def denials(self):
        try:
            with open(os.path.join(self.dir, "denials")) as f:
                return f.read()
        except OSError:
            return ""

    def ok(self, dest, path, port=None):
        s = self.fetch(dest, path, port)
        line = self.answer(s)
        if line == "OK\n":
            self.rest(s)
        return line

    # ------------------------------------------------------------ finding 1: what a binding allows

    def test_the_user_is_the_patterns(self):
        self.start((["ssh://alice@host.example/srv/*"], None))
        self.assertEqual(self.ok("alice@host.example", "/srv/x"), "OK\n")
        bob = self.ok("bob@host.example", "/srv/x")
        self.assertTrue(bob.startswith("ERR the run tried git fetch ssh://bob@host.example/srv/x (not a bound"), bob)
        self.assertIn("ssh://bob@host.example/srv/x (not a bound git.fetch remote)", self.denials())
        self.assertTrue(self.ok("host.example", "/srv/x").startswith("ERR "))  # ssh's own default user: not alice
        self.assertEqual(len(self.calls()), 1)

    def test_scp_form_names_the_user_and_the_path_as_sent(self):
        self.start((["alice@host.example:repos/*"], None))
        self.assertEqual(self.ok("alice@host.example", "repos/x"), "OK\n")
        self.assertEqual(self.calls()[-1]["argv"][-2:], ["alice@host.example", "git-upload-pack 'repos/x'"])
        self.assertTrue(self.ok("alice@host.example", "/repos/x").startswith("ERR "))  # not the home's repos
        self.assertTrue(self.ok("bob@host.example", "repos/x").startswith("ERR "))

    def test_a_pattern_without_a_user_allows_none(self):
        self.start((["ssh://host.example/srv/*"], None))
        self.assertEqual(self.ok("host.example", "/srv/x"), "OK\n")
        self.assertTrue(self.ok("git@host.example", "/srv/x").startswith("ERR "))
        self.assertTrue(self.ok("root@host.example", "/srv/x").startswith("ERR "))

    def test_the_path_is_exact_off_the_forges(self):
        self.start((["ssh://git@host.example/srv/x"], None))
        self.assertEqual(self.ok("git@host.example", "/srv/x"), "OK\n")
        self.assertEqual(self.ok("git@host.example", "/srv/x/"), "OK\n")  # the same folder
        for path in ("/srv/X", "/srv/x.git", "srv/x", "/srv//x", "/srv/x/../y"):
            self.assertTrue(self.ok("git@host.example", path).startswith("ERR "), path)
        self.assertEqual(self.ok("GIT@host.example", "/srv/x")[:4], "ERR ")
        self.assertEqual(self.ok("git@HOST.example", "/srv/x"), "OK\n")  # a host name is case-insensitive
        self.assertEqual(len(self.calls()), 3)
        self.assertEqual(self.calls()[0]["argv"][-1], "git-upload-pack '/srv/x'")

    def test_a_glob_does_not_climb_out(self):
        self.start((["ssh://git@host.example/srv/*"], None))
        self.assertTrue(self.ok("git@host.example", "/srv/../etc/x").startswith("ERR "))
        self.assertTrue(self.ok("git@host.example", "/srv/a/./../../b").startswith("ERR "))

    def test_the_forges_equivalences(self):
        # on github.com one account (the key's) reaches O/R, o/r, o/r.git and /o/r alike
        self.start((["ssh://git@github.com/o/r"], None))
        for path in ("o/r", "O/R.git", "/o/r.git", "o/r/"):
            self.assertEqual(self.ok("git@github.com", path), "OK\n", path)
        self.assertEqual([c["argv"][-1] for c in self.calls()][:2], ["git-upload-pack 'o/r'", "git-upload-pack 'O/R.git'"])
        self.assertTrue(self.ok("git@github.com", "o/r2").startswith("ERR "))
        self.assertTrue(self.ok("other@github.com", "o/r").startswith("ERR "))

    def test_the_port(self):
        self.start((["ssh://forgejo@platform-vm:2222/*"], None))
        self.assertEqual(self.ok("forgejo@platform-vm", "/daniel/graft.git", port="2222"), "OK\n")
        self.assertEqual(self.calls()[-1]["argv"][-4:-2], ["-p", "2222"])
        self.assertTrue(self.ok("forgejo@platform-vm", "/daniel/graft.git").startswith("ERR "))
        self.assertTrue(self.ok("forgejo@platform-vm", "/daniel/graft.git", port="22").startswith("ERR "))

    def test_each_binding_its_own_key(self):
        self.start((["ssh://git@a.example/*"], "/keys/a"), (["ssh://git@b.example/*"], "/keys/b"),
                   (["ssh://git@c.example/*"], None))
        self.assertEqual(self.ok("git@a.example", "/x"), "OK\n")
        self.assertEqual(self.ok("git@b.example", "/x"), "OK\n")
        self.assertEqual(self.ok("git@c.example", "/x"), "OK\n")
        a, b, c = (x["argv"] for x in self.calls())
        self.assertEqual(a[a.index("-i") + 1], "/keys/a")
        self.assertEqual(b[b.index("-i") + 1], "/keys/b")
        self.assertNotIn("-i", c)  # the ssh agent's binding: no key file
        self.assertNotIn("/keys/b", a)
        self.assertNotIn("/keys/a", b)

    def test_two_bindings_that_disagree_on_the_key_refuse(self):
        self.start((["ssh://git@a.example/*"], "/keys/a"), (["ssh://git@a.example/team/*"], "/keys/team"),
                   (["ssh://git@a.example/team/*"], "/keys/a"))
        self.assertEqual(self.ok("git@a.example", "/x"), "OK\n")  # one binding: its key
        line = self.ok("git@a.example", "/team/x")
        self.assertTrue(line.startswith("ERR ") and "bindings with different keys" in line, line)
        self.assertIn("different keys", self.denials())
        self.assertEqual(len(self.calls()), 1)

    def test_two_bindings_that_agree_on_the_key_run(self):
        self.start((["ssh://git@a.example/*"], "/keys/a"), (["ssh://git@a.example/team/*"], "/keys/a"))
        self.assertEqual(self.ok("git@a.example", "/team/x"), "OK\n")
        argv = self.calls()[0]["argv"]
        self.assertEqual(argv.count("-i"), 1)
        self.assertEqual(argv[argv.index("-i") + 1], "/keys/a")

    def test_a_remote_outside_a_binding_is_a_usage_error(self):
        # the flat list of earlier launchers, one binding's key for another's remotes, is refused at start
        argv = [sys.executable, "-I", BROKER, "--context", "work", "--denials", "denials", "--git", "git.sock",
                "--ssh", self.fake, "--remote", "ssh://git@a.example/*", "--key-file", "/keys/a"]
        p = subprocess.run(argv, cwd=self.dir, capture_output=True, timeout=10)
        self.assertEqual(p.returncode, 2)
        self.assertIn(b"--remote and --key-file follow --binding", p.stderr)
        argv[-4:-4] = ["--binding"]
        argv += ["--key-file", "/keys/b"]
        p = subprocess.run(argv, cwd=self.dir, capture_output=True, timeout=10)
        self.assertEqual(p.returncode, 2)
        self.assertIn(b"one --key-file per binding", p.stderr)

    # ------------------------------------------------------------ finding 2: workers end with their request

    def test_a_fetch_still_sending_after_the_guests_eof_is_whole(self):
        self.mode("stream")
        self.start((["ssh://git@a.example/*"], None), extra=("--max-fetches", "1"))
        s = self.fetch("git@a.example", "/x")
        self.assertEqual(self.answer(s), "OK\n")
        s.shutdown(socket.SHUT_WR)  # the shim's EOF (git is done sending), ssh still sending
        self.assertEqual(self.rest(s), b"".join(b"chunk%02d" % i for i in range(20)))

    def test_a_guest_gone_mid_fetch_kills_ssh_before_its_place_is_free(self):
        self.mode("forever")
        self.start((["ssh://git@a.example/*"], None), extra=("--max-fetches", "1"))
        a = self.fetch("git@a.example", "/x")
        self.assertEqual(self.answer(a), "OK\n")
        first = self.wait_calls(1)[0]
        self.assertEqual(first["pgid"], first["pid"])  # its own process group
        a.recv(1024)
        a.close()  # the guest is gone, ssh still sending
        for _ in range(200):
            b = self.fetch("git@a.example", "/y")
            line = self.answer(b)
            if line == "OK\n":
                break
            self.assertTrue(alive(first["pid"]) or line.startswith("ERR busy"), line)
            time.sleep(0.02)
        self.assertEqual(line, "OK\n")
        self.assertFalse(alive(first["pid"]))  # the place came free only once the first ssh was gone

    def test_a_guest_gone_in_the_handshake_kills_ssh(self):
        self.mode("sleep")
        self.start((["ssh://git@a.example/*"], None), extra=("--max-fetches", "1"))
        a = self.fetch("git@a.example", "/x")
        first = self.wait_calls(1)[0]
        a.close()  # before reading OK: ssh sends nothing, and the guest is gone
        # the broker sees the guest's EOF and, with no ssh output to write, the guest's socket closed: it stops ssh
        for _ in range(250):
            if not alive(first["pid"]):
                break
            time.sleep(0.02)
        self.assertFalse(alive(first["pid"]))

    def test_a_status_worker_is_reaped_before_its_place_is_free(self):
        self.mode("sleep")
        self.start((["ssh://git@a.example/*"], None), extra=("--max-status", "1"))
        a = self.connect("relay.sock", ["set-window-status", "working"])
        first = self.wait_calls(1)[0]
        self.assertEqual(first["pgid"], first["pid"])
        a.close()  # the shim is gone while workmux runs
        for _ in range(200):
            b = self.connect("relay.sock", ["set-window-status", "done"])
            time.sleep(0.05)
            if len(self.calls()) >= 2:
                break
        self.assertFalse(alive(first["pid"]))

    def test_sigterm_kills_and_reaps_every_worker(self):
        self.mode("sleep")
        self.start((["ssh://git@a.example/*"], None))
        f = self.fetch("git@a.example", "/x")
        self.assertEqual(self.answer(f), "OK\n")
        self.connect("relay.sock", ["set-window-status", "working"])
        pids = [c["pid"] for c in self.wait_calls(2)]
        self.proc.send_signal(signal.SIGTERM)
        self.proc.wait(5)
        self.assertEqual([p for p in pids if alive(p)], [])

    def test_sigkill_takes_the_workers_with_it(self):
        self.mode("sleep")
        self.start((["ssh://git@a.example/*"], None))
        f = self.fetch("git@a.example", "/x")
        self.assertEqual(self.answer(f), "OK\n")
        pid = self.wait_calls(1)[0]["pid"]
        self.proc.kill()
        self.proc.wait(5)
        for _ in range(250):  # PR_SET_PDEATHSIG: SIGKILL when the broker is gone
            if not alive(pid):
                break
            time.sleep(0.02)
        self.assertFalse(alive(pid))

    def test_a_gone_parent_kills_the_workers(self):
        # the broker's parent (pot's backend) is gone: orphaned() ends it, and it stops its workers first
        self.mode("sleep")
        mid = subprocess.Popen([sys.executable, "-I", "-c", (
            "import subprocess, sys; p = subprocess.Popen(sys.argv[1:], stdout=subprocess.PIPE, "
            "stderr=subprocess.DEVNULL); print(p.pid, flush=True); "
            "assert p.stdout.readline() == b'LISTENING\\n'; print('up', flush=True); sys.stdin.read()"),
            sys.executable, "-I", BROKER, "--context", "work", "--denials", "denials", "--git", "git.sock",
            "--ssh", self.fake, "--binding", "--remote", "ssh://git@a.example/*"],
            cwd=self.dir, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        broker = int(mid.stdout.readline())
        self.assertEqual(mid.stdout.readline(), b"up\n")
        f = self.fetch("git@a.example", "/x")
        self.assertEqual(self.answer(f), "OK\n")
        pid = self.wait_calls(1)[0]["pid"]
        mid.stdin.close()
        mid.wait(5)
        mid.stdout.close()
        for _ in range(250):
            if not alive(pid) and not alive(broker):
                break
            time.sleep(0.02)
        self.assertFalse(alive(pid))
        self.assertFalse(alive(broker))


class BwrapLauncher(Fetch):
    """bwrap.py's start_bindings starts the broker with one group per git.fetch binding: each binding's key is its
    own (the container and pot-msb's launcher, helpers.rs broker_argv, is tested in Rust)."""

    def test_each_binding_its_own_key(self):
        sys.path.insert(0, os.path.dirname(BROKER))
        import bwrap
        policy = {"context": "work", "bindings": [
            {"capability": "git.fetch", "remotes": ["ssh://git@a.example/*"], "key": {"file": "/keys/a"}},
            {"capability": "git.fetch", "remotes": ["ssh://git@b.example/*", "git@c.example:x/*"], "key": {"agent": True}}]}
        cfg = {"python": sys.executable, "broker": BROKER}
        procs = bwrap.start_bindings(cfg, self.dir, policy, {"hostTools": {"ssh": self.fake}})
        try:
            for dest, path in (("git@a.example", "/r"), ("git@b.example", "/r"), ("git@c.example", "x/r")):
                self.assertEqual(self.ok(dest, path), "OK\n", dest)
            self.assertTrue(self.ok("git@c.example", "/x/r").startswith("ERR "))
        finally:
            for p in procs:
                p.terminate()
                p.wait(5)
        a, b, c = (x["argv"] for x in self.calls())
        self.assertEqual(a[a.index("-i") + 1], "/keys/a")
        self.assertNotIn("-i", b)
        self.assertNotIn("-i", c)


if __name__ == "__main__":
    unittest.main()
