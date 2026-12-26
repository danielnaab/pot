"""pot: runs/2, a run's record, computed from its run log (runs/<id>/log.jsonl) alone.

The log is host-written; the record is never stored, so it always agrees with the events. States:
running, exited, stopped (exit 125), review (a clone's commits, neither fetched nor discarded) and pending
(reserved for phase 3, never written). Pure functions here; pot.py reads the files and the processes.
"""
import datetime
import json
import os
import re
import struct
import sys

import status as ST

RECORD_VERSION = 2
THREAD_MAX = 512     # UTF-8 bytes


def read_log(path):
    """The events of one log.jsonl; a torn last line (a crash while writing) is skipped."""
    out = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and isinstance(e.get("ev"), str):
                    out.append(e)
    except OSError:
        pass
    return out


def first(events, ev):
    return next((e for e in events if e.get("ev") == ev), None)


def last(events, ev):
    return next((e for e in reversed(events) if e.get("ev") == ev), None)


def thread_event(env=None):
    """The thread a run claims, as a runs/2 event by the run, or None: POT_THREAD (a task record's path, or free
    text; pot reads nothing from it), and an orchestrator's own id beside it (AXEL_THREAD). Whoever started pot set
    them, so they are data, never evidence."""
    env = os.environ if env is None else env
    thread = ST.clean(env.get("POT_THREAD") or "", THREAD_MAX).strip() or None
    axel = env.get("AXEL_THREAD") or ""
    external = {"axel": axel} if re.fullmatch(r"[0-9a-f]{64}", axel) else None
    if not thread and not external:
        return None
    return {"ev": "thread", "by": "run", "thread": thread, **({"external": external} if external else {})}


def claimed_thread(events):
    """A record's `thread`: the claim, marked as one (`by`), with both keys always there; None without one."""
    e = first(events, "thread")
    return {"by": "run", "name": e.get("thread"), "external": e.get("external") or {}} if e else None


def ended(events):
    return any(e.get("ev") in ("exit", "stop") for e in events)


def needs_after(events, alive):
    """A clone run whose pot died before its after event: the next reader completes the staging."""
    s = first(events, "start")
    if not s or s.get("mode") != "clone" or first(events, "after") or first(events, "stop") or first(events, "discard"):
        return False
    return not alive(s)


def plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def attention(after, fetched=False):
    """The ATTENTION items (design §9): the host's after findings. A commit count alone is not one; unsigned
    commits are, when the host signs, until they are fetched; so are bad signatures, and each unknown signer's
    key. Commits a fetch brought during the run (the after event's `fetched`) are in none of these."""
    out = []
    if not after:
        return out
    if after.get("fetch_failed"):
        out.append("fetch failed: " + after["fetch_failed"])
    if after.get("unsigned") and after.get("signs") and not fetched:
        out.append(f"{after['unsigned']} unsigned")
    if after.get("bad"):
        out.append(plural(after["bad"], "bad signature"))
    for u in after.get("unknown_signers") or []:
        # one item per key, never per commit: listing the key in the signers file clears it
        out.append(f"unknown signer {u.get('key')}")
    if after.get("root_attention"):
        out.append("root: " + ", ".join(after["root_attention"]))
    elif after.get("root_repo_change"):
        out.append("root changed")
    if after.get("touches_host_run"):
        out.append("host-run: " + ", ".join(after["touches_host_run"][:4]))
    if after.get("agent_config"):
        out.append("agent config: " + ", ".join(after["agent_config"][:4]))
    if after.get("hidden_blanked"):
        out.append("hidden committed empty: " + ", ".join(after["hidden_blanked"][:4]))
    if after.get("repo_kit_change"):
        out.append("repo kit: " + ", ".join(after["repo_kit_change"][:4]))
    if after.get("gitlinks"):
        out.append("gitlinks: " + ", ".join(after["gitlinks"][:4]))
    if after.get("new_git_metadata"):
        out.append(plural(len(after["new_git_metadata"]), "new git metadata path"))
    d = after.get("denials") or []
    if d:
        out.append(f"{sum(x.get('count', 1) for x in d)} denied: " + ", ".join(x["host"] for x in d[:3]))
    return out


LOST = "pot ended without an exit (killed or crashed)"


def note(rec):
    """pot runs' NOTE column."""
    c = rec.get("clone") or {}
    if rec.get("recovering"):
        return f"recovering · pot runs {rec['id']} again"
    if rec["state"] == "review" and not (c.get("commits", 0) + c.get("submoduleCommits", 0)):
        return f"fetch failed · pot review {rec['id']}"
    if rec["state"] == "review":
        n = c.get("commits", 0) + c.get("submoduleCommits", 0)
        return f"{plural(n, 'commit')} · pot review {rec['id']}"
    if rec["state"] == "stopped":
        if (rec.get("stop") or {}).get("grantedSince"):
            return "stopped · granted since: start it again"
        return (rec.get("stop") or {}).get("fix") or "stopped"
    if rec["state"] == "running":
        return "running"
    if c.get("discarded"):
        return "discarded" + (" (pot ended without an exit: killed or crashed)" if rec["lost"] else "")
    if rec["lost"]:
        return "lost: " + LOST
    if c.get("fetched"):
        return f"exit {rec['exit']} · fetched"
    return f"exit {rec['exit']}"


def workspace_name(rec):
    """One rule for a workspace's name: the one its start event records (the origin's last path part, else
    the checkout's folder: compose.repo_short_name); a log written without one shows its folder."""
    w = rec.get("workspace") or []
    return " ".join(x.get("name") or os.path.basename(x["path"]) for x in w) if w else "-"


SIGNED_LOG = "signed.jsonl"     # git.sign's broker's log of the commits it signed (0.17.0), in the run folder


def read_signed(rundir):
    """git.sign's log in RUNDIR, host-written, never through a link: the full ids, in order, each once. None when there
    is none (no git.sign binding); [] when it can't be read. A line that is not whole JSON (the broker still writing
    it) is left out."""
    try:
        fd = os.open(os.path.join(rundir, SIGNED_LOG), os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError:
        return []
    ids = []
    with os.fdopen(fd, "rb") as f:
        for line in f.read(64 << 20).splitlines():
            try:
                c = json.loads(line).get("commit")
            except (ValueError, AttributeError):
                continue
            if isinstance(c, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", c) and c not in ids:
                ids.append(c)
    return ids


def record(rid, events, alive, rundir=None):
    """The runs/2 record of run RID. alive(start event) says whether its process still runs. RUNDIR, its folder: the
    git.sign log, read live until the run has an after event."""
    s = first(events, "start") or {}
    ex = last(events, "exit")
    stop = last(events, "stop")
    af = last(events, "after")
    fetch = last(events, "fetch")
    disc = last(events, "discard")
    mode = s.get("mode") or "in-place"
    clone = None
    if mode == "clone" or s.get("clone"):
        c = s.get("clone") or {}
        commits = (af or {}).get("commits") or []
        clone = {"base": c.get("base") or (af or {}).get("base"), "branch": c.get("branch"),
                 "commits": len(commits), "submoduleCommits": sum(len(v.get("commits") or []) for v in ((af or {}).get("scions") or {}).values()),
                 "unsigned": (af or {}).get("unsigned", 0),
                 "refs": (af or {}).get("refs") or {}, "uncommitted": (af or {}).get("uncommitted"),
                 "nested": c.get("nested") or [],
                 "fetchFailed": (af or {}).get("fetch_failed") or None,      # N2: the after event's failure, as text
                 "size": (af or {}).get("size"), "fetched": (fetch or {}).get("refs"),
                 "discarded": (disc or {}).get("time"), "keptUntil": None,
                 # v2.19.1: the agent configuration its commits change (the host's look), which loads once merged
                 "agentConfig": (af or {}).get("agent_config") or []}
    if stop:
        state = "stopped"
    elif not ended(events) and s and alive(s):
        state = "running"
    elif clone and (clone["commits"] or clone["submoduleCommits"] or (af or {}).get("fetch_failed")) and not fetch and not disc:
        state = "review"
    else:
        state = "exited"
    lost = bool(s) and not stop and ex is None and state != "running"
    return {
        "version": RECORD_VERSION, "id": rid, "state": state, "context": s.get("context"), "mode": mode,
        "command": s.get("command"), "argv": s.get("argv") or [], "workspace": s.get("workspace") or [],
        "invoker": s.get("invoker"), "detached": bool(s.get("detached")), "pane": s.get("pane"),
        # runs/2 (0.10.0): the Rex pane it was started from, and the thread it claims (data, never evidence)
        "rexBlock": s.get("rexBlock"), "thread": claimed_thread(events),
        "via": s.get("via"),
        "parent": s.get("parent"), "started": s.get("time"), "ended": (ex or stop or {}).get("time"),
        "exit": (125 if stop else (ex or {}).get("status")), "lost": lost,
        "stop": {k: stop.get(k) for k in ("reason", "kits", "fix")} if stop else None,
        "clone": clone, "attention": attention(af, fetched=bool(fetch)), "children": [],
        # v2.20.0: a sibling whose request went away before it started (its exit event's killed)
        **({"killed": (ex or {})["killed"]} if (ex or {}).get("killed") == "caller" else {}),
        # v2.21.0 (R0.5): a pot host run's commits on HEAD, with their signatures (its after look)
        **({"commits": (af or {}).get("signatures") or []} if mode == "none" and af else {}),
        # 0.17.0: the commits the host's relay signed for it (git.sign): the after event's, else its live log; absent
        # without the binding
        **signed_of(af, rundir),
    }


def signed_of(af, rundir):
    """The record's `signed`: the after event's when there is one (absent there: no binding), else the run folder's
    live log (absent: no binding)."""
    if af is not None:
        return {"signed": list(af["signed"])} if isinstance(af.get("signed"), list) else {}
    got = read_signed(rundir) if rundir else None
    return {} if got is None else {"signed": got}


DUR = re.compile(r"([0-9]+)([mhd])")


def parse_time(t, now=None):
    """--since/--until: 2026-11-17, 2026-11-17T14:00, or 30m, 2h, 3d before now."""
    now = now or datetime.datetime.now()
    m = DUR.fullmatch(t)
    if m:
        n, u = int(m.group(1)), m.group(2)
        return now - datetime.timedelta(**{{"m": "minutes", "h": "hours", "d": "days"}[u]: n})
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.datetime.strptime(t, fmt)
        except ValueError:
            pass
    raise ValueError(f"{t}: a time is 2026-11-17, 2026-11-17T14:00, or 30m, 2h, 3d")


def when(t):
    try:
        return datetime.datetime.fromisoformat(t) if t else None
    except ValueError:
        return None


def process_alive(start):
    """Whether a start event's process still runs: the same pid, start time and boot."""
    pid = start.get("pid")
    if not isinstance(pid, int):
        return False
    if start.get("boot") and start["boot"] != boot_id():
        return False
    st = proc_start(pid)
    if st is None:
        return False
    return start.get("pidStart") in (None, st)


def boot_id():
    if sys.platform == "darwin":
        return darwin_sysctl("kern.bootsessionuuid")
    try:
        with open("/proc/sys/kernel/random/boot_id") as f:
            return f.read().strip()
    except OSError:
        return None


def darwin_sysctl(name):
    import ctypes
    try:
        libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        size = ctypes.c_size_t(0)
        if libc.sysctlbyname(name.encode(), None, ctypes.byref(size), None, 0) != 0:
            return None
        buf = ctypes.create_string_buffer(size.value)
        if libc.sysctlbyname(name.encode(), buf, ctypes.byref(size), None, 0) != 0:
            return None
        return buf.value.decode(errors="replace").strip() or None
    except OSError:
        return None


def darwin_start(pid):
    """macOS: a process's start time (struct kinfo_proc's p_starttime, from sysctl kern.proc.pid), in
    microseconds since the epoch; None when it is gone."""
    import ctypes
    try:
        libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        mib = (ctypes.c_int * 4)(1, 14, 1, pid)          # CTL_KERN, KERN_PROC, KERN_PROC_PID
        buf = ctypes.create_string_buffer(1024)
        size = ctypes.c_size_t(1024)
        if libc.sysctl(mib, 4, buf, ctypes.byref(size), None, 0) != 0 or size.value == 0:
            return None
        sec, usec = struct.unpack_from("<qi", buf.raw, 0)  # kp_proc.p_un.p_starttime: a struct timeval, first
        return sec * 1000000 + usec if sec else None
    except OSError:
        return None


def proc_start(pid):
    """Field 22 of /proc/PID/stat, the process's start time in clock ticks (macOS: kinfo_proc's start time);
    None when it is gone."""
    if sys.platform == "darwin":
        return darwin_start(pid)
    try:
        with open(f"/proc/{pid}/stat") as f:
            s = f.read()
    except OSError:
        return None
    try:
        return int(s[s.rindex(")") + 2:].split()[19])
    except (ValueError, IndexError):
        return None


def run_dirs(state):
    d = os.path.join(state, "runs")
    try:
        names = os.listdir(d)
    except OSError:
        return []
    return [(n, os.path.join(d, n)) for n in names if re.fullmatch(r"[0-9a-f]{4}", n)]
