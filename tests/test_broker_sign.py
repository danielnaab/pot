"""pot's broker (core/broker.py), git.sign: the host-side signing relay (docs/reference/pot.md#gitsign).

The run's `pot-sign` shim (shim.py sign, git's gpg.ssh.program) sends {namespace, buffer}; the broker signs only a
commit object (core/sign.py parses it) in namespace git, under 1 MiB, with no signature header, whose committer is the
run's identity, whose first Pot-Run: trailer (git's own parser, on the host, from a temp file) is this run's id, whose
tree and parents are in the run's repository (host git, a scratch repository of the broker's own, the run's objects as
an alternate), and only up to its count cap. Each refusal is `ERR <why>` and a line of the run's denials; the signer
(a fake ssh-keygen here: it records its argv and writes a made-up signature) never runs for one. A signed commit's id is
logged in the run's signed.jsonl, the id git itself gives the commit (the happy path signs through a real `git commit`
with the shim as its gpg.ssh.program)."""
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest

import sign as S

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = next(d for d in (HERE, os.path.join(HERE, "..", "core")) if os.path.exists(os.path.join(d, "broker.py")))
BROKER, SHIM = os.path.join(CORE, "broker.py"), os.path.join(CORE, "shim.py")
GIT = shutil.which("git")
WAITID = hasattr(os, "waitid")
RUN = "ab12"
NAME, EMAIL = "Pot Agent", "agent@example.test"
GENV = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": NAME, "GIT_AUTHOR_EMAIL": EMAIL,
        "GIT_COMMITTER_NAME": NAME, "GIT_COMMITTER_EMAIL": EMAIL}
SIG = "-----BEGIN SSH SIGNATURE-----\nU1NIU0lHAAAAAQAAADMAAAALc3NoLWVkMjU1MTkAAAAgZmFrZQ==\n-----END SSH SIGNATURE-----\n"
PUB = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGZha2VmYWtlZmFrZWZha2VmYWtlZmFrZWZha2VmYWtl"

# a fake signer: records its argv (one JSON line in keygen-calls), then writes SIG beside the buffer, as ssh-keygen
# -Y sign does
KEYGEN = f"""import json, os, sys
d = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(d, "keygen-calls"), "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
with open(sys.argv[-1] + ".sig", "w") as f:
    f.write({SIG!r})
"""


def git(cwd, *args, inp=None):
    r = subprocess.run([GIT, "-C", cwd, *args], input=inp, capture_output=True, env=GENV)
    if r.returncode:
        raise AssertionError(f"git {args}: {r.stderr.decode()}")
    return r.stdout.decode().strip()


def commit_buf(tree, parents=(), committer=f"{NAME} <{EMAIL}>", msg=f"Fix the parser\n\nPot-Run: {RUN}\n",
               author="Someone Else <else@example.test>", extra=""):
    head = f"tree {tree}\n" + "".join(f"parent {p}\n" for p in parents)
    head += f"author {author} 1700000000 +0000\ncommitter {committer} 1700000001 +0000\n" + extra
    return (head + "\n" + msg).encode()


class Parse(unittest.TestCase):
    """core/sign.py: what the broker reads in a buffer, before it runs anything."""
    T, P = "a" * 40, "b" * 40

    def test_a_commit(self):
        c = S.parse_commit(commit_buf(self.T, [self.P, "c" * 40]))
        self.assertEqual((c["tree"], c["parents"], c["algo"]), (self.T, [self.P, "c" * 40], "sha1"))
        self.assertEqual((c["committer"]["name"], c["committer"]["email"]), (NAME, EMAIL))
        self.assertEqual(c["message"], f"Fix the parser\n\nPot-Run: {RUN}\n".encode())
        self.assertEqual(S.parse_commit(commit_buf("d" * 64, ["e" * 64]))["algo"], "sha256")

    def refused(self, buf, why):
        with self.assertRaisesRegex(S.Refused, why):
            S.parse_commit(buf)

    def test_a_tag_is_refused(self):
        self.refused(f"object {self.P}\ntype commit\ntag v1\ntagger {NAME} <{EMAIL}> 1 +0000\n\nv1\n".encode(),
                     "other than a commit object")

    def test_a_signature_header_is_refused(self):
        self.refused(commit_buf(self.T, extra="gpgsig -----BEGIN SSH SIGNATURE-----\n x\n"), "already holds a signature")
        self.refused(commit_buf(self.T, extra="gpgsig-sha256 x\n"), "already holds a signature")

    def test_other_headers_are_refused(self):
        self.refused(commit_buf(self.T, extra="mergetag object x\n"), "a header pot does not sign: mergetag")
        self.refused(commit_buf(self.T, extra=" continued\n"), "other than a commit object")
        self.refused(commit_buf(self.T, extra="author x <y> 1 +0000\n"), "other than a commit object")

    def test_malformed_is_refused(self):
        for buf in (b"", b"tree x\n\nm", commit_buf("A" * 40), commit_buf(self.T, ["b" * 64]),
                    commit_buf(self.T).replace(b"\n\n", b"\n"), commit_buf(self.T, committer="no email"),
                    commit_buf(self.T).replace(b"author", b"committer", 1),
                    commit_buf(self.T).replace(b"tree", b"parent " + self.P.encode() + b"\ntree", 1),
                    b"\0" + commit_buf(self.T)):
            with self.subTest(buf=buf[:60]):
                self.refused(buf, "other than a commit object")

    def test_an_encoding_header_is_refused(self):
        # review of PR #59, finding 1: git log (and %(trailers), which trailer/1 tells readers to use) re-encodes the
        # message from its encoding before it parses it, but the host reads the raw bytes; git writes no encoding
        # header for UTF-8, so every one is refused, its UTF-8 spellings too
        for enc in ("IBM037", "ISO-8859-1", "UTF-8", "utf8"):
            with self.subTest(enc=enc):
                self.refused(commit_buf(self.T, extra=f"encoding {enc}\n"),
                             "the commit names an encoding: pot signs UTF-8 messages only")

    def test_the_size_cap(self):
        self.refused(commit_buf(self.T, msg="x" * S.MAX_BUFFER), "over 1 MiB")

    def test_committer_as_git_writes_it(self):
        # git drops "crud" (spaces, dots, commas, quotes …) at a name's ends, so a host name with one still matches
        c = S.parse_commit(commit_buf(self.T))
        self.assertTrue(S.committer_is(c, " Pot Agent. ", EMAIL))
        # review of PR #59, finding 6: git also drops <, > and newlines inside a name or an email
        self.assertTrue(S.committer_is(c, "Pot <Agent>", f"<{EMAIL}>"))
        self.assertTrue(S.committer_is(S.parse_commit(commit_buf(self.T, committer=f"PotAgent <{EMAIL}>")), "Pot\nAgent", EMAIL))
        self.assertFalse(S.committer_is(c, "Pot Agent", "other@example.test"))
        self.assertFalse(S.committer_is(c, "Daniel", EMAIL))

    def test_the_signed_object(self):
        # the signature as git inserts it: at the header's end, gpgsig (gpgsig-sha256 in a sha256 repository), each
        # further line indented one space
        buf = commit_buf(self.T)
        obj = S.signed_object(buf, SIG.encode(), "sha1")
        head = obj.split(b"\n\n", 1)[0].decode()
        self.assertTrue(head.endswith("+0000\ngpgsig -----BEGIN SSH SIGNATURE-----\n U1NIU0lHAAAAAQAAADMAAAALc3NoLWVkMjU1MTkAAAAgZmFrZQ==\n -----END SSH SIGNATURE-----"))
        self.assertIn(b"\ngpgsig-sha256 ", S.signed_object(commit_buf("d" * 64), SIG.encode(), "sha256"))

    def test_the_trailer_value(self):
        self.assertEqual(S.first_trailer("Signed-off-by: x\npot-run: ab12\nPot-Run: cd34\n", "Pot-Run"), "ab12")
        self.assertIsNone(S.first_trailer("Signed-off-by: x\n", "Pot-Run"))


@unittest.skipUnless(GIT, "no git on PATH")
@unittest.skipUnless(WAITID, "no os.waitid in this Python (macOS before 3.13): broker.py refuses to start")
class Relay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.realpath(self.tmp.name)
        self.keygen = os.path.join(self.dir, "keygen")
        with open(self.keygen, "w") as f:
            f.write(f"#!{sys.executable}\n{KEYGEN}")
        os.chmod(self.keygen, 0o700)
        self.repo = os.path.join(self.dir, "repo")
        os.makedirs(self.repo)
        git(self.repo, "init", "-q", "-b", "main")
        with open(os.path.join(self.repo, "f"), "w") as f:
            f.write("one\n")
        git(self.repo, "add", "f")
        git(self.repo, "commit", "-q", "--no-gpg-sign", "-m", "base")
        self.tree, self.head = git(self.repo, "rev-parse", "HEAD^{tree}"), git(self.repo, "rev-parse", "HEAD")
        self.proc = None
        self.socks = []

    def tearDown(self):
        for s in self.socks:
            s.close()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(5)
        if self.proc:
            self.proc.stdout.close()
        self.tmp.cleanup()

    def start(self, *extra, repo=None):
        argv = [sys.executable, "-I", BROKER, "--context", "work", "--denials", "denials",
                "--sign", "sign.sock", "--sign-git", GIT, "--keygen", self.keygen, "--sign-key", "/keys/agent_signing",
                "--run", RUN, "--committer-name", NAME, "--committer-email", EMAIL,
                "--repo", repo or os.path.join(self.repo, ".git"), "--signed", "signed.jsonl", *extra]
        log = open(os.path.join(self.dir, "bindings.log"), "w")
        self.proc = subprocess.Popen(argv, cwd=self.dir, stdout=subprocess.PIPE, stderr=log)
        log.close()
        self.assertEqual(self.proc.stdout.readline(), b"LISTENING\n")

    def ask(self, buf, namespace="git"):
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(30)
        s.connect(os.path.join(self.dir, "sign.sock"))
        self.socks.append(s)
        s.sendall(json.dumps({"namespace": namespace, "buffer": base64.b64encode(buf).decode()}).encode() + b"\n")
        line = b""
        while not line.endswith(b"\n"):
            c = s.recv(65536)
            if not c:
                break
            line += c
        return line.decode()

    def calls(self):
        try:
            with open(os.path.join(self.dir, "keygen-calls")) as f:
                return [json.loads(x) for x in f.read().splitlines()]
        except OSError:
            return []

    def signed(self):
        with open(os.path.join(self.dir, "signed.jsonl")) as f:
            return [json.loads(x) for x in f.read().splitlines()]

    def denials(self):
        try:
            with open(os.path.join(self.dir, "denials")) as f:
                return f.read()
        except OSError:
            return ""

    def refused(self, buf, why, namespace="git"):
        line = self.ask(buf, namespace)
        self.assertTrue(line.startswith("ERR "), line)
        self.assertIn(why, line)
        self.assertIn(f"pot (work): {why}", self.denials())
        self.assertEqual(self.calls(), [])     # the signer never ran
        self.assertEqual(self.signed(), [])

    def good(self, **kw):
        return commit_buf(self.tree, [self.head], **kw)

    def test_signs_a_commit_of_the_runs(self):
        self.start()
        buf = self.good()
        line = self.ask(buf)
        self.assertTrue(line.startswith("OK "), line)
        self.assertEqual(base64.b64decode(line[3:]).decode(), SIG)
        self.assertEqual(self.calls(), [["-Y", "sign", "-n", "git", "-f", "/keys/agent_signing", self.calls()[0][-1]]])
        want = git(self.repo, "hash-object", "-t", "commit", "--stdin", inp=S.signed_object(buf, SIG.encode(), "sha1"))
        self.assertEqual([e["commit"] for e in self.signed()], [want])
        self.assertTrue(self.signed()[0]["time"].endswith("Z"))
        self.assertEqual(self.denials(), "")
        self.assertFalse([n for n in os.listdir(self.dir) if n.startswith("sign.") and n != "sign.sock"])  # temp gone

    def test_an_agent_held_key(self):
        self.start("--sign-agent")
        self.assertTrue(self.ask(self.good()).startswith("OK "))
        self.assertEqual(self.calls()[0][:7], ["-Y", "sign", "-n", "git", "-f", "/keys/agent_signing", "-U"])

    def test_only_namespace_git(self):
        self.start()
        self.refused(self.good(), "the run asked to sign in namespace file: only git commits are signed", "file")

    def test_a_tag_is_refused(self):
        self.start()
        tag = f"object {self.head}\ntype commit\ntag v1\ntagger {NAME} <{EMAIL}> 1 +0000\n\nv1\n\nPot-Run: {RUN}\n"
        self.refused(tag.encode(), "the run asked to sign something other than a commit object")

    def test_an_already_signed_buffer_is_refused(self):
        self.start()
        self.refused(self.good(extra="gpgsig x\n"), "the commit already holds a signature")

    def test_over_the_size_cap(self):
        self.start()
        self.refused(self.good(msg="x" * (S.MAX_BUFFER + 1) + f"\n\nPot-Run: {RUN}\n"),
                     "the run asked to sign a buffer over 1 MiB")

    def test_another_committer_is_refused(self):
        self.start()
        self.refused(self.good(committer="Daniel <daniel@example.test>"),
                     f"the commit's committer is Daniel <daniel@example.test>, not the run's ({NAME} <{EMAIL}>)")

    def test_the_author_may_differ(self):
        self.start()
        self.assertTrue(self.ask(self.good(author="Daniel <daniel@example.test>")).startswith("OK "))

    def test_no_trailer_is_refused(self):
        self.start()
        self.refused(self.good(msg="Fix\n"), f"the commit's message has no Pot-Run: trailer (this run is {RUN})")

    def test_a_trailer_in_the_subject_is_no_trailer(self):
        self.start()
        self.refused(self.good(msg=f"Pot-Run: {RUN}\n\nbody\n"),
                     f"the commit's message has no Pot-Run: trailer (this run is {RUN})")

    def test_another_runs_trailer_is_refused(self):
        self.start()
        self.refused(self.good(msg="Fix\n\nPot-Run: cd34\n"), f"the commit's Pot-Run: is cd34, not this run's ({RUN})")
        # the first value is the one: a second naming this run changes nothing
        self.assertTrue(self.ask(self.good(msg=f"Fix\n\nPot-Run: {RUN}\nPot-Run: cd34\n")).startswith("OK "))

    def test_a_missing_tree_is_refused(self):
        self.start()
        self.refused(commit_buf("1" * 40, [self.head]), f"the commit's tree {'1' * 12} is not in the run's repository")

    def test_a_missing_parent_is_refused(self):
        self.start()
        self.refused(commit_buf(self.tree, [self.head, "2" * 40]),
                     f"the commit's parent {'2' * 12} is not in the run's repository")

    def test_objects_of_the_wrong_type_are_refused(self):
        self.start()
        self.refused(commit_buf(self.head, [self.head]), "the commit's tree")    # a commit given as the tree
        self.refused(commit_buf(self.tree, [self.tree]), "the commit's parent")

    def test_objects_only_in_another_repository_are_refused(self):
        other = os.path.join(self.dir, "other")
        os.makedirs(other)
        git(other, "init", "-q")
        self.start(repo=os.path.join(other, ".git"))
        self.refused(self.good(), f"the commit's tree {self.tree[:12]} is not in the run's repository")

    def test_an_ibm037_message_is_refused(self):
        # review of PR #59, finding 1: in IBM037 these raw bytes are another message, with another trailer, as git log
        # shows it; the raw bytes name this run
        self.start()
        self.refused(self.good(extra="encoding IBM037\n"), "the commit names an encoding: pot signs UTF-8 messages only")

    def test_sha256_ids(self):
        # the id of a signed commit in a sha256 repository: gpgsig-sha256, hashed with sha256, as git itself hashes it
        r = os.path.join(self.dir, "r256")
        os.makedirs(r)
        git(r, "init", "-q", "--object-format=sha256")
        git(r, "commit", "-q", "--no-gpg-sign", "--allow-empty", "-m", "base")
        tree, head = git(r, "rev-parse", "HEAD^{tree}"), git(r, "rev-parse", "HEAD")
        self.start(repo=os.path.join(r, ".git"))
        buf = commit_buf(tree, [head])
        self.assertTrue(self.ask(buf).startswith("OK "))
        want = git(r, "hash-object", "-t", "commit", "--stdin", inp=S.signed_object(buf, SIG.encode(), "sha256"))
        self.assertEqual(len(want), 64)
        self.assertEqual([e["commit"] for e in self.signed()], [want])

    def other_repo(self):
        o = os.path.join(self.dir, "other")
        os.makedirs(o)
        git(o, "init", "-q")
        return os.path.join(o, ".git")

    def test_a_linked_objects_folder_is_refused(self):
        # review of PR #59, finding 2: objects/ a link to another repository's
        o = self.other_repo()
        shutil.rmtree(os.path.join(o, "objects"))
        os.symlink(os.path.join(self.repo, ".git", "objects"), os.path.join(o, "objects"))
        self.start(repo=o)
        self.refused(self.good(), "the run's repository's objects folder is not a folder of its own")

    def test_an_objects_folder_linked_after_the_start_is_refused(self):
        o = self.other_repo()
        self.start(repo=o)
        shutil.rmtree(os.path.join(o, "objects"))
        os.symlink(os.path.join(self.repo, ".git", "objects"), os.path.join(o, "objects"))
        self.refused(self.good(), "the run's repository's objects folder is not a folder of its own")

    ALTS = "the run's repository has object alternates: git.sign signs only in a repository whose objects are its own"

    def test_alternates_the_run_wrote_are_refused(self):
        # the run writes objects/info/alternates: another host repository's objects, or a probe of the host's
        o = self.other_repo()
        self.start(repo=o)
        with open(os.path.join(o, "objects", "info", "alternates"), "w") as f:
            f.write(os.path.join(self.repo, ".git", "objects") + "\n")
        self.refused(self.good(), self.ALTS)

    def test_alternates_planted_before_the_start_are_refused(self):
        # re-review of PR #59, probe B: an earlier in-place run wrote objects/info/alternates (pot pins .git/info, not
        # objects/info); its being there when the broker starts trusts nothing
        o = self.other_repo()
        with open(os.path.join(o, "objects", "info", "alternates"), "w") as f:
            f.write(os.path.join(self.repo, ".git", "objects") + "\n")
        self.start(repo=o)
        self.refused(self.good(), self.ALTS)

    def test_a_linked_info_folder_is_refused(self):
        # probe C: objects/info a link planted before the start, then alternates rewritten through it at will; a link
        # is a refusal, never a value to compare
        o = self.other_repo()
        elsewhere = os.path.join(self.dir, "elsewhere-info")
        os.makedirs(elsewhere)
        shutil.rmtree(os.path.join(o, "objects", "info"))
        os.symlink(elsewhere, os.path.join(o, "objects", "info"))
        self.start(repo=o)
        self.refused(self.good(), self.ALTS)
        with open(os.path.join(elsewhere, "alternates"), "w") as f:
            f.write(os.path.join(self.repo, ".git", "objects") + "\n")
        line = self.ask(self.good())
        self.assertTrue(line.startswith(f"ERR {self.ALTS}"), line)

    def test_a_linked_or_odd_alternates_file_is_refused(self):
        for kind in ("link", "folder", "empty"):
            with self.subTest(kind=kind):
                o = self.other_repo()
                alt = os.path.join(o, "objects", "info", "alternates")
                if kind == "link":
                    os.symlink(os.path.join(self.dir, "nowhere"), alt)     # dangling: still a refusal
                elif kind == "folder":
                    os.makedirs(alt)
                else:
                    open(alt, "w").close()      # empty, but there: refused all the same
                try:
                    self.start(repo=o)
                    line = self.ask(self.good())
                    self.assertTrue(line.startswith(f"ERR {self.ALTS}"), line)
                    self.assertEqual(self.calls(), [])
                finally:
                    self.proc.terminate()
                    self.proc.wait(5)
                    self.proc.stdout.close()
                    self.proc = None
                    shutil.rmtree(os.path.dirname(o))

    def test_an_idle_connection_times_out(self):
        # four idle sockets don't hold the run's own signing: a connection that sends no line in time is closed
        self.start("--max-sign-connections", "1", "--sign-read-time", "1")
        held = socket.socket(socket.AF_UNIX)
        held.settimeout(10)
        held.connect(os.path.join(self.dir, "sign.sock"))
        self.socks.append(held)
        self.assertEqual(held.recv(100), b"ERR no request in 1 s\n")
        self.assertTrue(self.ask(self.good()).startswith("OK "))

    def test_links_inside_the_objects_folder_are_refused(self):
        # a loose object, a fan-out folder, or a pack linked in from another host repository
        src = os.path.join(self.repo, ".git", "objects")
        for kind in ("loose", "fanout", "pack"):
            with self.subTest(kind=kind):
                o = self.other_repo()
                objs = os.path.join(o, "objects")
                fan, rest = self.tree[:2], self.tree[2:]
                if kind == "loose":
                    os.makedirs(os.path.join(objs, fan))
                    os.symlink(os.path.join(src, fan, rest), os.path.join(objs, fan, rest))
                    what = f"{fan}/{rest}"
                elif kind == "fanout":
                    os.symlink(os.path.join(src, fan), os.path.join(objs, fan))
                    what = fan
                else:
                    git(self.repo, "repack", "-q", "-a", "-d")
                    for n in os.listdir(os.path.join(src, "pack")):
                        os.symlink(os.path.join(src, "pack", n), os.path.join(objs, "pack", n))
                    what = "pack/pack-"
                try:
                    self.start(repo=o)
                    line = self.ask(commit_buf(self.tree))
                    self.assertTrue(line.startswith("ERR the run's repository's objects folder holds a link"), line)
                    self.assertIn(what, line)
                    self.assertEqual(self.calls(), [])
                finally:
                    if self.proc:
                        self.proc.terminate()
                        self.proc.wait(5)
                        self.proc.stdout.close()
                        self.proc = None
                    shutil.rmtree(os.path.dirname(o))

    def test_the_refusal_cap(self):
        # review of PR #59, finding 4: refusals start host git too, so they count
        self.start("--max-sign-refusals", "2")
        self.assertIn("no Pot-Run: trailer", self.ask(self.good(msg="a\n")))
        self.assertIn("no Pot-Run: trailer", self.ask(self.good(msg="b\n")))
        self.assertEqual(self.ask(self.good()), "ERR busy: the run has had 2 signing requests refused, its cap\n")
        self.assertEqual(self.calls(), [])
        self.assertIn("busy: the run has had 2 signing requests refused", self.denials())

    def test_connections_at_once(self):
        self.start("--max-sign-connections", "1")
        held = socket.socket(socket.AF_UNIX)
        held.settimeout(10)
        held.connect(os.path.join(self.dir, "sign.sock"))
        self.socks.append(held)
        import time
        time.sleep(0.3)     # the broker has taken it
        self.assertEqual(self.ask(self.good()), "ERR busy: 1 signing requests at once\n")
        held.close()
        time.sleep(0.3)
        self.assertTrue(self.ask(self.good()).startswith("OK "))

    def test_the_count_cap(self):
        self.start("--max-signs", "2")
        self.assertTrue(self.ask(self.good(msg=f"a\n\nPot-Run: {RUN}\n")).startswith("OK "))
        self.assertTrue(self.ask(self.good(msg=f"b\n\nPot-Run: {RUN}\n")).startswith("OK "))
        line = self.ask(self.good(msg=f"c\n\nPot-Run: {RUN}\n"))
        self.assertEqual(line, "ERR busy: the run has had 2 commits signed, its cap\n")
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(len(self.signed()), 2)
        self.assertIn("busy: the run has had 2 commits signed", self.denials())

    def test_malformed_requests(self):
        self.start()
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(10)
        s.connect(os.path.join(self.dir, "sign.sock"))
        self.socks.append(s)
        s.sendall(b"not json\n")
        self.assertEqual(s.recv(100), b"ERR malformed request\n")
        self.assertEqual(self.calls(), [])

    def test_git_commit_through_the_shim(self):
        # the whole path: git commit -S calls the shim as its ssh signer (key::, so with -U), the shim asks the broker,
        # git writes the signature it returns; the broker's logged id is git's own HEAD
        self.start()
        prog = os.path.join(self.dir, "pot-sign")
        with open(prog, "w") as f:
            f.write(f"#!/bin/sh\nexec {sys.executable} -I -S {SHIM} sign \"$@\"\n")
        os.chmod(prog, 0o755)
        for k, v in (("gpg.format", "ssh"), ("user.signingkey", "key::" + PUB), ("gpg.ssh.program", prog),
                     ("commit.gpgsign", "true")):
            git(self.repo, "config", k, v)
        env = {**GENV, "POT_POLICY": os.path.join(self.dir, "policy.json"), "POT": "work"}
        with open(os.path.join(self.repo, "f"), "w") as f:
            f.write("two\n")
        r = subprocess.run([GIT, "-C", self.repo, "commit", "-q", "-am", f"Two\n\nPot-Run: {RUN}"], capture_output=True,
                           env=env)
        self.assertEqual(r.returncode, 0, r.stderr.decode())
        head = git(self.repo, "rev-parse", "HEAD")
        self.assertEqual([e["commit"] for e in self.signed()], [head])
        self.assertIn("gpgsig -----BEGIN SSH SIGNATURE-----", git(self.repo, "cat-file", "commit", "HEAD"))
        # a refused commit fails, with the broker's reason, and leaves HEAD
        r = subprocess.run([GIT, "-C", self.repo, "commit", "-q", "--allow-empty", "-m", "Three"], capture_output=True,
                           env=env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"pot (work): the commit's message has no Pot-Run: trailer (this run is {RUN})", r.stderr.decode())
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), head)

    def test_the_shim_signs_and_nothing_else(self):
        self.start()
        r = subprocess.run([sys.executable, "-I", "-S", SHIM, "sign", "-Y", "verify", "-n", "git", "-f", "x", "-s", "y"],
                           capture_output=True, env={**GENV, "POT_POLICY": os.path.join(self.dir, "policy.json"), "POT": "work"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("pot (work): pot-sign only signs (git's -Y sign): verify signatures on the host", r.stderr.decode())
        self.assertEqual(self.calls(), [])


def sign_policy(key, run_mnt="/run/pot", workspace=None):
    return {"context": "work", "run": RUN, "mounts": {"run": run_mnt}, "items": [],
            "workspace": workspace if workspace is not None else [{"path": "/w", "common": "/w/.git", "protected": []}],
            "bindings": [{"capability": "git.sign", "selector": "*", "kit": "root:k", "request": "capability git.sign",
                          "socket": "/run/pot/sign.sock", "see": ["signer shim (gpg.ssh.program)"], "key": key}]}


class RunSide(unittest.TestCase):
    """bwrap.py (and Seatbelt, which calls it): the run's ~/.gitconfig, its pot-sign shim and the broker's arguments."""

    def setUp(self):
        import bwrap
        self.B = bwrap
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.key = os.path.join(self.dir, "agent_signing")
        with open(self.key + ".pub", "w") as f:
            f.write(PUB + " agent@host\n")
        self.launch = {"git": {"name": NAME, "email": EMAIL}, "hostTools": {}}

    def tearDown(self):
        self.tmp.cleanup()

    def test_without_git_sign_nothing_signs(self):
        t = self.B.gitconfig_text(self.launch, {"bindings": []})
        self.assertIn("[commit]\n\tgpgsign = false\n", t)
        self.assertNotIn("pot-sign", t)

    def test_the_runs_gitconfig_signs_through_the_shim(self):
        t = self.B.gitconfig_text(self.launch, sign_policy({"file": self.key}))
        self.assertIn("[commit]\n\tgpgsign = true\n[tag]\n\tgpgsign = false\n", t)
        self.assertIn(f'[gpg]\n\tformat = ssh\n[gpg "ssh"]\n\tprogram = "/run/pot/bin/pot-sign"\n', t)
        self.assertIn(f'\tsigningkey = "key::{PUB}"\n', t)     # the public key alone: never the private key's path
        self.assertNotIn(self.key, t)
        # Seatbelt's run folder is the run directory itself
        self.assertIn('program = "/r/x/bin/pot-sign"', self.B.gitconfig_text(self.launch, sign_policy({"file": self.key}, "/r/x")))

    def test_an_agent_key_names_its_public_key(self):
        t = self.B.gitconfig_text(self.launch, sign_policy({"agent": True, "public": PUB + " c"}))
        self.assertIn(f'signingkey = "key::{PUB}"', t)
        t = self.B.gitconfig_text(self.launch, sign_policy({"agent": True, "public": self.key + ".pub"}))
        self.assertIn(f'signingkey = "key::{PUB}"', t)

    def test_no_public_key_stops_the_run(self):
        with self.assertRaisesRegex(self.B.Stop, "git.sign: no public key"):
            self.B.gitconfig_text(self.launch, sign_policy({"file": self.key + "-missing"}))
        with self.assertRaisesRegex(self.B.Stop, "git.sign: no public key"):
            self.B.gitconfig_text(self.launch, sign_policy({"agent": True}))
        with open(self.key + ".pub", "w") as f:
            f.write("-----BEGIN OPENSSH PRIVATE KEY-----\n")
        with self.assertRaisesRegex(self.B.Stop, "git.sign: .* is not an ssh public key"):
            self.B.gitconfig_text(self.launch, sign_policy({"file": self.key}))

    def test_the_shim(self):
        rd = os.path.join(self.dir, "run")
        os.makedirs(rd)
        self.B.write_own({"python": "/py", "shim": "/lib/shim.py"}, rd, sign_policy({"file": self.key}), self.launch)
        with open(os.path.join(rd, "bin", "pot-sign")) as f:
            self.assertEqual(f.read(), '#!/bin/sh\nexec /py -I -S /lib/shim.py sign "$@"\n')

    def test_the_brokers_arguments(self):
        cfg = {"git": "/host/git"}
        launch = {**self.launch, "hostTools": {"ssh": os.path.join(self.dir, "ssh")}}
        open(os.path.join(self.dir, "ssh-keygen"), "w").close()
        os.chmod(os.path.join(self.dir, "ssh-keygen"), 0o755)
        ws = [{"path": "/w", "common": "/w/.git", "protected": []},
              {"path": "/c", "clone": "/state/clones/c", "common": "/c/.git", "protected": []}]
        a = self.B.sign_args(cfg, sign_policy({"file": "~/.ssh/agent_signing"}, workspace=ws), launch, program=None)
        self.assertEqual(a, ["--sign", "sign.sock", "--sign-git", "/host/git", "--keygen", os.path.join(self.dir, "ssh-keygen"),
                             "--sign-key", os.path.expanduser("~/.ssh/agent_signing"), "--run", RUN,
                             "--committer-name", NAME, "--committer-email", EMAIL, "--signed", "signed.jsonl",
                             "--repo", "/w/.git", "--repo", "/state/clones/c/.git"])
        # an agent-held key: its public key in the run directory (host-only), -U; the host's gpg.ssh.program first
        rd = os.path.join(self.dir, "rd")
        os.makedirs(rd)
        a = self.B.sign_args(cfg, sign_policy({"agent": True, "public": PUB}), launch, program="/bin/op-ssh-sign", rundir=rd)
        self.assertEqual(a[a.index("--keygen") + 1], "/bin/op-ssh-sign")
        self.assertEqual(a[a.index("--sign-key") + 1], "sign-key.pub")
        self.assertIn("--sign-agent", a)
        with open(os.path.join(rd, "sign-key.pub")) as f:
            self.assertEqual(f.read(), PUB + "\n")

    def test_seatbelt_allows_the_shim_and_the_socket(self):
        # review of PR #59, finding 8: what the profile allows of the run folder (sandbox-exec itself needs a Mac)
        import seatbelt
        rd = os.path.join(self.dir, "run")
        os.makedirs(rd)
        pol = sign_policy({"file": self.key}, rd)
        self.assertIn(os.path.join(rd, "sign.sock"), seatbelt.binding_sockets(pol, rd, self.launch))
        self.assertIn("bin", seatbelt.OWN_DIRS)     # the run reads and runs <run dir>/bin/pot-sign
        self.B.write_own({"python": "/py", "shim": "/lib/shim.py"}, rd, pol, self.launch)
        self.assertTrue(os.access(os.path.join(rd, "bin", "pot-sign"), os.X_OK))
        self.assertIn(f'program = "{rd}/bin/pot-sign"', self.B.gitconfig_text(self.launch, pol))
        for n in ("signed.jsonl", "sign-scratch", "sign-key.pub"):     # host-only: never in what the run reads
            self.assertNotIn(n, seatbelt.OWN_FILES + seatbelt.OWN_DIRS)

    def test_no_identity_stops_the_run(self):
        with self.assertRaisesRegex(self.B.Stop, "git.sign needs the host's user.name and user.email"):
            self.B.sign_args({"git": "g"}, sign_policy({"file": self.key}), {"git": {"name": NAME}}, program="/k")


class AfterEvent(unittest.TestCase):
    """pot.py: the run's after event gains `signed` (the ids its broker logged), and a commit counts as signed only
    when its id is there."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_without_git_sign_nothing_changes(self):
        import pot
        ev = {"commits": ["a" * 12], "unsigned": 1}
        pot.host_signed(self.dir, ev)
        self.assertEqual(ev, {"commits": ["a" * 12], "unsigned": 1})

    def test_signed_ids_and_the_unsigned_count(self):
        import pot
        with open(os.path.join(self.dir, "signed.jsonl"), "w") as f:
            f.write(json.dumps({"commit": "a" * 40, "time": "t"}) + "\n" + json.dumps({"commit": "c" * 40, "time": "t"}) + "\n")
        # b has a signature (gpgsig, or %G? not N) the host did not make: it is not credited
        ev = {"commits": ["a" * 12, "b" * 12], "commit_ids": ["a" * 40, "b" * 40], "unsigned": 0}
        pot.host_signed(self.dir, ev)
        self.assertEqual(ev["signed"], ["a" * 40, "c" * 40])
        self.assertEqual(ev["unsigned"], 1)
        self.assertNotIn("commit_ids", ev)      # the look's full ids are pot's, never logged
        ev = {"commits": [], "commit_ids": [], "unsigned": 0}
        os.unlink(os.path.join(self.dir, "signed.jsonl"))
        open(os.path.join(self.dir, "signed.jsonl"), "w").close()
        pot.host_signed(self.dir, ev)
        self.assertEqual(ev, {"commits": [], "unsigned": 0, "signed": []})

    def test_full_ids_are_compared(self):
        # review of PR #59, finding 7: a commit whose id only begins as a signed one's is not credited
        import pot
        with open(os.path.join(self.dir, "signed.jsonl"), "w") as f:
            f.write(json.dumps({"commit": "a" * 12 + "0" * 28, "time": "t"}) + "\n")
        ev = {"commits": ["a" * 12], "commit_ids": ["a" * 12 + "1" * 28], "unsigned": 0}
        pot.host_signed(self.dir, ev)
        self.assertEqual(ev["unsigned"], 1)
        # a look without full ids credits nothing
        ev = {"commits": ["a" * 12], "unsigned": 0}
        pot.host_signed(self.dir, ev)
        self.assertEqual(ev["unsigned"], 1)

    def test_the_in_place_look_gives_full_ids(self):
        import pins as P
        top = os.path.realpath(os.path.join(self.dir, "ws"))
        os.makedirs(top)
        git(top, "init", "-q", "-b", "main")
        git(top, "commit", "-q", "--no-gpg-sign", "--allow-empty", "-m", "base")
        cfg = {"git": GIT}
        old = {k: os.environ.get(k) for k in GENV if k.startswith("GIT_")}
        os.environ.update({k: v for k, v in GENV.items() if k.startswith("GIT_")})
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in old.items()])
        pins = P.Pins(top, os.path.join(top, ".git"), [], cfg)
        pins.scan()
        before = P.before_look(cfg, [pins])
        git(top, "commit", "-q", "--no-gpg-sign", "--allow-empty", "-m", "new")
        ev = {"commits": [], "unsigned": 0, "touches_host_run": [], "repo_kit_change": [], "new_git_metadata": []}
        P.look_after(cfg, {"workspace": [{"path": top, "common": os.path.join(top, ".git"), "protected": []}]}, before, ev, {}, {})
        self.assertEqual(ev["commit_ids"], [git(top, "rev-parse", "HEAD")])
        self.assertEqual(ev["commits"], [ev["commit_ids"][0][:12]])

    def test_a_link_is_not_read(self):
        import pot
        with open(os.path.join(self.dir, "elsewhere"), "w") as f:
            f.write(json.dumps({"commit": "a" * 40, "time": "t"}) + "\n")
        os.symlink(os.path.join(self.dir, "elsewhere"), os.path.join(self.dir, "signed.jsonl"))
        ev = {"commits": ["a" * 12], "unsigned": 1}
        pot.host_signed(self.dir, ev)
        self.assertEqual(ev["signed"], [])
        self.assertEqual(ev["unsigned"], 1)


class Record(unittest.TestCase):
    """runs/2's record (`pot runs ID --json`): `signed`, the ids the host's relay signed for the run, read live from the
    run folder's signed.jsonl while the run has no after event, then from its after event; absent without git.sign."""

    START = {"ev": "start", "run": RUN, "context": "work", "mode": "in-place", "argv": ["claude"], "time": "t"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def log(self, *lines, raw=b""):
        with open(os.path.join(self.dir, "signed.jsonl"), "wb") as f:
            f.write(b"".join(json.dumps({"commit": c, "time": "t"}).encode() + b"\n" for c in lines) + raw)

    def test_a_live_run_reads_its_log(self):
        import runs as R
        self.log("a" * 40, "b" * 40)
        rec = R.record(RUN, [self.START], lambda s: True, self.dir)
        self.assertEqual(rec["state"], "running")
        self.assertEqual(rec["signed"], ["a" * 40, "b" * 40])

    def test_a_partial_last_line_is_left_out(self):
        # the broker may be writing it as pot reads
        import runs as R
        self.log("a" * 40, raw=b'{"commit": "bbbb')
        self.assertEqual(R.record(RUN, [self.START], lambda s: True, self.dir)["signed"], ["a" * 40])

    def test_bound_with_nothing_signed_is_an_empty_list(self):
        import runs as R
        self.log()
        self.assertEqual(R.record(RUN, [self.START], lambda s: True, self.dir)["signed"], [])

    def test_an_ended_run_reads_its_after_event(self):
        import runs as R
        self.log("c" * 40)      # the log says otherwise: the after event, the host's final word, wins
        ev = [self.START, {"ev": "exit", "status": 0, "time": "t"},
              {"ev": "after", "by": "host", "commits": ["a" * 12], "unsigned": 0, "signed": ["a" * 40]}]
        self.assertEqual(R.record(RUN, ev, lambda s: False, self.dir)["signed"], ["a" * 40])

    def test_without_the_binding_it_is_absent(self):
        import runs as R
        self.assertNotIn("signed", R.record(RUN, [self.START], lambda s: True, self.dir))
        ev = [self.START, {"ev": "exit", "status": 0, "time": "t"}, {"ev": "after", "by": "host", "commits": [], "unsigned": 0}]
        self.assertNotIn("signed", R.record(RUN, ev, lambda s: False, self.dir))
        self.assertNotIn("signed", R.record(RUN, [self.START], lambda s: True))     # no run folder given

    def test_a_run_folder_reached_through_a_link_reads_its_log(self):
        # a state folder (or the run folder itself) that is a link: O_NOFOLLOW guards only the log's last component
        import runs as R
        self.log("a" * 40, "b" * 40)
        link = os.path.join(self.dir, "linked-run")
        os.symlink(self.dir, link)
        self.assertEqual(R.read_signed(link), ["a" * 40, "b" * 40])
        self.assertEqual(R.record(RUN, [self.START], lambda s: True, link)["signed"], ["a" * 40, "b" * 40])

    def test_a_log_that_is_a_link_is_never_followed(self):
        # the broker writes signed.jsonl itself (O_NOFOLLOW) and never as a link: one there is not the host's log, so
        # pot reads nothing through it (bound, nothing credited), however valid the file it names
        import runs as R
        with tempfile.TemporaryDirectory() as other:
            target = os.path.join(other, "elsewhere.jsonl")
            with open(target, "w") as f:
                f.write(json.dumps({"commit": "a" * 40, "time": "t"}) + "\n")
            os.symlink(target, os.path.join(self.dir, "signed.jsonl"))
            self.assertEqual(R.read_signed(self.dir), [])
            self.assertEqual(R.record(RUN, [self.START], lambda s: True, self.dir)["signed"], [])

    def test_the_text_view_counts_them(self):
        import pot
        rec = {"id": RUN, "signed": ["a" * 40, "b" * 40]}
        self.assertEqual(pot.signed_line(rec), f"signed     2 commits by the host (git.sign) · pot runs {RUN} --json")
        self.assertEqual(pot.signed_line({"id": RUN, "signed": []}), "signed     none yet by the host (git.sign)")
        self.assertIsNone(pot.signed_line({"id": RUN}))


if __name__ == "__main__":
    unittest.main()
