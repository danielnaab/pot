"""pot for a host without Nix (pot phase 2, step 7; docs/reference/release.md): the release's bin/pot.

  bin/pot --root ROOT ARGS...

ROOT is an exported root (a root's passthru.export, built where Nix is, carried as a folder). The host gives its
programs by absolute path, never from PATH (QA B2): POT_ENGINE_PROGRAM (podman or docker; POT_ENGINE names the engine
when the file's name does not), POT_GIT_PROGRAM, and optionally POT_SSH_KEYGEN_PROGRAM. Under podman, POT_IMAGE_STORE
names the store the root's image was loaded into (by default podman's, ~/.local/share/containers/storage). The
python that runs this runs pot's proxy, broker and look on the host.

This resolves the export's manifest and the backend's config into pot's state (STATE/release/ID/: the export's paths
made absolute, the host's programs and the release's own named) and runs pot's core with them, as a root's bin/pot
does. Standard library only.
"""
import hashlib
import json
import os
import sys

LIB = os.path.dirname(os.path.abspath(__file__))
ENGINES = ("podman", "docker")


class ReleaseError(Exception):
    pass


def absolute_program(env, name, what, required=True):
    p = env.get(name)
    if not p:
        if required:
            raise ReleaseError(f"pot: {name} is unset: give {what}'s absolute path (pot never runs one it finds on PATH)")
        return None
    if not os.path.isabs(p):
        raise ReleaseError(f"pot: {name}={p}: give {what}'s absolute path (pot never runs one it finds on PATH)")
    if not os.path.isfile(p):
        raise ReleaseError(f"pot: {name}={p}: no such file")
    return p


def resolve(root_dir, env, lib=LIB, container=None, python=None):
    """The exported root at ROOT_DIR as this host runs it: (manifest, backend config, pot-container). ENV gives the
    host's programs."""
    root_dir = os.path.realpath(root_dir)
    container = container or os.path.realpath(os.path.join(lib, "..", "..", "bin", "pot-container"))
    try:
        with open(os.path.join(root_dir, "root.json")) as f:
            m = json.load(f)
    except (OSError, ValueError) as e:
        raise ReleaseError(f"pot: {root_dir} is not an exported root (root.json: {e})") from None
    ex = m.get("export")
    if not isinstance(ex, dict) or ex.get("version") != 1:
        raise ReleaseError(f"pot: {root_dir}/root.json is not an exported root's (export version 1): build one with the "
                           "root's passthru.export, where Nix is")

    def here(v):
        return os.path.join(root_dir, v[2:]) if isinstance(v, str) and v.startswith("./") else v

    ex = {k: here(v) for k, v in ex.items()}
    engine_prog = absolute_program(env, "POT_ENGINE_PROGRAM", "podman's or docker's")
    engine = env.get("POT_ENGINE") or os.path.basename(engine_prog)
    if engine not in ENGINES:
        raise ReleaseError(f"pot: POT_ENGINE_PROGRAM={engine_prog}: set POT_ENGINE to podman or docker")
    git = absolute_program(env, "POT_GIT_PROGRAM", "git's")
    keygen = absolute_program(env, "POT_SSH_KEYGEN_PROGRAM", "ssh-keygen's", required=False)
    if not os.path.isfile(container):
        raise ReleaseError(f"pot: {container} is missing: run the release's bin/pot")
    try:
        with open(ex["config"]) as f:
            cfg = json.load(f)
    except (OSError, ValueError, KeyError) as e:
        raise ReleaseError(f"pot: the exported root's backend config: {e}") from None
    for k in ("imagePaths", "hostStore"):
        cfg[k] = here(cfg.get(k))
    cfg.update({
        "engine": engine, engine: engine_prog,
        # on the host: the release's own core, run by this python; the shims run the image's (runPython)
        "python": python or os.path.realpath(sys.executable),
        "proxy": os.path.join(lib, "proxy.py"), "broker": os.path.join(lib, "broker.py"),
        "pins": os.path.join(lib, "pins.py"), "git": git,
    })
    if engine == "podman":
        data = env.get("XDG_DATA_HOME") or os.path.join(env.get("HOME") or os.path.expanduser("~"), ".local", "share")
        cfg["imageStore"] = env.get("POT_IMAGE_STORE") or os.path.join(data, "containers", "storage")
    m = dict(m, export=ex, git=git, sshKeygen=keygen, grantsFile=here(m.get("grantsFile")),
             # the closure image proves no closure-store: every start says so
             usualGuarantees=sorted(set(m.get("usualGuarantees") or []) | {"closure-store"}),
             defaultBackend="container")
    m["backends"] = {"container": {"kind": "container", "program": None, "engine": engine, "enginePath": engine_prog}}
    return m, cfg, container


def place(m, cfg, container, home):
    """Writes the resolved manifest, the backend's config and its program (a script running pot-container with that
    config) into pot's state, under a name its contents give; returns the manifest's path."""
    state = m["stateDir"]
    state = os.path.join(home, state[2:]) if state.startswith("~/") else state
    key = hashlib.sha256(json.dumps([m, cfg, container], sort_keys=True).encode()).hexdigest()[:16]
    d = os.path.join(state, "release", key)
    os.makedirs(d, mode=0o700, exist_ok=True)
    prog = os.path.join(d, "pot-backend-container")
    m = dict(m, backends={"container": dict(m["backends"]["container"], program=prog)})

    def q(s):
        return "'" + s.replace("'", "'\\''") + "'"

    files = {
        "container.json": (json.dumps(cfg, indent=1, sort_keys=True) + "\n", 0o444),
        "pot-backend-container": (f"#!/bin/sh\nexec {q(container)} --config {q(os.path.join(d, 'container.json'))} \"$@\"\n", 0o555),
        "root.json": (json.dumps(m, indent=1, sort_keys=True) + "\n", 0o444),
    }
    for name, (text, mode) in files.items():
        p = os.path.join(d, name)
        tmp = f"{p}.{os.getpid()}.tmp"
        with open(tmp, "w") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, p)
    return os.path.join(d, "root.json")


def main(argv):
    if len(argv) < 2 or argv[0] != "--root":
        sys.stderr.write("usage: bin/pot --root ROOT ARGS (ROOT: an exported root; docs/reference/release.md)\n")
        sys.exit(2)
    try:
        m, cfg, container = resolve(argv[1], os.environ)
        path = place(m, cfg, container, os.path.expanduser("~"))
    except ReleaseError as e:
        sys.stderr.write(f"{e}\n")
        sys.exit(1)
    import pot
    pot.entry([path] + argv[2:])
