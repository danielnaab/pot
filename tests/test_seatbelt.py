"""The Seatbelt backend's pure parts (core/seatbelt.py): its links never go through a planted link (P3),
where a ~/ entry lands, the run's folder in the command's arguments, and the profile's parameters. Runs on any
system: sandbox-exec itself is tested by tests/run.sh on macOS (pot_seatbelt)."""
import json
import os
import sys
import tempfile
import unittest

import seatbelt as S


class Links(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.d, ignore_errors=True))

    def test_link_is_made_and_remade(self):
        made = []
        S.link(self.d, "a/b", "/nix/store/x", made)
        self.assertEqual(os.readlink(os.path.join(self.d, "a/b")), "/nix/store/x")
        S.link(self.d, "a/b", "/nix/store/y", made)          # a link from an earlier run is replaced
        self.assertEqual(os.readlink(os.path.join(self.d, "a/b")), "/nix/store/y")

    def test_never_through_a_planted_link(self):
        outside = tempfile.mkdtemp()
        self.addCleanup(lambda: os.rmdir(outside))
        os.symlink(outside, os.path.join(self.d, "projects"))     # what an earlier run could leave in its state
        with self.assertRaisesRegex(S.Stop, "is a symbolic link in the run's state"):
            S.link(self.d, "projects/m/MEMORY.md", "/x", [])
        self.assertEqual(os.listdir(outside), [])

    def test_a_real_entry_is_not_removed(self):
        os.mkdir(os.path.join(self.d, "skills"))
        with self.assertRaisesRegex(S.Stop, "is a folder of the run's state"):
            S.link(self.d, "skills", "/x", [])


class Place(unittest.TestCase):
    POLICY = {"mounts": {"state": [{"at": "~/.claude", "dir": "/s/claude"}, {"at": "~/.claude/x", "dir": "/s/x"}]}}

    def test_in_a_state_directory(self):
        self.assertEqual(S.place(self.POLICY, "/home/u", "/r/home", "~/.claude/settings.json"), (S.real("/s/claude"), "settings.json"))

    def test_a_nested_state_is_in_the_outer_one(self):
        self.assertEqual(S.place(self.POLICY, "/home/u", "/r/home", "~/.claude/x"), (S.real("/s/claude"), "x"))

    def test_else_in_home(self):
        self.assertEqual(S.place(self.POLICY, "/home/u", "/r/home", "~/.gitconfig"), ("/r/home", ".gitconfig"))


class Argv(unittest.TestCase):
    def test_run_folder(self):
        pol = {"mounts": {"run": "/st/runs/ab12"}}
        self.assertEqual(S.run_argv(pol, {"argv": ["claude", "--mcp-config", "/run/pot/mcp.json", "/run/potx", "-x"]}),
                         ["claude", "--mcp-config", "/st/runs/ab12/mcp.json", "/run/potx", "-x"])


class Profile(unittest.TestCase):
    def test_paths_are_parameters(self):
        p = S.Profile()
        p.paths("allow file-read*", "subpath", ['/a "b") (allow default', "/c"])
        t = p.text()
        self.assertNotIn("allow default", t.split(S.BASE, 1)[1])     # a name never adds a rule
        self.assertEqual(p.params, ['-DP0=/a "b") (allow default', "-DP1=/c"])
        self.assertIn('(subpath (param "P0"))', t)

    def test_process_info_is_denied_but_its_own(self):
        # (deny default) does not cover process-info*: denied explicitly, then its own allowed (ProcessInfo runs it)
        self.assertLess(S.BASE.index("(deny process-info*)"), S.BASE.index("(allow process-info* (target same-sandbox))"))

    def test_store_paths_are_checked(self):
        with self.assertRaisesRegex(S.Stop, "not a store path"):
            S.store_rules(S.Profile(), ['/nix/store/x") (allow default'])


class FixRound4(unittest.TestCase):
    def test_git_profile_denies(self):
        # F1: the clone's git gets the run profile's last denies
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        clos = os.path.join(d, "closure")
        open(clos, "w").write("/nix/store/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-git\n")
        os.makedirs(os.path.join(d, "clone"))
        argv = S.sandboxed_git({"gitClosure": clos, "env": "/usr/bin/env", "git": "/nix/store/x-git/bin/git",
                                "python": "/nix/store/x-py/bin/python3"}, d, os.path.join(d, "clone"), ["status"])
        prof = open(os.path.join(d, "git.sb")).read()
        self.assertIn("(deny system-fcntl (fcntl-command 80 110))", prof)
        self.assertRegex(prof, r"\(deny file-ioctl \(ioctl-command [0-9]+\)\)")
        self.assertLess(prof.index("(allow file-read* (subpath (param \"CLONE\")))"), prof.index("(deny file-ioctl"))
        # a new session; stdin from /dev/null, except for upload-pack, which speaks on it
        self.assertEqual(argv[:3], ["/nix/store/x-py/bin/python3", "-I", "-S"])
        self.assertIn("os.setsid()", argv[4])
        self.assertEqual(argv[5], "1")
        up = S.sandboxed_git({"gitClosure": clos, "env": "/usr/bin/env", "git": "/g", "python": "/p"}, d,
                             os.path.join(d, "clone"), ["upload-pack", "--strict", "/clone/.git"])
        self.assertEqual(up[5], "0")

    def test_a_stale_git_profile_is_rewritten(self):
        # a run folder from v0.13.0 or earlier keeps a git.sb without (deny process-info*): a later look (pot review)
        # writes this pot's profile over it, never runs the old one
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        clos = os.path.join(d, "closure")
        open(clos, "w").write("/nix/store/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-git\n")
        os.makedirs(os.path.join(d, "clone"))
        cfg = {"gitClosure": clos, "env": "/usr/bin/env", "git": "/g", "python": "/p"}
        S.sandboxed_git(cfg, d, os.path.join(d, "clone"), ["status"])
        prof = os.path.join(d, "git.sb")
        fresh, params = open(prof).read(), open(prof + ".params").read()
        open(prof, "w").write(fresh.replace("(deny process-info*)\n", ""))      # v0.13.0's
        open(prof + ".params", "w").write("[]")
        argv = S.sandboxed_git(cfg, d, os.path.join(d, "clone"), ["status"])
        self.assertEqual(open(prof).read(), fresh)
        self.assertEqual(open(prof + ".params").read(), params)
        self.assertIn("(deny process-info*)", open(prof).read())
        at = argv.index(S.real(prof)) + 1
        self.assertEqual(argv[at:at + len(json.loads(params))], json.loads(params))    # the new parameters, too

    def git_look(self):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        clos = os.path.join(d, "closure")
        open(clos, "w").write("/nix/store/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-git\n")
        os.makedirs(os.path.join(d, "clone"))
        cfg = {"gitClosure": clos, "env": "/usr/bin/env", "git": "/g", "python": "/p"}
        return d, lambda: S.sandboxed_git(cfg, d, os.path.join(d, "clone"), ["status"])

    def test_a_planted_temp_name_never_reaches_the_profile(self):
        # N1: a git.sb.new left in the run's folder (here a link to a file outside) is never written through
        d, look = self.git_look()
        outside = os.path.join(d, "outside")
        open(outside, "w").write("keep\n")
        for n in ("git.sb.new", "git.sb.params.new"):
            os.symlink(outside, os.path.join(d, n))
        look()
        self.assertEqual(open(outside).read(), "keep\n")
        self.assertIn("(deny process-info*)", open(os.path.join(d, "git.sb")).read())

    def test_two_interleaved_rewrites_leave_a_whole_profile(self):
        # N1: two looks at one run folder (pot review while the run's end stages), both rewriting: each writes its own
        # temporary file, so neither truncates the other's nor fails its rename, and none is left behind
        d, look = self.git_look()
        look()
        prof = os.path.join(d, "git.sb")
        fresh = open(prof).read()
        real_replace, inner = os.replace, []

        def replace(a, b):
            if not inner:
                inner.append(1)
                for f in (prof, prof + ".params"):
                    open(f, "w").write("stale")
                look()                       # the second look, between the first's write and its rename
            real_replace(a, b)
        for f in (prof, prof + ".params"):
            open(f, "w").write("stale")
        os.replace = replace
        try:
            look()
        finally:
            os.replace = real_replace
        self.assertEqual(open(prof).read(), fresh)
        self.assertEqual(sorted(os.listdir(d)), ["clone", "closure", "git.sb", "git.sb.params", "gittmp"])

    def test_leftovers(self):
        # F2/F3: Seatbelt says which processes are the run's; TMPDIR only from the environment, never argv
        rd, tmp = "/st/runs/ab12", "/st/runs/ab12/tmp"
        plain = {10: "sleep 600", 11: "sleep 600", 12: f"grep TMPDIR={tmp}/ x", 13: "vim", 99: "pot"}
        withenv = {10: "sleep 600", 11: f"sleep 600 TMPDIR={tmp}/ HOME=/x", 12: f"grep TMPDIR={tmp}/ x PATH=/bin",
                   13: "vim HOME=/u", 99: f"pot TMPDIR={tmp}/"}
        ps = lambda env: withenv if env else plain    # noqa: E731

        def check(pid, op=None, path=None):
            sandboxed = {10: 1, 11: 0, 12: 0, 13: 1, 99: 1}[pid]
            if op is None:
                return sandboxed
            self.assertEqual(op, "file-read-data")
            self.assertIn(path, (rd + "/policy.json", rd + "/launch.json"))
            if path.endswith("launch.json"):
                return 1                              # no run's profile reads launch.json
            return 0 if pid in (10, 99) else 1        # 13: another run's (or another sandbox's) profile
        self.assertEqual(S.leftovers(rd, tmp, check, ps, me=99), [10, 11])
        self.assertEqual(S.leftovers(rd, tmp, None, ps, me=99), [11])      # no sandbox_check: the fallback alone

    def test_leftovers_v2202_a_broad_profile_is_not_the_run(self):
        # v2.20.2: a stock macOS profile that may read the user's folders reads policy.json AND launch.json (neagent,
        # rapportd, secd …); v2.20.0-v2.20.1 counted it as the run's and signalled it at every run's end
        rd, tmp = "/st/runs/ab12", "/st/runs/ab12/tmp"
        plain = {10: "sleep 600", 20: "neagent", 99: "pot"}
        ps = lambda env: plain    # noqa: E731

        def check(pid, op=None, path=None):
            if op is None:
                return 1                              # all sandboxed
            if pid == 20:
                return 0                              # broad: reads both
            return 1 if path.endswith("launch.json") else 0
        self.assertEqual(S.leftovers(rd, tmp, check, ps, me=99), [10])

    def test_leftovers_v2202_never_older_than_the_run(self):
        # v2.20.2: with since (the run's start), a process that started before it is never the run's, whatever matched
        rd, tmp = "/st/runs/ab12", "/st/runs/ab12/tmp"
        plain = {10: "sleep 600", 11: "sleep 600", 12: "sleep 600", 99: "pot"}
        withenv = {10: "sleep 600", 11: f"sleep 600 TMPDIR={tmp}/", 12: "sleep 600", 99: "pot"}
        ps = lambda env: withenv if env else plain    # noqa: E731

        def check(pid, op=None, path=None):
            if op is None:
                return 1 if pid in (10, 12) else 0
            return 1 if path.endswith("launch.json") else 0
        starts = lambda: {10: 1000.0, 11: 999.0, 12: 1000.0}    # noqa: E731  (12: the run's first second)
        self.assertEqual(S.leftovers(rd, tmp, check, ps, me=99), [10, 11, 12])
        self.assertEqual(S.leftovers(rd, tmp, check, ps, me=99, since=1000.4, starts=starts), [10, 12])
        self.assertEqual(S.leftovers(rd, tmp, check, ps, me=99, since=1001.0, starts=starts), [])
        # a process with no start (gone between the two ps) is not signalled
        self.assertEqual(S.leftovers(rd, tmp, check, ps, me=99, since=0, starts=lambda: {10: 5.0}), [10])

    @unittest.skipUnless(os.uname().sysname == "Darwin", "macOS's /bin/ps")
    def test_ps_starts_v2202(self):
        import time
        try:
            st = S.ps_starts()
        except OSError:
            self.skipTest("no /bin/ps to run (nix's build sandbox)")
        self.assertLessEqual(st[os.getpid()], time.time())
        self.assertGreater(st[os.getpid()], time.time() - 3600)

    @unittest.skipUnless(os.uname().sysname == "Darwin", "sandbox_check(2) is macOS's")
    def test_sandbox_check_answers_for_a_path(self):
        # v2.19.2: the real call, which test_leftovers stubs. Its path is a variadic argument; passed as a fixed one
        # (on arm64, in a register) every path check came back -1 (EINVAL), and F2 found nothing
        # (sandboxed or not: nix's builder on macOS is itself under Seatbelt)
        check = S.sandbox_checker()
        self.assertIn(check(os.getpid()), (0, 1))
        self.assertEqual(check(os.getpid(), "file-read-data", os.path.realpath(__file__)), 0)   # it reads itself

    def test_link_folders_are_kept(self):
        # F4: the folders made on the way to a link are kept with it
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        os.makedirs(os.path.join(d, "a"))
        made = []
        S.link(d, "a/b/c/x", "/nix/store/y", made)
        self.assertEqual(made, [os.path.join(d, "a/b"), os.path.join(d, "a/b/c"), os.path.join(d, "a/b/c/x")])


# What a sandboxed process reads of another process (PROBE PID): for each of KERN_PROCARGS2 and KERN_PROCARGS, the
# sysctl's result, its errno and whether the markers are in what it returned (never the buffer itself: it holds the
# process's environment), then proc_listpids and proc_pidpath's results.
PROBE = r'''
import ctypes, ctypes.util, json, sys
libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
pid, marks, out = int(sys.argv[1]), [m.encode() for m in sys.argv[2:]], {}
for name, mib in (("procargs2", (1, 49, pid)), ("procargs", (1, 38, pid))):
    m = (ctypes.c_int * 3)(*mib); size = ctypes.c_size_t(1 << 18); buf = ctypes.create_string_buffer(1 << 18)
    ctypes.set_errno(0)
    rc = libc.sysctl(m, 3, buf, ctypes.byref(size), None, 0)
    got = buf.raw[:size.value] if rc == 0 else b""
    out[name] = [rc, ctypes.get_errno(), [mk in got for mk in marks]]
path = ctypes.create_string_buffer(4096)
ctypes.set_errno(0)
out["pidpath"] = [libc.proc_pidpath(pid, path, 4096), ctypes.get_errno()]
print(json.dumps(out))
'''
# A harmless argument and variable of the process the test starts: what a leak would show
ARG_MARK, ENV_MARK = "pot-procargs-arg-5c1e", "pot-procargs-env-9b7d"


@unittest.skipUnless(os.uname().sysname == "Darwin", "sandbox-exec is macOS's")
class ProcessInfo(unittest.TestCase):
    """A run reads nothing of a process outside it: `(deny default)` does not cover process-info*, so BASE denies it
    (KERN_PROCARGS2 is a process's arguments and environment). v0.1.0 to v0.13.0 only allowed its own."""

    def setUp(self):
        import subprocess
        try:
            ok = subprocess.run(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"],
                                capture_output=True).returncode == 0
        except OSError:
            ok = False
        if not ok:
            self.skipTest("sandbox-exec can't apply a profile here (nix's build sandbox is itself Seatbelt); "
                          "tests/run.sh's pot_seatbelt covers it")
        if not os.path.realpath(sys.executable).startswith("/nix/store/"):
            # the store stands in for python's closure; a Homebrew or Command Line Tools python reaches files (its
            # links, /opt/homebrew/opt/…) that a run's closure never holds
            self.skipTest(f"python is not from the nix store ({sys.executable}): run it with a nix python")
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.d, ignore_errors=True))

    def outside(self):
        import subprocess
        p = subprocess.Popen([sys.executable, "-I", "-S", "-c", "import time; time.sleep(60)", ARG_MARK],
                             env={"POT_TEST_MARK": ENV_MARK}, stdin=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p.pid

    def sandboxed(self, code, *args):
        """CODE in python under BASE, with python's files readable and runnable (as a run's closure is: the store
        stands in for python's closure)"""
        import subprocess
        prof = S.Profile()
        prof.paths("allow file-read* process-exec", "subpath", ["/nix/store"])
        with open(os.path.join(self.d, "p.sb"), "w") as f:
            f.write(prof.text())
        r = subprocess.run(["/usr/bin/sandbox-exec", "-f", os.path.join(self.d, "p.sb"), *prof.params,
                            sys.executable, "-I", "-S", "-c", code, *args], capture_output=True, text=True, timeout=60,
                           env={"PATH": "/usr/bin:/bin"})
        if "sandbox_apply: Operation not permitted" in r.stderr:
            # a process already under a profile that denies by default (nix's builder, here and on most Macs) can't
            # apply another
            self.skipTest("sandbox-exec can't apply pot's profile here (already sandboxed); tests/run.sh's "
                          "pot_seatbelt covers it")
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_another_process_s_arguments_and_environment_are_not_read(self):
        out = self.sandboxed(PROBE, str(self.outside()), ARG_MARK, ENV_MARK)
        for name in ("procargs2", "procargs"):
            rc, errno, found = out[name]
            self.assertEqual(found, [False, False], f"{name}: an outside process's arguments or environment were read")
            self.assertEqual((rc, errno), (-1, 1), name)                          # EPERM
        self.assertEqual(out["pidpath"], [0, 1])                                  # nor its program's path

    def test_its_own_processes_are_still_read(self):
        # the run's own child: process-info for the same sandbox stays allowed (ps, a Node pty, a supervisor)
        code = ("import subprocess, sys\n"
                "p = subprocess.Popen([sys.executable, '-I', '-S', '-c', 'import time; time.sleep(60)', sys.argv[1]])\n"
                "sys.argv[1:] = [str(p.pid), sys.argv[1]]\n"
                "try:\n"
                f"    exec({PROBE!r}, {{}})\n"
                "finally:\n"
                "    p.kill(); p.wait()\n")
        out = self.sandboxed(code, ARG_MARK)
        self.assertEqual(out["procargs2"][:2], [0, 0])
        self.assertEqual(out["procargs2"][2], [True])
        self.assertGreater(out["pidpath"][0], 0)


if __name__ == "__main__":
    unittest.main()


class Readme(unittest.TestCase):
    """The run's README says what pot explain and the startup line say of its workspace: a clone is a writable scratch
    clone whatever the access, the person's checkout is not in the run, and (read) its siblings run read and a clone
    that left nothing is discarded (bubblewrap's README, and Seatbelt's, built on it)."""

    def readmes(self, context):
        import compose as C
        from test_compose import inp, root
        r = root(contexts={"reviewer": {"extends": "dispatch", "access": "read"}})
        p, _ = C.compose(inp(r=r, context=context))
        return S.B.readme(p, {}), S.readme(p, {}, "/rd", "/rh")

    def test_clone_write(self):
        for t in self.readmes("dispatch"):
            self.assertIn("context `dispatch`, access `write` (scratch clone).", t)
            self.assertIn("- The workspace is a scratch clone, writable; your checkout is not in this run. Its commits\n"
                          "  come back for the person to review on the host (`pot review`); no branch of the checkout\n"
                          "  moves until they fetch them.\n", t)
            self.assertNotIn("siblings run read", t)

    def test_clone_read(self):
        for t in self.readmes("reviewer"):
            self.assertIn("context `reviewer`, access `read` (scratch clone).", t)
            self.assertIn("- The workspace is a scratch clone, writable: access `read` does not make it read-only, and\n"
                          "  your checkout is not in this run. Siblings run read, and the clone is discarded at the end\n"
                          "  if it left nothing; what it left comes back for the person to review on the host (`pot\n"
                          "  review`), and no branch of the checkout moves until they fetch it.\n", t)

    def test_in_place(self):
        for ctx in ("work", "inspect"):
            for t in self.readmes(ctx):
                self.assertNotIn("clone", t.split("On macOS")[0])
                self.assertRegex(t, rf"context `{ctx}`, access `(write|read)`\.\n")
