"""pot: the bubblewrap backend (design §11).

    backend probe|prepare|run|after|cleanup <run dir>

The backend reads <run dir>/policy.json (policy.json v1, the contract) and the launcher's facts in
<run dir>/launch.json (the argv, the working directory, the closure, the caller's identity), and
carries the policy out with bubblewrap. --config names the store paths this backend was built with.

Guarantees it proves (probe): closure-store own-netns own-pidns no-tiocsti protected-as-mounts
local-listen in-place same-path-clone private-proxy root-files. Never nest (v2.20.0): a run's narrower
children are siblings the host starts (siblings.py), and every run gets --disable-userns.

What it does with the workspace (in place): the repository bound writable, each git directory, its
config and hooks, the files that say where a repository is, and the protect list bound onto
themselves (mount points: not renamed, removed or replaced; read-only where protected). A link on a
protected path, or a protected file with a second hard link, stops the run.
"""
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# 0.3.0: the workspace's pins and the host's look, shared with pot's core and the container backend (pins.py)
from pins import (EMPTY_BLOB, GIT, GITFILES, HOST_RUN_EXTRA, PLACED, PLACEHOLDERS, SEAL_MAX, Pins, Stop,  # noqa: E402,F401
                  fingerprint, fold, git, git_lines, git_run, hostrun_hashes, refs, sealed_dirs, sealed_left, tilde, visible, walk_named)
import pins as P  # noqa: E402
import fg as F  # noqa: E402
import sign as SG  # noqa: E402

GUARANTEES = ["closure-store", "own-netns", "own-pidns", "no-tiocsti", "protected-as-mounts", "local-listen",
              "in-place", "same-path-clone", "private-proxy", "root-files",
              # C1: the sandbox is pot's child, so it stays in pot's resource scope; pot keeps it only for a run there
              "resource-limits"]
SECRET_RE = re.compile(r"^(\.env|\.env\..*|.*\.tfstate.*|id_(rsa|dsa|ecdsa|ed25519).*|\.git-credentials|\.netrc"
                       r"|.*\.pem|.*\.key)$")
PAYLOAD_DIRS = {".venv", "node_modules", "site-packages"}


def load(rundir, check=True, backend="bubblewrap"):
    """policy.json and launch.json. With CHECK, a run for another system than the host's is refused (policy-1's
    `system`, launch-1's `guestStore`): this backend runs the host's packages only, as the container backend refuses
    it (review round 1, L3). The refusal's own message reads the files without it (its context)."""
    with open(os.path.join(rundir, "policy.json")) as f:
        policy = json.load(f)
    with open(os.path.join(rundir, "launch.json")) as f:
        launch = json.load(f)
    if check:
        other_system(policy, launch, host_system(), backend)
    return policy, launch


def host_system():
    """The host's Nix system (aarch64-darwin, x86_64-linux), as pot_backend::policy::host_system."""
    import platform
    arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(platform.machine().lower(), platform.machine().lower())
    return f"{arch}-{'darwin' if sys.platform == 'darwin' else sys.platform}"


def other_system(policy, launch, host, backend):
    s = policy.get("system")
    if s is not None and s != host:
        raise Stop(f"the {backend} backend runs packages built for this host ({host}), not {s}")
    if launch.get("guestStore") is not None:
        raise Stop(f"launch.json names a guestStore, which the {backend} backend does not use")


def eff(policy, kind):
    return [i for i in policy["items"] if i["kind"] == kind and i["effective"]]


# ---------------------------------------------------------------- probe

def probe(cfg):
    r = subprocess.run([cfg["bwrap"], "--unshare-all", "--unshare-user", "--disable-userns", "--ro-bind", "/", "/", "true"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(json.dumps({"guarantees": [], "error": r.stderr.strip()}))
        return
    # v2.20.0: no backend proves nest (a run starts its narrower children as siblings, on the host)
    print(json.dumps({"guarantees": GUARANTEES}))


# ---------------------------------------------------------------- prepare

EMPTY = None   # <run dir>/empty, set by prepare: what a hidden file, a secret or a socket shows


def seal(mount, src, dest, base):
    """v2.19.1: a sealed folder: BASE, a folder of the run's own in its run directory, bound read-write at DEST, with
    each entry of SRC bound read-only into it (a link as the same link). So no entry can be written, replaced, renamed
    or deleted (a mount point), and a new entry, such as pi's settings.json.lock, lands in BASE: never on the host,
    listed by the after step (sealed_left), and removed with the run directory. An entry the host adds during the run
    is not seen. Returns the entries' names (their mount points in BASE are pot's, not the run's)."""
    os.makedirs(base, mode=0o700, exist_ok=True)
    mount(dest, 1, ["--bind", base, dest])
    names = sorted(os.listdir(src))
    for e in names:
        s, d = os.path.join(src, e), os.path.join(dest, e)
        if os.path.islink(s):
            mount(d, 1, ["--symlink", os.readlink(s), d])
        else:
            mount(d, 1, ["--ro-bind", s, d])
    return names



def masked(p):
    """bwrap arguments that hide P: a directory as an empty read-only tmpfs, anything else as an
    empty read-only file."""
    if os.path.isdir(p) and not os.path.islink(p):
        return [["--tmpfs", p], ["--remount-ro", p]]
    return [["--ro-bind", EMPTY, p]]


def unseen(policy):
    """0.2.0: with access none the run has no workspace: each repository's top and its git common directory, which
    nothing binds and which are masked where a bound folder (or inspect's view) would show them."""
    out = []
    if policy["access"] == "none":
        for w in policy["workspace"]:
            for p in (w["path"], w["common"]):
                if not any(p == q or p.startswith(q.rstrip("/") + "/") for q in out):
                    out.append(p)
    return out


def start_dir(policy, launch):
    """Where the command starts: the caller's folder, or with access none (no workspace to start in) the run's home."""
    return launch["home"] if policy["access"] == "none" else launch["cwd"]


def depth(p):
    return p.rstrip("/").count("/")


def secret_walk(cfg, dirs):
    """§5: secret files in readable trees (gitignore-unaware: secrets are gitignored by design), and sockets."""
    dirs = [d for d in dirs if os.path.isdir(d)]
    if not dirs:
        return [], []
    r = subprocess.run([cfg["fd"], "-HI", "-u", "--type", "f", "--type", "l", "--absolute-path",
                        "-0", SECRET_RE.pattern, *dirs], capture_output=True, check=False)
    secrets = []
    for e in r.stdout.split(b"\0"):
        if not e:
            continue
        p = os.fsdecode(e)
        n = os.path.basename(p)
        if n.startswith("id_") and n.endswith(".pub"):
            continue
        if (n.endswith(".pem") or n.endswith(".key")) and PAYLOAD_DIRS & set(p.split("/")):
            continue
        if n.startswith("id_") and not re.match(r"id_(rsa|dsa|ecdsa|ed25519)", n):
            continue
        secrets.append(p)
    s = subprocess.run([cfg["fd"], "-HI", "-u", "--type", "s", "--absolute-path", "-0", ".", *dirs],
                       capture_output=True, check=False)
    socks = [os.fsdecode(e) for e in s.stdout.split(b"\0") if e]
    return secrets, socks


def sockets_in(cfg, dirs):
    out = []
    for d in dirs:
        if os.path.isdir(d) and not os.path.islink(d):
            r = subprocess.run([cfg["find"], d, "-xdev", "-type", "s", "-print0"], capture_output=True, check=False)
            out += [os.fsdecode(e) for e in r.stdout.split(b"\0") if e]
    return out


def hm_links(home):
    """home-manager's generated files: (link in ~, its target), from the current generation."""
    for c in (".local/state/nix/profiles/home-manager/home-files", ".local/state/home-manager/gcroots/current-home/home-files"):
        hf = os.path.join(home, c)
        if os.path.isdir(hf):
            break
    else:
        return []
    hf = os.path.realpath(hf)
    out = []
    for d, ds, fs in os.walk(hf):
        for n in list(ds) + fs:
            p = os.path.join(d, n)
            if not os.path.islink(p):
                continue
            rel = p[len(hf) + 1:]
            target = os.path.join(home, rel)
            if os.path.islink(target) and os.readlink(target).startswith("/nix/store/"):
                out.append((target, os.readlink(target)))
            if n in ds:
                ds.remove(n)
    return out


def binding(policy, cap):
    return [b for b in policy.get("bindings") or [] if b["capability"] == cap]


def safe_dest(root, rel):
    """ROOT/REL, refusing a link anywhere below ROOT: the run writes ROOT (its state), and the host
    must never write through a link the run planted (P3)."""
    p = root
    for part in rel.split("/")[:-1]:
        p = os.path.join(p, part)
        if os.path.islink(p):
            raise Stop(f"{p} is a symbolic link in the run's state: pot won't write through it")
        os.makedirs(p, exist_ok=True)
    return os.path.join(p, rel.split("/")[-1])


def set_key(d, path, value, workspaces):
    """d[path] = value, with "*" in path standing for each workspace path (projects.*.x)."""
    head, rest = path[0], path[1:]
    for k in (workspaces if head == "*" else [head]):
        if not rest:
            d[k] = value
        else:
            if not isinstance(d.get(k), dict):
                d[k] = {}
            sub = value
            set_key(d[k], rest, sub, workspaces)


def get_key(d, path):
    for k in path:
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def into_state(policy, launch, i):
    """files in mode seed (copied into state on first use) or reassert (listed keys rewritten from
    the source at every start), written by the host into the run's state directory."""
    home = launch["home"]
    dest = home + i["value"][1:]
    st = next((s for s in policy["mounts"]["state"] if dest.startswith(home + s["at"][1:] + "/")), None)
    if st is None:
        raise Stop(f"{i['value']} ({i['mode']}) is not inside a state request's directory")
    rel = dest[len(home + st["at"][1:]) + 1:]
    target = safe_dest(st["dir"], rel)
    if os.path.islink(target):
        os.unlink(target)
    if i["mode"] == "seed":
        if i.get("refresh") or not os.path.lexists(target):
            with open(i["source"], "rb") as f, open(target + ".pot-tmp", "wb") as g:
                g.write(f.read())
            os.replace(target + ".pot-tmp", target)
        return
    with open(i["source"]) as f:
        src = json.load(f)
    try:
        with open(target) as f:
            cur = json.load(f)
        if not isinstance(cur, dict):
            cur = {}
    except (OSError, ValueError):
        cur = {}
    ws = [w["path"] for w in policy["workspace"]] or [launch["cwd"]]
    for k in i.get("keys") or []:
        path = k.split(".")
        v = get_key(src, [p for p in path])
        if v is None and "*" in path:
            v = get_key(src, path)
        set_key(cur, path, v, ws)
    with open(target + ".pot-tmp", "w") as f:
        json.dump(cur, f, indent=2)
    os.replace(target + ".pot-tmp", target)


# the not-found shims, last on PATH: advice for what a run often looks for (§8)
NOTFOUND = {
    "nix": "nix needs the nix capability: the repo kit's requests.capabilities = [ { name = \"nix\"; } ], then pot grant",
    "nix-build": "nix-build needs the nix capability", "nix-shell": "nix-shell needs the nix capability",
    "ssh": "ssh is not in this run: git fetch over ssh is the git.fetch capability; anything else, on the host",
    "scp": "scp is not in this run: run it on the host",
    "sudo": "sudo is host-only: pot host sudo …, or run it on the host",
    "systemctl": "systemctl is host-only (pot inspect diagnoses; pot host repairs)",
    "docker": "docker is host-only: its socket is root-equivalent",
    "home-manager": "home-manager is host-only: run it on the host",
    "darwin-rebuild": "darwin-rebuild is host-only: run it on the host",
    "nixos-rebuild": "nixos-rebuild is host-only: run it on the host",
}
# Only programs a run must not have get a shim: a shim for an ordinary name (node, say) would be found
# by programs that look for one on PATH and fall back without it (bun's node). Every other name gets
# bash's command_not_found_handle (BASH_ENV), and the startup check of the command itself.


def not_found_body(ctx, launch):
    """The not-found handler's body: the startup check's words and permanent fix."""
    alts = [a for a in (launch.get("pkgFix") or "programs.pot.tools\nor the repo kit's tools").split("\n") if a]
    once = "pot " + ("" if ctx == "work" else ctx + " ") + "--package PKG …"     # D1: the run's own context
    body = "  one run:   " + once + "\\n  permanent: " + alts[0] + "\\n" + "".join(f"             {a}\\n" for a in alts[1:])
    body = body.replace("%", "%%").replace("'", "'\\''")
    return ("{ printf 'pot (%s): %s is not in this run.\\n" + body + "' "
            f"'{ctx}' \"$1\" >&2; return 127; }}")


def write_own(cfg, rundir, policy, launch):
    ctx = policy["context"]
    b = os.path.join(rundir, "bin")
    nf = os.path.join(rundir, "notfound")
    os.makedirs(b, exist_ok=True)
    os.makedirs(nf, exist_ok=True)
    shim = f"#!/bin/sh\nexec {cfg['python']} -I -S {cfg['shim']} %s \"$@\"\n"
    own = {}
    if binding(policy, "status.relay"):
        own["workmux"] = shim % "workmux"
    if binding(policy, "git.fetch"):
        own["pot-ssh"] = shim % "ssh"
    if binding(policy, "git.sign"):
        own["pot-sign"] = shim % "sign"
    for n, text in own.items():
        with open(os.path.join(b, n), "w") as f:
            f.write(text)
        os.chmod(os.path.join(b, n), 0o555)
    for n, msg in NOTFOUND.items():
        if n == "nix" and binding(policy, "nix"):
            continue
        with open(os.path.join(nf, n), "w") as f:
            f.write(f"#!/bin/sh\necho {shlex.quote(f'pot ({ctx}): ' + msg)} >&2\nexit 127\n")
        os.chmod(os.path.join(nf, n), 0o555)
    with open(os.path.join(rundir, "bash_env"), "w") as f:
        f.write("# pot: what a run's bash says for a program that is not in the run\n"
                f"command_not_found_handle() {not_found_body(ctx, launch)}\n")
    with open(os.path.join(rundir, "mcp.json"), "w") as f:
        json.dump({"mcpServers": mcp_servers(policy)}, f, indent=2)


def mcp_servers(policy):
    """The MCP configuration's servers (/run/pot/mcp.json, the format Claude Code reads). The key never in it: with
    via env the header names its variable (${NAME}, expanded by the client); with via file (0.2.0) the variable names
    a file, so a header helper (headersHelper, a shell command the client runs) reads the key from that file and
    prints the header, with shell builtins alone (the value never reaches an argument)."""
    servers = {}
    for m in binding(policy, "mcp"):
        env = (m.get("env") or [None])[0]
        srv = {"type": "http", "url": m["url"]}
        if env:
            scheme = m.get("scheme", "Bearer")
            header = m.get("header") or "Authorization"
            if m.get("via") == "file":
                left, right = json.dumps({header: (scheme + " " if scheme else "") + "\0"}).split("\\u0000")
                srv["headersHelper"] = f'read -r v < "${env}"; printf \'%s%s%s\' {shlex.quote(left)} "$v" {shlex.quote(right)}'
            else:
                srv["headers"] = {header: f"{scheme} ${{{env}}}" if scheme else f"${{{env}}}"}
        servers[m["server"]] = srv
    return servers


SECRETS = "secrets"     # 0.2.0: <run dir>/secrets, the run's /run/pot/secrets: via file bindings' values


def secret_names(policy):
    """The variables of credential and mcp bindings with via file: each gets a file, its variable that file's path."""
    return {n: b for b in binding(policy, "credential") + binding(policy, "mcp") if b.get("via") == "file"
            for n in b.get("env") or []}


def make_secrets(policy, rundir):
    """prepare: the run's secrets folder (mode 700), empty, when a binding has via file; run() fills it."""
    d = os.path.join(rundir, SECRETS)
    remove_secrets(rundir)
    if secret_names(policy):
        os.mkdir(d, 0o700)
    return d


def deliver(policy, rundir, at, vals):
    """What credentials() read, for the run's environment: a via file binding's value written to a file of
    <run dir>/secrets (mode 400, this user's, never through a link) and its variable set to that file's path in the
    run (AT/NAME); every other value as it is."""
    files = secret_names(policy)
    env = {}
    for n, v in vals.items():
        b = files.get(n)
        if b is None:
            env[n] = v
            continue
        if b["capability"] == "mcp" and re.search(r'["\\\x00-\x1f\x7f]', v):
            raise Stop(f"the mcp binding {b['selector']}: its key holds a quote, a backslash or a control character, which "
                       "its header helper cannot carry: use via = \"env\"")
        p = os.path.join(rundir, SECRETS, n)
        if os.path.lexists(p):
            os.unlink(p)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
        with os.fdopen(fd, "w") as f:
            f.write(v)
        env[n] = f"{at}/{n}"
    return env


def remove_secrets(rundir):
    """The run's secrets folder, at the run's end and at cleanup (also when prepare stopped): removed, never through
    a link."""
    d = os.path.join(rundir, SECRETS)
    if os.path.islink(d):
        os.unlink(d)
    elif os.path.isdir(d):
        shutil.rmtree(d, ignore_errors=True)


def key_file(path):
    """A binding's key file: NAME=VALUE lines (`export NAME=VALUE` too; `#` comments and blank lines
    skipped; quotes stripped), or None when it holds no such line."""
    vals = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].lstrip()
            k, eq, v = line.partition("=")
            if eq and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k.strip()):
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                vals[k.strip()] = v
    return vals or None


def credentials(policy):
    """The values credential and mcp bindings pass by env (or file): read on the host at run time,
    never written to policy.json, launch.json or a log. {NAME: value}.

    from.file: NAME=VALUE lines naming the variables; a credential's file with no such line is one
    value, the whole file (a token file). An mcp key file must name its variable.
    from.env (or nothing): the host's variables of the same names."""
    out = {}
    for b in binding(policy, "credential") + binding(policy, "mcp"):
        src = b.get("from") or {}
        names = b.get("env") or []
        f = src.get("file") or src.get("envFile")
        if f:
            path = os.path.expanduser(f)
            try:
                vals = key_file(path)
                if vals is None:
                    if b["capability"] == "mcp" or len(names) != 1 or src.get("envFile"):
                        raise Stop(f"the {b['capability']} binding {b['selector']} reads {f}, which holds no "
                                   f"NAME=VALUE line for {', '.join(names) or 'its variable'}: write {names[0] if names else 'NAME'}=… in it")
                    with open(path) as fh:
                        vals = {names[0]: fh.read().strip()}
            except OSError as e:
                raise Stop(f"the {b['capability']} binding {b['selector']} reads {f}: {e.strerror}")
            missing = [n for n in names if n not in vals and n != "AWS_CREDENTIAL_EXPIRATION"]
            if missing:
                raise Stop(f"the {b['capability']} binding {b['selector']} reads {f}, which has no {', '.join(missing)}")
            out.update({n: vals[n] for n in names if n in vals})
        else:
            for n in names:
                v = os.environ.get(src["env"]) if isinstance(src.get("env"), str) and len(names) == 1 else os.environ.get(n)
                if v is not None:
                    out[n] = v
    return out


def mirrors_text(policy):
    """The README's lines for each mirror dir (kit 1.1's dirs mode mirror), by its label."""
    out = ""
    for lab in dict.fromkeys(i["mirror"] for i in policy["items"] if i.get("mirror")):
        cps = sorted({i["value"].rsplit("/", 1)[-1] for i in policy["items"] if i.get("mirror") == lab and i.get("refresh")})
        cp = " and ".join(cps)
        out += (f"- The host's {lab} for this workspace is read-only here" + (f"; {cp} {'is a writable copy' if len(cps) == 1 else 'are writable copies'}" if cps else "")
                + f". New {lab} files" + (f", and a changed {cp}," if cps else "") + " are copied out for the person to review when the run ends; "
                "nothing is written back to the host.\n")
    return out


def readme(policy, launch):
    ctx = policy["context"]
    no_workspace = ("- There is no workspace (access `none`): the repository is not in this run, and the command\n"
                    "  started in HOME.\n") if policy["access"] == "none" else ""
    names = sorted(secret_names(policy))
    via_file = (f"- {', '.join(names)}: each names a file in /run/pot/secrets that holds its value (read-only,\n"
                "  this run's alone, removed when it ends).\n") if names else ""
    signing = ("- Commits made here are signed by the host as you make them (git.sign), only when the committer is\n"
               "  this run's user.name and user.email and the message keeps its `Pot-Run:` trailer; tags are not.") \
        if binding(policy, "git.sign") else "- Commits made here are unsigned; the host signs them afterwards."
    # a clone, as pot explain and the startup line say: writable whatever the access, the checkout not in the run
    clone = policy.get("mode") == "clone" and policy["access"] != "none"
    if not clone:
        workspace = ""
    elif policy["access"] == "read":
        workspace = ("- The workspace is a scratch clone, writable: access `read` does not make it read-only, and\n"
                     "  your checkout is not in this run. Siblings run read, and the clone is discarded at the end\n"
                     "  if it left nothing; what it left comes back for the person to review on the host (`pot\n"
                     "  review`), and no branch of the checkout moves until they fetch it.\n")
    else:
        workspace = ("- The workspace is a scratch clone, writable; your checkout is not in this run. Its commits\n"
                     "  come back for the person to review on the host (`pot review`); no branch of the checkout\n"
                     "  moves until they fetch them.\n")
    return f"""# pot: this run ({ctx})

You are inside a pot run, context `{ctx}`, access `{policy['access']}`{' (scratch clone)' if clone else ''}.
The policy is /run/pot/policy.json; `pot why PATH|HOST|CMD|VAR` explains one item.

- HOME is empty but for what the policy places there. ~/.pot-hidden lists the paths
  hidden from every run: they are not mounted here, and cannot be written.
- The network goes only through the run's proxy, to the hosts the policy grants. When a client
  prints `CONNECT tunnel failed, response 403`, `tunnel error`, a 403, or `Could not resolve host`,
  the sandbox refused it: read /run/pot/denials, or run `pot why HOST`.
- A program that is not here is not in this run: `pot why NAME` says how to add it.
- Protected files (what decides the sandbox, what the host runs, agent configuration) are
  read-only, and their folders cannot be renamed or removed. Edit them on the host.
{signing}
{workspace}{no_workspace}{via_file}{mirrors_text(policy)}- Every denial message starts `pot ({ctx}):`.
"""


def workspace_pins(cfg, launch, w):
    """0.3.0: an in-place workspace's pins as pot's core resolved them at the run's start (launch.json's pins), else
    (a launch.json written without them) resolved here, by the same code (pins.resolve_workspace). A refusal there
    stops the run with its message; each pin is checked again (X2: a link, a hard link or another kind since stops the
    run); then the placeholders are created (PLACED, for cleanup)."""
    d = next((x for x in launch.get("pins") or [] if x["top"] == w["path"]), None) or P.resolve_workspace(cfg["git"], w)
    if d.get("refused"):
        raise Stop(d["refused"]["message"])
    P.recheck(d)
    P.place(d)
    return Pins.from_data(d, w["protected"])


def prepare(cfg, rundir, print_cmd=False):
    global EMPTY
    policy, launch = load(rundir)
    EMPTY = os.path.join(rundir, "empty")
    open(EMPTY, "w").close()
    os.chmod(EMPTY, 0o444)
    home, ctx = launch["home"], policy["context"]
    view = next((i for i in eff(policy, "view")), None)
    # §10 (v2.20.0): no run nests, so every run gets --disable-userns (decision 13)
    args = [["--unshare-all"], ["--unshare-user"], ["--disable-userns"], ["--die-with-parent"], ["--hostname", "pot"]]
    mounts = []          # (dest, priority, args): sorted by depth, then priority (write 0, read 1, hidden 2)

    def mount(dest, prio, a):
        mounts.append((dest, prio, a))

    hidden = [p for i in eff(policy, "hidden") for p in i.get("paths", [])]

    def in_hidden(p):
        # K4: a hidden folder (pot's state among them) is hidden as one unit: nothing is bound or masked inside it
        return any(p.startswith(h.rstrip("/") + "/") for h in hidden if os.path.isdir(h) and not os.path.islink(h))
    run_mnt = policy["mounts"]["run"]
    net = [i for i in eff(policy, "network") if i["class"] == "reach"]
    bound_dirs = []
    shown = []           # inspect's view: the folders it shows of the home and of /tmp and /run (read items too)

    if view:
        args += [["--ro-bind", "/", "/"], ["--proc", "/proc"], ["--dev", "/dev"], ["--tmpfs", "/tmp"], ["--tmpfs", "/run"]]
        if os.path.exists("/run/current-system"):
            args.append(["--ro-bind", "/run/current-system", "/run/current-system"])
        xdg = launch.get("xdgRuntime")
        if xdg and not xdg.startswith("/run/"):
            args.append(["--tmpfs", xdg])
        args.append(["--tmpfs", home])
        readable = []
        for h in view["home"]:
            p = os.path.join(home, h[2:]) if h.startswith("~/") else h
            if os.path.exists(p):
                mount(p, 1, ["--ro-bind", p, p])
                readable.append(p)
        if view.get("homeManager", True):
            for link, target in hm_links(home):
                if any(link == h or link.startswith(h + "/") for h in hidden):
                    continue
                if link.startswith(home + "/.config/pot/") and launch.get("potBin"):
                    continue      # the run's own launcher pointer, below (v2.18.0)
                if not any(link == r or link.startswith(r + "/") for r in readable):
                    mount(link, 1, ["--symlink", target, link])
        for w in policy["workspace"] if policy["access"] != "none" else []:
            # the workspace, read-only, wherever it is (in ~ outside inspect.home, or in /tmp)
            if not any(w["path"].startswith(r + "/") or w["path"] == r for r in readable):
                mount(w["path"], 1, ["--ro-bind", w["path"], w["path"]])
                readable.append(w["path"])
        t = time.time()
        secrets, socks = secret_walk(cfg, readable)
        secrets = [s for s in secrets if not in_hidden(s)]
        for s in secrets:
            mount(s, 2, ["--ro-bind", EMPTY, s])
        others = [d for d in ("/etc", "/var", "/srv", "/opt", "/root", "/mnt", "/media") if os.path.isdir(d)]
        if os.path.isdir("/home"):
            others += [os.path.join("/home", h) for h in os.listdir("/home") if os.path.join("/home", h) != home]
        socks += [s for s in sockets_in(cfg, others) if not s.startswith(home + "/")]
        socks = [s for s in socks if not in_hidden(s)]
        for s in socks:
            mount(s, 2, ["--ro-bind", EMPTY, s])
        launch["walk"] = {"secrets": len(secrets), "sockets": len(socks), "seconds": round(time.time() - t, 2)}
        for h in hidden:
            gone = any(h == d or h.startswith(d + "/") for d in ("/tmp", "/run", launch.get("xdgRuntime") or "/run"))
            if gone and not any(h.startswith(r + "/") for r in readable):
                continue
            if os.path.lexists(h) and (not h.startswith(home + "/") or any(h.startswith(r + "/") or h == r for r in readable)):
                for a in masked(h):
                    mount(h, 2, a)
        for i in eff(policy, "read"):
            p = i["path"]
            if os.path.exists(p):
                mount(p, 1, ["--ro-bind", p, p])
                shown.append(p)
        shown += readable
    else:
        closure = launch.get("closure") or []
        if binding(policy, "nix"):
            # the nix capability: the whole store, read-only (new build outputs appear at once; §8)
            closure = []
            args.append(["--ro-bind", "/nix/store", "/nix/store"])
        with open(cfg["baseClosure"]) as f:
            closure = sorted(set(closure) | {l.strip() for l in f if l.strip()})
        if net:
            with open(cfg["netClosure"]) as f:
                closure = sorted(set(closure) | {l.strip() for l in f if l.strip()})
        launch["closureCount"] = "the whole store (nix)" if binding(policy, "nix") else len(closure)
        with open(os.path.join(rundir, "closure.args"), "wb") as f:
            for p in closure:
                if not binding(policy, "nix"):
                    f.write(b"--ro-bind\0" + p.encode() + b"\0" + p.encode() + b"\0")
        args += [["--proc", "/proc"], ["--dev", "/dev"], ["--tmpfs", "/tmp"], ["--tmpfs", "/run"],
                 ["--ro-bind", os.path.join(rundir, "passwd"), "/etc/passwd"],
                 ["--ro-bind", os.path.join(rundir, "group"), "/etc/group"],
                 ["--ro-bind", os.path.join(rundir, "hosts"), "/etc/hosts"],
                 ["--ro-bind", cfg["sh"], "/bin/sh"], ["--ro-bind", cfg["env"], "/usr/bin/env"],
                 ["--tmpfs", home]]
        if not any(i["value"] == "/etc/ssl/certs/ca-certificates.crt" for i in eff(policy, "file")):
            args.append(["--ro-bind", cfg["cacert"], "/etc/ssl/certs/ca-certificates.crt"])
        if os.path.exists("/run/current-system"):
            args.append(["--ro-bind", "/run/current-system", "/run/current-system"])
        for i in eff(policy, "read"):
            if os.path.exists(i["path"]):
                mount(i["path"], 1, ["--ro-bind", i["path"], i["path"]])
                bound_dirs.append(i["path"])
        for i in eff(policy, "write"):
            if os.path.exists(i["path"]):
                mount(i["path"], 0, ["--bind", i["path"], i["path"]])
                bound_dirs.append(i["path"])
        for h in hidden:
            if os.path.lexists(h) and any(h.startswith(b + "/") for b in bound_dirs):
                for a in masked(h):
                    mount(h, 2, a)

    # sockets (M5): every socket under a granted directory is masked unless a socket request names it
    named_socks = {i["path"] for i in eff(policy, "socket")}
    for i in eff(policy, "socket"):
        if os.path.exists(i["path"]):
            mount(i["path"], 0, ["--bind", i["path"], i["path"]])
    for s in sockets_in(cfg, bound_dirs):
        if s not in named_socks and not in_hidden(s):
            mount(s, 2, ["--ro-bind", EMPTY, s])

    # 0.2.0: access none, no workspace: masked where a bound folder, or inspect's view, would show it (a view hides
    # what is under the home, /tmp and /run unless it shows that folder)
    xdg = launch.get("xdgRuntime") or "/run"
    for p in unseen(policy):
        if not os.path.lexists(p) or in_hidden(p):
            continue
        if view:
            gone = any(p == d or p.startswith(d + "/") for d in (home, "/tmp", "/run", xdg))
            visible = not gone or any(p == r or p.startswith(r + "/") for r in shown)
        else:
            visible = any(p == b or p.startswith(b + "/") for b in bound_dirs)
        if visible:
            for a in masked(p):
                mount(p, 2, a)

    # the workspace
    pinsets = []
    clones = []
    for w in policy["workspace"] if policy["access"] != "none" else []:
        top, common = w["path"], w["common"]
        if w.get("clone"):
            # clone mode (§9): the clone, bound at the original path (same-path-clone); its git directory, config
            # and hooks pinned as in place, so the run can't change what a later host git would run
            src = w["clone"]

            def at(p, src=src, top=top):
                return top + p[len(src):] if p == src or p.startswith(src + "/") else p
            pins = Pins(src, os.path.join(src, ".git"), w["protected"], cfg)
            pins.compute(os.path.join(src, ".git", "hooks"))
            # v2.19.1: a proposal path (agent configuration, writable in the clone) that is a link, or under one,
            # stops the run as in place: what it changes through the link would go unflagged
            pp = Pins(src, os.path.join(src, ".git"), w.get("proposal") or [], cfg)
            pp.scan()
            for e in pp.named:
                pp.nolink(e, src)
            clones.append((w, pins))
            mount(top, 0, ["--bind", src, top])
            for d in pins.dirs:
                mount(at(d), 0, ["--bind", d, at(d)])
            for p in pins.ro:
                mount(at(p), 1, ["--ro-bind", p, at(p)])
            continue
        if view or policy["access"] != "write":
            if not view:
                mount(top, 1, ["--ro-bind", top, top])
                if not common.startswith(top + "/"):
                    mount(common, 1, ["--ro-bind", common, common])
            continue
        pins = workspace_pins(cfg, launch, w)
        pinsets.append(pins)
        mount(top, 0, ["--bind", top, top])
        if not common.startswith(top + "/"):
            mount(common, 0, ["--bind", common, common])
        for d in pins.dirs:
            mount(d, 0, ["--bind", d, d])
        for p in pins.ro:
            mount(p, 1, ["--ro-bind", p, p])
        for s in sockets_in(cfg, [top]):
            mount(s, 2, ["--ro-bind", EMPTY, s])
    # v2.19.1: sealed protected folders (policy workspace[].sealed: the root's sealedProtect), in every mode: in place,
    # read access, inspect's view, a dispatch clone (from the clone, at the original path) and a nested child (from
    # its parent's view, which is itself sealed); each workspace top on its own, scions included
    notes = []
    sealed_runs = []
    for w in policy["workspace"] if policy["access"] != "none" else []:
        src = w.get("clone") or w["path"]
        for d in sealed_dirs(cfg, src, w.get("sealed") or []):
            dest = w["path"] + d[len(src):]
            # a hidden seal, or one under a hidden folder, stays hidden (K4: nothing is bound inside a hidden folder)
            if dest in hidden or in_hidden(dest):
                continue
            n = len(os.listdir(d))
            if n > SEAL_MAX:
                # too many entries to bind one by one: the folder stays plainly read-only, as before v2.19.1
                notes.append(f"pot: {tilde(dest, home)} has {n} entries, more than a sealed folder takes ({SEAL_MAX}): "
                             "it is read-only in this run, so pi cannot take its settings lock there")
                continue
            mounts[:] = [m for m in mounts if not (m[0] == dest and m[2][:1] == ["--ro-bind"])]
            base = os.path.join(rundir, "sealed", str(len(sealed_runs)))
            names = seal(mount, d, dest, base)
            sealed_runs.append({"dest": dest, "base": base, "entries": names,
                                "rel": os.path.relpath(dest, w["path"])})
    launch["sealed"] = sealed_runs
    # v2.19.1: a hidden path under the workspace's real path (in place and with read access; inspect's view masks its
    # own; a clone holds only what git holds, so masking its copy protects nothing) is masked, and nothing is bound
    # inside a hidden folder there. One that git tracks gets a start note: the run sees it empty
    if not view and policy["access"] != "none":
        ws_hidden, more, tracked = P.workspace_hidden(cfg, policy, hidden, home)
        notes += more
        if tracked:
            launch["hiddenTracked"] = tracked
        hdirs = [h for h in ws_hidden if os.path.isdir(h) and not os.path.islink(h)]
        mounts[:] = [m for m in mounts if not any(m[0].startswith(h + "/") for h in hdirs)]
        for h in ws_hidden:
            for a in masked(h):
                mount(h, 2, a)
    launch["notes"] = notes
    # files, state, the run's own
    for s in policy["mounts"]["state"]:
        os.makedirs(s["dir"], exist_ok=True)
        dest = home + s["at"][1:]
        mount(dest, 0, ["--bind", s["dir"], dest])
    for i in eff(policy, "file"):
        dest = i["value"] if not i["value"].startswith("~") else home + i["value"][1:]
        if i.get("mode", "fixed") == "fixed":
            mount(dest, 1, ["--ro-bind", i["source"], dest])
        else:
            into_state(policy, launch, i)
    for n, i in enumerate(eff(policy, "dir")):
        # a fixed directory (skills, agents, …): links to targets the run sees at their own paths
        d = os.path.join(rundir, "fixed", str(n))
        os.makedirs(d, exist_ok=True)
        dest = home + i["value"][1:]
        for entry in i.get("links") or []:
            name, target = entry[0], entry[1]
            if entry[2:] == ["bind"]:
                # a real entry: a placeholder in the view, the host entry bound onto it (its host path may lie
                # under this very mount point, which bwrap could not create a mount point in)
                if os.path.isdir(target):
                    os.mkdir(os.path.join(d, name))
                else:
                    open(os.path.join(d, name), "w").close()
                mount(f"{dest}/{name}", 1, ["--ro-bind", target, f"{dest}/{name}"])
                continue
            os.symlink(target, os.path.join(d, name))
            if not target.startswith("/nix/store/"):
                mount(target, 1, ["--ro-bind", target, target])
        mount(dest, 1, ["--ro-bind", d, dest])
    # pot's own: shims, the not-found handler, the MCP configuration, the bindings' sockets
    write_own(cfg, rundir, policy, launch)
    for n in ("explain.txt", "why.json"):
        if not os.path.exists(os.path.join(rundir, n)):
            with open(os.path.join(rundir, n), "w") as f:
                f.write("{}" if n.endswith(".json") else "")
    for n in ("bin", "notfound", "bash_env", "mcp.json", "explain.txt", "why.json"):
        mount(f"{run_mnt}/{n}", 1, ["--ro-bind", os.path.join(rundir, n), f"{run_mnt}/{n}"])
    if secret_names(policy):
        # 0.2.0: via file bindings' values, written at run start (run), removed at its end
        mount(f"{run_mnt}/{SECRETS}", 1, ["--ro-bind", make_secrets(policy, rundir), f"{run_mnt}/{SECRETS}"])
    for b in {b["socket"]: b for b in policy.get("bindings") or [] if b.get("socket")}.values():
        if b.get("socket"):
            sock = os.path.basename(b["socket"])
            mount(b["socket"], 1, ["--bind", os.path.join(rundir, sock), b["socket"]])
    # v2.20.0: the run's broker for its siblings (siblings.py), when its table has a sibling row
    if has_siblings(policy, launch):
        mount(f"{run_mnt}/children.sock", 1, ["--bind", os.path.join(rundir, "children.sock"), f"{run_mnt}/children.sock"])
    # the launcher pointer (v2.18.0): /run/pot/launcher is this run's own pot, a read-only mount point the run can't
    # rename or replace, so a wrapper in the run reaches the children table and never another pot; ~/.config/pot/launcher
    # names it too, read-only (pot doctor's and a person's path)
    if launch.get("potBin"):
        ld = os.path.join(rundir, "potcfg")
        os.makedirs(ld, exist_ok=True)
        if not os.path.lexists(os.path.join(ld, "launcher")):
            os.symlink(f"{run_mnt}/launcher", os.path.join(ld, "launcher"))
        mount(f"{run_mnt}/launcher", 1, ["--ro-bind", os.path.join(launch["potBin"], "pot"), f"{run_mnt}/launcher"])
        mount(home + "/.config/pot", 1, ["--ro-bind", ld, home + "/.config/pot"])
    with open(os.path.join(rundir, "hidden.txt"), "w") as f:
        f.write("".join(i["value"] + "\n" for i in eff(policy, "hidden")))
    mount(home + "/.pot-hidden", 1, ["--ro-bind", os.path.join(rundir, "hidden.txt"), home + "/.pot-hidden"])
    if not view:
        mount(home + "/.gitconfig", 1, ["--ro-bind", os.path.join(rundir, "gitconfig"), home + "/.gitconfig"])
    for n in ("policy.json", "README.md", "denials"):
        mount(f"{run_mnt}/{n}", 1, ["--ro-bind", os.path.join(rundir, n), f"{run_mnt}/{n}"])
    if net:
        mount(f"{run_mnt}/proxy.sock", 1, ["--ro-bind", os.path.join(rundir, "proxy.sock"), f"{run_mnt}/proxy.sock"])

    mounts.sort(key=lambda m: (depth(m[0]), m[1]))
    for _, _, a in mounts:
        args.append(a)
    args += [["--chdir", start_dir(policy, launch)], ["--clearenv"]]

    # files the run sees
    with open(os.path.join(rundir, "passwd"), "w") as f:
        f.write(f"{launch['user']}:x:{launch['uid']}:{launch['gid']}::{home}:{cfg['shell']}\n")
    with open(os.path.join(rundir, "group"), "w") as f:
        f.write(f"{launch['group']}:x:{launch['gid']}:\n")
    with open(os.path.join(rundir, "hosts"), "w") as f:
        f.write("127.0.0.1 localhost pot\n::1 localhost pot\n")
    with open(os.path.join(rundir, "gitconfig"), "w") as f:
        f.write(gitconfig_text(launch, policy))
    with open(os.path.join(rundir, "README.md"), "w") as f:
        f.write(readme(policy, launch))
    open(os.path.join(rundir, "denials"), "a").close()
    with open(os.path.join(rundir, "bwrap.args"), "wb") as f:
        for a in args:
            for x in a:
                f.write(x.encode() + b"\0")
    # before the run: what the after event compares
    before = P.before_look(cfg, pinsets)
    for w, pins in clones:
        if not launch.get("inClone"):     # a sibling in its caller's clone: the caller's end stages it (v2.20.0)
            before.setdefault("clones", []).append({"top": w["path"], "clone": w["clone"], "gits": sorted(pins.dotgits)})
    with open(os.path.join(rundir, "before.json"), "w") as f:
        json.dump(before, f)
    with open(os.path.join(rundir, "launch.json"), "w") as f:
        json.dump(launch, f)
    if print_cmd:
        print_command(cfg, rundir, policy, launch, args)


def gitconfig_text(launch, policy=None):
    """The run's ~/.gitconfig: user.* from the host, no includes or helpers; and (v2.21.0, R0.5) pot's
    prepare-commit-msg hook, `pot trailer`, which writes the run's id (POT_RUN) into its commit messages. It signs
    nothing, but with git.sign (0.17.0): then commits are signed through the run's pot-sign shim, which asks the host's
    signing relay, the signing key named by its public key alone (key::); tags never."""
    g = launch.get("git") or {}
    gs = binding(policy or {}, "git.sign")
    out = "# generated by pot: user.* from the host, no includes or helpers; " + (
        "commits signed by the host's relay (git.sign)\n" if gs else "no signing\n") + "[user]\n"
    for k in ("name", "email"):
        if g.get(k):
            out += f"\t{k} = {json.dumps(g[k])}\n"
    if gs:
        out += f"\tsigningkey = {json.dumps('key::' + sign_public_key(gs[0]))}\n"
        out += "[gpg]\n\tformat = ssh\n[gpg \"ssh\"]\n" + f"\tprogram = {json.dumps(policy['mounts']['run'] + '/bin/pot-sign')}\n"
    out += f"[commit]\n\tgpgsign = {'true' if gs else 'false'}\n[tag]\n\tgpgsign = false\n[safe]\n\tdirectory = *\n"
    pb = launch.get("potBin")
    if pb and pb.startswith("/nix/store/") and os.access(os.path.join(pb, "pot"), os.X_OK):
        out += '[hook "pot-trailer"]\n\tevent = prepare-commit-msg\n' + f"\tcommand = {json.dumps(os.path.join(pb, 'pot') + ' trailer')}\n"
    return out


def sign_public_key(b):
    """git.sign's public key, `TYPE BASE64` (its comment dropped), read on the host: the binding's key.public (the key
    itself, or a file that holds it), else key.file's `.pub` beside it. Never the private key: pot reads no private
    key (ssh-keygen does, as it signs). A Stop when there is none."""
    key = b.get("key") or {}
    pub = key.get("public")
    where = None
    if not pub and key.get("file"):
        where = os.path.expanduser(key["file"]) + ".pub"
    elif pub and not pub.startswith(SG.SSH_KEY_TYPES):
        where = os.path.expanduser(pub)
    if where is not None:
        try:
            with open(where) as f:
                pub = f.read(16384)
        except (OSError, UnicodeDecodeError):
            raise Stop(f"git.sign: no public key at {where} (bindings.\"git.sign\": key.file's .pub, or key.public)") from None
    if not pub:
        raise Stop("git.sign: no public key: an agent-held key needs key.public (bindings.\"git.sign\")")
    parts = pub.strip().split()
    if len(parts) < 2 or not parts[0].startswith(SG.SSH_KEY_TYPES) or not re.fullmatch(r"[A-Za-z0-9+/=]+", parts[1]):
        raise Stop(f"git.sign: {where or 'key.public'} is not an ssh public key")
    return f"{parts[0]} {parts[1]}"


def sign_args(cfg, policy, launch, program=None, rundir=None):
    """The broker's git.sign arguments: its socket, host git, the signer (the host's gpg.ssh.program, else ssh-keygen
    beside host ssh or on PATH), the key (key.file; for an agent-held key its public key, written to RUNDIR, which no
    run sees), the run's id and identity, its log, and each repository a signed commit's objects must be in (a clone's
    own, else the workspace's common git directory). A Stop when something is missing."""
    bs = binding(policy, "git.sign")
    b = bs[0]
    key = b.get("key") or {}
    if any((o.get("key") or {}) != key for o in bs[1:]):
        raise Stop("git.sign: this run's kits match git.sign bindings with different keys, so its signer would be a guess")
    g = launch.get("git") or {}
    if not g.get("name") or not g.get("email"):
        raise Stop("git.sign needs the host's user.name and user.email: they are the run's committer")
    ssh = (launch.get("hostTools") or {}).get("ssh")
    beside = os.path.join(os.path.dirname(ssh), "ssh-keygen") if ssh else None
    keygen = program or (beside if beside and os.access(beside, os.X_OK) else shutil.which("ssh-keygen"))
    if not keygen:
        raise Stop("git.sign's signer needs ssh-keygen on the host's PATH (or the host's gpg.ssh.program)")
    if key.get("file"):
        kf, agent = os.path.expanduser(key["file"]), []
    else:
        pub = sign_public_key(b)
        fd = os.open(os.path.join(rundir, "sign-key.pub"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(pub + "\n")
        kf, agent = "sign-key.pub", ["--sign-agent"]
    out = ["--sign", "sign.sock", "--sign-git", cfg["git"], "--keygen", keygen, "--sign-key", kf, *agent,
           "--run", str(policy.get("run") or ""), "--committer-name", g["name"], "--committer-email", g["email"],
           "--signed", "signed.jsonl"]
    for w in policy.get("workspace") or []:
        out += ["--repo", os.path.join(w["clone"], ".git") if w.get("clone") else w["common"]]
    return out


def host_sign_program(cfg):
    """The host's gpg.ssh.program (its system and global config, as host git reads it outside a repository), or None:
    the signer git.sign's broker runs, as host git would for the host's own signed commits."""
    try:
        r = subprocess.run([cfg["git"], "config", "--get", "gpg.ssh.program"], cwd="/", capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    v = r.stdout.strip()
    return (shutil.which(os.path.expanduser(v)) or None) if r.returncode == 0 and v else None


def run_env(cfg, policy, launch):
    """The run's environment, whole: what pot sets, and of the caller's only TERM, COLORTERM and the
    granted variables."""
    home, ctx = launch["home"], policy["context"]
    paths = []
    tools = None
    for i in eff(policy, "package"):
        b = i["value"] + "/bin"
        if os.path.isdir(b) and b not in paths:
            paths.append(b)
        if i.get("tools"):
            tools = b
    if launch.get("potBin"):
        paths.append(launch["potBin"])
    run_mnt = policy["mounts"]["run"]
    if binding(policy, "nix") and (launch.get("hostTools") or {}).get("nix"):
        paths.append(os.path.dirname(launch["hostTools"]["nix"]))
    paths = [f"{run_mnt}/bin"] + paths + [f"{run_mnt}/notfound"]
    env = {"HOME": home, "USER": launch["user"], "LOGNAME": launch["user"], "SHELL": cfg["shell"],
           "PATH": ":".join(paths), "LANG": "C.UTF-8", "TERMINFO_DIRS": cfg["terminfo"],
           "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt", "NIX_SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt",
           "TZDIR": cfg["tzdir"], "POT": ctx, "POT_POLICY": f"{policy['mounts']['run']}/policy.json",
           "POT_RUN": str(policy.get("run") or ""),
           "PS1": f"(pot:{ctx}) \\w \\$ "}
    if tools:
        env["POT_TOOLS"] = tools
    if policy.get("mode") == "clone":
        env["POT_CLONE"] = "1"
    for v in ("TERM", "COLORTERM"):
        if v in os.environ:
            env[v] = os.environ[v]
    for i in eff(policy, "env.set"):
        n, _, v = i["value"].partition("=")
        env[n] = home + v[1:] if v == "~" or v.startswith("~/") else v
    env["BASH_ENV"] = f"{run_mnt}/bash_env"
    # and exported, a backstop for a bash that skips BASH_ENV
    env["BASH_FUNC_command_not_found_handle%%"] = "() " + not_found_body(ctx, launch)
    if binding(policy, "git.fetch"):
        env["GIT_SSH_COMMAND"] = f"{run_mnt}/bin/pot-ssh"
        env["GIT_SSH_VARIANT"] = "ssh"
    if binding(policy, "nix"):
        env["NIX_REMOTE"] = f"unix://{run_mnt}/nix.sock"
        env["NIX_CONFIG"] = "experimental-features = nix-command flakes"
    for i in eff(policy, "env"):
        if i["value"] in os.environ:
            env[i["value"]] = os.environ[i["value"]]
    if [i for i in eff(policy, "network") if i["class"] == "reach"]:
        for v in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            env[v] = "http://127.0.0.1:3128"
        env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1,::1"
    return env


def print_command(cfg, rundir, policy, launch, args):
    import shlex
    env = run_env(cfg, policy, launch)
    files = secret_names(policy)
    for b in binding(policy, "credential") + binding(policy, "mcp"):
        for n in b.get("env") or []:
            env[n] = f"{policy['mounts']['run']}/{SECRETS}/{n}" if n in files else "(the run holds it)"
    print("# the bubblewrap command for this run (pot explain --backend-command)")
    print(f"env -i {cfg['bwrap']} --args 3 \\")
    for a in args:
        print("  " + " ".join(shlex.quote(x) for x in a) + " \\")
    for k in sorted(env):
        shown = env[k] if not any(k == i["value"] and i.get("secret") for i in eff(policy, "env")) else "(the run holds it)"
        print(f"  --setenv {k} {shlex.quote(shown)} \\")
    print("  -- " + " ".join(shlex.quote(x) for x in launch["argv"]))
    if "closureCount" in launch:
        print(f"# --args 3: --ro-bind for each of {launch['closureCount']} store paths (the closure)"
              if isinstance(launch["closureCount"], int) else f"# the store: {launch['closureCount']}, read-only")
    print(f"# fd 4: the TIOCSTI seccomp filter ({cfg['bpf']})")


# ---------------------------------------------------------------- run

def wait_for(paths, procs, what):
    for _ in range(500):
        if all(os.path.exists(p) for p in paths) or any(p.poll() is not None for p in procs):
            break
        time.sleep(0.01)
    if not all(os.path.exists(p) for p in paths):
        raise Stop(f"{what} did not start")


def nix_relay_script(nix):
    """The nix relay's script: host NIX's daemon on stdio, the run an untrusted client. NIX is one word however it is
    spelled (msb network review 7: a nix under a folder with spaces); helpers.rs's nix_script writes the same."""
    # verified on Nix 2.34.6: both features, every time (first checks, item 10)
    return (f"#!/bin/sh\nexec {shlex.quote(nix)} daemon --stdio --force-untrusted --process-ops "
            "--extra-experimental-features 'daemon-trust-override mounted-ssh-store'\n")


def start_bindings(cfg, rundir, policy, launch):
    """The host side of the run's bindings: the broker (status.relay, git.fetch, git.sign) and the nix relay.
    Sockets are relative to the run directory (AF_UNIX allows 108 bytes; socat truncates silently)."""
    tools = launch.get("hostTools") or {}
    procs, socks = [], []
    log = open(os.path.join(rundir, "bindings.log"), "w")
    cmd = [cfg["python"], "-I", "-S", cfg["broker"], "--context", policy["context"],
           "--denials", os.path.join(rundir, "denials")]
    if binding(policy, "status.relay") and tools.get("workmux"):
        cmd += ["--status", "relay.sock", "--workmux", tools["workmux"]] + (["--pane", launch["pane"]] if launch.get("pane") else [])
        socks.append("relay.sock")
    elif binding(policy, "status.relay"):
        cmd += ["--status", "relay.sock", "--workmux", "/bin/false"]
        socks.append("relay.sock")
    gf = binding(policy, "git.fetch")
    if gf:
        if not tools.get("ssh"):
            raise Stop("git.fetch's broker needs ssh on the host's PATH")
        cmd += ["--git", "git.sock", "--ssh", tools["ssh"]]
        for b in gf:
            # one group per binding, its remotes and its own key file (msb network review 1, finding 1)
            cmd += ["--binding"] + [x for r in b.get("remotes") or [] for x in ("--remote", r)]
            kf = (b.get("key") or {}).get("file")
            if kf:
                cmd += ["--key-file", os.path.expanduser(kf)]
        socks.append("git.sock")
    if binding(policy, "git.sign"):
        # 0.17.0: the host's signing relay for the run's commits
        cmd += sign_args(cfg, policy, launch, host_sign_program(cfg), rundir)
        socks.append("sign.sock")
    if socks:
        procs.append(subprocess.Popen(cmd, cwd=rundir, stdout=subprocess.DEVNULL, stderr=log))
    if has_siblings(policy, launch):
        # v2.20.0: the siblings' broker (siblings.py), its socket in the run directory; the tree's slots outside every
        # run folder, in pot's state (the run directory's grandparent)
        state = os.path.dirname(os.path.dirname(os.path.realpath(rundir)))
        top = os.path.basename(os.path.realpath(launch.get("tree") or rundir))
        sp = subprocess.Popen([cfg["python"], "-I", "-S", os.path.join(os.path.dirname(cfg["broker"]), "siblings.py"),
                               "--socket", "children.sock", "--run", os.path.realpath(rundir),
                               "--tree", os.path.join(state, "trees", top), "--context", policy["context"],
                               "--entry", json.dumps(launch["hostPot"])],
                              cwd=rundir, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log)
        sp.pot_siblings = True
        procs.append(sp)
        socks.append("children.sock")
    if binding(policy, "nix"):
        nix = tools.get("nix")
        if not nix:
            raise Stop("the nix capability's relay needs nix on the host's PATH")
        relay = os.path.join(rundir, "nix-relay")
        with open(relay, "w") as f:
            f.write(nix_relay_script(nix))
        os.chmod(relay, 0o500)
        procs.append(subprocess.Popen([cfg["socat"], "-lf", "/dev/null", "UNIX-LISTEN:nix.sock,fork,unlink-early,mode=600",
                                       "EXEC:./nix-relay"], cwd=rundir, stdout=subprocess.DEVNULL, stderr=log))
        socks.append("nix.sock")
    wait_for([os.path.join(rundir, s) for s in socks], procs, "the run's bindings (" + ", ".join(socks) + ")")
    return procs


def run(cfg, rundir):
    """The run. HUP and TERM (a closed terminal pane; pot passing its own on) are held from the start, so a signal
    while the helpers start still lets them be stopped (fg.Relay: passed on once bwrap runs). A sibling's TERM is
    stop_signals' (its broker signals the whole session), and a sibling has no relay."""
    policy, launch = load(rundir)
    if launch.get("siblingOf"):
        stop_signals()
        return run_(cfg, rundir, policy, launch, None)
    with F.Relay() as relay:
        return run_(cfg, rundir, policy, launch, relay)


def run_(cfg, rundir, policy, launch, relay):
    net = [i for i in eff(policy, "network") if i["class"] == "reach"]
    proxy = None
    if net:
        allow = [i["value"] for i in net]
        log = open(os.path.join(rundir, "proxy.log"), "w")
        tmux = (launch.get("hostTools") or {}).get("tmux")
        live = ["--tmux", tmux, "--pane", launch["pane"]] if tmux and launch.get("pane") else []
        live += ["--fix", launch.get("netFix") or "the repo kit's requests.network"]
        if launch.get("siblingOf"):
            live += ["--sibling", "1"]      # no one-run line: pot --net is the host's
        proxy = subprocess.Popen([cfg["python"], "-I", "-S", cfg["proxy"], "proxy.sock",
                                  "--denials", os.path.join(rundir, "denials"), "--context", policy["context"]] + live + allow,
                                 cwd=rundir, stdout=log, stderr=subprocess.STDOUT)
        for _ in range(300):
            if os.path.exists(os.path.join(rundir, "proxy.sock")) or proxy.poll() is not None:
                break
            time.sleep(0.01)
        if not os.path.exists(os.path.join(rundir, "proxy.sock")):
            log.close()
            with open(os.path.join(rundir, "proxy.log")) as f:
                raise Stop("the network proxy did not start: " + f.read())
    helpers = start_bindings(cfg, rundir, policy, launch)
    env = run_env(cfg, policy, launch)
    env.update(deliver(policy, rundir, f"{policy['mounts']['run']}/{SECRETS}", credentials(policy)))
    env.update(launch.get("hookEnv") or {})
    with open(os.path.join(rundir, "bwrap.args"), "rb") as f:
        argbytes = f.read()
    for k, v in env.items():
        argbytes += b"--setenv\0" + k.encode() + b"\0" + v.encode() + b"\0"
    # the arguments and the environment through a pipe: /proc/1/cmdline in the run names no host
    # path, ps no passed value, and no value is written to disk
    import threading
    r, w = os.pipe()

    def feed():
        with os.fdopen(w, "wb") as f:
            f.write(argbytes)
    threading.Thread(target=feed, daemon=True).start()
    cl = os.path.join(rundir, "closure.args")
    closure = os.open(cl if os.path.exists(cl) else "/dev/null", os.O_RDONLY)
    bpf = os.open(cfg["bpf"], os.O_RDONLY)
    cmd = [cfg["bwrap"], "--args", str(closure), "--args", str(r), "--seccomp", str(bpf), "--",
           cfg["env"], "--default-signal=INT"]
    if net:
        cmd.append(cfg["netwrap"])
    cmd += launch["argv"]
    # pot and the backend ignore INT while the run goes; the command's is the default again (env
    # --default-signal), so ^C reaches the command alone, and the after event survives it. At a terminal, bwrap is
    # its own process group in the terminal's foreground (fg.py), named after the command (its argv[0]), so tmux
    # names the window after the command, not pot's python3 or bwrap
    # RELAY: HUP and TERM go to bwrap's group at a terminal, which holds the command, and to bwrap off one; either way
    # bwrap ends at once and --die-with-parent ends the sandbox, so the command has no grace. The backend stays to
    # stop the helpers and write the status
    fg = F.in_foreground()
    old = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        p = subprocess.Popen([window_name(launch)] + cmd[1:], executable=cfg["bwrap"], env={},
                             pass_fds=(closure, r, bpf), close_fds=True, process_group=F.popen_group(fg))
        os.close(r)
        if relay:
            relay.attach(p, fg)
        status = F.wait(p, fg)
    finally:
        signal.signal(signal.SIGINT, old)
        tools = launch.get("hostTools") or {}
        if binding(policy, "status.relay") and tools.get("workmux") and launch.get("pane"):
            # the agent is gone: clear its pane (workmux has no command that unregisters an agent)
            subprocess.run([tools["workmux"], "set-window-status", "clear"], env={**os.environ, "TMUX_PANE": launch["pane"]},
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        stop_helpers(([proxy] if proxy else []) + helpers)
        remove_secrets(rundir)
    if status < 0:
        status = 128 - status
    with open(os.path.join(rundir, "status"), "w") as f:
        f.write(str(status))
    return status


def window_name(launch):
    """bwrap's argv[0] for a run: the command's name (`claude`), which is what a terminal multiplexer shows for the
    run's window, as bwrap stays the group leader while the command runs as its child. bwrap reads its arguments
    from --args descriptors, never from argv[0]."""
    argv = launch.get("argv") or []
    return os.path.basename(argv[0]) if argv and argv[0] else "bwrap"


def stop_helpers(procs):
    """The run's host helpers, at its end: SIGTERM, then SIGKILL after 2 s; the siblings' broker gets 12 s, which it
    spends stopping each sibling (SIGTERM, up to 10 s, SIGKILL) before it exits."""
    for h in procs:
        h.terminate()
    for h in procs:
        try:
            h.wait(12 if getattr(h, "pot_siblings", False) else 2)
        except subprocess.TimeoutExpired:
            h.kill()


def has_siblings(policy, launch):
    """Whether this run starts a siblings' broker: a sibling row in its table, and the host pot to start them."""
    return bool(launch.get("hostPot")) and any(r.get("how") == "sibling" for r in (policy.get("children") or {}).values())


def stop_signals(forward=None):
    """A sibling's backend (v2.20.0): SIGTERM from its broker ends the run as its command's end would (the finally
    clauses stop the helpers), never as a bare exit that leaves them; FORWARD(sig) passes a signal on first (Seatbelt,
    whose command is its own process group)."""
    def on(sig, _):
        if forward:
            forward(sig)
    signal.signal(signal.SIGTERM, on)


# ---------------------------------------------------------------- after

def after(cfg, rundir):
    if os.environ.get("POT_TEST_FAULT") == "after-exit":     # the tests' fault point: a backend that prints no event
        sys.exit(3)
    policy, launch = load(rundir)
    try:
        with open(os.path.join(rundir, "before.json")) as f:
            before = json.load(f)
    except OSError:
        before = {"pins": [], "hostrun": {}, "refs": {}}
    ev = {"ev": "after", "by": "host", "commits": [], "unsigned": 0, "touches_host_run": [], "repo_kit_change": [],
          "root_repo_change": False, "new_git_metadata": [], "denials": [], "loopback": [], "agent_config": [], "signs": bool(launch.get("hostSigns"))}
    for b in before.get("clones") or []:
        try:
            if os.environ.get("POT_TEST_FAULT") == "after":      # the tests' fault point: an after step that fails
                raise RuntimeError("an injected fault (POT_TEST_FAULT=after)")
            clone_after(cfg, rundir, policy, launch, b, ev)
        except Exception as e:      # K1: never "no commits" for a look that failed; the run is in review, kept
            FETCH_FAILED.append(visible(f"the host's look failed ({type(e).__name__}: {e})")[:300])
            print(visible(f"pot: the host's look at the clone failed: {type(e).__name__}: {e}"), file=sys.stderr)
            ev["fetch_failed"] = "; ".join(FETCH_FAILED)
    # v2.19.1: what the run left in its sealed folders (their bases, in the run directory): listed, then discarded
    ev["sealed_left"] = []
    for sd in launch.get("sealed") or []:
        try:
            ev["sealed_left"] += [{"path": visible(p), "type": t, "size": z} for p, t, z in sealed_left(sd["base"], sd["entries"], sd["rel"])]
        except OSError:
            pass
    P.look_after(cfg, policy, before, ev, launch.get("hiddenTracked") or {}, launch.get("repoKitPaths") or {})
    proxy_refusals(os.path.join(rundir, "proxy.log"), ev)
    print(json.dumps(ev))


PROXY_LOG_READ = 8 << 20    # the bytes of proxy.log the after event reads (the proxy stops at 4 MiB): pot_backend's
PROXY_LIST_MAX = 256        # the destinations it lists, each of denials and loopback (proxy.py's DENIED_MAX)


def proxy_refusals(path, ev):
    """EV's denials and loopback from the proxy's log at PATH: each DENY host:port counted, each LOOPBACK host:port
    address (v2.19.0: a host that resolved to the host's loopback), sorted. Bounded (msb network review 1, finding
    4): the first PROXY_LOG_READ bytes are read and PROXY_LIST_MAX destinations of each kind listed; the rest are
    counted as denial (more), and a log the proxy stopped (LOGFULL), or one longer than what is read, adds the denial
    (log full). No log, nothing refused. pot_backend::helpers::proxy_refusals is the same."""
    try:
        with open(path, "rb") as f:
            data = f.read(PROXY_LOG_READ + 1)
    except OSError:
        return
    full = len(data) > PROXY_LOG_READ
    if full:
        data = data[:PROXY_LOG_READ].rpartition(b"\n")[0]
    counts, local, more = {}, {}, 0
    for l in data.decode("utf-8", "replace").split("\n"):
        parts = l.split()
        if parts and parts[0] == "DENY":
            k = " ".join(parts[1:])
            if k in counts or len(counts) < PROXY_LIST_MAX:
                counts[k] = counts.get(k, 0) + 1
            else:
                more += 1
        elif parts[:1] == ["LOOPBACK"] and len(parts) == 3:
            k = (parts[1], parts[2])
            if k in local or len(local) < PROXY_LIST_MAX:
                local[k] = local.get(k, 0) + 1
            else:
                more += 1
        elif parts == ["LOGFULL"]:
            full = True
    ev["denials"] = [{"host": visible(k), "count": n} for k, n in sorted(counts.items())]
    ev["denials"] += [{"host": "(more)", "count": more}] if more else []
    ev["denials"] += [{"host": "(log full)", "count": 1}] if full else []
    ev["loopback"] = [{"host": visible(h), "address": visible(a), "count": n} for (h, a), n in sorted(local.items())]


# ---------------------------------------------------------------- clone mode: staging and its after event

def sandboxed_git(cfg, rundir, clone, args, cwd="/clone", timeout=600):
    """git inside bubblewrap: the clone read-only at /clone, git's closure, no network, no home. What the
    clone's config, hooks or attributes make it run, runs there (P4)."""
    with open(cfg["gitClosure"]) as f:
        closure = [l.strip() for l in f if l.strip()]
    cmd = [cfg["bwrap"], "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent", "--new-session",
           "--clearenv", "--setenv", "HOME", "/tmp", "--setenv", "PATH", os.path.dirname(cfg["git"]),
           "--setenv", "GIT_CONFIG_NOSYSTEM", "1", "--setenv", "GIT_CONFIG_GLOBAL", "/dev/null"]
    for p in closure:
        cmd += ["--ro-bind", p, p]
    cmd += ["--ro-bind", clone, "/clone", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--chdir", cwd,
            cfg["git"], "-c", "safe.directory=*", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"] + args
    return cmd


def upload_pack(cfg, rundir, clone, gitdir, name):
    """The --upload-pack program a host fetch runs: upload-pack, sandboxed, for one git directory of the clone."""
    path = os.path.join(rundir, f"upload-pack-{name}")
    inner = "/clone" + gitdir[len(clone):]
    with open(path, "w") as f:
        f.write("#!/bin/sh\n# pot: fetch-back's upload-pack, in bubblewrap (the clone read-only, nothing else of the host)\nexec "
                + " ".join(shlex.quote(a) for a in sandboxed_git(cfg, rundir, clone, ["upload-pack", "--strict", inner])) + "\n")
    os.chmod(path, 0o700)
    return path


def host_git(cfg, gitdir, *args, timeout=None):
    """Host git on a repository pot created (staging): none of the user's config, no hooks."""
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    for k in [k for k in env if k.startswith("GIT_CONFIG_KEY_") or k.startswith("GIT_CONFIG_VALUE_") or k == "GIT_CONFIG_COUNT"]:
        del env[k]
    return git_run([cfg["git"], "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                    "--git-dir", gitdir] + list(args), env=env, timeout=timeout)


def host_git_z(cfg, gitdir, *args):
    """G2: host_git for -z and --null output: read as bytes, so a CR is never turned into a newline, and decoded with
    surrogateescape, so a byte that is not UTF-8 survives (visible() shows it as \\xNN)."""
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    for k in [k for k in env if k.startswith("GIT_CONFIG_KEY_") or k.startswith("GIT_CONFIG_VALUE_") or k == "GIT_CONFIG_COUNT"]:
        del env[k]
    return git_run([cfg["git"], "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                    "--git-dir", gitdir] + list(args), env=env).stdout


def object_format(cfg, gitdir, alternates):
    """A staging repository's object format: the source's (its objects folder ALTERNATES's repository), else the clone
    git directory GITDIR's; sha1 or sha256, from the config file (extensions.objectFormat), sha1 when it names none."""
    base = os.path.dirname(alternates) if alternates else gitdir
    if not base:
        return "sha1"
    r = subprocess.run([cfg["git"], "config", "--file", os.path.join(base, "config"), "extensions.objectFormat"],
                       capture_output=True, text=True, cwd="/", env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"})
    return "sha256" if r.stdout.strip().lower() == "sha256" else "sha1"


def quoted_line(lines, marks):
    """The line of git's output a staging failure quotes: the first starting with the first of MARKS any line starts
    with, else the first line, else None."""
    for m in marks:
        hit = next((l for l in lines if l.startswith(m)), None)
        if hit is not None:
            return hit
    return lines[0] if lines else None


def stage(cfg, rundir, clone, gitdir, name, alternates):
    """Fetch refs/heads/* of one git directory of the clone into <run dir>/staging/<name>.git (host-owned,
    bare), through the sandboxed upload-pack, with fsck. NAME is `top` or a scion's key (pins.scion_key). Returns the
    staging directory, or None."""
    P.mark_staging(rundir)      # before any staging repository is made or reused
    sd = os.path.join(rundir, "staging", f"{name}.git")
    if not os.path.isdir(sd):
        subprocess.run([cfg["git"], "init", "-q", "--bare", f"--object-format={object_format(cfg, gitdir, alternates)}", sd],
                       capture_output=True,
                       env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"})
        if alternates and os.path.isdir(alternates):
            with open(os.path.join(sd, "objects", "info", "alternates"), "w") as f:
                f.write(alternates + "\n")
    up = upload_pack(cfg, rundir, clone, gitdir, name)
    opts = ["-c", "transfer.fsckObjects=true", "-c", "fetch.fsckObjects=true", "-c", "protocol.allow=never",
            "-c", "protocol.file.allow=always"]
    url = "file://" + gitdir
    upq = f"--upload-pack={shlex.quote(up)}"     # git runs it through a shell (R9)

    def failed(what, r, marks=("error:",)):
        lines = [l for l in (r.stderr if r else "").strip().splitlines() if l.strip()] if r else []
        for l in lines[-6:]:     # F8: one line per line, never \x0a
            print(visible(f"pot: staging {P.scion_path(name) or name}: {l}"), file=sys.stderr)
        first = quoted_line(lines, marks)       # git's own error (F8)
        FETCH_FAILED.append((f"{P.scion_path(name)} " if P.scion_path(name) is not None else "") + what + ": "
                            + (visible(first)[:200] if first else ("timed out" if r is None else f"git exit {r.returncode}")))

    try:
        ls = host_git(cfg, sd, *opts, "ls-remote", upq, url, timeout=600)
    except subprocess.TimeoutExpired:
        failed("listing its refs", None)
        return None
    if ls.returncode != 0:
        failed("listing its refs", ls)
        return None
    refs, sha_of = [], {}
    for l in git_lines(ls.stdout):
        sha, _, ref = l.partition("\t")
        if ref == "HEAD" or ref.startswith("refs/heads/"):
            refs.append(ref)
            sha_of[ref] = sha
    # F3/R2: branch by branch, so one bad object does not hide the good branches
    good = 0
    for ref in refs:
        spec = "+HEAD:refs/pot/head" if ref == "HEAD" else f"+{ref}:{ref}"
        try:
            r = host_git(cfg, sd, *opts, "fetch", "-q", "--no-tags", upq, url, spec, timeout=600)
        except subprocess.TimeoutExpired:
            failed(ref, None)
            continue
        if r.returncode != 0:
            failed(ref, r)
            continue
        # git exits 0 when it rejects a ref (from a shallow clone: "shallow roots are not allowed to be updated"):
        # a ref is staged only when it holds the commit the clone listed, else it is a failure, said
        dest = "refs/pot/head" if ref == "HEAD" else ref
        if host_git(cfg, sd, "rev-parse", "--verify", "--quiet", dest).stdout.strip() != sha_of[ref]:
            failed(ref, r, marks=("fatal:", "warning: rejected")) if r.stderr.strip() else FETCH_FAILED.append(
                (f"{P.scion_path(name)} " if P.scion_path(name) is not None else "") + f"{ref}: not staged")
            continue
        good += 1
    return sd if good else None


FETCH_FAILED = []   # S2: each failed staging fetch, an attention item (the run stays in review)


def tree_size(p):
    n = 0
    for d, _, fs in os.walk(p):
        for f in fs:
            try:
                n += os.lstat(os.path.join(d, f)).st_blocks * 512
            except OSError:
                pass
    return n


def matches(path, pats):
    """Whether PATH (relative to a workspace's top) is at or under a protect pattern, compared folded (v2.19.2)."""
    parts = [fold(x) for x in path.split("/")]
    path = "/".join(parts)
    for p in pats:
        if p.startswith("**/"):
            if fold(p[3:]) in parts:
                return True
        else:
            q = "/".join(fold(x) for x in p.rstrip("/").split("/"))
            if path == q or path.startswith(q + "/"):
                return True
    return False


def link_targets(cfg, gd, rev, pats):
    """v2.19.1: in REV's tree, the links (mode 120000) at or under a path that PATS match, each resolved inside the
    tree: the paths they name. A target outside the tree (absolute, or above its top) is left out: no commit reaches
    it."""
    out = set()
    if not pats or not rev:
        return out
    f = host_git_z(cfg, gd, "ls-tree", "-r", "-z", rev).split("\0")
    for e in f:
        meta, _, path = e.partition("\t")
        parts = meta.split()
        if len(parts) < 3 or parts[0] != "120000" or not matches(path, pats):
            continue
        target = host_git(cfg, gd, "cat-file", "blob", parts[2]).stdout
        if not target or target.startswith("/"):
            continue
        t = os.path.normpath(os.path.join(os.path.dirname(path), target))
        if t == "." or t.startswith("../") or t == "..":
            continue
        out.add(t)
    return out


def clone_after(cfg, rundir, policy, launch, b, ev):
    """The after event for a clone (§9), from the staging repositories, never from the clone."""
    clone, top = b["clone"], b["top"]
    w = next(w for w in policy["workspace"] if w["path"] == top)
    cl = launch.get("clone") or {}
    base = cl.get("base")
    sd = stage(cfg, rundir, clone, os.path.join(clone, ".git"), "top", cl.get("objects"))
    ev["base"] = base[:12] if base else ""
    ev["refs"], ev["scions"], ev["gitlinks"], ev["root_attention"] = {}, {}, [], []
    if sd:
        heads = host_git(cfg, sd, "for-each-ref", "--format=%(refname:strip=2) %(objectname)", "refs/heads").stdout.split("\n")
        moved = {}
        for l in heads:
            if " " in l:
                n, o = l.split(" ", 1)
                if o != base:
                    moved[n] = o
        # a detached HEAD that moved (a commit on no branch) comes back as pot-<id>/detached
        hd = host_git(cfg, sd, "rev-parse", "--verify", "--quiet", "refs/pot/head").stdout.strip()
        tips = {o for l in heads if " " in l for o in [l.split(" ", 1)[1]]}
        if hd and hd != base and hd not in tips:
            moved["detached"] = hd
        ev["refs"] = {n: o[:12] for n, o in moved.items()}
        # R7: each moved ref's own commits since the base, for the exit line
        ev["refCommits"] = {n: int(host_git(cfg, sd, "rev-list", "--count", o, "--not", base).stdout.strip() or 0)
                            for n, o in moved.items()}
        if moved:
            # each commit and its header in one call (rev-list --format=raw: `commit ID`, the header's lines, a blank
            # line, the message indented four spaces), never one call per commit
            raw = host_git(cfg, sd, "rev-list", "--format=raw", *moved.values(), "--not", base).stdout
            commits, signed, in_head = [], set(), False
            for l in raw.split("\n"):
                if l.startswith("commit ") and not in_head:
                    commits.append(l[len("commit "):].strip())
                    in_head = True
                elif in_head and not l:
                    in_head = False
                elif in_head and l.startswith("gpgsig "):
                    signed.add(commits[-1])
            ev["commits"] += [c[:12] for c in commits]
            ev.setdefault("commit_ids", []).extend(commits)   # the full ids, for git.sign's credit (pot.host_signed)
            ev["unsigned"] += sum(1 for c in commits if c not in signed)
            changed = set()
            for o in moved.values():
                # R3: -z, so a path is never C-quoted (dossier-é/justfile stays itself); shown through visible()
                f = host_git_z(cfg, sd, "diff-tree", "-r", "-z", "--no-renames", "--raw", base, o).split("\0")
                for meta, path in zip(f[0::2], f[1::2]):
                    if not meta.startswith(":"):
                        continue
                    changed.add(path)
                    if "160000" in meta.split()[:2]:
                        ev["gitlinks"].append(visible(path))
            prot = w["protected"] + HOST_RUN_EXTRA
            ev["touches_host_run"] += sorted(visible(p) for p in changed if matches(p, prot))
            # v2.19.1: agent configuration the clone proposes (policy workspace[].proposal), from the staged commits,
            # and what a link under it names in the tree (at the base or a tip): a change under the link's target
            # loads as agent configuration too
            prop = w.get("proposal") or []
            targets = set()
            for rev in [base] + list(moved.values()):
                targets |= link_targets(cfg, sd, rev, prop)
            ev["agent_config"] += sorted(visible(p) for p in changed
                                         if matches(p, prop) or any(p == t or p.startswith(t + "/") for t in targets))
            flake = (launch.get("repoKitPaths") or {}).get(top, [])
            ev["repo_kit_change"] += [p for p in sorted(visible(c) for c in changed) if any(p == f or p.startswith(f + "/") for f in flake)]
            if launch.get("rootRepo"):
                ev["root_repo_change"] = True
                g = launch.get("grantsRel")
                att = {visible(p) for p in changed if g and p == g}
                # a changed file that sets programs.pot, at the run's tip or at the base (git grep reads objects)
                for o in moved.values():
                    for rev in (o, base):
                        out = host_git_z(cfg, sd, "grep", "-l", "--null", "-F", "programs.pot", rev, "--", *sorted(changed))
                        att |= {visible(e.split(":", 1)[1]) + " (programs.pot)" for e in out.split("\0") if ":" in e}
                ev["root_attention"] = sorted(att)
    # the scions: each submodule git directory the clone holds, staged the same way
    for m in cl.get("scions") or []:
        gd = os.path.join(clone, ".git", "modules", m["name"])
        if not os.path.isdir(gd):
            continue
        key = P.scion_key(m["path"])     # never `top`, never another scion's (a/b and a-b)
        ssd = stage(cfg, rundir, clone, gd, key, m.get("objects"))
        if not ssd:
            continue
        staged = dict(l.split(" ", 1) for l in git_lines(host_git(cfg, ssd, "for-each-ref", "--format=%(refname) %(objectname)",
                                                                  "refs/heads", "refs/pot/head").stdout) if " " in l)
        staged = {r: o for r, o in staged.items() if o != m["commit"]}     # what the run moved, as staged
        tips = list(staged.values())
        cs = [c[:12] for c in host_git(cfg, ssd, "rev-list", *tips, "--not", m["commit"]).stdout.split()] if tips else []
        if cs:
            # tips: each staged ref the run moved and its commit, which --fetch checks the staging still holds
            ev["scions"][m["path"]] = {"commits": cs, "tips": staged}
            # v2.19.1: the scion's changed paths, from its base commit to each tip, under the scion's path: its agent
            # configuration and its host-run files are the clone's as much as the top's
            changed = set()
            for t in tips:
                f = host_git_z(cfg, ssd, "diff-tree", "-r", "-z", "--no-renames", "--raw", m["commit"], t).split("\0")
                changed |= {path for meta, path in zip(f[0::2], f[1::2]) if meta.startswith(":")}
            prot = w["protected"] + HOST_RUN_EXTRA
            for rel in sorted(changed):
                shown = f"{m['path']}/{rel}"
                if matches(shown, w.get("proposal") or []):
                    ev["agent_config"].append(visible(shown))
                if matches(shown, prot) or matches(rel, HOST_RUN_EXTRA):
                    ev["touches_host_run"].append(visible(shown))
    # what stays in the clone: uncommitted changes (read by the sandboxed git) and new git metadata
    r = subprocess.run(sandboxed_git(cfg, rundir, clone, ["--no-optional-locks", "status", "--porcelain", "--ignore-submodules=dirty"]),
                       capture_output=True, text=True, timeout=600)
    ev["uncommitted"] = len([l for l in git_lines(r.stdout) if l.strip()]) if r.returncode == 0 else None
    gits = set(walk_named(clone, [])[0])        # folded, as the before step's (Pins.scan)
    ev["new_git_metadata"] += sorted(visible(top + g[len(clone):]).replace(top + "/", "") for g in gits - set(b.get("gits") or [])
                                     if g != os.path.join(clone, ".git"))
    ev["size"] = tree_size(clone) + tree_size(os.path.join(rundir, "staging"))
    if FETCH_FAILED:
        ev["fetch_failed"] = "; ".join(FETCH_FAILED)


def remove_sealed(rundir):
    """v2.19.1: the seals' bases (runs/<id>/sealed), what the run left there already listed by the after step: removed,
    never following a link, a folder the run made unwritable made writable first."""
    d = os.path.join(rundir, "sealed")
    if not os.path.isdir(d) or os.path.islink(d):
        return

    def fix(func, path, exc):
        try:
            os.chmod(os.path.dirname(path), 0o700)
            if os.path.isdir(path) and not os.path.islink(path):
                os.chmod(path, 0o700)
            func(path)
        except OSError:
            pass
    shutil.rmtree(d, onerror=fix)


def cleanup(rundir):
    # S1's placeholders: removed when they still hold what pot wrote (the run saw them read-only)
    try:
        with open(os.path.join(rundir, "placeholders.json")) as f:
            for path, body in json.load(f):
                try:
                    st = os.lstat(path)
                    if stat.S_ISREG(st.st_mode):
                        with open(path) as fh:
                            same = fh.read() == body
                        if same:
                            os.unlink(path)
                except OSError:
                    pass
    except (OSError, ValueError):
        pass
    try:
        with open(os.path.join(rundir, "launch.json")) as f:
            top = not json.load(f).get("siblingOf")
    except (OSError, ValueError):
        top = False
    if top:
        # v2.20.0: the tree's sibling slots, once its top run has ended (its broker stopped every sibling first)
        import shutil
        shutil.rmtree(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(rundir))), "trees",
                                   os.path.basename(os.path.realpath(rundir))), ignore_errors=True)
    for n in ("children.sock", "proxy.sock", "relay.sock", "git.sock", "sign.sock", "sign-key.pub", "nix.sock", "nix-relay", "bwrap.args", "bwrap.args.all",
              "closure.args", "passwd", "group", "hosts") + tuple(x for x in os.listdir(rundir) if x.startswith("upload-pack-")):
        try:
            os.unlink(os.path.join(rundir, n))
        except OSError:
            pass
    remove_sealed(rundir)
    remove_secrets(rundir)


def main(argv):
    if len(argv) < 4 or argv[0] != "--config":
        print("usage: backend --config CONFIG probe|prepare|run|after|cleanup RUNDIR [--print]", file=sys.stderr)
        return 2
    with open(argv[1]) as f:
        cfg = json.load(f)
    verb, rundir = argv[2], argv[3]
    try:
        if verb == "probe":
            probe(cfg)
        elif verb == "prepare":
            try:
                prepare(cfg, rundir, print_cmd="--print" in argv[4:])
            finally:
                if PLACED:
                    with open(os.path.join(rundir, "placeholders.json"), "w") as f:
                        json.dump(PLACED, f)
        elif verb == "run":
            return run(cfg, rundir)
        elif verb == "after":
            after(cfg, rundir)
        elif verb == "cleanup":
            cleanup(rundir)
        else:
            print(f"backend: unknown verb {verb}", file=sys.stderr)
            return 2
    except Stop as e:
        policy = {}
        try:
            policy, _ = load(rundir, check=False)
        except Exception:
            pass
        print(visible(f"pot ({policy.get('context', 'run')}): {e}"), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
