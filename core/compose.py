"""pot: composition, a pure program (design §4, §7, §11).

compose(inputs) reads the root's manifest, the kits of a run, the grants file, the flags and host
facts, and returns policy.json v1 (Appendix A) with a report: refusals, notes, and each kit's grant
status. Nothing here touches the file system, the network or the environment: pot.py gathers the
host facts, and a Nix derivation can call compose() at build time with a store grants file.

Vocabulary is the design's: run, root, context, kit, request, capability, grant, binding, backend;
see, limits, reach.
"""
import base64
import fnmatch
import hashlib
import json
import os
import socket
import posixpath
import re
import shlex
from urllib.parse import urlsplit

POLICY_VERSION = 1
GRANTS_VERSION = 1
CANONICAL = 1
EXIT_GRANT = 125

VERBS = ("explain", "why", "grant", "review", "init", "run", "serve", "runs", "doctor", "trailer", "exports")
CONTEXT_FIELDS = {"extends", "mode", "access", "backend", "requires", "trust", "include", "commands",
                  "network", "nest", "withhold"}
# what inspect's view always withholds (a property of the view, not a default a root could clear)
VIEW_WITHHOLDS = ("mcp", "git.sign")
MODES = ("in-place", "clone", "none")
ACCESS = ("write", "read", "none")
ACCESS_RANK = {"none": 0, "read": 1, "write": 2}

# The contexts pot defines; a root adds its own and may change these (but not their names' meaning).
BUILTIN_CONTEXTS = {
    "host": {"mode": "none", "access": "none", "network": "granted"},
    "inspect": {"mode": "in-place", "access": "read", "trust": "workspace", "network": "granted"},
    "work": {"mode": "in-place", "access": "write", "trust": "workspace", "network": "granted"},
    "dispatch": {"mode": "clone", "access": "write", "trust": "workspace", "network": "granted"},
}
CONTEXT_DEFAULTS = {"mode": "in-place", "access": "write", "backend": "auto", "requires": [],
                    "trust": "workspace", "include": [], "commands": [], "network": "granted", "nest": True}

# Guarantee names (§11), an open set: these are the ones 1a names.
GUARANTEES = ("closure-store", "own-netns", "own-pidns", "no-tiocsti", "protected-as-mounts", "local-listen",
              "resource-limits", "separate-kernel", "in-place", "same-path-clone", "nest", "private-proxy",
              "root-files")


def listening(path):
    """A Unix socket listening at PATH, put there only once it listens: bound and listening under a name of its own,
    then renamed over PATH (a stale socket there included). The launchers wait for the path alone, so a socket bound
    there before it listened refused a first connect (asyncio's start_unix_server binds, then listens). proxy.py's listening is the same."""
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


def cant_uphold(backend):
    """C1: why a backend's runs have no resource limits, when its probe does not list resource-limits."""
    return f"the {backend} backend can't keep its run in pot's scope here"


def run_resources(probed, scope, backend):
    """C1 (0.3.0): the guarantees a run proves from its backend's probe, and pot's plain word on its resource limits.
    resource-limits holds only where both do: the run is in the resource scope (scope_for's argv), and the backend
    keeps what it starts in its caller's cgroup, which its probe says by listing resource-limits (bubblewrap does;
    the container backend under podman, never under docker). Returns (proved, resources): resources is
    {"limits": "MemoryMax=… TasksMax=…"}, or {"limits": None, "why": …} (policy.json's backend.resources); None
    for no run (scope None: pot explain) on a backend that upholds it."""
    upholds = "resource-limits" in probed
    proved = [g for g in probed if g != "resource-limits"]
    if not upholds:
        return proved, {"limits": None, "why": cant_uphold(backend)}
    if scope is None:
        return proved, None   # not a run (pot explain): its resources depend on how a run starts
    if scope.get("argv"):
        return proved + ["resource-limits"], {"limits": scope["limits"]}
    return proved, {"limits": None, "why": scope.get("why") or "at a terminal"}

# M2: names pot owns, refused from kits' env.set
OWNED_ENV = {"BASH_ENV", "PATH", "HOME", "NIX_REMOTE", "SSL_CERT_FILE", "TZ", "HTTP_PROXY", "HTTPS_PROXY",
             "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy"}

def owned(name):
    """A variable name pot owns: refused from kits' env.set and --env. POT* is pot's; GRAFT_SANDBOX* was
    graft v2.14.0's sandbox's, and is refused too, so that no kit can fake one (until pot 0.2.0)."""
    return name in OWNED_ENV or name.startswith("POT") or name.startswith("GRAFT_SANDBOX")


# pot's default hidden list (Appendix B); the root adds its own. Globs are expanded at start.
DEFAULT_HIDDEN = [
    "~/.ssh", "~/.gnupg", "~/.aws", "~/.azure", "~/.config/gcloud", "~/.kube", "~/.docker/config.json",
    "~/.config/containers", "~/.netrc", "~/.git-credentials", "~/.config/gh", "~/.config/sops",
    "~/.local/share/keyrings", "~/.mozilla", "~/.config/google-chrome", "~/.config/chromium",
    "~/.config/BraveSoftware", "~/.config/vivaldi", "~/snap/firefox",
    "/etc/ssh/*_key",
]

# §9: the base protect list, in the workspace (the flake directory is added when pot evaluates one, and
# its pot-kits bundle adds the producer's own: a producer such as tuteur's mkFlake protects its own files)
# (agents' own folders, credential stores and markers are the root's floor: root.nix's baseHidden,
# baseProtect and agentMarkers, which reach pot in the root's manifest)
BASE_PROTECT = ["**/flake.nix", "**/flake.lock", "**/.gitmodules", "**/.envrc", "**/justfile",
                "**/.pre-commit-config.yaml", ".githooks", "**/.mcp.json", "**/.vscode"]
# v2.19.1: the floor's agent configuration (design §9; BASE_PROTECT's last two and root.nix's baseProtect), which a
# dispatch clone may change as a proposal: writable there, and flagged in review by the host's own look
AGENT_CONFIG = ["**/.claude", "**/.mcp.json", "**/.pi", "**/.codex", "**/.vscode"]

# §5: inspect's secret patterns (revision 4), as file-name patterns; *.pem and *.key only outside
# package payload directories
SECRET_NAMES = [".env", ".env.*", "*.tfstate*", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
                ".git-credentials", ".netrc"]
SECRET_NOT = ["*.pub"]
SECRET_PAYLOAD_NAMES = ["*.pem", "*.key"]
PAYLOAD_DIRS = [".venv", "node_modules", "site-packages"]

# §7.1: capabilities, reserved now; fields beyond these are an error
CAPABILITIES = {
    "status.relay": {"fields": {}, "key": None, "class": "ordinary", "phase": "1a"},
    "git.fetch": {"fields": {"remote": str}, "key": "remote", "class": "ordinary", "phase": "1a"},
    "credential": {"fields": {"host": str, "env": (str, list)}, "key": "host", "class": "powerful", "phase": "1a"},
    "mcp": {"fields": {"server": str}, "key": "server", "class": "powerful", "phase": "1a"},
    "nix": {"fields": {"build": (bool, str)}, "key": None, "class": "powerful", "phase": "1a"},
    "git.push": {"fields": {"remote": str, "refs": list}, "key": "remote", "class": "powerful", "phase": "2"},
    "git.sign": {"fields": {}, "key": None, "class": "powerful", "phase": "1a"},     # carried out from 0.17.0
    "ops.read": {"fields": {}, "key": None, "class": "powerful", "phase": "2"},
    "delegate": {"fields": {"contexts": list, "commands": list, "workspaces": (str, list), "widen": dict},
                 "key": None, "class": "powerful", "phase": "3"},
}
REQUEST_KINDS = ("read", "write", "socket", "network", "env", "state", "capabilities", "unsandboxed")
# kit/1 (missing version: 1.0). 1.1 adds version, agent and a command's dirs, and drops the command
# fields dirs replaces. tools is packages' new name in both (packages stays as its alias).
# 1.2 (v2.17.0 reads it; producers write it from v2.18.0) adds a command's hook and recipes as attrs.
# 1.3 adds a recipe's typed params and the fact it produces (recipe fields; its kit and command fields are 1.2's).
KIT_VERSIONS = ("1.0", "1.1", "1.2", "1.3")
KIT_FIELDS = {"1.0": {"packages", "tools", "env", "files", "protect", "requests", "commands", "recipes", "file", "kind",
                      "version"},
              "1.1": {"packages", "tools", "env", "files", "protect", "requests", "commands", "recipes", "file", "kind",
                      "version", "agent"},
              "1.2": {"packages", "tools", "env", "files", "protect", "requests", "commands", "recipes", "file", "kind",
                      "version", "agent"}}
KIT_FIELDS["1.3"] = KIT_FIELDS["1.2"]
COMMAND_FIELDS = {"1.0": {"program", "access", "requests", "args", "fixedDirs", "skillDirs", "realDirs", "memory",
                          "settings", "description"},
                  "1.1": {"program", "access", "requests", "args", "dirs", "settings", "description"},
                  "1.2": {"program", "access", "requests", "args", "dirs", "settings", "description", "hook"}}
COMMAND_FIELDS["1.3"] = COMMAND_FIELDS["1.2"]
HOOKS = ("pre-commit", "commit-msg", "prepare-commit-msg", "pre-push", "post-checkout", "post-merge")
RECIPE_FIELDS = {"run", "description"}
RECIPE_FIELDS_13 = RECIPE_FIELDS | {"params", "produces"}
PRODUCES = ("check/1",)
PARAM_FIELDS = {"type", "description", "required", "default", "pattern", "options", "flag", "position"}
PARAM_TYPES = ("string", "bool", "int", "date", "path", "enum", "set")
PARAM_NAME = re.compile(r"[a-z][a-z0-9_]*")
PARAM_FLAG = re.compile(r"--?[A-Za-z0-9][A-Za-z0-9-]*")
PARAM_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
RECIPE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
RECIPE_WORD = re.compile(r"[A-Za-z0-9._/=:,@+%-]+")
DIR_FIELDS = {"from", "mode", "real", "copy", "label"}
AGENT_FIELDS = {"markers", "select", "resume", "hooks"}
FILE_MODES = ("fixed", "seed", "reassert")

CASE_INSENSITIVE_FORGES = {"github.com", "gitlab.com", "codeberg.org", "bitbucket.org"}
DEFAULT_PORTS = {"https": 443, "http": 80, "ssh": 22, "git": 9418}

HOST_RE = re.compile(r"[A-Za-z0-9*?_][A-Za-z0-9*?._-]*")
ENV_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]*")


class Refusal(Exception):
    """A run that cannot start. status 125: a grant or a guarantee; 1 otherwise."""

    def __init__(self, message, status=1):
        super().__init__(message)
        self.message = message
        self.status = status


class KitError(Refusal):
    pass


# ---------------------------------------------------------------- paths

def norm_path(p, where):
    """A request or hidden path, normalised: "~/x" or "/x", no "..", no "." parts, no trailing "/"."""
    if not isinstance(p, str) or not (p == "~" or p.startswith("~/") or p.startswith("/")):
        raise KitError(f"{where}: {p!r} is not a path starting with \"~/\" or \"/\"")
    parts = p.split("/")
    if ".." in parts:
        raise KitError(f"{where}: {p!r} has \"..\", which is refused")
    head, rest = (parts[0], parts[1:])
    rest = [x for x in rest if x not in ("", ".")]
    if head == "~":
        return "~" + ("/" + "/".join(rest) if rest else "")
    return "/" + "/".join(rest)


def canon_path(p, home):
    """A path under the user's home recorded as ~/… (the canonical form, §7.4)."""
    if p == home:
        return "~"
    if p.startswith(home.rstrip("/") + "/"):
        return "~/" + p[len(home.rstrip("/")) + 1:]
    return p


def expand(p, home):
    if p == "~":
        return home
    if p.startswith("~/"):
        return home.rstrip("/") + "/" + p[2:]
    return p


def under(p, prefix):
    """p is prefix or below it (both absolute, normalised)."""
    return p == prefix or p.startswith(prefix.rstrip("/") + "/")


def fold(name):
    """v2.19.2: a name compared as macOS's default filesystem (APFS) compares it, case- and normalization-insensitive:
    NFD(casefold(NFD(name))). bwrap.py holds the same function (its docstring says why)."""
    import unicodedata
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())


def protected_by(rel, value):
    """A workspace path REL (from its top) is at or under the protect pattern VALUE (**/NAME, or a path from the
    top), compared folded: bwrap.matches for one pattern."""
    parts = [fold(x) for x in rel.split("/")]
    if value.startswith("**/"):
        return fold(value[3:]) in parts
    q = [fold(x) for x in value.rstrip("/").split("/")]
    return parts[:len(q)] == q


# ---------------------------------------------------------------- identity (§4.4)

def normalise_origin(url):
    """A remote URL as a repo kit's identity key, host[:port]/path; None for a local path.

    scp form becomes ssh; scheme, user and any token are dropped; the host is lowercased; a port is
    dropped only when it is the scheme's default; "//" collapses; a trailing "/" and ".git" are
    stripped; the path is lowercased only on case-insensitive forges. ssh config aliases are not
    resolved."""
    u = url.strip()
    if "://" not in u:
        m = re.match(r"^(?:[^@/]+@)?([^:/]+):(?!//)(.*)$", u)
        if not m:
            return None
        u = f"ssh://{m.group(1)}/{m.group(2)}"
    p = urlsplit(u)
    scheme = p.scheme.lower()
    if scheme == "file":
        return None
    host = (p.hostname or "").lower()
    if not host:
        return None
    try:
        port = p.port
    except ValueError:
        port = None
    if port is not None and port == DEFAULT_PORTS.get(scheme):
        port = None
    path = re.sub(r"/+", "/", p.path).strip("/")
    path = re.sub(r"\.git$", "", path).rstrip("/")
    if host in CASE_INSENSITIVE_FORGES:
        path = path.lower()
    return f"{host}{':%d' % port if port else ''}/{path}"


def ssh_remote(url):
    """An ssh remote, or a git.fetch remote pattern, as git reaches it: (user, host, port, path), or None for anything
    else (`*`, any remote, is fetch_allows' own). user is the ssh destination's (None: none written, ssh's own default
    for the host), host lowercased, port a string (None: none written), and path what git sends to git-upload-pack: a
    URL's path from its "/" (but "/~…" as "~…", git's rule), the scp form's as written, `user@host:path` or
    `host:path` (msb network review 2, finding 7). A key, host[:port]/path (pattern_key's), is a URL with no user, so
    `host:NNN/path`, a port of digits, is a key. Patterns (* and ?) pass through unexpanded."""
    u = url.strip()
    m = re.fullmatch(r"(?i:ssh|git\+ssh|ssh\+git)://(?:([^@/]+)@)?([^@/:]+)(?::([^/]*))?(/.*)?", u)
    if not m and "://" not in u:
        m = re.fullmatch(r"([^@/:]+)@([^@/:]+):(.+)", u)
        if m:
            return m.group(1), m.group(2).lower(), None, m.group(3)
        m = re.fullmatch(r"()([^@/:]+)(?::([0-9]*))?(/.*)", u)
        if not m:
            m = re.fullmatch(r"([^@/:]+):(.+)", u)
            return (None, m.group(1).lower(), None, m.group(2)) if m else None
    if not m:
        return None
    user, host, port, path = m.groups()
    path = path or "/"
    return user or None, host.lower(), port or None, path[1:] if path.startswith("/~") else path


FETCH_ANY = "*"     # a git.fetch request with no remote (binding_entry's remotes): any remote, msb network review 2


def fetch_could_allow(pattern, host):
    """Whether the git.fetch remote PATTERN could allow a fetch from HOST as the run wrote it: what is checked before
    ssh resolves anything (fetch_allows asks the same of the host)."""
    if pattern.strip() == FETCH_ANY:
        return True
    p = ssh_remote(pattern)
    return p is not None and fnmatch.fnmatchcase(host.lower(), p[1])


def fetch_request(host, path, eff, default):
    """A fetch as host ssh makes it, for fetch_allows: HOST and PATH as the run sent them, EFF the settings `ssh -G`
    resolves for the request (ssh_settings: its user and port given or not), DEFAULT those it resolves for HOST alone
    (what a remote that leaves out the user or the port allows)."""
    return {"host": host.lower(), "path": path, "user": eff["user"], "hostname": eff["hostname"].lower(),
            "port": eff["port"], "defaultUser": default["user"], "defaultPort": default["port"]}


def fetch_allows(pattern, req):
    """Whether the git.fetch remote PATTERN allows the fetch REQ (fetch_request): what host ssh will reach, the user,
    host name and port that `ssh -G` resolves through the caller's ssh config, and the path git-upload-pack is given
    (msb network review 1, finding 1; review 2, findings 1 and 7).

    - `*` (a git.fetch request that names no remote): any remote; its path still has no "." or ".." part.
    - The host: a glob, case-insensitive, over the host as the run wrote it (an alias of the ssh config included).
      A pattern with * or ? must match the host name ssh resolves too, so an alias that leads elsewhere is not
      covered by a glob; an exact host is that name as the run writes it, reaching what the config makes of it.
    - The user: the one ssh will log in as. A pattern's user exactly; a pattern with none allows the user ssh resolves
      for the host alone (the config's User, else the local name), and on the case-insensitive forges also `git`.
    - The port: the one ssh will connect to. A pattern's port, a glob; a pattern with none allows the port ssh resolves
      for the host alone (the config's Port, else 22).
    - The path: no "." or ".." part (a glob never climbs out). Then a glob over the path as sent, exact but for a
      trailing "/" (the same folder); on the case-insensitive forges (by the host name ssh resolves), where the
      account is the key's whatever the path, a leading "/", a ".git" and the case are ignored too."""
    path = req["path"]
    if not path or {".", ".."} & set(path.split("/")):
        return False
    if pattern.strip() == FETCH_ANY:
        return True
    p = ssh_remote(pattern)
    if p is None:
        return False
    pu, ph, pp, ppath = p
    host, hostname, user, port = req["host"], req["hostname"], req["user"], req["port"]
    if not fnmatch.fnmatchcase(host, ph):
        return False
    if any(c in ph for c in "*?[") and not fnmatch.fnmatchcase(hostname, ph):
        return False
    forge = hostname in CASE_INSENSITIVE_FORGES
    if pu is not None and user != pu:
        return False
    if pu is None and user != req["defaultUser"] and not (forge and user == "git"):
        return False
    if not (fnmatch.fnmatchcase(port, pp) if pp else port == req["defaultPort"]):
        return False
    if forge:
        def norm(s):
            return re.sub(r"\.git$", "", s.strip("/")).lower()
    else:
        def norm(s):
            return s.rstrip("/") or s
    return fnmatch.fnmatchcase(norm(path), norm(ppath))


def fetch_select(bindings, req):
    """The git.fetch bindings that allow REQ, and their keys: (allowing, keys). BINDINGS: [{"remotes", "key"}], a key
    a file or None (the ssh agent's). A fetch runs only when one key is left; several are a conflict (its account
    would be a guess), none is a remote not bound. The broker and pot why both decide by it (review 2, finding 8)."""
    allow = [b for b in bindings if any(fetch_allows(p, req) for p in b["remotes"])]
    return allow, {b["key"] for b in allow}


def ssh_user_config(home):
    """The ssh config the broker gives host ssh explicitly (-F): HOME's .ssh/config, else /dev/null. Given
    explicitly, ssh does not check its owner (a root-owned home-manager file shows as nobody's in the helpers'
    user namespace), its Includes still work, and /etc/ssh/ssh_config is not read."""
    p = os.path.join(home, ".ssh", "config") if home else None
    return p if p and os.path.isfile(p) else "/dev/null"


def ssh_g_argv(ssh, conf, dest, port=None, command=None):
    """`ssh -G` for DEST (USER@HOST or HOST) and PORT through the ssh config CONF: what ssh would use. COMMAND, the
    fetch's own (`git-upload-pack 'PATH'`), follows as an ordinary git fetch gives it, so a rule that depends on the
    command (OpenSSH 10's `Match command` and `Match sessiontype`) resolves as for that fetch (msb network review 3)."""
    return [ssh, "-F", conf, "-G", *(["-p", port] if port else []), "--", dest, *([command] if command else [])]


def ssh_g_parse(text):
    """`ssh -G`'s output as {keyword, lowercased: [value, …]}, each in order. A value is the line's text after the one
    space -G prints after its keyword, as -G printed it: a space at its start or end is kept, and a line ends at a
    newline only (msb network review 4, finding 3), so what is carried can be judged on what ssh holds."""
    out = {}
    for line in text.split("\n"):
        k, _, v = line.partition(" ")
        if k:
            out.setdefault(k.lower(), []).append(v)
    return out


def ssh_settings(g):
    """What a connection reaches, from `ssh -G` output G (ssh_g_parse's): {user, hostname, port}. ValueError when ssh
    gave none of one."""
    try:
        return {"user": g["user"][0], "hostname": g["hostname"][0].lower(), "port": str(int(g["port"][0]))}
    except (KeyError, IndexError, ValueError):
        raise ValueError("ssh -G gave no user, hostname or port") from None


def ssh_resolve(ssh, conf, dest, port=None, timeout=5, command=None):
    """ssh_g_parse of `ssh -G` (ssh_g_argv), run here and now (pot why; the broker runs its own as a worker).
    ValueError when ssh fails or takes longer than TIMEOUT seconds."""
    import signal
    import subprocess
    p = subprocess.Popen(ssh_g_argv(ssh, conf, dest, port, command), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        raise ValueError("ssh -G took too long") from None
    if p.returncode != 0:
        raise ValueError(f"ssh -G exited {p.returncode}")
    return ssh_g_parse(out.decode("utf-8", "replace"))


# The request's own ssh config (ssh_pinned_config), msb network review 2, finding 1. First its pinned options (ssh
# takes an option's first value): no connection sharing, nothing forwarded or delegated (an agent, Kerberos
# credentials), no terminal, no local command, batch mode, only GIT_PROTOCOL sent, and no password, keyboard-interactive
# or host-based login (review 3, finding 1: the host's key is not the caller's). Then the resolved options that
# SSH_CARRIED lists, and only those (review 3, finding 6): -G prints a value as text, unquoted, and only what can be
# written back as ssh read it is carried; an option -G prints that is not listed is left at ssh's default.
SSH_PINNED = ("batchmode yes", "controlmaster no", "controlpath none", "controlpersist no", "canonicalizehostname no",
              "clearallforwardings yes", "forwardagent no", "forwardx11 no", "forwardx11trusted no",
              "gssapidelegatecredentials no", "permitlocalcommand no", "requesttty no", "sessiontype default",
              "stdinnull no", "forkafterauthentication no", "tunnel no", "sendenv GIT_PROTOCOL",
              "passwordauthentication no", "kbdinteractiveauthentication no", "hostbasedauthentication no",
              "addkeystoagent no")
# With a key file (key.file), that key by public key alone: no other identity (IdentitiesOnly, no PKCS#11 token) and
# no other method, GSSAPI's Kerberos login among them (review 3, finding 1). An ssh built without GSSAPI warns of the
# option and goes on.
SSH_PINNED_KEY = ("preferredauthentications publickey", "pubkeyauthentication yes", "gssapiauthentication no",
                  "identitiesonly yes", "pkcs11provider none")
# What is carried, by how -G prints it (OpenSSH 9.x's dump_client_config):
#   word   one token as ssh reads it (a name, a number, yes/no, an algorithm list): no space, quote, backslash or %
#   words  tokens (IPQoS's two classes, RekeyLimit's size and time), each a word
#   path   one value a line, as written (-G expands it later, at connect): quoted when it holds a space
#   expanded one path, which -G prints with ~ and its %-tokens expanded and ssh would expand again: quoted, with
#          no % or $ left (ssh's own tokens and variables, which can't be told from a path's own)
#   files  a list of paths on one line, expanded and joined by spaces with no quotes: carried only when each word is
#          an absolute path (or none) and no two words could be one path (the folder of their join exists)
#   line   the rest of the line, as ssh stores it (a command: ssh reads it verbatim)
# Why each: the user, host name and port are what was allowed; the host key's checks (alias, known hosts, revoked
# keys, the known hosts command, strictness, DNS, CheckHostIP) so the host is verified as you verify it; the
# connection's (address family and bind, timeouts, keepalives, algorithms, rekeying, QoS, compression, the proxy
# command) so it reaches the host as yours does; the log level; and the agent's socket and the security key
# provider, which a key may need. With the agent's keys (key.agent, no key file) also your identities and your
# choice of methods: IdentityFile, IdentitiesOnly, CertificateFile and PKCS11Provider choose among the agent's keys,
# and GSSAPI login stays as your config has it (the host's ssh identity, Kerberos included; never delegated).
# Left out: what the pins replace, forwardings, a remote or local command, SetEnv, ProxyJump (a ProxyCommand,
# _ssh_jump), canonicalisation (off), and what a fetch with no terminal never uses (escape characters, X11, tunnels,
# channel timeouts, password prompts, keystroke timing, visual host keys).
SSH_CARRIED = {
    **dict.fromkeys(("user", "hostname", "port", "hostkeyalias", "addressfamily", "bindaddress", "bindinterface",
                     "checkhostip", "compression", "connectionattempts", "connecttimeout", "ciphers", "macs",
                     "kexalgorithms", "hostkeyalgorithms", "casignaturealgorithms", "pubkeyacceptedalgorithms",
                     "requiredrsasize", "fingerprinthash", "hashknownhosts", "stricthostkeychecking",
                     "updatehostkeys", "verifyhostkeydns", "nohostauthenticationforlocalhost", "tcpkeepalive",
                     "serveraliveinterval", "serveralivecountmax", "proxyusefdpass", "loglevel"), "word"),
    "ipqos": "words", "rekeylimit": "words",
    "securitykeyprovider": "path", "identityagent": "expanded", "revokedhostkeys": "expanded",
    "userknownhostsfile": "files", "globalknownhostsfile": "files",
    "proxycommand": "line", "knownhostscommand": "line",
}
SSH_AGENT_CARRIED = {   # with the agent's keys only (a key file pins its own)
    **dict.fromkeys(("identitiesonly", "preferredauthentications", "pubkeyauthentication", "gssapiauthentication",
                     "gssapikeyexchange", "gssapitrustdns", "gssapirenewalforcesrekey", "gssapiclientidentity",
                     "gssapiserveridentity", "gssapikexalgorithms"), "word"),
    "identityfile": "path", "certificatefile": "path", "pkcs11provider": "path",
}


def _ssh_word(v, what):
    """V as one word of an ssh config line, quoted when it holds a space; ValueError (WHAT can't be carried) for what a
    line can't carry: a quote, a backslash, or a space at its start or end (review 4, finding 3: one a reader of -G's
    output, or of a list, could take as none)."""
    if any(c in v for c in '"\\\n') or not v:
        raise ValueError(f"{what} can't be carried to the fetch's own config (a quote or a backslash)")
    if v != v.strip():
        raise ValueError(f"{what} can't be carried to the fetch's own config (a space at its start or end): {clean_text(v)}")
    return f'"{v}"' if re.search(r"\s", v) or v.startswith("#") else v


def _ssh_value(k, kind, v):
    """V, -G's text for K, as a config line carries it (SSH_CARRIED's KIND); ValueError when it can't be told apart
    (review 3, finding 6)."""
    def bad(why):
        return ValueError(f"your ssh config's {k} can't be carried to the fetch's own config ({why}): {clean_text(v)}")

    def word(w):
        if not w or re.search(r'[\s"\'\\%]', w) or w.startswith("#"):
            raise bad("a space, a quote or a %")
        return w
    if v != v.strip():     # review 4, finding 3: not a value a config line gives back as it is
        raise bad("a space at its start or end")
    if kind == "word":
        return word(v)
    if kind == "words":    # -G joins them by one space
        return " ".join(word(w) for w in v.split(" "))
    if kind == "path":
        return _ssh_word(v, f"your ssh config's {k}")
    if kind == "expanded":
        if "%" in v or "$" in v or v.startswith("~"):
            raise bad("a % or a $ ssh would read as its own")
        return _ssh_word(v, f"your ssh config's {k}")
    if kind == "files":     # -G joins them by one space: an empty word is a path's own space, at its start or end
        ws = v.split(" ")
        if ws == ["none"]:
            return v
        if any(not w.startswith("/") or re.search(r'[\s"\'\\%$]', w) for w in ws):
            raise bad("a path with a space, a quote, a % or a $")
        for i in range(len(ws)):
            for j in range(i + 1, len(ws)):
                joined = " ".join(ws[i:j + 1])
                if os.path.lexists(joined) or os.path.isdir(os.path.dirname(joined)):
                    raise bad("a path with a space")
        return " ".join(ws)
    return v    # line


def clean_text(v, n=80):
    return "".join(c for c in str(v) if c.isprintable())[:n]


# A jump host's ssh (review 4, finding 4) reads a config of the jump's own: these, then the caller's config as it is,
# so the hop is reached as the caller's config says (its user, port, keys, Kerberos login, its own ProxyJump or
# ProxyCommand) with nothing forwarded or delegated, no connection sharing and no prompt or password, host-based or
# keyboard-interactive login. ssh takes an option's first value, and OpenSSH gives a ProxyJump's ssh the -F config of
# the ssh that starts it, so every hop, the ones -J lists and the ones a jump host's own ProxyJump adds, reads them.
# A ProxyCommand of the caller's config is the caller's command, run as written.
SSH_JUMP_PINNED = ("batchmode yes", "controlmaster no", "controlpath none", "controlpersist no",
                   "clearallforwardings yes", "forwardagent no", "forwardx11 no", "forwardx11trusted no",
                   "gssapidelegatecredentials no", "permitlocalcommand no", "tunnel no", "addkeystoagent no",
                   "passwordauthentication no", "kbdinteractiveauthentication no", "hostbasedauthentication no")
# what a jump host's `ssh -G` through the jump's config must show (ssh_jump_ok): an option -G does not print (GSSAPI's,
# in an ssh built without it, or ControlPath unset) is off
SSH_JUMP_OFF = {"batchmode": "yes", "controlmaster": "false", "controlpath": "none", "clearallforwardings": "yes",
                "forwardagent": "no", "forwardx11": "no", "gssapidelegatecredentials": "no", "permitlocalcommand": "no",
                "passwordauthentication": "no", "kbdinteractiveauthentication": "no", "hostbasedauthentication": "no"}
SSH_HOP = re.compile(r"(?:ssh://)?(?:([^@/]+)@)?(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._-]+)(?::([0-9]+))?/?")


def _ssh_hops(jump):
    """A ProxyJump (-G's) as its hops, [(USER or None, HOST, PORT or None)]; ValueError for one it can't read."""
    hops = [SSH_HOP.fullmatch(h) for h in jump.split(",")]
    if not all(hops):
        raise ValueError(f"your ssh config's proxyjump can't be carried to the fetch's own config: {clean_text(jump)}")
    return [(u, h.strip("[]"), p) for u, h, p in (m.groups() for m in hops)]


def _ssh_jump(jump, ssh, conf):
    """ProxyJump (-G's) as the ProxyCommand ssh would make of it, but reading CONF, the jump's own config
    (ssh_jump_config), never the request's (which ssh passes to a jump's ssh, and whose host name is the target's):
    `SSH -F CONF [-l USER] [-p PORT] [-J HOPS] -W '[%h]:%p' LAST`, the hops before the last as -J, which OpenSSH
    reaches with -F CONF too."""
    hops = jump.split(",")
    user, host, port = _ssh_hops(jump)[-1]
    argv = [ssh, "-F", conf]
    argv += (["-l", user] if user else []) + (["-p", port] if port else [])
    argv += ["-J", ",".join(hops[:-1])] if len(hops) > 1 else []
    return " ".join(shlex.quote(a).replace("%", "%%") for a in argv) + f" -W '[%h]:%p' {host}"


def ssh_jump_config(conf):
    """The jump's own ssh config (review 4, finding 4): SSH_JUMP_PINNED, then the text of CONF, the caller's config
    (read here, so ssh does not check its owner as it would an Include's; its own Includes work as they do there)."""
    try:
        with open(conf, encoding="utf-8", errors="surrogateescape") as f:
            text = f.read()
    except OSError as e:
        raise ValueError(f"can't read your ssh config for the jump host ({e.strerror})") from None
    return "\n".join(SSH_JUMP_PINNED) + f"\n# then your ssh config, {conf}\n" + text + "\n"


def ssh_pinned_config(g, key, ssh, jump):
    """The request's own ssh config (msb network review 2, finding 1), from G, `ssh -G` of the request through the
    caller's config: SSH_PINNED, then what ssh resolved that SSH_CARRIED lists (review 3, finding 6). With KEY (a
    binding's key file) it is the one identity, offered by public key alone (SSH_PINNED_KEY: review 3, finding 1).
    With none (the agent's keys), the identities and methods stay as the caller's config gives them
    (SSH_AGENT_CARRIED), with nothing delegated. A ProxyJump becomes its ProxyCommand (_ssh_jump), its hosts reached
    through JUMP, the jump's own config (ssh_jump_config). ValueError for a value that a config line can't carry as ssh
    read it."""
    lines = list(SSH_PINNED)
    if key:
        one = _ssh_word(key.replace("%", "%%"), "the binding's key file")
        lines += [f"identityfile {one}", *SSH_PINNED_KEY]
    carried = SSH_CARRIED if key else {**SSH_CARRIED, **SSH_AGENT_CARRIED}
    for k, vs in g.items():
        if k in carried:
            lines += [f"{k} {_ssh_value(k, carried[k], v)}" for v in vs]
    if g.get("proxyjump") and not g.get("proxycommand"):
        lines.append("proxycommand " + _ssh_jump(g["proxyjump"][0], ssh, jump))
    return "\n".join(lines) + "\n"


def ssh_pin(g, key, ssh, conf, path):
    """How a fetch's ssh is pinned, one plan for the broker and pot why (review 4, finding 7), from G, `ssh -G` of the
    request through CONF, the caller's config, with KEY its binding's key file (or None): {"conf": PATH, the request's
    own config, "jump": PATH.jump, the jump's own config, or None without a ProxyJump, "hops": [(DEST, PORT or None)],
    each jump host -J lists, "proxycommand": the jump's command, "files": [(path, text)] to write (ssh_pin_write)}.
    Each is then read back, `ssh -G` of the request's host through "conf" (with the fetch's command) and of each hop
    through "jump", and judged by ssh_pin_ok. ValueError for what can't be carried."""
    plan = {"conf": path, "jump": None, "hops": [], "proxycommand": None}
    files = []
    if g.get("proxyjump") and not g.get("proxycommand"):
        jump = path + ".jump"
        # OpenSSH writes -F CONF into a hop's command unquoted, and expands its %s (review 4, finding 4)
        if not re.fullmatch(r"[A-Za-z0-9/._+@,=-]+", jump):
            raise ValueError(f"the jump host's config can't be named in ssh's command: {clean_text(jump)}")
        plan["jump"] = jump
        plan["hops"] = [(f"{u}@{h}" if u else h, p) for u, h, p in _ssh_hops(g["proxyjump"][0])]
        plan["proxycommand"] = _ssh_jump(g["proxyjump"][0], ssh, jump)
        files.append((jump, ssh_jump_config(conf)))
    files.insert(0, (path, ssh_pinned_config(g, key, ssh, plan["jump"])))
    plan["files"] = files
    return plan


def ssh_pin_write(plan):
    """Write PLAN's files (ssh_pin), private (0600); the jump's own is made here, and an existing one is an error."""
    for i, (path, text) in enumerate(plan["files"]):
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | (os.O_EXCL if i else 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write(text)


def ssh_pin_paths(path):
    """The files ssh_pin may name for PATH, to remove with the fetch."""
    return [path, path + ".jump"]


def ssh_jump_ok(h):
    """Whether H, `ssh -G` of a jump host through the jump's own config, has nothing forwarded or delegated, no
    connection sharing and no prompt or password, host-based or keyboard-interactive login (SSH_JUMP_OFF)."""
    return all(h.get(k, [v]) == [v] for k, v in SSH_JUMP_OFF.items())


def ssh_pin_ok(plan, g, key, pinned, hops):
    """Whether the readbacks of PLAN (ssh_pin) hold: PINNED, `ssh -G` through its "conf", is what G was allowed as
    (ssh_pinned_ok), its ProxyCommand the jump's own, and HOPS, `ssh -G` of each of its "hops" through its "jump", in
    order, delegate nothing (ssh_jump_ok). The broker and pot why both decide by it (review 4, finding 7)."""
    if not ssh_pinned_ok(g, pinned, key):
        return False
    if plan["proxycommand"] is not None and pinned.get("proxycommand") != [plan["proxycommand"]]:
        return False
    return len(hops) == len(plan["hops"]) and all(ssh_jump_ok(h) for h in hops)


def ssh_pinned_ok(g, pinned, key):
    """Whether PINNED, `ssh -G` through the request's own config, is what G (through the caller's) was allowed as: the
    same user, host name and port, no connection sharing, no ProxyJump left, every carried option as G has it (review
    3, finding 6), nothing delegated and no password, keyboard-interactive or host-based login, and with KEY that
    identity, as written, only, by public key alone (review 3, finding 1; review 4, finding 3). An option -G does not
    print (GSSAPI's, in an ssh built without it) is off."""
    if ssh_settings(g) != ssh_settings(pinned):
        return False
    if pinned.get("controlmaster") != ["false"] or pinned.get("controlpath", ["none"]) != ["none"]:
        return False
    if pinned.get("proxyjump") or (g.get("proxyjump") and not pinned.get("proxycommand")):
        return False
    carried = SSH_CARRIED if key else {**SSH_CARRIED, **SSH_AGENT_CARRIED}
    if any(pinned.get(k) != vs for k, vs in g.items() if k in carried):
        return False
    off = {"forwardagent": ["no"], "passwordauthentication": ["no"], "kbdinteractiveauthentication": ["no"],
           "hostbasedauthentication": ["no"], "gssapidelegatecredentials": ["no"]}
    if any(pinned.get(k, ["no"]) != v for k, v in off.items()):
        return False
    if not key:
        return True
    return (pinned.get("identitiesonly") == ["yes"] and pinned.get("identityfile") == [key.replace("%", "%%")]
            and pinned.get("preferredauthentications") == ["publickey"]
            and pinned.get("pubkeyauthentication") in (["yes"], ["true"])
            and pinned.get("gssapiauthentication", ["no"]) == ["no"])


def repo_identity(origin, machine, common):
    key = normalise_origin(origin) if origin else None
    return f"repo:{key}" if key else f"repo:{machine}:{common}"


def scion_identity(url):
    """git:<url>, from .gitmodules, with any userinfo (a token) dropped."""
    u = url.strip()
    if "://" in u:
        p = urlsplit(u)
        if p.username or p.password:
            netloc = p.hostname + (f":{p.port}" if p.port else "")
            u = p._replace(netloc=netloc).geturl()
    return f"git:{u}"


def is_local_identity(ident):
    """A repo kit with no remote: its grant goes in its machine's section."""
    return ident.startswith("repo:") and ":/" in ident[5:] and not re.match(r"repo:[^/]*:\d+/", ident)


# ---------------------------------------------------------------- kits and requests

def _list(v, where, kind=str):
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(x, kind) for x in v):
        raise KitError(f"{where}: must be a list of {kind.__name__}s")
    return v


def parse_network(v, where):
    if not isinstance(v, str):
        raise KitError(f"{where}: {v!r}: the forms host-loopback:PORT and {{ host; via = \"forward\"; }} are reserved for a later phase")
    if v.startswith("host-loopback:"):
        raise KitError(f"{where}: {v}: host-loopback is reserved for a later phase")
    m = re.fullmatch(r"(.+?)(?::([0-9]{1,5}))?", v)
    host, port = m.group(1), m.group(2)
    if not HOST_RE.fullmatch(host) or (port is not None and not 1 <= int(port) <= 65535):
        raise KitError(f"{where}: {v!r}: give \"host\" or \"host:port\" (the host may use * and ?)")
    return f"{host.lower()}:{int(port) if port else 443}"


class Request:
    __slots__ = ("kind", "value", "canonical", "cls", "data", "kit", "file", "command")

    def __init__(self, kind, value, canonical, cls, data=None):
        self.kind, self.value, self.canonical, self.cls, self.data = kind, value, canonical, cls, data or {}
        self.kit = self.file = self.command = None

    def __repr__(self):
        return f"Request({self.canonical!r})"


def _cap_canonical(c):
    spec = CAPABILITIES[c["name"]]
    parts = ["capability", c["name"]]
    if spec["key"] and spec["key"] in c:
        parts.append(_cap_value(c[spec["key"]]))
    for k in sorted(c):
        if k in ("name", spec["key"]):
            continue
        parts.append(f"{k}={_cap_value(c[k])}")
    return " ".join(parts)


def _cap_value(v):
    if isinstance(v, list):
        return ",".join(_cap_value(x) for x in v)
    if isinstance(v, dict):
        return json.dumps(v, sort_keys=True, separators=(",", ":"))
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def parse_requests(reqs, where, home):
    """A kit's (or command's) `requests` as Request objects. Unknown kinds and fields are errors."""
    if reqs is None:
        return []
    if not isinstance(reqs, dict):
        raise KitError(f"{where}: requests must be an attribute set")
    out = []
    for kind in reqs:
        if kind not in REQUEST_KINDS:
            raise KitError(f"{where}: requests.{kind} is not a request kind ({', '.join(REQUEST_KINDS)})")
    for kind in ("read", "write", "socket"):
        for p in _list(reqs.get(kind), f"{where}: requests.{kind}"):
            n = canon_path(expand(norm_path(p, f"{where}: requests.{kind}"), home), home)
            out.append(Request(kind, n, f"{kind} {n}", "ordinary" if kind == "read" else "powerful"))
    for h in reqs.get("network") or []:
        v = parse_network(h, f"{where}: requests.network")
        wild = any(ch in v for ch in "*?")
        out.append(Request("network", v, f"network {v}", "powerful" if wild else "ordinary"))
    for e in reqs.get("env") or []:
        if isinstance(e, str):
            name, secret = e, False
        elif isinstance(e, dict) and set(e) <= {"name", "secret"} and isinstance(e.get("name"), str):
            name, secret = e["name"], bool(e.get("secret", False))
        else:
            raise KitError(f"{where}: requests.env: {e!r} is not a name or {{ name; secret; }}")
        if not ENV_RE.fullmatch(name):
            raise KitError(f"{where}: requests.env: {name!r} is not a variable name")
        out.append(Request("env", name, f"env {name}", "ordinary", {"secret": secret}))
    for s in reqs.get("state") or []:
        if not isinstance(s, dict) or not set(s) <= {"name", "at", "shared"} or "name" not in s:
            raise KitError(f"{where}: requests.state: {s!r} is not {{ name; at; shared; }}")
        if not NAME_RE.fullmatch(s["name"]) or "@" in s["name"]:
            raise KitError(f"{where}: requests.state: {s['name']!r} is not a state name")
        at = norm_path(s.get("at", f"~/.local/state/{s['name']}"), f"{where}: requests.state.{s['name']}.at")
        if not at.startswith("~/"):
            raise KitError(f"{where}: requests.state.{s['name']}.at must be in the run's HOME (\"~/…\")")
        shared = bool(s.get("shared", False))
        out.append(Request("state", s["name"], f"state {s['name']}" + (" shared" if shared else ""),
                           "powerful" if shared else "ordinary", {"at": at, "shared": shared}))
    for c in reqs.get("capabilities") or []:
        if not isinstance(c, dict) or not isinstance(c.get("name"), str):
            raise KitError(f"{where}: requests.capabilities: {c!r} is not {{ name = \"…\"; … }}")
        spec = CAPABILITIES.get(c["name"])
        if spec is None:
            raise KitError(f"{where}: requests.capabilities: {c['name']!r} is not a capability ({', '.join(CAPABILITIES)})")
        for k, v in c.items():
            if k == "name":
                continue
            if k not in spec["fields"]:
                raise KitError(f"{where}: capability {c['name']}: field {k!r} is unknown to this version")
            if not isinstance(v, spec["fields"][k]):
                raise KitError(f"{where}: capability {c['name']}: field {k} has the wrong type")
        cc = _cap_canonical(c)
        out.append(Request("capability", c["name"], cc, spec["class"], dict(c)))
    u = reqs.get("unsandboxed")
    if u not in (None, False):
        if u is not True:
            raise KitError(f"{where}: requests.unsandboxed must be true or false")
        out.append(Request("unsandboxed", "", "unsandboxed", "powerful"))
    return out


def kit_version(kit, where):
    """A kit's version ("1.0" when missing), refused when this pot does not read it."""
    v = kit.get("version", "1.0")
    if v in KIT_VERSIONS:
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        raise KitError(f"{where}: version is a string: \"{v}\"")
    m = re.fullmatch(r"1\.([0-9]+)", v) if isinstance(v, str) else None
    if m and int(m.group(1)) > 1:
        raise KitError(f"{where}: kit version {v} is newer than this pot reads ({', '.join(KIT_VERSIONS)}): take a newer pot")
    raise KitError(f"{where}: kit version {v!r}: this pot reads kit {', '.join(KIT_VERSIONS[:-1])} and {KIT_VERSIONS[-1]}")


def validate_kit(kit, where, home, root=True):
    """A kit manifest, checked: unknown fields are errors. Returns its requests (kit and commands).
    root: a root's kit, the only one that may declare `agent`."""
    if not isinstance(kit, dict):
        raise KitError(f"{where}: a kit is an attribute set")
    ver = kit_version(kit, where)
    for k in kit:
        if k not in KIT_FIELDS[ver]:
            raise KitError(f"{where}: {k} is not a kit field ({', '.join(sorted(KIT_FIELDS[ver] - {'file', 'kind'}))})")
    if "tools" in kit and "packages" in kit:
        raise KitError(f"{where}: tools and packages are one field (packages is its old name): give tools")
    _list(kit.get("tools", kit.get("packages")), f"{where}: tools")
    if "agent" in kit:
        if not root:
            raise KitError(f"{where}: agent: only a root's kit may declare it (an agent kit is the root's)")
        check_agent(kit["agent"], where)
    env = kit.get("env") or {}
    if not isinstance(env, dict) or not set(env) <= {"set"}:
        raise KitError(f"{where}: env takes only env.set (a requested variable is requests.env)")
    for n, v in (env.get("set") or {}).items():
        if not ENV_RE.fullmatch(n) or not isinstance(v, str):
            raise KitError(f"{where}: env.set.{n}: a variable name with a string value")
        if owned(n):
            raise KitError(f"{where}: env.set.{n}: that name is pot's own")
    for path, f in (kit.get("files") or {}).items():
        norm_path(path, f"{where}: files")
        if not isinstance(f, dict) or "source" not in f or not set(f) <= {"source", "mode", "keys"}:
            raise KitError(f"{where}: files.\"{path}\": {{ source; mode; keys; }}")
        if f.get("mode", "fixed") not in FILE_MODES:
            raise KitError(f"{where}: files.\"{path}\".mode: one of {', '.join(FILE_MODES)}")
    for p in _list(kit.get("protect"), f"{where}: protect"):
        check_protect(p, f"{where}: protect")
    reqs = parse_requests(kit.get("requests"), where, home)
    for r in reqs:
        r.command = None
    cmds = kit.get("commands") or {}
    if not isinstance(cmds, dict):
        raise KitError(f"{where}: commands is an attribute set of commands")
    for name, c in cmds.items():
        if not NAME_RE.fullmatch(name) or "@" in name or ":" in name:
            raise KitError(f"{where}: commands.{name}: not a command name")
        if not isinstance(c, dict):
            raise KitError(f"{where}: commands.{name} is an attribute set")
        for k in c:
            if k not in COMMAND_FIELDS[ver]:
                raise KitError(f"{where}: commands.{name}.{k} is not a command field"
                               + (" (kit 1.1: dirs)" if k in COMMAND_FIELDS["1.0"] else ""))
        fd = c.get("fixedDirs") or {}
        if not isinstance(fd, dict) or not all(isinstance(v, (str, type(None))) for v in fd.values()):
            raise KitError(f"{where}: commands.{name}.fixedDirs: {{ \"~/run/path\" = \"~/host/dir\" or null; }}")
        for at in fd:
            if not norm_path(at, f"{where}: commands.{name}.fixedDirs").startswith("~/"):
                raise KitError(f"{where}: commands.{name}.fixedDirs: {at} must be in the run's HOME")
        mem = c.get("memory")
        if mem is not None:
            # kit 1.0's memory (normalise_kit reads it as a mirror dir): { at = "~/run/path"; host = "~/host/dir"; }
            if not isinstance(mem, dict) or set(mem) != {"at", "host"} \
                    or not all(isinstance(mem[f], str) for f in ("at", "host")):
                raise KitError(f"{where}: commands.{name}.memory: {{ at = \"~/run/path\"; host = \"~/host/dir\"; }}")
            if not norm_path(mem["at"], f"{where}: commands.{name}.memory.at").startswith("~/"):
                raise KitError(f"{where}: commands.{name}.memory: at must be in the run's HOME")
            norm_path(mem["host"], f"{where}: commands.{name}.memory.host")
        check_dirs(c.get("dirs"), f"{where}: commands.{name}.dirs")
        if c.get("access", "write") not in ("read", "write"):
            raise KitError(f"{where}: commands.{name}.access: read or write")
        for r in parse_requests(c.get("requests"), f"{where}: commands.{name}", home):
            r.command = name
            reqs.append(r)
    for name, c in (kit.get("commands") or {}).items():
        if isinstance(c, dict) and "hook" in c and c["hook"] not in HOOKS:
            raise KitError(f"{where}: commands.{name}.hook: one of {', '.join(HOOKS)}")
    for n, body in (kit.get("recipes") or {}).items():
        # every version (F1, v2.18.0): the producer writes kits.just from these, and just runs it on the host. A recipe's name
        # is a name; run is one of this kit's own commands, then literal words of a safe set (no shell syntax)
        if not RECIPE_NAME.fullmatch(str(n)):
            raise KitError(f"{where}: recipes.{n}: a recipe's name is letters, digits, _ and - (starting with a letter)")
        form = (f"{where}: recipes.{n}: {{ run; description; params; produces; }} (kit 1.3), or one line" if ver == "1.3"
                else f"{where}: recipes.{n}: {{ run; description; }} (kit 1.2), or one line")
        attrs = body if isinstance(body, dict) else None
        if attrs is not None:
            if ver == "1.2" and set(attrs) <= RECIPE_FIELDS_13:
                for f in ("params", "produces"):
                    if f in attrs:
                        raise KitError(f'{where}: recipes.{n}.{f} is kit 1.3\'s (version = "1.3")')
            if ver not in ("1.2", "1.3") or not set(attrs) <= (RECIPE_FIELDS_13 if ver == "1.3" else RECIPE_FIELDS) \
                    or not isinstance(attrs.get("run"), str) \
                    or not isinstance(attrs.get("description", ""), str) or "\n" in attrs.get("description", ""):
                raise KitError(form)
            body = attrs["run"]
        if not isinstance(body, str) or "\n" in body:
            raise KitError(form)
        words = body.split(" ")
        if any(not RECIPE_WORD.fullmatch(w) for w in words):
            raise KitError(f"{where}: recipes.{n}: literal words only (letters, digits and . _ / = : , @ + % -, one space apart)")
        cmds = sorted(kit.get("commands") or {})
        if words[0] not in cmds:
            raise KitError(f"{where}: recipes.{n}: runs {words[0]}, which is not one of this kit's "
                           f"commands ({', '.join(cmds) or 'none'})")
        if attrs is not None:
            if attrs.get("produces") is not None and attrs["produces"] not in PRODUCES:
                raise KitError(f'{where}: recipes.{n}.produces: "check/1", the one contract pot writes (or leave it out)')
            check_params(attrs.get("params"), f"{where}: recipes.{n}.params")
            if attrs.get("params") and "--" in words:
                # pot inserts -- before the positionals: one in the words would end the options before the flag params
                raise KitError(f"{where}: recipes.{n}: a recipe with params has no -- in its run "
                               "(pot inserts it before the positionals)")
    return reqs


def _one_line(v):
    """A string with no ASCII control character (C0, such as a newline, a tab, an escape or NUL, and DEL): kitsFor's
    [:cntrl:], which is byte-wise, so a C1 character (U+0080 to U+009F) is text in both."""
    return isinstance(v, str) and re.search(r"[\x00-\x1f\x7f]", v) is None


def check_params(params, where):
    """kit 1.3's recipe params: { NAME = { type; description; required; default; pattern; options; flag | position; }; }.
    A field given as null is a field left out, but for required (true or false). Each param in name order, then the recipe's positions and flags."""
    if params is None:
        return
    if not isinstance(params, dict):
        raise KitError(f"{where}: {{ NAME = {{ type; … }}; }}")
    for name in sorted(params, key=str):
        p, at = params[name], f"{where}.{name}"
        if not isinstance(name, str) or not PARAM_NAME.fullmatch(name):
            raise KitError(f"{at}: a param's name is lowercase letters, digits and _ (starting with a letter)")
        if not isinstance(p, dict) or not set(p) <= PARAM_FIELDS:
            raise KitError(f"{at}: {{ type; description; required; default; pattern; options; flag | position; }}")
        t = p.get("type")
        if not isinstance(t, str) or t not in PARAM_TYPES:
            raise KitError(f"{at}.type: one of {', '.join(PARAM_TYPES)}")
        if p.get("description") is not None and not _one_line(p["description"]):
            raise KitError(f"{at}.description: one line of text")
        if "required" in p and not isinstance(p["required"], bool):
            raise KitError(f"{at}.required: true or false")
        flag, pos = p.get("flag"), p.get("position")
        if (flag is None) == (pos is None):
            raise KitError(f"{at}: exactly one of flag and position")
        if flag is not None and not (isinstance(flag, str) and PARAM_FLAG.fullmatch(flag)):
            raise KitError(f"{at}.flag: -X or --NAME (letters, digits and -)")
        if pos is not None and (not isinstance(pos, int) or isinstance(pos, bool) or pos < 1):
            raise KitError(f"{at}.position: an integer from 1")
        if t == "bool" and pos is not None:
            raise KitError(f"{at}: a bool is a flag (position is for values)")
        if p.get("pattern") is not None:
            if t not in ("string", "path"):
                raise KitError(f"{at}.pattern: for string and path")
            ok = _one_line(p["pattern"])
            if ok:
                try:
                    re.compile(p["pattern"])
                except (re.error, RecursionError, OverflowError):
                    ok = False
            if not ok:
                raise KitError(f"{at}.pattern: a regular expression, matched against the whole value")
        if t in ("enum", "set"):
            o = p.get("options")
            if not isinstance(o, list) or not o or not all(_one_line(x) for x in o) or len(set(o)) != len(o):
                raise KitError(f"{at}.options: a list of distinct strings, at least one")
        elif p.get("options") is not None:
            raise KitError(f"{at}.options: for enum and set")
        if p.get("required") is True and p.get("default") is not None:
            raise KitError(f"{at}: required, or a default: not both")
        if p.get("default") is not None:
            _, reason = param_value(p, p["default"])
            if reason:
                raise KitError(f"{at}.default: {reason}")
    positional = sorted((p["position"], n) for n, p in params.items() if p.get("position") is not None)
    if [i for i, _ in positional] != list(range(1, len(positional) + 1)):
        raise KitError(f"{where}: positions are 1 to {len(positional)}, each once")
    for n in sorted(n for _, n in positional[:-1]):     # a set gives any number of words: none may follow them
        if params[n]["type"] == "set":
            raise KitError(f"{where}.{n}: a set positional comes last")
    for n in sorted(n for _, n in positional[:-1]):     # the first by name, as kitsFor's
        if not params[n].get("required") and params[n].get("default") is None:
            raise KitError(f"{where}.{n}: an optional positional with no default comes last")
    flags = {}
    for n in sorted(params):
        if params[n].get("flag") is not None:
            flags.setdefault(params[n]["flag"], []).append(n)
    for f in sorted(flags):                                 # the first flag, sorted
        if len(flags[f]) > 1:
            raise KitError(f"{where}: two params give the flag {f} ({flags[f][0]} and {flags[f][1]})")


def _utf8(v):
    """Whether V is text UTF-8 can carry: no lone surrogate (json.loads takes "\\ud800"; argv bytes that are not UTF-8
    come as surrogates)."""
    try:
        v.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def param_value(p, v):
    """One value of param P (a kit 1.3 param, checked): (the value, normalised, None), or (None, the reason)."""
    t = p.get("type")
    if t in ("string", "path"):
        if not isinstance(v, str) or "\x00" in v or not _utf8(v):
            return None, "a string" if t == "string" else "a path (a string)"
        if p.get("pattern") is not None:
            if re.fullmatch(p["pattern"], v) is None:
                return None, f"the whole value must match {p['pattern']}"
        elif p.get("flag") is not None and v.startswith("-"):     # a program may read it as an option
            return None, "a value that starts with - (give a pattern that allows it)"
        return v, None
    if t == "bool":
        return (v, None) if isinstance(v, bool) else (None, "true or false")
    if t == "int":
        return (v, None) if isinstance(v, int) and not isinstance(v, bool) else (None, "an int")
    if t == "date":
        import datetime
        if isinstance(v, str) and PARAM_DATE.fullmatch(v):
            try:
                datetime.date(int(v[:4]), int(v[5:7]), int(v[8:]))
                return v, None
            except ValueError:
                pass
        return None, "a date (YYYY-MM-DD)"
    opts = p.get("options") or []
    if t == "enum":
        return (v, None) if isinstance(v, str) and v in opts else (None, f"one of {', '.join(opts)}")
    if t == "set":
        if isinstance(v, list) and all(isinstance(x, str) and x in opts for x in v) and len(set(v)) == len(v):
            return [o for o in opts if o in v], None
        return None, f"a list of distinct values among {', '.join(opts)}"
    return None, f"a value of a type this pot does not read ({t})"


def check_dirs(dirs, where):
    """kit 1.1's dirs: { "~/run/path" = { from; mode = links|mirror; real; copy; label; }; }."""
    if dirs is None:
        return
    if not isinstance(dirs, dict):
        raise KitError(f"{where}: {{ \"~/run/path\" = {{ from; mode; … }}; }}")
    for at, d in dirs.items():
        if not norm_path(at, where).startswith("~/"):
            raise KitError(f"{where}: {at} must be in the run's HOME")
        if not isinstance(d, dict) or not set(d) <= DIR_FIELDS:
            raise KitError(f"{where}.\"{at}\": {{ {'; '.join(sorted(DIR_FIELDS))}; }}")
        mode = d.get("mode", "links")
        if mode not in ("links", "mirror"):
            raise KitError(f"{where}.\"{at}\".mode: links or mirror")
        if d.get("from") is not None:
            norm_path(d["from"].replace("{workspace}", "w"), f"{where}.\"{at}\".from")
        if "{workspace}" in at + (d.get("from") or "") and mode != "mirror":
            raise KitError(f"{where}.\"{at}\": {{workspace}} is a mirror's")
        real = d.get("real", [])
        if mode == "links" and not (real is True or (isinstance(real, list) and all(isinstance(x, str) for x in real))):
            raise KitError(f"{where}.\"{at}\".real: a list of names, or true")
        if mode == "mirror":
            if "real" in d:
                raise KitError(f"{where}.\"{at}\".real: a links dir's")
            _list(d.get("copy"), f"{where}.\"{at}\".copy")
            if not re.fullmatch(r"[a-z][a-z0-9-]*", d.get("label", "mirror")):
                raise KitError(f"{where}.\"{at}\".label: one lowercase word")
        elif "copy" in d or "label" in d:
            raise KitError(f"{where}.\"{at}\": copy and label are a mirror's")


def check_agent(a, where):
    """kit 1.1's agent: { markers; select.env; resume = { transcripts; args; render; }; hooks; }."""
    if not isinstance(a, dict) or not set(a) <= AGENT_FIELDS:
        raise KitError(f"{where}: agent: {{ {'; '.join(sorted(AGENT_FIELDS))}; }}")
    for m in _list(a.get("markers"), f"{where}: agent.markers"):
        if not ENV_RE.fullmatch(m):
            raise KitError(f"{where}: agent.markers: {m!r} is not a variable name")
    sel = a.get("select") or {}
    if not isinstance(sel, dict) or not set(sel) <= {"env"} or not isinstance(sel.get("env") or {}, dict) \
            or not all(ENV_RE.fullmatch(k) and isinstance(v, str) for k, v in (sel.get("env") or {}).items()):
        raise KitError(f"{where}: agent.select: {{ env.NAME = \"value\"; }}")
    res = a.get("resume") or {}
    if not isinstance(res, dict) or not set(res) <= {"transcripts", "args", "render"}:
        raise KitError(f"{where}: agent.resume: {{ transcripts; args; render; }}")
    if "transcripts" in res and not norm_path(res["transcripts"].replace("**/", "").replace("*", "x"),
                                             f"{where}: agent.resume.transcripts").startswith("~/"):
        raise KitError(f"{where}: agent.resume.transcripts must be in the run's HOME")
    _list(res.get("args"), f"{where}: agent.resume.args")
    _list(a.get("hooks"), f"{where}: agent.hooks")


def normalise_kit(kit):
    """A checked kit in pot's one internal form: `tools` (not packages), and each command's `dirs` (a 1.0
    command's fixedDirs, skillDirs, realDirs and memory as dirs). Requests are untouched."""
    k = dict(kit)
    if "packages" in k:
        k["tools"] = k.pop("packages")
    cmds = {}
    for n, c in (k.get("commands") or {}).items():
        c = dict(c)
        fd, sd, rd, mem = (c.pop("fixedDirs", None) or {}), c.pop("skillDirs", None) or [], \
            set(c.pop("realDirs", None) or []), c.pop("memory", None)
        dirs = dict(c.get("dirs") or {})
        for at, hostdir in fd.items():
            dirs[at] = {"from": hostdir, "mode": "links", "real": True if at in rd else list(sd)}
        if mem:
            # v2.15.0's memory: a project memory folder per workspace, MEMORY.md a writable copy
            dirs[f"{mem['at']}/{{workspace}}/memory"] = {"from": f"{mem['host']}/{{workspace}}/memory", "mode": "mirror",
                                                         "copy": ["MEMORY.md"], "label": "memory"}
        if dirs:
            c["dirs"] = dirs
        cmds[n] = c
    if cmds:
        k["commands"] = cmds
    return k


def kit_tools(m):
    return m.get("tools", m.get("packages")) or []


def check_protect(p, where):
    ok = isinstance(p, str) and p != "" and not p.startswith("/") and not p.startswith("~") \
        and ".." not in p.split("/") and (re.fullmatch(r"[^*?\[]*", p) or re.fullmatch(r"\*\*/[^/*?\[]+", p))
    if not ok:
        raise KitError(f"{where}: {p!r}: a path in the repository, relative to its top, or \"**/NAME\"")


def digest(canons):
    s = "\n".join(sorted(set(canons))) + "\n"
    return "sha256-" + base64.b64encode(hashlib.sha256(s.encode()).digest()).decode()


# ---------------------------------------------------------------- the grants file (§7.4)

def parse_grants(text):
    """The grants file, checked. A file that does not parse stops every run (Refusal)."""
    if text is None:
        return {"version": GRANTS_VERSION, "canonical": CANONICAL, "grants": {}, "machines": {}}
    try:
        g = json.loads(text)
    except ValueError as e:
        raise Refusal(f"the grants file does not parse ({e}): every run stops until it is fixed")
    if not isinstance(g, dict) or g.get("version") != GRANTS_VERSION or g.get("canonical") != CANONICAL:
        raise Refusal("the grants file is not version 1, canonical 1: every run stops until it is fixed")
    for k in g:
        if k not in ("version", "canonical", "grants", "machines"):
            raise Refusal(f"the grants file has an unknown field {k!r}: every run stops until it is fixed")
    sections = [("grants", g.get("grants", {}))] + [(f"machines.{m}", s) for m, s in g.get("machines", {}).items()]
    for name, sec in sections:
        if not isinstance(sec, dict):
            raise Refusal(f"the grants file's {name} is not an object: every run stops until it is fixed")
        for ident, e in sec.items():
            if not isinstance(e, dict) or not isinstance(e.get("requests"), list) \
                    or not set(e) <= {"digest", "requests", "source", "granted", "delegate"}:
                raise Refusal(f"the grants file's entry {ident} is malformed: every run stops until it is fixed")
            if e.get("digest") != digest(e["requests"]):
                short = ident.split(":", 1)[-1].rstrip("/").rsplit("/", 1)[-1]
                raise Refusal(f"the grants file's entry {ident}: its digest does not match its requests (an edit by hand?): "
                              f"every run stops until it is fixed: pot grant --revoke {short}, then pot grant {short}")
    g.setdefault("grants", {})
    g.setdefault("machines", {})
    return g


def grant_entry(grants, ident, machine):
    m = grants.get("machines", {}).get(machine, {})
    if ident in m:
        return m[ident], f"machines.{machine}"
    if ident in grants.get("grants", {}):
        return grants["grants"][ident], "grants"
    return None, None


def grant_status(ident, kind, canons, powerful, source, grants, machine, verified=True, accepts=()):
    """match | none (nothing requested) | never | grown | source | unverified, and the diff. ACCEPTS: stored
    sources that the host found equivalent to SOURCE (a repo kit's tree whose defining files and built kit are
    unchanged: the narrowed comparison, v2.17.0)."""
    canons = sorted(set(canons))
    if not canons:
        return {"status": "none", "added": [], "entry": None}
    if not verified:
        return {"status": "unverified", "added": canons, "entry": None}
    entry, where = grant_entry(grants, ident, machine)
    if entry is None:
        return {"status": "never", "added": canons, "entry": None}
    added = [c for c in canons if c not in entry["requests"]]
    if added:
        return {"status": "grown", "added": added, "entry": entry, "section": where}
    if powerful and kind != "root" and source is not None and entry.get("source") != source \
            and entry.get("source") not in list(accepts):
        return {"status": "source", "added": [], "entry": entry, "section": where, "was": entry.get("source"),
                "now": source}
    return {"status": "match", "added": [], "entry": entry, "section": where}


def write_grant(grants, ident, canons, source, machine, when, local):
    """Record a grant: the shared section when there is no shared entry or the set is a superset of it;
    this machine's section only when the sets diverge (each holds items the other lacks), and always for
    a machine-bound identity (no remote). A machine entry overrides the shared one for its machine."""
    canons = sorted(set(canons))
    e = {"digest": digest(canons), "requests": canons}
    if source:
        e["source"] = source
    e["granted"] = when
    mach = grants.setdefault("machines", {})
    shared = grants.setdefault("grants", {})
    if local:
        mach.setdefault(machine, {})[ident] = e
        return f"machines.{machine}"
    old = shared.get(ident)
    if old is None or set(canons) >= set(old["requests"]):
        # a superset is safe in the shared entry: a run only gets what its own machine's kit asks for
        shared[ident] = e
        mine = mach.get(machine, {})
        if ident in mine:
            del mine[ident]
            if not mine:
                del mach[machine]
        return "grants"
    if set(canons) <= set(old["requests"]) and old.get("source") == e.get("source"):
        return "grants"      # asking for less needs no approval: the shared entry covers it
    mach.setdefault(machine, {})[ident] = e
    return f"machines.{machine}"


def revoke_grant(grants, ident, machine):
    m = grants.get("machines", {}).get(machine, {})
    if ident in m:
        del m[ident]
        if not m:
            del grants["machines"][machine]
        return f"machines.{machine}"
    if ident in grants.get("grants", {}):
        del grants["grants"][ident]
        return "grants"
    return None


def grants_dump(grants):
    return json.dumps(grants, indent=2, sort_keys=True) + "\n"


def arrived(old, new):
    """Identities whose entries differ between two parsed grants files (for "changed since this machine last read it")."""
    def flat(g):
        out = {f"grants/{k}": v for k, v in g.get("grants", {}).items()}
        for m, s in g.get("machines", {}).items():
            out.update({f"{m}/{k}": v for k, v in s.items()})
        return out
    a, b = flat(old), flat(new)
    return sorted({k.split("/", 1)[1] for k in set(a) | set(b) if a.get(k, {}).get("digest") != b.get(k, {}).get("digest")
                   or a.get(k, {}).get("source") != b.get(k, {}).get("source")})


# ---------------------------------------------------------------- contexts

def resolve_context(root, name):
    ctxs = dict(BUILTIN_CONTEXTS)
    for n, c in (root.get("contexts") or {}).items():
        ctxs[n] = {**ctxs.get(n, {}), **c}
    if name not in ctxs:
        raise Refusal(f"pot: no context {name!r} in this root (contexts: {', '.join(sorted(ctxs))})", 2)
    seen, chain, names, c = set(), [], [], ctxs[name]
    out = {}
    cur = name
    while True:
        if cur in seen:
            raise Refusal(f"pot: context {name}: extends forms a loop", 2)
        seen.add(cur)
        chain.append(ctxs[cur])
        names.append(cur)
        nxt = ctxs[cur].get("extends")
        if not nxt:
            break
        if nxt not in ctxs:
            raise Refusal(f"pot: context {cur} extends {nxt!r}, which this root does not define", 2)
        cur = nxt
    for c in reversed(chain):
        out.update({k: v for k, v in c.items() if k != "extends"})
    for k in out:
        if k not in CONTEXT_FIELDS:
            raise Refusal(f"pot: context {name}: {k} is not a context field", 2)
    res = {**CONTEXT_DEFAULTS, **out, "name": name}
    if res["mode"] not in MODES or res["access"] not in ACCESS or res["network"] not in ("granted", "none"):
        raise Refusal(f"pot: context {name}: mode, access or network has an unknown value", 2)
    # inspect's view is the one context that carries reach (§5): only `inspect` itself, or one extending it
    res["view"] = "inspect" if (name == "inspect" or "inspect" in seen) else None
    # withhold: capabilities kept out of the context's runs (a limit: grants, and so digests, do not move). It
    # overrides along extends, as every field does; inspect's view withholds mcp and git.sign whatever it says
    wh = res.get("withhold", [])
    if not isinstance(wh, list) or not all(isinstance(n, str) for n in wh):
        raise Refusal(f"pot: context {name}: withhold: a list of capability names ({', '.join(CAPABILITIES)})", 2)
    for n in wh:
        if n not in CAPABILITIES:
            raise Refusal(f"pot: context {name}: withhold: {n} is not a capability ({', '.join(CAPABILITIES)})", 2)
    # where each name is withheld: the field of the nearest context along extends that sets it, or the view
    field = next((n for n, c in zip(names, chain) if "withhold" in c), name)
    res["withheldBy"] = {n: "the inspect view" if res["view"] and n in VIEW_WITHHOLDS else f"contexts.{field}.withhold"
                         for n in set(wh) | (set(VIEW_WITHHOLDS) if res["view"] else set())}
    res["withhold"] = sorted(res["withheldBy"])
    # the final set, inspect's floor included: a root that makes inspect (or one extending it) mode none is refused
    if res["withhold"] and res["mode"] == "none":
        floor = [n for n in res["withhold"] if res["withheldBy"][n] == "the inspect view"]
        raise Refusal(f"pot: context {name}: withhold: a host context runs no sandbox, so it has nothing to withhold"
                      + (f" (inspect's view withholds {' '.join(floor)})" if floor else ""), 2)
    return res


def context_names(root):
    return sorted(set(BUILTIN_CONTEXTS) | set(root.get("contexts") or {}))


# ---------------------------------------------------------------- composition

def kit_display(k):
    if k["kind"] == "root":
        return k["id"][len("root:"):]
    return k.get("name") or k["id"]


def find_command(root_kits, ws_kits, name):
    """§4.2: the command kit for NAME (or KIT:NAME). Root kits first, then workspace kits. Returns
    (kit, command name) or (None, name)."""
    kitname = None
    if ":" in name and not name.startswith("/"):
        kitname, name = name.split(":", 1)
    for rank in (root_kits, ws_kits):
        hits = [k for k in rank if name in (k["manifest"].get("commands") or {})
                and (kitname is None or kitname in (kit_display(k), k["id"], k.get("base")))]
        if len(hits) > 1:
            bases = {k.get("base") or k["id"] for k in hits}
            if len(bases) == 1 and all(k.get("instance") for k in hits):
                return hits, name   # instances of one kit: the caller chooses
            raise Refusal(f"pot: {' and '.join(kit_display(k) for k in hits)} both ship {name}: pot KIT:{name}", 2)
        if hits:
            return hits[0], name
    if kitname is not None:
        raise Refusal(f"pot: no kit {kitname!r} ships a command {name!r}", 2)
    return None, name


def instance_form(cmd, instance, form):
    """The instance as the person typed it: CMD@NAME, --instance NAME or --account NAME."""
    return f"{cmd}@{instance}" if form == "@" else f"{form or '--instance'} {instance}"


def choose_instance(hits, instance, defaults, env_match=None, form=None):
    """§4.4, the instance of a command whose kit the root applies under several names: @NAME or
    --instance NAME; else the caller's variables (env_match: [(name, number of variables)] of the
    instances whose agent.select.env all match); else the kit's default."""
    by = {k["instance"]: k for k in hits}
    base, cmd = hits[0].get("base"), hits[0].get("cmd")
    names = ", ".join(f"{base}@{n}" for n in sorted(by))
    if instance:
        if instance not in by:
            raise Refusal(f"pot: {instance_form(cmd, instance, form)}: this root declares {names}", 2)
        return by[instance]
    default = (defaults or {}).get(base)
    match = [(n, c) for n, c in env_match or [] if n in by]
    if match:
        top = max(c for _, c in match)
        best = sorted(n for n, c in match if c == top)
        if len(best) == 1:
            return by[best[0]]
        if default in best:
            return by[default]
        raise Refusal(f"pot: {cmd}: the caller's variables match {' and '.join(f'{base}@{n}' for n in best)} equally: "
                      f"choose one with {cmd}@NAME or --instance NAME", 2)
    if default in by:
        return by[default]
    raise Refusal(f"pot: {base} has the instances {', '.join(sorted(by))}: choose one with {cmd}@NAME or --instance NAME", 2)


def select_matches(root, cmd, env, same_path):
    """The instances of CMD's root kit whose agent.select.env every variable equals the caller's:
    [(instance, number of variables)]. A value starting ~ or / is a path (same_path compares)."""
    out = []
    for n, k in sorted((root.get("kits") or {}).items()):
        base, _, inst = n.partition("@")
        sel = ((k.get("agent") or {}).get("select") or {}).get("env") or {}
        if not inst or cmd not in (k.get("commands") or {}) or not sel:
            continue
        ok = True
        for var, want in sel.items():
            have = env.get(var)
            if have is None or not (same_path(want, have) if want.startswith(("~", "/")) else have == want):
                ok = False
                break
        if ok:
            out.append((inst, len(sel)))
    return out


def agent_markers(root):
    """The variables that mean an agent is the caller: every root kit's agent.markers, the root's
    agentMarkers, and POT (a run)."""
    ms = []
    for k in (root.get("kits") or {}).values():
        ms += (k.get("agent") or {}).get("markers") or []
    return list(dict.fromkeys(list(root.get("baseAgentMarkers") or []) + ms + list(root.get("agentMarkers") or [])
                              + ["POT"]))


def compose(inp):
    """inp: {root, context, argv, flags, workspace, grants, machine, host, run, probe, backendName}.

    root: the root's manifest (kits keyed by name, contexts, hidden, rootRepos, repoKits, inspect,
      standard, tools, …).
    workspace: [{id, path, common, top, origin, repoKit: {manifest, file} | None, rootRepoKits: [...],
      scions: [{name, path, identity, url, commit, tag, verified, manifest}], tree, flakeDir, tools}]
    host: {home, user, env: {NAME: bool}, resolve: {path: realpath|None}, tz, terminal, agent}
    Returns (policy, report)."""
    root, home = inp["root"], inp["host"]["home"]
    ctx = resolve_context(root, inp["context"])
    flags = inp.get("flags") or {}
    report = {"notes": [], "stale": [], "kits": [], "refusals": [], "context": ctx, "command": None,
              "unsetEnv": [], "oneRun": [], "noBinding": [], "notHere": [], "bindingFiles": [],
              "withheld": []}
    machine = inp["machine"]
    grants = inp["grants"]

    clone_mode = (ctx["mode"] == "clone" and flags.get("mode") != "in-place") or flags.get("mode") == "clone"
    if ctx["mode"] == "none":
        raise Refusal("pot: host runs no sandbox and composes no policy")
    trust = ctx.get("trust", "workspace")
    if trust == "root":
        raise Refusal(f"pot ({ctx['name']}): trust = \"root\" comes in a later release")

    # ---- the kits of the run (§4.1)
    kits = []

    def add_kit(ident, kind, manifest, file, name=None, **extra):
        reqs = validate_kit(manifest, f"{file} ({ident})", home, root=kind == "root")
        manifest = normalise_kit(manifest)
        for r in reqs:
            r.kit, r.file = ident, file
        k = {"id": ident, "kind": kind, "manifest": manifest, "file": file, "requests": reqs, "name": name, **extra}
        kits.append(k)
        return k

    root_kits = []
    for n, m in sorted((root.get("kits") or {}).items()):
        base, _, inst = n.partition("@")
        root_kits.append(add_kit(f"root:{n}", "root", m, m.get("file") or "the root", n, base=base,
                                 instance=inst or None))
    ws_kits = []
    for w in inp["workspace"]:
        rk = w.get("repoKit") or {}
        manifests = []
        if rk.get("manifest") is not None:
            manifests.append((rk["manifest"], rk.get("file") or f"{w.get('flakeDir') or '.'} (its pot-kits)"))
        for m, f in w.get("rootRepoKits") or []:
            manifests.append((m, f))
        for m, f in manifests:
            validate_kit(m, f"{f} ({w['id']})", home, root=False)
        merged = merge_manifests(manifests)
        w["kit"] = add_kit(w["id"], "repo", merged, " + ".join(f for _, f in manifests) or "(none)",
                           name=repo_short_name(w), source={"tree": w["source"]} if w.get("source") else None,
                           sourceAccepts=w.get("sourceAccepts") or [], releaseMoves=w.get("releaseMoves") or [],
                           releaseGenerated=w.get("releaseGenerated") or [], workspace=w)
        ws_kits.append(w["kit"])
        for s in w.get("scions") or []:
            if s.get("manifest") is None:
                continue
            k = add_kit(s["identity"], "scion", s["manifest"], s.get("file") or s["path"], s["name"],
                        verified=s.get("verified", False),
                        source={"commit": s["commit"], "tag": s["tag"]} if s.get("tag") else None, scion=s,
                        sourceAccepts=s.get("sourceAccepts") or [], releaseMoves=s.get("releaseMoves") or [])
            ws_kits.append(k)

    # workspace kits may not ship names of root kits' commands, standard tools or pot (§4.2)
    root_cmds = {c for k in root_kits for c in (k["manifest"].get("commands") or {})}
    standard = set(root.get("standardNames") or []) | {"pot"}
    for k in ws_kits:
        for c in k["manifest"].get("commands") or {}:
            if c in root_cmds or c in standard:
                raise Refusal(f"pot ({ctx['name']}): {kit_display(k)} ships a command named {c}, "
                              f"which is {'pot' if c == 'pot' else 'a root kit command' if c in root_cmds else 'a standard tool'}: a workspace kit may not")

    # ---- the command kit
    argv = list(inp.get("argv") or [])
    cmdkit, cmdname = None, argv[0] if argv else None
    if argv and (flags.get("commandKit") or flags.get("commandSlot")):
        # a children-table row, or a wrapper's start (v2.18.0): the kit is the host's, by identity or by its slot in
        # this workspace's bundle (a workspace kit), never by a name the caller gives
        cmdkit = next((k for k in kits if argv[0] in (k["manifest"].get("commands") or {})
                       and (k["id"] == flags.get("commandKit")
                            or (flags.get("commandSlot") and k["kind"] != "root" and slot_of(k) == flags["commandSlot"]))), None)
        if cmdkit is None and flags.get("commandKit"):
            raise Refusal(f"pot: no kit {flags['commandKit']} ships {argv[0]}", 2)
        if cmdkit is None:
            raise Refusal(f"pot: {argv[0]}: this workspace's kits have no command {argv[0]} (the wrapper comes from "
                          "another workspace's tools): run it in its repository")
    elif argv and "/" not in argv[0]:
        hit, cmdname = find_command(root_kits, ws_kits, argv[0])
        if isinstance(hit, list):
            for k in hit:
                k["cmd"] = cmdname
            hit = choose_instance(hit, flags.get("instance"), root.get("defaultInstance"), flags.get("envMatch"),
                                  flags.get("instanceForm"))
        elif hit is not None and flags.get("instance") and hit.get("instance") and hit["instance"] != flags["instance"]:
            raise Refusal(f"pot: {instance_form(cmdname, flags['instance'], flags.get('instanceForm'))}: "
                          f"this root declares {kit_display(hit)}", 2)
        cmdkit = hit
    typed = instance_form(cmdname, flags.get("instance"), flags.get("instanceForm")) if flags.get("instance") else ""
    if cmdkit is not None and flags.get("instance") and cmdkit.get("instance") is None:
        raise Refusal(f"pot: {typed} names an instance, and {kit_display(cmdkit)} has none", 2)
    if cmdkit is None and flags.get("instance"):
        raise Refusal(f"pot: {typed} chooses an instance of an agent kit; this command has no kit", 2)
    report["command"] = {"kit": cmdkit["id"] if cmdkit else None, "name": cmdname,
                         "instance": (cmdkit or {}).get("instance"),
                         "defaultInstance": (root.get("defaultInstance") or {}).get((cmdkit or {}).get("base"))}
    report["workspaces"] = [{"consumer": w.get("repoKit") is not None, "key": w.get("originKey") or w["id"][len("repo:"):],
                             "file": (w.get("repoKit") or {}).get("file"),
                             "flakeDir": w.get("flakeDir")} for w in inp["workspace"]]
    if cmdkit and cmdkit.get("instance") and cmdkit["instance"] != (root.get("defaultInstance") or {}).get(cmdkit.get("base")):
        report["notes"].append(f"instance {cmdkit['instance']}")
    # an unverified scion kit's command runs with its see items, without its reach (architecture §4: one start
    # note, no 125; v2.16 refused it)

    included = []
    # decision 15 (v2.20.0): a kit command's run (a wrapped start, a sibling, a children-table row) gets its own grant
    # and the repo kit's, never the context's include (standing reach)
    for n in ([] if flags.get("noInclude") else ctx.get("include") or []):
        k = next((k for k in root_kits if k["name"] == n), None)
        if k is None:
            raise Refusal(f"pot: context {ctx['name']} includes {n!r}, which is not a root kit", 2)
        included.append(k)

    # which kits' requests apply to this run, and which kit's see items it gets
    applies = []      # (kit, requests that apply)
    if cmdkit:
        applies.append((cmdkit, [r for r in cmdkit["requests"] if r.command in (None, cmdname)]))
    for k in ws_kits:
        if k["kind"] == "repo" and k is not cmdkit and not ctx.get("view"):
            applies.append((k, [r for r in k["requests"] if r.command is None]))
    for k in included:
        if k is not cmdkit:
            applies.append((k, [r for r in k["requests"] if r.command is None]))
    applying_ids = {k["id"] for k, _ in applies}

    # ---- grants
    status = {}
    for k in kits:
        if k["kind"] == "scion" and not k.get("verified", True) and k["requests"]:
            s_ = k.get("scion") or {}
            report["notes"].append(f"{kit_display(k)}: its URL did not answer, so its kit is unverified and its grant does not apply"
                                   if s_.get("unreachable") else
                                   f"{kit_display(k)}: gitlink is not a release tag at its URL; its kit is unverified and its grant does not apply")
        canons = [r.canonical for r in k["requests"]]
        powerful = any(r.cls == "powerful" for r in k["requests"])
        st = grant_status(k["id"], k["kind"], canons, powerful, k.get("source"), grants, machine,
                          accepts=k.get("sourceAccepts") or (),
                          verified=k.get("verified", True) if k["kind"] == "scion" else True)
        st["kit"] = k["id"]
        st["name"] = kit_display(k)
        st["kind"] = k["kind"]
        st["applies"] = k["id"] in applying_ids
        st["digest"] = digest(canons) if canons else None
        st["requests"] = sorted(set(canons))
        st["source"] = k.get("source")
        st["file"] = k["file"]
        st["powerful"] = sorted({r.canonical for r in k["requests"] if r.cls == "powerful"})
        if st["status"] == "match" and k.get("releaseMoves") and (st.get("entry") or {}).get("source") != k.get("source"):
            # 0.6.0: held by pin moves to signed release tags, computed at this start, never written to the grants file
            st["accepted"] = [dict(m) for m in k["releaseMoves"]]
            if k.get("releaseGenerated"):
                # 0.9.0: files the moves regenerated (pot explain's; not in the run record, runs/1 unchanged)
                st["generated"] = list(k["releaseGenerated"])
        status[k["id"]] = st
        report["kits"].append(st)
        if st["status"] in ("grown", "source", "never") and not st["applies"]:
            if ctx.get("view") and k["kind"] == "repo":
                report["notes"].append(f"{st['name']} {STATUS_WORDS[st['status']]} (its reach does not apply in inspect)")
            elif st["status"] != "never":
                report["notes"].append(f"{st['name']} {STATUS_WORDS[st['status']]}: pot grant")
    for k, _ in applies:
        st = status[k["id"]]
        if st["status"] in ("grown", "source", "never"):
            report["stale"].append(st)

    # ---- items
    items = []

    def item(kind, value, cls, sources, effective=True, **extra):
        it = {"kind": kind, "value": value, "class": cls, "sources": sources, "effective": effective, **extra}
        items.append(it)
        return it

    def ksrc(k, as_):
        return {"kit": k["id"], "file": k["file"], "as": as_}

    # see: the root's standard set, tools, TZ, CA bundle
    for p in root.get("standard") or []:
        item("package", p, "see", [{"root": "standard"}])
    for p in root.get("tools") or []:
        item("package", p, "see", [{"root": "tools"}])
    if resolve_context(root, inp["context"]).get("view"):
        for p in root.get("inspectTools") or []:
            item("package", p, "see", [{"root": "inspect"}])
    see_kits = ([cmdkit] if cmdkit else []) + [k for k in included if k is not cmdkit]
    env_set, files = {}, {}
    for k in see_kits:
        for p in kit_tools(k["manifest"]):
            item("package", p, "see", [ksrc(k, "see")])
        for n, v in ((k["manifest"].get("env") or {}).get("set") or {}).items():
            if n in env_set and env_set[n][0] != v:
                raise Refusal(f"pot ({ctx['name']}): env.set {n} has two values, from {env_set[n][1]} and {k['id']}")
            env_set[n] = (v, k["id"])
            item("env.set", f"{n}={v}", "see", [ksrc(k, "see")])
        for path, f in (k["manifest"].get("files") or {}).items():
            pth = norm_path(path, k["file"])
            if pth in files and files[pth][0] != f["source"]:
                raise Refusal(f"pot ({ctx['name']}): two different files at {pth}, from {files[pth][1]} and {k['id']}")
            if pth.startswith("/") and "root-files" not in (inp.get("probe") or []):
                raise Refusal(f"pot ({ctx['name']}): {k['id']} places a file at {pth}, which needs the root-files guarantee")
            files[pth] = (f["source"], k["id"])
            item("file", pth, "see", [ksrc(k, "see")], source=f["source"], mode=f.get("mode", "fixed"),
                 **({"keys": f["keys"]} if f.get("keys") else {}))
    # repo kits' packages reach every run; their env.set and files only their own commands (§4.2)
    for k in ws_kits:
        if k["kind"] == "repo" and k is not cmdkit:
            for p in kit_tools(k["manifest"]):
                item("package", p, "see", [ksrc(k, "see")])
    for w in inp["workspace"]:
        if w.get("tools"):
            item("package", w["tools"], "see", [ksrc(w["kit"], "tools")], tools=True)
    attrs = flags.get("packageAttrs") or {}
    for p in flags.get("package") or []:
        item("package", p, "see", [{"flag": "--package"}], **({"attr": attrs[p]} if p in attrs else {}))
        if attrs.get(p) not in [v for f, v in report["oneRun"] if f == "--package"]:
            report["oneRun"].append(("--package", attrs.get(p, p)))
    if inp["host"].get("tz"):
        item("env.set", f"TZ={inp['host']['tz']}", "see", [{"root": "base"}])
    if root.get("caBundle"):
        item("file", "/etc/ssl/certs/ca-certificates.crt", "see", [{"root": "caBundle"}], source=root["caBundle"],
             mode="fixed")

    # limits
    access = ctx["access"]
    if flags.get("access"):
        if ACCESS_RANK[flags["access"]] > ACCESS_RANK[access]:
            raise Refusal(f"pot ({ctx['name']}): --access {flags['access']} would widen this context's access ({access})")
        access = flags["access"]
        report["oneRun"].append(("--access", flags["access"]))
    if cmdkit:
        ca = (cmdkit["manifest"].get("commands") or {}).get(cmdname, {}).get("access")
        if ca and ACCESS_RANK[ca] < ACCESS_RANK[access]:
            access = ca
    if access == "none" and clone_mode:
        # 0.2.0: access none is no workspace at all, so a clone would be made for nothing
        raise Refusal(f"pot ({ctx['name']}): access none: the run sees no workspace, so it has no clone to work in; "
                      "a context with access none runs in place", 2)
    item("access", access, "limits", [{"context": ctx["name"]}])
    hidden = []
    for h in DEFAULT_HIDDEN + list(root.get("baseHidden") or []):
        hidden.append((h, {"root": "default"}))
    for h in root.get("hidden") or []:
        hidden.append((norm_path(h, "the root's hidden"), {"root": "hidden"}))
    for h in (root.get("grantsFile"), root.get("stateDir")):
        if h:
            hidden.append((canon_path(expand(h, home), home), {"root": "pot"}))
    for h in binding_files(root):
        hidden.append((canon_path(expand(norm_path(h, "a binding's from.file"), home), home), {"root": "binding"}))
    resolve = inp["host"].get("resolve") or {}
    resolve_hidden = inp["host"].get("hidden") or {}
    hidden_paths = []
    for h, src in hidden:
        reals = resolve_hidden.get(h)
        if reals is None:
            reals = [] if any(ch in h for ch in "*?[") else [expand(h, home)]
        hidden_paths.extend(reals)
        item("hidden", h, "limits", [src], paths=reals)
    protect_src = []
    for p in BASE_PROTECT + list(root.get("baseProtect") or []):
        protect_src.append((p, {"root": "default"}))
    pkits = [k for k in kits if k["kind"] in ("repo", "scion")] + ([cmdkit] if cmdkit and cmdkit["kind"] == "root" else []) \
        + [k for k in included if k is not cmdkit]
    for k in pkits:
        for p in k["manifest"].get("protect") or []:
            protect_src.append((p, ksrc(k, "limit")))
    for w in inp["workspace"]:
        if w.get("flakeDir"):
            protect_src.append((w["flakeDir"], {"root": "default", "why": "the flake directory pot evaluates"}))
        for p in w.get("bundleProtect") or []:
            protect_src.append((p, {"root": "bundle", "why": "the repository's pot-kits"}))
    protect = []
    for p, src in protect_src:
        if p not in protect:
            protect.append(p)
        item("protect", p, "limits", [src])
    # v2.19.1: sealed protected folders (the root's sealedProtect, default **/.pi): under bubblewrap each entry is
    # read-only and a new entry is the run's alone (bwrap.sealed_mounts); only what is also protected
    sealed = [p for p in root.get("sealedProtect") or [] if p in protect]
    # v2.19.1: in a clone, the floor's agent configuration is a proposal (writable, flagged in review), unless a repo
    # kit, a scion kit or the bundle protects it too; in place nothing changes. The clone is the scratch copy, so
    # nothing is sealed there.
    kept = {p for p, src in protect_src if (src.get("kit") or "").startswith(("repo:", "git:")) or src.get("root") == "bundle"}
    proposal = [p for p in AGENT_CONFIG if p in protect and p not in kept] if clone_mode else []
    network_ok = ctx["network"] == "granted"
    if not network_ok:
        item("network", "none", "limits", [{"context": ctx["name"]}])

    # reach
    for k in included:
        item("include", k["name"], "reach", [{"context": ctx["name"]}])
    view = ctx.get("view")
    if view:
        item("view", "inspect", "reach", [{"context": ctx["name"]}],
             home=[canon_path(expand(norm_path(h, "inspect.home"), home), home)
                   for h in ((root.get("inspect") or {}).get("home") or ["~/src"])],
             homeManager=(root.get("inspect") or {}).get("homeManagerFiles", True))
    state_mounts = []
    bound = []
    bindings = root.get("bindings") or {}
    for k, reqs in applies + [(k, []) for k in kits if k["id"] not in applying_ids]:
        st = status[k["id"]]
        granted = st["status"] == "match"
        applies_here = k["id"] in applying_ids
        for r in reqs if applies_here else k["requests"]:
            src = [ksrc(k, "request")]
            if granted:
                src.append({"grant": inp.get("grantsName", "grants.json"), "digest": st["entry"]["digest"]})
            eff, why = granted and applies_here, None
            if not applies_here:
                why = "not in this run"
            elif not granted:
                why = STATUS_WORDS[st["status"]]
            extra = {}
            if r.kind == "network" and not network_ok:
                eff, why = False, f"context {ctx['name']} has no network"
            if view and r.kind in ("write", "socket"):
                eff, why = False, "inspect changes nothing"
            if view and r.kind == "network" and k is not cmdkit:
                eff, why = False, "inspect reaches only the command kit's model API"
            if r.kind == "capability":
                extra["data"] = r.data
                # withhold (inspect's view: mcp and git.sign), decided before the binding lookup: a withheld request is
                # never bound, so no backend sets it up and no key file of its binding is checked; it comes before
                # "not granted" and "no binding"
                held = applies_here and r.value in ctx["withhold"]
                # an MCP key is no use to a run with no network (it can't reach the server): not bound, its key file
                # not checked, as a withheld request; withheld comes first
                offline = applies_here and not held and r.value == "mcp" and not network_ok
                b = None if held or offline else find_binding(bindings, r, k["id"])
                # v2.17.1: a credential or MCP key this run's kits read from a file, granted or not yet (pot checks the
                # file before the grant prompts and the clone's use)
                f = ((b[1].get("from") if b and isinstance(b[1], dict) else None) or {})
                if (applies_here and r.value in ("credential", "mcp") and isinstance(f, dict) and f.get("file")):
                    report["bindingFiles"].append({"capability": r.value, "selector": b[0], "kit": k["id"], "file": f["file"],
                                                   **({"refresh": b[1]["refresh"]} if b[1].get("refresh") else {})})
                if held:
                    # the startup note names only what the run would otherwise have had: granted, bound, and bound
                    # under this backend. Whether it would be bound needs the lookup, made here for a granted request
                    # alone, and its answer is used for nothing else
                    if eff and CAPABILITIES[r.value]["phase"] == "1a" and find_binding(bindings, r, k["id"]) is not None \
                            and not (r.value in BOUND_UNDER and backend_kind(root, inp) not in BOUND_UNDER[r.value][0]):
                        report["withheld"].append((k["id"], r))
                    eff, why = False, f"withheld by context {ctx['name']}"
                elif offline:
                    # the startup note, as for withhold: only when the run would otherwise have had it
                    if eff and find_binding(bindings, r, k["id"]) is not None:
                        report["notHere"].append((k["id"], r, f"mcp: no network (context {ctx['name']})"))
                    eff, why = False, f"context {ctx['name']} has no network"
                elif eff and b is None:
                    eff, why = False, "no binding"
                    report["noBinding"].append((k["id"], r))
                elif eff and r.value in BOUND_UNDER and backend_kind(root, inp) not in BOUND_UNDER[r.value][0]:
                    eff, why = False, BOUND_UNDER[r.value][1]
                    report["notHere"].append((k["id"], r, why))
                elif eff and CAPABILITIES[r.value]["phase"] != "1a":
                    eff, why = False, "comes in a later release"
                elif eff:
                    extra["binding"] = b[0]
                    bound.append((k, r, b))
            if r.kind == "unsandboxed" and eff:
                report["unsandboxed"] = k["id"]
            if r.kind in ("read", "write", "socket"):
                real = resolve.get(r.value)
                extra["path"] = real if isinstance(real, str) else expand(r.value, home)
                if eff:
                    bad = path_refusal(r.value, extra["path"], hidden_paths, inp)
                    if bad:
                        raise Refusal(f"pot ({ctx['name']}): {k['id']} requests {r.kind} {r.value}, {bad}")
            if r.kind == "env":
                extra["secret"] = r.data.get("secret", False)
                if eff and not inp["host"].get("env", {}).get(r.value):
                    report["unsetEnv"].append(r.value)
            if r.kind == "state":
                extra.update(at=r.data["at"], shared=r.data["shared"])
                if eff:
                    ws = inp["workspace"][0]["id"] if inp["workspace"] else "none"
                    key = [k["id"], "shared"] if r.data["shared"] else [k["id"], ws, ctx["name"]]
                    h = hashlib.sha256(json.dumps(key + [r.value]).encode()).hexdigest()[:20]
                    state_mounts.append({"name": r.value, "at": r.data["at"], "key": key,
                                         "dir": f"{inp['stateDir']}/state/{h}/{r.value}"})
            item(r.kind, r.value, "reach", src, eff, request=r.canonical, requestClass=r.cls,
                 **({"why": why} if why else {}), **extra)

    # one-run flags (§4.2: the person, for this run)
    for fl, kind in (("read", "read"), ("write", "write")):
        for p in flags.get(fl) or []:
            n = canon_path(expand(norm_path(p, f"--{fl}"), home), home)
            real = resolve.get(n)
            real = real if isinstance(real, str) else expand(n, home)
            bad = path_refusal(n, real, hidden_paths, inp)
            if bad:
                raise Refusal(f"pot ({ctx['name']}): --{fl} {p}: {bad}")
            eff = not (view and kind == "write")
            item(kind, n, "reach", [{"flag": f"--{fl}"}], eff, path=real, **({} if eff else {"why": "inspect changes nothing"}))
            report["oneRun"].append((f"--{fl}", n))
    for h in flags.get("net") or []:
        v = parse_network(h, "--net")
        item("network", v, "reach", [{"flag": "--net"}], network_ok,
             **({} if network_ok else {"why": f"context {ctx['name']} has no network"}))
        report["oneRun"].append(("--net", v))
    for e in flags.get("env") or []:
        if not ENV_RE.fullmatch(e) or owned(e):
            raise Refusal(f"pot: --env {e}: a variable name that is not pot's own", 2)
        item("env", e, "reach", [{"flag": "--env"}], True)
        if not inp["host"].get("env", {}).get(e):
            report["unsetEnv"].append(e)
        report["oneRun"].append(("--env", e))

    # ---- bindings (§7.2): how each effective capability is carried out
    pbind = [binding_entry(k, r, b, inp, ctx) for k, r, b in bound]
    report["bindings"] = pbind
    for b in pbind:
        if b["capability"] == "mcp" and network_ok:
            u = urlsplit(b["url"])
            hp = f"{(u.hostname or '').lower()}:{u.port or (80 if u.scheme == 'http' else 443)}"
            item("network", hp, "reach", [{"kit": b["kit"], "file": "the root", "as": "request"},
                                          {"binding": f"mcp.{b['selector']}"}], True, via="mcp")

    # ---- the command's argv: its program (a host path resolved at start, under a read request) and args
    report["argv"] = argv
    if cmdkit:
        c = (cmdkit["manifest"].get("commands") or {}).get(cmdname, {})
        prog = c.get("program")
        if isinstance(prog, dict):
            h = prog.get("host", "")
            hp = h if "/" not in h else canon_path(expand(norm_path(h, f"{cmdkit['file']}: commands.{cmdname}.program.host"), home), home)
            real = resolve.get(hp) or (expand(hp, home) if "/" in hp else hp)
            reads = [i["path"] for i in items if i["kind"] == "read" and i["effective"] and i.get("path")]
            # checked only once the kit's grant matches: a first run reaches the grant prompt (or 125) first
            if status[cmdkit["id"]]["status"] == "match" and not real.startswith("/nix/store/") \
                    and not any(under(real, r) for r in reads):
                raise Refusal(f"pot ({ctx['name']}): {cmdname}'s program {hp} resolves to {canon_path(real, home)}, "
                              f"outside {kit_display(cmdkit)}'s granted read requests")
            prog = real
        if prog or c.get("args"):
            report["argv"] = [prog or cmdname] + [str(a) for a in c.get("args") or []] + argv[1:]

    # ---- backend and guarantees
    proved = list(inp.get("probe") or [])
    if view or any(b["capability"] == "nix" for b in pbind):
        # inspect sees the whole store (§5); so does a run with the nix capability (§8)
        proved = [g for g in proved if g != "closure-store"]
    requires = list(ctx.get("requires") or [])
    if clone_mode and "same-path-clone" not in requires and "same-path-clone" in proved:
        # a clone is mounted at the original path (§9.3)
        requires.append("same-path-clone")
    elif clone_mode and "same-path-clone" not in proved and "same-path-clone" not in requires:
        # §11: Seatbelt has no mounts, so its clone runs at its own path, and the startup line says so (a context
        # that requires same-path-clone still stops, 125)
        report["notes"].append("clone at its own path")
    missing = [g for g in requires if g not in proved]
    if missing:
        res = inp.get("resources") or {}
        hint = ("" if "resource-limits" not in missing
                else f" (resource-limits: {res['why']})" if res.get("why") == cant_uphold(inp.get("backendName", "bubblewrap"))
                else " (resource-limits: a user systemd scope, for runs without a terminal: pot doctor)")
        raise Refusal(f"pot ({ctx['name']}): requires {' '.join(missing)}; {inp.get('backendName', 'the backend')} proves "
                      f"{' '.join(proved) or 'nothing'}{hint}", EXIT_GRANT)

    workspace = [{"id": w["id"], "path": w["top"],
                  "common": os.path.join(w["top"], ".git") if w.get("clone") else w["common"],
                  "protected": [p for p in protect if p not in proposal] if access == "write" else [],
                  "sealed": [] if clone_mode or access == "none" else sealed,
                  "proposal": proposal,
                  "clone": w.get("clone")} for w in inp["workspace"]]
    policy = {
        "version": POLICY_VERSION,
        "run": inp["run"],
        "context": ctx["name"],
        "mode": "clone" if clone_mode else "in-place",
        "access": access,
        "backend": {"name": inp.get("backendName", "bubblewrap"), "requires": requires, "proved": proved,
                    **({"resources": inp["resources"]} if inp.get("resources") else {})},
        # the run's packages' system, only where it is not the root's (the msb backend's guest on macOS): a run for
        # the root's own system has the policy it always had, byte for byte
        **({"system": inp["system"]} if inp.get("system") and inp["system"] != root.get("system") else {}),
        "workspace": workspace,
        "items": items,
        # launcher: the in-run pointer the host binds (v2.18.0); a wrapper that finds it named here, and not in the
        # run's home, refuses rather than run its kit code under this run's policy
        "mounts": {"state": state_mounts, "run": "/run/pot", "launcher": "/run/pot/launcher"},
        "bindings": pbind,
        "children": {},
        "grants": [{"id": st["kit"], "digest": st["digest"], "match": st["status"] in ("match", "none")}
                   for st in report["kits"]],
    }
    report["kitObjs"] = [{"id": k["id"], "kind": k["kind"], "name": k.get("name"), "slot": slot_of(k), "file": k.get("file"),
                          "display": kit_display(k),
                          "commands": sorted((k["manifest"].get("commands") or {})),
                          "hooks": {n: c["hook"] for n, c in (k["manifest"].get("commands") or {}).items() if c.get("hook")},
                          "recipes": {n: (r if isinstance(r, str) else r.get("run", "")).split(" ")[0]
                                      for n, r in (k["manifest"].get("recipes") or {}).items()}}
                         for k in kits]
    return policy, report


# ---------------------------------------------------------------- the children table (§10, v2.18.0)

def slot_of(k):
    """Where a kit sits in its bundle, as a wrapper's manifest names it: self, scions.<name>; root for a root kit."""
    return {"root": "root", "repo": "self"}.get(k["kind"], f"scions.{k.get('name')}")


def eff_reach(p):
    return [i for i in p["items"] if i["class"] == "reach" and i["effective"]]


def binding_keys(p):
    return {(b["capability"], b["selector"], b["request"]) for b in p.get("bindings") or []}


def boundary(p):
    """What decides a run's boundary: equal boundaries exec, a narrower one nests."""
    return (p["mode"], p["access"],
            frozenset((i["kind"], i["value"]) for i in eff_reach(p) if i["kind"] != "state"),
            frozenset(i["value"] for i in p["items"] if i["kind"] == "protect" and i["effective"]),
            frozenset(binding_keys(p)),
            frozenset((s["name"], s["at"], json.dumps(s["key"])) for s in p["mounts"]["state"]))


def lack_word(i):
    """A missing item as the refusal names it: a variable, a capability, a host (port 443 left out), a path."""
    if i["kind"] == "capability":
        return i["value"]
    if i["kind"] == "network":
        return i["value"][:-4] if i["value"].endswith(":443") else i["value"]
    if i["kind"] == "unsandboxed":
        return "unsandboxed"
    return i["value"]


def narrower(child, parent):
    """§10: the child's effective reach items that the parent's do not cover (empty: the child is narrower or
    equal). State is never a lack: it is the child kit's own folder, under its own grant (decision 11), bound into
    the sibling alone (v2.20.0)."""
    pr = eff_reach(parent)
    pnet = [i["value"] for i in pr if i["kind"] == "network"]
    pbind = binding_keys(parent)
    cbind = {b["request"]: b for b in child.get("bindings") or []}
    tops = [w["path"] for w in parent["workspace"]]

    def paths(kinds):
        return [i.get("path") or i["value"] for i in pr if i["kind"] in kinds] + \
            [i["value"] for i in pr if i["kind"] in kinds and i.get("path")]
    lacks = []
    if ACCESS_RANK.get(child.get("access"), 0) > ACCESS_RANK.get(parent.get("access"), 0):
        lacks.append(f"{child['access']} access")     # (conformance 1) a write child never starts from a read run
    for i in eff_reach(child):
        k, v = i["kind"], i["value"]
        if k == "network":
            ok = v in pnet or (not any(c in v for c in "*?[") and any(fnmatch.fnmatchcase(v.lower(), p.lower()) for p in pnet))
        elif k == "read":
            p = i.get("path") or v
            ok = p.startswith("/nix/store/") or (parent["access"] != "none" and any(under(p, t) for t in tops)) \
                or any(under(p, q) or under(v, q) for q in paths(("read", "write", "socket")))
        elif k in ("write", "socket"):
            p = i.get("path") or v
            ok = (parent["access"] == "write" and any(under(p, t) for t in tops)) \
                or any(under(p, q) or under(v, q) for q in paths(("write", "socket") if k == "write" else ("socket",)))
        elif k == "env":
            ok = any(j["kind"] == "env" and j["value"] == v for j in pr)
        elif k == "state":
            ok = True
        elif k == "capability":
            b = cbind.get(i.get("request"))
            ok = b is not None and (b["capability"], b["selector"], b["request"]) in pbind
        elif k == "unsandboxed":
            ok = False
        else:
            ok = any(j["kind"] == k and j["value"] == v for j in pr)
        if not ok:
            lacks.append(lack_word(i))
    return list(dict.fromkeys(lacks))


def admit(child, parent):
    """v2.20.0 (decision 13): what stops a sibling that the host composed at its start, against the run that asked:
    narrower()'s lacks, then what nesting held for free. A write sibling keeps each protect pattern in effect for
    its caller (it stood in the parent's read-only mounts); its mode is the caller's; its repositories are among
    the caller's."""
    lacks = narrower(child, parent)
    if child.get("access") == "write" or any(i["kind"] == "write" for i in eff_reach(child)):
        # (a write item too, whatever its access: the review)
        mine = {i["value"] for i in child["items"] if i["kind"] == "protect" and i["effective"]}
        lacks += [f"protect {i['value']}" for i in parent["items"]
                  if i["kind"] == "protect" and i["effective"] and i["value"] not in mine]
    if child.get("mode") != parent.get("mode"):
        lacks.append(f"{child.get('mode')} mode")
    tops = {w["path"] for w in parent["workspace"]}
    lacks += [f"the workspace {w['path']}" for w in child["workspace"] if w["path"] not in tops]
    return list(dict.fromkeys(lacks))


def child_rows(report):
    """The commands a run may start (§10): (context, kit, command) for each workspace kit's command, and for the
    root kits that the context's commands list or that ship this run's command, in the run's context. v2.20.0: no
    dispatch rows (decision 19: dispatch is the host's)."""
    ctx = report["context"]
    named = set(ctx.get("commands") or [])
    mine = (report.get("command") or {}).get("kit")
    rows = []
    for k in report.get("kitObjs") or []:
        if k["kind"] in ("repo", "scion"):
            rows += [(ctx["name"], k, c) for c in k["commands"]]
        elif k["kind"] == "root" and (k["id"] == mine or k["name"] in named or k["name"].partition("@")[0] in named):
            rows += [(ctx["name"], k, c) for c in k["commands"]]
    return rows


def policy_digest(p):
    q = {k: v for k, v in p.items() if k not in ("run", "children")}
    return "sha256-" + hashlib.sha256(json.dumps(q, sort_keys=True).encode()).hexdigest()


def children_table(inp, policy, report):
    """policy.json's children (§10, v2.20.0): each row composed by the host with the child kit's own grant and the
    repo kit's (compose(), as `pot CONTEXT KIT:CMD` would start here, without the context's include: decision 15),
    then exec (an identical policy: decision 17), sibling (narrower: the host starts it beside this run, composing
    it again at its start) or refused (it needs reach this run lacks, its grant does not match, or this run's
    context starts none). Returns (rows, {digest: child policy})."""
    ctx = report["context"]
    can_start = ctx.get("nest", True) is not False and ctx.get("trust") != "untrusted"
    parent_cmd = (report.get("command") or {}).get("name") or "the shell"
    recipes = {}
    for k in report.get("kitObjs") or []:
        for n, first in sorted(k["recipes"].items()):
            recipes.setdefault((k["id"], first), n)
    rows, policies = {}, {}
    mode = policy.get("mode") or "in-place"
    for cname, k, c in child_rows(report):
        # a row runs in the run's own workspace and mode (a clone parent's: its clone, at the original path)
        key = f"{k['id']}:{c}"
        row = {"slot": k["slot"], "command": c, "kit": k["id"], "kitName": k["display"], "context": cname,
               "mode": mode, "file": k.get("file")}
        if k["hooks"].get(c):
            row["hook"] = k["hooks"][c]
        here = f"just {recipes[(k['id'], c)]}" if (k["id"], c) in recipes else f"{c} ARGS"
        # decision 15: a workspace kit's command without the context's include; a root kit's command (an agent) is
        # composed as `pot CMD` would start it, include and all
        tool = k["kind"] in ("repo", "scion")
        sub = dict(inp, context=cname, argv=[c], flags={"commandKit": k["id"], "mode": mode, "noInclude": tool},
                   run="", workspace=[dict(w) for w in inp["workspace"]])
        try:
            cp, cr = compose(sub)
        except Refusal as e:
            row["refused"] = e.message.split(": ", 1)[-1] if e.message.startswith("pot") else e.message
            rows[key] = row
            continue
        stale = [s for s in cr["stale"]]
        if stale:
            row["refused"] = "not granted: pot grant " + " ".join(dict.fromkeys(s["name"] for s in stale)) + " (on the host)"
            row["grant"] = True
            rows[key] = row
            continue
        lacks = admit(cp, policy)
        if lacks:
            row["refused"] = f"needs {', '.join(lacks)}"
            row["text"] = (f"pot ({ctx['name']}): {c} needs {', '.join(lacks)}, which this run ({parent_cmd}) lacks: "
                           f"run it on the host ({here})")
            rows[key] = row
            continue
        how = "exec" if boundary(cp) == boundary(policy) else "sibling"
        if how == "sibling" and not tool:
            # the deferred list: an agent starting another agent's run waits for pot serve (approval, depth, floods)
            row["refused"] = "an agent's run starts no other agent run until pot serve"
            row["text"] = (f"pot ({ctx['name']}): {c} runs under another policy than this run, and an agent's run starts "
                           f"no other agent run until pot serve: run it on the host (pot {c})")
            rows[key] = row
            continue
        if how == "sibling" and not can_start:
            row["refused"] = "this run's context is untrusted (nest = false)" if ctx.get("trust") == "untrusted" \
                else f"context {ctx['name']} has nest = false"
            rows[key] = row
            continue
        d = policy_digest(cp)
        row.update(how=how, policy=d, argv=cr["argv"],
                   env={i["value"].partition("=")[0]: i["value"].partition("=")[2] for i in cp["items"]
                        if i["kind"] == "env.set" and i["effective"]})
        rows[key] = row
        policies.setdefault(d, cp)
    return rows, policies


def children_lines(table, width=100, seatbelt=False):
    """explain's children rows: the commands this run may start, by how (§10)."""
    if not table:
        return ["children   none"]
    groups, refused = {}, []
    for key, r in sorted(table.items()):
        name = r["command"]
        if r.get("refused"):
            refused.append(f"  {name}: refused ({r['refused']})")
            continue
        kit = r.get("kitName") or r["kit"]
        groups.setdefault((kit, r["how"]), []).append(name)
    parts = [f"{' '.join(v)} ({k}): {how}" for (k, how), v in groups.items()]
    out = wrap_words("children   ", [p + " ·" for p in parts[:-1]] + parts[-1:], width, 11) if parts else ["children"]
    return out + refused


# the words people see for a grant's status (never the internal keys)
STATUS_WORDS = {"match": "granted", "none": "requests nothing", "never": "not granted", "grown": "asks for more",
                "source": "changed source", "unverified": "unverified"}

BINDING_SOCKETS = {"status.relay": "relay.sock", "git.fetch": "git.sock", "nix": "nix.sock", "git.sign": "sign.sock"}
# a capability carried out by some backends only: (the backend kinds, why it is not effective under another). git.sign's
# shim and broker arguments are bwrap.py's, which Seatbelt shares; the container and msb backends render their own
BOUND_UNDER = {"git.sign": (("bwrap", "seatbelt", None), "git.sign is bound under bubblewrap and Seatbelt only in this release")}


def backend_kind(root, inp):
    """The run's backend's kind (the root's backends.<name>.kind: bwrap, seatbelt, container, msb), None when the root
    names none for it (a root without the table: bubblewrap or Seatbelt)."""
    return ((root.get("backends") or {}).get(inp.get("backendName", "bubblewrap")) or {}).get("kind")


def cap_key(r):
    spec = CAPABILITIES[r.value]
    return r.data.get(spec["key"]) if spec["key"] else None


def find_binding(bindings, r, kit_id):
    """bindings.<capability>."<selector>" (§7.2): the selector is the capability's key (a host, a URL
    pattern, a server name) or "*", optionally narrowed to one kit: "HOST kit=KIT@NAME".
    The narrowest match wins: kit-narrowed, then exact, then a pattern, then "*". (selector, config) or None."""
    key = cap_key(r)
    best = None
    for sel, cfg in (bindings.get(r.value) or {}).items():
        base, _, kitpart = sel.partition(" kit=")
        if kitpart and kitpart not in (kit_id, kit_id.split(":", 1)[-1]):
            continue
        if base == "*":
            rank = 3
        elif key is None or base == key:
            rank = 1
        elif isinstance(key, str) and fnmatch.fnmatchcase(key, base):
            rank = 2
        else:
            continue
        rank -= 0.5 if kitpart else 0
        if best is None or rank < best[0]:
            best = (rank, sel, cfg)
    return None if best is None else (best[1], best[2])


def binding_files(root):
    """Files a binding names (from.file, key.file): hidden automatically (§7.2)."""
    out = []
    for cap in (root.get("bindings") or {}).values():
        for cfg in cap.values():
            for k in ("from", "key"):
                f = (cfg.get(k) or {}).get("file") if isinstance(cfg.get(k), dict) else None
                if f:
                    out.append(f)
            if cfg.get("from", {}).get("envFile") if isinstance(cfg.get("from"), dict) else None:
                out.append(cfg["from"]["envFile"])
    return out


def binding_entry(k, r, b, inp, ctx):
    """policy.json's bindings entry: what the backend sets up. Never a secret value: references only."""
    sel, cfg = b
    e = {"capability": r.value, "selector": sel, "kit": k["id"], "request": r.canonical}
    if r.value in BINDING_SOCKETS:
        e["socket"] = f"/run/pot/{BINDING_SOCKETS[r.value]}"
    if r.value == "status.relay":
        e.update(see=["workmux shim"], allow=["set-window-status", "register-agent"])
    elif r.value == "git.fetch":
        remote = r.data.get("remote", "*")
        e.update(see=["ssh shim (GIT_SSH_COMMAND)"], remotes=[remote], key=cfg.get("key") or {"agent": True})
    elif r.value == "git.sign":
        key = cfg.get("key") if isinstance(cfg.get("key"), dict) else {}
        if bool(key.get("file")) == bool(key.get("agent")) or bool(key.get("agent")) != bool(key.get("public")):
            raise Refusal(f"pot ({ctx['name']}): bindings.git.sign.\"{sel}\" needs key.file, or key.agent = true with "
                          "key.public (the key that signs the run's commits)")
        e.update(see=["signer shim (gpg.ssh.program)"], key=key)
    elif r.value == "nix":
        e.update(see=["nix", "NIX_REMOTE"], via=cfg.get("via", "daemon-untrusted"),
                 notes=["the whole store is visible (closure-store dropped)",
                        "fixed-output derivations reach the network outside the proxy"])
    elif r.value in ("credential", "mcp"):
        env = r.data.get("env") if r.value == "credential" else cfg.get("env")
        env = [env] if isinstance(env, str) else list(env or [])
        via = cfg.get("via", "env")
        if via not in ("env", "file"):
            raise Refusal(f"pot ({ctx['name']}): bindings.{r.value}.\"{sel}\".via = {via!r}: v2.22.0 carries "
                          "env and file; proxy comes in a later release")
        e.update(via=via, env=env, **{"from": cfg.get("from") or {}}, holds="the run holds it",
                 **({"refresh": cfg["refresh"]} if cfg.get("refresh") else {}))
        if r.value == "mcp":
            e.update(server=r.data.get("server"), url=cfg.get("url"), header=cfg.get("header", "Authorization"),
                     scheme=cfg.get("scheme", "Bearer"), config="/run/pot/mcp.json")
            if not cfg.get("url"):
                raise Refusal(f"pot ({ctx['name']}): bindings.mcp.\"{sel}\" needs a url")
    return e


def repo_short_name(w):
    """A repo kit's short name: its normalised origin's last path part, else the checkout's folder."""
    return w["originKey"].rstrip("/").rsplit("/", 1)[-1] if w.get("originKey") else posixpath.basename(w["top"])


OLD_DIR_FIELDS = tuple(sorted(COMMAND_FIELDS["1.0"] - COMMAND_FIELDS["1.1"]))   # fixedDirs, memory, realDirs, skillDirs


def merged_version(ms):
    """The version a merged repo kit is read at: the newest of its manifests' (each checked as kit_version does).
    A 1.0 manifest whose commands give 1.0's dir fields counts as 1.1 (normalise_kit reads fixedDirs and memory as
    dirs); with a 1.1 or newer manifest in the merge, they are a conflict."""
    for m, f in ms:
        if not isinstance(m, dict):
            raise KitError(f"{f}: a kit is an attribute set")
    vers = [(kit_version(m, f), f) for m, f in ms]
    newest, newest_f = max(vers, key=lambda vf: KIT_VERSIONS.index(vf[0]))
    out = newest
    for (m, f), (v, _) in zip(ms, vers):
        old = sorted((n, k) for n, c in (m.get("commands") or {}).items() if isinstance(c, dict)
                     for k in OLD_DIR_FIELDS if c.get(k)) if v == "1.0" else []
        if old and newest != "1.0":
            n, k = old[0]
            c = m["commands"][n]
            # skillDirs and realDirs only qualify fixedDirs: alone they give no dirs, so there is nothing to rewrite
            fix = f"write it as commands.{n}.dirs (version = \"1.1\")" if c.get("fixedDirs") or c.get("memory") \
                else "remove it (without fixedDirs it gives no dirs)"
            raise KitError(f"{f}: commands.{n}.{k} is kit 1.0's, and {newest_f} is kit {newest}: {fix}")
        if old:
            out = "1.1"
    return out


def merge_manifests(ms):
    """A repo kit from its perSystem `kit` and the root's repoKits matches, each as written: union of lists, M2
    for values, normalised (normalise_kit), at the newest version of the merged ones (merged_version). One
    manifest is only normalised, at that version. A null, at any depth the merge walks, is a field not given (as
    validate_kit reads it): it neither replaces nor conflicts with another manifest's value."""
    if not ms:
        return {}
    ver = merged_version(ms)
    ms = [(normalise_kit(m), f) for m, f in ms]
    if len(ms) == 1:
        return {**ms[0][0], "version": ver} if ver != "1.0" else ms[0][0]
    out = {"version": ver} if ver != "1.0" else {}
    for m, f in ms:
        for k, v in m.items():
            if k in ("file", "version") or v is None:
                continue
            if isinstance(v, list):
                out[k] = out.get(k, []) + [x for x in v if x not in out.get(k, [])]
            elif isinstance(v, dict):
                cur = out.setdefault(k, {})
                for kk, vv in v.items():
                    if vv is None:
                        continue
                    if isinstance(vv, list):
                        cur[kk] = cur.get(kk, []) + [x for x in vv if x not in cur.get(kk, [])]
                    elif isinstance(vv, dict):
                        if not isinstance(cur.setdefault(kk, {}), dict):
                            raise KitError(f"{f}: {k}.{kk} has two values")
                        for kkk, vvv in vv.items():
                            if vvv is None:
                                continue
                            if kkk in cur.setdefault(kk, {}) and cur[kk][kkk] != vvv:
                                raise KitError(f"{f}: {k}.{kk}.{kkk} has two values")
                            cur[kk][kkk] = vvv
                    else:
                        if kk in cur and cur[kk] != vv:
                            raise KitError(f"{f}: {k}.{kk} has two values")
                        cur[kk] = vv
            else:
                out[k] = v
    return out


def path_refusal(canon, real, hidden_paths, inp):
    """M3/M4: why a reach path is refused, or None."""
    sd = inp.get("stateDir")
    if sd and under(real, sd):
        return "which is pot's own state"
    if sd and under(sd, real):
        # S7: a folder that holds pot's state, named as such
        return f"which holds pot's own state ({canon_path(sd, inp['host']['home'])})"
    for h in hidden_paths:
        if under(real, h):
            return f"which resolves into a hidden path ({canon_path(h, inp['host']['home'])})"
    # a hidden path below a granted one stays hidden (masked at every depth)
    return None


def pattern_key(p):
    """A repository pattern as an identity key: a URL is normalised, a key (host[:port]/path) kept."""
    return (normalise_origin(p) or p) if ("://" in p or "@" in p) else p


def root_repo_match(top, origin_key, root_repos, home):
    """§6.4: is this repository one of the root's source repositories?"""
    for r in root_repos or []:
        if r.startswith("~") or r.startswith("/"):
            if top == expand(r, home).rstrip("/"):
                return r
        else:
            k = pattern_key(r)
            if origin_key and fnmatch.fnmatchcase(origin_key, k):
                return r
    return None


def repo_kits_for(origin_key, ident, repo_kits):
    out = []
    for pat, m in sorted((repo_kits or {}).items()):
        k = pattern_key(pat)
        if (origin_key and fnmatch.fnmatchcase(origin_key, k)) or ident == pat or ident == f"repo:{k}":
            out.append((m, f"programs.pot.repoKits.\"{pat}\""))
    return out


# ---------------------------------------------------------------- people-facing text

def describe_request(c):
    return c


def grant_command(st, where=None):
    """The command that grants a stale kit: plain pot grant in the kit's workspace (WHERE, as shown) for a changed
    source or one that asks for more (it grants the updated kits together and asks for the rest), else pot grant
    NAME."""
    if where and st["status"] in ("source", "grown"):
        return f"cd {shell_path(where)} && pot grant"
    return f"pot grant {st['name']}"


def shell_path(p):
    """A path as a shell word: ~/… keeps its tilde unquoted, the rest quoted when it needs it."""
    if p == "~":
        return p
    if p.startswith("~/"):
        return "~/" + shlex.quote(p[2:])
    return shlex.quote(p)


def stale_message(ctxname, st, where=None):
    """A stale kit's refusal (exit 125). WHERE is the workspace its grant is made from, as shown (~/…), when known."""
    lines = []
    if st["status"] == "unverified":
        lines.append(f"pot ({ctxname}): {st['name']} ({st['kit']}) is not a verified release, so its grant does not apply")
        return "\n".join(lines)
    if st["status"] == "never":
        lines.append(f"pot ({ctxname}): {st['name']} ({st['kit']}) requests reach that is not granted:")
    elif st["status"] == "grown":
        lines.append(f"pot ({ctxname}): {st['name']} ({st['kit']}) asks for more than its grant:")
    else:
        lines.append(f"pot ({ctxname}): {st['name']} ({st['kit']}) changed source since its grant:")
        lines.append(f"  source: {fmt_source(st.get('was'))} -> {fmt_source(st.get('now'))}")
        for d in st.get("diffstat") or []:
            lines.append(f"    {d}")
    for a in st["added"]:
        lines.append(f"  + {a}")
    lines.append(f"  grant it: {grant_command(st, where)}")
    return "\n".join(lines)


def fmt_source(s):
    if not s:
        return "(none)"
    if "tag" in s:
        return f"{s['tag']} ({s['commit'][:12]})"
    if "tree" in s:
        return f"tree {s['tree'][:12]}"
    return json.dumps(s, sort_keys=True)


def root_paths(root):
    """How a fix to the root is written, and what applies it: home-manager's programs.pot or mkRoot's."""
    if root.get("name") == "home-manager":
        return "programs.pot.", "home-manager switch"
    return "", "rebuild the root"


def kit_home(file, flake_dir):
    """Where a kit is written, as people find it: the bundle's file under the flake directory pot
    evaluated, its note after a comma ("flake.nix (perSystem)" in nix/agent-tools →
    "nix/agent-tools/flake.nix, perSystem")."""
    m = re.fullmatch(r"(.*?) \((.*)\)", file or "")
    path, note = (m.group(1), m.group(2)) if m else (file, None)
    if flake_dir and path and not path.startswith(flake_dir + "/"):
        path = f"{flake_dir}/{path}"
    return f"{path}, {note}" if note else path


def repo_fix(report, root, kind):
    """The repo kit's KIND: in the file its bundle names, under the flake directory, else the root's repoKits."""
    pre, apply = root_paths(root)
    ws = (report.get("workspaces") or [{}])[0]
    if ws.get("consumer"):
        if not ws.get("file"):
            return f"{kind} in a repo kit for {ws.get('flakeDir') or 'this repository'} (the flake pot evaluated)"
        return f"{kind} in the repo kit ({kit_home(ws['file'], ws.get('flakeDir'))})"
    return f"{pre}repoKits.\"{ws.get('key') or '<origin>'}\".{kind} ({apply})"


def permanent_fix(flag, value, report, root):
    """§12.2: the permanent fixes for a one-run flag, one per line ("\n" between them; fix_block lays
    them out): the command's kit when it is a workspace kit; otherwise the repo kit, with the context's
    included kit as the every-repository alternative."""
    kind = {"--net": "requests.network", "--read": "requests.read", "--write": "requests.write",
            "--env": "requests.env", "--package": "tools", "--access": "access"}[flag]
    pre, apply = root_paths(root)
    cmd = report.get("command") or {}
    inc = [n for n in (report["context"].get("include") or [])]
    if flag == "--access":
        return f"a context with access = \"{value}\" ({pre}contexts; {apply})"
    if flag == "--package":
        return f"{pre}tools ({apply})\nor {repo_fix(report, root, 'tools')}"
    if cmd.get("kit") and cmd["kit"].startswith("git:"):
        f = next((k.get("file") for k in report.get("kits") or [] if k["kit"] == cmd["kit"]), None)
        ws = (report.get("workspaces") or [{}])[0]
        home = kit_home(f, ws.get("flakeDir")) if f else None
        return f"{kind} in {kit_short(cmd['kit'], report)}'s kit ({home + ': ' if home else ''}a kit release)"
    alt = f"\nor {pre}kits.{inc[0]}.{kind}, for every repository ({apply})" if inc else ""
    # I2 (v2.19.0): the pi kit's network is its providers' hosts, so a pi run's first fix is the root's pi kit
    kit = cmd.get("kit") or ""
    if flag == "--net" and kit.startswith("root:") and kit[5:].split("@")[0] == "pi":
        name = kit[5:] if "@" not in kit else f'"{kit[5:]}"'
        return (f"a provider or endpoint in {pre}kits.{name} (pot.kits.pi; {apply})\nor "
                + repo_fix(report, root, kind) + alt)
    return repo_fix(report, root, kind) + alt


def one_run(ctxname, rest):
    """D1: a hint's one-run form, in the run's own context: pot --net HOST … for work, pot dispatch --net HOST …"""
    return "pot " + ("" if ctxname in (None, "work") else f"{ctxname} ") + rest


def fix_block(once, fix, indent="  "):
    """The two lines of a fix, under the line that says what is missing:
         one run:   pot --net HOST …
         permanent: FIX
                    or OTHER FIX"""
    lines = [f"{indent}one run:   {once}"] if once else []
    alts = [a for a in (fix or "").split("\n") if a]
    if alts:
        lines.append(f"{indent}permanent: {alts[0]}")
        lines += [f"{indent}           {a}" for a in alts[1:]]
    return lines


def one_line(fix):
    """A fix in running text (a startup or exit line, wrapped by the caller)."""
    return " ".join((fix or "").split("\n"))


def wrap_words(head, words, width=100, indent=None, sep=" "):
    """HEAD then WORDS, filled to WIDTH; continuation lines start at INDENT (default: under HEAD's text)."""
    ind = " " * (indent if indent is not None else len(head) + 1)
    lines, cur = [], head
    for w in words:
        if cur.strip() and len(cur) + len(sep) + len(w) > width:
            lines.append(cur)
            cur = ind + w
        elif not cur.strip() or cur == ind:
            cur = cur + w
        else:
            cur += (sep if not cur.endswith(" ") else "") + w
    lines.append(cur)
    return lines


def wrap_line(line, width=100, indent=4):
    """A long startup or exit line, wrapped at spaces, continuations indented."""
    if len(line) <= width:
        return [line]
    return wrap_words(line.split(" ")[0], line.split(" ")[1:], width, indent)


def kit_short(ident, report):
    return next((k["name"] for k in report.get("kits") or [] if k["kit"] == ident), ident)


def denial_text(ctxname, hostport, fix, count=1):
    """The one phrasing of a network refusal (exit line, denials file, pot why inside a run): what was
    refused, then fix_block's two lines."""
    host, _, port = hostport.rpartition(":") if ":" in hostport else (hostport, "", "443")
    flag = host if port == "443" else f"{host}:{port}"
    times = f", {count}x" if count > 1 else ""
    return "\n".join([f"pot ({ctxname}): the run tried {hostport} (not in this run{times})."]
                     + fix_block(one_run(ctxname, f"--net {flag} …"), fix))


def loopback_text(ctxname, hostport, address, count=1):
    """A host that resolved to the host's own loopback (v2.19.0): refused by the proxy whatever the grants say, so
    no one-run or permanent fix; proxy.py's loopback_text is the same line (without the count)."""
    times = f", {count}x" if count > 1 else ""
    return (f"pot ({ctxname}): the run tried {hostport}, the host's loopback ({address}{times}): a run cannot reach it "
            f"(host-loopback is reserved for a later release).")


def not_found_text(ctxname, name, fix, on_host=True):
    """A program that is not in the run (exit 127): with how to get it, when the host has it; else first
    that the host lacks it too."""
    if on_host:
        return "\n".join([f"pot ({ctxname}): {name} is not in this run."] + fix_block(one_run(ctxname, "--package PKG …"), fix))
    return "\n".join([f"pot ({ctxname}): {name} is not in this run, nor on the host's PATH.",
                      "  install it (for a repository's own tools, its package manager), then:"]
                     + fix_block(one_run(ctxname, "--package PKG …"), fix))


def grant_count(n, what="request"):
    return f"{n} {what}{'' if n == 1 else 's'}"


def next_action(st):
    """What to run for a kit that is not granted as it is, and why, short (explain's next row, grant --diff)."""
    n = len(st.get("added") or [])
    if st["status"] == "never":
        return f"pot grant {st['name']} ({grant_count(n)})"
    if st["status"] == "grown":
        return f"pot grant {st['name']} ({n} more)"
    if st["status"] == "source":
        return f"pot grant {st['name']} (changed source)"
    if st["status"] == "unverified":
        return f"{st['name']}: gitlink is not a release tag at its URL; its kit is unverified and its grant does not apply"
    return None


def utf8_output(stream=None, env=None):
    """Whether marks like ✓ can be written: a terminal whose locale says UTF-8."""
    import os as _os
    import sys as _sys
    stream = stream or _sys.stdout
    env = env if env is not None else _os.environ
    loc = env.get("LC_ALL") or env.get("LC_CTYPE") or env.get("LANG") or ""
    return bool(getattr(stream, "isatty", lambda: False)()) and ("UTF-8" in loc.upper() or "UTF8" in loc.upper())


GRANT_MARKS = {True: {"ok": "✓", "no": "✗", "chg": "~"}, False: {"ok": "ok", "no": "no", "chg": "~"}}
SUMMARY_ORDER = ("match", "none", "never", "grown", "source", "unverified")


def implied_identity(st):
    """Whether a kit's identity is what its short name implies (root:NAME; a URL or origin ending in NAME)."""
    ident, name = st["kit"], st["name"]
    if ident == f"root:{name}":
        return True
    last = ident.rstrip("/").removesuffix("/.git").rsplit("/", 1)[-1].removesuffix(".git")
    return last == name


def grant_diff_lines(sts, utf8=False, verbose=False):
    """pot grant --diff: a one-line summary, then one line per kit (mark, name, status, the command to
    run), and the items of each kit whose grant changed (asks for more, changed source); a never-granted
    kit's items with verbose only."""
    marks = GRANT_MARKS[utf8]
    count = {}
    for st in sts:
        count[st["status"]] = count.get(st["status"], 0) + 1
    keys = [k for k in SUMMARY_ORDER if count.get(k)]
    parts = [f"{count[k]} {STATUS_WORDS[k]}" for k in keys]
    if parts:
        parts[0] = f"{count[keys[0]]} kit{'' if count[keys[0]] == 1 else 's'} {STATUS_WORDS[keys[0]]}"
    lines = [" · ".join(parts) if parts else "no kits here"]
    w = max([len(st["name"]) for st in sts] + [0])
    mw = max(len(m) for m in marks.values())
    for st in sts:
        mark = marks["ok"] if st["status"] in ("match", "none") else marks["no"] if st["status"] in ("never", "unverified") else marks["chg"]
        words = STATUS_WORDS[st["status"]]
        if st["status"] == "never":
            words += f" ({grant_count(len(st.get('added') or []))})"
        elif st["status"] == "grown":
            words += f" ({len(st.get('added') or [])} more)"
        tail = f" · pot grant {st['name']}" if st["status"] in ("never", "grown", "source") else ""
        ident = "" if implied_identity(st) and not verbose else f" ({st['kit']})"
        lines.append(f"{mark:<{mw}} {st['name']:<{w}}  {words}{tail}{ident}".rstrip())
        if st["status"] == "source":
            lines.append(f"{'':<{mw}}   source: {fmt_source(st.get('was'))} -> {fmt_source(st.get('now'))}")
            lines += [f"{'':<{mw}}     {d}" for d in st.get("diffstat") or []]
        if st["status"] == "grown" or (verbose and st["status"] in ("never", "unverified")):
            lines += [f"{'':<{mw}}   + {a}" for a in st.get("added") or []]
    return lines





def binding_desc(cap, cfg, root_name=None):
    """A binding as people read it, in explain and the grant prompt (Appendix C)."""
    cfg = cfg or {}
    src = cfg.get("from") or {}
    if cap == "status.relay":
        return "workmux relay"
    if cap == "git.fetch":
        return "ssh broker (fetch only)" + (f", key {cfg['key']['file']}" if (cfg.get("key") or {}).get("file") else ", the host's ssh agent")
    if cap == "git.sign":
        k = cfg.get("key") or {}
        return "host signing relay (commits of this run's only), " + (f"key {k['file']}" if k.get("file") else "the host's ssh agent")
    if cap == "nix":
        return "untrusted daemon relay: exposes the whole store read-only, drops closure-store"
    if cap in ("credential", "mcp"):
        where = src.get("file") or src.get("envFile") or (f"host ${src['env']}" if isinstance(src.get("env"), str) else "the host's environment")
        via = cfg.get("via", "env")
        how = f"{via} {where}" if cap == "credential" else f"{via} {cfg.get('env', '')} from {where}"
        if via == "file":
            # 0.2.0: the value in a file of the run's own; its variable holds the file's path
            how += f", as a file in /run/pot/secrets that {'its variable' if cap == 'credential' else cfg.get('env', '')} names"
        return how + " (the run holds it)"
    return "bound"


def label(x, report=None):
    """A source as Appendix C labels it: (pot), (root), (repo), (<kit>), (one run), (<context>)."""
    if "kit" in x:
        k = x["kit"]
        if k.startswith("root:"):
            return k[5:]
        if k.startswith("repo:"):
            return "repo"
        return kit_short(k, report or {})
    if "flag" in x:
        return "one run"
    if "root" in x:
        return {"default": "pot", "bundle": "repo"}.get(x["root"], "root")
    if "context" in x:
        return x["context"]
    if "binding" in x:
        return "binding"
    return ""


def release_move_text(m):
    """One accepted pin move (0.6.0): "release move to tuteur v0.3.0, signed by daniel@person"; an edge move
    (0.8.0): "edge move to pot main@0123456789ab, signed by agent@host"."""
    name = m["url"].rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1].removesuffix(".git") or m["url"]
    if "branch" in m:
        return f"edge move to {name} {m['branch']}@{m['commit'][:12]}, signed by {m['signer']}"
    return f"release move to {name} {m['tag']}, signed by {m['signer']}"


def explain_text(policy, report, root, width=100):
    """pot explain: every item with the file or grant it came from (Appendix C's shape), in sections
    separated by a blank line: the run (a summary: what runs, where, and what to do next), see, limits,
    reach, not in run, backend. WIDTH is the terminal's (100 when it is not one)."""
    out = []
    ctx = report["context"]
    cmd = report.get("command") or {}
    eff = [i for i in policy["items"] if i["effective"]]
    status_of = {k["kit"]: k for k in report.get("kits") or []}

    def src(i):
        return ", ".join(dict.fromkeys(l for l in (label(x, report) for x in i["sources"]) if l))

    def by(i):
        """The granted-by column: the kit's own name."""
        return ", ".join(dict.fromkeys(kit_short(x["kit"], report) if "kit" in x else label(x, report)
                                       for x in i["sources"] if "kit" in x or "flag" in x or "context" in x or "binding" in x))

    # ---- the run: a summary first
    out.append(f"run        {cmd.get('name') or '(shell)'}" + (f" -> {cmd['kit']}" if cmd.get("kit") else " (no kit ships it)"))
    inc = ctx.get("include") or []
    clone = policy["mode"] == "clone"
    wh = ctx.get("withhold") or []
    out.append(f"context    {ctx['name']}: {'clone (scratch)' if clone else policy['mode']}, access {policy['access']}, "
               f"{policy['backend']['name']}"
               + (f"; includes {', '.join('root:' + n for n in inc)}" if inc else "")
               + (f"; withholds {' '.join(wh)}" if wh else ""))
    for w in policy["workspace"]:
        if policy["access"] == "none":
            acc = "none: not in the run"
        elif clone:
            # the clone is the run's own, writable whatever the access; access read narrows its siblings, and a
            # read run's clone that left nothing is discarded at its end
            acc = "scratch clone, writable; your checkout is not in the run" + (
                "; siblings run read, and the clone is discarded at the end if it left nothing"
                if policy["access"] == "read" else "")
        else:
            acc = policy["access"]
        out.append(f"workspace  {w['id']} ({acc}) {w['path']}")
    scions = [k for k in report["kits"] if k["kind"] == "scion"]
    if scions:
        out += wrap_words("       submodules:", [f"{k['name']} {(k.get('source') or {}).get('tag', '')}".rstrip()
                                                 + (" (unverified)" if k["status"] == "unverified" else "") + ","
                                                 for k in scions], width, 19)
        out[-1] = out[-1].rstrip(",")
    todo = [next_action(k) for k in report["kits"] if k.get("applies") and k["status"] in ("never", "grown", "source", "unverified")]
    out += wrap_words("next       ", [t + ";" for t in todo[:-1]] + todo[-1:], width, 11) if todo else ["next       ready"]
    for k in report["kits"]:
        for m in k.get("accepted") or []:
            out.append(f"accepted   {release_move_text(m)} ({k['name']})")
        for p in k.get("generated") or []:
            out.append(f"accepted   {p} regenerated from the moved pins ({k['name']})")
    if report.get("argv") and report["argv"][:1] != [cmd.get("name")]:
        out += wrap_words("argv       ", report["argv"], width, 11)
    hooks = report.get("agentHooks") or []
    if hooks:
        out.append(f"hooks      {hooks[0]}")
        out += [f"           {h}" for h in hooks[1:]]

    # ---- see
    out.append("")
    pk = [i for i in eff if i["kind"] == "package"]
    std = [i for i in pk if any(x.get("root") == "standard" for x in i["sources"])]
    rest = [i for i in pk if i not in std]

    def pname(i):
        v = i.get("attr") or i["value"]
        return posixpath.basename(v)[33:] if v.startswith("/nix/store/") else v
    see = [f"standard tools ({len(std)})"] + [f"{pname(i)} ({src(i)})" for i in rest]
    out += wrap_words("see        ", [x + " ·" for x in see[:-1]] + see[-1:], width, 11)
    # env.set, file and dir rows, grouped by the kit (or source) that gives them
    groups = {}
    for i in eff:
        if i["kind"] in ("env.set", "file", "dir") and not i.get("mirror"):
            groups.setdefault(src(i), []).append(i)
    for g, items in groups.items():
        out.append(f"           {g}:")
        for i in items:
            if i["kind"] == "dir":
                n = len(i.get("links") or [])
                out.append(f"             dir {i['value']} (read-only): {n} {'entry' if n == 1 else 'entries'}")
                if i.get("skipped"):
                    kid = next((x["kit"] for x in i["sources"] if "kit" in x), None)
                    st = status_of.get(kid) or {}
                    head = f"               left out until {st['name']} is granted:" if st.get("status") in ("never", "grown") \
                        else "               left out:"
                    out += wrap_words(head, i["skipped"], width, 17)
            elif i["kind"] == "file":
                mode = {"fixed": "read-only", "seed": "copied in once", "reassert": "keys copied in at each start"}.get(i.get("mode"), "")
                out.append(f"             file {i['value']}" + (f", {mode}" if mode else ""))
            else:
                out.append(f"             env.set {i['value']}")
    for lab in dict.fromkeys(i["mirror"] for i in eff if i.get("mirror")):
        n = len([i for i in eff if i.get("mirror") == lab])
        out.append(f"           host {lab}: {n} files, read-only (what the run writes stays in its state)")

    # ---- limits: each protected path once, with every source's label
    out.append("")
    proposed = {p for w in policy.get("workspace") or [] for p in w.get("proposal") or []}
    prot = [i for i in eff if i["kind"] == "protect" and i["value"] not in proposed]
    if policy["access"] == "write":
        labels = {}
        for i in prot:
            for l in src(i).split(", "):
                if l and l not in labels.setdefault(i["value"], []):
                    labels[i["value"]].append(l)
        groups = {}
        for v, ls in labels.items():
            groups.setdefault(", ".join(ls), []).append(v)
        first = True
        for k, v in groups.items():
            out += wrap_words("limits     protect:" if first else " " * 20, v[:-1] + [f"{v[-1]} ({k})"], width, 20)
            first = False
    elif policy["access"] == "none":
        out.append("limits     no workspace (access none): the run does not see it, and starts in its home")
    elif clone:
        out.append(f"limits     access {policy['access']} in a scratch clone: the clone is writable, nothing in it "
                   "protected; siblings run read")
    else:
        out.append(f"limits     the workspace is read-only (access {policy['access']})")
    if proposed:
        out += wrap_words("           agent config:", [p for p in AGENT_CONFIG if p in proposed] + ["(a clone's proposal)"], width, 20)
    seal = list(dict.fromkeys(p for w in policy.get("workspace") or [] for p in w.get("sealed") or []))
    if seal:
        prot_labels = {i["value"]: src(i) for i in prot}
        if policy["backend"]["name"] == "bubblewrap":
            out.append(f"           sealed: {' '.join(seal)} ({prot_labels.get(seal[0]) or 'root'}): read-only entries; "
                       "a new one lasts for the run")
        else:
            out.append(f"           sealed: none ({policy['backend']['name']} cannot: {' '.join(seal)} stays read-only)")
    hid = [i for i in eff if i["kind"] == "hidden"]
    out.append(f"           hidden: {len(hid)} paths (pot explain --json lists them)")
    if any(i["kind"] == "network" and i["value"] == "none" for i in policy["items"]):
        out.append(f"           network: none (context {ctx['name']})")

    # ---- reach
    out.append("")
    rows = []
    for v in [i for i in eff if i["kind"] == "view"]:
        rows.append(("view", f"inspect: the machine read-only, minus secrets; in ~: {' '.join(v['home'])}", ctx["name"]))
    for kind in ("network", "read", "write", "socket", "env", "state", "capability", "unsandboxed"):
        for i in [i for i in policy["items"] if i["kind"] == kind and i["class"] == "reach"]:
            if not i["effective"] and i.get("why") == "not in this run":
                continue      # listed once, under "not in run"
            v = i["value"] if kind != "capability" else i.get("request", i["value"]).replace("capability ", "", 1)
            if kind == "state":
                v = f"{i['value']} -> {i.get('at')}" + (" (shared)" if i.get("shared") else "")
            if kind == "env" and i.get("secret"):
                v += " (the run holds it)"
            if i.get("via") == "mcp":
                v += " (mcp)"
            if kind == "capability" and i["effective"]:
                b = next((b for b in policy.get("bindings") or [] if b["request"] == i.get("request") and b["kit"] in str(i["sources"])), None)
                if b:
                    cfg = ((root.get("bindings") or {}).get(b["capability"]) or {}).get(b["selector"])
                    v += f": {binding_desc(b['capability'], cfg)}"
                    if b["capability"] == "nix" and report.get("nixGate"):
                        v += f"; refused, no run starts ({report['nixGate']})"
            status = by(i) if i["effective"] else f"{by(i)}: {i.get('why', 'not in this run')}"
            rows.append((kind, v, status))
    w = min(max([len(v) for _, v, _ in rows] + [40]), 60) + 2
    out.append(f"reach{' ' * (w + 6)}granted by")
    for kind, v, status in rows:
        if len(v) > w:
            out += wrap_words(f"  {kind:<10} ", v.split(" "), width, 13)
            out.append(f"  {'':<10} {'':<{w}} {status}")
        else:
            out.append(f"  {kind:<10} {v:<{w}} {status}")
    kind = ((root.get("backends") or {}).get(policy["backend"]["name"]) or {}).get("kind")
    out += children_lines(policy.get("children") or {}, width, seatbelt=kind == "seatbelt")

    # ---- not in run: each kit's items under its row, filled to the width
    nir = [k for k in report["kits"] if k["status"] in ("never", "grown", "source", "unverified")]
    if nir:
        out.append("")
    for k in nir:
        out.append(f"not in run {k['name']} ({k['kit']}): {STATUS_WORDS[k['status']]}" + (":" if k["added"] else ""))
        if k["added"]:
            out += wrap_words(" " * 13, [a + "," for a in k["added"][:-1]] + k["added"][-1:], width, 13)

    # ---- backend
    out.append("")
    b = policy["backend"]
    lacks = [g for g in GUARANTEES if g not in b["proved"]]
    out += wrap_words("backend    ", f"{b['name']} proves {' '.join(b['proved']) or 'nothing'}; lacks {' '.join(lacks)}".split(" "),
                      width, 11)
    if report.get("backendWhy"):
        # pot phase 2: why this backend (--backend, the context's, the root's default, a sibling's caller)
        out.append(f"{'':<11}chosen by {report['backendWhy']}")
    # §11: resource-limits is proved per run, for a run in a user systemd scope; C1: and a backend that upholds it
    sc = report.get("scope") or {}
    res = b.get("resources") or {}
    lim = root.get("limits") or {}
    if res.get("limits") or (sc.get("limits") and not res):
        out.append(f"resources  this run: a user systemd scope, {sc.get('limits') or res['limits']}")
    elif kind != "seatbelt" and res.get("why") == cant_uphold(b["name"]):
        out.append(f"resources  none ({res['why']})")
    elif sc.get("note"):
        out.append(f"resources  {sc['note']}")
    elif kind == "seatbelt":
        out.append("resources  none (Seatbelt has no resource limits)")
    else:
        out.append(f"resources  none at a terminal; a run without one gets a user systemd scope, "
                   f"MemoryMax={lim.get('memoryMax', '50%')} TasksMax={lim.get('tasksMax', 2048)}")
    out.append("note       a kit command started in this run (its wrapper) runs under its own policy, from the children table")
    return "\n".join(out) + "\n"


BUNDLE_VERSION = 1
BUNDLE_FIELDS = ("protect", "scions", "self", "version")


def validate_bundle(b, where="pot-kits"):
    """A pot-kits bundle's kit.json (contract pot-kits/1), checked: its version, its fields, each kit
    (unknown fields are errors, named by the kit's own `file`), and its protect list (paths relative to
    the flake directory, or "**/NAME")."""
    if not isinstance(b, dict):
        raise KitError(f"{where}: kit.json is not an object")
    if b.get("version") != BUNDLE_VERSION:
        raise KitError(f"{where}: kit.json is version {b.get('version')!r}, and this pot reads version {BUNDLE_VERSION}")
    for k in b:
        if k not in BUNDLE_FIELDS:
            raise KitError(f"{where}: kit.json: {k} is not a pot-kits field ({', '.join(BUNDLE_FIELDS)})")
    kits = ([("self", b["self"])] if b.get("self") is not None else []) + sorted((b.get("scions") or {}).items())
    if not isinstance(b.get("scions") or {}, dict):
        raise KitError(f"{where}: kit.json: scions is an object of kits")
    for n, k in kits:
        if not isinstance(k, dict) or not isinstance(k.get("file"), str):
            raise KitError(f"{where}: kit.json: {n} is not a kit with its file")
        validate_kit(k, k["file"], "/home/user", root=False)
    for p in _list(b.get("protect"), f"{where}: protect"):
        check_protect(p, f"{where}: protect")


def bundle_kits(b):
    """A pot-kits bundle's kits, as (slot, kit): "self" (the repo kit) first, then "scions.NAME" by name. B is None when
    the repository has no bundle."""
    kits = [("self", b["self"])] if (b or {}).get("self") else []
    return kits + [(f"scions.{w}", k) for w, k in sorted(((b or {}).get("scions") or {}).items())]


def find_recipe(b, name, ctxname):
    """pot dispatch --recipe NAME (0.7.0): the recipe NAME of a checked pot-kits bundle's kits (the repo kit's and each
    submodule kit's kit/1 `recipes`; the producer's own recipes are in kits.just alone), as (slot, body). A name no kit
    has, or two kits have, is refused (exit 2)."""
    kits = bundle_kits(b)
    have = sorted({n for _, k in kits for n in (k.get("recipes") or {})})
    found = [(w, k["recipes"][name]) for w, k in kits if name in (k.get("recipes") or {})]
    if not found:
        there = ", ".join(have) if have else "it has none"
        raise Refusal(f"pot ({ctxname}): no recipe {name} in this repository's kits ({there})", 2)
    if len(found) > 1:
        raise Refusal(f"pot ({ctxname}): two kits have a recipe {name} ({' and '.join(w for w, _ in found)})", 2)
    return found[0]


def recipe_params(body):
    """A recipe's params (kit 1.3), {} for the string form and for none."""
    return (body.get("params") if isinstance(body, dict) else None) or {}


def resolve_params(body, given, name, ctxname):
    """--params JSON (GIVEN, parsed: any JSON value) for the recipe NAME, checked against its params: the values, each
    normalised, with each default filled in (a param with no value and no default is absent). Refused with exit 2:
    not an object, an unknown param (the first, sorted), a missing required one (the first, sorted), a bad value."""
    params = recipe_params(body)
    if not isinstance(given, dict):
        raise Refusal(f'pot ({ctxname}): --params is a JSON object of the recipe\'s params ({{"name": value, …}})', 2)
    unknown = sorted(k for k in given if k not in params)
    if unknown:
        have = f"its params: {', '.join(sorted(params))}" if params else "it has none"
        raise Refusal(f"pot ({ctxname}): recipe {name} has no param {unknown[0]} ({have})", 2)
    for k in sorted(params):
        if params[k].get("required") and k not in given:
            raise Refusal(f"pot ({ctxname}): recipe {name} needs param {k}", 2)
    values = {}
    for k in sorted(params):
        if k in given:
            v, reason = param_value(params[k], given[k])
            if reason:
                raise Refusal(f"pot ({ctxname}): param {k} of recipe {name}: {reason}", 2)
            values[k] = v
        elif params[k].get("default") is not None:
            values[k] = param_value(params[k], params[k]["default"])[0]
    return values


def params_digest(values):
    """The digest of a run's param values after defaults: sha256- and the base64 of the SHA-256 of their canonical JSON
    (keys sorted, no spaces, UTF-8)."""
    text = json.dumps(values, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii")


def param_words(p, v):
    """A param's value as argv words: a bool true is its flag alone and false nothing; a set is one word per value
    (with its flag before each one when it is a flag); an int is decimal."""
    if p["type"] == "bool":
        return [p["flag"]] if v else []
    vs = v if p["type"] == "set" else [v]
    return [w for x in vs for w in ([p["flag"], str(x)] if p.get("flag") is not None else [str(x)])]


def recipe_plan(b, name, ctxname, given=None):
    """pot dispatch --recipe NAME --params JSON: the run a recipe makes. argv is the command, the recipe's literal
    words, the flag params by name, then (when any positional gives a word) "--" and the positionals by position."""
    slot, body = find_recipe(b, name, ctxname)
    values = resolve_params(body, {} if given is None else given, name, ctxname)
    params = recipe_params(body)
    argv = (body if isinstance(body, str) else body["run"]).split(" ")
    for k in sorted(params):
        if params[k].get("flag") is not None and k in values:
            argv += param_words(params[k], values[k])
    tail = [w for _, k in sorted((params[k]["position"], k) for k in params if params[k].get("position") is not None)
            if k in values for w in param_words(params[k], values[k])]
    if tail:
        argv += ["--"] + tail
    return {"argv": argv, "kit": slot, "export": name, "values": values, "params_digest": params_digest(values),
            "produces": body.get("produces") if isinstance(body, dict) else None}


def recipe_argv(b, name, ctxname, given=None):
    """The argv of recipe_plan: the recipe's words and its params'."""
    return recipe_plan(b, name, ctxname, given)["argv"]


EXPORTS_CONTRACT = "exports/1"


def exports_doc(b, version):
    """exports/1: the bundle's kits' recipes (never the producer's own), each with its params and what it produces,
    sorted by name. B None (no bundle) or kits with no recipe give "exports": []."""
    out = []
    for slot, k in bundle_kits(b):
        for n, body in (k.get("recipes") or {}).items():
            attrs = body if isinstance(body, dict) else {}
            run = body if isinstance(body, str) else body["run"]
            params = [{"name": pn, "type": p.get("type"), "description": p.get("description"),
                       "required": p.get("required") or False, "default": p.get("default"), "pattern": p.get("pattern"),
                       "options": p.get("options"), "flag": p.get("flag"), "position": p.get("position")}
                      for pn, p in sorted(recipe_params(body).items())]
            out.append({"name": n, "description": attrs.get("description"), "kit": slot, "command": run.split(" ")[0],
                        "params": params, "produces": attrs.get("produces")})
    out.sort(key=lambda e: (e["name"], e["kit"]))
    return {"contract": EXPORTS_CONTRACT, "producer": {"tool": "pot", "version": version}, "exports": out}


def exports_text(b, version):
    """exports/1's canonical bytes (as text): sorted keys, a two-space indent, a trailing newline."""
    return json.dumps(exports_doc(b, version), sort_keys=True, indent=2, ensure_ascii=False) + "\n"


BRANCH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._/-]*")


def branch_name(b):
    """Whether B is a branch name pot fetches (0.8.0's edge): plain characters, no "..", "//" or a part that starts
    with ".", no ".lock", "/" or "." at its end, never a leading "-" (an option) or a full ref."""
    return (isinstance(b, str) and BRANCH.fullmatch(b) is not None and ".." not in b and "//" not in b
            and not b.endswith((".lock", "/", ".")) and not b.startswith("refs/")
            and all(p and not p.startswith(".") for p in b.split("/")))


def validate_root(root):
    """The root's manifest, checked when it builds: its kits, repo kits and contexts."""
    for n, k in (root.get("kits") or {}).items():
        if not NAME_RE.fullmatch(n) or n.count("@") > 1:
            raise KitError(f"the root's kits: {n!r} is not a kit name (NAME or NAME@INSTANCE)")
        validate_kit(k, k.get("file", f"programs.pot.kits.{n}"), "/home/user")
    for n, k in (root.get("repoKits") or {}).items():
        validate_kit(k, k.get("file", f"programs.pot.repoKits.{n}"), "/home/user", root=False)
    for n in (root.get("contexts") or {}):
        if n in VERBS:
            raise KitError(f"the root's contexts: {n} is a pot verb")
        b = resolve_context(root, n).get("backend")
        # pot phase 2: a context's backend is one the root offers (mkRoot says so first, as it evaluates)
        if b not in (None, "auto") and b not in (root.get("backends") or {}):
            raise KitError(f"the root's contexts: {n}: backend = \"{b}\": the root offers {', '.join(sorted(root.get('backends') or {})) or 'none'}")
        # the msb backend runs dispatch clones only (its work comes out of the VM as commits)
        if b not in (None, "auto") and ((root.get("backends") or {}).get(b) or {}).get("kind") == "msb" \
                and resolve_context(root, n)["mode"] != "clone":
            raise KitError(f"the root's contexts: {n}: backend = \"{b}\" runs dispatch clones only: give mode = \"clone\" "
                           "(or extends = \"dispatch\")")
    for h in root.get("hidden") or []:
        norm_path(h, "the root's hidden")
    for h in (root.get("inspect") or {}).get("home") or []:
        norm_path(h, "the root's inspect.home")
    for b in root.get("bindings") or {}:
        if b not in CAPABILITIES:
            raise KitError(f"the root's bindings: {b} is not a capability ({', '.join(CAPABILITIES)})")
    edge = root.get("edge")
    if edge is not None and not isinstance(edge, dict):
        raise KitError("the root's edge: must be { \"CONSUMER\" = [ { url; branch; } ]; }")
    for n, ps in (edge or {}).items():
        if n.startswith("repo:") or not ps or not isinstance(ps, list):
            raise KitError(f"the root's edge: {n!r}: a repo kit's identity without repo: "
                           "(host[:port]/path), and a list of { url; branch; }")
        for p in ps:
            if not isinstance(p, dict) or set(p) != {"url", "branch"} or not isinstance(p["url"], str) or not p["url"]:
                raise KitError(f"the root's edge: {n}: each provider is {{ url; branch; }}")
            if not branch_name(p["branch"]):
                raise KitError(f"the root's edge: {n}: {p['branch']!r} is not a branch name")


if __name__ == "__main__":
    import sys
    try:
        with open(sys.argv[2]) as f:
            data = json.load(f)
        if sys.argv[1] == "validate":
            # pot-kits (pot.lib.kitsFor, as it builds): the repo kit, each scion's, and the protect list
            validate_bundle(data)
        elif sys.argv[1] == "validate-root":
            validate_root(data)
        else:
            raise SystemExit(f"usage: compose.py validate|validate-root FILE")
    except Refusal as e:
        print(f"pot: {e.message}", file=sys.stderr)
        sys.exit(1)
