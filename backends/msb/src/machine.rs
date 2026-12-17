//! The VM's machine on macOS (lead decision 6, review M1): `msb create` leaves `msb machine --name NAME …` running,
//! reparented to launchd in a session of its own, outside any group pot-msb makes. It is found by its command line
//! every time, never by a record: a process of the caller's whose executable is the pinned msb (real paths compared)
//! and whose arguments are `machine --name NAME …` ([`crate::lifecycle::is_machine`], Linux's rule). msb's own pid
//! records are never used to signal (probe-2: they go stale).
//!
//! A machine is signalled ([`signal`]) only while it is still that process: its start time read before and after its
//! executable and arguments, all matching, immediately before the signal.

use std::path::Path;
use std::time::{Duration, Instant};

use rustix::process::Signal;

use crate::procs::{self, Read, Target};

/// A process, by its pid and its start time (microseconds since the epoch).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Proc {
    pub pid: i32,
    pub start: u64,
}

/// How often a wait looks again.
const POLL: Duration = Duration::from_millis(50);

/// Whether PID, read now, is a machine of NAME run by MSB (a real path): Some(its start time) when it is, the start
/// time the same before and after its executable and arguments were read.
fn is_machine_now(msb: &Path, name: &str, pid: i32) -> Result<Option<u64>, String> {
    is_now(msb, pid, |args| crate::lifecycle::is_machine(args, name))
}

/// Whether PID, read now, runs MSB (a real path) with arguments IS accepts: Some(its start time) when it does, the
/// start time the same before and after its executable and arguments were read.
fn is_now(msb: &Path, pid: i32, is: impl Fn(&[u8]) -> bool) -> Result<Option<u64>, String> {
    let Read::Facts(before) = procs::facts(pid)? else {
        return Ok(None);
    };
    if procs::exe(pid).as_deref() != Some(msb) {
        return Ok(None);
    }
    let Some(args) = procs::args(pid)? else {
        return Ok(None);
    };
    if !is(&args) {
        return Ok(None);
    }
    match procs::facts(pid)? {
        Read::Facts(after) if after.start == before.start => Ok(Some(before.start)),
        _ => Ok(None),
    }
}

/// The msb clients of the VM NAME (review round 1, M2): the caller's processes whose executable is MSB and whose
/// arguments are `exec … NAME …` (NAME before any `--`), each with its start time. A killed `run`'s `msb exec -t`
/// would otherwise keep the caller's terminal raw.
///
/// # Errors
///
/// The caller's processes can't be listed, or one's facts can't be read.
pub fn clients(msb: &Path, name: &str) -> Result<Vec<Proc>, String> {
    let msb = real(msb)?;
    let mut found = vec![];
    for pid in procs::own()? {
        if let Some(start) = is_now(&msb, pid, |a| crate::lifecycle::is_client(a, name))? {
            found.push(Proc { pid, start });
        }
    }
    Ok(found)
}

/// SIG to P, a client of VM NAME [`clients`] found, only while it still is that client (its executable, arguments
/// and start time read again, before and after); false when it is not (gone, or another process).
///
/// # Errors
///
/// Its facts can't be read, or the signal failed otherwise.
pub fn signal_client(msb: &Path, name: &str, p: Proc, sig: Signal) -> Result<bool, String> {
    let msb = real(msb)?;
    if is_now(&msb, p.pid, |a| crate::lifecycle::is_client(a, name))? != Some(p.start) {
        return Ok(false);
    }
    match procs::kill(Target::new(p.pid)?, sig) {
        Ok(()) => Ok(true),
        Err(rustix::io::Errno::SRCH) => Ok(false),
        Err(e) => Err(format!("the VM's msb client (pid {}): {e}", p.pid)),
    }
}

/// The pinned MSB's real path.
fn real(msb: &Path) -> Result<std::path::PathBuf, String> {
    std::fs::canonicalize(msb).map_err(|e| format!("the pinned msb {}: {e}", msb.display()))
}

/// The machines of the VM NAME: the caller's processes whose executable is MSB and whose arguments are
/// `machine --name NAME …`.
///
/// # Errors
///
/// MSB is not there, the caller's processes can't be listed, or one that may be a machine can't be read.
pub fn find(msb: &Path, name: &str) -> Result<Vec<Proc>, String> {
    let msb = real(msb)?;
    let mut found = vec![];
    for pid in procs::own()? {
        if let Some(start) = is_machine_now(&msb, name, pid)? {
            found.push(Proc { pid, start });
        }
    }
    Ok(found)
}

/// Whether P is gone: no process has its pid, or the one that has started at another time.
fn gone(p: Proc) -> Result<bool, String> {
    Ok(match procs::facts(p.pid)? {
        Read::Facts(f) => f.start != p.start,
        Read::Gone | Read::Other => true,
    })
}

/// Wait until every one of PROCS is gone, TIMEOUT at most, looking every 50 ms.
///
/// # Errors
///
/// One still runs after TIMEOUT (its pid), or one can't be read.
pub fn wait_gone(procs: &[Proc], timeout: Duration) -> Result<(), String> {
    let deadline = Instant::now() + timeout;
    loop {
        let mut left = vec![];
        for p in procs {
            if !gone(*p)? {
                left.push(p.pid.to_string());
            }
        }
        if left.is_empty() {
            return Ok(());
        }
        if Instant::now() >= deadline {
            return Err(format!(
                "the VM's machine (pid {}) still runs after {} s",
                left.join(", "),
                timeout.as_secs()
            ));
        }
        std::thread::sleep(POLL);
    }
}

/// Send SIG to P only while it is still a machine of NAME run by MSB with P's start time, read immediately before.
/// Ok(false): it is not (gone, or its pid is another process's now), and nothing was signalled.
///
/// # Errors
///
/// MSB is not there, P can't be read, its pid is one never signalled ([`Target`]), or `kill` failed.
pub fn signal(msb: &Path, name: &str, p: Proc, sig: Signal) -> Result<bool, String> {
    let msb = real(msb)?;
    if is_machine_now(&msb, name, p.pid)? != Some(p.start) {
        return Ok(false);
    }
    match procs::kill(Target::new(p.pid)?, sig) {
        Ok(()) => Ok(true),
        Err(rustix::io::Errno::SRCH) => Ok(false),
        Err(e) => Err(format!("the VM's machine (pid {}): {e}", p.pid)),
    }
}

#[cfg(test)]
pub(crate) mod tests {
    //! A fake msb: a program that ignores its arguments and waits, built here with the host's C compiler as `msb` in a
    //! scratch folder (a copy of an Apple binary there is killed by the system; a script's executable is its
    //! interpreter). Every process signalled is this test's own child.
    use super::*;
    use std::process::{Child, Command};

    pub(crate) fn scratch(tag: &str) -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!("pot-msb-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        std::fs::canonicalize(&d).unwrap()
    }

    /// DIR/msb, a program that waits until it is killed; None when there is no C compiler (said on stderr).
    pub(crate) fn fake_msb(dir: &Path) -> Option<std::path::PathBuf> {
        let src = dir.join("wait.c");
        std::fs::write(
            &src,
            "#include <unistd.h>\nint main(void) { for (;;) pause(); }\n",
        )
        .unwrap();
        let out = dir.join("msb");
        match Command::new("cc").arg("-o").arg(&out).arg(&src).status() {
            Ok(s) if s.success() => Some(out),
            _ => {
                eprintln!("no C compiler (cc): the fake msb can't be built, so this test is skipped");
                None
            }
        }
    }

    struct Kids(Vec<Child>);
    impl Drop for Kids {
        fn drop(&mut self) {
            for c in &mut self.0 {
                let _ = c.kill();
                let _ = c.wait();
            }
        }
    }

    #[test]
    fn the_machine_is_found_by_its_command_line_and_signalled_only_while_it_is_that() {
        let dir = scratch("machine");
        let Some(msb) = fake_msb(&dir) else { return };
        if !procs::ps_runs() {
            // a machine is told by its arguments: without ps, finding one is an error, never "none running"
            let mut c = Command::new(&msb)
                .args(["machine", "--name", "pot-7446-dead001f"])
                .spawn()
                .unwrap();
            std::thread::sleep(Duration::from_millis(200));
            let e = find(&msb, "pot-7446-dead001f").unwrap_err();
            assert!(e.contains("can't run /bin/ps"), "{e}");
            let _ = c.kill();
            let _ = c.wait();
            eprintln!("/bin/ps can't run here: only the error was checked");
            let _ = std::fs::remove_dir_all(&dir);
            return;
        }
        let link = dir.join("msb-link");
        std::os::unix::fs::symlink(&msb, &link).unwrap();
        let name = "pot-7446-dead001f";
        let spawn = |prog: &Path, args: &[&str]| Command::new(prog).args(args).spawn().unwrap();
        let mut kids = Kids(vec![
            spawn(&msb, &["machine", "--name", name, "--sandbox-id", "1"]),
            spawn(&msb, &["machine", "--name", "pot-7446-dead001e"]),
            spawn(&msb, &["exec", "--name", name]),
            spawn(Path::new("/bin/sleep"), &["30"]),
        ]);
        let machine = i32::try_from(kids.0[0].id()).unwrap();
        // found by the pinned msb's path, or through a link to it: the one machine of NAME
        std::thread::sleep(Duration::from_millis(200));
        let found = find(&msb, name).unwrap();
        assert_eq!(found.iter().map(|p| p.pid).collect::<Vec<_>>(), vec![machine]);
        assert_eq!(find(&link, name).unwrap(), found);
        assert!(find(Path::new("/bin/sleep"), name).unwrap().is_empty());
        let p = found[0];
        // a stale start time: not that process, nothing signalled
        let stale = Proc {
            start: p.start - 1,
            ..p
        };
        assert_eq!(signal(&msb, name, stale, Signal::KILL), Ok(false));
        assert_eq!(signal(&msb, "pot-7446-dead001e", p, Signal::KILL), Ok(false));
        assert!(kids.0[0].try_wait().unwrap().is_none());
        assert!(wait_gone(&[p], Duration::from_millis(200)).is_err());
        // the machine itself, matching
        assert_eq!(signal(&msb, name, p, Signal::KILL), Ok(true));
        let _ = kids.0[0].wait();
        assert_eq!(wait_gone(&[p], Duration::from_secs(2)), Ok(()));
        assert!(find(&msb, name).unwrap().is_empty());
        // and once it is gone, signalling it again does nothing
        assert_eq!(signal(&msb, name, p, Signal::KILL), Ok(false));
        drop(kids);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_missing_msb_is_an_error() {
        let e = find(Path::new("/nonexistent/msb"), "pot-7446-dead001f").unwrap_err();
        assert!(e.starts_with("the pinned msb /nonexistent/msb: "), "{e}");
    }
}
