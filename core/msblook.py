"""pot: the host's look at a clone run, for the msb backend (a microVM per run).

    python3 -I -S msblook.py GIT RUNDIR

bwrap.py's own `clone_after`, run for each clone RUNDIR/before.json lists, as clonelook.py runs it for the container
backend. Only where the run's git directories are read differs: the VM's disk never reaches the host, so pot-msb's
collect has already copied out of the VM, into RUNDIR/msb/look/, what the look needs:

    collect.json        {"items": {FILE: "ok" | "none" | "over cap (N bytes)" | "failed: …"}, …}, written by pot-msb
    top.bundle          git bundle create - HEAD --branches --not BASE, in the clone's git directory ("none": no commits)
    KEY.bundle          the same in a scion's, --not its gitlink's commit (KEY: pins.scion_key, scion-a%2Fb for a/b)
    status.txt          git status --porcelain --ignore-submodules=dirty, in the clone
    gits.z              the clone's .git entries, NUL-separated, relative to it (find . -iname .git -prune -print0)

Three of bwrap's module globals are replaced. `stage` stages from a bundle instead of a sandboxed upload-pack, into the
same RUNDIR/staging/<name>.git (bare, the same alternates): the bundle opened never through a link and a regular
file; its header read by pot, at most 1 MiB; only HEAD and refs/heads/* that git's check-ref-format accepts; its
prerequisites present (`git bundle verify`, through the alternates); then one fetch of every accepted ref with stage's
options, which fsck every object (fetch.fsckObjects holds for a bundle: tests/test_msblook.py checks it) before any
ref is installed (--atomic). One budget holds for all the run's bundles together: 1,000 refs, msb/plan.json's
bundle_max bytes (2 GiB when it names none), and one 600-second deadline for every git call, the look after the
staging's (bwrap's clone_after, its git_run replaced) included. Each call runs in its own process group, killed whole at
the deadline, with RLIMIT_CPU to the deadline and RLIMIT_FSIZE (64 MiB, twice the bundle more for its fetch); pot keeps
at most 64 KiB of a staging call's output, and a look call that prints more than 64 MiB fails the look. Memory is not
limited by rlimit: git maps the source's packs (the alternates), which an address-space limit would break. `sandboxed_git`, used for the status
alone, prints status.txt. `walk_named` lists gits.z's entries at the host clone's path. A bundle that failed, was over
its cap, or did not stage is `fetch_failed` (K1), never "no commits". Host GIT runs only in the staging repositories.

Prints the clone fields as JSON, exit 0; when every bundle staged, writes RUNDIR/msb/look/staged (pot-msb's cleanup
removes the bundles only then). It writes nothing else: RUNDIR/staging/ and that marker. Exit 1 with one line on
stderr when RUNDIR's own files can't be read, or when this Python has no os.waitid (macOS's before 3.13). Reads
RUNDIR's files never through a link. The standard library only.
"""
import json
import os
import selectors
import stat
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bwrap as B  # noqa: E402
import pins as P  # noqa: E402

MAX_REFS = 1000                 # refs, in all the run's bundles together
HEADER_MAX = 1 << 20            # a bundle's header, bytes
OUTPUT_MAX = 64 << 10           # what pot keeps of a staging git call's stdout, and of its stderr
LOOK_OUTPUT_MAX = 64 << 20      # what a git call of the look after the staging may print (more fails the look)
FSIZE_MAX = 64 << 20            # the largest file a git call may write, but the bundle's fetch (twice the bundle more)
STAGE_SECONDS = 600             # the run's staging, all its bundles, from msblook's start
BYTES_DEFAULT = 2 << 30         # the run's bundles together, when msb/plan.json names no bundle_max
NOFOLLOW = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
# macOS's /dev/fd/N duplicates pot's descriptor (one file offset, shared), where Linux's opens the file anew: git, which
# opens a bundle more than once, reads pot's private copy of it there (stage_fd)
DEV_FD_SHARES_OFFSET = sys.platform == "darwin"


def plan_bundle_max(msbfd):
    """msb/plan.json's limits.bundle_max (pot-msb's prepare wrote it: the root's bundleMax), opened never through a
    link; None when it is not there or names none."""
    try:
        fd = os.open("plan.json", NOFOLLOW, dir_fd=msbfd)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return None
        try:
            v = json.loads(f.read(16 << 20)).get("limits", {}).get("bundle_max")
        except (ValueError, AttributeError):
            return None
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


class Look:
    """RUNDIR/msb/look, opened folder by folder never through a link; its collect.json."""

    def __init__(self, rundir):
        self.fd = None
        self.items = None
        self.vm = None
        self.bundle_max = None
        fd = os.open(rundir, NOFOLLOW | os.O_DIRECTORY)
        try:
            for name in ("msb", "look"):
                nfd = os.open(name, NOFOLLOW | os.O_DIRECTORY, dir_fd=fd)
                if name == "look":
                    self.bundle_max = plan_bundle_max(fd)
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
BUDGET = {"deadline": 0.0, "refs": MAX_REFS, "bytes": BYTES_DEFAULT}     # main sets it: one for the run's bundles
BUNDLES_FAILED = []     # each bundle that did not stage: no `staged` marker


def staging_repo(cfg, rundir, name, alternates):
    """bwrap's stage's staging repository: <run dir>/staging/<name>.git, bare, the source's objects as alternates."""
    P.mark_staging(rundir)      # before any staging repository is made or reused
    sd = os.path.join(rundir, "staging", f"{name}.git")
    if not os.path.isdir(sd):
        run_bounded([cfg["git"], "init", "-q", "--bare", f"--object-format={B.object_format(cfg, None, alternates)}", sd],
                    BUDGET["deadline"],
                    env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"})
        if alternates and os.path.isdir(alternates):
            with open(os.path.join(sd, "objects", "info", "alternates"), "w") as f:
                f.write(alternates + "\n")
    return sd


class OverBudget(Exception):
    """The run's staging budget is spent (its deadline, or a call's output past its cap): the look fails (K1)."""


def limits(deadline, fsize):
    """The child's limits, set between fork and exec: CPU seconds to the deadline, and the largest file it may write."""
    def apply():
        import resource
        cpu = max(1, int(deadline - time.monotonic()) + 1)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
        import signal
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)      # git's own children reaped by git, never auto-reaped
    return apply


def run_bounded(argv, deadline, pass_fds=(), env=None, cap=None, fsize=None):
    """ARGV, with no input, in a session of its own (its own process group: git and every child it starts, such as
    index-pack), the whole group killed at DEADLINE (time.monotonic()), and again once it exits, so nothing of it
    outlives the call; with RLIMIT_CPU to the deadline and RLIMIT_FSIZE FSIZE (FSIZE_MAX by default). Its stdout and
    stderr, each kept to CAP bytes (OUTPUT_MAX; the rest read and dropped, and the result's `overflow` true), as a
    CompletedProcess; None when the deadline came first."""
    import signal
    cap = OUTPUT_MAX if cap is None else cap
    if time.monotonic() >= deadline:
        return None
    # SIGCHLD at its default, here and in git (limits): ignored, the kernel would reap the leader at once, and its
    # pid, the group's id, could name another group before the group's SIGKILL
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         pass_fds=pass_fds, env=env, start_new_session=True,
                         preexec_fn=limits(deadline, FSIZE_MAX if fsize is None else fsize))

    owned = [True]      # whether the leader is still ours to wait for (waitid never said ECHILD)

    def exited(block):
        """Whether the leader has ended, never reaping it (WNOWAIT): while it is a zombie its pid, the group's id,
        is not reused, so the group's SIGKILL can only reach its own. ECHILD (someone reaped it): ended, and its
        group's id no longer ours to signal."""
        try:
            return os.waitid(os.P_PID, p.pid, os.WEXITED | os.WNOWAIT | (0 if block else os.WNOHANG)) is not None
        except ChildProcessError:
            owned[0] = False
            return True

    def end_group():
        """SIGKILL to the whole group, its leader still unreaped (never once ownership is lost), then the leader
        reaped once."""
        if owned[0]:
            exited(False)       # an ECHILD here, before any signal, keeps the group's id unsignalled
        if owned[0]:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        exited(True)
        code = p.wait()
        return code if owned[0] else None     # no status of a leader we did not reap ourselves
    kept = {p.stdout: bytearray(), p.stderr: bytearray()}
    over = False
    code = None
    sel = selectors.DefaultSelector()
    for f in kept:
        os.set_blocking(f.fileno(), False)
        sel.register(f, selectors.EVENT_READ)
    try:
        while sel.get_map():
            left = deadline - time.monotonic()
            if left <= 0:
                break
            for key, _ in sel.select(min(left, 1.0)):
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    sel.unregister(key.fileobj)
                    continue
                buf = kept[key.fileobj]
                if len(buf) + len(chunk) > cap:
                    over = True
                if len(buf) < cap:
                    buf += chunk[:cap - len(buf)]
        while not sel.get_map() and not exited(False) and time.monotonic() < deadline:
            time.sleep(0.01)
        done = not sel.get_map() and exited(False)
        # the leader ended (its status kept, unreaped) or the deadline came: the group ends either way
        code = end_group() if done else None
    finally:
        if p.returncode is None:
            end_group()
        sel.close()
        p.stdout.close()
        p.stderr.close()
    if code is None:
        return None
    r = subprocess.CompletedProcess(argv, code, bytes(kept[p.stdout]), bytes(kept[p.stderr]))
    r.overflow = over
    return r


def look_git_run(argv, env=None, timeout=None):
    """bwrap's git_run, for the host's look after the staging (clone_after's every host git call, the one per commit
    included): under the run's one deadline and limits, at most LOOK_OUTPUT_MAX of output. OverBudget when either is
    spent, which fails the look (K1), never cuts its answer short."""
    env = {**(os.environ if env is None else env), "GIT_LITERAL_PATHSPECS": "1"}
    r = run_bounded(argv, BUDGET["deadline"], env=env, cap=LOOK_OUTPUT_MAX)
    if r is None:
        raise OverBudget(f"the run's staging deadline ({STAGE_SECONDS} s) passed during the host's look")
    if r.overflow:
        raise OverBudget(f"a git call of the host's look printed more than {LOOK_OUTPUT_MAX >> 20} MiB")
    r.stdout = r.stdout.decode("utf-8", "surrogateescape")
    r.stderr = r.stderr.decode("utf-8", "surrogateescape")
    return r


def read_header(fd):
    """A bundle's header (v2 or v3), read by pot from the file pot opened, at most HEADER_MAX bytes: (prerequisites,
    [(id, ref)]); ValueError when it is not one."""
    data = b""
    while b"\n\n" not in data:
        chunk = os.pread(fd, 65536, len(data))
        if not chunk:
            raise ValueError("not a git bundle (no end to its header)")
        data += chunk
        if len(data) > HEADER_MAX and b"\n\n" not in data[:HEADER_MAX + 2]:
            raise ValueError(f"the run's bundle header is over {HEADER_MAX >> 20} MiB")
    head = data[:data.index(b"\n\n")]
    if len(head) > HEADER_MAX:
        raise ValueError(f"the run's bundle header is over {HEADER_MAX >> 20} MiB")
    lines = head.split(b"\n")
    if lines[0] not in (b"# v2 git bundle", b"# v3 git bundle"):
        raise ValueError("not a git bundle")
    prereq, heads = 0, []
    for line in lines[1:]:
        if lines[0] == b"# v3 git bundle" and line.startswith(b"@"):
            continue
        if line.startswith(b"-"):
            prereq += 1
            continue
        sha, _, ref = line.decode("utf-8", "surrogateescape").partition(" ")
        heads.append((sha, ref))
        if len(heads) > MAX_REFS:
            raise ValueError(f"the run's bundle names more than {MAX_REFS} refs")
    return prereq, heads


def stage(cfg, rundir, clone, gitdir, name, alternates):
    """bwrap's stage, from the run's bundle: refs/heads/* and HEAD (as refs/pot/head) into
    <run dir>/staging/<name>.git. NAME is `top` or a scion's key (pins.scion_key), the bundle look/NAME.bundle.
    Returns the staging directory, or None (a failure is in FETCH_FAILED)."""
    P.mark_staging(rundir)      # an older pot's interrupted staging set aside before anything else
    file = f"{name}.bundle"
    shown = P.scion_path(name)
    prefix = f"{shown} " if shown is not None else ""

    def fail(text):
        BUNDLES_FAILED.append(name)
        B.FETCH_FAILED.append(prefix + P.visible(text)[:300])
        print(P.visible(f"pot: staging {shown if shown is not None else name}: {text}"), file=sys.stderr)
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
    """One bundle, within the run's one budget (BUDGET: its deadline, refs and bytes, shared by all its bundles): the
    header read and bounded here, every ref checked, the prerequisites verified, then one fetch of every accepted ref,
    which validates the whole pack (fsck) before any ref is installed (--atomic)."""
    size = os.fstat(fd).st_size
    if size > BUDGET["bytes"]:
        return fail(f"the run's bundles are over their budget together ({size} bytes, {max(BUDGET['bytes'], 0)} left)")
    BUDGET["bytes"] -= size
    try:
        _, heads = read_header(fd)
    except ValueError as e:
        return fail(str(e) if str(e).startswith("the run's") else f"reading the run's bundle: {e}")
    except OSError as e:
        return fail(f"reading the run's bundle: {e.strerror}")
    if len(heads) > BUDGET["refs"]:
        return fail(f"the run's bundles name more than {MAX_REFS} refs together")
    BUDGET["refs"] -= len(heads)
    sd = staging_repo(cfg, rundir, name, alternates)
    os.set_inheritable(fd, True)
    path = f"/dev/fd/{fd}"     # git opens the file pot opened (never a path the run could swap)
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG_") and k != "GIT_CONFIG_COUNT"},
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_LITERAL_PATHSPECS": "1"}

    def run(*args):
        return run_bounded([cfg["git"], "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                            "--git-dir", sd] + list(args), BUDGET["deadline"], pass_fds=(fd,), env=env,
                           fsize=FSIZE_MAX + 2 * size)

    def why(r):
        if r is None:
            return "timed out (the run's staging has one deadline)"
        lines = [l for l in r.stderr.decode("utf-8", "surrogateescape").splitlines() if l.strip()]
        first = next((l for l in lines if l.startswith(("error:", "fatal:"))), lines[0] if lines else None)
        return first[:200] if first else f"git exit {r.returncode}"
    for sha, ref in heads:
        ok = len(sha) in (40, 64) and all(c in "0123456789abcdef" for c in sha)
        if ok and ref != "HEAD":
            ok = ref.startswith("refs/heads/") and ref.isprintable()
            if ok:
                r = run("check-ref-format", ref)
                if r is None:
                    return fail(f"checking the run's bundle: {why(r)}")
                ok = r.returncode == 0
        if not ok:
            return fail(f"a ref the run's bundle names is not a branch: {ref[:120]}")
    if not heads:
        return sd
    if DEV_FD_SHARES_OFFSET:
        try:
            path = private_copy(fd, size, sd)
        except OSError as e:
            return fail(f"copying the run's bundle: {e.strerror}")
        if path is None:
            return fail("copying the run's bundle: timed out (the run's staging has one deadline)")
    try:
        r = run("bundle", "verify", "-q", path)
        if r is None or r.returncode != 0:
            return fail(f"verifying the run's bundle: {why(r)}")
        # bwrap's stage's options: every object fscked; no transport but the bundle file
        opts = ["-c", "transfer.fsckObjects=true", "-c", "fetch.fsckObjects=true", "-c", "protocol.allow=never",
                "-c", "protocol.file.allow=always"]
        specs = ["+HEAD:refs/pot/head" if ref == "HEAD" else f"+{ref}:{ref}" for _, ref in heads]
        r = run(*opts, "fetch", "-q", "--atomic", "--no-tags", path, *specs)
        if r is None or r.returncode != 0:
            return fail(f"fetching the run's bundle: {why(r)}")
        return sd
    finally:
        if DEV_FD_SHARES_OFFSET:
            try:
                os.unlink(path)
            except OSError:
                pass


def private_copy(fd, size, sd):
    """macOS's stage_fd: the bundle's SIZE bytes, read from the file pot opened, into SD/pot-run.bundle (in pot's
    staging repository, a path the run never had); that path, or None when the run's deadline passed first."""
    path = os.path.join(sd, "pot-run.bundle")
    try:
        os.unlink(path)     # an interrupted staging's copy
    except FileNotFoundError:
        pass
    out = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    done = False
    try:
        at = 0
        while at < size:
            if time.monotonic() >= BUDGET["deadline"]:
                return None
            chunk = os.pread(fd, min(1 << 20, size - at), at)
            if not chunk:
                break
            view = memoryview(chunk)
            while view:
                view = view[os.write(out, view):]
            at += len(chunk)
        done = True
    finally:
        os.close(out)
        if not done:
            os.unlink(path)
    return path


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
    if not hasattr(os, "waitid"):
        # run_bounded sees a git call's exit without reaping it: Linux's Python always has waitid, macOS's from 3.13
        print("msblook.py: this Python has no os.waitid (on macOS it needs Python 3.13 or later)", file=sys.stderr)
        return 1
    try:
        policy, launch = P.read_own(rundir, "policy.json"), P.read_own(rundir, "launch.json")
        if policy is None or launch is None:
            raise OSError("policy.json or launch.json is missing")
        before = P.read_own(rundir, "before.json") or {}
        LOOK = Look(rundir)
        BUDGET.update(deadline=time.monotonic() + STAGE_SECONDS, refs=MAX_REFS,
                      bytes=LOOK.bundle_max if LOOK.bundle_max is not None else BYTES_DEFAULT)
    except (OSError, ValueError) as e:
        print(P.visible(f"msblook.py: {e}"), file=sys.stderr)
        return 1
    B.stage, B.sandboxed_git, B.walk_named, B.git_run = stage, status_argv, guest_gits, look_git_run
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
