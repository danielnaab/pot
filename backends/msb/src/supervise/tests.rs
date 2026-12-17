//! The supervisor, for real, on macOS: each test starts its own supervisors (pot-msb's `supervise`, the binary cargo
//! built beside these tests) with helpers of its own (`/bin/sh` and `/bin/sleep`), and every signal it sends, or has a
//! teardown send, goes only to a session one of its supervisors made. Before any teardown it asserts that every
//! process in that session is the test's: the supervisor, or a process started after it running `/bin/sh`
//! (bash), `/bin/sleep`, `/usr/bin/nc` or the fake msb. No test signals -1 or 0, or any session it did not make.
//!
//! Other users' processes, a session leader of another uid (review H1), a group whose id is taken again (L4), are
//! simulated through a [`Fake`] source, which records the signals it is asked for and sends none.

use super::*;
use std::time::SystemTime;

/// The pot-msb binary cargo built with these tests (`target/PROFILE/pot-msb`, beside `deps/`).
fn pot_msb() -> PathBuf {
    let exe = std::env::current_exe().unwrap();
    let bin = exe.parent().and_then(Path::parent).unwrap().join("pot-msb");
    assert!(
        bin.is_file(),
        "{} is not built (cargo test builds it)",
        bin.display()
    );
    bin
}

fn scratch(tag: &str) -> PathBuf {
    let nanos = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .subsec_nanos();
    let d = std::env::temp_dir().join(format!("pot-msb-sup-{tag}-{}-{nanos}", std::process::id()));
    fs::create_dir_all(&d).unwrap();
    fs::canonicalize(&d).unwrap()
}

/// DIR/run.lock, held as `run` holds it.
fn lock(dir: &Path) -> fs::File {
    let f = fs::OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(dir.join("run.lock"))
        .unwrap();
    rustix::fs::flock(&f, rustix::fs::FlockOperation::NonBlockingLockExclusive).unwrap();
    f
}

fn sh(dir: &Path, script: &str) -> Helper {
    Helper {
        argv: vec!["/bin/sh".into(), "-c".into(), script.into()],
        cwd: dir.to_path_buf(),
        ..Helper::default()
    }
}

fn start(dir: &Path, helpers: &[Helper]) -> Result<Session, String> {
    Session::start_with(&pot_msb(), dir, &lock(dir), None, None, helpers)
}

/// The pid a helper wrote to DIR/NAME, waiting for it up to 5 s.
fn pid_in(dir: &Path, name: &str) -> i32 {
    let p = dir.join(name);
    for _ in 0..250 {
        if let Some(pid) = fs::read_to_string(&p).ok().and_then(|t| t.trim().parse().ok()) {
            return pid;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    panic!("{} was never written", p.display());
}

fn facts(pid: i32) -> procs::Facts {
    match procs::facts(pid).unwrap() {
        Read::Facts(f) => f,
        other => panic!("pid {pid}: {other:?}"),
    }
}

fn facts_or_none(pid: i32) -> Option<procs::Facts> {
    match procs::facts(pid) {
        Ok(Read::Facts(f)) => Some(f),
        _ => None,
    }
}

fn recorded(dir: &Path) -> Recorded {
    match read_record(&dir.join(RECORD)).unwrap() {
        Record::Session(r) => r,
        other => panic!("{other:?}"),
    }
}

/// Every process in R's session is this test's: its supervisor, or one started after it running one of the test's
/// programs. Asserted before any teardown signals anything.
fn assert_ours(r: &Recorded, also: &[&Path]) {
    let progs: Vec<&Path> = [
        Path::new("/bin/sh"),
        // macOS's /bin/sh runs the shell it is set to: bash
        Path::new("/bin/bash"),
        Path::new("/bin/sleep"),
        Path::new("/usr/bin/nc"),
    ]
    .into_iter()
    .chain(also.iter().copied())
    .collect();
    for m in procs::session_members(r.sid).unwrap() {
        let m = m
            .mine
            .unwrap_or_else(|| panic!("pid {} in the session is not this user's", m.pid));
        assert_eq!(m.sid, r.sid);
        if m.pid == r.sid {
            assert_eq!(m.start, r.start);
            continue;
        }
        assert!(m.start >= r.start, "pid {} started before the supervisor", m.pid);
        let exe = procs::exe(m.pid);
        assert!(
            exe.is_none() || progs.iter().any(|p| Some(*p) == exe.as_deref()),
            "pid {} runs {exe:?}",
            m.pid
        );
    }
}

/// Wait up to 15 s for the supervisor to exit (it is this test's child).
fn exited(s: &mut Session) {
    let c = s.child.as_mut().unwrap();
    for _ in 0..300 {
        if matches!(c.try_wait(), Ok(Some(_))) {
            return;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    panic!("the supervisor did not exit");
}

fn remove(dir: &Path) {
    let _ = fs::remove_dir_all(dir);
}

#[test]
fn a_record_reads_back_strictly() {
    let mut r = Recorded {
        sid: 4242,
        start: 1_797_464_871_884_584,
        boot: "2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11".into(),
        helpers: vec![],
    };
    // the first slice's record: its first line alone, read as one with no helper
    assert_eq!(
        r.text(),
        "session 4242 1797464871884584 2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11\n"
    );
    assert_eq!(Recorded::parse(&r.text()), Some(r.clone()));
    r.helpers = vec![
        Proc {
            pid: 4243,
            start: 1_797_464_871_884_590,
        },
        Proc {
            pid: 4250,
            start: 1_797_464_871_884_600,
        },
    ];
    assert_eq!(
        r.text(),
        "session 4242 1797464871884584 2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11\nhelper 4243 1797464871884590\n\
         helper 4250 1797464871884600\n"
    );
    assert_eq!(Recorded::parse(&r.text()), Some(r.clone()));
    let first = "session 4242 1 2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11\n";
    for bad in [
        "x\nhelper 4243 1\n",
        "helper 1 1\n",
        "helper 0 1\n",
        "helper -4243 1\n",
        "helper 4243 -1\n",
        "helper 4243\n",
        "helper 4243 1 1\n",
        "helper 4243 1\n\n",
        "helper  4243 1\n",
        "helper 4243 1",
        "\n",
    ] {
        let t = format!("{first}{bad}");
        assert_eq!(Recorded::parse(&t), None, "{t:?}");
    }
    for bad in [
        "session 4242 1797464871884584 2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11",
        "session 0 1 2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11\n",
        "session 1 1 2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11\n",
        "session -4242 1 2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11\n",
        "session +4242 1 2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11\n",
        "session 4242 -1 2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11\n",
        "session 4242 1 boot\n",
        "session  4242 1 2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11\n",
        "holder 4242 1 2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11\n",
        "session 4242 1 2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11 x\n",
        "",
    ] {
        assert_eq!(Recorded::parse(bad), None, "{bad:?}");
    }
}

#[test]
fn helpers_start_in_groups_of_their_own_and_end_with_the_session() {
    let dir = scratch("groups");
    let mut nc = sh(&dir, "");
    nc.argv = vec!["/usr/bin/nc".into(), "-lU".into(), "h.sock".into()];
    nc.sockets = vec![dir.join("h.sock")];
    let s = start(
        &dir,
        &[
            sh(&dir, "echo $$ > a.pid; exec /bin/sleep 600"),
            sh(&dir, "echo $$ > b.pid; /bin/sleep 600 & echo $! > c.pid; wait"),
            nc,
        ],
    )
    .unwrap();
    let r = recorded(&dir);
    assert_eq!(r.sid, s.sid);
    assert_eq!(i64::from(r.sid), i64::from(s.child.as_ref().unwrap().id()));
    assert_eq!(r.boot, procs::boot_session().unwrap());
    let sup = facts(r.sid);
    assert_eq!((sup.sid, sup.pgid, sup.start), (r.sid, r.sid, r.start));
    let (a, b, c) = (
        pid_in(&dir, "a.pid"),
        pid_in(&dir, "b.pid"),
        pid_in(&dir, "c.pid"),
    );
    for (pid, group) in [(a, a), (b, b), (c, b)] {
        let f = facts(pid);
        assert_eq!((f.sid, f.pgid), (r.sid, group), "pid {pid}");
    }
    assert_ne!(a, r.sid);
    assert_ours(&r, &[]);
    s.end().unwrap();
    for pid in [a, b, c, r.sid] {
        assert!(facts_or_none(pid).is_none(), "pid {pid} is left");
    }
    assert_eq!(read_record(&dir.join(RECORD)), Ok(Record::None));
    remove(&dir);
}

#[test]
fn a_descendant_in_a_group_of_its_own_that_ignores_sigterm_is_torn_down() {
    let dir = scratch("setpgid");
    // `set -m`: the background job gets a process group of its own (setpgid), in the same session
    let s = start(
        &dir,
        &[sh(&dir, "set -m; /bin/sh -c 'trap \"\" TERM; echo $$ > d.pid; exec /bin/sleep 600' & echo $$ > h.pid; wait")],
    )
    .unwrap();
    let r = recorded(&dir);
    let (h, d) = (pid_in(&dir, "h.pid"), pid_in(&dir, "d.pid"));
    let f = facts(d);
    assert_eq!((f.sid, f.pgid), (r.sid, d));
    assert_ne!(facts(h).pgid, d);
    assert_ours(&r, &[]);
    s.end().unwrap();
    assert!(facts_or_none(d).is_none() && facts_or_none(h).is_none());
    remove(&dir);
}

#[test]
fn helpers_that_fork_while_the_teardown_runs_are_all_torn_down() {
    let dir = scratch("forks");
    // forks every 20 ms, for 10 s at most: children, orphans (reparented to launchd, still in the session) and, in a
    // group of its own, a job that forks too
    let s = start(
        &dir,
        &[
            sh(
                &dir,
                "i=0; while [ $i -lt 500 ]; do /bin/sleep 600 & ( /bin/sleep 600 & ); i=$((i+1)); /bin/sleep 0.02; done",
            ),
            sh(
                &dir,
                "set -m; /bin/sh -c 'i=0; while [ $i -lt 500 ]; do /bin/sleep 600 & i=$((i+1)); /bin/sleep 0.02; done' \
                 & wait",
            ),
        ],
    )
    .unwrap();
    let r = recorded(&dir);
    // forking, under whatever load the other tests make: more than 10 in the session, 10 s at most
    let mut before = 0;
    for _ in 0..200 {
        before = procs::session_members(r.sid).unwrap().len();
        if before > 10 {
            break;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    assert!(before > 10, "{before}");
    assert_ours(&r, &[]);
    s.end().unwrap();
    assert!(procs::session_members(r.sid).unwrap().is_empty());
    remove(&dir);
}

#[test]
fn a_killed_supervisors_session_is_ended_from_its_record() {
    let dir = scratch("killed");
    let mut s = start(
        &dir,
        &[
            sh(&dir, "echo $$ > a.pid; exec /bin/sleep 600"),
            sh(
                &dir,
                "set -m; /bin/sh -c 'echo $$ > b.pid; exec /bin/sleep 600' & wait",
            ),
        ],
    )
    .unwrap();
    let r = recorded(&dir);
    let (a, b) = (pid_in(&dir, "a.pid"), pid_in(&dir, "b.pid"));
    assert_ours(&r, &[]);
    // the supervisor, the test's own child, SIGKILLed: its helpers stay, in its session
    procs::kill(Target::new(r.sid).unwrap(), Signal::KILL).unwrap();
    exited(&mut s);
    assert_eq!(facts(a).sid, r.sid);
    assert_eq!(facts(b).sid, r.sid);
    assert_ours(&r, &[]);
    end_recorded(&dir.join(RECORD)).unwrap();
    assert!(facts_or_none(a).is_none() && facts_or_none(b).is_none());
    assert!(procs::session_members(r.sid).unwrap().is_empty());
    assert_eq!(read_record(&dir.join(RECORD)), Ok(Record::None));
    drop(s);
    remove(&dir);
}

#[test]
fn a_session_that_cant_be_told_to_be_the_runs_is_never_signalled() {
    let dir = scratch("untold");
    let mut s = start(&dir, &[sh(&dir, "echo $$ > a.pid; exec /bin/sleep 600")]).unwrap();
    let r = recorded(&dir);
    let a = pid_in(&dir, "a.pid");
    let path = dir.join(RECORD);
    // the leader alive, the record (a copy) naming another start time: can't be told, nothing signalled
    let copy = dir.join("other-record");
    let earlier = Recorded {
        start: r.start - 1,
        ..r.clone()
    };
    write_whole(&copy, earlier.text().as_bytes(), 0o600).unwrap();
    let e = end_recorded(&copy).unwrap_err();
    assert!(
        e.contains("can't be told") && e.contains("another time") && e.contains("nothing was signalled"),
        "{e}"
    );
    assert!(facts_or_none(a).is_some() && facts_or_none(r.sid).is_some());
    // the supervisor SIGKILLed, the record rewritten to say it started an hour later than it did: every process in the
    // session started before that, so whether the session is the run's can't be told
    assert_ours(&r, &[]);
    procs::kill(Target::new(r.sid).unwrap(), Signal::KILL).unwrap();
    exited(&mut s);
    let later = Recorded {
        start: r.start + 3_600_000_000,
        ..r.clone()
    };
    write_whole(&path, later.text().as_bytes(), 0o600).unwrap();
    let e = end_recorded(&path).unwrap_err();
    assert!(
        e.contains("started before its supervisor") && e.contains("nothing was signalled"),
        "{e}"
    );
    assert_eq!(facts(a).sid, r.sid);
    assert_eq!(read_record(&path), Ok(Record::Session(later)));
    // a record of another boot: a session already gone, removed, nothing signalled
    let other = Recorded {
        boot: "00000000-0000-0000-0000-000000000000".into(),
        ..r.clone()
    };
    write_whole(&path, other.text().as_bytes(), 0o600).unwrap();
    end_recorded(&path).unwrap();
    assert_eq!(read_record(&path), Ok(Record::None));
    assert_eq!(facts(a).sid, r.sid);
    // the true record: torn down
    write_whole(&path, r.text().as_bytes(), 0o600).unwrap();
    assert_ours(&r, &[]);
    end_recorded(&path).unwrap();
    assert!(facts_or_none(a).is_none());
    drop(s);
    remove(&dir);
}

#[test]
fn the_channels_end_ends_everything() {
    let dir = scratch("eof");
    let mut s = start(&dir, &[sh(&dir, "echo $$ > a.pid; exec /bin/sleep 600")]).unwrap();
    let r = recorded(&dir);
    let a = pid_in(&dir, "a.pid");
    assert_ours(&r, &[]);
    // run gone: its end of the channel closed
    drop(s.stream.take());
    exited(&mut s);
    assert!(facts_or_none(a).is_none());
    assert_eq!(read_record(&dir.join(RECORD)), Ok(Record::None));
    drop(s);
    remove(&dir);
}

#[test]
fn sigterm_ends_everything() {
    let dir = scratch("term");
    let s = start(&dir, &[sh(&dir, "echo $$ > a.pid; exec /bin/sleep 600")]).unwrap();
    let r = recorded(&dir);
    let a = pid_in(&dir, "a.pid");
    assert_ours(&r, &[]);
    procs::kill(Target::new(r.sid).unwrap(), Signal::TERM).unwrap();
    s.end().unwrap();
    assert!(facts_or_none(a).is_none());
    assert_eq!(read_record(&dir.join(RECORD)), Ok(Record::None));
    remove(&dir);
}

#[test]
fn the_lock_is_held_while_the_supervisor_lives() {
    use rustix::fs::{FlockOperation, flock};
    let dir = scratch("lock");
    let held = lock(&dir);
    let s = Session::start_with(&pot_msb(), &dir, &held, None, None, &[]).unwrap();
    // run's own descriptor closed: the supervisor's, the same open file, holds the lock still
    drop(held);
    let fresh = fs::File::open(dir.join("run.lock")).unwrap();
    assert_eq!(
        flock(&fresh, FlockOperation::NonBlockingLockExclusive),
        Err(rustix::io::Errno::WOULDBLOCK)
    );
    s.end().unwrap();
    flock(&fresh, FlockOperation::NonBlockingLockExclusive).unwrap();
    remove(&dir);
}

#[test]
fn a_supervisor_whose_stdin_is_not_the_runs_lock_refuses() {
    let dir = scratch("notlock");
    let _held = lock(&dir);
    let other = fs::File::create(dir.join("other")).unwrap();
    let e = Session::start_with(
        &pot_msb(),
        &dir,
        &other,
        None,
        None,
        &[sh(&dir, "echo $$ > a.pid; exec /bin/sleep 600")],
    )
    .err()
    .unwrap();
    assert!(e.contains("its stdin is not"), "{e}");
    assert!(!dir.join("a.pid").exists());
    assert_eq!(read_record(&dir.join(RECORD)), Ok(Record::None));
    remove(&dir);
}

#[test]
fn registered_msb_clients_are_ended_with_the_session() {
    let dir = scratch("clients");
    let Some(msb) = crate::machine::tests::fake_msb(&dir) else {
        return;
    };
    let held = lock(&dir);
    let mut s = Session::start_with(&pot_msb(), &dir, &held, Some(&msb), None, &[]).unwrap();
    let mut client = Command::new(&msb)
        .args(["exec", "pot-7446-dead001f"])
        .spawn()
        .unwrap();
    // not the pinned msb: never registered, never signalled
    let mut other = Command::new("/bin/sleep").arg("600").spawn().unwrap();
    s.register(client.id()).unwrap();
    s.register(other.id()).unwrap();
    std::thread::sleep(Duration::from_millis(200));
    s.end().unwrap();
    let status = client.wait().unwrap();
    assert_eq!(std::os::unix::process::ExitStatusExt::signal(&status), Some(15));
    assert!(other.try_wait().unwrap().is_none());
    other.kill().unwrap();
    other.wait().unwrap();
    remove(&dir);
}

#[test]
fn a_helper_that_fails_ends_the_session_and_says_why() {
    let dir = scratch("fails");
    let log = dir.join("bindings.log");
    fs::write(&log, "").unwrap();
    let mut bad = sh(&dir, "echo boom >&2; exit 3");
    bad.stderr = Some(log);
    bad.sockets = vec![dir.join("never.sock")];
    let e = start(&dir, &[sh(&dir, "echo $$ > a.pid; exec /bin/sleep 600"), bad])
        .err()
        .unwrap();
    assert!(e.contains("/bin/sh exited") && e.ends_with("boom"), "{e}");
    if dir.join("a.pid").exists() {
        assert!(facts_or_none(pid_in(&dir, "a.pid")).is_none());
    }
    assert_eq!(read_record(&dir.join(RECORD)), Ok(Record::None));
    remove(&dir);
}

#[test]
fn a_record_already_there_is_a_refusal() {
    let dir = scratch("there");
    fs::write(dir.join(RECORD), "x").unwrap();
    let e = start(&dir, &[sh(&dir, "echo $$ > a.pid; exec /bin/sleep 600")])
        .err()
        .unwrap();
    assert!(
        e.contains("names the helpers' session of an earlier start"),
        "{e}"
    );
    assert!(!dir.join("a.pid").exists());
    assert_eq!(read_record(&dir.join(RECORD)), Ok(Record::Other));
    let e = end_recorded(&dir.join(RECORD)).unwrap_err();
    assert!(e.contains("is not a helpers' session's record"), "{e}");
    remove(&dir);
}

// ---------------------------------------------------------------------------------------------------------------
// a simulated source: other users' processes, reused ids; signals recorded, never sent

/// A simulated process.
#[derive(Debug, Clone, Copy)]
struct P {
    pid: i32,
    start: u64,
    pgid: i32,
    sid: i32,
    mine: bool,
}

impl P {
    fn member(self) -> Member {
        Member {
            pid: self.pid,
            mine: self.mine.then_some(procs::Facts {
                pid: self.pid,
                start: self.start,
                pgid: self.pgid,
                sid: self.sid,
            }),
        }
    }
}

/// The simulated processes; the signals asked for (`killpg N`, `kill N`), each applied to the table (the caller's
/// processes it reaches die), none sent. Asking to signal another user's process, or a group holding one, panics.
#[derive(Default)]
struct Fake {
    procs: std::cell::RefCell<Vec<P>>,
    signals: std::cell::RefCell<Vec<String>>,
    /// Processes that appear in the group named, at its next read alone (its id taken again since it was listed).
    reused: std::cell::RefCell<Vec<(i32, P)>>,
    /// Groups whose processes exit just before their next read (after the session was listed), which finds it empty.
    exited: std::cell::RefCell<Vec<i32>>,
    /// Processes that appear after the first signal (forked meanwhile).
    forked: std::cell::RefCell<Vec<P>>,
}

impl Fake {
    fn new(procs: &[P]) -> Fake {
        Fake {
            procs: std::cell::RefCell::new(procs.to_vec()),
            ..Fake::default()
        }
    }
    fn signals(&self) -> Vec<String> {
        self.signals.borrow().clone()
    }
    fn after_signal(&self) {
        let f: Vec<P> = self.forked.borrow_mut().drain(..).collect();
        self.procs.borrow_mut().extend(f);
    }
}

impl Procs for Fake {
    fn look(&self, pid: i32) -> Result<Option<Member>, String> {
        Ok(self
            .procs
            .borrow()
            .iter()
            .find(|p| p.pid == pid)
            .map(|p| p.member()))
    }
    fn session(&self, sid: i32) -> Result<Vec<Member>, String> {
        Ok(self
            .procs
            .borrow()
            .iter()
            .filter(|p| p.sid == sid)
            .map(|p| p.member())
            .collect())
    }
    fn group(&self, pgid: i32) -> Result<Vec<Member>, String> {
        let mut exited = self.exited.borrow_mut();
        if let Some(i) = exited.iter().position(|g| *g == pgid) {
            exited.remove(i);
            self.procs.borrow_mut().retain(|p| p.pgid != pgid);
        }
        drop(exited);
        let mut v: Vec<Member> = self
            .procs
            .borrow()
            .iter()
            .filter(|p| p.pgid == pgid)
            .map(|p| p.member())
            .collect();
        let mut reused = self.reused.borrow_mut();
        if let Some(i) = reused.iter().position(|(g, _)| *g == pgid) {
            v = vec![reused.remove(i).1.member()];
        }
        Ok(v)
    }
    fn kill(&self, t: Target) {
        let pid = t.raw();
        let mut procs = self.procs.borrow_mut();
        let p = procs
            .iter()
            .find(|p| p.pid == pid)
            .expect("a signal to no process");
        assert!(p.mine, "pid {pid}, another user's, signalled");
        procs.retain(|p| p.pid != pid);
        drop(procs);
        self.signals.borrow_mut().push(format!("kill {pid}"));
        self.after_signal();
    }
    fn killpg(&self, t: Target) {
        let g = t.raw();
        let mut procs = self.procs.borrow_mut();
        assert!(
            procs.iter().filter(|p| p.pgid == g).all(|p| p.mine),
            "group {g}, holding another user's process, signalled"
        );
        procs.retain(|p| p.pgid != g);
        drop(procs);
        self.signals.borrow_mut().push(format!("killpg {g}"));
        self.after_signal();
    }
    fn boot(&self) -> Result<String, String> {
        Ok(BOOT.into())
    }
}

const BOOT: &str = "2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11";

/// Simulated pid N: N above a base none of this process's own ids is near (Target refuses those).
fn sim(n: i32) -> i32 {
    let own = [
        rustix::process::getpid().as_raw_nonzero().get(),
        rustix::process::getpgrp().as_raw_nonzero().get(),
        rustix::process::getsid(None).unwrap().as_raw_nonzero().get(),
    ];
    let base = [70_000, 80_000, 90_000]
        .into_iter()
        .find(|b| own.iter().all(|o| !(*b..b + 1000).contains(o)))
        .unwrap();
    base + n
}

/// A simulated record: session sim(0) started at 1000, its helpers sim(1) and sim(2), in DIR.
fn sim_record(dir: &Path, helpers: &[(i32, u64)]) -> (PathBuf, Recorded) {
    let r = Recorded {
        sid: sim(0),
        start: 1000,
        boot: BOOT.into(),
        helpers: helpers
            .iter()
            .map(|(n, s)| Proc {
                pid: sim(*n),
                start: *s,
            })
            .collect(),
    };
    let path = dir.join(RECORD);
    write_whole(&path, r.text().as_bytes(), 0o600).unwrap();
    (path, r)
}

/// The caller's process sim(N), started at START, in group sim(G) of session sim(0).
fn mine(n: i32, start: u64, g: i32) -> P {
    P {
        pid: sim(n),
        start,
        pgid: sim(g),
        sid: sim(0),
        mine: true,
    }
}

#[test]
fn a_recorded_session_is_torn_down_only_while_a_recorded_helper_lives() {
    let dir = scratch("sim-helper");
    // a recorded helper (sim 1, its start) and a descendant: torn down, group by group, the record removed
    let (path, _) = sim_record(&dir, &[(1, 1001), (2, 1002)]);
    let f = Fake::new(&[mine(1, 1001, 1), mine(3, 1003, 3)]);
    end_recorded_with(&f, &path, Duration::ZERO).unwrap();
    assert_eq!(
        f.signals(),
        [format!("killpg {}", sim(1)), format!("killpg {}", sim(3))]
    );
    assert_eq!(read_record(&path), Ok(Record::None));
    // the helpers gone, a descendant left (started after the supervisor): can't be told, nothing signalled
    let (path, _) = sim_record(&dir, &[(1, 1001), (2, 1002)]);
    let f = Fake::new(&[mine(3, 1003, 3)]);
    let e = end_recorded_with(&f, &path, Duration::ZERO).unwrap_err();
    assert!(
        e.contains("no helper its record names is in it") && e.contains("nothing was signalled"),
        "{e}"
    );
    assert!(f.signals().is_empty());
    assert!(matches!(read_record(&path), Ok(Record::Session(_))));
    // a pid a helper had, now another process (another start time): the same
    let f = Fake::new(&[mine(1, 1500, 1)]);
    assert!(end_recorded_with(&f, &path, Duration::ZERO).is_err());
    assert!(f.signals().is_empty());
    // a record with no helper (the first slice's, or a supervisor killed before its first helper's line): can't be
    // told while the session has a member; an empty session is gone, the record removed
    let (path, _) = sim_record(&dir, &[]);
    let f = Fake::new(&[mine(1, 1001, 1)]);
    let e = end_recorded_with(&f, &path, Duration::ZERO).unwrap_err();
    assert!(e.contains("its record names no helper"), "{e}");
    assert!(f.signals().is_empty());
    let f = Fake::new(&[]);
    end_recorded_with(&f, &path, Duration::ZERO).unwrap();
    assert_eq!(read_record(&path), Ok(Record::None));
    // the helper killed by the first round, a process forked meanwhile: later rounds need no helper
    let (path, _) = sim_record(&dir, &[(1, 1001)]);
    let f = Fake::new(&[mine(1, 1001, 1)]);
    f.forked.borrow_mut().push(mine(4, 1004, 4));
    end_recorded_with(&f, &path, Duration::ZERO).unwrap();
    assert_eq!(
        f.signals(),
        [format!("killpg {}", sim(1)), format!("killpg {}", sim(4))]
    );
    remove(&dir);
}

#[test]
fn a_recorded_sessions_id_held_by_another_users_leader_is_never_signalled() {
    let dir = scratch("sim-leader");
    let (path, _) = sim_record(&dir, &[(1, 1001)]);
    // review H1: Terminal's login (root) leads a session with the recorded id; every member of it the caller's,
    // started later, one even at a recorded helper's pid and start time
    let mut login = mine(0, 5, 0);
    login.mine = false;
    let f = Fake::new(&[login, mine(1, 1001, 1), mine(3, 2000, 3)]);
    let e = end_recorded_with(&f, &path, Duration::ZERO).unwrap_err();
    assert!(
        e.contains(&format!("pid {} is another user's process", sim(0)))
            && e.contains("nothing was signalled"),
        "{e}"
    );
    assert!(f.signals().is_empty());
    // the leader the caller's, started at another time: the same
    let f = Fake::new(&[mine(0, 999, 0), mine(1, 1001, 1)]);
    let e = end_recorded_with(&f, &path, Duration::ZERO).unwrap_err();
    assert!(e.contains("started at another time"), "{e}");
    assert!(f.signals().is_empty());
    // the pid the leader had, now another user's process in another session: still never told
    let other = P {
        pid: sim(0),
        start: 5,
        pgid: sim(0),
        sid: sim(0) + 1,
        mine: false,
    };
    let f = Fake::new(&[other, mine(1, 1001, 1)]);
    assert!(end_recorded_with(&f, &path, Duration::ZERO).is_err());
    assert!(f.signals().is_empty());
    // a member started before the supervisor: the same
    let f = Fake::new(&[mine(1, 1001, 1), mine(3, 999, 3)]);
    let e = end_recorded_with(&f, &path, Duration::ZERO).unwrap_err();
    assert!(e.contains("started before its supervisor"), "{e}");
    assert!(f.signals().is_empty());
    assert!(matches!(read_record(&path), Ok(Record::Session(_))));
    remove(&dir);
}

#[test]
fn another_users_process_in_the_session_is_never_signalled() {
    let dir = scratch("sim-foreign");
    let (path, _) = sim_record(&dir, &[(1, 1001)]);
    // review L3: a setuid descendant (root) in a helper's group
    let mut root = mine(5, 1005, 1);
    root.mine = false;
    let f = Fake::new(&[mine(1, 1001, 1), root]);
    let e = end_recorded_with(&f, &path, Duration::ZERO).unwrap_err();
    assert!(
        e.contains(&format!("pid {} in it is another user's process", sim(5))),
        "{e}"
    );
    assert!(f.signals().is_empty());
    // the live leader (sim 0): the group holding it is never killpg'd; the caller's members of it, one by one; then
    // the session is kept, saying why
    let f = Fake::new(&[mine(1, 1001, 1), mine(2, 1002, 2), root]);
    let e = teardown_with(&f, sim(0), &mut || {}, Duration::ZERO).unwrap_err();
    assert!(
        e.contains(&format!("holds pid {}, another user's process", sim(5))) && e.contains("not signalled"),
        "{e}"
    );
    assert_eq!(
        f.signals(),
        [format!("killpg {}", sim(2)), format!("kill {}", sim(1))]
    );
    // none: gone
    let f = Fake::new(&[mine(1, 1001, 1), mine(6, 1006, 0)]);
    teardown_with(&f, sim(0), &mut || {}, Duration::ZERO).unwrap();
    assert_eq!(
        f.signals(),
        [format!("killpg {}", sim(1)), format!("kill {}", sim(6))]
    );
    remove(&dir);
}

#[test]
fn a_group_whose_id_was_taken_again_since_it_was_listed_is_skipped() {
    let dir = scratch("sim-reused");
    // review L4: group sim 3 emptied after it was listed, its id now another session's group
    let (path, _) = sim_record(&dir, &[(1, 1001)]);
    let f = Fake::new(&[mine(1, 1001, 1), mine(3, 1003, 3)]);
    let elsewhere = P {
        pid: sim(3),
        start: 9000,
        pgid: sim(3),
        sid: sim(3),
        mine: true,
    };
    f.reused.borrow_mut().push((sim(3), elsewhere));
    end_recorded_with(&f, &path, Duration::ZERO).unwrap();
    // the first round skipped it; the next listed it again (still the session's) and killed it
    assert_eq!(
        f.signals(),
        [format!("killpg {}", sim(1)), format!("killpg {}", sim(3))]
    );
    // another user's now: skipped too
    let (path, _) = sim_record(&dir, &[(1, 1001)]);
    let f = Fake::new(&[mine(1, 1001, 1), mine(3, 1003, 3)]);
    let theirs = P {
        pid: sim(3),
        start: 9000,
        pgid: sim(3),
        sid: sim(3),
        mine: false,
    };
    f.reused.borrow_mut().push((sim(3), theirs));
    end_recorded_with(&f, &path, Duration::ZERO).unwrap();
    assert_eq!(
        f.signals(),
        [format!("killpg {}", sim(1)), format!("killpg {}", sim(3))]
    );
    // the live leader's teardown: the same, its members then killed one by one while they are the processes listed
    let f = Fake::new(&[mine(3, 1003, 3)]);
    f.reused.borrow_mut().push((sim(3), elsewhere));
    teardown_with(&f, sim(0), &mut || {}, Duration::ZERO).unwrap();
    assert_eq!(f.signals(), [format!("kill {}", sim(3))]);
    remove(&dir);
}

#[test]
fn a_group_that_emptied_since_it_was_listed_is_not_signalled() {
    let dir = scratch("sim-emptied");
    // review round 2, L-b: group sim 3 listed with the session, its processes gone before the read just ahead of its
    // signal; an empty group's every member is the run's, but it gets no killpg (its id may be taken by then)
    let (path, _) = sim_record(&dir, &[(1, 1001)]);
    let f = Fake::new(&[mine(1, 1001, 1), mine(3, 1003, 3)]);
    f.exited.borrow_mut().push(sim(3));
    end_recorded_with(&f, &path, Duration::ZERO).unwrap();
    assert_eq!(f.signals(), [format!("killpg {}", sim(1))]);
    assert_eq!(read_record(&path), Ok(Record::None));
    // the live leader's teardown: the same
    let f = Fake::new(&[mine(1, 1001, 1), mine(3, 1003, 3)]);
    f.exited.borrow_mut().push(sim(3));
    teardown_with(&f, sim(0), &mut || {}, Duration::ZERO).unwrap();
    assert_eq!(f.signals(), [format!("killpg {}", sim(1))]);
    remove(&dir);
}

// ---------------------------------------------------------------------------------------------------------------
// the record's helpers, for real

#[test]
fn the_record_names_each_helper_and_a_session_whose_helpers_are_gone_cant_be_told() {
    let dir = scratch("helpers-gone");
    let mut s = start(
        &dir,
        &[
            sh(&dir, "echo $$ > a.pid; exec /bin/sleep 600"),
            // leaves a descendant in the session, then exits once told to (a file, no signal)
            sh(
                &dir,
                "/bin/sleep 600 & echo $! > d.pid; echo $$ > b.pid; while [ ! -e stop ]; do /bin/sleep 0.05; done",
            ),
        ],
    )
    .unwrap();
    let r = recorded(&dir);
    let (a, b, d) = (
        pid_in(&dir, "a.pid"),
        pid_in(&dir, "b.pid"),
        pid_in(&dir, "d.pid"),
    );
    assert_eq!(
        r.helpers,
        [
            Proc {
                pid: a,
                start: facts(a).start
            },
            Proc {
                pid: b,
                start: facts(b).start
            }
        ]
    );
    assert_ours(&r, &[]);
    procs::kill(Target::new(r.sid).unwrap(), Signal::KILL).unwrap();
    exited(&mut s);
    // a lives: torn down from the record would be allowed; first, a ends (the test's own, in its session) and b exits
    assert_ours(&r, &[]);
    procs::kill(Target::new(a).unwrap(), Signal::KILL).unwrap();
    fs::write(dir.join("stop"), "").unwrap();
    for _ in 0..250 {
        if facts_or_none(a).is_none() && facts_or_none(b).is_none() {
            break;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    assert!(facts_or_none(a).is_none() && facts_or_none(b).is_none());
    // only d, no recorded helper: can't be told, nothing signalled, the record kept
    let e = end_recorded(&dir.join(RECORD)).unwrap_err();
    assert!(
        e.contains("no helper its record names is in it") && e.contains("nothing was signalled"),
        "{e}"
    );
    assert_eq!(facts(d).sid, r.sid);
    assert_eq!(read_record(&dir.join(RECORD)), Ok(Record::Session(r.clone())));
    // the first slice's record of the same session: names no helper, the same
    let first = Recorded {
        helpers: vec![],
        ..r.clone()
    };
    write_whole(&dir.join(RECORD), first.text().as_bytes(), 0o600).unwrap();
    let e = end_recorded(&dir.join(RECORD)).unwrap_err();
    assert!(e.contains("its record names no helper"), "{e}");
    assert_eq!(facts(d).sid, r.sid);
    // d, the test's own: ended by the test, by pid, once checked; the empty session is gone, the record removed
    let df = facts(d);
    assert!(df.sid == r.sid && df.start >= r.start);
    assert_eq!(procs::exe(d).as_deref(), Some(Path::new("/bin/sleep")));
    procs::kill(Target::new(d).unwrap(), Signal::KILL).unwrap();
    for _ in 0..250 {
        if facts_or_none(d).is_none() {
            break;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    end_recorded(&dir.join(RECORD)).unwrap();
    assert_eq!(read_record(&dir.join(RECORD)), Ok(Record::None));
    drop(s);
    remove(&dir);
}

// ---------------------------------------------------------------------------------------------------------------
// msb clients registered as sandbox-exec (review M2)

/// DIR/sandbox-exec, a stand-in: waits MS milliseconds, then execs the rest of its arguments (as sandbox-exec execs
/// msb, keeping its pid and start time); None without a C compiler.
fn fake_sandbox(dir: &Path) -> Option<PathBuf> {
    let src = dir.join("sandbox.c");
    fs::write(
        &src,
        "#include <stdlib.h>\n#include <unistd.h>\n\
         int main(int c, char **v) { usleep(atoi(v[1]) * 1000); execv(v[2], v + 2); return 127; }\n",
    )
    .unwrap();
    let out = dir.join("sandbox-exec");
    match Command::new("cc").arg("-o").arg(&out).arg(&src).status() {
        Ok(st) if st.success() => Some(out),
        _ => {
            eprintln!("no C compiler (cc): the fake sandbox-exec can't be built, so this test is skipped");
            None
        }
    }
}

#[test]
fn a_client_registered_as_sandbox_exec_is_ended_with_the_session() {
    use std::os::unix::process::ExitStatusExt as _;
    let dir = scratch("sandbox");
    let Some(msb) = crate::machine::tests::fake_msb(&dir) else {
        return;
    };
    let Some(sandbox) = fake_sandbox(&dir) else { return };
    let held = lock(&dir);
    let mut s = Session::start_with(&pot_msb(), &dir, &held, Some(&msb), Some(&sandbox), &[]).unwrap();
    let spawn = |ms: &str, prog: &Path, args: &[&str]| {
        Command::new(&sandbox)
            .arg(ms)
            .arg(prog)
            .args(args)
            .spawn()
            .unwrap()
    };
    let exec = ["exec", "pot-7446-dead001f"];
    // registered right after its spawn, while it is sandbox-exec: one that becomes the pinned msb, one that is
    // sandbox-exec still at the end, one that becomes another program (never signalled)
    let mut becomes_msb = spawn("300", &msb, &exec);
    let mut stays = spawn("60000", &msb, &exec);
    let mut other = spawn("300", Path::new("/bin/sleep"), &["600"]);
    let t = Instant::now();
    for c in [&becomes_msb, &stays, &other] {
        s.register(c.id()).unwrap();
    }
    assert!(t.elapsed() < Duration::from_millis(100), "register waited");
    std::thread::sleep(Duration::from_millis(800));
    assert_eq!(
        procs::exe(i32::try_from(becomes_msb.id()).unwrap()).as_deref(),
        Some(msb.as_path())
    );
    s.end().unwrap();
    assert_eq!(becomes_msb.wait().unwrap().signal(), Some(15));
    assert_eq!(stays.wait().unwrap().signal(), Some(15));
    assert!(other.try_wait().unwrap().is_none());
    other.kill().unwrap();
    other.wait().unwrap();
    remove(&dir);
}

/// Review round 2, L-d: the session `run` starts takes the sandbox-exec its Seatbelt starts clients with (the root's
/// `sandboxExec`), not a fixed `/usr/bin/sandbox-exec`: a client of the configured one is registered and ended.
#[test]
fn the_session_takes_the_configured_sandbox_exec() {
    use std::os::unix::process::ExitStatusExt as _;
    let dir = scratch("configured-sandbox");
    let Some(msb) = crate::machine::tests::fake_msb(&dir) else {
        return;
    };
    let Some(sandbox) = fake_sandbox(&dir) else { return };
    let held = lock(&dir);
    let seatbelt = crate::jail::Seatbelt::for_test(&sandbox, &msb, &dir);
    seatbelt.start_session_with(&pot_msb(), &dir, &held, &[]).unwrap();
    // sandbox-exec still when it is registered and when the session ends
    let mut client = Command::new(&sandbox).args(["60000"]).arg(&msb).spawn().unwrap();
    seatbelt.register(client.id());
    std::thread::sleep(Duration::from_millis(300));
    let s = seatbelt.session.lock().unwrap().take().unwrap();
    s.end().unwrap();
    let ended = client.try_wait().unwrap();
    if ended.is_none() {
        client.kill().unwrap();
        client.wait().unwrap();
    }
    assert_eq!(
        ended.and_then(|e| e.signal()),
        Some(15),
        "the configured sandbox-exec's client was not ended"
    );
    remove(&dir);
}
