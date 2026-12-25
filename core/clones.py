"""pot: clone mode on the host (design §9): making a run's clone, keeping it (keepDays, maxSize), and taking
its commits back (pot review RUN --fetch, --discard).

Host git here runs only in the person's own repository and in folders pot creates, never in a clone a run
has written (P4, §7.2): the run's commits reach staging through a sandboxed upload-pack (the backend's
after step), and --fetch copies them from staging. Every call is without the user's global and system
config, hooks or fsmonitor, so the host's filters (git-lfs's smudge) never run on a clone.
"""
import datetime
import os
import shutil
import subprocess

import runs as R


def clean_env():
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    for k in [k for k in env if k.startswith("GIT_CONFIG_KEY_") or k.startswith("GIT_CONFIG_VALUE_") or k == "GIT_CONFIG_COUNT"]:
        del env[k]
    return env


def git_lines(s):
    """K1: git's output as lines, split at newlines only (str.splitlines also splits at U+0085, U+2028 and the
    other line breaks a run-chosen name may hold)."""
    return [l for l in s.split("\n") if l]


def git(gitbin, cwd, *args, check=False):
    """K1: bytes, decoded with surrogateescape; K3: literal pathspecs."""
    r = subprocess.run([gitbin, "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "safe.directory=*",
                        "-C", cwd] + list(args), capture_output=True, env={**clean_env(), "GIT_LITERAL_PATHSPECS": "1"})
    r.stdout = r.stdout.decode("utf-8", "surrogateescape")
    r.stderr = r.stderr.decode("utf-8", "surrogateescape")
    if check:
        r.check_returncode()
    return r


class CloneError(Exception):
    pass


def base_of(gitbin, top, ref):
    """--from REF (default HEAD), resolved in the source: (commit, branch for the clone)."""
    r = git(gitbin, top, "rev-parse", "--verify", "--quiet", f"{ref or 'HEAD'}^{{commit}}")
    if r.returncode != 0:
        raise CloneError(f"--from {ref}: not a commit in {top}")
    commit = r.stdout.strip()
    branch = None
    if not ref or ref == "HEAD":
        b = git(gitbin, top, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
        branch = b or None
    elif git(gitbin, top, "show-ref", "--verify", "--quiet", f"refs/heads/{ref}").returncode == 0:
        branch = ref
    elif git(gitbin, top, "show-ref", "--verify", "--quiet", f"refs/remotes/{ref}").returncode == 0 and "/" in ref:
        branch = ref.split("/", 1)[1]
    return commit, branch


def dirty_count(gitbin, top):
    out = git(gitbin, top, "status", "--porcelain", "--ignore-submodules=dirty").stdout
    return len([l for l in out.splitlines() if l.strip()])


def safe_rel(p):
    """A .gitmodules path or name pot may use: relative, with no . or .. part (R9, G4)."""
    parts = p.split("/")
    return bool(p) and not p.startswith("/") and all(x not in ("", ".", "..") for x in parts)


def submodules_at(gitbin, top, commit):
    """The submodules .gitmodules names at COMMIT whose gitlink is a commit there: [{name, path, url, commit}]."""
    r = git(gitbin, top, "config", "--blob", f"{commit}:.gitmodules", "--get-regexp", r"^submodule\..*\.(path|url)$")
    subs = {}
    for line in git_lines(r.stdout):
        k, _, v = line.partition(" ")
        name, field = k[len("submodule."):].rsplit(".", 1)
        subs.setdefault(name, {"name": name})[field] = v
    out = []
    for s in subs.values():
        # R9, G4: the path is where pot clones to, the name where it clones from (.git/modules/NAME): neither may
        # leave the repository (git's own rule for names)
        if "path" not in s or not safe_rel(s["path"]) or not safe_rel(s["name"]):
            continue
        ls = git(gitbin, top, "ls-tree", commit, "--", s["path"]).stdout.split()
        if len(ls) >= 3 and ls[1] == "commit":
            out.append({**s, "commit": ls[2]})
    return sorted(out, key=lambda s: s["path"])


def gitlinks(gitbin, repo, commit):
    """Every gitlink in COMMIT's tree (mode 160000), by path, whether .gitmodules names it or not; None when git
    could not list the tree (no answer is never "no gitlinks")."""
    r = git(gitbin, repo, "--no-replace-objects", "ls-tree", "-r", "-z", "--full-tree", commit)
    if r.returncode != 0:
        return None
    return sorted(e.split("\t", 1)[1] for e in r.stdout.split("\0") if "\t" in e and e.startswith("160000 "))


def drop_heads(gitbin, repo, keep=None):
    """Delete every local branch of a fresh clone but KEEP, so only refs a run moves come back."""
    out = git(gitbin, repo, "for-each-ref", "--format=%(refname)", "refs/heads").stdout.split()
    for ref in out:
        if ref != f"refs/heads/{keep}":
            git(gitbin, repo, "update-ref", "-d", ref)


def tracked_hooks(gitbin, top, base, value):
    """H9 (v2.18.0): the source's core.hooksPath, when it is a relative path naming a tracked folder at BASE (such as
    .githooks, protected in every run); else None. Only the run itself runs those hooks: every host git call on a
    clone passes -c core.hooksPath=/dev/null."""
    v = (value or "").strip().rstrip("/")
    if not v or v.startswith(("/", "~")) or ".." in v.split("/") or "\n" in v:
        return None
    r = git(gitbin, top, "ls-tree", "--format=%(objecttype)", base, "--", v)
    return v if r.returncode == 0 and r.stdout.strip() == "tree" else None


def without_credentials(url):
    """A remote URL with nothing in it that can carry a credential. In a URL with a scheme (scheme://…): the user and
    password (userinfo, up to the last @ before the path), the query (from the first ?) and the fragment (from the
    first #) are dropped, so https://user:token@host/x.git?X-Amz-Signature=…#f is https://host/x.git; an ssh URL keeps
    a bare user (ssh://git@host/x, no password), an ssh user being no secret. Anything else (the scp form git@host:x,
    a local path) is kept as it is: it has no password, query or fragment. A clone carries origin URLs this way only:
    the source's resolved origin may hold a token, and a clone reaches places the source's config never does."""
    u = url.strip()
    if "://" not in u:
        return u
    scheme, _, rest = u.partition("://")
    auth, slash, path = rest.partition("/")
    if "@" in auth:
        # the userinfo first, up to the authority's last @: a password may hold ? or # as git takes it, unencoded
        user, _, auth = auth.rpartition("@")
        keep = scheme.lower() in ("ssh", "git+ssh", "ssh+git") and not any(c in user for c in ":?#")
        auth = (user + "@" if keep else "") + auth
    rest = auth + slash + path
    for c in "?#":
        rest = rest.split(c, 1)[0]
    return f"{scheme}://{rest}"


def make_clone(gitbin, top, common, origin, dest, base, branch, rid, user, hooks=None):
    """runs/<id>/clone: a full clone of TOP at BASE (no hard links), its submodules from the source's own
    module directories, carrying user.* and the origin URLs only (§9.1, §9.2), each without its credentials
    (without_credentials), as are the submodule.*.url that `git submodule init` writes."""
    r = git(gitbin, os.path.dirname(dest), "clone", "-q", "--no-hardlinks", "--no-checkout", top, dest)
    if r.returncode != 0:
        raise CloneError(f"git clone failed: {r.stderr.strip()}")
    name = branch or f"pot-{rid}"
    if origin:
        git(gitbin, dest, "remote", "set-url", "origin", without_credentials(origin), check=True)
    else:
        git(gitbin, dest, "remote", "remove", "origin")
    for k, v in (user or {}).items():
        git(gitbin, dest, "config", f"user.{k}", v)
    if hooks:
        # set before the checkout: from here on the clone names hooks, and every host git call below (checkout,
        # update-ref, submodule) must keep core.hooksPath=/dev/null for them never to run on the host (ruling 7)
        git(gitbin, dest, "config", "core.hooksPath", hooks)
    r = git(gitbin, dest, "checkout", "-q", "-B", name, base)
    if r.returncode != 0:
        raise CloneError(f"git checkout of {base[:12]} failed: {r.stderr.strip()}")
    drop_heads(gitbin, dest, keep=name)     # F1: the clone has the base's branch only
    scions, nested, missing = [], [], []
    links = gitlinks(gitbin, dest, base)
    if links is None:
        missing.append(".")     # the base's tree, unlisted
    clone_submodules(gitbin, dest, base, common, "", "", (), links or [], scions, nested, missing)
    if scions:
        # the submodules' git directories into .git/modules (a nested one's into its parent's modules/, at any
        # depth), linked by relative paths, so they resolve at the original path inside the run; a clone whose git
        # directories are not where its scions say is no clone pot stages from
        r = git(gitbin, dest, "submodule", "--quiet", "absorbgitdirs")
        if r.returncode != 0:
            raise CloneError(f"git submodule absorbgitdirs failed: {r.stderr.strip()}")
        # each recorded scion's git directory where the after step stages it from (.git/modules/NAME): git absorbs by
        # the name .gitmodules gives a path, and two sections may give one path two names
        gone = [m["path"] for m in scions if not os.path.isfile(os.path.join(dest, ".git", "modules", m["name"], "HEAD"))]
        if gone:
            raise CloneError(f"a submodule's git directory is not where its name puts it: {', '.join(gone)} "
                             "(two .gitmodules sections for one path?)")
    # check/1: every gitlink of the base's tree that has no checkout here at its commit, nested ones included: a
    # gate's result is no fact about a tree it did not see whole
    return {"base": base, "branch": name, "path": dest, "scions": scions, "nested": sorted(nested),
            "objects": os.path.join(common, "objects"), "missing": sorted(missing)}


def strip_submodule_urls(gitbin, repo):
    """`git submodule init` copies each URL of the tracked .gitmodules into REPO's .git/config: each without its
    credentials too (msb network review 1, finding 5); .gitmodules itself is the run's content and stays as it is."""
    r = git(gitbin, repo, "config", "--local", "-z", "--get-regexp", r"^submodule\..*\.url$")
    for kv in r.stdout.split("\0"):
        k, _, v = kv.partition("\n")
        if k and without_credentials(v) != v:
            git(gitbin, repo, "config", "--local", "--replace-all", k, without_credentials(v), check=True)


def clone_whole(gitbin, repo, wt, src, s):
    """A submodule's clone the single-commit fetch could not make: the module dir SRC cloned to WT (no hard links, no
    checkout), its origin and every ref deleted (refs/remotes, tags, branches), then origin the .gitmodules URL
    without credentials. Its objects stay: other branches' commits may be readable by id. False when git can't."""
    if git(gitbin, repo, "clone", "-q", "--no-hardlinks", "--no-checkout", src, wt).returncode != 0:
        return False
    git(gitbin, wt, "remote", "remove", "origin")
    for ref in git_lines(git(gitbin, wt, "for-each-ref", "--format=%(refname)").stdout):
        git(gitbin, wt, "update-ref", "--no-deref", "-d", ref)
    if s.get("url"):
        git(gitbin, wt, "remote", "add", "origin", without_credentials(s["url"]))
    return True


def clone_submodules(gitbin, repo, commit, gitdir, path, name, chain, links, scions, nested, missing):
    """REPO's submodules at COMMIT, each cloned from GITDIR/modules/NAME (the source's module directory: the common
    git dir's for the first level, its parent's for a nested one) and checked out at its gitlink, then their own, at
    any depth, by the same rules. PATH and NAME prefix what is recorded: a scion's path in the top, and its module
    directory below the source's (`a/modules/b`). LINKS are REPO's gitlinks at COMMIT: those with no checkout go to
    MISSING, and REPO's path to NESTED when it is a scion with one (runs/2: its own submodules were not cloned).
    CHAIN is REPO's own module directory and its parents'. A name is the run's content: one that is another scion's
    module directory, or one under or above it, other than its own parents', is left out (two scions never share a
    git directory, and absorbgitdirs never meets a full one); of two such, the first cloned (by path, depth first)
    is kept and the other is missing."""
    subs = submodules_at(gitbin, repo, commit)
    if subs:
        git(gitbin, repo, "submodule", "--quiet", "init")
        strip_submodule_urls(gitbin, repo)
    checked = set()
    for s in subs:
        src = os.path.join(gitdir, "modules", s["name"])
        if not os.path.isfile(os.path.join(src, "HEAD")):
            continue      # the source never checked it out (no module dir, or only another's parent folder): missing
        own = name + s["name"]
        if any(o["name"] == own or o["name"].startswith(own + "/") or (own.startswith(o["name"] + "/") and o["name"] not in chain)
               for o in scions):
            continue
        wt = os.path.join(repo, s["path"])
        if os.path.islink(wt) or (os.path.lexists(wt) and not (os.path.isdir(wt) and not os.listdir(wt))):
            continue      # the checkout's folder is taken (a link, a file, another section's checkout): missing
        # F1: a fresh repository that fetches the gitlink's commit alone (no refs, no tags, no other branch's objects),
        # checked out on a detached HEAD; its origin the .gitmodules URL without credentials, never the source's path
        # in the module dir's own object format (sha1 or sha256): a repository of another format can't fetch from it
        # (read from its config file, from the clone: git -C on a module dir needs its worktree)
        fmt = git(gitbin, repo, "config", "--file", os.path.join(src, "config"), "extensions.objectFormat").stdout.strip().lower() or "sha1"
        if fmt not in ("sha1", "sha256") or git(gitbin, repo, "init", "-q", f"--object-format={fmt}", "--", wt).returncode != 0:
            continue
        if s.get("url"):
            git(gitbin, wt, "remote", "add", "origin", without_credentials(s["url"]))
        # --update-shallow: from a shallow module dir the commit comes with its shallow roots, so git can read it
        fetched = git(gitbin, wt, "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
                      "--update-shallow", src, s["commit"]).returncode == 0
        if not fetched:
            # a module dir upload-pack can't send the commit from alone (a blobless one, --filter=blob:none, lacks older
            # commits' blobs): a clone of it, as v0.15.0 made, its refs and tags then deleted (its objects may stay)
            shutil.rmtree(wt)
            if not clone_whole(gitbin, repo, wt, src, s):
                continue
        ok = git(gitbin, wt, "checkout", "-q", "--detach", s["commit"]).returncode == 0
        full = path + s["path"]
        scions.append({"name": own, "path": full, "commit": s["commit"], "objects": os.path.join(src, "objects")})
        if not ok:
            continue
        checked.add(s["path"])
        inner = gitlinks(gitbin, wt, s["commit"])
        if inner is None:
            missing.append(full)
            nested.append(full)
            continue
        clone_submodules(gitbin, wt, s["commit"], src, full + "/", own + "/modules/", chain + (own,), inner, scions,
                         nested, missing)
    left = [p for p in links if p not in checked]
    missing += [path + p for p in left]
    if left and path:
        nested.append(path[:-1])


def parse_size(s):
    s = str(s).strip()
    mult = {"K": 1 << 10, "M": 1 << 20, "G": 1 << 30, "T": 1 << 40}
    if s and s[-1].upper() in mult:
        return int(float(s[:-1]) * mult[s[-1].upper()])
    return int(s)


def human(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}".replace(".0 ", " ")
        n /= 1024


def size_of(rundir, after):
    if after and isinstance(after.get("size"), int):
        return after["size"]
    n = 0
    for d in ("clone", "staging"):
        for root, _, fs in os.walk(os.path.join(rundir, d)):
            for f in fs:
                try:
                    n += os.lstat(os.path.join(root, f)).st_blocks * 512
                except OSError:
                    pass
    return n


def writable_tree(top):
    """Make every real folder below TOP writable (the run may have left read-only ones), never through a link: each
    folder is opened with O_NOFOLLOW | O_DIRECTORY and changed with fchmod, and links are never entered (F4/R1)."""
    stack = [top]
    while stack:
        d = stack.pop()
        try:
            fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            continue        # a link, or gone: never followed
        try:
            os.fchmod(fd, 0o700)
            with os.scandir(fd) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(os.path.join(d, e.name))
        except OSError:
            pass
        finally:
            os.close(fd)


def remove_clone(state, rundir):
    """clone/ and staging/ of one run (and staging.legacy/, an older pot's interrupted staging set aside), and msb/ (the msb backend's: its VM's state and what came back from it), only
    under pot's own runs folder; links inside are removed, never followed."""
    runs = os.path.join(os.path.realpath(state), "runs") + "/"
    rd = os.path.realpath(rundir)
    if not rd.startswith(runs) or os.path.dirname(rd) + "/" != runs:
        raise CloneError(f"refusing to remove {rundir}: not a run folder of pot's state")
    for d in ("clone", "staging", "staging.legacy", "staging.new", "msb"):
        p = os.path.join(rd, d)
        if os.path.islink(p):
            os.unlink(p)
            continue
        if os.path.lexists(p):
            shutil.rmtree(p, ignore_errors=True)       # rmtree unlinks links, never follows them
            if os.path.lexists(p):
                writable_tree(p)
                shutil.rmtree(p, ignore_errors=True)


def writable_at(dfd, name):
    """writable_tree by directory fds: every real folder below DFD/NAME made writable, links never entered."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        fd = os.open(name, flags, dir_fd=dfd)
    except OSError:
        return
    try:
        os.fchmod(fd, 0o700)
        with os.scandir(fd) as it:
            subs = [e.name for e in it if e.is_dir(follow_symlinks=False)]
        for e in subs:
            writable_at(fd, e)
    except OSError:
        pass
    finally:
        os.close(fd)


def remove_run_dir(state, rundir):
    """C1: a run folder with no log (the run was refused before its start), only under pot's own runs folder; links
    inside are removed, never followed."""
    runs = os.path.join(os.path.realpath(state), "runs") + "/"
    rd = os.path.realpath(rundir)
    if not rd.startswith(runs) or os.path.dirname(rd) + "/" != runs or os.path.islink(rundir):
        raise CloneError(f"refusing to remove {rundir}: not a run folder of pot's state")
    if os.path.lexists(os.path.join(rd, "log.jsonl")):
        raise CloneError(f"refusing to remove {rundir}: it has a log")
    shutil.rmtree(rd, ignore_errors=True)
    if os.path.lexists(rd):
        writable_tree(rd)
        shutil.rmtree(rd, ignore_errors=True)


def prune(state, clones_cfg, log, alive, now=None, cleanup=None):
    """keepDays and maxSize (Daniel's rule: pot never deletes unfetched commits on its own): only clones that
    are fetched, discarded or hold no commits are removed, and each only once CLEANUP(id, run dir), the run's backend's
    cleanup, says its state is gone (a run whose cleanup fails is kept whole, and counts as not removable). Returns the review runs to name when the clones
    still exceed maxSize: [(id, size)], oldest first, and the total."""
    now = now or datetime.datetime.now()
    keep = int(clones_cfg.get("keepDays", 14))
    cap = parse_size(clones_cfg.get("maxSize", "20G"))
    kept = []
    for rid, rd in R.run_dirs(state):
        if not os.path.isdir(os.path.join(rd, "clone")) and not os.path.isdir(os.path.join(rd, "staging")):
            continue
        ev = R.read_log(os.path.join(rd, "log.jsonl"))
        if not R.first(ev, "start"):
            continue    # R9: a clone being prepared (no start yet), never taken for an old one
        rec = R.record(rid, ev, alive)
        if rec["state"] == "running" or R.needs_after(ev, alive):
            continue
        end = R.when(rec["ended"] or rec["started"]) or now
        removable = rec["state"] != "review"
        size = size_of(rd, R.last(ev, "after"))
        if removable and now - end >= datetime.timedelta(days=keep):
            if cleanup and not cleanup(rid, rd):
                kept.append((end, rid, rd, size, False))
                continue
            remove_clone(state, rd)
            log(rd, {"ev": "discard", "by": "host", "why": "keepDays", "time": now.isoformat(timespec="seconds")})
            continue
        kept.append((end, rid, rd, size, removable))
    kept.sort()
    total = sum(k[3] for k in kept)
    for end, rid, rd, size, removable in list(kept):
        if total <= cap:
            break
        if removable and (not cleanup or cleanup(rid, rd)):
            remove_clone(state, rd)
            log(rd, {"ev": "discard", "by": "host", "why": "maxSize", "time": now.isoformat(timespec="seconds")})
            total -= size
            kept.remove((end, rid, rd, size, removable))
    over = [(rid, size) for _, rid, _, size, removable in kept if not removable] if total > cap else []
    return over, total, cap
