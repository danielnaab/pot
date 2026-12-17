//! The supervisor, for real, on macOS: each test starts its own supervisors (pot-msb's `supervise`, the binary cargo
//! built beside these tests) with helpers of its own (`/bin/sh` and `/bin/sleep`), and every signal it sends, or has a
//! teardown send, goes only to a session one of its supervisors made. Before any teardown it asserts that every
//! process in that session is the test's: the supervisor, or a process started after it running `/bin/sh`
//! (bash), `/bin/sleep`, `/usr/bin/nc` or the fake msb. No test signals -1 or 0, or any session it did not make.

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
    Session::start_with(&pot_msb(), dir, &lock(dir), None, helpers)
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
    for m in procs::in_session(r.sid).unwrap() {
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
    let r = Recorded {
        sid: 4242,
        start: 1_797_464_871_884_584,
        boot: "2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11".into(),
    };
    assert_eq!(
        r.line(),
        "session 4242 1797464871884584 2B9F2E0A-5D1C-4C61-9E5E-0D2E7C3B9A11\n"
    );
    assert_eq!(Recorded::parse(&r.line()), Some(r.clone()));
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
fn a_session_is_the_runs_only_when_nothing_in_it_predates_its_leader() {
    let r = Recorded {
        sid: 500,
        start: 1000,
        boot: String::new(),
    };
    let m = |pid, start| procs::Facts {
        pid,
        start,
        pgid: pid,
        sid: 500,
    };
    assert_eq!(untold(&r, &[m(500, 1000), m(501, 1001), m(502, 1000)]), Ok(()));
    assert_eq!(untold(&r, &[m(501, 5000)]), Ok(()));
    assert!(untold(&r, &[m(500, 999)]).unwrap_err().contains("another time"));
    assert!(untold(&r, &[m(500, 1001)]).unwrap_err().contains("another time"));
    assert!(
        untold(&r, &[m(501, 1001), m(502, 999)])
            .unwrap_err()
            .contains("pid 502")
    );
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
        before = procs::in_session(r.sid).unwrap().len();
        if before > 10 {
            break;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    assert!(before > 10, "{before}");
    assert_ours(&r, &[]);
    s.end().unwrap();
    assert!(procs::in_session(r.sid).unwrap().is_empty());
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
    assert!(procs::in_session(r.sid).unwrap().is_empty());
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
    write_whole(&copy, earlier.line().as_bytes(), 0o600).unwrap();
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
    write_whole(&path, later.line().as_bytes(), 0o600).unwrap();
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
    write_whole(&path, other.line().as_bytes(), 0o600).unwrap();
    end_recorded(&path).unwrap();
    assert_eq!(read_record(&path), Ok(Record::None));
    assert_eq!(facts(a).sid, r.sid);
    // the true record: torn down
    write_whole(&path, r.line().as_bytes(), 0o600).unwrap();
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
    let s = Session::start_with(&pot_msb(), &dir, &held, None, &[]).unwrap();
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
    let mut s = Session::start_with(&pot_msb(), &dir, &held, Some(&msb), &[]).unwrap();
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
