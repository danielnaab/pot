//! The run's holder: the PID namespace every msb process of the run's VM shares (confine.rs, [`Confine::holder_argv`]).
//!
//! `msb/holder` records it: PID 1's host pid, the sleep's, and the inode of each namespace (the holder's user
//! namespace, the inner one, the PID namespace), so a later `after` or `cleanup` joins it only while it is the same
//! holder, never a process that took a pid again.
//!
//! [`Confine::holder_argv`]: crate::confine::Confine::holder_argv

use std::fs;
use std::os::fd::{AsRawFd as _, OwnedFd};
use std::os::unix::fs::MetadataExt as _;
use std::os::unix::process::CommandExt as _;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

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

/// Join a running holder: its three namespaces, each checked against the record.
pub fn join(h: &Holder) -> Result<Joined, String> {
    Ok(Joined {
        user: open_ns(h.pid1, "user", h.user)?,
        user2: open_ns(h.sleep, "user", h.user2)?,
        pid: open_ns(h.pid1, "pid", h.pidns)?,
    })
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

/// Start a holder (ARGV, [`Confine::holder_argv`]'s), in a process group of its own, so a terminal's signals never
/// reach it; return it once its sleep is in the inner user namespace.
///
/// # Errors
///
/// When it does not start within 10 s (it is killed then).
///
/// [`Confine::holder_argv`]: crate::confine::Confine::holder_argv
pub fn start(argv: &[String]) -> Result<(Holder, Child), String> {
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
        if let Some(h) = found(child.id()) {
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
                kill_pid1(i32::try_from(*pid1).unwrap_or(0), None);
            }
            let _ = child.wait();
            return Err("the run's PID namespace did not start within 10 s".into());
        }
        std::thread::sleep(Duration::from_millis(10));
    }
}

/// The holder under bubblewrap's host process OUTER, once its sleep runs in an inner user namespace.
fn found(outer: u32) -> Option<Holder> {
    let pid1 = *children(outer).first()?;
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

/// The processes in the holder's PID namespace that are not the holder's own (PID 1, the inner bubblewrap, the
/// sleep): a machine of the VM, whatever its name, or an msb client. Empty when the holder is gone (the kernel ended
/// everything in its namespace with it). `Err` when it can't be told: the holder may be ended only on `Ok` of none
/// (review round 4, finding 1).
pub fn occupants(h: &Holder) -> Result<Vec<i32>, String> {
    if ino(&format!("/proc/{}/ns/pid", h.pid1)) != Some(h.pidns) {
        return Ok(vec![]);
    }
    let inner = fs::read_to_string(format!("/proc/{}/status", h.sleep))
        .ok()
        .and_then(|t| {
            t.lines()
                .find_map(|l| l.strip_prefix("PPid:"))
                .and_then(|v| v.trim().parse::<i32>().ok())
        });
    let procs: Vec<(i32, Option<u64>)> = fs::read_dir("/proc")
        .map_err(|e| format!("/proc: {e}"))?
        .flatten()
        .filter_map(|e| {
            let pid: i32 = e.file_name().to_str()?.parse().ok()?;
            Some((pid, ino(&format!("/proc/{pid}/ns/pid"))))
        })
        .collect();
    Ok(others(h, inner, &procs))
}

/// PROCS' pids (each with its PID namespace's inode, when it could be read) in the holder's namespace that are not
/// PID 1, the sleep or the sleep's parent INNER (the inner bubblewrap). Without INNER, nothing but PID 1 and the
/// sleep is the holder's.
pub fn others(h: &Holder, inner: Option<i32>, procs: &[(i32, Option<u64>)]) -> Vec<i32> {
    procs
        .iter()
        .filter(|(_, ns)| *ns == Some(h.pidns))
        .map(|(pid, _)| *pid)
        .filter(|pid| *pid != h.pid1 && *pid != h.sleep && Some(*pid) != inner)
        .collect()
}

/// End the holder, and with it every process in the run's PID namespace (the kernel kills them with PID 1). A holder
/// already gone, or a pid that is another process now, is done.
pub fn kill(h: &Holder) {
    kill_pid1(h.pid1, Some(h.pidns));
}

fn kill_pid1(pid1: i32, pidns: Option<u64>) {
    let Some(pid) = rustix::process::Pid::from_raw(pid1) else {
        return;
    };
    let Ok(fd) = rustix::process::pidfd_open(pid, rustix::process::PidfdFlags::empty()) else {
        return;
    };
    let path = format!("/proc/{pid1}/ns/pid");
    // checked with the pidfd open: the pid can't be another process's while we hold it
    if pidns.is_some_and(|n| ino(&path) != Some(n)) {
        return;
    }
    let _ = rustix::process::pidfd_send_signal(&fd, rustix::process::Signal::KILL);
    let start = Instant::now();
    while ino(&path).is_some_and(|n| pidns.is_none_or(|p| p == n))
        && start.elapsed() < Duration::from_secs(10)
    {
        std::thread::sleep(Duration::from_millis(10));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Whatever else is in the holder's namespace counts, named or not; the holder's own three never do, and a
    /// process of another namespace (or one whose namespace could not be read) is not in it.
    #[test]
    fn what_else_is_in_the_namespace() {
        let h = Holder {
            pid1: 100,
            sleep: 102,
            user: 1,
            user2: 2,
            pidns: 9,
        };
        let procs = [
            (100, Some(9)),
            (101, Some(9)),
            (102, Some(9)),
            (7, Some(8)),
            (8, None),
        ];
        assert_eq!(others(&h, Some(101), &procs), Vec::<i32>::new());
        let mut busy = procs.to_vec();
        busy.push((140, Some(9)));
        assert_eq!(others(&h, Some(101), &busy), [140]);
        // the inner bubblewrap unknown: it counts, so the holder stays
        assert_eq!(others(&h, None, &procs), [101]);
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
        let e = join(&h).err().unwrap();
        assert!(e.contains("is not the run's"), "{e}");
    }
}
