"""0.15.0, repository facts step 2, pot's side of a run: --params and pot exports on the command line, a recipe run's
start keys (export, params_digest, produces, subject), and check/1's writer at the run's end (check_fact, called by
after_event before it logs the after event, which then carries no_fact). The runs themselves are in tests/run.sh's
sibling section; these hold the same rules where no sandbox can start."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import types
import unittest
import unittest.mock

import compose as C
import facts as FX
import pot

ENV = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


def git(cwd, *args):
    r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, env={**os.environ, **ENV})
    if r.returncode:
        raise AssertionError(f"git {' '.join(args)}: {r.stderr}")
    return r.stdout.strip()


class Parse(unittest.TestCase):
    root = {"contexts": {"work": {}, "dispatch": {"mode": "clone"}}}

    def test_params_goes_with_recipe(self):
        with self.assertRaises(pot.Usage) as e:
            pot.parse(["dispatch", "--params", "{}", "agent"], self.root)
        self.assertEqual(str(e.exception), "--params JSON goes with --recipe NAME")

    def test_params_with_recipe(self):
        _, _, flags, cmd = pot.parse(["dispatch", "--recipe", "gate", "--params", '{"a":1}'], self.root)
        self.assertEqual((flags["recipe"], flags["params"], cmd), ("gate", '{"a":1}', []))

    def test_exports_forms(self):
        verb, _, flags, _ = pot.parse(["exports", "--json"], self.root)
        self.assertEqual((verb, flags.get("json")), ("exports", True))
        verb, _, flags, _ = pot.parse(["exports", "--argv", "gate", "--params", "{}"], self.root)
        self.assertEqual((verb, flags["argv"], flags["params"]), ("exports", "gate", "{}"))
        _, _, flags, _ = pot.parse(["exports", "--argv=gate", "--params={}"], self.root)
        self.assertEqual((flags["argv"], flags["params"]), ("gate", "{}"))
        with self.assertRaises(pot.Usage) as e:
            pot.parse(["exports", "--params", "{}"], self.root)
        self.assertEqual(str(e.exception), "--params JSON goes with --recipe NAME (pot exports --argv NAME --params JSON)")

    def test_exports_is_a_verb(self):
        self.assertIn("exports", C.VERBS)

    def test_params_too_deep(self):
        with self.assertRaises(C.Refusal):
            pot.parse_params({"params": "[" * 200000}, "dispatch")

    def test_params_not_json(self):
        with self.assertRaises(C.Refusal) as e:
            pot.parse_params({"params": "{nope"}, "dispatch")
        self.assertEqual((e.exception.message, e.exception.status),
                         ('pot (dispatch): --params is a JSON object of the recipe\'s params ({"name": value, …})', 2))


class Exports(unittest.TestCase):
    """pot exports' forms and refusals (its output, from a real bundle, is in tests/run.sh's sibling section)."""

    def setUp(self):
        self.host = types.SimpleNamespace(git="git", machine="hostx", root={}, home="/h")

    def test_usage(self):
        for flags, cmd in (({}, []), ({"json": True, "argv": "x"}, []), ({"json": True}, ["extra"])):
            with self.assertRaises(pot.Usage) as e:
                pot.exports_cmd(self.host, flags, cmd)
            self.assertEqual(str(e.exception), "pot exports --json, or pot exports --argv NAME [--params JSON]")

    def test_outside_a_repository(self):
        d = tempfile.mkdtemp()
        was = os.getcwd()
        try:
            os.chdir(d)
            with self.assertRaises(C.Refusal) as e:
                pot.exports_cmd(self.host, {"json": True}, [])
        finally:
            os.chdir(was)
            os.rmdir(d)
        self.assertEqual(e.exception.status, 2)
        self.assertTrue(e.exception.message.startswith("pot (exports): ")
                        and e.exception.message.endswith(" is not inside a git repository"), e.exception.message)

    def test_inside_a_run(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "policy.json")
        with open(p, "w") as f:
            json.dump({"context": "work"}, f)
        with unittest.mock.patch.object(pot, "inside_run", return_value=True), \
                unittest.mock.patch.object(pot, "inside_policy", return_value=p):
            with self.assertRaises(C.Refusal) as e:
                pot.inner({}, "exports", {"json": True}, [])
        os.remove(p)
        os.rmdir(d)
        self.assertEqual((e.exception.message, e.exception.status),
                         ("pot exports runs on the host: it builds the repository's kits", 2))


class Repo(unittest.TestCase):
    """A source repository, a clone of it at its base, a run folder with the clone's staging, as a dispatch leaves them."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.src = os.path.join(self.tmp, "src")
        os.makedirs(self.src)
        git(self.src, "init", "-q", "-b", "main")
        git(self.src, "config", "user.name", "t")
        git(self.src, "config", "user.email", "t@example.com")
        git(self.src, "config", "commit.gpgsign", "false")
        with open(os.path.join(self.src, "a"), "w") as f:
            f.write("a\n")
        git(self.src, "add", "a")
        git(self.src, "commit", "-q", "-m", "one")
        self.base = git(self.src, "rev-parse", "HEAD")
        self.tree = git(self.src, "rev-parse", "HEAD^{tree}")
        self.rundir = os.path.join(self.tmp, "runs", "5e1a")
        os.makedirs(self.rundir)
        with open(os.path.join(self.rundir, "status"), "w") as f:
            f.write("0")        # bubblewrap's and Seatbelt's: the command ran
        self.clone = os.path.join(self.rundir, "clone")
        git(self.tmp, "clone", "-q", self.src, self.clone)
        self.host = types.SimpleNamespace(git="git", machine="hostx", home="/h",
                                          root={"backends": {k: {"kind": k} for k in ("bwrap", "seatbelt", "container", "msb")}})
        self.cinfo = {"base": self.base, "branch": "main", "path": self.clone, "source": self.src}
        self.plan = {"argv": ["nk-gate", "--mode", "pass"], "kit": "scions.nkp", "export": "gate",
                     "values": {"mode": "pass"}, "params_digest": C.params_digest({"mode": "pass"}), "produces": "check/1"}
        self.env = dict(os.environ)
        os.environ.update(ENV)
        for k in [k for k in os.environ if k.startswith(("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))]:
            del os.environ[k]       # the caller's git config (tests/run.sh sets some) never reaches these repositories

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)
        subprocess.run(["rm", "-rf", "--", self.tmp], check=True)

    def stage(self, head):
        """The backend's staging: the run's HEAD as refs/pot/head (bwrap's stage, msblook's)."""
        sd = os.path.join(self.rundir, "staging", "top.git")
        git(self.tmp, "init", "-q", "--bare", sd)
        git(self.clone, "push", "-q", sd, f"{head}:refs/pot/head")

    def start(self):
        sev = {"ev": "start", "time": "2026-12-24T10:02:11"}
        sev.update(pot.recipe_start_keys(self.host, self.plan, self.cinfo))
        return sev

    def note(self):
        r = subprocess.run(["git", "-C", self.src, "notes", "--ref", FX.NOTES_REF, "show", self.tree],
                           capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else None


class StartKeys(Repo):
    def test_replace_refs_never_choose_the_tree(self):
        empty = git(self.src, "hash-object", "-w", "-t", "tree", "/dev/null")    # the empty tree
        other = git(self.src, "commit-tree", empty, "-m", "other")
        git(self.src, "replace", self.base, other)
        self.assertEqual(self.start()["subject"]["tree"], self.tree)

    def test_a_producing_recipe(self):
        self.assertEqual(self.start(), {"ev": "start", "time": "2026-12-24T10:02:11", "export": "gate",
                                        "params_digest": self.plan["params_digest"], "produces": "check/1",
                                        "subject": {"commit": self.base, "tree": self.tree}})

    def test_a_recipe_that_produces_nothing(self):
        self.plan["produces"] = None
        self.assertEqual(pot.recipe_start_keys(self.host, self.plan, self.cinfo),
                         {"export": "gate", "params_digest": self.plan["params_digest"]})

    def test_not_a_recipe(self):
        self.assertEqual(pot.recipe_start_keys(self.host, None, self.cinfo), {})


class CheckFact(Repo):
    def fact(self, status=0, interrupted=False, backend="bwrap"):
        xev = {"ev": "exit", "status": status, "time": "2026-12-24T10:03:40"}
        sev = {**self.start(), "backend": backend}
        return pot.check_fact(self.host, self.rundir, "5e1a", self.plan, self.cinfo, sev, xev, interrupted)

    def test_a_pass_is_one_line_on_the_base_tree_in_the_source(self):
        self.stage(self.base)
        self.assertEqual(self.fact()({}), {})
        line = json.loads(self.note())
        self.assertEqual(line["outcome"], "pass")
        self.assertEqual((line["export"], line["kit"], line["run"], line["host"], line["exit"]),
                         ("gate", "scions.nkp", "5e1a", "hostx", 0))
        self.assertEqual(line["params_digest"], self.plan["params_digest"])
        self.assertEqual(line["started_at"], pot.utc_of("2026-12-24T10:02:11"))
        self.assertTrue(line["ended_at"].endswith("Z"))
        # never the clone's
        r = subprocess.run(["git", "-C", self.clone, "rev-parse", "--verify", "-q", FX.NOTES_REF], capture_output=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("(pass), run 5e1a on hostx", git(self.src, "log", "-1", "--format=%s", FX.NOTES_REF))

    def test_a_fail_appends(self):
        self.stage(self.base)
        self.fact()({})
        self.assertEqual(self.fact(status=7)({}), {})
        lines = [json.loads(x) for x in self.note().splitlines()]
        self.assertEqual([(x["outcome"], x["exit"]) for x in lines], [("pass", 0), ("fail", 7)])

    def test_head_moved(self):
        git(self.clone, "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "--allow-empty", "-m", "moved")
        self.stage("HEAD")
        self.assertEqual(self.fact()({}), {"no_fact": "head moved"})
        self.assertIsNone(self.note())

    def test_interrupted(self):
        self.stage(self.base)
        self.assertEqual(self.fact(status=129, interrupted=True)({}), {"no_fact": "interrupted"})
        self.assertIsNone(self.note())

    def test_no_staging(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.fact()({"fetch_failed": "x"}), {"no_fact": "write failed"})
        self.assertIn("pot: run 5e1a: no check/1 note: the run's staging failed", err.getvalue())
        self.assertIsNone(self.note())

    def test_msb_cannot_tell_its_head(self):
        # msb's bundle (HEAD --branches --not BASE) leaves HEAD out when the base holds it: no line, ever, there
        self.stage(self.base)
        self.assertEqual(self.fact(backend="msb")({}), {"no_fact": "head unknown"})
        self.assertIsNone(self.note())

    def test_the_kind_comes_from_the_root(self):
        self.host.root = {"backends": {"vm": {"kind": "msb"}, "bubblewrap": {"kind": "bwrap"}}}
        self.stage(self.base)
        self.assertEqual(self.fact(backend="vm")({}), {"no_fact": "head unknown"})
        self.assertEqual(self.fact(backend="bubblewrap")({}), {})

    def test_the_container_engine_failed(self):
        self.stage(self.base)
        self.assertEqual(self.fact(status=125, backend="container")({}), {"no_fact": "not started"})
        # 125 is a command's own exit under another backend
        self.assertEqual(self.fact(status=125, backend="bwrap")({}), {})

    def test_a_command_that_could_not_run(self):
        self.stage(self.base)
        for s in (126, 127):
            self.assertEqual(self.fact(status=s)({}), {"no_fact": "not started"})
        self.assertIsNone(self.note())

    def test_the_container_writes_status_only_once_its_engine_ran(self):
        # a refusal before the engine (exit 1, no status file) is no verdict
        os.remove(os.path.join(self.rundir, "status"))
        self.stage(self.base)
        self.assertEqual(self.fact(status=1, backend="container")({}), {"no_fact": "not started"})
        self.assertIsNone(self.note())

    def test_submodules_missing(self):
        self.stage(self.base)
        self.cinfo["missing"] = ["mid/inner"]
        self.assertEqual(self.fact()({}), {"no_fact": "submodules missing"})
        self.assertIsNone(self.note())

    def test_a_submodule_whose_staging_failed(self):
        # a commit in a shallow submodule: bwrap's stage refuses it
        self.stage(self.base)
        with contextlib.redirect_stderr(io.StringIO()) as e:
            self.assertEqual(self.fact()({"fetch_failed": "a/b HEAD: warning: rejected refs/pot/head because shallow "
                                                          "roots are not allowed to be updated"}), {"no_fact": "write failed"})
        self.assertIn("the run's staging failed (a/b HEAD: ", e.getvalue())
        self.assertIsNone(self.note())

    def test_a_backend_the_root_does_not_name(self):
        self.stage(self.base)
        self.assertEqual(self.fact(backend="nosuch")({}), {"no_fact": "head unknown"})

    def test_a_backend_that_never_started_the_command(self):
        os.remove(os.path.join(self.rundir, "status"))
        self.stage(self.base)
        for b in ("bwrap", "seatbelt"):
            self.assertEqual(self.fact(status=1, backend=b)({}), {"no_fact": "not started"})
        self.assertIsNone(self.note())

    def test_interrupted_by_a_signal_or_a_ctrl_c(self):
        relay = types.SimpleNamespace(sent={1})
        self.assertTrue(pot.interrupted_run(relay, [], 0))
        self.assertTrue(pot.interrupted_run(None, [2], 0))
        for s in (129, 130, 131, 137, 143):
            self.assertTrue(pot.interrupted_run(None, [], s))
        self.assertFalse(pot.interrupted_run(types.SimpleNamespace(sent=set()), [], 7))

    def test_bwrap_stages_head_always(self):
        # an empty staging under bwrap: an unborn or orphan HEAD, which ls-remote does not list
        git(self.tmp, "init", "-q", "--bare", os.path.join(self.rundir, "staging", "top.git"))
        self.assertEqual(self.fact()({}), {"no_fact": "head moved"})
        self.assertIsNone(self.note())

    def test_a_side_branch_that_failed_to_stage(self):
        # any staging failure: what the run left is not known whole, so no line (lead's review, 0.15.1)
        self.stage(self.base)
        with contextlib.redirect_stderr(io.StringIO()) as e:
            self.assertEqual(self.fact()({"fetch_failed": "refs/heads/side: error"}), {"no_fact": "write failed"})
        self.assertIn("the run's staging failed (refs/heads/side: error)", e.getvalue())
        self.assertIsNone(self.note())

    def test_a_host_look_that_failed_after_head_was_staged(self):
        self.stage(self.base)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.fact()({"fetch_failed": "the host's look failed (OSError: gone)"}),
                         {"no_fact": "write failed"})
        self.assertIsNone(self.note())

    def test_write_failed(self):
        self.stage(self.base)
        git(self.src, "config", "commit.gpgsign", "true")
        git(self.src, "config", "gpg.format", "ssh")
        git(self.src, "config", "user.signingkey", os.path.join(self.tmp, "no-such-key"))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.fact()({}), {"no_fact": "write failed"})
        self.assertIn("pot: run 5e1a: no check/1 note: ", err.getvalue())
        self.assertIsNone(self.note())


class AfterEvent(Repo):
    """after_event calls the fact before it logs the after event, so no_fact is in the logged line."""

    def backend(self, ev):
        p = os.path.join(self.tmp, "backend")
        with open(p, "w") as f:
            f.write("#!/bin/sh\ncat <<'EOF'\n" + json.dumps(ev) + "\nEOF\n")
        os.chmod(p, 0o755)
        return p

    def test_no_fact_is_logged_on_the_after_event(self):
        b = self.backend({"ev": "after", "by": "host", "commits": []})
        seen = []

        def fact(ev):
            seen.append(os.path.exists(os.path.join(self.rundir, "log.jsonl")))
            return {"no_fact": "head moved"}
        ev = pot.after_event(b, self.rundir, fact=fact)
        self.assertEqual(ev["no_fact"], "head moved")
        self.assertEqual(seen, [False])
        with open(os.path.join(self.rundir, "log.jsonl")) as f:
            logged = [json.loads(x) for x in f]
        self.assertEqual(logged[-1]["no_fact"], "head moved")

    def test_a_writer_that_breaks_still_logs_the_after_event(self):
        b = self.backend({"ev": "after", "by": "host", "commits": []})

        def fact(ev):
            raise OSError("boom")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            pot.after_event(b, self.rundir, fact=fact)
        with open(os.path.join(self.rundir, "log.jsonl")) as f:
            self.assertEqual(json.loads(f.readlines()[-1])["no_fact"], "write failed")
        self.assertIn("no check/1 note", err.getvalue())

    def test_a_recovered_after_of_a_producing_run(self):
        f = pot.recovered_fact([{"ev": "start", "produces": "check/1"}, {"ev": "exit", "status": 0}])
        self.assertEqual(f({}), {"no_fact": "write failed"})
        self.assertIsNone(pot.recovered_fact([{"ev": "start"}]))

    def test_a_note_written_logs_no_no_fact(self):
        b = self.backend({"ev": "after", "by": "host", "commits": []})
        pot.after_event(b, self.rundir, fact=lambda ev: {})
        with open(os.path.join(self.rundir, "log.jsonl")) as f:
            self.assertNotIn("no_fact", json.loads(f.readlines()[-1]))


if __name__ == "__main__":
    unittest.main()
