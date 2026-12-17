"""pot's broker (core/broker.py), git.fetch (msb network review 1, findings 1 and 2; review 2, findings 1, 4, 6-8).

Finding 1: a fetch is allowed by one binding, against what host ssh will reach, the user, host name and port that
`ssh -G` resolves through the caller's ssh config (review 2), and the path the broker will run (the user exact, the path
exact but for a trailing "/", and on the case-insensitive forges their own equivalences), and it runs with that
binding's key and only that key, from a config of the request's own (no other identity, no connection sharing).
Finding 2: each worker (host ssh, host workmux) runs in its own process group and dies with the broker; a worker's
group is killed and the worker reaped before its place is freed, on every way out, even after the worker exited (review
2, finding 4), and the broker kills and reaps its workers when it is stopped (SIGTERM) or its parent is gone.

The fake host ssh answers `-G` with the real ssh (the dev shell's or pot-unit's openssh), reading the test's own HOME,
and records, for a fetch, its argv and the fields of its -F config that the tests assert (never a key's contents: the
key files here are made-up paths)."""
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
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
BROKER = next(p for p in (os.path.join(HERE, "broker.py"), os.path.join(HERE, "..", "core", "broker.py"))
              if os.path.exists(p))
REAL_SSH = shutil.which("ssh")
WAITID = hasattr(os, "waitid")

# a fake host ssh (or workmux): `-G` is the real ssh's (its path in real-ssh beside it; its argv in g-calls); otherwise
# it records its pid, its argv, its -F config and whether it has KRB5CCNAME (one JSON line in calls), then acts as $FAKE_MODE in its folder says:
# "once" writes "pack" and exits; "stream" reads stdin to its end, then sends 20 chunks, 20 ms apart, and exits (a
# fetch that ssh is still sending after the guest's EOF); "forever" writes a chunk every 20 ms and never reads;
# "sleep" waits without a word; "grandchild" starts a child in its group (an ssh ProxyCommand), records its pid in
# grandchild, writes "pack" and exits; "close" writes "pack", closes its output and waits without end
FAKE = """import json, os, subprocess, sys, time
d = os.path.dirname(os.path.abspath(__file__))
argv = sys.argv[1:]
if "-G" in argv:
    with open(os.path.join(d, "g-calls"), "a") as f:
        f.write(json.dumps(argv) + "\\n")
    real = open(os.path.join(d, "real-ssh")).read().strip()
    os.execv(real, [real] + argv)
conf = {}
if "-F" in argv:
    with open(argv[argv.index("-F") + 1]) as f:
        for line in f:
            k, _, v = line.strip().partition(" ")
            conf.setdefault(k, []).append(v)
with open(os.path.join(d, "calls"), "a") as f:
    f.write(json.dumps({"pid": os.getpid(), "pgid": os.getpgid(0), "argv": argv, "conf": conf,
                        "krb5": os.environ.get("KRB5CCNAME")}) + "\\n")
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
elif mode == "grandchild":
    c = subprocess.Popen([sys.executable, "-c", "import time\\nwhile True: time.sleep(0.05)"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with open(os.path.join(d, "grandchild"), "w") as f:
        f.write(str(c.pid))
    out.write(b"pack"); out.flush()
elif mode == "close":
    out.write(b"pack"); out.flush()
    os.close(1)
    while True:
        time.sleep(0.05)
else:
    while True:
        time.sleep(0.05)
"""


def alive(pid):
    """PID runs (a zombie, or no such process, does not): /proc on Linux, ps elsewhere (macOS has no /proc)."""
    if sys.platform.startswith("linux"):
        try:
            with open(f"/proc/{pid}/stat") as f:
                return f.read().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False
    r = subprocess.run([shutil.which("ps") or "/bin/ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return r.returncode == 0 and r.stdout.strip() != "" and not r.stdout.strip().startswith("Z")


@unittest.skipUnless(REAL_SSH, "no ssh on PATH: the broker asks ssh -G")
@unittest.skipUnless(WAITID, "no os.waitid in this Python (macOS before 3.13): broker.py refuses to start (Refused)")
class Fetch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.fake = os.path.join(self.dir, "fake")
        with open(self.fake, "w") as f:
            f.write(f"#!{sys.executable}\n{FAKE}")
        os.chmod(self.fake, 0o700)
        with open(os.path.join(self.dir, "real-ssh"), "w") as f:
            f.write(REAL_SSH)
        self.home = os.path.join(self.dir, "home")  # the broker's HOME: its .ssh/config is the caller's
        os.makedirs(os.path.join(self.home, ".ssh"))
        self.mode("once")
        self.socks = []
        self.proc = None

    def ssh_config(self, text):
        """The caller's ~/.ssh/config (the broker's HOME's)."""
        p = os.path.join(self.home, ".ssh", "config")
        with open(p, "w") as f:
            f.write(text)
        os.chmod(p, 0o600)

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
        g = self.grandchild()
        if g and alive(g):
            os.kill(g, signal.SIGKILL)
        self.tmp.cleanup()

    def mode(self, m):
        with open(os.path.join(self.dir, "mode"), "w") as f:
            f.write(m)

    def start(self, *bindings, extra=(), env=None, preexec=None):
        """The broker with BINDINGS, each (patterns, key file or None), ENV over its environment, PREEXEC run before it
        starts (in the child)."""
        argv = [sys.executable, "-I", BROKER, "--context", "work", "--denials", "denials",
                "--status", "relay.sock", "--workmux", self.fake, "--pane", "%1",
                "--git", "git.sock", "--ssh", self.fake]
        for pats, key in bindings:
            argv.append("--binding")
            for p in pats:
                argv += ["--remote", p]
            if key:
                argv += ["--key-file", key]
        self.log = open(os.path.join(self.dir, "bindings.log"), "w")
        self.proc = subprocess.Popen([*argv, *extra], cwd=self.dir, stdout=subprocess.PIPE, stderr=self.log,
                                     env={**os.environ, "HOME": self.home, **(env or {})}, preexec_fn=preexec)
        self.log.close()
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

    def grandchild(self):
        try:
            with open(os.path.join(self.dir, "grandchild")) as f:
                return int(f.read())
        except (OSError, ValueError):
            return None

    def g_calls(self):
        try:
            with open(os.path.join(self.dir, "g-calls")) as f:
                return [json.loads(x) for x in f.read().splitlines()]
        except OSError:
            return []

    def bindings_log(self):
        with open(os.path.join(self.dir, "bindings.log")) as f:
            return f.read()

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
        self.assertEqual(self.calls()[-1]["argv"][-2:], ["host.example", "git-upload-pack 'repos/x'"])
        self.assertEqual(self.calls()[-1]["conf"]["user"], ["alice"])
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
        self.assertEqual(self.calls()[-1]["conf"]["port"], ["2222"])
        self.assertTrue(self.ok("forgejo@platform-vm", "/daniel/graft.git").startswith("ERR "))
        self.assertTrue(self.ok("forgejo@platform-vm", "/daniel/graft.git", port="22").startswith("ERR "))

    def test_each_binding_its_own_key(self):
        self.start((["ssh://git@a.example/*"], "/keys/a"), (["ssh://git@b.example/*"], "/keys/b"),
                   (["ssh://git@c.example/*"], None))
        self.assertEqual(self.ok("git@a.example", "/x"), "OK\n")
        self.assertEqual(self.ok("git@b.example", "/x"), "OK\n")
        self.assertEqual(self.ok("git@c.example", "/x"), "OK\n")
        a, b, c = (x["conf"] for x in self.calls())
        self.assertEqual((a["identityfile"], a["identitiesonly"]), (["/keys/a"], ["yes"]))
        self.assertEqual((b["identityfile"], b["identitiesonly"]), (["/keys/b"], ["yes"]))
        # the ssh agent's binding: the identities ssh would use (here its defaults), none of a key file's
        self.assertFalse({"/keys/a", "/keys/b"} & set(c["identityfile"]))
        self.assertEqual(c["identitiesonly"], ["no"])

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
        self.assertEqual(self.calls()[0]["conf"]["identityfile"], ["/keys/a"])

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

    # ------------------------------------------------------------ review 2, finding 1: what ssh would reach

    def test_the_callers_identityfile_never_reaches_ssh(self):
        self.ssh_config("Host a.example\n  IdentityFile /keys/other\n  CertificateFile /keys/other-cert.pub\n"
                        "  IdentitiesOnly no\n")
        self.start((["ssh://git@a.example/*"], "/keys/a"))
        self.assertEqual(self.ok("git@a.example", "/x"), "OK\n")
        call = self.calls()[0]
        self.assertEqual(call["argv"][:2], ["-F", call["argv"][1]])
        conf = call["conf"]
        self.assertEqual(conf["identityfile"], ["/keys/a"])     # the binding's key, alone
        self.assertEqual(conf["identitiesonly"], ["yes"])
        self.assertNotIn("certificatefile", conf)
        for _ in range(100):                                     # the request's config, removed with it
            if not os.path.exists(call["argv"][1]):
                break
            time.sleep(0.02)
        self.assertFalse(os.path.exists(call["argv"][1]))

    def test_the_agents_binding_keeps_the_callers_identities(self):
        self.ssh_config("Host a.example\n  IdentityFile /keys/work.pub\n  IdentitiesOnly yes\n")
        self.start((["ssh://git@a.example/*"], None))
        self.assertEqual(self.ok("git@a.example", "/x"), "OK\n")
        conf = self.calls()[0]["conf"]
        self.assertEqual((conf["identityfile"], conf["identitiesonly"]), (["/keys/work.pub"], ["yes"]))

    def test_connection_sharing_is_off(self):
        self.ssh_config("Host *\n  ControlMaster auto\n  ControlPath ~/.ssh/cm-%r@%h:%p\n  ControlPersist 10m\n"
                        "  LocalForward 8080 localhost:80\n  BatchMode no\n")
        self.start((["ssh://git@a.example/*"], "/keys/a"))
        self.assertEqual(self.ok("git@a.example", "/x"), "OK\n")
        conf = self.calls()[0]["conf"]
        self.assertEqual((conf["controlmaster"], conf["controlpath"], conf["controlpersist"]), (["no"], ["none"], ["no"]))
        self.assertEqual(conf["batchmode"], ["yes"])
        self.assertNotIn("localforward", conf)

    def test_the_configs_port_is_the_one_matched(self):
        # ssh would connect to the config's port: a binding for port 22 does not allow it
        self.ssh_config("Host p.example\n  Port 2222\n")
        self.start((["ssh://git@p.example:22/*"], None))
        line = self.ok("git@p.example", "/x")
        self.assertTrue(line.startswith("ERR the run tried git fetch ssh://git@p.example/x (not a bound"), line)
        self.assertEqual(self.calls(), [])

    def test_a_remote_without_a_port_allows_the_configs(self):
        self.ssh_config("Host p.example\n  Port 2222\n")
        self.start((["ssh://git@p.example/*"], None))
        self.assertEqual(self.ok("git@p.example", "/x"), "OK\n")
        self.assertEqual(self.calls()[0]["conf"]["port"], ["2222"])
        self.assertTrue(self.ok("git@p.example", "/x", port="22").startswith("ERR "))  # not what the remote allows

    def test_an_alias_that_leads_elsewhere(self):
        self.ssh_config("Host x.example\n  HostName internal.corp\nHost gh\n  HostName github.com\n")
        self.start((["ssh://git@*.example/*", "ssh://git@github.com/*", "ssh://git@internal.corp/*"], None))
        self.assertTrue(self.ok("git@x.example", "/r").startswith("ERR "))   # a glob covers the alias, not where it leads
        self.assertTrue(self.ok("git@gh", "o/r").startswith("ERR "))         # github.com's pattern, not an alias for it
        self.assertEqual(self.ok("git@y.example", "/r"), "OK\n")
        self.assertEqual(len(self.calls()), 1)

    def test_an_alias_named_exactly_reaches_what_it_leads_to(self):
        self.ssh_config("Host gh-work\n  HostName github.com\n  User git\n  IdentityFile /keys/personal\n")
        self.start((["gh-work:o/*"], "/keys/work"))
        self.assertEqual(self.ok("gh-work", "o/r"), "OK\n")
        conf = self.calls()[0]["conf"]
        self.assertEqual((conf["hostname"], conf["user"], conf["identityfile"]), (["github.com"], ["git"], ["/keys/work"]))

    def test_a_proxyjump_reads_the_callers_config(self):
        self.ssh_config("Host j.example\n  ProxyJump hop@jump.example:2022\n")
        self.start((["ssh://git@j.example/*"], "/keys/a"))
        self.assertEqual(self.ok("git@j.example", "/x"), "OK\n")
        conf = self.calls()[0]["conf"]
        self.assertNotIn("proxyjump", conf)
        cmd = conf["proxycommand"][0]
        self.assertTrue(cmd.endswith("-l hop -p 2022 -W '[%h]:%p' jump.example"), cmd)
        # review 4, finding 4: the jump host's ssh reads a config of the jump's own, your config after its pins, read
        # back for the hop before ssh runs and removed with the fetch
        jump = cmd.split(" -F ", 1)[1].split()[0]
        self.assertEqual(jump, self.calls()[0]["argv"][1] + ".jump")
        self.assertIn(["-F", jump, "-G", "-p", "2022", "--", "hop@jump.example"],
                      [a[:7] for a in self.g_calls()])
        # the broker removes them once ssh is stopped, after the run has seen its output end: wait for that
        end = time.monotonic() + 10
        while (os.path.exists(jump) or any(f.startswith("ssh-config.") for f in os.listdir(self.dir))) \
                and time.monotonic() < end:
            time.sleep(0.02)
        self.assertFalse(os.path.exists(jump))
        self.assertEqual([f for f in os.listdir(self.dir) if f.startswith("ssh-config.")], [])

    def test_a_config_ssh_cant_read_refuses(self):
        self.ssh_config("Host a.example\n  NoSuchOption yes\n")
        self.start((["ssh://git@a.example/*"], None))
        line = self.ok("git@a.example", "/x")
        self.assertTrue(line.startswith("ERR host ssh could not read your ssh config for git@a.example"), line)
        self.assertEqual(self.calls(), [])

    # ------------------------------------------------------------ review 3, finding 1: the key file, only

    def test_a_key_files_fetch_offers_the_key_and_nothing_else(self):
        # Kerberos, a password, keyboard-interactive or the host's key never stand in for the binding's key file
        self.ssh_config("Host a.example\n  PreferredAuthentications gssapi-with-mic,hostbased,password\n"
                        "  PasswordAuthentication yes\n  KbdInteractiveAuthentication yes\n"
                        "  HostbasedAuthentication yes\n  PubkeyAuthentication no\n  AddKeysToAgent yes\n")
        self.start((["ssh://git@a.example/*"], "/keys/a"), env={"KRB5CCNAME": "FILE:/nonexistent/krb5cc-marker"})
        self.assertEqual(self.ok("git@a.example", "/x"), "OK\n")
        call = self.calls()[0]
        conf = call["conf"]
        self.assertEqual(conf["preferredauthentications"], ["publickey"])
        self.assertEqual(conf["pubkeyauthentication"], ["yes"])
        for k in ("gssapiauthentication", "gssapidelegatecredentials", "passwordauthentication",
                  "kbdinteractiveauthentication", "hostbasedauthentication", "addkeystoagent"):
            self.assertEqual(conf[k], ["no"], k)
        self.assertEqual((conf["identityfile"], conf["identitiesonly"]), (["/keys/a"], ["yes"]))
        self.assertIsNone(call["krb5"])     # nor its credential cache

    def test_the_agents_fetch_delegates_nothing(self):
        # key.agent: the host's ssh identity, Kerberos included as your config allows it, but nothing delegated
        self.ssh_config("Host a.example\n  ForwardAgent yes\n  HostbasedAuthentication yes\n")
        self.start((["ssh://git@a.example/*"], None), env={"KRB5CCNAME": "FILE:/nonexistent/krb5cc-marker"})
        self.assertEqual(self.ok("git@a.example", "/x"), "OK\n")
        call = self.calls()[0]
        conf = call["conf"]
        for k in ("gssapidelegatecredentials", "forwardagent", "hostbasedauthentication", "addkeystoagent"):
            self.assertEqual(conf[k], ["no"], k)
        self.assertNotIn("preferredauthentications", conf)
        self.assertEqual(call["krb5"], "FILE:/nonexistent/krb5cc-marker")

    # ------------------------------------------------------------ review 3, finding 6: what -G can't quote

    def test_a_known_hosts_path_with_a_space_is_refused(self):
        self.ssh_config('Host a.example\n  UserKnownHostsFile "~/my hosts" ~/.ssh/known_hosts\n')
        self.start((["ssh://git@a.example/*"], None))
        line = self.ok("git@a.example", "/x")
        self.assertTrue(line.startswith("ERR the run tried git fetch ssh://git@a.example/x: your ssh config's "
                                        "userknownhostsfile can't be carried"), line)
        self.assertEqual(self.calls(), [])
        self.assertIn("userknownhostsfile can't be carried", self.denials())

    # ------------------------------------------------------------ review 3, the Match exec note

    def test_ssh_g_is_given_the_fetchs_command(self):
        self.start((["ssh://git@a.example/*"], None))
        self.assertEqual(self.ok("git@a.example", "/x"), "OK\n")
        with open(os.path.join(self.dir, "g-calls")) as f:
            gs = [json.loads(x) for x in f.read().splitlines()]
        self.assertTrue(gs)
        for g in gs:
            self.assertEqual(g[-1], "git-upload-pack '/x'", g)

    # ------------------------------------------------------------ review 3, finding 5: SIGCHLD ignored

    def test_an_inherited_ignored_sigchld_loses_no_worker(self):
        def ignore():
            signal.signal(signal.SIGCHLD, signal.SIG_IGN)
        self.start((["ssh://git@a.example/*"], None), extra=("--max-fetches", "1"), preexec=ignore)
        for _ in range(2):                  # the first's place is free again
            s = self.fetch("git@a.example", "/x")
            self.assertEqual(self.answer(s), "OK\n")
            self.assertEqual(self.rest(s), b"pack")
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.proc.wait(5), 0)
        self.assertEqual([c["pid"] for c in self.calls() if alive(c["pid"])], [])
        self.assertNotIn("error", self.bindings_log())

    # ------------------------------------------------------------ review 2, finding 7: the forms kept

    def test_any_remote(self):
        # the policy's remote for a git.fetch request that names none: any remote, with the binding's key
        self.start((["*"], "/keys/a"))
        self.assertEqual(self.ok("git@a.example", "/x"), "OK\n")
        self.assertEqual(self.ok("other@b.example", "r", port="2200"), "OK\n")
        self.assertTrue(self.ok("git@a.example", "/x/../y").startswith("ERR "))   # never climbs out
        self.assertEqual([c["conf"]["identityfile"] for c in self.calls()], [["/keys/a"], ["/keys/a"]])

    def test_a_userless_scp_remote(self):
        # host:path, the user ssh resolves for the host (the config's)
        self.ssh_config("Host h.example\n  User forgejo\n")
        self.start((["h.example:repos/*"], None))
        self.assertEqual(self.ok("h.example", "repos/x"), "OK\n")
        self.assertEqual(self.ok("forgejo@h.example", "repos/x"), "OK\n")   # the same user
        self.assertTrue(self.ok("git@h.example", "repos/x").startswith("ERR "))
        self.assertTrue(self.ok("h.example", "/repos/x").startswith("ERR "))  # not the home's repos
        self.assertEqual(self.calls()[0]["conf"]["user"], ["forgejo"])

    # ------------------------------------------------------------ review 2, finding 4 and the post-EOF wait

    def test_the_group_is_killed_after_ssh_exits(self):
        # an ssh ProxyCommand: a child in ssh's group that outlives ssh
        self.mode("grandchild")
        self.start((["ssh://git@a.example/*"], None))
        s = self.fetch("git@a.example", "/x")
        self.assertEqual(self.answer(s), "OK\n")
        self.assertEqual(self.rest(s), b"pack")
        g = self.grandchild()
        self.assertIsNotNone(g)
        for _ in range(250):
            if not alive(g):
                break
            time.sleep(0.02)
        self.assertFalse(alive(g))

    def test_ssh_alive_after_its_output_ended_is_stopped(self):
        self.mode("close")
        self.start((["ssh://git@a.example/*"], None), extra=("--max-fetches", "1"))
        s = self.fetch("git@a.example", "/x")
        self.assertEqual(self.answer(s), "OK\n")
        self.assertEqual(self.rest(s), b"pack")
        pid = self.wait_calls(1)[0]["pid"]
        for _ in range(300):  # POST_EOF (3 s), then its group is killed
            if not alive(pid):
                break
            time.sleep(0.02)
        self.assertFalse(alive(pid))
        self.assertIn("after its output ended; stopped", self.bindings_log())
        self.mode("once")
        self.assertEqual(self.ok("git@a.example", "/y"), "OK\n")  # its place is free

    # ------------------------------------------------------------ review 2, finding 6: errors at the boundary

    def test_malformed_requests_are_one_log_line(self):
        self.start((["ssh://git@a.example/*"], None))
        for sock, raw in (("relay.sock", b"{}\n"), ("relay.sock", b"\"x\"\n"), ("relay.sock", b"[{}]\n"),
                          ("relay.sock", b"\xff\xfe\n"), ("git.sock", b"{\"argv\": 5}\n"), ("git.sock", b"[]\n"),
                          ("git.sock", b"{\"argv\": [\"-p\"]}\n"), ("git.sock", b"{\"argv\": [\"git@a.example\""),
                          ("relay.sock", b"[\"set-window")):
            c = socket.socket(socket.AF_UNIX)
            c.settimeout(5)
            c.connect(os.path.join(self.dir, sock))
            c.sendall(raw)
            c.shutdown(socket.SHUT_WR)  # dropped mid-head, or after its line
            self.rest(c)
            c.close()
        self.assertEqual(self.ok("git@a.example", "/x"), "OK\n")  # still serving
        log = self.bindings_log()
        self.assertNotIn("Traceback", log)
        self.assertTrue(all(len(l) <= 500 for l in log.splitlines()), log)

    # ------------------------------------------------------------ review 2, finding 8: pot why decides alike

    def test_pot_why_answers_as_the_broker(self):
        sys.path.insert(0, os.path.dirname(BROKER))
        import pot
        self.ssh_config("Host p.example\n  Port 2222\nHost x.example\n  HostName internal.corp\n")
        bindings = [(["ssh://git@a.example/*"], "/keys/a"), (["ssh://git@a.example/team/*"], "/keys/team"),
                    (["*.example:r/*", "ssh://git@p.example:22/*"], None), (["ssh://git@a.example/team/x"], "/keys/a")]
        self.start(*bindings)
        policy = {"context": "work", "items": [], "bindings": [
            {"capability": "git.fetch", "remotes": pats, "key": {"file": key} if key else {"agent": True}}
            for pats, key in bindings]}
        for url, dest, path in (("ssh://git@a.example/x", "git@a.example", "/x"),
                                ("ssh://git@a.example/team/x", "git@a.example", "/team/x"),
                                ("ssh://git@a.example/team/y", "git@a.example", "/team/y"),
                                ("ssh://git@p.example/x", "git@p.example", "/x"),
                                ("y.example:r/z", "y.example", "r/z"),
                                ("x.example:r/z", "x.example", "r/z"),
                                ("git@b.example:r/z", "git@b.example", "r/z")):
            ans = self.ok(dest, path)
            with mock.patch.dict(os.environ, {"PATH": os.path.dirname(REAL_SSH)}):
                r = pot.reach_of(policy, url, self.home)
            self.assertEqual(r[0], "git.fetch")
            self.assertEqual(r[2], ans == "OK\n", (url, ans, r))
            if "different keys" in ans:
                self.assertIn("different keys", pot.answer_why(policy, url, self.home, {}))

    def test_pot_why_says_when_it_cant_tell(self):
        # review 3, finding 8: ssh -G failing is said, never taken as ssh's defaults (which may be "reached")
        sys.path.insert(0, os.path.dirname(BROKER))
        import pot
        policy = {"context": "work", "items": [], "bindings": [
            {"capability": "git.fetch", "remotes": ["ssh://git@a.example/*"], "key": {"agent": True}}]}
        with mock.patch.dict(os.environ, {"PATH": os.path.dirname(REAL_SSH)}):
            self.ssh_config("Host a.example\n  NoSuchOption yes\n")
            self.assertEqual(pot.reach_of(policy, "ssh://git@a.example/x", self.home)[2], False)
            text = pot.answer_why(policy, "ssh://git@a.example/x", self.home, {})
            self.assertIn("can't tell", text)
            self.assertIn("ssh -G exited 255", text)
            self.assertNotIn("is a bound git.fetch remote", text)
            # a config the broker can't carry is refused there, and said here
            self.ssh_config('Host a.example\n  UserKnownHostsFile "~/my hosts"\n')
            self.assertEqual(pot.reach_of(policy, "ssh://git@a.example/x", self.home)[2], False)
            self.assertIn("userknownhostsfile can't be carried", pot.answer_why(policy, "ssh://git@a.example/x", self.home, {}))
        with mock.patch.dict(os.environ, {"PATH": "/nonexistent"}):
            self.assertIn("can't tell", pot.answer_why(policy, "ssh://git@a.example/x", self.home, {}))

    def test_pot_why_reads_the_fetchs_own_config_back(self):
        # review 4, finding 7: where the broker's second -G (the fetch's own config, and each jump host's) refuses,
        # pot why does too: the same plan, files and check (compose.ssh_pin, ssh_pin_write, ssh_pin_ok)
        sys.path.insert(0, os.path.dirname(BROKER))
        import compose
        import pot
        policy = {"context": "work", "items": [], "bindings": [
            {"capability": "git.fetch", "remotes": ["ssh://git@a.example/*"], "key": {"agent": True}}]}
        self.ssh_config("Host a.example\n  ProxyJump hop.example\n")
        with mock.patch.dict(os.environ, {"PATH": os.path.dirname(REAL_SSH)}):
            self.assertTrue(pot.reach_of(policy, "ssh://git@a.example/x", self.home)[2])
            for name, fails in (("ssh_pinned_ok", lambda *a: False), ("ssh_jump_ok", lambda *a: False)):
                with mock.patch.object(compose, name, fails):
                    self.assertFalse(pot.reach_of(policy, "ssh://git@a.example/x", self.home)[2], name)
                    text = pot.answer_why(policy, "ssh://git@a.example/x", self.home, {})
                    self.assertIn("refused: your ssh config for it can't be pinned to its binding", text)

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

    @unittest.skipUnless(sys.platform.startswith("linux"), "PR_SET_PDEATHSIG is Linux's (broker._pdeathsig); off Linux a killed broker leaves its workers")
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
            cwd=self.dir, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={**os.environ, "HOME": self.home})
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


class Refused(unittest.TestCase):
    def test_no_waitid_is_refused_at_start(self):
        # a worker's exit is seen without reaping it: with no os.waitid (macOS's Python before 3.13) the broker would
        # wait for its workers forever, so it does not start
        code = ("import os, runpy, sys; os.__dict__.pop('waitid', None); sys.argv = [sys.argv[1], '--context', 'work', '--denials', "
                "'denials', '--git', 'git.sock', '--ssh', 'false', '--binding', '--remote', 'ssh://a.example/*']; "
                "runpy.run_path(sys.argv[0], run_name='__main__')")
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sys.executable, "-I", "-c", code, BROKER], cwd=d, capture_output=True, text=True,
                               stdin=subprocess.DEVNULL, timeout=30)
            self.assertEqual((r.returncode, r.stdout), (1, ""))
            self.assertEqual(r.stderr, "broker.py: this Python has no os.waitid (on macOS it needs Python 3.13 or later)\n")
            self.assertFalse(os.path.exists(os.path.join(d, "git.sock")))


@unittest.skipUnless(REAL_SSH, "no ssh on PATH")
class Pinned(unittest.TestCase):
    """The request's own ssh config (compose.ssh_pinned_config) as the ssh here reads it back: -G's output round-trips,
    what a fetch must not have is gone, and the settings allowed are the ones ssh uses (msb network review 2,
    finding 1)."""

    def setUp(self):
        sys.path.insert(0, os.path.dirname(BROKER))
        import compose
        self.C = compose
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        p = os.path.join(self.dir, name)
        with open(p, "w") as f:
            f.write(text)
        os.chmod(p, 0o600)
        return p

    def pinned(self, config, host, key):
        C = self.C
        conf = self.write("config", config)
        g = C.ssh_resolve(REAL_SSH, conf, host)
        mine = self.write("pinned", C.ssh_pinned_config(g, key, REAL_SSH, conf))
        p = C.ssh_resolve(REAL_SSH, mine, host)
        self.assertTrue(C.ssh_pinned_ok(g, p, key))
        return g, p

    def test_a_rich_config_round_trips(self):
        g, p = self.pinned(
            "Host r\n  HostName real.example\n  User bob\n  Port 2200\n  IdentityFile \"/keys/a key\"\n"
            "  CertificateFile /keys/c-cert.pub\n  ControlMaster auto\n  ControlPath /tmp/cm-%r@%h:%p\n"
            "  ControlPersist 10m\n  LocalForward 8080 localhost:80\n  RemoteForward 9000 localhost:9000\n"
            "  DynamicForward 1080\n  RemoteCommand echo hi\n  RequestTTY force\n  SetEnv A=\"b c\"\n"
            "  SendEnv LANG\n  ForwardAgent yes\n  StrictHostKeyChecking accept-new\n  UserKnownHostsFile /k/known\n"
            "  ProxyJump a@hop1:2201,hop2\n  RekeyLimit 1G 1h\n  IPQoS lowdelay throughput\n  Ciphers +aes128-cbc\n",
            "r", "/keys/the key")
        self.assertEqual(self.C.ssh_settings(p), {"user": "bob", "hostname": "real.example", "port": "2200"})
        self.assertEqual((p["identityfile"], p["identitiesonly"]), (["/keys/the key"], ["yes"]))
        for k in ("certificatefile", "localforward", "remoteforward", "dynamicforward", "remotecommand", "setenv",
                  "proxyjump", "controlpath"):
            self.assertNotIn(k, p, k)
        self.assertEqual((p["controlmaster"], p["controlpersist"], p["batchmode"]), (["false"], ["no"], ["yes"]))
        self.assertEqual((p["requesttty"], p["forwardagent"], p["sendenv"]), (["false"], ["no"], ["GIT_PROTOCOL"]))
        self.assertEqual(p["stricthostkeychecking"], ["accept-new"])
        self.assertEqual(p["userknownhostsfile"], ["/k/known"])
        self.assertEqual(p["rekeylimit"], g["rekeylimit"])
        self.assertTrue(p["proxycommand"][0].endswith("-J a@hop1:2201 -W '[%h]:%p' hop2"), p["proxycommand"])

    def test_the_agents_identities_stay(self):
        _, p = self.pinned("Host r\n  IdentityFile \"/keys/w x.pub\"\n  IdentityFile /keys/x\n  IdentitiesOnly yes\n", "r", None)
        self.assertEqual((p["identityfile"], p["identitiesonly"]), (["/keys/w x.pub", "/keys/x"], ["yes"]))

    def test_what_a_line_cant_carry(self):
        with self.assertRaises(ValueError):
            self.C.ssh_pinned_config({"user": ["u"], "hostname": ["h"], "port": ["22"]}, '/keys/a"b', "ssh", "/dev/null")

    # review 3, finding 1: with a key file, publickey and that key alone

    def test_a_key_file_turns_every_other_method_off(self):
        g, p = self.pinned("Host r\n  PreferredAuthentications gssapi-with-mic,keyboard-interactive,password\n"
                           "  PasswordAuthentication yes\n  KbdInteractiveAuthentication yes\n"
                           "  HostbasedAuthentication yes\n  PubkeyAuthentication no\n", "r", "/keys/a")
        self.assertEqual(p["preferredauthentications"], ["publickey"])
        for k in ("passwordauthentication", "kbdinteractiveauthentication", "hostbasedauthentication"):
            self.assertEqual(p[k], ["no"], k)
        # GSSAPI: off in the text whether or not this ssh was built with it (-G shows it only when it was)
        text = self.C.ssh_pinned_config(g, "/keys/a", REAL_SSH, "/dev/null").splitlines()
        self.assertIn("gssapiauthentication no", text)
        self.assertIn("gssapidelegatecredentials no", text)

    def test_the_readback_refuses_any_other_method(self):
        C = self.C
        g = C.ssh_resolve(REAL_SSH, "/dev/null", "r")
        _, p = self.pinned("", "r", "/keys/a")
        for k, v in (("gssapiauthentication", "yes"), ("gssapidelegatecredentials", "yes"),
                     ("preferredauthentications", "gssapi-with-mic,publickey"), ("passwordauthentication", "yes"),
                     ("kbdinteractiveauthentication", "yes"), ("hostbasedauthentication", "yes"),
                     ("pubkeyauthentication", "no"), ("identitiesonly", "no")):
            self.assertFalse(C.ssh_pinned_ok(g, {**p, k: [v]}, "/keys/a"), k)
        self.assertFalse(C.ssh_pinned_ok(g, {**p, "identityfile": ["/keys/a", "/keys/b"]}, "/keys/a"))

    def test_the_agent_keeps_gssapi_and_delegates_nothing(self):
        # an ssh built with GSSAPI (Debian's, Fedora's): its -G, as G here
        g = {"user": ["u"], "hostname": ["h"], "port": ["22"], "gssapiauthentication": ["yes"],
             "gssapidelegatecredentials": ["yes"], "forwardagent": ["yes"]}
        text = self.C.ssh_pinned_config(g, None, REAL_SSH, "/dev/null").splitlines()
        self.assertIn("gssapiauthentication yes", text)
        self.assertLess(text.index("gssapidelegatecredentials no"),
                        text.index("gssapidelegatecredentials yes") if "gssapidelegatecredentials yes" in text else 1 << 30)
        self.assertNotIn("gssapidelegatecredentials yes", text)
        self.assertNotIn("forwardagent yes", text)
        self.assertFalse(self.C.ssh_pinned_ok(g, {**g, "gssapidelegatecredentials": ["yes"]}, None))
        self.assertFalse(self.C.ssh_pinned_ok(g, {**g, "forwardagent": ["yes"]}, None))

    # review 3, finding 6: only what -G prints faithfully is carried; the rest is refused

    def refused(self, config, host="r", key=None, what=None):
        C = self.C
        g = C.ssh_resolve(REAL_SSH, self.write("config", config), host)
        with self.assertRaises(ValueError) as e:
            C.ssh_pinned_config(g, key, REAL_SSH, "/dev/null")
        if what:
            self.assertIn(f"{what} can't be carried", str(e.exception))

    def test_a_known_hosts_path_with_a_space_never_becomes_two(self):
        self.refused('Host r\n  UserKnownHostsFile "/k/my hosts"\n', what="userknownhostsfile")
        self.refused('Host r\n  UserKnownHostsFile "~/my hosts" ~/.ssh/known_hosts\n', what="userknownhostsfile")
        self.refused('Host r\n  GlobalKnownHostsFile "/etc/ssh/my hosts"\n', what="globalknownhostsfile")
        # a space before a "/": two paths by its text, one by the folder that holds it
        os.makedirs(os.path.join(self.dir, "a "))
        self.refused(f'Host r\n  UserKnownHostsFile "{self.dir}/a /known"\n', what="userknownhostsfile")

    def test_known_hosts_lists_round_trip(self):
        g, p = self.pinned(f"Host r\n  UserKnownHostsFile ~/.ssh/known_hosts {self.dir}/kh2\n"
                           "  GlobalKnownHostsFile /etc/ssh/a /etc/ssh/b\n", "r", None)
        self.assertEqual(p["userknownhostsfile"], g["userknownhostsfile"])
        self.assertEqual(p["globalknownhostsfile"], ["/etc/ssh/a /etc/ssh/b"])

    def test_an_expanded_path_with_a_token_is_refused(self):
        # -G prints these expanded: a % left in one can't be told from a token of ssh's
        self.refused('Host r\n  UserKnownHostsFile "/k/a%%b"\n', what="userknownhostsfile")
        self.refused('Host r\n  RevokedHostKeys "/k/a%%b"\n', what="revokedhostkeys")

    def test_paths_with_spaces_round_trip_where_ssh_prints_them_whole(self):
        g, p = self.pinned('Host r\n  IdentityAgent "/run/my agent.sock"\n  RevokedHostKeys "/k/re voked"\n'
                           '  ProxyCommand /bin/nc "%h" %p\n  KnownHostsCommand /bin/echo "a b" %H\n', "r", None)
        for k in ("identityagent", "revokedhostkeys", "proxycommand", "knownhostscommand"):
            self.assertEqual(p[k], g[k], k)
        self.assertEqual(p["identityagent"], ["/run/my agent.sock"])

    # review 4, finding 3: a value as -G prints it, its spaces kept; one at its start or end is refused

    def test_g_parse_keeps_a_values_own_spaces(self):
        g = self.C.ssh_g_parse("userknownhostsfile /k/hosts \nidentityagent  /a\nhostname h\nx\n")
        self.assertEqual((g["userknownhostsfile"], g["identityagent"], g["x"]), (["/k/hosts "], [" /a"], [""]))
        # a line ends at a newline only (str.splitlines would split at \x1c or \x0c, in a value too)
        self.assertEqual(self.C.ssh_g_parse("proxycommand a\x1cb\n")["proxycommand"], ["a\x1cb"])

    def test_a_value_with_a_space_at_its_start_or_end_is_refused(self):
        # both exist: "kh " stripped would be carried, and read back, as the other trust file
        for name in ("kh", "kh "):
            self.write(name, "")
        kh = os.path.join(self.dir, "kh")
        self.refused(f'Host r\n  UserKnownHostsFile "{kh} "\n', what="userknownhostsfile")
        self.refused(f'Host r\n  UserKnownHostsFile "{kh} " {kh}\n', what="userknownhostsfile")
        self.refused(f'Host r\n  GlobalKnownHostsFile " {kh}"\n', what="globalknownhostsfile")
        self.refused('Host r\n  UserKnownHostsFile "/k/a\t/k/b"\n', what="userknownhostsfile")  # one path, a tab in it
        self.refused('Host r\n  IdentityAgent "/run/agent "\n', what="identityagent")
        self.refused('Host r\n  RevokedHostKeys "/k/revoked "\n', what="revokedhostkeys")
        self.refused('Host r\n  IdentityFile "/keys/a "\n', what="identityfile")    # the agent's choice
        self.refused('Host r\n  SecurityKeyProvider " /p"\n', what="securitykeyprovider")
        with self.assertRaises(ValueError) as e:
            self.C.ssh_pinned_config({"user": ["u"], "hostname": ["h"], "port": ["22"]}, "/keys/a ", "ssh", "/dev/null")
        self.assertIn("the binding's key file can't be carried", str(e.exception))

    def test_the_readback_wants_the_key_itself(self):
        C = self.C
        g = C.ssh_resolve(REAL_SSH, "/dev/null", "r")
        _, p = self.pinned("", "r", "/keys/a%b")
        self.assertEqual(p["identityfile"], ["/keys/a%%b"])    # as written, -G expands it later
        self.assertFalse(C.ssh_pinned_ok(g, {**p, "identityfile": ["/keys/b"]}, "/keys/a%b"))

    # review 4, finding 4: every jump host's ssh delegates nothing, however many hops and wherever they are named

    def test_the_jump_config_pins_every_hop(self):
        C = self.C
        conf = self.write("config", "Host r\n  ProxyJump a@j1:2201,j2\nHost j1\n  ProxyJump j0\n"
                          "Host j0 j1 j2\n  GSSAPIDelegateCredentials yes\n  ForwardAgent yes\n  BatchMode no\n"
                          "  ControlMaster auto\n  ControlPath /tmp/cm-%C\n  PasswordAuthentication yes\n"
                          "  PermitLocalCommand yes\n  ClearAllForwardings no\n")
        g = C.ssh_resolve(REAL_SSH, conf, "r")
        plan = C.ssh_pin(g, None, REAL_SSH, conf, os.path.join(self.dir, "pinned"))
        jump = plan["jump"]
        self.assertEqual(jump, os.path.join(self.dir, "pinned.jump"))
        self.assertEqual(plan["hops"], [("a@j1", "2201"), ("j2", None)])
        C.ssh_pin_write(plan)
        with open(jump) as f:
            text = f.read().splitlines()
        self.assertLess(text.index("gssapidelegatecredentials no"), text.index("  GSSAPIDelegateCredentials yes"))
        self.assertLess(text.index("forwardagent no"), text.index("  ForwardAgent yes"))
        for hop, port in (("a@j1", "2201"), ("j2", None), ("j0", None)):
            h = C.ssh_resolve(REAL_SSH, jump, hop, port)
            self.assertTrue(C.ssh_jump_ok(h), hop)
            self.assertEqual((h["forwardagent"], h["batchmode"], h["passwordauthentication"]), (["no"], ["yes"], ["no"]))
        p = C.ssh_resolve(REAL_SSH, plan["conf"], "r")
        self.assertTrue(C.ssh_pin_ok(plan, g, None, p, [C.ssh_resolve(REAL_SSH, jump, d, port)
                                                        for d, port in plan["hops"]]))
        self.assertEqual(p["proxycommand"], [f"{REAL_SSH} -F {jump} -J a@j1:2201 -W '[%h]:%p' j2"])
        # what the readback refuses: a hop that would delegate, forward, share or prompt; another ProxyCommand
        h = C.ssh_resolve(REAL_SSH, jump, "j2")
        for k, v in (("gssapidelegatecredentials", "yes"), ("forwardagent", "yes"), ("batchmode", "no"),
                     ("controlmaster", "auto"), ("controlpath", "/tmp/cm"), ("passwordauthentication", "yes"),
                     ("kbdinteractiveauthentication", "yes"), ("hostbasedauthentication", "yes"),
                     ("permitlocalcommand", "yes"), ("clearallforwardings", "no")):
            self.assertFalse(C.ssh_jump_ok({**h, k: [v]}), k)
        self.assertFalse(C.ssh_pin_ok(plan, g, None, {**p, "proxycommand": ["nc %h %p"]},
                                      [C.ssh_resolve(REAL_SSH, jump, d, port) for d, port in plan["hops"]]))
        self.assertFalse(C.ssh_pin_ok(plan, g, None, p, []))

    def test_each_hops_ssh_reads_the_jump_config(self):
        # a connection that never leaves this machine: the destination's ssh runs the jump's command, a recorder that
        # runs the real ssh for j2 (-J j1) as itself (OpenSSH starts a ProxyJump's ssh as the ssh it was started as),
        # whose ssh for j1 reads j1's config and its ProxyJump j0, whose ssh the recorder ends. Every hop's ssh, the
        # one pot names and the two OpenSSH makes, is given the jump config. Nothing here reads ~/.ssh: the
        # identities and known hosts are this test's, and no host key is reached.
        C = self.C
        rec = os.path.join(self.dir, "ssh")
        with open(rec, "w") as f:
            f.write(f"#!{sys.executable}\nimport json, os, sys\n"
                    f"open({os.path.join(self.dir, 'hops')!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                    f"sys.exit(1) if sys.argv[-1] == 'j0' else os.execv({REAL_SSH!r}, [sys.argv[0]] + sys.argv[1:])\n")
        os.chmod(rec, 0o700)
        conf = self.write("config", f"Host r\n  ProxyJump j1,j2\nHost j1\n  ProxyJump j0\n"
                          f"Host *\n  ForwardAgent yes\n  IdentityFile {self.dir}/id\n"
                          f"  UserKnownHostsFile {self.dir}/kh\n  GlobalKnownHostsFile {self.dir}/gkh\n")
        g = C.ssh_resolve(REAL_SSH, conf, "r")
        plan = C.ssh_pin(g, None, rec, conf, os.path.join(self.dir, "pinned"))
        C.ssh_pin_write(plan)
        env = {"PATH": os.path.dirname(REAL_SSH), "HOME": self.dir}
        subprocess.run([REAL_SSH, "-F", plan["conf"], "r", "git-upload-pack 'x'"], env=env, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        with open(os.path.join(self.dir, "hops")) as f:
            hops = [json.loads(x) for x in f.read().splitlines()]
        self.assertEqual([h[-1] for h in hops], ["j2", "j1", "j0"])
        for h in hops:
            self.assertEqual(h[h.index("-F") + 1], plan["jump"], h)

    def test_a_hop_it_cant_read_is_refused(self):
        with self.assertRaises(ValueError) as e:
            self.C.ssh_pin({"user": ["u"], "hostname": ["h"], "port": ["22"], "proxyjump": ["j1,b@d!"]}, None,
                           REAL_SSH, "/dev/null", os.path.join(self.dir, "pinned"))
        self.assertIn("proxyjump can't be carried", str(e.exception))
        with self.assertRaises(ValueError) as e:     # OpenSSH names the jump config unquoted in a hop's command
            self.C.ssh_pin({"user": ["u"], "hostname": ["h"], "port": ["22"], "proxyjump": ["j1"]}, None,
                           REAL_SSH, "/dev/null", os.path.join(self.dir, "a b", "pinned"))
        self.assertIn("jump", str(e.exception))

    def test_only_the_listed_keys_are_carried(self):
        C = self.C
        g = {"user": ["u"], "hostname": ["h"], "port": ["22"], "futureoption": ["x y"], "escapechar": ["~"],
             "canonicaldomains": ["a.example b.example"]}
        text = C.ssh_pinned_config(g, None, REAL_SSH, "/dev/null")
        self.assertNotIn("futureoption", text)
        self.assertNotIn("canonicaldomains", text)
        # the readback: each carried key as resolved
        _, p = self.pinned("Host r\n  ConnectTimeout 7\n", "r", None)
        self.assertFalse(C.ssh_pinned_ok(C.ssh_resolve(REAL_SSH, self.write("config", "Host r\n  ConnectTimeout 7\n"), "r"),
                                         {**p, "connecttimeout": ["8"]}, None))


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
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            procs = bwrap.start_bindings(cfg, self.dir, policy, {"hostTools": {"ssh": self.fake}})
        try:
            for dest, path in (("git@a.example", "/r"), ("git@b.example", "/r"), ("git@c.example", "x/r")):
                self.assertEqual(self.ok(dest, path), "OK\n", dest)
            self.assertTrue(self.ok("git@c.example", "/x/r").startswith("ERR "))
        finally:
            for p in procs:
                p.terminate()
                p.wait(5)
        a, b, c = (x["conf"] for x in self.calls())
        self.assertEqual(a["identityfile"], ["/keys/a"])
        self.assertNotIn("/keys/a", b["identityfile"] + c["identityfile"])


if __name__ == "__main__":
    unittest.main()
