"""check/1's writer (contracts/check-1.md): one JSON line appended to the git note on a checked commit's tree, in
refs/notes/facts/check-1, as a signed notes commit pot builds itself (git notes cannot sign). Host-side git plumbing
only: no run touches the notes ref, and this module imports nothing of pot's."""
import datetime
import json
import os
import subprocess
import time

NOTES_REF = "refs/notes/facts/check-1"
# git notes prefixes refs/notes/ to a --ref outside it, so the scratch ref that lends git's fan-out lives there too
TMP_PREFIX = "refs/notes/pot-tmp/"
CONTRACT = "check/1"


class FactError(Exception):
    """Why a note was not written; its str is one line for a person."""


def utc(epoch_seconds):
    return datetime.datetime.fromtimestamp(int(epoch_seconds), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_line(version, export, kit, params_digest, host, run, exit_status, started_at, ended_at):
    """One check/1 line, compact, without its newline. started_at and ended_at are already UTC strings (utc())."""
    return json.dumps({
        "contract": CONTRACT, "producer": {"tool": "pot", "version": version}, "export": export, "kit": kit,
        "params_digest": params_digest, "host": host, "run": run, "outcome": "pass" if exit_status == 0 else "fail",
        "exit": exit_status, "started_at": started_at, "ended_at": ended_at,
    }, separators=(",", ":"), ensure_ascii=False)


def message(export, tree_short, commit_short, outcome, run, host):
    return f"{CONTRACT}: {export} on tree {tree_short} of {commit_short} ({outcome}), run {run} on {host}"


def _env():
    """The caller's environment without git's per-invocation variables (a GIT_DIR, GIT_NOTES_REF, an author or a
    namespace from a surrounding hook), so the repository's own config decides; the config files' choice
    (GIT_CONFIG_GLOBAL and the like) stays, as it does for the host's own commits."""
    keep = ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_",
            "GIT_CONFIG_VALUE_")
    who = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")    # as the host commits
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k.startswith(keep) or k in who}
    # replace refs never decide which tree a note annotates (refs/replace/* would swap the base's commit or tree)
    env.update({"GIT_EDITOR": "false", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "GIT_NO_REPLACE_OBJECTS": "1"})
    return env


TIMEOUT = 120      # seconds for one git call: a signing key that waits for a passphrase never holds the run's end


def _git(gitbin, repo, *args, input=None, nolog=False):
    """One git call, with no stdin of pot's (a pinentry or passphrase prompt gets none) and a timeout; a call that
    cannot run or does not end is a FactError."""
    pre = [gitbin, "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]
    if nolog:
        pre += ["-c", "core.logAllRefUpdates=false"]
    try:
        return subprocess.run(pre + ["-C", repo] + list(args), input=input, capture_output=True, env=_env(),
                              timeout=TIMEOUT, **({} if input is not None else {"stdin": subprocess.DEVNULL}))
    except subprocess.TimeoutExpired:
        raise FactError(f"git {args[0]} did not end within {TIMEOUT} seconds") from None
    except OSError as e:
        raise FactError(f"git could not run: {e}") from None


def _first_error(r):
    for ln in r.stderr.decode("utf-8", "replace").splitlines():
        if ln.strip():
            return ln.strip()
    return f"git exited {r.returncode}"


def _ok(r):
    if r.returncode != 0:
        raise FactError(_first_error(r))
    return r.stdout.decode().strip()


def _signs(gitbin, repo):
    r = _git(gitbin, repo, "config", "--bool", "--get", "commit.gpgsign")
    if r.returncode == 1 and not r.stdout.strip():
        return False                                    # unset
    return _ok(r) == "true"


def _ref(gitbin, repo, ref):
    r = _git(gitbin, repo, "rev-parse", "--verify", "--quiet", ref)
    return r.stdout.decode().strip() if r.returncode == 0 else None


LAST_LOCK = [None]      # git's line when the last attempt found the ref locked (a writer, or a stale .lock)


def _attempt(gitbin, repo, tree, line, msg, tmp, sign):
    """One read-append-commit-update. Returns the new notes commit, or None when another writer moved the ref."""
    old = _ref(gitbin, repo, NOTES_REF)
    try:
        if old:
            _ok(_git(gitbin, repo, "update-ref", "--no-deref", tmp, old, nolog=True))
            r = _git(gitbin, repo, "notes", f"--ref={tmp}", "list", tree)
            if r.returncode not in (0, 1):              # 1: no note on the tree; anything else is no answer
                raise FactError(_first_error(r))
            blob = r.stdout.decode().strip() if r.returncode == 0 else ""
        else:
            _ok(_git(gitbin, repo, "update-ref", "-d", tmp, nolog=True))
            blob = ""
        prev = b""
        if blob:
            r = _git(gitbin, repo, "cat-file", "blob", blob)
            if r.returncode != 0:
                raise FactError(_first_error(r))
            prev = r.stdout
        data = prev + (b"\n" if prev and not prev.endswith(b"\n") else b"") + line.encode() + b"\n"
        new_blob = _ok(_git(gitbin, repo, "hash-object", "-w", "--stdin", input=data))
        # -C takes the blob as it is (no stripspace, no editor); git places it with its own fan-out
        _ok(_git(gitbin, repo, "notes", f"--ref={tmp}", "add", "-f", "-C", new_blob, tree, nolog=True))
        ntree = _ok(_git(gitbin, repo, "rev-parse", "--verify", f"{tmp}^{{tree}}"))
    finally:
        _git(gitbin, repo, "update-ref", "-d", tmp, nolog=True)
    args = ["commit-tree", ntree, "-S" if sign else "--no-gpg-sign", "-m", msg]
    if old:
        args += ["-p", old]
    commit = _ok(_git(gitbin, repo, *args))
    r = _git(gitbin, repo, "update-ref", "-m", msg.splitlines()[0], NOTES_REF, commit, old or "0" * len(commit))
    if r.returncode == 0:
        return commit
    # git words a lost race as a lock too ("cannot lock ref …: is at X but expected Y"): a ref that moved is a race
    moved = _ref(gitbin, repo, NOTES_REF) != old
    LAST_LOCK[0] = _first_error(r) if not moved and b"cannot lock ref" in r.stderr else None
    if moved or LAST_LOCK[0]:
        return None                                     # lost a race (or another writer holds the lock): again
    raise FactError(_first_error(r))


def write_check(gitbin, repo, commit, line, message, tmpname, attempts=10):
    """Append line (and a newline) to the note on commit^{tree} in NOTES_REF of the repository at repo; return the
    new notes commit. Raises FactError with a one-line reason."""
    if "\n" in line:
        raise FactError("a check/1 line holds no newline")
    tree = _ok(_git(gitbin, repo, "rev-parse", "--verify", f"{commit}^{{tree}}"))
    tmp = TMP_PREFIX + tmpname
    if _git(gitbin, repo, "check-ref-format", tmp).returncode != 0:
        raise FactError(f"not a usable scratch ref name: {tmp}")
    sign = _signs(gitbin, repo)
    LAST_LOCK[0] = None
    for i in range(attempts):
        new = _attempt(gitbin, repo, tree, line, message, tmp, sign)
        if new:
            return new
        time.sleep(min(0.05 * (2 ** i), 1.0))         # another writer, or its lock: give it a moment
    if LAST_LOCK[0]:
        raise FactError(LAST_LOCK[0])
    raise FactError(f"{NOTES_REF} kept moving: {attempts} attempts lost to other writers")
