//! The run's holder: the PID namespace every msb process of the run's VM shares (confine.rs, [`Confine::holder_argv`]).
//!
//! `msb/holder` records it: PID 1's host pid, the sleep's, the inode of each namespace (the holder's user namespace,
//! the inner one, the PID namespace), the boot id and PID 1's start time ([`Since`]), so a later `after` or `cleanup`
//! joins or signals it only while it is the same holder, never a process that took a pid, or a namespace that took an
//! inode, again (msb network review 3, finding 2). A record is written whole ([`write_whole`]): one is there whole, or
//! not at all (finding 4).
//!
//! The helpers' holder ([`Helpers`], `msb/helpers-holder`, the same record) is a second one, around the host helpers
//! (msb network review 2): PID 1 and its sleep, in a user namespace of their own, with the host's network
//! ([`Confine::helpers_holder_argv`]); each helper joins it ([`Confine::in_helpers`]).
//!
//! Ending a holder is confirmed by its PID 1's exit, as its pidfd reports it ([`kill`]), and nothing else: Linux
//! reports that exit only once every other process of the namespace is gone. When a PID namespace's init exits,
//! `exit_notify` (`kernel/exit.c`) calls `forget_original_parent`, whose `find_child_reaper` calls
//! `zap_pid_ns_processes` (`kernel/pid_namespace.c`): it sends SIGKILL to every process in the namespace, reaps its own
//! children, then sleeps until `pid_allocated` falls to init's own, so until every other task of the namespace has
//! been released, zombies whose parent is outside the namespace (a process that joined it: bubblewrap's host
//! process is a helper's parent) included, once that parent reaps them. Only then does `exit_notify` set init's
//! `exit_state`, which `pidfd_poll` (`kernel/fork.c` in 6.6, `kernel/pid.c` later) reports as readable. Probed on 6.6:
//! a namespace process left a zombie by a stopped host parent kept PID 1's pidfd unreadable until that parent ran.
//! So a confirmed exit needs no look at any other process: no `/proc` scan, nothing of another user's read.
//!
//! [`Confine::holder_argv`]: crate::confine::Confine::holder_argv
//! [`Confine::helpers_holder_argv`]: crate::confine::Confine::helpers_holder_argv
//! [`Confine::in_helpers`]: crate::confine::Confine::in_helpers

use std::fs;
use std::os::fd::{AsRawFd as _, OwnedFd};
use std::os::unix::fs::MetadataExt as _;
use std::os::unix::process::CommandExt as _;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use pot_backend::files::{read_own, write_whole};

use crate::confine::Ns;

#[cfg(not(target_os = "linux"))]
use no_pidfd::{PidfdFlags, pidfd_open, pidfd_send_signal};
#[cfg(target_os = "linux")]
use rustix::process::{PidfdFlags, pidfd_open, pidfd_send_signal};

/// Off Linux there are no pidfds, nor the PID namespaces a holder is: rustix's calls, failing with `ENOSYS`, so this
/// module builds there and no holder operation signals anything. No holder starts there either: pot probes the backend
/// before every run, and off Linux its probe refuses (probe.rs).
#[cfg(not(target_os = "linux"))]
mod no_pidfd {
    use rustix::io::{Errno, Result};
    use rustix::process::{Pid, Signal};
    use std::os::fd::{AsFd, OwnedFd};

    pub struct PidfdFlags;

    impl PidfdFlags {
        pub fn empty() -> Self {
            PidfdFlags
        }
    }

    pub fn pidfd_open(_pid: Pid, _flags: PidfdFlags) -> Result<OwnedFd> {
        Err(Errno::NOSYS)
    }

    pub fn pidfd_send_signal<Fd: AsFd>(_fd: Fd, _sig: Signal) -> Result<()> {
        Err(Errno::NOSYS)
    }
}

/// A running holder, as `msb/holder` records it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Holder {
    /// PID 1 of the run's PID namespace (its host pid); the namespace ends with it.
    pub pid1: i32,
    /// The sleep, in the inner user namespace.
    pub sleep: i32,
    pub user: u64,
    pub user2: u64,
    pub pidns: u64,
    /// Which PID 1 it is, beyond its pid and its namespace's inode, both of which Linux reuses (msb network review 3,
    /// finding 2).
    pub since: Since,
}

/// What tells a holder's PID 1 from a process that took its pid and namespace inode again (msb network review 3,
/// finding 2): a reboot, or pids wrapping, can give a new namespace of the caller's the recorded pid and inode.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Since {
    /// The boot it ran in (`/proc/sys/kernel/random/boot_id`) and its PID 1's start time (`/proc/PID/stat`'s field
    /// 22, clock ticks since that boot): a pid and a start time name one process in a boot.
    Boot { boot: u128, start: u64 },
    /// A record of pot v0.12.0's, which has neither. Its mtime is no evidence: Linux moves `btime` when the wall clock
    /// is set, so a time against it can make a live holder look gone, or a later process look old enough (msb network
    /// review 4, finding 1). Its holder is told by the run's own marker instead, the VM's name (`msb/name`), which its
    /// PID 1's command line carries ([`LEGACY_ARGV`]); None until the record is read with it ([`Holder::of_vm`]), and
    /// then nothing tells it, so nothing joins, replaces or signals it.
    Legacy(Option<VmName>),
}

/// A VM's name ([`crate::lifecycle::is_vm_name`]'s: `pot-RUN-HEX`, at most 20 bytes), held in place so a [`Holder`]
/// stays `Copy`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct VmName {
    len: u8,
    bytes: [u8; 32],
}

impl VmName {
    /// NAME, when it is a VM's name pot-msb made.
    #[must_use]
    pub fn new(name: &str) -> Option<VmName> {
        let b = name.as_bytes();
        let len = u8::try_from(b.len()).ok().filter(|n| usize::from(*n) <= 32)?;
        crate::lifecycle::is_vm_name(name).then_some(())?;
        let mut bytes = [0; 32];
        bytes[..b.len()].copy_from_slice(b);
        Some(VmName { len, bytes })
    }

    fn as_bytes(&self) -> &[u8] {
        &self.bytes[..usize::from(self.len)]
    }
}

/// The start of a v0.12.0 holder's PID 1's command line after bubblewrap's path ([`Confine::holder_argv`]'s, then
/// and now: PID 1 is the outer bubblewrap's own fork, never an exec), the VM's name where `NAME` stands.
///
/// [`Confine::holder_argv`]: crate::confine::Confine::holder_argv
pub const LEGACY_ARGV: [&str; 19] = [
    "--unshare-user",
    "--unshare-pid",
    "--unshare-ipc",
    "--unshare-uts",
    "--unshare-net",
    "--unshare-cgroup-try",
    "--clearenv",
    "--setenv",
    "POT_MSB_VM",
    "NAME",
    "--ro-bind",
    "/nix/store",
    "/nix/store",
    "--proc",
    "/proc",
    "--tmpfs",
    "/tmp",
    "--new-session",
    "--",
];

/// Whether CMDLINE (`/proc/PID/cmdline`: NUL-terminated arguments) is a holder's PID 1 for the VM NAME: bubblewrap,
/// [`LEGACY_ARGV`] with NAME, and bubblewrap again (the inner one, the same program).
#[must_use]
pub fn is_holder_cmdline(cmdline: &[u8], name: &[u8]) -> bool {
    let Some(body) = cmdline.strip_suffix(&[0]) else {
        return false;
    };
    let args: Vec<&[u8]> = body.split(|b| *b == 0).collect();
    let n = LEGACY_ARGV.len();
    args.len() > n + 1
        && args[1..=n]
            .iter()
            .zip(LEGACY_ARGV)
            .all(|(a, want)| *a == if want == "NAME" { name } else { want.as_bytes() })
        && args[n + 1] == args[0]
}

impl Holder {
    /// `msb/holder`'s text: seven fields, the boot id and the start time last (a record of v0.12.0's, five, is
    /// written back as it was, so a record is still recognised byte for byte).
    pub fn line(&self) -> String {
        let head = format!(
            "{} {} {} {} {}",
            self.pid1, self.sleep, self.user, self.user2, self.pidns
        );
        match self.since {
            Since::Boot { boot, start } => format!("{head} {} {start}\n", uuid(boot)),
            Since::Legacy(_) => format!("{head}\n"),
        }
    }

    /// [`Holder::line`] read back, strictly: five numbers, the pids past 1, then a boot id and a start time; or, a
    /// record of v0.12.0's, the five numbers alone (no VM's name yet: [`Holder::of_vm`]).
    pub fn parse(s: &str) -> Option<Holder> {
        let fields: Vec<&str> = s.strip_suffix('\n')?.split(' ').collect();
        let (head, since) = match fields.as_slice() {
            [head @ .., boot, start] if head.len() == 5 => (
                head,
                Since::Boot {
                    boot: parse_uuid(boot)?,
                    start: num(start)?,
                },
            ),
            head if head.len() == 5 => (head, Since::Legacy(None)),
            _ => return None,
        };
        let [pid1, sleep, user, user2, pidns] = head else {
            return None;
        };
        let pid = |x: &str| num(x).and_then(|n| i32::try_from(n).ok()).filter(|p| *p > 1);
        Some(Holder {
            pid1: pid(pid1)?,
            sleep: pid(sleep)?,
            user: num(user)?,
            user2: num(user2)?,
            pidns: num(pidns)?,
            since,
        })
    }

    /// The holder, a v0.12.0 record's told by the run's VM NAME (`msb/name`; a record of this pot's is unchanged).
    #[must_use]
    pub fn of_vm(self, name: &str) -> Holder {
        match self.since {
            Since::Legacy(_) => Holder {
                since: Since::Legacy(VmName::new(name)),
                ..self
            },
            Since::Boot { .. } => self,
        }
    }
}

/// A decimal number, digits only.
fn num(x: &str) -> Option<u64> {
    (!x.is_empty() && x.bytes().all(|b| b.is_ascii_digit()))
        .then(|| x.parse::<u64>().ok())
        .flatten()
}

/// A boot id as the kernel writes it: 36 characters, lowercase hex in groups of 8, 4, 4, 4 and 12.
fn parse_uuid(s: &str) -> Option<u128> {
    let b = s.as_bytes();
    let shape = b.len() == 36
        && b.iter().enumerate().all(|(i, c)| match i {
            8 | 13 | 18 | 23 => *c == b'-',
            _ => c.is_ascii_digit() || (b'a'..=b'f').contains(c),
        });
    shape
        .then(|| u128::from_str_radix(&s.replace('-', ""), 16).ok())
        .flatten()
}

fn uuid(n: u128) -> String {
    let h = format!("{n:032x}");
    format!(
        "{}-{}-{}-{}-{}",
        &h[..8],
        &h[8..12],
        &h[12..16],
        &h[16..20],
        &h[20..]
    )
}

/// This boot's id.
///
/// # Errors
///
/// It can't be read, or is not a boot id.
pub fn boot_id() -> Result<u128, String> {
    let p = "/proc/sys/kernel/random/boot_id";
    let t = fs::read_to_string(p).map_err(|e| format!("{p}: {e}"))?;
    parse_uuid(t.trim_end()).ok_or_else(|| format!("{p}: not a boot id"))
}

/// A `/proc/PID/stat`'s start time (field 22), read past the command's name (which may hold spaces and parentheses).
fn started(stat: &[u8]) -> Option<u64> {
    let close = stat.iter().rposition(|b| *b == b')')?;
    let rest = std::str::from_utf8(&stat[close + 1..]).ok()?;
    // after the name: field 3 (the state) on
    num(rest.split_whitespace().nth(22 - 3)?)
}

/// The holder's namespaces, open in this process and inheritable: bubblewrap's `--userns`, `--userns2` and `--pidns`
/// take their numbers. A child that inherits them gains nothing: entering the holder's user namespace or its PID
/// namespace takes a capability in the holder's user namespace, which no process in the run's namespaces has (they
/// are in the inner one, below it), and host processes of the caller's can open them anyway.
pub struct Joined {
    user: OwnedFd,
    user2: OwnedFd,
    pid: OwnedFd,
}

impl Joined {
    pub fn ns(&self) -> Ns {
        Ns {
            user: self.user.as_raw_fd(),
            user2: self.user2.as_raw_fd(),
            pid: self.pid.as_raw_fd(),
        }
    }
}

/// `/proc/PID/ns/WHAT` opened without close-on-exec, if it is still the namespace INODE.
fn open_ns(pid: i32, what: &str, inode: u64) -> Result<OwnedFd, String> {
    let path = format!("/proc/{pid}/ns/{what}");
    let fd = rustix::fs::open(&path, rustix::fs::OFlags::RDONLY, rustix::fs::Mode::empty())
        .map_err(|e| format!("{path}: {e}"))?;
    let st = rustix::fs::fstat(&fd).map_err(|e| format!("{path}: {e}"))?;
    if st.st_ino != inode {
        return Err(format!("{path} is not the run's (the holder is gone)"));
    }
    Ok(fd)
}

/// The recorded holder: joined (`Some`), or confirmed gone (`None`: PID 1 has exited, or its pid now runs in another
/// PID namespace, so the holder's ended with it). `Err` when neither can be established (review round 5, finding
/// 1): it may be running still, so nothing replaces it or its record. A holder caught exiting (PID 1 killed, the
/// kernel ending its namespace, or exited and not yet reaped by bubblewrap's host process) is still [`there`], its
/// pid, namespace and start time unchanged, but its sleep may be gone, so it can't be joined: that is `None` only once
/// PID 1's pidfd reports the exit, awaited for up to [`EXITING`]; a PID 1 that still runs then is `Err`.
pub fn attach(h: &Holder) -> Result<Option<Joined>, String> {
    attach_waiting(h, EXITING, || {})
}

/// [`attach`], awaiting a PID 1 it can't join for WITHIN, WAITING called just before that wait (the tests' hook: a
/// shorter wait, and an exit that comes during it).
fn attach_waiting(h: &Holder, within: Duration, waiting: impl FnOnce()) -> Result<Option<Joined>, String> {
    let Some(pid) = rustix::process::Pid::from_raw(h.pid1) else {
        return Ok(None);
    };
    let fd = match pidfd_open(pid, PidfdFlags::empty()) {
        Ok(fd) => fd,
        Err(rustix::io::Errno::SRCH) => return Ok(None),
        Err(e) => return Err(format!("pid {}: {e}", h.pid1)),
    };
    // with the pidfd held, the pid is PID 1's or no one's
    if !there(h, &fd, "/proc")? {
        return Ok(None);
    }
    let joined = match join(h) {
        Ok(j) => j,
        // gone only once its exit is confirmed: "can't be joined" alone is not
        Err(e) => {
            waiting();
            return match exits_within(&fd, within) {
                Ok(true) => Ok(None),
                Ok(false) => Err(e),
                Err(w) => Err(format!("{e} (pid {}: {w})", h.pid1)),
            };
        }
    };
    drop(fd);
    Ok(Some(joined))
}

/// How long [`attach`] awaits the exit of a PID 1 it can't join, and [`kill`] one it signalled: the kernel reports it
/// once every process of the namespace is gone, a VM of several GiB included.
const EXITING: Duration = Duration::from_secs(10);

/// Join a running holder: its three namespaces, each checked against the record.
pub fn join(h: &Holder) -> Result<Joined, String> {
    Ok(Joined {
        user: open_ns(h.pid1, "user", h.user)?,
        user2: open_ns(h.sleep, "user", h.user2)?,
        pid: open_ns(h.pid1, "pid", h.pidns)?,
    })
}

/// Whether H's PID 1 still runs, FD its pidfd (opened before this is called, so the pid is that process's, or no
/// one's while FD reports it exited), PROC `/proc`: `false` when it has exited, runs in another namespace (a process of
/// the caller's that took the pid again), or is another user's. A holder is the caller's and dumpable, so its
/// namespace can be read: one that can't, whose `/proc/PID` belongs to another uid (`hidepid=1` shows it), is not it
/// (msb network review 2, finding 5: an unrelated process that took the pid, root's say, never keeps a teardown
/// pending). A `/proc` entry that is not there is an exit only once FD reports it (msb network review 4, finding 5):
/// a `/proc` that hides a live process (`hidepid=2`, a policy) says nothing of whose it is, so that stays `Err`. In its
/// namespace, it is still `false` when the record is of another boot, or the process started at another time (msb
/// network review 3, finding 2: Linux reuses both the pid and the namespace's inode, after a reboot or once pids
/// wrap, so a new namespace of the caller's can match both); a v0.12.0 record, with neither, is it only once the
/// process is shown to be the run's holder ([`legacy`]). The start time is read after the pidfd was opened, so a
/// match is the process the pidfd holds. `Err` when it can't be established.
fn there(h: &Holder, fd: &OwnedFd, proc: &str) -> Result<bool, String> {
    let pid1 = h.pid1;
    if let Since::Boot { boot, .. } = h.since {
        if boot != boot_id()? {
            return Ok(false);
        }
    }
    // the pidfd says whether a /proc entry that is not there is an exit
    let gone = |path: &str| -> Result<bool, String> {
        if exited_fd(fd)? {
            Ok(false)
        } else {
            Err(format!(
                "{path} is not there, but pid {pid1} has not exited: /proc hides it (hidepid=2, or a policy), so \
                 whether it is the run's holder can't be told"
            ))
        }
    };
    let ns = format!("{proc}/{pid1}/ns/pid");
    let same = match probe(&ns) {
        Probe::Gone => return gone(&ns),
        Probe::Is(n) => n == h.pidns,
        Probe::Unknown(e) => match fs::metadata(format!("{proc}/{pid1}")) {
            Ok(m) if m.uid() != rustix::process::getuid().as_raw() => false,
            Err(x) if exited(&x) => return gone(&ns),
            _ => return Err(e),
        },
    };
    if !same {
        return Ok(false);
    }
    match h.since {
        Since::Boot { start: s, .. } => {
            let path = format!("{proc}/{pid1}/stat");
            match read(&path) {
                Read::Text(t) => Ok(started(&t).ok_or_else(|| format!("{path}: no start time"))? == s),
                Read::Gone => gone(&path),
                Read::Unknown(e) | Read::Hidden(e) => Err(e),
            }
        }
        Since::Legacy(vm) => legacy(h, vm, fd, proc),
    }
}

/// Whether the process FD holds has exited (its pidfd is readable): for a namespace's PID 1, once every other process
/// of the namespace is gone too (this module's head).
fn exited_fd(fd: &OwnedFd) -> Result<bool, String> {
    use rustix::event::{PollFd, PollFlags, Timespec, poll};
    let now = Timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    loop {
        let mut fds = [PollFd::new(fd, PollFlags::IN)];
        match poll(&mut fds, Some(&now)) {
            Ok(n) => return Ok(n > 0),
            Err(rustix::io::Errno::INTR) => {}
            Err(e) => return Err(format!("a pidfd: {e}")),
        }
    }
}

/// [`there`] for a v0.12.0 record (msb network review 4, finding 1), H's PID 1 a live process of the caller's in the
/// recorded PID namespace: whether it is the run's holder. Such a record has no boot id or start time, and its mtime
/// is no evidence (a wall clock set moves `btime`), so a process that took the pid and the namespace's inode again
/// would look the same by them. It is the holder only when shown to be: its command line is a holder's for the
/// run's VM VM ([`is_holder_cmdline`]: the run's own marker), its user namespace is the recorded one, and the
/// recorded sleep is in the recorded inner user namespace and PID namespace; all read while FD shows it running.
/// Anything less is `Err`, saying how to clear the record by hand: nothing joins, replaces or signals it.
fn legacy(h: &Holder, vm: Option<VmName>, fd: &OwnedFd, proc: &str) -> Result<bool, String> {
    let (pid1, sleep) = (h.pid1, h.sleep);
    let unsure = |why: &str| {
        format!(
            "pid {pid1} runs in the PID namespace a pot v0.12.0 holder record names, and {why}: such a record has no \
             boot id or start time, so whether pid {pid1} is still that holder can't be told. Once you know it is not \
             (`ps -o args= -p {pid1}` shows no POT_MSB_VM of the run's), remove the record by hand"
        )
    };
    let Some(vm) = vm else {
        return Err(unsure("the run names no VM to tell its holder by (msb/name)"));
    };
    let path = format!("{proc}/{pid1}/cmdline");
    let cmd = match read(&path) {
        Read::Text(t) => t,
        Read::Gone if exited_fd(fd)? => return Ok(false),
        Read::Gone => return Err(unsure(&format!("{path} is hidden"))),
        Read::Unknown(e) | Read::Hidden(e) => return Err(unsure(&e)),
    };
    let user = probe(&format!("{proc}/{pid1}/ns/user"));
    let user2 = probe(&format!("{proc}/{sleep}/ns/user"));
    let pidns = probe(&format!("{proc}/{sleep}/ns/pid"));
    // read while it ran: the pid was the pidfd's process throughout
    if exited_fd(fd)? {
        return Ok(false);
    }
    if !is_holder_cmdline(&cmd, vm.as_bytes()) {
        return Err(unsure("its command line is not the run's holder's"));
    }
    if (user, user2, pidns) != (Probe::Is(h.user), Probe::Is(h.user2), Probe::Is(h.pidns)) {
        return Err(unsure(
            "its namespaces, or its sleep's, are not the recorded ones",
        ));
    }
    Ok(true)
}

fn ino(path: &str) -> Option<u64> {
    fs::metadata(path).ok().map(|m| m.ino())
}

fn children(pid: u32) -> Vec<u32> {
    fs::read_to_string(format!("/proc/{pid}/task/{pid}/children"))
        .unwrap_or_default()
        .split_whitespace()
        .filter_map(|p| p.parse().ok())
        .collect()
}

/// How a holder's processes nest under bubblewrap's host process.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Nest {
    /// The VM's ([`Confine::holder_argv`]): PID 1, an inner bubblewrap, its sleep in an inner user namespace.
    ///
    /// [`Confine::holder_argv`]: crate::confine::Confine::holder_argv
    Vm,
    /// The helpers' ([`Confine::helpers_holder_argv`]): PID 1 and its sleep, in one user namespace.
    ///
    /// [`Confine::helpers_holder_argv`]: crate::confine::Confine::helpers_holder_argv
    Helpers,
}

/// Start a holder (ARGV, as NEST says), in a process group of its own, so a terminal's signals never reach it; return
/// it once its sleep runs (for the VM's, in the inner user namespace).
///
/// # Errors
///
/// When it does not start within 10 s (it is killed then).
///
/// [`Confine::holder_argv`]: crate::confine::Confine::holder_argv
pub fn start(argv: &[String], nest: Nest) -> Result<(Holder, Child), String> {
    let mut child = Command::new(&argv[0])
        .args(&argv[1..])
        .env_clear()
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .process_group(0)
        .spawn()
        .map_err(|e| format!("can't run {}: {e}", argv[0]))?;
    let boot = boot_id()?;
    let start = Instant::now();
    loop {
        if let Some(h) = found(child.id(), nest, boot) {
            // its stderr goes nowhere from now on: bubblewrap says nothing more while the sleep runs
            drop(child.stderr.take());
            return Ok((h, child));
        }
        if let Ok(Some(s)) = child.try_wait() {
            let mut why = String::new();
            if let Some(mut e) = child.stderr.take() {
                let _ = std::io::Read::read_to_string(&mut e, &mut why);
            }
            return Err(format!(
                "the run's PID namespace did not start ({s}): {}",
                pot_backend::visible(why.lines().last().unwrap_or("no message"))
            ));
        }
        if start.elapsed() > Duration::from_secs(10) {
            let _ = child.kill();
            if let Some(pid1) = children(child.id()).first() {
                let _ = kill_pid1(i32::try_from(*pid1).unwrap_or(0), None);
            }
            let _ = child.wait();
            return Err("the run's PID namespace did not start within 10 s".into());
        }
        std::thread::sleep(Duration::from_millis(10));
    }
}

/// The holder under bubblewrap's host process OUTER, once its sleep runs (for the VM's, in an inner user namespace),
/// in the boot BOOT.
fn found(outer: u32, nest: Nest, boot: u128) -> Option<Holder> {
    let pid1 = *children(outer).first()?;
    if nest == Nest::Helpers {
        let sleep = *children(pid1).first()?;
        let user = ino(&format!("/proc/{pid1}/ns/user"))?;
        let pidns = ino(&format!("/proc/{pid1}/ns/pid"))?;
        // bubblewrap has made the namespaces and execed the sleep (it is no longer bubblewrap's fork)
        let mine = fs::read_link(format!("/proc/{pid1}/exe")).ok()?;
        let made = user != ino("/proc/self/ns/user")? && pidns != ino("/proc/self/ns/pid")?;
        (made
            && fs::read_link(format!("/proc/{sleep}/exe")).ok()? != mine
            && ino(&format!("/proc/{sleep}/ns/user")) == Some(user)
            && ino(&format!("/proc/{sleep}/ns/pid")) == Some(pidns))
        .then_some(())?;
        let pid1 = i32::try_from(pid1).ok()?;
        return Some(Holder {
            pid1,
            sleep: i32::try_from(sleep).ok()?,
            user,
            user2: user,
            pidns,
            since: Since::Boot {
                boot,
                start: stamp(pid1, pidns)?,
            },
        });
    }
    let inner = *children(pid1).first()?;
    let sleep = *children(inner).first()?;
    let user = ino(&format!("/proc/{pid1}/ns/user"))?;
    let user2 = ino(&format!("/proc/{sleep}/ns/user"))?;
    let pidns = ino(&format!("/proc/{pid1}/ns/pid"))?;
    // the inner bubblewrap has made its namespaces, and the sleep runs (not bubblewrap still setting up)
    let exe = fs::read_link(format!("/proc/{sleep}/exe")).ok()?;
    let is_bwrap = fs::read_link(format!("/proc/{inner}/exe")).ok()? == exe;
    (user2 != user && !is_bwrap && ino(&format!("/proc/{sleep}/ns/pid")) == Some(pidns)).then_some(())?;
    let pid1 = i32::try_from(pid1).ok()?;
    Some(Holder {
        pid1,
        sleep: i32::try_from(sleep).ok()?,
        user,
        user2,
        pidns,
        since: Since::Boot {
            boot,
            start: stamp(pid1, pidns)?,
        },
    })
}

/// PID1's start time, read through a pidfd opened first: it counts only while that process still runs and is PID 1 of
/// PIDNS after the read, so it is the start of the process the pidfd holds (msb network review 3, finding 2).
fn stamp(pid1: i32, pidns: u64) -> Option<u64> {
    use rustix::event::{PollFd, PollFlags, Timespec, poll};
    let fd = pidfd_open(rustix::process::Pid::from_raw(pid1)?, PidfdFlags::empty()).ok()?;
    let start = started(&fs::read(format!("/proc/{pid1}/stat")).ok()?)?;
    let mut fds = [PollFd::new(&fd, PollFlags::IN)];
    let now = Timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    let running = poll(&mut fds, Some(&now)).ok()? == 0;
    (running && ino(&format!("/proc/{pid1}/ns/pid")) == Some(pidns)).then_some(start)
}

/// The host pids of the processes in the holder's PID namespace that are the VM NAME's `msb machine`.
pub fn machines(h: &Holder, name: &str) -> Vec<i32> {
    fs::read_dir("/proc")
        .into_iter()
        .flatten()
        .flatten()
        .filter_map(|e| {
            let pid: i32 = e.file_name().to_str()?.parse().ok()?;
            (ino(&format!("/proc/{pid}/ns/pid")) == Some(h.pidns)).then_some(())?;
            let cmd = fs::read(e.path().join("cmdline")).ok()?;
            crate::lifecycle::is_machine(&cmd, name).then_some(pid)
        })
        .collect()
}

/// What a look at a /proc file found: there (the inode, or the text), confirmed absent (`ENOENT`, `ESRCH`: the
/// process exited), or not told (any other error: an inspection failure, never taken as absent).
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Probe {
    Is(u64),
    Gone,
    Unknown(String),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Read {
    /// The file's bytes: a status's `Name` may be any bytes, its numeric fields are ASCII.
    Text(Vec<u8>),
    Gone,
    Unknown(String),
    /// Refused with `EPERM`: what `/proc` itself answers for a process `hidepid` hides from the caller
    /// (`proc_pid_permission`), where a policy (`SELinux`, `AppArmor`, Landlock) refuses a read with `EACCES` (msb network
    /// review 4, finding 5). Not an answer either, but for [`owner_of`].
    Hidden(String),
}

/// The process the error is about has exited (it was listed, then gone before it was read).
pub fn exited(e: &std::io::Error) -> bool {
    e.kind() == std::io::ErrorKind::NotFound
        || e.raw_os_error() == Some(rustix::io::Errno::SRCH.raw_os_error())
}

fn probe(path: &str) -> Probe {
    match fs::metadata(path) {
        Ok(m) => Probe::Is(m.ino()),
        Err(e) if exited(&e) => Probe::Gone,
        Err(e) => Probe::Unknown(format!("{path}: {e}")),
    }
}

fn read(path: &str) -> Read {
    match fs::read(path) {
        Ok(t) => Read::Text(t),
        Err(e) if exited(&e) => Read::Gone,
        Err(e) if e.raw_os_error() == Some(rustix::io::Errno::PERM.raw_os_error()) => {
            Read::Hidden(format!("{path}: {e}"))
        }
        Err(e) => Read::Unknown(format!("{path}: {e}")),
    }
}

/// The processes in the holder's PID namespace that are not the holder's own (PID 1, the inner bubblewrap, the
/// sleep): a machine of the VM, whatever its name, or an msb client. Empty when the holder is confirmed gone (the
/// kernel ended everything in its namespace with it). `Err` on any inspection failure (review round 5, finding 1):
/// the holder may be ended only on `Ok` of none.
pub fn occupants(h: &Holder) -> Result<Vec<i32>, String> {
    let Some(pid) = rustix::process::Pid::from_raw(h.pid1) else {
        return Ok(vec![]);
    };
    let fd = match pidfd_open(pid, PidfdFlags::empty()) {
        Ok(fd) => fd,
        Err(rustix::io::Errno::SRCH) => return Ok(vec![]),
        Err(e) => return Err(format!("pid {}: {e}", h.pid1)),
    };
    if !there(h, &fd, "/proc")? {
        return Ok(vec![]);
    }
    let inner = match read(&format!("/proc/{}/status", h.sleep)) {
        Read::Text(t) => field(&t, "PPid:").and_then(|v| v.parse::<i32>().ok()),
        Read::Gone => None,
        Read::Unknown(e) | Read::Hidden(e) => return Err(e),
    };
    let uid = rustix::process::getuid().as_raw();
    let mut out = vec![];
    for e in fs::read_dir("/proc").map_err(|e| format!("/proc: {e}"))? {
        let e = e.map_err(|e| format!("/proc: {e}"))?;
        let Some(pid) = e.file_name().to_str().and_then(|n| n.parse::<i32>().ok()) else {
            continue;
        };
        let status = || read(&format!("/proc/{pid}/status"));
        let ns = || probe(&format!("/proc/{pid}/ns/pid"));
        if occupant(h, uid, inner, pid, || owner(pid, uid), status, ns)? {
            out.push(pid);
        }
    }
    Ok(out)
}

/// A status field's value (NAME `Uid:`, `NSpid:`, `PPid:`), from the bytes: only that line need be ASCII, never the
/// rest (a process's `Name` may be any bytes). None when the field is missing or its value is not text.
fn field<'a>(status: &'a [u8], name: &str) -> Option<&'a str> {
    status
        .split(|b| *b == b'\n')
        .find_map(|l| l.strip_prefix(name.as_bytes()))
        .and_then(|v| std::str::from_utf8(v).ok())
        .map(str::trim)
}

/// Whose a process is, as far as `occupants` needs: the caller's, another user's, in the caller's own PID namespace
/// (so in none below it, the holder's included, whoever's it is), gone, or not told.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Owner {
    Caller,
    Other,
    Outside,
    Gone,
    Unknown(String),
}

/// Whose PID is, as far as can be told before anything of another user's is read (msb network review 2, the lead's
/// follow-up: `hidepid=1` lets another user's `/proc/PID` be listed and its owner seen, never its `status`). A
/// directory of UID's is the caller's. Any other is another user's process, or one of the caller's whose effective
/// uid is not the caller's or that is not dumpable (its directory is root's then): a signal 0, which sends nothing,
/// tells them apart ([`owner_of`]).
fn owner(pid: i32, uid: u32) -> Owner {
    let dir = match fs::metadata(format!("/proc/{pid}")) {
        Ok(m) if m.uid() == uid => return Owner::Caller,
        Ok(m) => Some(m.uid()),
        Err(e) if exited(&e) => return Owner::Gone,
        Err(_) => None,
    };
    let Some(p) = rustix::process::Pid::from_raw(pid) else {
        return Owner::Gone;
    };
    owner_of(
        pid,
        uid,
        dir,
        rustix::process::test_kill_process(p),
        || read(&format!("/proc/{pid}/status")),
        || fs::read_to_string("/proc/self/mountinfo").is_ok_and(|m| hidepid(&m)),
        || nested(p),
    )
}

/// Whether the process P is in a PID namespace below the caller's: its pidfd's `NSpid` (in `/proc/self/fdinfo`, the
/// caller's own, which neither `hidepid` nor another user's process hides) names it in more than one. None when that
/// can't be read, or it exited meanwhile.
fn nested(p: rustix::process::Pid) -> Option<bool> {
    let fd = pidfd_open(p, PidfdFlags::empty()).ok()?;
    let info = fs::read(format!("/proc/self/fdinfo/{}", fd.as_raw_fd())).ok()?;
    let depth = field(&info, "NSpid:")?.split_whitespace().count();
    (depth > 0 && !exited_fd(&fd).ok()?).then_some(depth > 1)
}

/// [`owner`] for a process PID whose `/proc/PID` is not UID's (its owner DIR, where it could be seen), its signal 0's
/// result SIGNAL. Reached: the caller's. `EPERM` is another user's, unless a mandatory access control policy
/// (`SELinux`, `AppArmor`, Landlock) refused a signal to one of the caller's own (msb network review 3): its STATUS then
/// says, read only now; a status of no uid of the caller's is another user's, one with the caller's uid is the
/// caller's. A status that can't be read is another user's only where that is established (msb network review 4,
/// finding 5): `/proc` refused it itself (`EPERM`, where it is mounted `hidepid`: HIDDEN), and DIR names a uid that
/// is neither the caller's nor root's, so the process is dumpable and runs as that uid. A directory of root's is
/// root's process, or one of the caller's that is not dumpable: such a process is `Outside` only when its pidfd shows
/// it in the caller's own PID namespace (NESTED, `Some(false)`), for then it is in no holder's. Anything else (a policy
/// refused the read, `EACCES`; no `hidepid`; a root-owned process in a namespace below the caller's, a container's
/// say) can't be told (`Unknown`: never skipped, so the holder is kept).
pub fn owner_of(
    pid: i32,
    uid: u32,
    dir: Option<u32>,
    signal: Result<(), rustix::io::Errno>,
    status: impl FnOnce() -> Read,
    hidden: impl FnOnce() -> bool,
    nested: impl FnOnce() -> Option<bool>,
) -> Owner {
    let unknown = |e: &str, why: &str| {
        Owner::Unknown(format!(
            "pid {pid}: signal 0 refused (EPERM) and {e}, {why}: another user's process, or one of the caller's that \
             a policy (SELinux, AppArmor, Landlock) hides, can't be told apart"
        ))
    };
    match signal {
        Ok(()) => Owner::Caller,
        Err(rustix::io::Errno::SRCH) => Owner::Gone,
        Err(rustix::io::Errno::PERM) => match status() {
            Read::Text(t) => {
                let ids: Option<Vec<u32>> = field(&t, "Uid:")
                    .map(|v| {
                        v.split_whitespace()
                            .map(|x| x.parse().ok())
                            .collect::<Option<_>>()
                    })
                    .unwrap_or_default();
                match ids {
                    Some(ids) if ids.contains(&uid) => Owner::Caller,
                    Some(_) => Owner::Other,
                    None => Owner::Unknown(format!("/proc/{pid}/status: no Uid")),
                }
            }
            Read::Gone => Owner::Gone,
            Read::Hidden(e) if hidden() => match dir {
                Some(d) if d != uid && d != 0 => Owner::Other,
                Some(0) => match nested() {
                    Some(false) => Owner::Outside,
                    Some(true) => unknown(
                        &e,
                        "its /proc directory root's and it in a PID namespace below the caller's",
                    ),
                    None => unknown(&e, "its /proc directory root's and its PID namespace unknown"),
                },
                _ => unknown(&e, "its /proc directory's owner unknown"),
            },
            Read::Hidden(e) => unknown(&e, "with /proc not mounted hidepid"),
            Read::Unknown(e) => unknown(&e, "a refusal hidepid does not make"),
        },
        Err(e) => Owner::Unknown(format!("pid {pid}: {e}")),
    }
}

/// Whether MOUNTINFO's `/proc` (the last proc mounted there) hides other users' processes (`hidepid=` other than `0`
/// or `off`).
#[must_use]
pub fn hidepid(mountinfo: &str) -> bool {
    mountinfo
        .lines()
        .rev()
        .find_map(|l| {
            let (left, right) = l.split_once(" - ")?;
            let point = left.split(' ').nth(4)?;
            let mut r = right.split(' ');
            let (kind, opts) = (r.next()?, r.nth(1)?);
            (point == "/proc" && kind == "proc").then_some(opts)
        })
        .is_some_and(|opts| {
            opts.split(',')
                .filter_map(|o| o.strip_prefix("hidepid="))
                .any(|v| v != "0" && v != "off")
        })
}

/// Whether PID is in the holder's namespace and not the holder's own (PID 1, the sleep, its parent INNER; without
/// INNER that parent counts). A process of another user's (OWNER says, before anything of it is read) is not: the
/// namespace's user namespace maps only the caller's, and no process in it gains privileges. Else its /proc status
/// (STATUS) says: another uid is not, nor one with a single `NSpid` (the host's namespace); else its namespace (NS,
/// read only then: a process of the caller's that is not dumpable can't be read) says. A process that exited is not;
/// any owner, status or namespace of the caller's process that can't be read is an error.
pub fn occupant(
    h: &Holder,
    uid: u32,
    inner: Option<i32>,
    pid: i32,
    owner: impl FnOnce() -> Owner,
    status: impl FnOnce() -> Read,
    ns: impl FnOnce() -> Probe,
) -> Result<bool, String> {
    if pid == h.pid1 || pid == h.sleep || Some(pid) == inner {
        return Ok(false);
    }
    match owner() {
        Owner::Caller => {}
        Owner::Other | Owner::Outside | Owner::Gone => return Ok(false),
        Owner::Unknown(e) => return Err(e),
    }
    let t = match status() {
        Read::Text(t) => t,
        Read::Gone => return Ok(false),
        Read::Unknown(e) | Read::Hidden(e) => return Err(e),
    };
    let ids: Vec<u32> = field(&t, "Uid:")
        .ok_or_else(|| format!("/proc/{pid}/status: no Uid"))?
        .split_whitespace()
        .map(|x| x.parse().map_err(|_| format!("/proc/{pid}/status: Uid")))
        .collect::<Result<_, _>>()?;
    if !ids.contains(&uid) {
        return Ok(false);
    }
    let depth = field(&t, "NSpid:")
        .ok_or_else(|| format!("/proc/{pid}/status: no NSpid"))?
        .split_whitespace()
        .count();
    if depth <= 1 {
        return Ok(false);
    }
    match ns() {
        Probe::Is(n) => Ok(n == h.pidns),
        Probe::Gone => Ok(false),
        Probe::Unknown(e) => Err(e),
    }
}

/// End the holder, and with it every process in the run's PID namespace (the kernel kills them with PID 1): SIGKILL
/// through a pidfd, then its exit awaited on the pidfd (review round 5, finding 2), which comes only once every other
/// process of the namespace is gone (this module's head). `Ok` once it has exited, or when it was gone already (the pid
/// exited, runs in another namespace now, or is another user's); `Err` when the signal fails, whether the pid is the
/// holder can't be told, or it has not exited within 10 s.
pub fn kill(h: &Holder) -> Result<(), String> {
    kill_pid1(h.pid1, Some(h))
}

/// SIGKILL to PID1 through a pidfd, its exit awaited; with H, only once [`there`] says, the pidfd open, that it is H's.
fn kill_pid1(pid1: i32, h: Option<&Holder>) -> Result<(), String> {
    let Some(pid) = rustix::process::Pid::from_raw(pid1) else {
        return Ok(());
    };
    let fd = match pidfd_open(pid, PidfdFlags::empty()) {
        Ok(fd) => fd,
        Err(rustix::io::Errno::SRCH) => return Ok(()),
        Err(e) => return Err(format!("the holder (pid {pid1}): {e}")),
    };
    // checked with the pidfd open: the pid can't be another process's while we hold it
    if let Some(h) = h {
        if !there(h, &fd, "/proc")? {
            return Ok(());
        }
    }
    match pidfd_send_signal(&fd, rustix::process::Signal::KILL) {
        Ok(()) | Err(rustix::io::Errno::SRCH) => {}
        Err(e) => return Err(format!("the holder (pid {pid1}): SIGKILL: {e}")),
    }
    match exits_within(&fd, EXITING) {
        Ok(true) => Ok(()),
        Ok(false) => Err(format!(
            "the holder (pid {pid1}) still runs {} s after SIGKILL",
            EXITING.as_secs()
        )),
        Err(e) => Err(format!("the holder (pid {pid1}): {e}")),
    }
}

/// Whether the process FD (a pidfd) holds exits within WITHIN: `true` once its pidfd is readable.
fn exits_within(fd: &OwnedFd, within: Duration) -> Result<bool, String> {
    use rustix::event::{PollFd, PollFlags, Timespec, poll};
    let deadline = Instant::now() + within;
    loop {
        let left = deadline.saturating_duration_since(Instant::now());
        let t = Timespec {
            tv_sec: i64::try_from(left.as_secs()).unwrap_or(i64::MAX),
            tv_nsec: i64::from(left.subsec_nanos()),
        };
        let mut fds = [PollFd::new(fd, PollFlags::IN)];
        match poll(&mut fds, Some(&t)) {
            Ok(0) => return Ok(false),
            Ok(_) => return Ok(true),
            Err(rustix::io::Errno::INTR) => {}
            Err(e) => return Err(format!("waiting: {e}")),
        }
    }
}

/// The run's helpers' holder, recorded (msb network review 2, findings 2-5). Its namespaces are reached only through
/// this, which exists once its record is written: no helper can start before the holder is recorded, so a `run`
/// killed at any moment leaves no helper, or a recorded holder that holds every one (and with `--die-with-parent`, not
/// for long). Ended by [`Helpers::end`], or by [`end_recorded`] from its record.
pub struct Helpers {
    pub holder: Holder,
    /// Its namespaces, open and inheritable until [`Helpers::seal`].
    joined: Option<Joined>,
    /// bubblewrap's host process.
    child: Child,
    record: PathBuf,
}

impl Helpers {
    /// Start the helpers' holder (ARGV: [`Confine::helpers_holder_argv`]'s), write RECORD (0600; nothing may be there),
    /// and join it. On an error the holder is ended (its record removed once it is confirmed gone).
    ///
    /// # Errors
    ///
    /// The holder did not start, its record could not be written (`RECORD: why`), or it could not be joined.
    ///
    /// [`Confine::helpers_holder_argv`]: crate::confine::Confine::helpers_holder_argv
    pub fn start(argv: &[String], record: &Path) -> Result<Helpers, String> {
        let (holder, mut child) = start(argv, Nest::Helpers)?;
        let placed = write_whole(record, holder.line().as_bytes(), 0o600)
            .map_err(|e| format!("{}: {e}", record.display()));
        match placed.and_then(|()| join(&holder)) {
            Ok(joined) => Ok(Helpers {
                holder,
                joined: Some(joined),
                child,
                record: record.to_path_buf(),
            }),
            Err(e) => {
                let _ = end(&holder, record);
                let _ = child.kill();
                let _ = child.wait();
                Err(e)
            }
        }
    }

    /// Its namespaces, for [`Confine::in_helpers`] (valid until [`Helpers::seal`]).
    ///
    /// # Errors
    ///
    /// Sealed already.
    ///
    /// [`Confine::in_helpers`]: crate::confine::Confine::in_helpers
    pub fn ns(&self) -> Result<Ns, String> {
        self.joined
            .as_ref()
            .map(Joined::ns)
            .ok_or_else(|| "the helpers' holder takes no more helpers".to_string())
    }

    /// No more helpers: its namespaces' descriptors are closed, so no process `run` starts later (msb's, in the VM's
    /// holder) inherits them. Ending it needs none of them.
    pub fn seal(&mut self) {
        self.joined = None;
    }

    /// End it, and every helper with it, confirmed ([`kill`]); then its record is removed and bubblewrap's host process
    /// reaped.
    ///
    /// # Errors
    ///
    /// [`end_recorded`]'s: not confirmed, so the record stays.
    pub fn end(mut self) -> Result<(), String> {
        end(&self.holder, &self.record)?;
        let _ = self.child.kill();
        let _ = self.child.wait();
        Ok(())
    }
}

/// End the helpers' holder RECORD names (a killed `run`'s, for `after` and `cleanup`): none recorded is done; else
/// [`kill`], then the record is removed.
///
/// # Errors
///
/// Not confirmed gone, the record kept, the message saying what to do: a record that can't be read or is not a
/// holder's, the holder still running after SIGKILL, or whether its pid is the holder can't be told.
#[cfg_attr(target_os = "macos", allow(dead_code))] // Linux's helpers' holder (macOS: supervise.rs)
pub fn end_recorded(record: &Path) -> Result<(), String> {
    match read_record(record)? {
        Record::None => Ok(()),
        // no helper can have started: one joins only a holder whose record is whole (msb network review 3, finding 4)
        Record::Empty => remove_empty(record),
        Record::Holder(h) => end(&h, record),
        Record::Other => Err(format!(
            "{} is not a holder's record: if no helper of the run's runs, remove it",
            record.display()
        )),
    }
}

/// What a holder's record (`msb/holder`, `msb/helpers-holder`) holds.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Record {
    /// None is there.
    None,
    /// An empty file: an earlier pot (before msb network review 3, finding 4) created a record before writing it, and
    /// was killed between. Nothing ever joined that holder: a holder is joined only once its record is read back whole.
    Empty,
    Holder(Holder),
    /// Something else: not a record pot-msb wrote (or a newer pot's).
    Other,
}

/// The record at PATH, never through a link (a link, or anything not a regular file, is an error).
///
/// # Errors
///
/// It can't be read.
pub fn read_record(path: &Path) -> Result<Record, String> {
    let b = match read_own(path) {
        Ok(b) => b,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Record::None),
        Err(e) => return Err(e.to_string()),
    };
    if b.is_empty() {
        return Ok(Record::Empty);
    }
    Ok(String::from_utf8(b)
        .ok()
        .and_then(|t| Holder::parse(&t))
        .map_or(Record::Other, Record::Holder))
}

/// Remove the record at PATH while it is still empty.
///
/// # Errors
///
/// It can't be removed.
#[cfg_attr(target_os = "macos", allow(dead_code))] // Linux's helpers' holder (macOS: supervise.rs)
pub fn remove_empty(path: &Path) -> Result<(), String> {
    if path.symlink_metadata().is_ok_and(|m| m.is_file() && m.len() == 0) {
        fs::remove_file(path).map_err(|e| format!("{}: {e}", path.display()))?;
    }
    Ok(())
}

fn end(h: &Holder, record: &Path) -> Result<(), String> {
    kill(h).map_err(|e| format!("the helpers' holder: {e}; run cleanup again once it has exited"))?;
    if read_own(record).ok().as_deref() == Some(h.line().as_bytes()) {
        fs::remove_file(record).map_err(|e| format!("{}: {e}", record.display()))?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    //! The tests that read `/proc`, open pidfds or start a holder are Linux's (`#[cfg(target_os = "linux")]`), as
    //! holders are: elsewhere only the record's and the command line's pure parts are tested.
    use super::*;

    /// PID's identity now, as a record of this pot's says it.
    #[cfg(target_os = "linux")]
    fn now(pid: i32) -> Since {
        Since::Boot {
            boot: boot_id().unwrap(),
            start: started(&fs::read(format!("/proc/{pid}/stat")).unwrap()).unwrap(),
        }
    }

    /// [`there`] for H, through a pidfd of its PID 1 opened now.
    fn there_now(h: &Holder) -> Result<bool, String> {
        let fd = pidfd_open(
            rustix::process::Pid::from_raw(h.pid1).unwrap(),
            PidfdFlags::empty(),
        )
        .unwrap();
        there(h, &fd, "/proc")
    }

    /// [`occupant`] for a process of the caller's, its STATUS as given.
    fn occ(
        h: &Holder,
        uid: u32,
        inner: Option<i32>,
        pid: i32,
        status: Read,
        ns: impl FnOnce() -> Probe,
    ) -> Result<bool, String> {
        occupant(h, uid, inner, pid, || Owner::Caller, move || status, ns)
    }

    /// msb network review 2, the lead's follow-up (`hidepid=1`): another user's process is settled by its owner
    /// before anything of it is read, so its unreadable status never keeps the holder; the caller's own (a directory
    /// of its uid, or a non-dumpable one a signal 0 reaches) is read as before, and its unreadable status is still an
    /// inspection failure. An owner that can't be told is one too.
    #[cfg(target_os = "linux")]
    #[test]
    fn another_users_process_is_never_read() {
        let h = Holder {
            pid1: 100,
            sleep: 102,
            user: 1,
            user2: 2,
            pidns: 9,
            since: Since::Legacy(None),
        };
        let unreadable = || Read::Unknown("/proc/160/status: Permission denied".into());
        let no_status = || -> Read { panic!("another user's status read") };
        let no_ns = || -> Probe { panic!("another user's namespace read") };
        assert_eq!(
            occupant(&h, 1000, Some(101), 160, || Owner::Other, no_status, no_ns),
            Ok(false)
        );
        assert_eq!(
            occupant(&h, 1000, Some(101), 160, || Owner::Gone, no_status, no_ns),
            Ok(false)
        );
        assert_eq!(
            occupant(&h, 1000, Some(101), 160, || Owner::Caller, unreadable, no_ns),
            Err("/proc/160/status: Permission denied".into())
        );
        assert!(
            occupant(
                &h,
                1000,
                Some(101),
                160,
                || Owner::Unknown("pid 160: EIO".into()),
                no_status,
                no_ns
            )
            .is_err()
        );
        // the real thing: this test's own process is the caller's; one that exited is gone
        let me = i32::try_from(std::process::id()).unwrap();
        let uid = rustix::process::getuid().as_raw();
        assert_eq!(owner(me, uid), Owner::Caller);
        let mut done = Command::new("true").spawn().unwrap();
        let gone = i32::try_from(done.id()).unwrap();
        done.wait().unwrap();
        assert_eq!(owner(gone, uid), Owner::Gone);
        // kthreadd, root's, where this test sees it (not in a PID namespace of its own): another user's
        if uid != 0 && fs::metadata("/proc/2").is_ok_and(|m| m.uid() != uid) {
            assert_eq!(owner(2, uid), Owner::Other);
        }
    }

    /// msb network review 3, the MAC note, and review 4, finding 5: a signal 0 refused (`EPERM`) to a process whose
    /// `/proc/PID` is not the caller's is another user's only where that is established: its status names no uid of
    /// the caller's; or `/proc` itself refused the status (`EPERM`, mounted `hidepid`: `hidepid=1`, kept working) and
    /// the directory names a uid neither the caller's nor root's; or, root's directory, its pidfd shows it in the
    /// caller's own PID namespace (outside every holder's). A status with the caller's uid is the caller's (a policy
    /// refused the signal). A status a policy refused (`EACCES`), one unreadable without `hidepid`, and a root-owned
    /// process below the caller's PID namespace (one of the caller's, not dumpable, looks the same) are unknown,
    /// never skipped.
    #[test]
    fn a_refused_signal_is_another_users_only_when_that_is_established() {
        use rustix::io::Errno;
        let st = |uid: u32| {
            move || Read::Text(format!("Name:\tx\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n").into_bytes())
        };
        let denied = || Read::Unknown("/proc/160/status: Permission denied (os error 13)".into());
        let hidden = || Read::Hidden("/proc/160/status: Operation not permitted (os error 1)".into());
        let never = || -> bool { panic!("hidepid looked up when the status settled it") };
        let no_status = || -> Read { panic!("status read when the signal settled it") };
        let flat = || -> Option<bool> { panic!("the PID namespace looked up when the owner settled it") };
        let d = Some(1001);
        assert_eq!(
            owner_of(160, 1000, d, Ok(()), no_status, never, flat),
            Owner::Caller
        );
        assert_eq!(
            owner_of(160, 1000, d, Err(Errno::SRCH), no_status, never, flat),
            Owner::Gone
        );
        assert!(matches!(
            owner_of(160, 1000, d, Err(Errno::IO), no_status, never, flat),
            Owner::Unknown(_)
        ));
        // EPERM: the status says
        assert_eq!(
            owner_of(160, 1000, d, Err(Errno::PERM), st(0), never, flat),
            Owner::Other
        );
        assert_eq!(
            owner_of(160, 1000, d, Err(Errno::PERM), st(1000), never, flat),
            Owner::Caller
        );
        assert_eq!(
            owner_of(160, 1000, d, Err(Errno::PERM), || Read::Gone, never, flat),
            Owner::Gone
        );
        // hidden by hidepid, and another uid: another user's
        assert_eq!(
            owner_of(160, 1000, d, Err(Errno::PERM), hidden, || true, flat),
            Owner::Other
        );
        // a policy's refusal (EACCES) is not hidepid's, hidepid or not
        let Owner::Unknown(e) = owner_of(160, 1000, d, Err(Errno::PERM), denied, || true, flat) else {
            panic!("a status a policy refused (EACCES) taken as hidepid's")
        };
        assert!(e.contains("pid 160") && e.contains("can't be told"), "{e}");
        assert!(matches!(
            owner_of(160, 1000, d, Err(Errno::PERM), denied, || false, flat),
            Owner::Unknown(_)
        ));
        // EPERM without hidepid: no explanation
        assert!(matches!(
            owner_of(160, 1000, d, Err(Errno::PERM), hidden, || false, flat),
            Owner::Unknown(_)
        ));
        // an owner not seen: unknown
        assert!(matches!(
            owner_of(160, 1000, None, Err(Errno::PERM), hidden, || true, flat),
            Owner::Unknown(_)
        ));
        // root's directory: root's, or one of the caller's that is not dumpable; outside the caller's PID namespace's
        // children only by its pidfd
        assert_eq!(
            owner_of(
                160,
                1000,
                Some(0),
                Err(Errno::PERM),
                hidden,
                || true,
                || Some(false)
            ),
            Owner::Outside
        );
        for nested in [Some(true), None] {
            assert!(matches!(
                owner_of(160, 1000, Some(0), Err(Errno::PERM), hidden, || true, || nested),
                Owner::Unknown(_)
            ));
        }
        assert!(matches!(
            owner_of(
                160,
                1000,
                d,
                Err(Errno::PERM),
                || Read::Text(b"Name:\tx\n".to_vec()),
                never,
                flat
            ),
            Owner::Unknown(_)
        ));
        // which mounts hide
        let line = |opts: &str| {
            format!("22 1 0:21 / /proc rw,nosuid,nodev,noexec,relatime shared:12 - proc proc {opts}\n")
        };
        assert!(!hidepid(&line("rw")));
        assert!(!hidepid(&line("rw,hidepid=0")) && !hidepid(&line("rw,hidepid=off")));
        for v in ["1", "2", "noaccess", "invisible", "ptraceable"] {
            assert!(hidepid(&line(&format!("rw,hidepid={v}"))), "{v}");
        }
        // the last mounted on /proc counts; another proc elsewhere does not
        assert!(!hidepid(&(line("rw,hidepid=2") + &line("rw"))));
        assert!(!hidepid(
            "30 22 0:40 / /run/x/proc rw - proc proc rw,hidepid=2\n23 1 0:22 / /sys rw - sysfs sysfs rw,hidepid=2\n"
        ));
    }

    /// Whatever else is in the holder's namespace counts, named or not; the holder's own three never do; a process of
    /// another uid or of the host's namespace is not in it; one that exited is absent; anything that can't be read is
    /// an inspection failure, never absence (review round 5, finding 1).
    #[test]
    fn what_else_is_in_the_namespace() {
        let h = Holder {
            pid1: 100,
            sleep: 102,
            user: 1,
            user2: 2,
            pidns: 9,
            since: Since::Legacy(None),
        };
        let st = |uid: u32, nspid: &str| {
            Read::Text(format!("Name:\tx\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\nNSpid:\t{nspid}\n").into_bytes())
        };
        let is = |n| move || Probe::Is(n);
        let never = || -> Probe { panic!("the namespace read when the status settled it") };
        // the holder's own
        for pid in [100, 101, 102] {
            assert_eq!(occ(&h, 1000, Some(101), pid, st(1000, "5 2"), is(9)), Ok(false));
        }
        // the inner bubblewrap unknown: it counts, so the holder stays
        assert_eq!(occ(&h, 1000, None, 101, st(1000, "101 2"), is(9)), Ok(true));
        // a machine, whatever its name, in the namespace
        assert_eq!(occ(&h, 1000, Some(101), 140, st(1000, "140 7"), is(9)), Ok(true));
        // another namespace; another uid; the host's namespace; exited
        assert_eq!(occ(&h, 1000, Some(101), 141, st(1000, "141 7"), is(8)), Ok(false));
        assert_eq!(occ(&h, 1000, Some(101), 142, st(0, "142 7"), never), Ok(false));
        assert_eq!(occ(&h, 1000, Some(101), 143, st(1000, "143"), never), Ok(false));
        assert_eq!(occ(&h, 1000, Some(101), 144, Read::Gone, never), Ok(false));
        assert_eq!(
            occ(&h, 1000, Some(101), 145, st(1000, "145 3"), || Probe::Gone),
            Ok(false)
        );
        // not told: errors, never absence
        let e = occ(&h, 1000, Some(101), 146, st(1000, "146 3"), || {
            Probe::Unknown("/proc/146/ns/pid: Permission denied".into())
        });
        assert_eq!(e, Err("/proc/146/ns/pid: Permission denied".into()));
        assert!(
            occ(
                &h,
                1000,
                Some(101),
                147,
                Read::Unknown("/proc/147/status: EIO".into()),
                never
            )
            .is_err()
        );
        assert!(occ(&h, 1000, Some(101), 148, Read::Text("Name:\tx\n".into()), never).is_err());
        // a Name that is not UTF-8 (any process may name itself so): the ASCII fields are read all the same
        let mut odd = b"Name:\t\xff\xfeodd\n".to_vec();
        odd.extend_from_slice(b"Uid:\t1000\t1000\t1000\t1000\nNSpid:\t150 7\nPPid:\t1\n");
        assert_eq!(
            occ(&h, 1000, Some(101), 150, Read::Text(odd.clone()), is(9)),
            Ok(true)
        );
        let host = [
            b"Name:\t\xff\n".as_slice(),
            b"Uid:\t1000\t1000\t1000\t1000\nNSpid:\t151\n",
        ]
        .concat();
        assert_eq!(occ(&h, 1000, Some(101), 151, Read::Text(host), never), Ok(false));
        // a missing field is still an error
        let no_nspid = [b"Name:\t\xff\n".as_slice(), b"Uid:\t1000\t1000\t1000\t1000\n"].concat();
        assert!(occ(&h, 1000, Some(101), 152, Read::Text(no_nspid), never).is_err());
        assert_eq!(field(&odd, "PPid:"), Some("1"));
        assert_eq!(field(&odd, "Gid:"), None);
        // which errors are an exit
        let os = |n: i32| std::io::Error::from_raw_os_error(n);
        assert!(exited(&os(2)) && exited(&os(3)));
        assert!(!exited(&os(13)) && !exited(&os(5)));
    }

    /// kill ends the process through its pidfd and returns once it has exited; a pid gone, or now in another
    /// namespace, is done (a process of this test's own: a sleep, in this test's namespace).
    #[cfg(target_os = "linux")]
    #[test]
    fn kill_waits_for_the_exit() {
        let Ok(mut child) = Command::new("sleep").arg("60").spawn() else {
            eprintln!("skipped: no sleep on PATH");
            return;
        };
        let pid = i32::try_from(child.id()).unwrap();
        let pidns = ino(&format!("/proc/{pid}/ns/pid")).unwrap();
        let h = Holder {
            pid1: pid,
            sleep: pid,
            user: 1,
            user2: 2,
            pidns,
            since: now(pid),
        };
        // a holder in another namespace (this inode never matches): done, nothing signalled
        let other = Holder {
            pidns: pidns + 1,
            ..h
        };
        assert_eq!(kill(&other), Ok(()));
        assert!(child.try_wait().unwrap().is_none());
        assert_eq!(kill(&h), Ok(()));
        let s = child.wait().unwrap();
        assert_eq!(std::os::unix::process::ExitStatusExt::signal(&s), Some(9));
    }

    /// msb network review 3, finding 2: a record whose pid and namespace inode match a live process of the caller's,
    /// but whose boot id or start time do not, is a holder that is gone: confirmed without a signal, never joined, its
    /// record removed. A v0.12.0 record of it, with no VM's name to tell it by, is neither (review 4, finding 1).
    #[cfg(target_os = "linux")]
    #[test]
    fn a_stale_record_is_never_signalled() {
        let Ok(mut child) = Command::new("sleep").arg("60").spawn() else {
            eprintln!("skipped: no sleep on PATH");
            return;
        };
        let pid = i32::try_from(child.id()).unwrap();
        let pidns = ino(&format!("/proc/{pid}/ns/pid")).unwrap();
        let Since::Boot { boot, start } = now(pid) else {
            unreachable!()
        };
        let h = Holder {
            pid1: pid,
            sleep: pid,
            user: 1,
            user2: 2,
            pidns,
            since: Since::Boot { boot, start },
        };
        let other_boot = Holder {
            since: Since::Boot {
                boot: boot ^ 1,
                start,
            },
            ..h
        };
        let reused = Holder {
            since: Since::Boot {
                boot,
                start: start + 1,
            },
            ..h
        };
        for stale in [other_boot, reused] {
            assert_eq!(there_now(&stale), Ok(false), "{stale:?}");
            assert!(attach(&stale).unwrap().is_none(), "{stale:?}");
            assert_eq!(occupants(&stale), Ok(vec![]), "{stale:?}");
            assert_eq!(kill(&stale), Ok(()), "{stale:?}");
            assert!(child.try_wait().unwrap().is_none(), "{stale:?} was signalled");
        }
        // from a record: removed, nothing signalled
        let d = scratch("stale");
        let rec = d.join("helpers-holder");
        for stale in [other_boot, reused] {
            fs::write(&rec, stale.line()).unwrap();
            assert_eq!(end_recorded(&rec), Ok(()));
            assert!(!rec.exists() && child.try_wait().unwrap().is_none());
        }
        // a v0.12.0 record of the live process (msb network review 4, finding 1): nothing tells whether it is the
        // holder, so it is neither gone nor signalled, and the record stays, saying how to clear it
        let legacy = Holder {
            since: Since::Legacy(None),
            ..h
        };
        fs::write(&rec, legacy.line()).unwrap();
        assert_eq!(read_record(&rec), Ok(Record::Holder(legacy)));
        let e = end_recorded(&rec).unwrap_err();
        assert!(e.contains("remove the record by hand"), "{e}");
        assert!(rec.exists() && child.try_wait().unwrap().is_none());
        // the live holder of its record, ended
        assert_eq!(kill(&h), Ok(()));
        let s = child.wait().unwrap();
        assert_eq!(std::os::unix::process::ExitStatusExt::signal(&s), Some(9));
        let _ = fs::remove_dir_all(&d);
    }

    /// msb network review 3, finding 4: an empty record (an earlier pot killed between creating it and writing it) is
    /// none: no helper can have joined it, so `after` and `cleanup` remove it and go on, never stuck at 75 or 1.
    /// Anything else that is not a record is still kept.
    #[test]
    fn an_empty_record_is_none() {
        let d = scratch("empty");
        let rec = d.join("helpers-holder");
        fs::write(&rec, "").unwrap();
        assert_eq!(read_record(&rec), Ok(Record::Empty));
        assert_eq!(end_recorded(&rec), Ok(()));
        assert!(!rec.exists());
        assert_eq!(read_record(&rec), Ok(Record::None));
        fs::write(&rec, "12 13\n").unwrap();
        assert_eq!(read_record(&rec), Ok(Record::Other));
        assert!(end_recorded(&rec).is_err() && rec.exists());
        let _ = fs::remove_dir_all(&d);
    }

    /// A folder of this test's own for records.
    fn scratch(tag: &str) -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!("pot-msb-holder-{tag}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir(&d).unwrap();
        d
    }

    /// msb network review 2, findings 3 and 5: the helpers' teardown, from their record. None recorded: done. A record
    /// that is not a holder's: kept, saying what to do. A holder confirmed gone is never signalled and its record goes:
    /// its pid exited, runs in another PID namespace (one of the caller's that took the pid again), or is another
    /// user's (whose namespace can't be read, so it can't be the caller's holder).
    #[cfg(target_os = "linux")]
    #[test]
    fn the_helpers_teardown() {
        let d = scratch("teardown");
        let rec = d.join("helpers-holder");
        assert_eq!(end_recorded(&rec), Ok(()));
        fs::write(&rec, "1 2 3\n").unwrap();
        let e = end_recorded(&rec).unwrap_err();
        assert!(
            e.contains("is not a holder's record") && e.contains("remove it"),
            "{e}"
        );
        assert!(rec.exists());
        // exited
        let mut done = Command::new("true").spawn().unwrap();
        let gone = i32::try_from(done.id()).unwrap();
        let gone_since = now(gone);
        done.wait().unwrap();
        let h = |pid1: i32, pidns: u64| Holder {
            pid1,
            sleep: pid1,
            user: 1,
            user2: 1,
            pidns,
            since: now(pid1),
        };
        fs::write(
            &rec,
            Holder {
                since: gone_since,
                ..h(i32::try_from(std::process::id()).unwrap(), 7)
            }
            .line()
            .replacen(&std::process::id().to_string(), &gone.to_string(), 2),
        )
        .unwrap();
        assert_eq!(end_recorded(&rec), Ok(()));
        assert!(!rec.exists());
        // the caller's own process in another namespace: not signalled
        let Ok(mut sleep) = Command::new("sleep").arg("60").spawn() else {
            eprintln!("skipped: no sleep on PATH");
            return;
        };
        let pid = i32::try_from(sleep.id()).unwrap();
        let ns = ino(&format!("/proc/{pid}/ns/pid")).unwrap();
        fs::write(&rec, h(pid, ns + 1).line()).unwrap();
        assert_eq!(end_recorded(&rec), Ok(()));
        assert!(!rec.exists() && sleep.try_wait().unwrap().is_none());
        // another user's (kthreadd, root's, where this test can see it): its namespace can't be read
        let me = rustix::process::getuid().as_raw();
        if fs::metadata("/proc/2").is_ok_and(|m| m.uid() != me) {
            fs::write(
                &rec,
                Holder {
                    pid1: 2,
                    sleep: 2,
                    ..h(pid, ns)
                }
                .line(),
            )
            .unwrap();
            assert_eq!(end_recorded(&rec), Ok(()));
            assert!(!rec.exists());
        }
        // the caller's, in its namespace: ended, confirmed, the record removed
        fs::write(&rec, h(pid, ns).line()).unwrap();
        assert_eq!(end_recorded(&rec), Ok(()));
        assert!(!rec.exists());
        let s = sleep.wait().unwrap();
        assert_eq!(std::os::unix::process::ExitStatusExt::signal(&s), Some(9));
        let _ = fs::remove_dir_all(&d);
    }

    /// bubblewrap for the tests that start a real holder: `POT_TEST_BWRAP`, or `bwrap` on PATH; None skips them.
    /// A bubblewrap that can make a holder's namespaces here: a build sandbox (CI's, say) may give it no user or
    /// network namespace, and the tests that start a holder then skip.
    fn bwrap() -> Option<String> {
        let bw = std::env::var("POT_TEST_BWRAP").ok().or_else(|| {
            std::env::var_os("PATH").and_then(|p| {
                std::env::split_paths(&p)
                    .map(|d| d.join("bwrap"))
                    .find(|b| b.is_file())
                    .map(|b| b.to_string_lossy().into_owned())
            })
        })?;
        let ok = Command::new(&bw)
            .args([
                "--unshare-user",
                "--unshare-pid",
                "--unshare-net",
                "--dev-bind",
                "/",
                "/",
                "--proc",
                "/proc",
                "--",
            ])
            .arg(on_path("true"))
            .env_clear()
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .is_ok_and(|s| s.success());
        if !ok {
            eprintln!("bwrap can't make a holder's namespaces here");
        }
        ok.then_some(bw)
    }

    fn on_path(name: &str) -> String {
        let p = std::env::var_os("PATH").unwrap_or_default();
        std::env::split_paths(&p)
            .map(|d| d.join(name))
            .find(|b| b.is_file())
            .map_or_else(|| name.to_string(), |b| b.to_string_lossy().into_owned())
    }

    fn confine(bwrap: String) -> crate::confine::Confine {
        crate::confine::Confine {
            bwrap,
            msb: String::new(),
            closure: vec![],
            cacert: String::new(),
            kvm: String::new(),
        }
    }

    /// msb network review 2, finding 2: the helpers' holder is recorded before anything can join it (its namespaces
    /// are only reached through [`Helpers`], which exists once the record is written); a record that can't be written
    /// is an error, and the holder is gone then. Then a helper's descendant that left its session and was orphaned
    /// (reparented to the holder's PID 1), ignoring SIGTERM, is gone once the holder is ended, and so is the record
    /// (findings 3 and 4).
    #[test]
    fn the_helpers_holder_is_recorded_first_and_takes_every_descendant() {
        let Some(bw) = bwrap() else {
            eprintln!("skipped: no bwrap that can make namespaces (POT_TEST_BWRAP, or on PATH)");
            return;
        };
        let conf = confine(bw);
        let argv = conf.helpers_holder_argv(&on_path("sleep"), 120);
        let dir = scratch("helpers");
        // a folder where the record goes: refused, and the holder ended
        let rec = dir.join("helpers-holder");
        fs::create_dir(&rec).unwrap();
        let e = Helpers::start(&argv, &rec).err().unwrap();
        assert!(e.contains("helpers-holder"), "{e}");
        fs::remove_dir(&rec).unwrap();
        let mut held = Helpers::start(&argv, &rec).unwrap();
        let h = held.holder;
        assert_eq!(fs::read_to_string(&rec).unwrap(), h.line());
        assert_ne!(Some(h.pidns), ino("/proc/self/ns/pid"));
        assert_eq!(h.user, h.user2);
        // a helper that plants a descendant in a session of its own, orphaned, ignoring SIGTERM
        let script = format!(
            "trap '' TERM; {setsid} -f {sleep} 119 </dev/null >/dev/null 2>&1; exec {sleep} 118",
            setsid = on_path("setsid"),
            sleep = on_path("sleep")
        );
        let mut helper = Command::new(&conf.bwrap)
            .args(&conf.in_helpers(held.ns().unwrap(), &dir, &["/bin/sh".into(), "-c".into(), script])[1..])
            .stdin(Stdio::null())
            .spawn()
            .unwrap();
        let mine = |pidns: u64| -> Vec<i32> {
            fs::read_dir("/proc")
                .unwrap()
                .flatten()
                .filter_map(|e| e.file_name().to_str()?.parse::<i32>().ok())
                .filter(|p| *p != h.pid1 && *p != h.sleep && ino(&format!("/proc/{p}/ns/pid")) == Some(pidns))
                .collect()
        };
        let start = Instant::now();
        while mine(h.pidns).len() < 2 {
            assert!(
                start.elapsed() < Duration::from_secs(5),
                "the helper and its orphan"
            );
            std::thread::sleep(Duration::from_millis(20));
        }
        let left = mine(h.pidns);
        assert!(
            left.iter().any(|p| {
                fs::read_to_string(format!("/proc/{p}/status"))
                    .is_ok_and(|s| field(s.as_bytes(), "PPid:") == Some(&h.pid1.to_string()))
            }),
            "no orphan: {left:?}"
        );
        // sealed: no more helpers, its descriptors closed; ending it needs none
        held.seal();
        assert!(held.ns().is_err());
        assert_eq!(held.end(), Ok(()));
        assert!(!rec.exists());
        for p in left {
            assert!(
                !Path::new(&format!("/proc/{p}")).exists(),
                "{p} outlived the holder"
            );
        }
        let _ = helper.wait();
        let _ = fs::remove_dir_all(&dir);
    }

    /// The record: seven fields, the boot id and PID 1's start time last (msb network review 3, finding 2); a record
    /// of v0.12.0's, five, still reads, told by the run's VM name once given it (review 4, finding 1), and is written
    /// back as it was.
    #[cfg(target_os = "linux")]
    #[test]
    fn the_record_reads_back_strictly() {
        let h = Holder {
            pid1: 2_884_255,
            sleep: 2_884_257,
            user: 4_026_533_603,
            user2: 4_026_533_668,
            pidns: 4_026_533_607,
            since: Since::Boot {
                boot: 0x0f1e_2d3c_4b5a_6978_8796_a5b4_c3d2_e1f0,
                start: 81_234_567,
            },
        };
        assert_eq!(
            h.line(),
            "2884255 2884257 4026533603 4026533668 4026533607 0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0 81234567\n"
        );
        assert_eq!(Holder::parse(&h.line()), Some(h));
        let old = "2884255 2884257 4026533603 4026533668 4026533607\n";
        let legacy = Holder::parse(old).unwrap();
        assert_eq!(legacy.since, Since::Legacy(None));
        assert_eq!(legacy.line(), old);
        // told by the run's VM name, once it is one; a record of this pot's is unchanged
        let named = legacy.of_vm("pot-7446-0000abcd");
        assert_eq!(named.since, Since::Legacy(VmName::new("pot-7446-0000abcd")));
        assert!(VmName::new("pot-7446-0000abcd").is_some() && VmName::new("../x").is_none());
        assert_eq!(named.line(), old);
        assert_eq!(legacy.of_vm("not a name").since, Since::Legacy(None));
        assert_eq!(h.of_vm("pot-7446-0000abcd"), h);
        // this boot's id reads back
        let boot = boot_id().unwrap();
        assert_eq!(parse_uuid(&uuid(boot)), Some(boot));
        for bad in [
            "",
            "1 2 3 4 5\n",
            "12 13 3 4 5",
            "12 13 3 4\n",
            "12 13 3 4 5 6\n",
            "12 -13 3 4 5\n",
            "12 13 3 4 x\n",
            "12  13 3 4 5\n",
            "99999999999 13 3 4 5\n",
            "12 13 3 4 5 0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0\n",
            "12 13 3 4 5 0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0 x\n",
            "12 13 3 4 5 0F1E2D3C-4B5A-6978-8796-A5B4C3D2E1F0 7\n",
            "12 13 3 4 5 0f1e2d3c4b5a69788796a5b4c3d2e1f0 7\n",
            "12 13 3 4 5 0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f 7\n",
            "12 13 3 4 5 0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0 7 8\n",
        ] {
            assert_eq!(Holder::parse(bad), None, "{bad:?}");
        }
    }

    /// A process's start time, past a name with spaces and parentheses.
    #[cfg(target_os = "linux")]
    #[test]
    fn a_start_time_is_field_22() {
        let stat = b"4242 (a) b (c) S 1 4242 4242 0 -1 4194560 100 0 0 0 0 0 0 0 20 0 1 0 987654 1000 10 1\n";
        assert_eq!(started(stat), Some(987_654));
        assert_eq!(started(b"4242 (x) S 1\n"), None);
        let me = fs::read("/proc/self/stat").unwrap();
        assert!(started(&me).is_some());
    }

    /// msb network review 4, finding 1: a holder's PID 1 is told by its command line, bubblewrap's arguments naming the
    /// run's VM, and the inner bubblewrap the same program: today's argv is v0.12.0's.
    #[test]
    fn a_holders_command_line_names_its_vm() {
        let argv = confine("/nix/store/x-bubblewrap/bin/bwrap".into()).holder_argv(
            "pot-7446-0000abcd",
            &["/nix/store/y-base".into()],
            "/nix/store/z-coreutils/bin/sleep",
            120,
        );
        let cmd = |a: &[String]| a.iter().flat_map(|x| x.bytes().chain([0])).collect::<Vec<u8>>();
        let line = cmd(&argv);
        assert!(is_holder_cmdline(&line, b"pot-7446-0000abcd"));
        assert!(!is_holder_cmdline(&line, b"pot-7446-0000abce"));
        assert!(!is_holder_cmdline(&line[..line.len() - 1], b"pot-7446-0000abcd"));
        let mut other = argv.clone();
        other[20] = "/nix/store/w-other/bin/bwrap".into();
        assert!(!is_holder_cmdline(&cmd(&other), b"pot-7446-0000abcd"));
        assert!(!is_holder_cmdline(&cmd(&argv[..20]), b"pot-7446-0000abcd"));
        assert!(!is_holder_cmdline(b"sleep\x0060\x00", b"pot-7446-0000abcd"));
    }

    /// msb network review 4, finding 5: with a pidfd in hand, a `/proc` entry that is not there is an exit only once the
    /// pidfd reports it: a live process a `/proc` hides is not gone (here a `/proc` of the test's own, with nothing in
    /// it). Exited (not yet reaped), it is.
    #[cfg(target_os = "linux")]
    #[test]
    fn a_hidden_process_is_not_gone() {
        let Ok(mut child) = Command::new("sleep").arg("60").spawn() else {
            eprintln!("skipped: no sleep on PATH");
            return;
        };
        let d = scratch("hidden");
        let pid = i32::try_from(child.id()).unwrap();
        let fd = pidfd_open(rustix::process::Pid::from_raw(pid).unwrap(), PidfdFlags::empty()).unwrap();
        let proc = d.to_string_lossy().into_owned();
        let user = ino(&format!("/proc/{pid}/ns/user")).unwrap();
        let mut h = Holder {
            pid1: pid,
            sleep: pid,
            user,
            user2: user,
            pidns: ino(&format!("/proc/{pid}/ns/pid")).unwrap(),
            since: now(pid),
        };
        let live = there(&h, &fd, &proc);
        // its namespace there, its stat not: the same
        fs::create_dir_all(d.join(format!("{pid}/ns"))).unwrap();
        fs::write(d.join(format!("{pid}/ns/pid")), "").unwrap();
        h.pidns = ino(&d.join(format!("{pid}/ns/pid")).to_string_lossy()).unwrap();
        let no_stat = there(&h, &fd, &proc);
        let legacy = there(
            &Holder {
                since: Since::Legacy(VmName::new("pot-7446-0000abcd")),
                ..h
            },
            &fd,
            &proc,
        );
        pidfd_send_signal(&fd, rustix::process::Signal::KILL).unwrap();
        let t = Instant::now();
        while !exited_fd(&fd).unwrap() {
            assert!(t.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(10));
        }
        let dead = (
            there(&h, &fd, &proc),
            there(&Holder { pidns: 1, ..h }, &fd, &proc),
        );
        let _ = child.wait();
        let _ = fs::remove_dir_all(&d);
        let e = live.unwrap_err();
        assert!(e.contains("has not exited") && e.contains("can't be told"), "{e}");
        assert!(no_stat.unwrap_err().contains("has not exited"));
        assert!(legacy.unwrap_err().contains("remove the record by hand"));
        assert_eq!(dead, (Ok(false), Ok(false)));
    }

    /// A pid that is not the recorded holder is not joined, and has no machine (this test's own process: another PID
    /// namespace's inode).
    #[cfg(target_os = "linux")]
    #[test]
    fn a_holder_that_is_gone_is_not_joined() {
        let me = i32::try_from(std::process::id()).unwrap();
        let h = Holder {
            pid1: me,
            sleep: me,
            user: 1,
            user2: 2,
            pidns: 3,
            since: now(me),
        };
        assert!(machines(&h, "pot-7446-dead001f").is_empty());
        // the pid runs in another PID namespace (this test's): the holder is confirmed gone, not joined
        assert!(attach(&h).unwrap().is_none());
        let e = join(&h).err().unwrap();
        assert!(e.contains("is not the run's"), "{e}");
    }

    /// A holder this test started, ended when the test ends (a failed assertion included): SIGKILL to its PID 1, which
    /// takes the namespace with it, and bubblewrap's host process reaped.
    struct Started(Holder, Child);
    impl Drop for Started {
        fn drop(&mut self) {
            let _ = kill_pid1(self.0.pid1, None);
            let _ = self.1.kill();
            let _ = self.1.wait();
        }
    }

    /// msb network review 4, finding 1: a v0.12.0 record's time is no evidence (Linux moves `btime` when the wall clock
    /// is set): a live holder of the run is its holder whatever its record's time says.
    #[test]
    fn a_live_legacy_holder_is_found_whatever_its_time() {
        let Some(bw) = bwrap() else {
            eprintln!("skipped: no bwrap that can make namespaces (POT_TEST_BWRAP, or on PATH)");
            return;
        };
        let name = "pot-7446-0000abcd";
        let argv = confine(bw).holder_argv(name, &["/nix/store".into()], &on_path("sleep"), 120);
        let (real, outer) = start(&argv, Nest::Vm).unwrap();
        let held = Started(real, outer);
        let past = Holder {
            since: Since::Legacy(VmName::new(name)),
            ..held.0
        };
        assert_eq!(there_now(&past), Ok(true), "a live holder taken as gone");
        // another run's name, or none: can't be told, never gone
        for other in [VmName::new("pot-7446-0000abce"), None] {
            let h = Holder {
                since: Since::Legacy(other),
                ..held.0
            };
            assert!(there_now(&h).is_err() && attach(&h).is_err() && kill(&h).is_err());
        }
        assert!(occupants(&past).unwrap().is_empty());
        assert!(attach(&past).unwrap().is_some());
        drop(held);
    }

    /// A holder this test started and may end itself, signalled only through PID 1's pidfd (its pid may be reaped and
    /// taken again by then): on drop SIGKILL through it, bubblewrap's host process continued (a test may stop it) and
    /// reaped. The guard exists before the pidfd is opened, so a panic at any step ends the holder: without a pidfd,
    /// through [`kill`], which signals PID 1 only while it is still this holder.
    #[cfg(target_os = "linux")]
    struct Exiting {
        h: Holder,
        fd: Option<OwnedFd>,
        outer: Child,
    }
    #[cfg(target_os = "linux")]
    impl Exiting {
        fn start() -> Option<Self> {
            let Some(bw) = bwrap() else {
                eprintln!("skipped: no bwrap that can make namespaces (POT_TEST_BWRAP, or on PATH)");
                return None;
            };
            let argv = confine(bw).holder_argv(
                "pot-7446-0000abcd",
                &["/nix/store".into()],
                &on_path("sleep"),
                120,
            );
            let (h, outer) = start(&argv, Nest::Vm).unwrap();
            let mut x = Self { h, fd: None, outer };
            x.fd = Some(
                pidfd_open(
                    rustix::process::Pid::from_raw(x.h.pid1).unwrap(),
                    PidfdFlags::empty(),
                )
                .unwrap(),
            );
            Some(x)
        }
        /// PID 1's pidfd.
        fn fd(&self) -> &OwnedFd {
            self.fd.as_ref().unwrap()
        }
        /// SIG to bubblewrap's host process, a child of this test's not yet reaped (so its pid is still its own).
        fn outer(&self, sig: rustix::process::Signal) -> rustix::io::Result<()> {
            let pid = rustix::process::Pid::from_raw(i32::try_from(self.outer.id()).unwrap()).unwrap();
            rustix::process::kill_process(pid, sig)
        }
    }
    #[cfg(target_os = "linux")]
    impl Drop for Exiting {
        fn drop(&mut self) {
            match &self.fd {
                Some(fd) => {
                    let _ = pidfd_send_signal(fd, rustix::process::Signal::KILL);
                }
                None => {
                    let _ = kill(&self.h);
                }
            }
            if let Ok(None) = self.outer.try_wait() {
                let _ = self.outer(rustix::process::Signal::CONT);
            }
            let _ = self.outer.kill();
            let _ = self.outer.wait();
        }
    }

    /// `after` caught a holder exiting (`after_recovers_when_the_holder_died` in tests/vm.rs failed once so): PID 1
    /// killed, its exit not yet reaped by bubblewrap's host process (stopped here, so PID 1 stays a zombie), its sleep
    /// gone. Its pid, namespace and start time still match, so [`there`] holds, and it can't be joined; but its pidfd
    /// reports the exit, so it is confirmed gone, never kept as one that could not be joined.
    #[cfg(target_os = "linux")]
    #[test]
    fn a_holder_caught_exiting_is_gone() {
        let Some(x) = Exiting::start() else { return };
        x.outer(rustix::process::Signal::STOP).unwrap();
        pidfd_send_signal(x.fd(), rustix::process::Signal::KILL).unwrap();
        let t = Instant::now();
        while !exited_fd(x.fd()).unwrap() {
            assert!(t.elapsed() < Duration::from_secs(10), "PID 1 did not exit");
            std::thread::sleep(Duration::from_millis(10));
        }
        let caught = (
            there(&x.h, x.fd(), "/proc"),
            join(&x.h).is_err(),
            attach(&x.h).map(|j| j.is_some()),
        );
        drop(x);
        assert_eq!((caught.0, caught.1), (Ok(true), true), "not caught exiting");
        assert_eq!(
            caught.2,
            Ok(false),
            "a holder that has exited was not taken as gone"
        );
    }

    /// A holder that can't be joined (here a record whose sleep's user namespace is not the one there) while its PID 1
    /// runs is kept (`Err`), never taken as gone; once PID 1 exits while `attach` waits for it, it is gone. The wait is
    /// [`attach_waiting`]'s, its hook called only once the holder was found there and could not be joined: the first
    /// with a short wait, which PID 1 outlasts; the second sends the kill 300 ms into its wait, so `attach` can return
    /// only after it, through the wait.
    #[cfg(target_os = "linux")]
    #[test]
    fn a_holder_that_cant_be_joined_is_gone_only_once_it_exits() {
        const DELAY: Duration = Duration::from_millis(300);
        let Some(x) = Exiting::start() else { return };
        let odd = Holder { user2: 1, ..x.h };
        let mut waited = false;
        let t = Instant::now();
        let kept = attach_waiting(&odd, DELAY, || waited = true).map(|j| j.is_some());
        let kept_for = t.elapsed();
        let ran = !exited_fd(x.fd()).unwrap();
        // PID 1 ends a moment into the wait
        let fd = x.fd().try_clone().unwrap();
        let mut later = None;
        let t = Instant::now();
        let ended = attach_waiting(&odd, EXITING, || {
            later = Some(std::thread::spawn(move || {
                std::thread::sleep(DELAY);
                pidfd_send_signal(&fd, rustix::process::Signal::KILL)
            }));
        })
        .map(|j| j.is_some());
        let ended_after = t.elapsed();
        let sent = later.map(|l| l.join().unwrap());
        drop(x);
        assert!(waited, "the first attach did not wait");
        assert!(kept_for >= DELAY, "the first attach waited {kept_for:?}");
        assert!(ran, "PID 1 ended before it was killed");
        let e = kept.unwrap_err();
        assert!(e.contains("is not the run's"), "{e}");
        assert_eq!(sent, Some(Ok(())), "the second attach did not wait");
        assert!(
            ended_after >= DELAY,
            "the second attach returned after {ended_after:?}"
        );
        assert_eq!(
            ended,
            Ok(false),
            "a holder whose PID 1 exited was not taken as gone"
        );
    }

    /// msb network review 4, finding 1: a live process of the caller's at a v0.12.0 record's pid, in its namespace, but
    /// not the run's holder, is never signalled, whatever the record's time says; nor is it taken as gone.
    #[cfg(target_os = "linux")]
    #[test]
    fn a_legacy_record_never_signals_a_process_that_only_shares_its_pid() {
        let Ok(mut child) = Command::new("sleep").arg("60").spawn() else {
            eprintln!("skipped: no sleep on PATH");
            return;
        };
        let pid = i32::try_from(child.id()).unwrap();
        let user = ino(&format!("/proc/{pid}/ns/user")).unwrap();
        let fake = Holder {
            pid1: pid,
            sleep: pid,
            user,
            user2: user,
            pidns: ino(&format!("/proc/{pid}/ns/pid")).unwrap(),
            since: Since::Legacy(VmName::new("pot-7446-0000abcd")),
        };
        let told = (
            there_now(&fake),
            attach(&fake).is_err(),
            occupants(&fake).is_err(),
            kill(&fake).is_err(),
        );
        let alive = child.try_wait().unwrap().is_none();
        let _ = child.kill();
        let _ = child.wait();
        assert!(alive, "a process that only shares the pid was signalled");
        assert!(told.0.is_err() && told.1 && told.2 && told.3, "{told:?}");
    }
}
