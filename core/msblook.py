"""pot: the host's look at a clone run, for the msb backend (a microVM per run).

    python3 -I -S msblook.py GIT RUNDIR

bwrap.py's own `clone_after`, run for each clone RUNDIR/before.json lists, as clonelook.py runs it for the container
backend. Only where the run's git directories are read differs: the VM's disk never reaches the host, so pot-msb's
collect has already copied out of the VM, into RUNDIR/msb/look/, what the look needs:

    collect.json        {"items": {FILE: "ok" | "none" | "over cap (N bytes)" | "failed: …"}, …}, written by pot-msb
    top.bundle          git bundle create - HEAD --branches --not BASE, in the clone's git directory ("none": no commits)
    scion-KEY.bundle    the same in a scion's (KEY: its path, / as -), --not its gitlink's commit
    status.txt          git status --porcelain --ignore-submodules=dirty, in the clone
    gits.z              the clone's .git entries, NUL-separated, relative to it (find . -iname .git -prune -print0)

Three of bwrap's module globals are replaced. `stage` stages from a bundle instead of a sandboxed upload-pack, into the
same RUNDIR/staging/<name>.git (bare, the same alternates): the bundle opened never through a link and a regular
file; only HEAD and refs/heads/* that git's check-ref-format accepts, at most 1,000; its prerequisites present
(`git bundle verify`, through the alternates); each ref fetched on its own with stage's options, which fsck every
object (fetch.fsckObjects holds for a bundle: tests/test_msblook.py checks it). `sandboxed_git`, used for the status
alone, prints status.txt. `walk_named` lists gits.z's entries at the host clone's path. A bundle that failed, was over
its cap, or did not stage is `fetch_failed` (K1), never "no commits". Host GIT runs only in the staging repositories.

Prints the clone fields as JSON, exit 0; when every bundle staged, writes RUNDIR/msb/look/staged (pot-msb's cleanup
removes the bundles only then). It writes nothing else: RUNDIR/staging/ and that marker. Exit 1 with one line on
stderr when RUNDIR's own files can't be read. Reads RUNDIR's files never through a link. The standard library only.
"""
import json
import os
import stat
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bwrap as B  # noqa: E402
import pins as P  # noqa: E402

MAX_REFS = 1000
NOFOLLOW = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC


class Look:
    """RUNDIR/msb/look, opened folder by folder never through a link; its collect.json."""

    def __init__(self, rundir):
        self.fd = None
        self.items = None
        self.vm = None
        fd = os.open(rundir, NOFOLLOW | os.O_DIRECTORY)
        try:
            for name in ("msb", "look"):
                nfd = os.open(name, NOFOLLOW | os.O_DIRECTORY, dir_fd=fd)
                os.close(fd)
                fd = nfd
        except FileNotFoundError:
            os.close(fd)
            return
        except OSError:
            os.close(fd)
            raise OSError("msb/look: not a folder (or a link)")
        self.fd = fd
        f = self.open("collect.json")
        if f is None:
            return
        with os.fdopen(f) as fh:
            c = json.load(fh)
        if not isinstance(c, dict) or not isinstance(c.get("items"), dict):
            raise ValueError("msb/look/collect.json: no items")
        self.items = c["items"]
        self.vm = c.get("vm")

    def open(self, name):
        """NAME in the look folder, opened never through a link: an fd, or None when it is not there. OSError when it
        is not a regular file."""
        if self.fd is None:
            return None
        try:
            fd = os.open(name, NOFOLLOW, dir_fd=self.fd)
        except FileNotFoundError:
            return None
        except OSError as e:
            raise OSError(f"{name}: not a regular file ({e.strerror})") from None
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise OSError(f"{name}: not a regular file")
        return fd

    def item(self, name):
        if self.items is None:
            return "gone: the run's VM gave nothing back" + (f" ({P.visible(str(self.vm))[:100]})" if self.vm else "")
        v = self.items.get(name)
        return v if isinstance(v, str) else None

    def mark_staged(self):
        try:
            os.close(os.open("staged", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                             dir_fd=self.fd))
        except FileExistsError:
            pass


LOOK = None
BUNDLES_FAILED = []     # each bundle that did not stage: no `staged` marker


def staging_repo(cfg, rundir, name, alternates):
    """bwrap's stage's staging repository: <run dir>/staging/<name>.git, bare, the source's objects as alternates."""
    sd = os.path.join(rundir, "staging", f"{name}.git")
    if not os.path.isdir(sd):
        os.makedirs(os.path.dirname(sd), exist_ok=True)
        subprocess.run([cfg["git"], "init", "-q", "--bare", sd], capture_output=True,
                       env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"})
        if alternates and os.path.isdir(alternates):
            with open(os.path.join(sd, "objects", "info", "alternates"), "w") as f:
                f.write(alternates + "\n")
    return sd


def stage(cfg, rundir, clone, gitdir, name, alternates):
    """bwrap's stage, from the run's bundle: refs/heads/* and HEAD (as refs/pot/head) into
    <run dir>/staging/<name>.git. Returns the staging directory, or None (a failure is in FETCH_FAILED)."""
    file = "top.bundle" if name == "top" else f"scion-{name}.bundle"
    prefix = f"{name} " if name != "top" else ""

    def fail(text):
        BUNDLES_FAILED.append(name)
        B.FETCH_FAILED.append(prefix + P.visible(text)[:300])
        print(P.visible(f"pot: staging {name}: {text}"), file=sys.stderr)
        return None
    item = LOOK.item(file)
    if item is None:
        return fail(f"the run's bundle is missing ({file} is not in collect.json)")
    if item.startswith("gone:"):
        return fail(item[len("gone: "):])
    if item.startswith("over cap"):
        return fail(f"the run's bundle was {item}")
    if item.startswith("failed"):
        return fail(f"the run's bundle {item}")
    if item == "none":
        # no commits since the base: an empty staging repository, as bwrap's would hold none that moved
        return staging_repo(cfg, rundir, name, alternates)
    if item != "ok":
        return fail(f"the run's bundle has an unknown state ({item[:80]})")
    try:
        fd = LOOK.open(file)
    except OSError:
        return fail("the run's bundle is not a regular file")
    if fd is None:
        return fail(f"the run's bundle is missing ({file})")
    try:
        return stage_fd(cfg, rundir, name, alternates, fd, fail)
    finally:
        os.close(fd)


def stage_fd(cfg, rundir, name, alternates, fd, fail):
    sd = staging_repo(cfg, rundir, name, alternates)
    os.set_inheritable(fd, True)
    path = f"/dev/fd/{fd}"     # git opens the file pot opened (never a path the run could swap)

    def run(*args):
        try:
            return subprocess.run([cfg["git"], "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                                   "--git-dir", sd] + list(args), capture_output=True, pass_fds=(fd,), timeout=600,
                                  env={**{k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG_")
                                          and k != "GIT_CONFIG_COUNT"},
                                       "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
                                       "GIT_LITERAL_PATHSPECS": "1"})
        except subprocess.TimeoutExpired:
            return None

    def why(r):
        if r is None:
            return "timed out"
        lines = [l for l in r.stderr.decode("utf-8", "surrogateescape").splitlines() if l.strip()]
        first = next((l for l in lines if l.startswith(("error:", "fatal:"))), lines[0] if lines else None)
        return first[:200] if first else f"git exit {r.returncode}"
    r = run("bundle", "list-heads", path)
    if r is None or r.returncode != 0:
        return fail(f"reading the run's bundle: {why(r)}")
    heads = []
    for line in r.stdout.decode("utf-8", "surrogateescape").split("\n"):
        if not line:
            continue
        sha, _, ref = line.partition(" ")
        heads.append((sha, ref))
    if len(heads) > MAX_REFS:
        return fail(f"the run's bundle names {len(heads)} refs (at most {MAX_REFS})")
    for sha, ref in heads:
        ok = len(sha) in (40, 64) and all(c in "0123456789abcdef" for c in sha)
        if ok and ref != "HEAD":
            ok = ref.startswith("refs/heads/") and ref.isprintable() and getattr(run("check-ref-format", ref), "returncode", 1) == 0
        if not ok:
            return fail(f"a ref the run's bundle names is not a branch: {ref[:120]}")
    r = run("bundle", "verify", "-q", path)
    if r is None or r.returncode != 0:
        return fail(f"verifying the run's bundle: {why(r)}")
    # bwrap's stage's options: every object fscked; no transport but the bundle file
    opts = ["-c", "transfer.fsckObjects=true", "-c", "fetch.fsckObjects=true", "-c", "protocol.allow=never",
            "-c", "protocol.file.allow=always"]
    good = 0
    for _, ref in heads:
        spec = "+HEAD:refs/pot/head" if ref == "HEAD" else f"+{ref}:{ref}"
        r = run(*opts, "fetch", "-q", "--no-tags", path, spec)
        if r is None or r.returncode != 0:
            fail(f"{ref}: {why(r)}")
            continue
        good += 1
    return sd if good or not heads else None


def status_argv(cfg, rundir, clone, args, cwd="/clone", timeout=600):
    """bwrap's sandboxed_git, for the one call clone_after makes of it (git status): prints status.txt, or fails when
    the guest's status did not come back (uncommitted: unknown)."""
    if args[:2] != ["--no-optional-locks", "status"]:
        raise RuntimeError(f"msblook: no git {' '.join(args[:2])} in the VM's look")
    ok = LOOK.item("status.txt") == "ok"
    return [sys.executable, "-I", "-S", "-c", """import os, stat, sys
if sys.argv[2] != "ok":
    sys.exit(1)
fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW)
if not stat.S_ISREG(os.fstat(fd).st_mode):
    sys.exit(1)
with os.fdopen(fd, "rb") as f:
    sys.stdout.buffer.write(f.read())""", os.path.join(rundir, "msb", "look", "status.txt"), "ok" if ok else "no"]


def guest_gits(top, names):
    """bwrap's walk_named, for the one call clone_after makes of it (the clone's .git entries): gits.z's entries at
    TOP, the host clone's path, kept as walk_named keeps them (a name that folds to .git, never below one)."""
    if names:
        raise RuntimeError("msblook: walk_named with names in the VM's look")
    if LOOK.item("gits.z") != "ok":
        raise OSError(f"the run's list of git directories did not come back ({LOOK.item('gits.z')})")
    fd = LOOK.open("gits.z")
    if fd is None:
        raise OSError("the run's list of git directories (gits.z) is missing")
    with os.fdopen(fd, "rb") as f:
        data = f.read()
    out = set()
    for raw in data.split(b"\0"):
        if not raw:
            continue
        rel = os.fsdecode(raw)
        while rel.startswith("./"):
            rel = rel[2:]
        parts = rel.split("/")
        if rel.startswith("/") or any(p in ("", ".", "..") for p in parts):
            raise ValueError(f"gits.z names {P.visible(rel)[:120]!r}, not a path inside the clone")
        if P.fold(parts[-1]) != P.GIT or any(P.fold(p) == P.GIT for p in parts[:-1]):
            continue
        out.add(os.path.join(top, rel))
    return sorted(out), []


def main(argv):
    global LOOK
    if len(argv) != 2:
        print("usage: msblook.py GIT RUNDIR", file=sys.stderr)
        return 1
    git, rundir = argv
    try:
        policy, launch = P.read_own(rundir, "policy.json"), P.read_own(rundir, "launch.json")
        if policy is None or launch is None:
            raise OSError("policy.json or launch.json is missing")
        before = P.read_own(rundir, "before.json") or {}
        LOOK = Look(rundir)
    except (OSError, ValueError) as e:
        print(P.visible(f"msblook.py: {e}"), file=sys.stderr)
        return 1
    B.stage, B.sandboxed_git, B.walk_named = stage, status_argv, guest_gits
    ev = {"commits": [], "unsigned": 0, "touches_host_run": [], "repo_kit_change": [], "root_repo_change": False,
          "new_git_metadata": [], "agent_config": []}
    failed = False
    for b in before.get("clones") or []:
        try:
            B.clone_after({"git": git}, rundir, policy, launch, b, ev)
        except Exception as e:      # K1 (bwrap's after): never "no commits" for a look that failed
            failed = True
            B.FETCH_FAILED.append(P.visible(f"the host's look failed ({type(e).__name__}: {e})")[:300])
            print(P.visible(f"pot: the host's look at the clone failed: {type(e).__name__}: {e}"), file=sys.stderr)
            ev["fetch_failed"] = "; ".join(B.FETCH_FAILED)
    if before.get("clones") and LOOK.fd is not None and LOOK.items is not None and not failed and not BUNDLES_FAILED:
        LOOK.mark_staged()
    print(json.dumps(ev))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
