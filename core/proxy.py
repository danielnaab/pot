"""pot's proxy, on the host: a run's only way out to the network.

Usage: proxy.py LISTEN [--denials FILE --context NAME] [--tmux BIN --pane PANE] HOST:PORT...

LISTEN is a unix socket path (bubblewrap: the launcher binds it into the run, where socat serves it
as 127.0.0.1:3128), or tcp:ADDRESS:PORT (Seatbelt: 127.0.0.1, port 0 for a free one; the proxy
writes "LISTENING PORT" first, and the run's profile allows connecting to that port alone). It
forwards CONNECT requests (HTTPS) and absolute-form HTTP requests to the HOST:PORT pairs given (the
policy's network.allow, each host with its ports), and refuses the rest. A host may use fnmatch
patterns ("*.example.com"); a name longer than 253 characters (no DNS name is) is a malformed request. Writes one
line per request: ALLOW or DENY, then host:port. With
--denials, it also appends each newly refused host:port to FILE, once, as the message the run reads
(/run/pot/denials; an agent kit's hook passes new lines to the model). With --tmux,
it shows each new one on the launching pane with `tmux display-message` (never a write to the run's
terminal: that corrupts a full-screen program). It exits when
the launcher, its parent, is gone.

What a run can make it keep or write on the host is bounded (msb network review 1, finding 4): it remembers
DENIED_MAX refused destinations, and past them writes one line to FILE and one pane message saying the rest are not
listed; the pane shows at most NOTIFY_MAX messages in NOTIFY_WINDOW seconds, and what it drops is said in one message
when the window ends; its log stops at LOG_MAX bytes with one line, LOGFULL (the after event then says the log was
full, and counts nothing after it). An error at a request (one with no request line, say) or in the event loop is one
line of that log, ERROR and its type, never a traceback (msb network review 2, finding 6).

The host's loopback is never reached (v2.19.0): a name is resolved once, here, and refused when any address it
has is loopback or unspecified (127/8, ::1, 0/8, ::, and their IPv4-mapped forms), so the host's own name,
localhost. and a name that rebinds to 127.0.0.1 are refused like a literal; the connection goes to a checked
address. host-loopback:PORT, the form that would forward one port, is reserved for a later release.

POT_PROXY_TOKEN in its environment (Seatbelt: the port is on the host's loopback, where any local process
can connect): every request must carry Proxy-Authorization: Basic with that token as its password (the run's
proxy URL is http://pot:TOKEN@127.0.0.1:PORT); one without it is refused, 407, and logged NOTOKEN.
"""
import asyncio
import base64
import fnmatch
import hmac
import ipaddress
import os
import socket
import re
import sys
import time
import urllib.parse


MAIN = __name__ == "__main__"
ARGS = sys.argv[2:] if MAIN else []
OPT = {}
while ARGS and ARGS[0] in ("--denials", "--context", "--tmux", "--pane", "--fix", "--sibling"):
    OPT[ARGS[0][2:]] = ARGS[1]
    ARGS = ARGS[2:]
DENIALS, CONTEXT = OPT.get("denials"), OPT.get("context")
LISTEN, RULES = sys.argv[1] if MAIN else None, [e.rpartition(":")[::2] for e in ARGS]
DENIED = set()          # the refused destinations remembered: at most DENIED_MAX
DENIED_MAX = 256        # the same bound as the after event's readers' (bwrap.PROXY_LIST_MAX, pot_backend's)
MORE = 0                # refused destinations past DENIED_MAX: not remembered, written or shown, one by one
LOG, LOG_MAX = sys.stdout, 4 << 20      # the log (the launcher's proxy.log) and its bound, in bytes
LOGGED, FULL = 0, False
NOTIFY_MAX, NOTIFY_WINDOW = 3, 10.0     # pane messages: at most 3 in 10 seconds
TOKEN = os.environ.pop("POT_PROXY_TOKEN", None) if MAIN else None
ZERO = ipaddress.ip_network("0.0.0.0/8")


class Loopback(Exception):
    """A host that resolves to the host's own loopback (or an unspecified address): never connected to."""
    def __init__(self, address):
        super().__init__(address)
        self.address = address


def host_local(address):
    """An address on the host itself: loopback or unspecified, IPv4, IPv6 or IPv4-mapped."""
    a = ipaddress.ip_address(address.split("%", 1)[0])
    if a.version == 6 and a.ipv4_mapped is not None:
        a = a.ipv4_mapped
    return a.is_loopback or a.is_unspecified or (a.version == 4 and a in ZERO)


async def resolve(host, port, getaddrinfo=None):
    """The addresses to connect to, resolved once and checked: Loopback when any is the host's own."""
    infos = await (getaddrinfo or asyncio.get_running_loop().getaddrinfo)(host, port, type=socket.SOCK_STREAM)
    out = []
    for info in infos:
        a = info[4][0]
        if host_local(a):
            raise Loopback(a)
        if a not in out:
            out.append(a)
    return out


def loopback_text(context, what, address):
    return (f"pot ({context}): the run tried {what}, the host's loopback ({address}): a run cannot reach it "
            f"(host-loopback is reserved for a later release).\n")


def authorized(headers):
    """With a token: the request's Proxy-Authorization holds it (Basic, any user name)."""
    if TOKEN is None:
        return True
    for h in headers:
        k, _, v = h.partition(":")
        if k.strip().lower() != "proxy-authorization":
            continue
        scheme, _, cred = v.strip().partition(" ")
        if scheme.lower() != "basic":
            continue
        try:
            _, _, pw = base64.b64decode(cred.strip(), validate=True).decode("utf-8").partition(":")
        except ValueError:
            continue
        if hmac.compare_digest(pw.encode(), TOKEN.encode()):
            return True
    return False
# a host name, an IPv4 literal, or an IPv6 literal in brackets: nothing else is looked up, or logged
HOST = re.compile(r"[A-Za-z0-9_.-]+|\[?[0-9A-Fa-f:.]+\]?")
HOST_MAX = 253


def log(line):
    """One line of the log, while it is under LOG_MAX bytes; the first that would pass it is LOGFULL instead, and
    nothing follows (the after event says the log was full)."""
    global LOGGED, FULL
    if FULL:
        return
    n = len(line.encode()) + 1
    if LOGGED + n > LOG_MAX - len("LOGFULL\n"):
        FULL, line = True, "LOGFULL"
    LOGGED += n
    print(line, file=LOG, flush=True)


class Notices:
    """The pane's messages: at most MOST in any WINDOW seconds. The rest are counted, and said in one message when
    the window ends (armed once, however many were dropped)."""
    def __init__(self, show, most=NOTIFY_MAX, window=NOTIFY_WINDOW, clock=time.monotonic, later=None):
        self.show, self.most, self.window, self.clock = show, most, window, clock
        self.later = later or (lambda d, f: asyncio.get_running_loop().call_later(d, f))
        self.sent, self.dropped, self.armed = [], 0, False

    def __call__(self, text):
        now = self.clock()
        self.sent = [t for t in self.sent if now - t < self.window]
        if len(self.sent) < self.most:
            self.sent.append(now)
            self.show(text)
            return
        self.dropped += 1
        if not self.armed:
            self.armed = True
            self.later(self.window - (now - self.sent[0]), self.flush)

    def flush(self):
        self.armed = False
        if self.dropped:
            n, self.dropped = self.dropped, 0
            self(f"pot ({CONTEXT}): the run tried {n} more refused destinations · the exit line lists them")


def tmux_show(text):
    import subprocess
    subprocess.Popen([OPT["tmux"], "display-message", "-t", OPT["pane"], "-d", "5000", text.replace("#", "##")],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


NOTICES = Notices(tmux_show)


def denied(what, loopback=None):
    """The run's own record of a refusal: one line per new host:port, never the raw bytes; at most DENIED_MAX, then
    one line that says the rest are not listed."""
    global MORE
    if DENIALS is None or what in DENIED:
        return
    if len(DENIED) >= DENIED_MAX:
        MORE += 1
        if MORE == 1:
            text = f"pot ({CONTEXT}): the run tried more than {DENIED_MAX} refused destinations: the rest are not listed here."
            with open(DENIALS, "a") as f:
                f.write(text + "\n")
            if OPT.get("tmux") and OPT.get("pane"):
                NOTICES(text)
        return
    DENIED.add(what)
    host = what.rpartition(":")[0] if what != "(malformed)" else what
    with open(DENIALS, "a") as f:
        if loopback is not None:
            f.write(loopback_text(CONTEXT, what, loopback))
        elif what == "(malformed)":
            f.write(f"pot ({CONTEXT}): the run sent the proxy a malformed request\n")
        else:
            flag = host if what.endswith(":443") else what
            # compose.denial_text's form: what was refused, then the one-run and permanent fixes
            alts = [a for a in OPT.get("fix", "the repo kit").split("\n") if a]
            once = "" if OPT.get("sibling") else f"  one run:   pot {'' if CONTEXT == 'work' else CONTEXT + ' '}--net {flag} …\n"
            f.write(f"pot ({CONTEXT}): the run tried {what} (not in this run).\n{once}"
                    f"  permanent: {alts[0]}\n" + "".join(f"             {a}\n" for a in alts[1:]))
    if OPT.get("tmux") and OPT.get("pane"):
        why = "the host's loopback" if loopback is not None else "not in this run"
        NOTICES(f"pot ({CONTEXT}): the run tried {what} ({why}) · pot why {host}")


def allowed(host, port):
    return any(fnmatch.fnmatchcase(host.lower(), h.lower()) and str(port) == p for h, p in RULES)


async def pipe(r, w):
    try:
        while data := await r.read(65536):
            w.write(data)
            await w.drain()
    except OSError:
        pass
    finally:
        w.close()


async def refuse(w, status):
    w.write(f"HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
    await w.drain()
    w.close()


def loop_error(loop, context):
    """The event loop's errors (a callback's, a transport's): one line of the capped log, never a traceback."""
    e = context.get("exception")
    log(f"ERROR {type(e).__name__ if e else 'loop'}")


async def handle(r, w):
    """One request, with whatever it did not expect caught here, at its boundary: ERROR and its type in the log
    (never the run's bytes), the connection closed."""
    try:
        await serve(r, w)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 (the boundary)
        log(f"ERROR {type(e).__name__}")
    finally:
        w.close()


async def serve(r, w):
    try:
        head = (await r.readuntil(b"\r\n\r\n")).decode("latin-1")
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError):
        w.close()
        return
    first, *headers = [h for h in head.split("\r\n") if h] or [""]
    if not authorized(headers):
        # not the run's (no token): nothing is looked up, nor written to the run's denials
        log("NOTOKEN")      # not a DENY: the after event counts only the run's own
        w.write(b"HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm=\"pot\"\r\n"
                b"Content-Length: 0\r\nConnection: close\r\n\r\n")
        await w.drain()
        w.close()
        return
    try:
        method, target, version = first.split()
        if method == "CONNECT":
            host, _, port = target.rpartition(":")
            port, forward = int(port), None
        else:
            # plain HTTP: the request in origin form, alone on its connection
            url = urllib.parse.urlsplit(target)
            if url.scheme != "http" or not url.hostname:
                raise ValueError(target)
            host, port = url.hostname, url.port or 80
            path = (url.path or "/") + (f"?{url.query}" if url.query else "")
            kept = [h for h in headers if not h.lower().startswith(("proxy-", "connection:"))]
            forward = "\r\n".join([f"{method} {path} {version}", *kept, "Connection: close", "", ""])
        if not HOST.fullmatch(host) or len(host) > HOST_MAX:
            raise ValueError(host)
    except ValueError:
        # never the raw bytes: the launcher prints this log on the host's terminal
        log("DENY (malformed)")
        denied("(malformed)")
        await refuse(w, "400 Bad Request")
        return
    ok = allowed(host, port)
    log(f"{'ALLOW' if ok else 'DENY'} {host}:{port}")
    if not ok:
        denied(f"{host}:{port}")
        await refuse(w, "403 Forbidden (pot: not in this run)")
        return
    try:
        # resolved once and checked; the connection goes to a checked address (no second lookup to rebind)
        ur = None
        for a in await resolve(host.strip("[]"), port):
            try:
                ur, uw = await asyncio.open_connection(a, port)
                break
            except OSError:
                continue
        if ur is None:
            raise OSError("no address connected")
    except Loopback as e:
        # its own log word: the exit line says what was refused and why, with no --net fix (none applies)
        log(f"LOOPBACK {host}:{port} {e.address}")
        denied(f"{host}:{port}", loopback=e.address)
        await refuse(w, "403 Forbidden (pot: the host's loopback)")
        return
    except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        await refuse(w, "502 Bad Gateway")
        return
    if forward is None:
        w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await w.drain()
    else:
        uw.write(forward.encode("latin-1"))
    await asyncio.gather(pipe(r, uw), pipe(ur, w))


def listening(path):
    """A Unix socket listening at PATH, put there only once it listens: bound and listening under a name of its own,
    then renamed over PATH (a stale socket there included). The launchers wait for the path alone, so a socket bound
    there before it listened refused a first connect (asyncio's start_unix_server binds, then listens). compose.listening is the same (the broker's); the proxy imports nothing of pot's."""
    tmp = f"{path}.{os.getpid()}.new"
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        s.bind(tmp)
        s.listen(128)
        os.replace(tmp, path)
    except BaseException:
        s.close()
        raise
    return s


async def orphaned(parent):
    while os.getppid() == parent:
        await asyncio.sleep(1)


async def main():
    parent = os.getppid()
    asyncio.get_running_loop().set_exception_handler(loop_error)
    if LISTEN.startswith("tcp:"):
        address, _, port = LISTEN[4:].rpartition(":")
        server = await asyncio.start_server(handle, address, int(port))
        print(f"LISTENING {server.sockets[0].getsockname()[1]}", flush=True)
    else:
        server = await asyncio.start_unix_server(handle, sock=listening(LISTEN))
    async with server:
        # the launcher's cleanup stops the proxy; when the launcher is killed, it stops itself
        await asyncio.wait([asyncio.ensure_future(server.serve_forever()), asyncio.ensure_future(orphaned(parent))],
                           return_when=asyncio.FIRST_COMPLETED)


if MAIN:
    asyncio.run(main())
