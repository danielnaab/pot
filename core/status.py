"""Terminal status: OSC 7501 program-status reports of a run's state, as the host saw it (Rex's Program Status
Protocol, https://www.superlogical.com/rex/docs/build/program-status).

pot writes one record, id `pot` and app `pot`, to the controlling terminal: `working` when the command starts,
`blocked` (kind `permission`) while a grant prompt waits, then `done`, `idle` (interrupted) or `error` when it ends,
or when a grant stops it. Each report replaces the last, so a pane holds one pot record whatever ran before. It is
written only between commands, never while one runs, so it never splits the command's own output, and only from the
terminal's foreground: a background job's write would stop it (SIGTTOU, under stty tostop).

Auto (the default) writes it in a Rex terminal (REX_BLOCK set) outside tmux, which drops an OSC it doesn't know.
POT_STATUS=on writes it in any terminal (one that doesn't know it ignores it), POT_STATUS=off never.
"""
import base64
import os
import re

STATES = ("idle", "working", "done", "blocked", "error", "clear")
KINDS = ("permission", "question", "auth")
TITLE_MAX = 192     # decoded bytes (the spec's limits)
MSG_MAX = 2048


def enabled(env=None):
    env = os.environ if env is None else env
    v = (env.get("POT_STATUS") or "auto").strip().lower()
    if v in ("on", "1", "yes"):
        return True
    if v in ("off", "0", "no"):
        return False
    return bool(env.get("REX_BLOCK")) and not env.get("TMUX")


def rex_block(env=None):
    """The id of the Rex pane pot was started from (REX_BLOCK), for runs/1's start event; None outside Rex, and under
    tmux, whose server keeps the REX_BLOCK of the pane that started it. Only what looks like an id (a reader may pass
    it to rex)."""
    env = os.environ if env is None else env
    v = env.get("REX_BLOCK") or ""
    return v if not env.get("TMUX") and re.fullmatch(r"block:[0-9A-Za-z_-]{1,64}", v) else None


def clean(text, limit):
    """One line, no control characters (the spec refuses a report with any), at most limit UTF-8 bytes (a byte of a
    name that is not UTF-8 shows as ?)."""
    s = "".join(" " if c in "\n\t\r" else c for c in str(text)
                if c in "\n\t\r" or not (ord(c) < 0x20 or 0x7f <= ord(c) <= 0x9f))
    b = s.encode("utf-8", "replace")[:limit]
    return b.decode("utf-8", "ignore")


def sequence(state, kind=None, title=None, msg=None):
    if state not in STATES:
        raise ValueError(f"not an OSC 7501 state: {state}")
    pairs = [f"state={state}", "id=pot", "app=pot"]
    if state == "blocked" and kind in KINDS:
        pairs.append(f"kind={kind}")
    if title:
        pairs.append("title=" + base64.b64encode(clean(title, TITLE_MAX).encode()).decode())
    if msg:
        pairs.append("msg=" + base64.b64encode(clean(msg, MSG_MAX).encode()).decode())
    return "\x1b]7501;" + ":".join(pairs) + "\x1b\\"


def ending(status):
    """The record for a command's exit status: done, idle when interrupted (^C), error otherwise."""
    if status == 0:
        return "done", None
    if status == 130:
        return "idle", None
    return "error", f"exit {status}"


def foreground(fd):
    """Whether this process's group is the foreground of the terminal open on fd."""
    try:
        return os.tcgetpgrp(fd) == os.getpgrp()
    except OSError:
        return False


def emit(state, kind=None, title=None, msg=None, env=None, fd=None, tty="/dev/tty"):
    """Write one report to fd, else to the controlling terminal; quietly nothing when status is off, there is no
    terminal (a detached run, a builder), or pot is not its foreground (a background job)."""
    if not enabled(env):
        return
    data = sequence(state, kind, title, msg).encode()
    if fd is not None:
        try:
            os.write(fd, data)
        except OSError:
            pass
        return
    try:
        t = os.open(tty, os.O_WRONLY | os.O_NOCTTY)
    except OSError:
        return
    try:
        if foreground(t):
            os.write(t, data)
    except OSError:
        pass
    finally:
        os.close(t)
