//! The run's holder: the PID namespace every msb process of the run's VM shares (confine.rs, [`Confine::holder_argv`]).
//!
//! `msb/holder` records it: PID 1's host pid, the sleep's, and the inode of each namespace (the holder's user
//! namespace, the inner one, the PID namespace), so a later `after` or `cleanup` joins it only while it is the same
//! holder, never a process that took a pid again.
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

use pot_backend::files::{read_own, write_new};

use crate::confine::Ns;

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
}

impl Holder {
    /// `msb/holder`'s text.
    pub fn line(&self) -> String {
        format!(
            "{} {} {} {} {}\n",
            self.pid1, self.sleep, self.user, self.user2, self.pidns
        )
    }

    /// [`Holder::line`] read back, strictly: five numbers, the pids past 1.
    pub fn parse(s: &str) -> Option<Holder> {
        let f: Vec<&str> = s.strip_suffix('\n')?.split(' ').collect();
        let [pid1, sleep, user, user2, pidns] = f.as_slice() else {
            return None;
        };
        let num = |x: &str| {
            (!x.is_empty() && x.bytes().all(|b| b.is_ascii_digit()))
                .then(|| x.parse::<u64>().ok())
                .flatten()
        };
        let pid = |x: &str| num(x).and_then(|n| i32::try_from(n).ok()).filter(|p| *p > 1);
        Some(Holder {
            pid1: pid(pid1)?,
            sleep: pid(sleep)?,
            user: num(user)?,
            user2: num(user2)?,
            pidns: num(pidns)?,
        })
    }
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
/// 1): it may be running still, so nothing replaces it or its record.
pub fn attach(h: &Holder) -> Result<Option<Joined>, String> {
    let Some(pid) = rustix::process::Pid::from_raw(h.pid1) else {
        return Ok(None);
    };
    let fd = match rustix::process::pidfd_open(pid, rustix::process::PidfdFlags::empty()) {
        Ok(fd) => fd,
        Err(rustix::io::Errno::SRCH) => return Ok(None),
        Err(e) => return Err(format!("pid {}: {e}", h.pid1)),
    };
    // with the pidfd held, the pid is PID 1's or no one's
    if !there(h.pid1, h.pidns)? {
        return Ok(None);
    }
    let joined = join(h)?;
    drop(fd);
    Ok(Some(joined))
}

/// Join a running holder: its three namespaces, each checked against the record.
pub fn join(h: &Holder) -> Result<Joined, String> {
    Ok(Joined {
        user: open_ns(h.pid1, "user", h.user)?,
        user2: open_ns(h.sleep, "user", h.user2)?,
        pid: open_ns(h.pid1, "pid", h.pidns)?,
    })
}

/// Whether PID 1 at PID1 is the recorded holder's, whose PID namespace is PIDNS: `false` when it has exited, runs in
/// another namespace (a process of the caller's that took the pid again), or is another user's. A holder is the
/// caller's and dumpable, so its namespace can be read: one that can't, whose `/proc/PID` belongs to another uid
/// (`ENOENT` with `hidepid=2`), is not it (msb network review 2, finding 5: an unrelated process that took the pid,
/// root's say, never keeps a teardown pending). `Err` when neither can be established.
fn there(pid1: i32, pidns: u64) -> Result<bool, String> {
    match probe(&format!("/proc/{pid1}/ns/pid")) {
        Probe::Gone => Ok(false),
        Probe::Is(n) => Ok(n == pidns),
        Probe::Unknown(e) => match fs::metadata(format!("/proc/{pid1}")) {
            Ok(m) if m.uid() != rustix::process::getuid().as_raw() => Ok(false),
            Err(x) if exited(&x) => Ok(false),
            _ => Err(e),
        },
    }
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
    let start = Instant::now();
    loop {
        if let Some(h) = found(child.id(), nest) {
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

/// The holder under bubblewrap's host process OUTER, once its sleep runs (for the VM's, in an inner user namespace).
fn found(outer: u32, nest: Nest) -> Option<Holder> {
    let pid1 = *children(outer).first()?;
    if nest == Nest::Helpers {
        let sleep = *children(pid1).first()?;
        let user = ino(&format!("/proc/{pid1}/ns/user"))?;
        let pidns = ino(&format!("/proc/{pid1}/ns/pid"))?;
        // bubblewrap has made the namespaces and execed the sleep (it is no longer bubblewrap's fork)
        let mine = fs::read_link(format!("/proc/{pid1}/exe")).ok()?;
        let made = user != ino("/proc/self/ns/user")? && pidns != ino("/proc/self/ns/pid")?;
        return (made
            && fs::read_link(format!("/proc/{sleep}/exe")).ok()? != mine
            && ino(&format!("/proc/{sleep}/ns/user")) == Some(user)
            && ino(&format!("/proc/{sleep}/ns/pid")) == Some(pidns))
        .then_some(Holder {
            pid1: i32::try_from(pid1).ok()?,
            sleep: i32::try_from(sleep).ok()?,
            user,
            user2: user,
            pidns,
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
    (user2 != user && !is_bwrap && ino(&format!("/proc/{sleep}/ns/pid")) == Some(pidns)).then_some(Holder {
        pid1: i32::try_from(pid1).ok()?,
        sleep: i32::try_from(sleep).ok()?,
        user,
        user2,
        pidns,
    })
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
        Err(e) => Read::Unknown(format!("{path}: {e}")),
    }
}

/// The processes in the holder's PID namespace that are not the holder's own (PID 1, the inner bubblewrap, the
/// sleep): a machine of the VM, whatever its name, or an msb client. Empty when the holder is confirmed gone (the
/// kernel ended everything in its namespace with it). `Err` on any inspection failure (review round 5, finding 1):
/// the holder may be ended only on `Ok` of none.
pub fn occupants(h: &Holder) -> Result<Vec<i32>, String> {
    if !there(h.pid1, h.pidns)? {
        return Ok(vec![]);
    }
    let inner = match read(&format!("/proc/{}/status", h.sleep)) {
        Read::Text(t) => field(&t, "PPid:").and_then(|v| v.parse::<i32>().ok()),
        Read::Gone => None,
        Read::Unknown(e) => return Err(e),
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

/// Whose a process is, as far as `occupants` needs: the caller's, another user's, gone, or not told.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Owner {
    Caller,
    Other,
    Gone,
    Unknown(String),
}

/// Whose PID is, without reading anything in its `/proc` directory (msb network review 2, the lead's follow-up:
/// `hidepid=1` lets another user's `/proc/PID` be listed and its owner seen, never its `status`). A directory of UID's
/// is the caller's. Any other is another user's process, or one of the caller's that is not dumpable (its directory
/// shows as root's): a signal 0, which sends nothing, tells them apart (`EPERM`: no uid of the caller's).
fn owner(pid: i32, uid: u32) -> Owner {
    match fs::metadata(format!("/proc/{pid}")) {
        Ok(m) if m.uid() == uid => return Owner::Caller,
        Err(e) if exited(&e) => return Owner::Gone,
        _ => {}
    }
    let Some(p) = rustix::process::Pid::from_raw(pid) else {
        return Owner::Gone;
    };
    match rustix::process::test_kill_process(p) {
        Ok(()) => Owner::Caller,
        Err(rustix::io::Errno::SRCH) => Owner::Gone,
        Err(rustix::io::Errno::PERM) => Owner::Other,
        Err(e) => Owner::Unknown(format!("pid {pid}: {e}")),
    }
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
        Owner::Other | Owner::Gone => return Ok(false),
        Owner::Unknown(e) => return Err(e),
    }
    let t = match status() {
        Read::Text(t) => t,
        Read::Gone => return Ok(false),
        Read::Unknown(e) => return Err(e),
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
    kill_pid1(h.pid1, Some(h.pidns))
}

fn kill_pid1(pid1: i32, pidns: Option<u64>) -> Result<(), String> {
    use rustix::event::{PollFd, PollFlags, Timespec, poll};
    let Some(pid) = rustix::process::Pid::from_raw(pid1) else {
        return Ok(());
    };
    let fd = match rustix::process::pidfd_open(pid, rustix::process::PidfdFlags::empty()) {
        Ok(fd) => fd,
        Err(rustix::io::Errno::SRCH) => return Ok(()),
        Err(e) => return Err(format!("the holder (pid {pid1}): {e}")),
    };
    // checked with the pidfd open: the pid can't be another process's while we hold it
    if let Some(n) = pidns {
        if !there(pid1, n)? {
            return Ok(());
        }
    }
    match rustix::process::pidfd_send_signal(&fd, rustix::process::Signal::KILL) {
        Ok(()) | Err(rustix::io::Errno::SRCH) => {}
        Err(e) => return Err(format!("the holder (pid {pid1}): SIGKILL: {e}")),
    }
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        let left = deadline.saturating_duration_since(Instant::now());
        let t = Timespec {
            tv_sec: i64::try_from(left.as_secs()).unwrap_or(10),
            tv_nsec: i64::from(left.subsec_nanos()),
        };
        let mut fds = [PollFd::new(&fd, PollFlags::IN)];
        match poll(&mut fds, Some(&t)) {
            Ok(0) => return Err(format!("the holder (pid {pid1}) still runs 10 s after SIGKILL")),
            Ok(_) => return Ok(()),
            Err(rustix::io::Errno::INTR) => {}
            Err(e) => return Err(format!("the holder (pid {pid1}): waiting: {e}")),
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
        let placed = write_new(record, holder.line().as_bytes(), 0o600)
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
pub fn end_recorded(record: &Path) -> Result<(), String> {
    let h = match read_own(record) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
        Err(e) => return Err(format!("{}: {e}", record.display())),
        Ok(b) => String::from_utf8(b)
            .ok()
            .and_then(|t| Holder::parse(&t))
            .ok_or_else(|| {
                format!(
                    "{} is not a holder's record: if no helper of the run's runs, remove it",
                    record.display()
                )
            })?,
    };
    end(&h, record)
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
    use super::*;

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
    #[test]
    fn another_users_process_is_never_read() {
        let h = Holder {
            pid1: 100,
            sleep: 102,
            user: 1,
            user2: 2,
            pidns: 9,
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
        done.wait().unwrap();
        let h = |pid1: i32, pidns: u64| Holder {
            pid1,
            sleep: pid1,
            user: 1,
            user2: 1,
            pidns,
        };
        fs::write(&rec, h(gone, 7).line()).unwrap();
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
            fs::write(&rec, h(2, ns).line()).unwrap();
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
    fn bwrap() -> Option<String> {
        std::env::var("POT_TEST_BWRAP").ok().or_else(|| {
            std::env::var_os("PATH").and_then(|p| {
                std::env::split_paths(&p)
                    .map(|d| d.join("bwrap"))
                    .find(|b| b.is_file())
                    .map(|b| b.to_string_lossy().into_owned())
            })
        })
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
            eprintln!("skipped: no bwrap (POT_TEST_BWRAP, or on PATH)");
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

    #[test]
    fn the_record_reads_back_strictly() {
        let h = Holder {
            pid1: 2_884_255,
            sleep: 2_884_257,
            user: 4_026_533_603,
            user2: 4_026_533_668,
            pidns: 4_026_533_607,
        };
        assert_eq!(Holder::parse(&h.line()), Some(h));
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
        ] {
            assert_eq!(Holder::parse(bad), None, "{bad:?}");
        }
    }

    /// A pid that is not the recorded holder is not joined, and has no machine (this test's own process: another PID
    /// namespace's inode).
    #[test]
    fn a_holder_that_is_gone_is_not_joined() {
        let me = i32::try_from(std::process::id()).unwrap();
        let h = Holder {
            pid1: me,
            sleep: me,
            user: 1,
            user2: 2,
            pidns: 3,
        };
        assert!(machines(&h, "pot-7446-dead001f").is_empty());
        // the pid runs in another PID namespace (this test's): the holder is confirmed gone, not joined
        assert!(attach(&h).unwrap().is_none());
        let e = join(&h).err().unwrap();
        assert!(e.contains("is not the run's"), "{e}");
    }
}
