//! The VM's machine on macOS (lead decision 6, review M1): `msb create` leaves `msb machine --name NAME …` running,
//! reparented to launchd in a session of its own, outside any group pot-msb makes. It is found by its command line
//! every time, never by a record: a process of the caller's whose executable is the pinned msb (real paths compared)
//! and whose arguments are `machine --name NAME …` ([`crate::lifecycle::is_machine`], Linux's rule). msb's own pid
//! records are never used to signal (probe-2: they go stale).
//!
//! A machine is signalled ([`signal`]) only while it is still that process: its start time read before and after its
//! executable and arguments, all matching, immediately before the signal.

use std::path::{Path, PathBuf};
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

/// What machine.rs reads of the caller's processes, and how it signals one: [`Host`], or a test's fake.
pub(crate) trait Reader {
    /// The pids of the caller's processes, its own excepted ([`procs::own`]).
    fn own(&self) -> Result<Vec<i32>, String>;
    /// PID's facts ([`procs::facts`]).
    fn facts(&self, pid: i32) -> Result<Read, String>;
    /// PID's executable, a real path ([`procs::exe`]).
    fn exe(&self, pid: i32) -> Option<PathBuf>;
    /// PID's arguments, NUL-joined ([`procs::args`]).
    fn args(&self, pid: i32) -> Result<Option<Vec<u8>>, String>;
    /// SIG to T ([`procs::kill`]).
    fn kill(&self, t: Target, sig: Signal) -> rustix::io::Result<()>;
}

/// This Mac's processes.
pub(crate) struct Host;

impl Reader for Host {
    fn own(&self) -> Result<Vec<i32>, String> {
        procs::own()
    }
    fn facts(&self, pid: i32) -> Result<Read, String> {
        procs::facts(pid)
    }
    fn exe(&self, pid: i32) -> Option<PathBuf> {
        procs::exe(pid)
    }
    fn args(&self, pid: i32) -> Result<Option<Vec<u8>>, String> {
        procs::args(pid)
    }
    fn kill(&self, t: Target, sig: Signal) -> rustix::io::Result<()> {
        procs::kill(t, sig)
    }
}

/// Whether PID, read now, is a machine of NAME run by MSB (a real path): Some(its start time) when it is, the start
/// time the same before and after its executable and arguments were read.
fn is_machine_now(r: &impl Reader, msb: &Path, name: &str, pid: i32) -> Result<Option<u64>, String> {
    is_now(r, msb, pid, |args| crate::lifecycle::is_machine(args, name))
}

/// Whether PID, read now, runs MSB (a real path) with arguments IS accepts: Some(its start time) when it does, the
/// start time the same before and after its executable and arguments were read.
///
/// A pid libproc can't read ([`Read::Unread`], before or after) is not one (review round 3, M1): a machine or a
/// client is always the caller's own process running msb, which is not setuid, so libproc always reads it; one of
/// the caller's turns unreadable only by exec'ing a setuid program (`/bin/ps`, which [`procs::args`] runs), and is no
/// longer msb then. Taking it for "not one" is fail-safe: nothing unreadable is ever signalled, and a finder no longer
/// fails over a process that is none of its business.
fn is_now(r: &impl Reader, msb: &Path, pid: i32, is: impl Fn(&[u8]) -> bool) -> Result<Option<u64>, String> {
    let Read::Facts(before) = r.facts(pid)? else {
        return Ok(None);
    };
    if r.exe(pid).as_deref() != Some(msb) {
        return Ok(None);
    }
    let Some(args) = r.args(pid)? else {
        return Ok(None);
    };
    if !is(&args) {
        return Ok(None);
    }
    match r.facts(pid)? {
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
    clients_in(&Host, msb, name)
}

fn clients_in(r: &impl Reader, msb: &Path, name: &str) -> Result<Vec<Proc>, String> {
    let msb = real(msb)?;
    let mut found = vec![];
    for pid in r.own()? {
        if let Some(start) = is_now(r, &msb, pid, |a| crate::lifecycle::is_client(a, name))? {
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
    signal_client_in(&Host, msb, name, p, sig)
}

fn signal_client_in(r: &impl Reader, msb: &Path, name: &str, p: Proc, sig: Signal) -> Result<bool, String> {
    let msb = real(msb)?;
    if is_now(r, &msb, p.pid, |a| crate::lifecycle::is_client(a, name))? != Some(p.start) {
        return Ok(false);
    }
    match r.kill(Target::new(p.pid)?, sig) {
        Ok(()) => Ok(true),
        Err(rustix::io::Errno::SRCH) => Ok(false),
        Err(e) => Err(format!("the VM's msb client (pid {}): {e}", p.pid)),
    }
}

/// The pinned MSB's real path.
fn real(msb: &Path) -> Result<PathBuf, String> {
    std::fs::canonicalize(msb).map_err(|e| format!("the pinned msb {}: {e}", msb.display()))
}

/// The machines of the VM NAME: the caller's processes whose executable is MSB and whose arguments are
/// `machine --name NAME …`.
///
/// # Errors
///
/// MSB is not there, the caller's processes can't be listed, or one that may be a machine can't be read.
pub fn find(msb: &Path, name: &str) -> Result<Vec<Proc>, String> {
    find_in(&Host, msb, name)
}

fn find_in(r: &impl Reader, msb: &Path, name: &str) -> Result<Vec<Proc>, String> {
    let msb = real(msb)?;
    let mut found = vec![];
    for pid in r.own()? {
        if let Some(start) = is_machine_now(r, &msb, name, pid)? {
            found.push(Proc { pid, start });
        }
    }
    Ok(found)
}

/// Whether P is gone: no process has its pid, or the one that has started at another time.
///
/// One libproc can't read is not gone (review round 3, M1), and [`wait_gone`] looks again: what it is can't be told,
/// and a wait's caller goes on to tear the VM down once its machine is gone, so "gone" is said only of what is known
/// gone. It is never signalled ([`is_now`]). A pid unreadable for a moment (a `/bin/ps` running) is gone or readable
/// at the next look; one unreadable past the wait's timeout ends it in the wait's own error, which keeps the VM.
fn gone(r: &impl Reader, p: Proc) -> Result<bool, String> {
    Ok(match r.facts(p.pid)? {
        Read::Facts(f) => f.start != p.start,
        Read::Gone | Read::Other => true,
        Read::Unread(_) => false,
    })
}

/// Wait until every one of PROCS is gone, TIMEOUT at most, looking every 50 ms.
///
/// # Errors
///
/// One still runs after TIMEOUT (its pid), or one can't be read.
pub fn wait_gone(procs: &[Proc], timeout: Duration) -> Result<(), String> {
    wait_gone_in(&Host, procs, timeout)
}

fn wait_gone_in(r: &impl Reader, procs: &[Proc], timeout: Duration) -> Result<(), String> {
    let deadline = Instant::now() + timeout;
    loop {
        let mut left = vec![];
        for p in procs {
            if !gone(r, *p)? {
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
    signal_in(&Host, msb, name, p, sig)
}

fn signal_in(r: &impl Reader, msb: &Path, name: &str, p: Proc, sig: Signal) -> Result<bool, String> {
    let msb = real(msb)?;
    if is_machine_now(r, &msb, name, p.pid)? != Some(p.start) {
        return Ok(false);
    }
    match r.kill(Target::new(p.pid)?, sig) {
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

    /// A process the fake has: its executable and arguments, and what each read of its facts finds, in turn (the
    /// last again for every later read).
    struct FakeProc {
        exe: &'static str,
        args: &'static str,
        reads: Vec<State>,
        done: std::cell::Cell<usize>,
    }

    #[derive(Clone, Copy)]
    enum State {
        Mine,
        /// There, but libproc refuses it: it exec'd a setuid program (`/bin/ps`, say) since it was listed.
        Unread,
        Gone,
    }

    /// The caller's processes as a test says they are; every signal recorded, none sent.
    struct Fake {
        procs: Vec<(i32, FakeProc)>,
        killed: std::cell::RefCell<Vec<i32>>,
    }

    const START: u64 = 1_700_000_000_000_000;

    impl Fake {
        fn new(procs: Vec<(i32, &'static str, &'static str, Vec<State>)>) -> Fake {
            Fake {
                procs: procs
                    .into_iter()
                    .map(|(pid, exe, args, reads)| {
                        (
                            pid,
                            FakeProc {
                                exe,
                                args,
                                reads,
                                done: std::cell::Cell::new(0),
                            },
                        )
                    })
                    .collect(),
                killed: std::cell::RefCell::new(vec![]),
            }
        }
        fn get(&self, pid: i32) -> Option<&FakeProc> {
            self.procs.iter().find(|(p, _)| *p == pid).map(|(_, f)| f)
        }
    }

    impl Reader for Fake {
        fn own(&self) -> Result<Vec<i32>, String> {
            Ok(self.procs.iter().map(|(p, _)| *p).collect())
        }
        fn facts(&self, pid: i32) -> Result<Read, String> {
            let Some(f) = self.get(pid) else {
                return Ok(Read::Gone);
            };
            let n = f.done.get();
            f.done.set(n + 1);
            match f.reads[n.min(f.reads.len() - 1)] {
                State::Mine => Ok(Read::Facts(procs::Facts {
                    pid,
                    start: START,
                    pgid: pid,
                    sid: pid,
                })),
                State::Unread => Ok(unread(pid)),
                State::Gone => Ok(Read::Gone),
            }
        }
        fn exe(&self, pid: i32) -> Option<PathBuf> {
            self.get(pid).map(|f| PathBuf::from(f.exe))
        }
        fn args(&self, pid: i32) -> Result<Option<Vec<u8>>, String> {
            Ok(self.get(pid).map(|f| f.args.replace(' ', "\0").into_bytes()))
        }
        fn kill(&self, t: Target, _: Signal) -> rustix::io::Result<()> {
            self.killed.borrow_mut().push(t.raw());
            Ok(())
        }
    }

    /// What libproc's refusal comes back as.
    fn unread(pid: i32) -> Read {
        Read::Unread(format!(
            "pid {pid}: return code = 0, errno = 1, message = 'Operation not permitted'"
        ))
    }

    #[test]
    fn a_process_that_turns_unreadable_is_never_one_of_the_vms() {
        use State::{Gone, Mine, Unread};
        // the fake's "msb" must be a real path: canonicalize reads it
        let msb = "/bin/sleep";
        let name = "pot-7446-dead001f";
        let machine = "/bin/sleep machine --name pot-7446-dead001f";
        let client = "/bin/sleep exec pot-7446-dead001f";
        let fake = || {
            Fake::new(vec![
                (99_901, msb, machine, vec![Mine]),
                // unreadable from the first read: exec'd /bin/ps between the list and the read
                (99_902, msb, machine, vec![Unread]),
                // a machine's arguments, then unreadable when read again: not confirmed, not one
                (99_903, msb, machine, vec![Mine, Unread]),
                (99_904, msb, client, vec![Mine]),
                (99_905, msb, client, vec![Unread]),
                (99_906, msb, client, vec![Mine, Unread]),
            ])
        };
        let p = |pid| Proc { pid, start: START };
        let f = fake();
        assert_eq!(find_in(&f, Path::new(msb), name), Ok(vec![p(99_901)]));
        assert_eq!(clients_in(&f, Path::new(msb), name), Ok(vec![p(99_904)]));
        // nothing unreadable is ever signalled
        let f = fake();
        for pid in [99_902, 99_903, 99_903] {
            assert_eq!(
                signal_in(&f, Path::new(msb), name, p(pid), Signal::KILL),
                Ok(false)
            );
        }
        for pid in [99_905, 99_906, 99_906] {
            assert_eq!(
                signal_client_in(&f, Path::new(msb), name, p(pid), Signal::KILL),
                Ok(false)
            );
        }
        assert!(f.killed.borrow().is_empty());
        // gone: an unreadable pid is not taken for gone, and is looked at again until it is
        let f = Fake::new(vec![(99_902, msb, machine, vec![Unread, Unread, Gone])]);
        assert_eq!(wait_gone_in(&f, &[p(99_902)], Duration::from_secs(2)), Ok(()));
        let f = Fake::new(vec![(99_902, msb, machine, vec![Unread])]);
        let e = wait_gone_in(&f, &[p(99_902)], Duration::from_millis(120)).unwrap_err();
        assert!(e.contains("pid 99902"), "{e}");
    }

    #[test]
    fn a_missing_msb_is_an_error() {
        let e = find(Path::new("/nonexistent/msb"), "pot-7446-dead001f").unwrap_err();
        assert!(e.starts_with("the pinned msb /nonexistent/msb: "), "{e}");
    }
}
