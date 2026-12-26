"""pot's host-side broker for one run: the status.relay, git.fetch and git.sign bindings (design §6.3, §8).

Usage: broker.py --context NAME --denials FILE [--status SOCK --workmux BIN [--pane PANE] [--max-status N]]
                 [--git SOCK --ssh BIN (--binding --remote PATTERN... [--key-file F])... [--max-fetches N]]
                 [--sign SOCK --sign-git GIT --keygen BIN --sign-key FILE [--sign-agent] --run ID
                  --committer-name NAME --committer-email EMAIL --signed FILE [--repo GITDIR]... [--max-signs N]
                  [--max-sign-refusals N] [--max-sign-connections N] [--sign-read-time S]]
                 [--worker-groups]

status.relay: the run's `workmux` shim sends one JSON line, its argv. Only `set-window-status` and
  `register-agent` are forwarded, to host workmux, aimed at the pane that launched the run (its
  TMUX_PANE, read by pot at start, never from the run). Each argument is cut to printable text.
git.fetch: the run's ssh shim (GIT_SSH_COMMAND) sends one JSON line, {argv, protocol}; the broker
  parses ssh's arguments itself, allows only `git-upload-pack '<path>'`, answers "OK" or "ERR <why>", then runs host
  ssh and relays the stream. Push is from the host until phase 2. Each `--binding` opens one git.fetch binding: the
  `--remote` patterns and the `--key-file` (none: the agent's keys) after it are that binding's.
  What ssh would reach is what is allowed (msb network review 2, finding 1): the broker asks host ssh, `ssh -F CONFIG
  -G [-p PORT] DEST`, CONFIG the caller's ~/.ssh/config given explicitly (its HOME's; /dev/null when there is none:
  compose.ssh_user_config), for the user, host name and port it would use, and a binding allows the request when one
  of its patterns allows those and the path (compose.fetch_allows). When bindings with different keys all allow it,
  it is refused (`… matches N git.fetch bindings with different keys …`): which account a fetch uses is never a guess
  (review 1, finding 1). Then ssh runs with a config of the request's own (compose.ssh_pin, a private file in the
  working folder, removed with the request): what -G resolved, the binding's key its only identity (none: the
  agent's, as the config chooses), no connection sharing, and checked by a second -G before ssh starts, as pot why
  checks it (review 4, finding 7). A ProxyJump's hosts are reached through a config of the jump's own, your config
  after pins that forward and delegate nothing, each hop read back by -G too (review 4, finding 4). With a key
  file, public key is the one method (no GSSAPI, password, keyboard-interactive or host-based login) and ssh gets no
  KRB5CCNAME; nothing is ever delegated; only the options compose.SSH_CARRIED lists are carried, and a value -G
  can't print faithfully (a known hosts path with a space) refuses the fetch (review 3, findings 1 and 6). Each -G
  is given the fetch's command, as git gives it (review 3).
git.sign: the run's `pot-sign` shim (its git's gpg.ssh.program) sends one JSON line, {namespace, buffer (base64)};
  the broker answers "OK <signature, base64>" or "ERR <why>", the refusal also in the denials. It signs only when every
  check passes, each before anything runs for the next: the namespace is `git`; the buffer is a commit object, at most
  1 MiB, with no signature header and no header pot does not sign (sign.parse_commit); its committer is the run's
  identity (--committer-name, --committer-email: what pot wrote in the run's ~/.gitconfig); the first Pot-Run: trailer
  of its message, read by host git's own parser (`interpret-trailers --parse`, from a private file, in a scratch
  repository of the broker's own, no system or global config), is this run's id (--run); its tree and each parent
  exist, with their types, in the run's repository (one --repo: a git directory whose objects/ holds them), asked of
  host git in that scratch repository with the run's objects as an alternate (never in the run's repository, whose
  config the run may write: no lazy fetch, no hook, no config of the run's is read); and the run has had fewer than
  --max-signs signatures (MAX_SIGNS by default; then "ERR busy"). The run writes its object folder, so host git reads
  it only as it was when the broker started (review of PR #59, finding 2), checked before and after host git reads
  it: objects/ a folder of its own, not a link (its real path the start's); no object alternates at all (objects/info
  absent or a plain folder, no info/alternates in it; a link is a refusal: re-review of PR #59, probes B and C); no
  link in objects/pack/, nor at the fan-out folder or loose object of an id asked for. Refused requests start host git too: after
  --max-sign-refusals of them (MAX_REFUSALS) every request is "ERR busy"; and at most --max-sign-connections sign
  connections are open at once (MAX_CONNECTIONS), another answered "ERR busy" before it is read; one that sends no
  line in --sign-read-time seconds (SIGN_READ) is answered "ERR no request in N s" and closed. Then host --keygen (ssh-keygen, or the host's
  gpg.ssh.program) signs it, `-Y sign -n git -f KEY` (-U with --sign-agent: KEY is a public key whose private key is
  in the agent), from a private file, and the signed commit's id (the buffer with git's signature header inserted) is
  appended to --signed, one JSON line {commit, time}. One request is checked and signed at a time. pot never reads
  the key; the signer does.
--max-status N, --max-fetches N (opt-in; pot-msb passes them, since each request starts a host process outside the
  VM's memory cap): a request read and allowed while N of its kind run is answered "ERR busy: N … at once" and
  closed, before workmux or ssh starts. Without them there is no limit. At most RESOLVE_MAX `ssh -G` run at once,
  whatever the flags: a request waits for its turn.
Workers (host ssh, its -G, host workmux; finding 2): each leads a process group of its own and, on Linux, dies with
  the broker (PR_SET_PDEATHSIG). Each leads a session of its own too, unless --worker-groups (opt-in; pot-msb passes it
  on macOS, where its helpers' supervisor ends the session that holds the broker and everything in it): then each
  worker's group is in the broker's session. On every way out of its request (its end, the run's end of the socket gone, an error,
  cancellation) its whole group is killed, then it is reaped, before its place is free, so a limit bounds live
  processes. A worker is never reaped before its group is killed (review 2, finding 4): its exit is seen without
  reaping it (a pidfd, or waitid with WNOWAIT), so its group's id, its pid, can't be reused while the group is
  signalled, and what it started there (an ssh ProxyCommand) is killed with it, even after it exited. Once ssh has
  closed its output, the broker waits POST_EOF seconds for it to exit, then kills its group. SIGCHLD is set to its
  default first (review 3, finding 5); a worker reaped by another all the same (ECHILD) is never signalled again. On SIGTERM or SIGINT, or
  once pot's backend, its parent, is gone, the broker kills and reaps every worker, then exits. Workers keep the
  broker's working folder. A Python with no os.waitid (macOS's before 3.13) is refused at start, exit 1 with one
  line. Sockets are relative paths in the run directory (AF_UNIX allows 108 bytes).
Bounded (msb network review 1, finding 4): each refusal is written to the denials once, at most DENIED_MAX of them,
  then one line saying the rest are not listed; its log (stderr) stops at LOG_MAX bytes with one line, "log full".
  An error at a request (a malformed one), or in the event loop, is one line of that log, never a traceback (review
  2, finding 6).
"""
import asyncio
import base64
import binascii
import datetime
import json
import os
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compose as C  # noqa: E402
import sign as S  # noqa: E402


def usage(why):
    print(f"broker.py: {why}", file=sys.stderr)
    sys.exit(2)


A = {}
BINDINGS = []  # git.fetch's, in order: {"remotes": [PATTERN], "key": FILE or None (the agent's keys)}
REPOS = []     # git.sign's: the run's repositories (git directories), where a signed commit's tree and parents are
args = sys.argv[1:]
while args:
    k = args.pop(0)
    if k == "--binding":
        BINDINGS.append({"remotes": [], "key": None})
        continue
    if k in ("--worker-groups", "--sign-agent"):
        A[k[2:]] = True
        continue
    if not args:
        usage(f"{k} needs a value")
    v = args.pop(0)
    if k in ("--remote", "--key-file") and not BINDINGS:
        usage("--remote and --key-file follow --binding (one git.fetch binding each)")
    if k == "--repo":
        REPOS.append(v)
    elif k == "--remote":
        BINDINGS[-1]["remotes"].append(v)
    elif k == "--key-file":
        if BINDINGS[-1]["key"] is not None:
            usage("one --key-file per binding")
        BINDINGS[-1]["key"] = v
    else:
        A[k[2:]] = v
STATUS_ALLOW = ("set-window-status", "register-agent")
SSH_OPTS_WITH_VALUE = {"-p", "-o", "-l", "-i", "-F", "-J", "-c", "-m", "-b", "-E"}
WORKER_GROUPS = A.pop("worker-groups", False)  # each worker's group in the broker's session (pot-msb on macOS)
LIMITS = {"status": (A.get("max-status"), "status updates"), "git": (A.get("max-fetches"), "fetches")}
PLACES = {}  # kind: asyncio.Semaphore, made in main() (inside the running loop)
WORKERS = set()  # the live workers (Worker), each the leader of a process group of its own, unreaped
BROKER = os.getpid()
SSH_CONFIG = C.ssh_user_config(os.environ.get("HOME"))  # the caller's, given to ssh explicitly (-F)
RESOLVE_MAX, RESOLVE_TIME = 2, 5    # `ssh -G` at once, and the seconds one may take
POST_EOF = 3                        # the seconds ssh may live once it has closed its output
RESOLVING = []                      # RESOLVE_MAX's asyncio.Semaphore, made in main()


def _pdeathsig():
    """A preexec function that has the worker killed when the broker dies: prctl(PR_SET_PDEATHSIG, SIGKILL) through
    libc. None off Linux (macOS has no prctl: there the broker's own stopping, on SIGTERM or its parent gone, is all)."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        import ctypes
        prctl = ctypes.CDLL(None, use_errno=True).prctl
    except (OSError, AttributeError, ImportError):
        return None

    def preexec():
        # In the child, between fork and exec. PR_SET_PDEATHSIG fires when the *thread* that forked the child ends,
        # not the process: the broker forks only from its one asyncio thread, which lives as long as it does. The
        # child calls nothing here but prctl and getppid. The broker already gone before prctl took effect: the
        # child is init's, and exits at once.
        prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG
        if os.getppid() != BROKER:
            os._exit(1)
    return preexec


PREEXEC = _pdeathsig()


class Worker:
    """A worker process (spawn's), never reaped before stop(): its exit is watched through a pidfd (Linux), else by
    waitid with WNOWAIT, and both leave it a zombie, so its pid, its group's id, is not reused until stop() has killed
    the group and reaped it (msb network review 2, finding 4). stdin and stdout are asyncio streams when PIPE."""

    def __init__(self, popen):
        self.popen, self.pid = popen, popen.pid
        self.stdin = self.stdout = None
        self.transports = []
        self.returncode = None
        self.exited = asyncio.Event()
        self.reaped = False
        self.lost = False   # reaped by another (ECHILD): its pid, the group's id, is no longer ours to signal
        self.watch = asyncio.ensure_future(self._watch())

    async def _watch(self):
        try:
            fd = os.pidfd_open(self.pid)
        except (AttributeError, OSError):
            fd = None
        if fd is not None:
            loop = asyncio.get_running_loop()
            ready = loop.create_future()
            loop.add_reader(fd, lambda: ready.done() or ready.set_result(None))
            try:
                await ready
            finally:
                loop.remove_reader(fd)
                os.close(fd)
        try:
            if fd is None:
                while not os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
                    await asyncio.sleep(0.05)
            info = os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOWAIT)
            self.returncode = info.si_status if info.si_code == os.CLD_EXITED else -info.si_status
        except ChildProcessError:
            # ECHILD: reaped by another (the kernel, were SIGCHLD ignored; main() resets it): ended, and its group's
            # id may already name another group, so it is never signalled (msb network review 3, finding 5)
            self.lost = True
            lost_worker()
        self.exited.set()

    async def wait(self):
        await self.exited.wait()
        return self.returncode


async def spawn(*cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, env=None):
    """A worker: CMD as the leader of a process group of its own (it and whatever it starts are killed together), in a
    session of its own or, with --worker-groups, the broker's, dying with the broker, its stderr discarded. Every
    worker is ended with stop()."""
    group = {"process_group": 0} if WORKER_GROUPS else {"start_new_session": True}
    p = subprocess.Popen(cmd, stdin=stdin, stdout=stdout, stderr=subprocess.DEVNULL, env=env,
                         preexec_fn=PREEXEC, **group)
    w = Worker(p)
    WORKERS.add(w)
    try:
        loop = asyncio.get_running_loop()
        if p.stdout is not None:
            w.stdout = asyncio.StreamReader()
            t, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(w.stdout), p.stdout)
            w.transports.append(t)
        if p.stdin is not None:
            t, proto = await loop.connect_write_pipe(asyncio.streams.FlowControlMixin, p.stdin)
            w.transports.append(t)
            w.stdin = asyncio.StreamWriter(t, proto, None, loop)
    except BaseException:
        await stop(w)
        raise
    return w


async def stop(p):
    """A worker's whole group killed, whether or not the worker has exited (it is unreaped, so the group's id is still
    its own), then the worker reaped and its pipes closed."""
    if p is None or p.reaped:
        return
    if not p.lost:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    await p.wait()
    if not p.lost:
        try:
            os.waitpid(p.pid, 0)
        except ChildProcessError:
            p.lost = True
            lost_worker()
    p.reaped = True
    p.popen.returncode = -1 if p.returncode is None else p.returncode  # reaped: subprocess never waits for it
    for t in p.transports:
        t.close()
    WORKERS.discard(p)


class Busy(Exception):
    pass


async def take(kind):
    """A place for one request of this kind (None without a limit), never waited for: Busy when all are taken.
    Release it with free(), after the request's worker is stopped."""
    sem = PLACES.get(kind)
    if sem is None:
        return None
    if sem.locked():
        raise Busy(f"busy: {LIMITS[kind][0]} {LIMITS[kind][1]} at once")
    await sem.acquire()  # free, so it returns at once: nothing else ran since locked()
    return sem


def free(sem):
    if sem is not None:
        sem.release()


def clean(s, n=200):
    return "".join(c for c in str(s) if c.isprintable())[:n]


DENIED, DENIED_MAX = set(), 256     # the refusals written to the denials: proxy.py's bound
LOG_MAX = 4 << 20                   # the log's bytes
LOGGED = [0, False]                 # bytes written, full


def note(what):
    """The broker's log (the run directory's bindings.log, host-written): up to LOG_MAX bytes, then "log full"."""
    if LOGGED[1]:
        return
    line = clean(what, 500)
    n = len(line.encode()) + 1
    if LOGGED[0] + n > LOG_MAX - len("broker: log full\n"):
        LOGGED[1], line = True, "broker: log full"
    LOGGED[0] += n
    print(line, file=sys.stderr, flush=True)


def lost_worker():
    """A worker reaped by another (ECHILD), said once in the log: its group was not signalled."""
    if not LOST[0]:
        LOST[0] = True
        note("broker: a worker was reaped by another process (SIGCHLD ignored?): its group is not signalled")


LOST = [False]


def denied(what):
    note(f"refused: {what}")
    text = clean(f"pot ({A.get('context')}): {what}", 500)
    if not A.get("denials") or text in DENIED or len(DENIED) > DENIED_MAX:
        return
    if len(DENIED) == DENIED_MAX:
        DENIED.add(None)    # past the bound: said once
        text = f"pot ({A.get('context')}): the run was refused more than {DENIED_MAX} times: the rest are not listed here."
    else:
        DENIED.add(text)
    with open(A["denials"], "a") as f:
        f.write(text + "\n")


def guarded(kind, handler):
    """HANDLER (a request's) with whatever it did not expect caught at the request's boundary: one line of the log,
    its type (never the run's bytes), and the run's end closed (msb network review 2, finding 6)."""
    async def run(r, w):
        try:
            await handler(r, w)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 (the boundary)
            note(f"{kind}: error: {type(e).__name__}")
        finally:
            w.close()
    return run


def loop_error(loop, context):
    """The event loop's errors (a callback's, a transport's): one line of the capped log, never a traceback."""
    e = context.get("exception")
    note(f"broker: error: {type(e).__name__ if e else 'loop'}: {clean(context.get('message'), 120)}")


async def until_exit(p, r):
    """True once worker P exits; False if R (the shim, which sent its one line and waits for the answer) ends
    first: the shim is gone."""
    done = asyncio.ensure_future(p.wait())
    try:
        while True:
            more = asyncio.ensure_future(r.read(1))
            await asyncio.wait({done, more}, return_when=asyncio.FIRST_COMPLETED)
            if done.done():
                more.cancel()
                return True
            if not more.result():
                return False
    finally:
        done.cancel()


async def status(r, w):
    place = p = None
    try:
        argv = json.loads(await r.readline())
        ok = isinstance(argv, list) and argv and argv[0] in STATUS_ALLOW and len(argv) <= 8
        if ok:
            place = await take("status")
        said = argv[:3] if isinstance(argv, list) else ["(not a list)"]
        note(f"status.relay {'relayed' if ok else 'refused'}: {' '.join(clean(a, 40) for a in said)}")
        if ok and A.get("pane"):
            p = await spawn(A["workmux"], *[clean(a) for a in argv], env={**os.environ, "TMUX_PANE": A["pane"]})
            if not await until_exit(p, r):
                return  # the shim is gone: workmux is stopped below
        w.write(b"OK\n" if ok else b"ERR only set-window-status and register-agent are relayed\n")
        await w.drain()
    except Busy as e:
        note(f"status.relay {e}")
        w.write(f"ERR {e}\n".encode())
        await w.drain()
    except (ValueError, OSError):
        pass
    finally:
        await stop(p)
        free(place)
        w.close()


def parse_ssh(argv):
    """(user@host, port, command) from ssh's arguments as git gives them."""
    port, dest, i = None, None, 0
    while i < len(argv):
        a = argv[i]
        if dest is None and a in SSH_OPTS_WITH_VALUE:
            if a == "-p":
                port = argv[i + 1]
            i += 2
            continue
        if dest is None and a.startswith("-"):
            i += 1
            continue
        if dest is None:
            dest = a
            i += 1
            continue
        return dest, port, " ".join(argv[i:])
    raise ValueError("no command")


async def pipe(r, w):
    """R into W until R ends, then W closed. False when writing W failed (its reader is gone)."""
    ok = True
    try:
        while data := await r.read(65536):
            w.write(data)
            await w.drain()
    except (OSError, ConnectionError):
        ok = False
    finally:
        w.close()
    return ok


async def hangup(w):
    """Returns once the run's end has closed the socket entirely (POLLHUP; a half-close, the shim's EOF once git is
    done sending, is not one), polled: so a run gone while ssh sends nothing is found too. Never returns where the
    socket has no fd to ask."""
    sock = w.get_extra_info("socket")
    fd = sock.fileno() if sock is not None else -1
    if fd < 0:
        await asyncio.Event().wait()
    poll = select.poll()
    # POLLOUT asked for: Linux reports POLLHUP (both directions shut) whatever is asked, macOS only with the events
    # asked for, and with POLLIN for a half-close too; with POLLOUT alone it is POLLHUP only once the end is gone
    poll.register(fd, select.POLLOUT)
    while not any(ev & (select.POLLHUP | select.POLLERR | select.POLLNVAL) for _, ev in poll.poll(0)):
        await asyncio.sleep(0.2)


def shown(dest, port, path):
    """A request as a URL: ssh:// for an absolute path (or with a port), the scp form for a relative one."""
    if path.startswith("/"):
        return f"ssh://{dest}{':' + port if port else ''}{path}"
    return f"ssh://{dest}:{port}/{path}" if port else f"{dest}:{path}"


async def resolve(dest, port=None, conf=None, command=None):
    """`ssh -G` for DEST (and PORT) and the fetch's COMMAND through CONF (default: the caller's config),
    compose.ssh_g_parse's dict, from a worker stopped before this returns. PermissionError when ssh fails or takes
    longer than RESOLVE_TIME."""
    p = None
    async with RESOLVING[0]:
        try:
            p = await spawn(*C.ssh_g_argv(A["ssh"], conf or SSH_CONFIG, dest, port, command), stdout=subprocess.PIPE)
            out = await asyncio.wait_for(p.stdout.read(), RESOLVE_TIME)
            rc = await asyncio.wait_for(p.wait(), RESOLVE_TIME)
        except asyncio.TimeoutError:
            raise PermissionError(f"host ssh took over {RESOLVE_TIME} s to read your ssh config for {clean(dest)}") from None
        finally:
            await stop(p)
    if rc != 0:
        how = f"ssh -G exited {rc}" if rc is not None else "ssh -G's exit was lost"
        raise PermissionError(f"host ssh could not read your ssh config for {clean(dest)} ({how})")
    return C.ssh_g_parse(out.decode("utf-8", "replace"))


def key_for(req, url):
    """The key (a file, or None: the agent's keys) of the git.fetch bindings that allow this request, which must
    agree on it (compose.fetch_select, as pot why decides)."""
    allow, keys = C.fetch_select(BINDINGS, req)
    if not allow:
        raise PermissionError(f"the run tried git fetch {clean(url)} (not a bound git.fetch remote): pot why {clean(req['host'])}")
    if len(keys) > 1:
        raise PermissionError(f"the run tried git fetch {clean(url)}: it matches {len(allow)} git.fetch bindings with "
                              "different keys, so its account would be a guess: narrow their remotes")
    return keys.pop()


async def git(r, w):
    place = p = conf = None
    url = "?"
    try:
        head = json.loads(await r.readline())
        dest, port, command = parse_ssh([str(a) for a in head["argv"]])
        m = re.fullmatch(r"git-upload-pack '([^']+)'", command)
        if not m:
            raise PermissionError(f"the run tried ssh {clean(dest)} {clean(command)}: only git-upload-pack (fetch) is brokered; push from the host")
        path = m.group(1)
        d = re.fullmatch(r"(?:([A-Za-z0-9._][A-Za-z0-9._-]*)@)?([A-Za-z0-9.][A-Za-z0-9.-]*)", dest)
        if not d or (port and not port.isdigit()) or not path.isprintable():
            raise PermissionError(f"the run tried ssh to {clean(dest)}: not a host")
        url = shown(dest, port, path)
        host = d.group(2)
        if not any(C.fetch_could_allow(pat, host) for b in BINDINGS for pat in b["remotes"]):
            raise PermissionError(f"the run tried git fetch {clean(url)} (not a bound git.fetch remote): pot why {clean(host.lower())}")
        # what ssh would reach (review 2, finding 1): the request's settings, and the host's alone (what a pattern
        # that leaves out the user or the port allows)
        g = await resolve(dest, port, command=command)
        alone = g if dest == host and not port else await resolve(host, command=command)
        key = key_for(C.fetch_request(host, path, C.ssh_settings(g), C.ssh_settings(alone)), url)
        # the request's own config (and a ProxyJump's, review 4, finding 4), private, removed with the request, and
        # read back by ssh before ssh runs, as pot why reads them back (compose.ssh_pin, review 4, finding 7)
        fd, conf = tempfile.mkstemp(prefix="ssh-config.", dir=os.getcwd())
        os.close(fd)
        try:
            plan = C.ssh_pin(g, key, A["ssh"], SSH_CONFIG, conf)
        except ValueError as e:     # what -G printed can't be written back as ssh read it (review 3, finding 6)
            raise PermissionError(f"the run tried git fetch {clean(url)}: {e}") from None
        place = await take("git")
        C.ssh_pin_write(plan)
        pinned = await resolve(host, conf=conf, command=command)
        hops = [await resolve(hop, n, conf=plan["jump"]) for hop, n in plan["hops"]]
        if not C.ssh_pin_ok(plan, g, key, pinned, hops):
            raise PermissionError(f"the run tried git fetch {clean(url)}: your ssh config for it can't be pinned to its binding")
        proto = head.get("protocol") or ""
        env = dict(os.environ)
        if key:
            env.pop("KRB5CCNAME", None)     # a key file's fetch is that key's (review 3, finding 1)
        if re.fullmatch(r"version=[0-9]", proto):
            env["GIT_PROTOCOL"] = proto
        p = await spawn(A["ssh"], "-F", conf, "--", host, f"git-upload-pack '{path}'",  # what was allowed
                        env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        note(f"fetch {url}")
        w.write(b"OK\n")
        await w.drain()
        # the run to ssh until the run's EOF (ssh's stdin closed; the fetch goes on), ssh to the run until ssh's end.
        # The run's end gone (a write to it fails, or it hung up) ends the fetch: ssh is stopped below.
        up = asyncio.ensure_future(pipe(r, p.stdin))
        down = asyncio.ensure_future(pipe(p.stdout, w))
        hup = asyncio.ensure_future(hangup(w))
        try:
            await asyncio.wait({down, hup}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            up.cancel()
            hup.cancel()
            if not down.done():
                down.cancel()
        if down.cancelled() or not down.result():
            note(f"fetch {url}: the run's end is gone; ssh stopped")
        else:
            # ssh's output ended: it has POST_EOF seconds to exit (nothing watches the run's end now), then its group
            # is stopped below
            try:
                note(f"fetch {url}: ssh exited {await asyncio.wait_for(p.wait(), POST_EOF)}")
            except asyncio.TimeoutError:
                note(f"fetch {url}: ssh still ran {POST_EOF} s after its output ended; stopped")
    except Busy as e:
        note(f"fetch {url}: {e}")
        w.write(f"ERR {e}\n".encode())
        await w.drain()
    except PermissionError as e:
        denied(str(e))
        w.write(f"ERR {e}\n".encode())
        await w.drain()
    except (ValueError, KeyError, TypeError, IndexError):
        w.write(b"ERR malformed request\n")
    except OSError:
        pass
    finally:
        await stop(p)
        free(place)
        for f in C.ssh_pin_paths(conf) if conf else ():
            try:
                os.unlink(f)
            except OSError:
                pass
        w.close()

SIGN_TIME = 60                  # seconds the signer, or one host git call, may take (an agent that asks to confirm)
SIGN_READ = 30                  # seconds a sign connection may take to send its request's line (--sign-read-time)
SIGN_LINE = 2 << 20             # a sign request's bytes: a 1 MiB buffer in base64, and room
SIGNED = [0]                    # signatures made for this run
REFUSED = [0]                   # sign requests refused
OPEN = [0]                      # sign connections open now
OBJECTS = []                    # each --repo's objects folder as the broker started: {objects, real, alternates}
SIGNING = []                    # the asyncio.Lock that checks and signs one request at a time, made in main()
SCRATCH = {}                    # algorithm: the broker's own empty bare repository, where host git reads the run's objects
SIG_BEGIN, SIG_END = b"-----BEGIN SSH SIGNATURE-----\n", b"-----END SSH SIGNATURE-----\n"


def git_env(gitdir):
    """Host git's environment for git.sign's checks: GITDIR (a scratch repository of the broker's) its repository, no
    system or global config, no replace refs, no lazy fetch, no prompt; none of the caller's GIT_ variables."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_DIR=gitdir, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_NO_REPLACE_OBJECTS="1",
               GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0", GIT_CEILING_DIRECTORIES=os.path.dirname(os.getcwd()),
               LC_ALL="C")
    return env


def make_scratch():
    """The scratch repositories (sha1, and sha256 where host git has it), in the working folder, before LISTENING."""
    base = os.path.join(os.getcwd(), "sign-scratch")
    for algo in ("sha1", "sha256"):
        d = os.path.join(base, algo)
        r = subprocess.run([A["sign-git"], "init", "-q", "--bare", f"--object-format={algo}", d], env=git_env(d),
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0:
            SCRATCH[algo] = d
    fd = os.open(A["signed"], os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    for repo in REPOS:
        objs = os.path.join(repo, "objects")
        OBJECTS.append({"objects": objs, "real": os.path.realpath(objs) if own_dir(objs) else None})


def own_dir(path):
    """Whether PATH is a folder, not a link to one."""
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


ALTERNATES = "the run's repository has object alternates: git.sign signs only in a repository whose objects are its own"


def no_alternates(objs):
    """Refused unless OBJS borrows no objects: objects/info absent or a plain folder, and no info/alternates in it, of
    any kind. A link there is a refusal, never a value to compare (re-review of PR #59, probes B and C: an earlier run
    in the same workspace can plant either before this run's broker starts)."""
    info = os.path.join(objs, "info")
    try:
        st = os.lstat(info)
    except FileNotFoundError:
        return
    except OSError:
        raise PermissionError(ALTERNATES) from None
    if not stat.S_ISDIR(st.st_mode) or os.path.lexists(os.path.join(info, "alternates")):
        raise PermissionError(ALTERNATES)


def objects_as_started(snap, oids):
    """The run's objects folder as the broker started (OBJECTS), or refused: a folder of its own at the same real
    path, no alternates at all (no_alternates), no link in pack/ or at an asked id's fan-out folder or loose object."""
    objs = snap["objects"]
    if snap["real"] is None or not own_dir(objs) or os.path.realpath(objs) != snap["real"]:
        raise PermissionError("the run's repository's objects folder is not a folder of its own")
    no_alternates(objs)
    try:
        names = sorted(os.listdir(os.path.join(objs, "pack")))
    except FileNotFoundError:
        names = []
    if os.path.lexists(os.path.join(objs, "pack")) and not own_dir(os.path.join(objs, "pack")):
        names = None
    links = ["pack"] if names is None else [f"pack/{n}" for n in names if os.path.islink(os.path.join(objs, "pack", n))]
    for oid in oids:
        fan, rest = oid[:2], oid[2:]
        if os.path.islink(os.path.join(objs, fan)):
            links.append(fan)
        elif os.path.islink(os.path.join(objs, fan, rest)):
            links.append(f"{fan}/{rest}")
    if links:
        raise PermissionError(f"the run's repository's objects folder holds a link ({clean(links[0], 120)})")


async def work(argv, env, data=None):
    """A worker's (exit status, stdout), DATA on its stdin; PermissionError when it takes over SIGN_TIME."""
    p = None
    try:
        p = await spawn(*argv, env=env, stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                        stdout=subprocess.PIPE)
        if data is not None:
            try:
                p.stdin.write(data)
                await p.stdin.drain()
                p.stdin.close()
            except (OSError, ConnectionError):
                pass    # it exited before it read it all: its status says so
        out = await asyncio.wait_for(p.stdout.read(), SIGN_TIME)
        return await asyncio.wait_for(p.wait(), SIGN_TIME), out
    except asyncio.TimeoutError:
        raise PermissionError(f"{os.path.basename(argv[0])} took over {SIGN_TIME} s") from None
    finally:
        await stop(p)


def alternate(path):
    """PATH as one GIT_ALTERNATE_OBJECT_DIRECTORIES entry (git's C-style quoting when it holds a separator)."""
    if any(c in path for c in ':"\\\n'):
        return '"' + path.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'
    return path


async def trailer_ok(commit):
    """The message's first Pot-Run: trailer, by host git's parser, from a private file: this run's id, or refused."""
    fd, path = tempfile.mkstemp(prefix="sign.", dir=os.getcwd())
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(commit["message"])
        rc, out = await work([A["sign-git"], "interpret-trailers", "--parse", "--no-divider", path],
                             git_env(SCRATCH["sha1"]))
    finally:
        os.unlink(path)
    if rc != 0:
        raise PermissionError("host git could not read the commit's trailers")
    got = S.first_trailer(out.decode("utf-8", "replace"), "Pot-Run")
    if got is None:
        raise PermissionError(f"the commit's message has no Pot-Run: trailer (this run is {A['run']})")
    if got != A["run"]:
        raise PermissionError(f"the commit's Pot-Run: is {clean(got, 40)}, not this run's ({A['run']})")


async def objects_ok(commit):
    """The commit's tree (a tree) and each parent (a commit) in one of the run's repositories, or refused, naming the
    first one the first repository lacks."""
    scratch = SCRATCH.get(commit["algo"])
    if scratch is None:
        raise PermissionError(f"host git can't read {commit['algo']} objects")
    want = [("tree", commit["tree"], "tree")] + [("parent", p, "commit") for p in commit["parents"]]
    oids = [oid for _, oid, _ in want]
    first = want[0]
    for n, snap in enumerate(OBJECTS):
        objects_as_started(snap, oids)
        env = git_env(scratch)
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = alternate(snap["objects"])
        rc, out = await work([A["sign-git"], "cat-file", "--batch-check=%(objectname) %(objecttype)"], env,
                             "".join(oid + "\n" for oid in oids).encode())
        objects_as_started(snap, oids)      # and still so once host git has read it
        got = out.decode("ascii", "replace").splitlines() if rc == 0 else []
        lacks = [w for i, w in enumerate(want) if i >= len(got) or got[i] != f"{w[1]} {w[2]}"]
        if not lacks:
            return
        if n == 0:
            first = lacks[0]
    raise PermissionError(f"the commit's {first[0]} {first[1][:12]} is not in the run's repository")


async def signature(buf):
    """BUF signed by host --keygen with the binding's key, from a private folder removed after; refused when the
    signer fails or gives something other than an ssh signature."""
    d = tempfile.mkdtemp(prefix="sign.", dir=os.getcwd())
    try:
        path = os.path.join(d, "commit")
        with open(path, "wb") as f:
            f.write(buf)
        argv = [A["keygen"], "-Y", "sign", "-n", S.NAMESPACE, "-f", A["sign-key"]] + (["-U"] if A.get("sign-agent") else [])
        rc, _ = await work(argv + [path], dict(os.environ))
        try:
            with open(path + ".sig", "rb") as f:
                sig = f.read(65536)
        except OSError:
            sig = b""
    finally:
        shutil.rmtree(d, ignore_errors=True)
    sig = sig.replace(b"\r\n", b"\n")
    if rc != 0 or not sig.startswith(SIG_BEGIN) or not sig.endswith(SIG_END) or b"\r" in sig:
        raise PermissionError(f"the host's signer gave no signature ({os.path.basename(A['keygen'])} exited {rc})")
    return sig


class Capped(PermissionError):
    """A sign request refused because the run's refusals reached their cap: it starts nothing, so it is not counted."""


async def sign_req(r, w):
    most = int(A.get("max-sign-connections") or S.MAX_CONNECTIONS)
    if OPEN[0] >= most:
        note(f"git.sign busy: {most} connections at once")
        w.write(f"ERR busy: {most} signing requests at once\n".encode())
        try:
            await w.drain()
        except OSError:
            pass
        w.close()
        return
    OPEN[0] += 1
    try:
        await sign_one(r, w)
    finally:
        OPEN[0] -= 1


async def sign_one(r, w):
    refusals = int(A.get("max-sign-refusals") or S.MAX_REFUSALS)
    wait = int(A.get("sign-read-time") or SIGN_READ)
    try:
        try:
            line = await asyncio.wait_for(r.readline(), wait)
        except ValueError:      # past SIGN_LINE
            raise PermissionError("the run asked to sign a buffer over 1 MiB") from None
        except asyncio.TimeoutError:    # an idle connection holds no place for long (it started nothing: not counted)
            note(f"git.sign: no request in {wait} s")
            w.write(f"ERR no request in {wait} s\n".encode())
            await w.drain()
            return
        if REFUSED[0] >= refusals:
            raise Capped(f"busy: the run has had {refusals} signing requests refused, its cap")
        head = json.loads(line)
        ns = head["namespace"]
        if ns != S.NAMESPACE:
            raise PermissionError(f"the run asked to sign in namespace {clean(ns, 40)}: only git commits are signed")
        buf = base64.b64decode(head["buffer"], validate=True)
        try:
            commit = S.parse_commit(buf)
        except S.Refused as e:
            raise PermissionError(str(e)) from None
        if not S.committer_is(commit, A["committer-name"], A["committer-email"]):
            c = commit["committer"]
            raise PermissionError(f"the commit's committer is {clean(c['name'], 80)} <{clean(c['email'], 80)}>, not the "
                                  f"run's ({A['committer-name']} <{A['committer-email']}>)")
        async with SIGNING[0]:
            await trailer_ok(commit)
            await objects_ok(commit)
            cap = int(A.get("max-signs") or S.MAX_SIGNS)
            if SIGNED[0] >= cap:
                raise PermissionError(f"busy: the run has had {cap} commits signed, its cap")
            sig = await signature(buf)
            oid = S.object_id(S.signed_object(buf, sig, commit["algo"]), commit["algo"])
            when = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            fd = os.open(A["signed"], os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
            with os.fdopen(fd, "a") as f:
                f.write(json.dumps({"commit": oid, "time": when}) + "\n")
            SIGNED[0] += 1
        note(f"signed {oid}")
        w.write(b"OK " + base64.b64encode(sig) + b"\n")
        await w.drain()
    except PermissionError as e:
        REFUSED[0] += not isinstance(e, Capped)
        denied(str(e))
        w.write(f"ERR {e}\n".encode())
        await w.drain()
    except (ValueError, KeyError, TypeError, binascii.Error):
        REFUSED[0] += 1
        w.write(b"ERR malformed request\n")
        await w.drain()
    except OSError:
        pass
    finally:
        w.close()


async def orphaned(parent):
    while os.getppid() == parent:
        await asyncio.sleep(1)


async def main():
    # SIGCHLD at its default before any worker starts (msb network review 3, finding 5): inherited ignored, the kernel
    # would reap each worker at its exit, its exit unseen and its pid, its group's id, free for another while its
    # group is signalled; msblook.run_bounded's rule. Workers start with it at the default too.
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    parent = os.getppid()
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(loop_error)
    RESOLVING.append(asyncio.Semaphore(RESOLVE_MAX))
    for kind, (n, _) in LIMITS.items():
        if n is not None:
            PLACES[kind] = asyncio.Semaphore(int(n))
    servers = []
    if A.get("status"):
        servers.append(await asyncio.start_unix_server(guarded("status.relay", status), sock=C.listening(A["status"])))
    if A.get("git"):
        servers.append(await asyncio.start_unix_server(guarded("git.fetch", git), sock=C.listening(A["git"])))
    if A.get("sign"):
        SIGNING.append(asyncio.Lock())
        make_scratch()
        servers.append(await asyncio.start_unix_server(guarded("git.sign", sign_req), sock=C.listening(A["sign"]),
                                                       limit=SIGN_LINE))
    ended = asyncio.Event()
    for s in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(s, ended.set)
    print("LISTENING", flush=True)
    await asyncio.wait({asyncio.ensure_future(orphaned(parent)), asyncio.ensure_future(ended.wait())},
                       return_when=asyncio.FIRST_COMPLETED)
    for s in servers:
        s.close()
    await asyncio.gather(*(stop(p) for p in list(WORKERS)))  # then asyncio.run cancels the requests: no new worker
    if A.get("sign"):
        shutil.rmtree(os.path.join(os.getcwd(), "sign-scratch"), ignore_errors=True)


if not hasattr(os, "waitid"):
    # a worker's exit is seen without reaping it (Worker): Linux's Python always has waitid, macOS's from 3.13 (a
    # root's python is newer); without it the broker would wait for its workers forever
    sys.exit("broker.py: this Python has no os.waitid (on macOS it needs Python 3.13 or later)")
asyncio.run(main())
