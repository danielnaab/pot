"""pot's host-side broker for one run: the status.relay and git.fetch bindings (design §6.3, §8).

Usage: broker.py --context NAME --denials FILE [--status SOCK --workmux BIN [--pane PANE] [--max-status N]]
                 [--git SOCK --ssh BIN (--binding --remote PATTERN... [--key-file F])... [--max-fetches N]]

status.relay: the run's `workmux` shim sends one JSON line, its argv. Only `set-window-status` and
  `register-agent` are forwarded, to host workmux, aimed at the pane that launched the run (its
  TMUX_PANE, read by pot at start, never from the run). Each argument is cut to printable text.
git.fetch: the run's ssh shim (GIT_SSH_COMMAND) sends one JSON line, {argv, protocol}; the broker
  parses ssh's arguments itself, allows only `git-upload-pack '<path>'`, answers "OK" or "ERR <why>", then runs host
  ssh and relays the stream. Push is from the host until phase 2. Each `--binding` opens one git.fetch binding: the
  `--remote` patterns and the `--key-file` (none: the agent's keys) after it are that binding's. A request is allowed
  by a binding when the ssh destination (user, host, port) and the path that host ssh will be given are what one of
  its patterns allows (compose.fetch_allows: the user exact, the path exact but for a trailing "/", the forges' own
  equivalences), and it runs with that binding's key and only that one. When bindings with different keys all allow
  it, it is refused (`… matches N git.fetch bindings with different keys …`): which account a fetch uses is never a
  guess. msb network review 1, finding 1.
--max-status N, --max-fetches N (opt-in; pot-msb passes them, since each request starts a host process outside the
  VM's memory cap): a request read and allowed while N of its kind run is answered "ERR busy: N … at once" and
  closed, before workmux or ssh starts. Without them there is no limit.
Workers (host ssh, host workmux; finding 2): each runs in a process group of its own and, on Linux, dies with the
  broker (PR_SET_PDEATHSIG). On every way out of its request (its end, the run's end of the socket gone, an error,
  cancellation) it is killed (its group) and reaped before its place is free, so a limit bounds live processes. On
  SIGTERM or SIGINT, or once pot's backend, its parent, is gone, the broker kills and reaps every worker, then exits.
  Workers keep the broker's working folder. Sockets are relative paths in the run directory (AF_UNIX allows 108
  bytes).
Bounded (msb network review 1, finding 4): each refusal is written to the denials once, at most DENIED_MAX of them,
  then one line saying the rest are not listed; its log (stderr) stops at LOG_MAX bytes with one line, "log full".
"""
import asyncio
import json
import os
import re
import select
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from compose import fetch_allows  # noqa: E402


def usage(why):
    print(f"broker.py: {why}", file=sys.stderr)
    sys.exit(2)


A = {}
BINDINGS = []  # git.fetch's, in order: {"remotes": [PATTERN], "key": FILE or None (the agent's keys)}
args = sys.argv[1:]
while args:
    k = args.pop(0)
    if k == "--binding":
        BINDINGS.append({"remotes": [], "key": None})
        continue
    if not args:
        usage(f"{k} needs a value")
    v = args.pop(0)
    if k in ("--remote", "--key-file") and not BINDINGS:
        usage("--remote and --key-file follow --binding (one git.fetch binding each)")
    if k == "--remote":
        BINDINGS[-1]["remotes"].append(v)
    elif k == "--key-file":
        if BINDINGS[-1]["key"] is not None:
            usage("one --key-file per binding")
        BINDINGS[-1]["key"] = v
    else:
        A[k[2:]] = v
STATUS_ALLOW = ("set-window-status", "register-agent")
SSH_OPTS_WITH_VALUE = {"-p", "-o", "-l", "-i", "-F", "-J", "-c", "-m", "-b", "-E"}
LIMITS = {"status": (A.get("max-status"), "status updates"), "git": (A.get("max-fetches"), "fetches")}
PLACES = {}  # kind: asyncio.Semaphore, made in main() (inside the running loop)
WORKERS = set()  # the live workers (asyncio processes), each the leader of a process group of its own
BROKER = os.getpid()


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
        # not the process: the broker forks only from its one asyncio thread, which lives as long as it does. (Python
        # 3.11's asyncio may run a child-watcher thread; it only waits in waitpid, and the child calls nothing here
        # but prctl and getppid, so it takes none of that thread's locks.) The broker already gone before prctl took
        # effect: the child is init's, and exits at once.
        prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG
        if os.getppid() != BROKER:
            os._exit(1)
    return preexec


PREEXEC = _pdeathsig()


async def spawn(*cmd, **kw):
    """A worker: CMD as the leader of a process group of its own (it and whatever it starts are killed together),
    dying with the broker. Every worker is ended with stop()."""
    p = await asyncio.create_subprocess_exec(*cmd, start_new_session=True, preexec_fn=PREEXEC, **kw)
    WORKERS.add(p)
    return p


async def stop(p):
    """A worker killed, its whole group, unless it has exited, then reaped. The group is signalled only while its
    leader is unreaped, so the group's id is still the worker's own."""
    if p is None:
        return
    if p.returncode is None:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    await p.wait()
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
        note(f"status.relay {'relayed' if ok else 'refused'}: {' '.join(clean(a, 40) for a in (argv or [])[:3])}")
        if ok and A.get("pane"):
            p = await spawn(A["workmux"], *[clean(a) for a in argv],
                            env={**os.environ, "TMUX_PANE": A["pane"]},
                            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                            stderr=asyncio.subprocess.DEVNULL)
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
    poll.register(fd, 0)
    while not any(ev & (select.POLLHUP | select.POLLERR | select.POLLNVAL) for _, ev in poll.poll(0)):
        await asyncio.sleep(0.2)


def shown(dest, port, path):
    """A request as a URL: ssh:// for an absolute path (or with a port), the scp form for a relative one."""
    if path.startswith("/"):
        return f"ssh://{dest}{':' + port if port else ''}{path}"
    return f"ssh://{dest}:{port}/{path}" if port else f"{dest}:{path}"


def key_for(user, host, port, path, url):
    """The key (a file, or None: the agent's keys) of the git.fetch bindings that allow this request, which must
    agree on it."""
    allow = [b for b in BINDINGS if any(fetch_allows(pat, user, host, port, path) for pat in b["remotes"])]
    keys = {b["key"] for b in allow}
    if not allow:
        raise PermissionError(f"the run tried git fetch {clean(url)} (not a bound git.fetch remote): pot why {clean(host)}")
    if len(keys) > 1:
        raise PermissionError(f"the run tried git fetch {clean(url)}: it matches {len(allow)} git.fetch bindings with "
                              "different keys, so its account would be a guess: narrow their remotes")
    return keys.pop()


async def git(r, w):
    place = p = None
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
        key = key_for(d.group(1), d.group(2), port, path, url)
        place = await take("git")
        proto = head.get("protocol") or ""
        env = dict(os.environ)
        if re.fullmatch(r"version=[0-9]", proto):
            env["GIT_PROTOCOL"] = proto
        cmd = [A["ssh"], "-o", "BatchMode=yes", "-o", "SendEnv=GIT_PROTOCOL"]
        if port:
            cmd += ["-p", port]
        if key:
            cmd += ["-i", key, "-o", "IdentitiesOnly=yes"]
        cmd += [dest, f"git-upload-pack '{path}'"]  # what was allowed, as it was allowed
        p = await spawn(*cmd, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL)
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
        if not down.cancelled() and down.result():
            note(f"fetch {url}: ssh exited {await p.wait()}")
        else:
            note(f"fetch {url}: the run's end is gone; ssh stopped")
    except Busy as e:
        note(f"fetch {url}: {e}")
        w.write(f"ERR {e}\n".encode())
        await w.drain()
    except PermissionError as e:
        denied(str(e))
        w.write(f"ERR {e}\n".encode())
        await w.drain()
    except (ValueError, KeyError, TypeError):
        w.write(b"ERR malformed request\n")
    except OSError:
        pass
    finally:
        await stop(p)
        free(place)
        w.close()


async def orphaned(parent):
    while os.getppid() == parent:
        await asyncio.sleep(1)


async def main():
    parent = os.getppid()
    for kind, (n, _) in LIMITS.items():
        if n is not None:
            PLACES[kind] = asyncio.Semaphore(int(n))
    servers = []
    if A.get("status"):
        servers.append(await asyncio.start_unix_server(status, A["status"]))
    if A.get("git"):
        servers.append(await asyncio.start_unix_server(git, A["git"]))
    ended = asyncio.Event()
    loop = asyncio.get_running_loop()
    for s in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(s, ended.set)
    print("LISTENING", flush=True)
    await asyncio.wait({asyncio.ensure_future(orphaned(parent)), asyncio.ensure_future(ended.wait())},
                       return_when=asyncio.FIRST_COMPLETED)
    for s in servers:
        s.close()
    await asyncio.gather(*(stop(p) for p in list(WORKERS)))  # then asyncio.run cancels the requests: no new worker


asyncio.run(main())
