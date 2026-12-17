//! macOS's process facts and signals, for the helpers' supervisor ([`crate::supervise`]) and the VM's machine
//! ([`crate::machine`]) (lead decisions 5-7). macOS has no PID namespace, no pidfd and no `/proc`: a process is known
//! by its pid and its start time to the microsecond (`proc_pidinfo`'s BSD info), its executable by `proc_pidpath`,
//! both through libproc, and its session by `getsid`. Only the caller's processes (its effective uid) are ever
//! listed.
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
}

/// The caller's effective uid.
#[must_use]
pub fn uid() -> u32 {
    rustix::process::geteuid().as_raw()
}

/// PID's facts, or why there are none.
///
/// # Errors
///
/// It is there but can't be read (the message says why).
pub fn facts(pid: i32) -> Result<Read, String> {
    use libproc::libproc::bsd_info::BSDInfo;
    let Some(p) = Pid::from_raw(pid).filter(|_| pid > 1) else {
        return Ok(Read::Gone);
    };
    let info = match libproc::libproc::proc_pid::pidinfo::<BSDInfo>(pid, 0) {
        Ok(i) => i,
        Err(e) => {
            return if alive(p)? {
                Err(format!("pid {pid}: {e}"))
            } else {
                Ok(Read::Gone)
            };
        }
    };
    if info.pbi_uid != uid() {
        return Ok(Read::Other);
    }
    let sid = match rustix::process::getsid(Some(p)) {
        Ok(s) => s.as_raw_nonzero().get(),
        Err(rustix::io::Errno::SRCH) => return Ok(Read::Gone),
        Err(e) => return Err(format!("pid {pid}'s session: {e}")),
    };
    let start = info
        .pbi_start_tvsec
        .saturating_mul(1_000_000)
        .saturating_add(info.pbi_start_tvusec);
    Ok(Read::Facts(Facts {
        pid,
        start,
        pgid: i32::try_from(info.pbi_pgid).map_err(|_| format!("pid {pid}'s group {}", info.pbi_pgid))?,
        sid,
    }))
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

/// The caller's live processes in session SID, the caller excepted, read now.
///
/// # Errors
///
/// They can't be listed, or one of them can't be read.
pub fn in_session(sid: i32) -> Result<Vec<Facts>, String> {
    let mut found = vec![];
    for pid in own()? {
        // a cheap look first: most of the caller's processes are in other sessions
        let Some(p) = Pid::from_raw(pid) else { continue };
        match rustix::process::getsid(Some(p)) {
            Ok(s) if s.as_raw_nonzero().get() == sid => {}
            _ => continue,
        }
        if let Read::Facts(f) = facts(pid)? {
            if f.sid == sid {
                found.push(f);
            }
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
