"""A command in the terminal's foreground: pot host's CMD, and bubblewrap's run.

When pot is the terminal's foreground, the command is started as its own process group (`process_group=0`) and
given the terminal while it runs, so a terminal multiplexer names the window after it (tmux reads the foreground
group leader's name, which was pot's python3), ^C and ^Z reach it alone, and the terminal comes back to pot's
group when it ends. Off a terminal (a script, a sibling, --detach), the command runs in pot's group as before.
Seatbelt's run does the same with its own signal forwarding (seatbelt.wait_job).

While pot waits, Relay keeps HUP and TERM from ending pot before it logs the command's end: a closed terminal pane
hangs up the command (the terminal's foreground) and, through the shell, pot's own group, which the command is not
in. Each is passed on to the command once, and pot stays to log its exit and the after look."""
import os
import signal


def in_foreground():
    """Whether this process's group is the foreground of the terminal on stdin."""
    try:
        return os.isatty(0) and os.tcgetpgrp(0) == os.getpgrp()
    except OSError:
        return False


def popen_group(fg):
    """Popen's process_group for a command started under FG (in_foreground())."""
    return 0 if fg else None


def wait(proc, fg):
    """Wait for PROC, its exit code (negative: the signal that ended it). Under FG, PROC was started with
    popen_group(fg): the terminal is its while it runs and this group's again after; when it stops (^Z) this group
    stops too, so the shell sees the job stopped, and when the shell resumes it, PROC resumes."""
    if not fg:
        return proc.wait()
    ttou = signal.signal(signal.SIGTTOU, signal.SIG_IGN)   # tcsetpgrp from the background, at the end

    def hand(pgid):
        try:
            os.tcsetpgrp(0, pgid)
        except OSError:          # PROC already gone: its group with it
            pass

    def resume():
        try:
            os.killpg(proc.pid, signal.SIGCONT)
        except ProcessLookupError:
            pass
    try:
        hand(proc.pid)
        resume()                 # in case it read the terminal before it was in the foreground
        while True:
            _, st = os.waitpid(proc.pid, os.WUNTRACED)
            if not os.WIFSTOPPED(st):
                proc.returncode = os.waitstatus_to_exitcode(st)
                return proc.returncode
            hand(os.getpgrp())
            os.killpg(os.getpgrp(), signal.SIGSTOP)
            hand(proc.pid)
            resume()
    finally:
        hand(os.getpgrp())
        signal.signal(signal.SIGTTOU, ttou)


RELAYED = (signal.SIGHUP, signal.SIGTERM)


class Relay:
    """HUP and TERM, while pot waits for a command and logs its end: each is passed on to the command, at most once
    per signal (a hang-up reaches pot from the shell and from pot's parent pot or backend: the command gets it once
    from here), and pot keeps waiting instead of dying, so the run's exit and after events are written. A signal that
    arrives before the command started is passed on when it starts; one after it was reaped is only recorded (bar the
    few bytecodes between the reap and returncode being set). A repeat is not passed on again: a command that ignores
    the first keeps pot waiting, and only SIGKILL ends pot then (the run reads lost). The command can get a signal
    twice: at a terminal, a closed pane hangs it up directly and pot passes the shell's hang-up on; off one, it shares
    pot's group, which may be signalled whole. A command that handles the first and not the repeat may die of it
    (exit 129, not its own 0). Off a
    terminal the command is in pot's group, so only its own pid is signalled (signalling the group would reach pot
    again). The previous handlers come back at the end; pot then exits with the command's status, as for ^C."""

    def __init__(self, signals=RELAYED):
        self.signals = signals
        self.got = []          # the signals pot was sent, in order
        self.sent = set()
        self.proc = None
        self.group = False
        self.old = {}

    def __enter__(self):
        for s in self.signals:
            self.old[s] = signal.signal(s, self.on)
        return self

    def __exit__(self, *_):
        for s, h in self.old.items():
            signal.signal(s, h)
        return False

    def attach(self, proc, group):
        """The command, started: GROUP when it is its own process group (popen_group). Signals already received are
        passed on now."""
        self.proc, self.group = proc, group
        for s in list(self.got):
            self.forward(s)

    def on(self, sig, _frame):
        self.got.append(sig)
        self.forward(sig)

    def forward(self, sig):
        p = self.proc
        if p is None or p.returncode is not None or sig in self.sent:
            return             # not started yet (attach replays it), already reaped (its pid may be another's), or sent
        self.sent.add(sig)
        try:
            if self.group:
                os.killpg(p.pid, sig)
            else:
                os.kill(p.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass
