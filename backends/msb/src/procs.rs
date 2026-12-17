//! macOS's process facts and signals, for the helpers' supervisor ([`crate::supervise`]) and the VM's machine
//! ([`crate::machine`]) (lead decisions 5-7). macOS has no PID namespace, no pidfd and no `/proc`: a process is known
//! by its pid and its start time to the microsecond (`proc_pidinfo`'s BSD info), its executable by `proc_pidpath`,
//! both through libproc, and its session by `getsid`. The machine's finder lists only the caller's processes (its
//! effective uid); the helpers' supervisor lists a session's or a group's processes of every user
//! ([`session_members`], [`group_members`], review L3), so that another user's process in one is seen, and never
//! signalled. libproc reads no other user's process (`proc_pidinfo` refuses it): one there that can't be read is
//! taken for another user's ([`Member::mine`] None).
//!
//! Every signal goes through a [`Target`], which refuses 0, 1 (launchd), every negative value, and the caller's own
//! pid, process group and session (msb macOS design review, H1): a parse gone wrong can never become `kill(0)`,
//! `kill(-1)` or the caller's own group.
//!
//! A process's arguments are read from `ps -o args=`, which reads `KERN_PROCARGS2` and prints the arguments alone:
//! its environment is never asked for, read or kept.

use std::path::PathBuf;
use std::process::{Command, Stdio};

use rustix::process::{Pid, Signal};

/// A process or process group that may be signalled: never 0, 1 (launchd), a negative value, or the caller's own pid,
/// group or session.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Target(Pid);

impl Target {
    /// RAW, refused when it is 0, 1, negative, or the caller's own pid, process group or session.
    ///
    /// # Errors
    ///
    /// The refusal, naming RAW and why.
    pub fn new(raw: i32) -> Result<Target, String> {
        if raw <= 1 {
            return Err(format!(
                "pid {raw} is never signalled (0, 1 and negative pids name more than one process)"
            ));
        }
        let me = rustix::process::getpid();
        let own = [
            (Some(me), "this process"),
            (Some(rustix::process::getpgrp()), "this process's group"),
            (rustix::process::getsid(None).ok(), "this process's session"),
        ];
        for (id, what) in own {
            if id.map(Pid::as_raw_nonzero).map(i32::from) == Some(raw) {
                return Err(format!("pid {raw} is {what}: it is never signalled"));
            }
        }
        Pid::from_raw(raw)
            .map(Target)
            .ok_or_else(|| format!("pid {raw} is never signalled"))
    }

    #[must_use]
    #[cfg_attr(not(test), allow(dead_code))]
    pub fn raw(self) -> i32 {
        self.0.as_raw_nonzero().get()
    }
}

/// Signal the process T.
///
/// # Errors
///
/// `kill`'s error (ESRCH: it is gone).
pub fn kill(t: Target, sig: Signal) -> rustix::io::Result<()> {
    rustix::process::kill_process(t.0, sig)
}

/// Signal every process of the group T.
///
/// # Errors
///
/// `killpg`'s error (ESRCH: the group is empty).
pub fn killpg(t: Target, sig: Signal) -> rustix::io::Result<()> {
    rustix::process::kill_process_group(t.0, sig)
}

/// What is known of a live process of the caller's.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Facts {
    pub pid: i32,
    /// Its start time, microseconds since the epoch.
    pub start: u64,
    pub pgid: i32,
    pub sid: i32,
}

/// Whether a process could be read.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Read {
    Facts(Facts),
    /// It is not there (exited, or a zombie: nothing of it can run or be signalled into doing anything).
    Gone,
    /// Another user's: never one of the caller's.
    Other,
    /// There, but libproc refuses to read it (why): another user's, or one of the caller's that exec'd a setuid
    /// program (`/bin/ps`, say) since it was listed. Never signalled; each caller says what it means for it.
    Unread(String),
}

/// The caller's effective uid.
#[must_use]
pub fn uid() -> u32 {
    rustix::process::geteuid().as_raw()
}

/// PID read now, by libproc and `getsid`.
enum Bsd {
    Gone,
    Mine(Facts),
    /// Another user's.
    Other,
    /// There, but libproc can't read it (another user's: libproc reads none of them), why.
    Unread(String),
}

fn bsd(pid: i32) -> Result<Bsd, String> {
    use libproc::libproc::bsd_info::BSDInfo;
    let Some(p) = Pid::from_raw(pid).filter(|_| pid > 1) else {
        return Ok(Bsd::Gone);
    };
    let info = match libproc::libproc::proc_pid::pidinfo::<BSDInfo>(pid, 0) {
        Ok(i) => i,
        Err(e) => {
            return if alive(p)? {
                Ok(Bsd::Unread(format!("pid {pid}: {e}")))
            } else {
                Ok(Bsd::Gone)
            };
        }
    };
    if info.pbi_uid != uid() {
        return Ok(Bsd::Other);
    }
    let sid = match rustix::process::getsid(Some(p)) {
        Ok(s) => s.as_raw_nonzero().get(),
        Err(rustix::io::Errno::SRCH) => return Ok(Bsd::Gone),
        Err(e) => return Err(format!("pid {pid}'s session: {e}")),
    };
    let start = info
        .pbi_start_tvsec
        .saturating_mul(1_000_000)
        .saturating_add(info.pbi_start_tvusec);
    Ok(Bsd::Mine(Facts {
        pid,
        start,
        pgid: i32::try_from(info.pbi_pgid).map_err(|_| format!("pid {pid}'s group {}", info.pbi_pgid))?,
        sid,
    }))
}

/// PID's facts, or why there are none: [`Read::Unread`] when it is there but can't be read, for the caller to judge.
///
/// # Errors
///
/// Its session can't be read, or its group is out of range.
pub fn facts(pid: i32) -> Result<Read, String> {
    Ok(match bsd(pid)? {
        Bsd::Gone => Read::Gone,
        Bsd::Mine(f) => Read::Facts(f),
        Bsd::Other => Read::Other,
        Bsd::Unread(e) => Read::Unread(e),
    })
}

/// A live process of any user's, as the helpers' supervisor reads it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Member {
    pub pid: i32,
    /// Its facts when it is the caller's; None: another user's, or one libproc can't read (never signalled).
    pub mine: Option<Facts>,
}

/// PID read now, whatever its user: None once it is gone (a zombie included).
///
/// # Errors
///
/// Its session can't be read.
pub fn look(pid: i32) -> Result<Option<Member>, String> {
    Ok(match bsd(pid)? {
        Bsd::Gone => None,
        Bsd::Mine(f) => Some(Member { pid, mine: Some(f) }),
        Bsd::Other | Bsd::Unread(_) => Some(Member { pid, mine: None }),
    })
}

/// Whether P is there, as `getsid` sees it (a zombie is not).
fn alive(p: Pid) -> Result<bool, String> {
    match rustix::process::getsid(Some(p)) {
        // EPERM: another user's, in another session (POSIX): there
        Ok(_) | Err(rustix::io::Errno::PERM) => Ok(true),
        Err(rustix::io::Errno::SRCH) => Ok(false),
        Err(e) => Err(format!("pid {}: {e}", p.as_raw_nonzero())),
    }
}

/// The pids of the caller's processes (its effective uid), the caller's own excepted.
///
/// # Errors
///
/// They can't be listed.
pub fn own() -> Result<Vec<i32>, String> {
    let me = std::process::id();
    let pids = libproc::processes::pids_by_type(libproc::processes::ProcFilter::ByUID { uid: uid() })
        .map_err(|e| format!("can't list this user's processes: {e}"))?;
    Ok(pids
        .into_iter()
        .filter(|p| *p != me)
        .filter_map(|p| i32::try_from(p).ok())
        .filter(|p| *p > 1)
        .collect())
}

/// Every live process in session SID, any user's, the caller excepted, read now (review L3): every process listed
/// (`proc_listpids`), its session asked of `getsid`, which answers for any user's.
///
/// # Errors
///
/// The processes can't be listed, or a session can't be read.
pub fn session_members(sid: i32) -> Result<Vec<Member>, String> {
    let me = std::process::id();
    let pids = libproc::processes::pids_by_type(libproc::processes::ProcFilter::All)
        .map_err(|e| format!("can't list the processes: {e}"))?;
    let mut found = vec![];
    for pid in pids
        .into_iter()
        .filter(|p| *p != me)
        .filter_map(|p| i32::try_from(p).ok())
    {
        let Some(p) = Pid::from_raw(pid).filter(|_| pid > 1) else {
            continue;
        };
        match rustix::process::getsid(Some(p)) {
            Ok(s) if s.as_raw_nonzero().get() == sid => {}
            Ok(_) | Err(rustix::io::Errno::SRCH) => continue,
            Err(e) => return Err(format!("pid {pid}'s session: {e}")),
        }
        match look(pid)? {
            // read again: the caller's, still in SID
            Some(m) if m.mine.is_none_or(|f| f.sid == sid) => found.push(m),
            _ => {}
        }
    }
    Ok(found)
}

/// Every live process in process group PGID, any user's, the caller excepted, read now.
///
/// # Errors
///
/// The group can't be listed, or a session can't be read.
pub fn group_members(pgid: i32) -> Result<Vec<Member>, String> {
    let me = std::process::id();
    let Ok(g) = u32::try_from(pgid) else {
        return Ok(vec![]);
    };
    let pids = match libproc::processes::pids_by_type(libproc::processes::ProcFilter::ByProgramGroup {
        pgrpid: g,
    }) {
        Ok(p) => p,
        // no such group: empty
        Err(e) if e.raw_os_error() == Some(rustix::io::Errno::SRCH.raw_os_error()) => return Ok(vec![]),
        Err(e) => return Err(format!("can't list process group {pgid}: {e}")),
    };
    let mut found = vec![];
    for pid in pids
        .into_iter()
        .filter(|p| *p != me)
        .filter_map(|p| i32::try_from(p).ok())
    {
        match look(pid)? {
            Some(m) if m.mine.is_none_or(|f| f.pgid == pgid) => found.push(m),
            _ => {}
        }
    }
    Ok(found)
}

/// PID's executable, its real path (`proc_pidpath`); None once it is gone.
#[must_use]
pub fn exe(pid: i32) -> Option<PathBuf> {
    libproc::libproc::proc_pid::pidpath(pid)
        .ok()
        .map(PathBuf::from)
        .map(|p| std::fs::canonicalize(&p).unwrap_or(p))
}

/// PID's arguments as `ps -ww -o args=` prints them (`KERN_PROCARGS2`'s arguments, never its environment), split at
/// whitespace, NUL-joined as `/proc/PID/cmdline` is; None once it is gone (ps finds no such process).
///
/// # Errors
///
/// ps can't run (`/bin/ps` is setuid root, and a confined process may not run it: a nix build on macOS can't).
pub fn args(pid: i32) -> Result<Option<Vec<u8>>, String> {
    let out = Command::new("/bin/ps")
        .args(["-ww", "-o", "args=", "-p", &pid.to_string()])
        .env_clear()
        .env("LC_ALL", "C")
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
        .map_err(|e| format!("can't run /bin/ps to read pid {pid}'s arguments: {e}"))?;
    if !out.status.success() {
        return Ok(None);
    }
    let text = String::from_utf8_lossy(&out.stdout);
    let words: Vec<&str> = text.split_whitespace().collect();
    Ok((!words.is_empty()).then(|| words.join("\0").into_bytes()))
}

/// Whether `/bin/ps` runs here (a test's question: a nix build on macOS can't run it).
#[cfg(test)]
pub fn ps_runs() -> bool {
    Command::new("/bin/ps")
        .args(["-o", "pid=", "-p", "1"])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .is_ok()
}

/// `kern.bootsessionuuid`: this boot's.
///
/// # Errors
///
/// sysctl can't say, or says something that is not a UUID.
pub fn boot_session() -> Result<String, String> {
    let out = Command::new("/usr/sbin/sysctl")
        .args(["-n", "kern.bootsessionuuid"])
        .env_clear()
        .env("LC_ALL", "C")
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
        .map_err(|e| format!("can't read kern.bootsessionuuid: {e}"))?;
    let t = String::from_utf8_lossy(&out.stdout).trim().to_string();
    if out.status.success() && is_uuid(&t) {
        Ok(t)
    } else {
        Err("can't read kern.bootsessionuuid".into())
    }
}

/// A UUID as sysctl prints one: 8-4-4-4-12 hex digits.
#[must_use]
pub fn is_uuid(s: &str) -> bool {
    let parts: Vec<&str> = s.split('-').collect();
    parts.iter().map(|p| p.len()).eq([8, 4, 4, 4, 12])
        && parts.iter().all(|p| p.bytes().all(|b| b.is_ascii_hexdigit()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::Path;

    #[test]
    fn the_pids_never_signalled() {
        let me = rustix::process::getpid().as_raw_nonzero().get();
        let group = rustix::process::getpgrp().as_raw_nonzero().get();
        let session = rustix::process::getsid(None).unwrap().as_raw_nonzero().get();
        for raw in [0, 1, -1, -2, -me, i32::MIN, me, group, session] {
            assert!(Target::new(raw).is_err(), "{raw}");
        }
        // a pid that is none of those is a target (nothing is signalled here)
        let other = (2..100).find(|p| ![me, group, session].contains(p)).unwrap();
        assert_eq!(Target::new(other).map(Target::raw), Ok(other));
    }

    #[test]
    fn this_process_reads_back() {
        // the test's own child: its facts, its executable, its arguments
        let mut c = Command::new("/bin/sleep").arg("30").spawn().unwrap();
        let pid = i32::try_from(c.id()).unwrap();
        let Read::Facts(f) = facts(pid).unwrap() else {
            panic!("not read")
        };
        assert_eq!(f.pid, pid);
        assert_eq!(
            f.sid,
            rustix::process::getsid(None).unwrap().as_raw_nonzero().get()
        );
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_micros();
        assert!(u128::from(f.start) <= now && now - u128::from(f.start) < 10_000_000);
        assert_eq!(exe(pid).as_deref(), Some(Path::new("/bin/sleep")));
        if ps_runs() {
            assert_eq!(args(pid).unwrap().as_deref(), Some(&b"/bin/sleep\x0030"[..]));
        } else {
            eprintln!("/bin/ps can't run here: its arguments are not read");
            assert!(args(pid).is_err());
        }
        assert!(own().unwrap().contains(&pid));
        assert!(
            !own()
                .unwrap()
                .contains(&rustix::process::getpid().as_raw_nonzero().get())
        );
        c.kill().unwrap();
        // a zombie (killed, not yet reaped) is gone: nothing of it runs
        std::thread::sleep(std::time::Duration::from_millis(100));
        assert_eq!(facts(pid), Ok(Read::Gone));
        c.wait().unwrap();
        assert_eq!(facts(pid), Ok(Read::Gone));
        assert_eq!(exe(pid), None);
        if ps_runs() {
            assert_eq!(args(pid), Ok(None));
        }
    }

    #[test]
    fn sessions_and_groups_list_every_users_processes() {
        use std::os::unix::process::CommandExt as _;
        // the test's own child, in a group of its own; nothing is signalled but it
        let mut c = Command::new("/bin/sleep")
            .arg("30")
            .process_group(0)
            .spawn()
            .unwrap();
        let pid = i32::try_from(c.id()).unwrap();
        let me = rustix::process::getpid().as_raw_nonzero().get();
        let sid = rustix::process::getsid(None).unwrap().as_raw_nonzero().get();
        let m = look(pid).unwrap().unwrap();
        assert_eq!(m.mine.map(|f| (f.pid, f.pgid, f.sid)), Some((pid, pid, sid)));
        let in_session = session_members(sid).unwrap();
        assert!(in_session.contains(&m));
        assert!(in_session.iter().all(|m| m.pid != me));
        assert_eq!(group_members(pid).unwrap(), [m]);
        // a process of root's (logd, say): seen, never the caller's (unless the caller is root), its session listed
        if uid() != 0 {
            let root = libproc::processes::pids_by_type(libproc::processes::ProcFilter::ByUID { uid: 0 })
                .unwrap()
                .into_iter()
                .filter_map(|p| i32::try_from(p).ok())
                .find(|p| *p > 1 && look(*p).unwrap().is_some())
                .unwrap();
            let theirs = Member {
                pid: root,
                mine: None,
            };
            assert_eq!(look(root).unwrap(), Some(theirs));
            let their_sid = rustix::process::getsid(Pid::from_raw(root))
                .unwrap()
                .as_raw_nonzero()
                .get();
            assert!(session_members(their_sid).unwrap().contains(&theirs));
        }
        c.kill().unwrap();
        c.wait().unwrap();
        assert_eq!(look(pid).unwrap(), None);
        assert!(group_members(pid).unwrap().is_empty());
    }

    #[test]
    fn the_boot_session() {
        assert!(is_uuid(&boot_session().unwrap()));
        assert!(is_uuid("2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11"));
        for bad in [
            "",
            "2B9F2E0A-5D1C-4C61-9E5E",
            "2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A1G",
            "x",
        ] {
            assert!(!is_uuid(bad), "{bad}");
        }
    }
}
