//! The helpers' record (msb network review 1, finding 3): which host helpers a run started, so a later `after` or
//! `cleanup` stops them, and confirms them gone, whatever the config and wherever they or their workers run.
//!
//! Each helper is started as the leader of a session of its own (util-linux's `setsid`, which execs in place: the pid
//! the backend spawned is the leader's). Its workers are its descendants: the nix relay's `nix daemon --stdio`
//! (socat's children, in its session), the broker's ssh and workmux (each `start_new_session`: a session of its own,
//! the broker its parent, and `PR_SET_PDEATHSIG` SIGKILL, so it ends with the broker). The record holds
//! each leader's pid and start time (field 22 of `/proc/PID/stat`) and the boot it ran in, as JSON:
//!
//! ```text
//! {"version":1,"boot":"BOOT_ID","helpers":[{"pid":1234,"start":567890}]}
//! ```
//!
//! A later pot reads version 1 as written here; another version is never guessed at ([`Record::parse`]: its
//! helpers' state is unknown). The record is written before the first helper starts and again as each one is
//! spawned, each time to a file beside it renamed over it, so it is never half written.
//!
//! What is the run's: a recorded leader that still runs with its recorded start time; then, until nothing more is
//! found, every process whose session (field 6) is a found process's pid, or whose parent (field 4) is a found
//! process, that started no earlier than it. A teardown remembers what it found for its later looks, so a worker whose
//! parent it killed is still found by its own session and children. A session's id is its leader's pid, which the
//! kernel never gives another process while any process of the session lives: a leader's pid running with another
//! start time means its session has ended. Another boot: everything ended. A /proc entry that can't be read is
//! unknown, never absent, except `ENOENT`/`ESRCH` (the process exited); a zombie has exited. A worker in a session of
//! its own whose parent exited before any look (the backend and the broker killed) is found by neither rule: the
//! broker's `PR_SET_PDEATHSIG` ends it with the broker. The working folder is not looked at: a process of the
//! caller's that is not dumpable can't have it read, which would leave every teardown unknown.
//!
//! Public API:
//!
//! ```text
//! pub const VERSION: u64;
//! pub struct Leader { pub pid: i32, pub start: u64 }
//! pub struct Record { pub boot: String, pub helpers: Vec<Leader> }
//! impl Record {
//!     pub fn new() -> Result<Record, String>;                 // this boot, no helper
//!     pub fn add(&mut self, pid: u32) -> Result<(), String>;  // its start time from /proc
//!     pub fn save(&self, path: &Path) -> Result<(), String>;  // atomic
//!     pub fn text(&self) -> String;
//!     pub fn parse(bytes: &[u8]) -> Result<Record, String>;
//!     pub fn read(path: &Path) -> Result<Option<Record>, String>;
//! }
//! pub struct Proc { root: PathBuf }                           // Proc::host(): /proc; Proc::at(ROOT): tests
//! pub fn members(rec: &Record, p: &Proc) -> Result<Vec<Member>, String>;
//! pub enum Teardown { Done, Left(Vec<i32>), Unknown(String) }
//! pub fn stop_recorded(path: &Path) -> Teardown;
//! ```

use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use crate::files::{read_own, write_new};

/// The record's format: what [`Record::text`] writes and [`Record::parse`] reads.
pub const VERSION: u64 = 1;

/// A helper as started: its pid (its session's id) and its start time, in clock ticks after boot.
#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Leader {
    pub pid: i32,
    pub start: u64,
}

/// The run's helpers, as started in one boot.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Record {
    /// `/proc/sys/kernel/random/boot_id`.
    pub boot: String,
    pub helpers: Vec<Leader>,
}

#[derive(serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct OnDisk {
    version: u64,
    boot: String,
    helpers: Vec<Leader>,
}

impl Record {
    /// A record of no helper, in this boot.
    ///
    /// # Errors
    /// The boot id can't be read.
    pub fn new() -> Result<Record, String> {
        match Proc::host().boot() {
            Look::Is(boot) => Ok(Record {
                boot,
                helpers: vec![],
            }),
            Look::Gone => Err("/proc/sys/kernel/random/boot_id: missing".into()),
            Look::Unknown(e) => Err(e),
        }
    }

    /// PID recorded, with its start time.
    ///
    /// # Errors
    /// Its `/proc/PID/stat` can't be read (the caller has not reaped it, so it is there).
    pub fn add(&mut self, pid: u32) -> Result<(), String> {
        let pid = i32::try_from(pid).map_err(|_| format!("pid {pid}"))?;
        match Proc::host().stat(pid) {
            Look::Is(s) => {
                self.helpers.push(Leader { pid, start: s.start });
                Ok(())
            }
            Look::Gone => Err(format!("/proc/{pid}/stat: the helper is gone")),
            Look::Unknown(e) => Err(e),
        }
    }

    /// The record's text: [`VERSION`]'s JSON, one line.
    #[must_use]
    pub fn text(&self) -> String {
        let d = OnDisk {
            version: VERSION,
            boot: self.boot.clone(),
            helpers: self.helpers.clone(),
        };
        format!("{}\n", serde_json::to_string(&d).unwrap_or_default())
    }

    /// [`Record::text`] read back, strictly: version 1 only, every pid past 1.
    ///
    /// # Errors
    /// Not JSON, not this format, or another version (a later pot's: never guessed at).
    pub fn parse(bytes: &[u8]) -> Result<Record, String> {
        let v: serde_json::Value =
            serde_json::from_slice(bytes).map_err(|e| format!("not a helpers' record: {e}"))?;
        match v.get("version").and_then(serde_json::Value::as_u64) {
            Some(VERSION) => {}
            Some(n) => {
                return Err(format!(
                    "a helpers' record of version {n}, which this pot can't read"
                ));
            }
            None => return Err("not a helpers' record: no version".into()),
        }
        let d: OnDisk = serde_json::from_value(v).map_err(|e| format!("not a helpers' record: {e}"))?;
        if d.boot.is_empty() || d.helpers.iter().any(|h| h.pid <= 1) {
            return Err("not a helpers' record: a boot or a pid is wrong".into());
        }
        Ok(Record {
            boot: d.boot,
            helpers: d.helpers,
        })
    }

    /// The record at PATH, written afresh beside it (`PATH.tmp`, 0600, never through a link), then renamed over it.
    ///
    /// # Errors
    /// The write's or the rename's, naming the path.
    pub fn save(&self, path: &Path) -> Result<(), String> {
        let mut tmp = path.as_os_str().to_owned();
        tmp.push(".tmp");
        let tmp = PathBuf::from(tmp);
        write_new(&tmp, self.text().as_bytes(), 0o600).map_err(|e| e.to_string())?;
        fs::rename(&tmp, path).map_err(|e| format!("{}: {e}", path.display()))
    }

    /// The record at PATH: none (`Ok(None)`: no helper was started), or the record.
    ///
    /// # Errors
    /// A file there that can't be read or is not a record ([`Record::parse`]), or a link.
    pub fn read(path: &Path) -> Result<Option<Record>, String> {
        if path
            .symlink_metadata()
            .is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound)
        {
            return Ok(None);
        }
        let t = read_own(path).map_err(|e| e.to_string())?;
        Record::parse(&t)
            .map(Some)
            .map_err(|e| format!("{}: {e}", path.display()))
    }
}

/// What a look at /proc found: there, confirmed absent (`ENOENT`, `ESRCH`: the process exited), or not told (any
/// other error: never taken as absent). pot-msb's holder.rs reads /proc the same way.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Look<T> {
    Is(T),
    Gone,
    Unknown(String),
}

/// What [`members`] reads of `/proc/PID/stat`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Stat {
    /// Field 3: `Z` (a zombie) has exited.
    pub state: u8,
    /// Field 4.
    pub ppid: i32,
    /// Field 6.
    pub session: i32,
    /// Field 22, clock ticks after boot.
    pub start: u64,
}

/// `/proc/PID/stat`'s fields 3, 4, 6 and 22: after the last `)` (the command's name may hold any byte).
#[must_use]
pub fn parse_stat(t: &[u8]) -> Option<Stat> {
    let at = t.iter().rposition(|b| *b == b')')?;
    let rest = std::str::from_utf8(&t[at + 1..]).ok()?;
    let f: Vec<&str> = rest.split_whitespace().collect();
    Some(Stat {
        state: *f.first()?.as_bytes().first()?,
        ppid: f.get(1)?.parse().ok()?,
        session: f.get(3)?.parse().ok()?,
        start: f.get(19)?.parse().ok()?,
    })
}

fn exited(e: &std::io::Error) -> bool {
    e.kind() == std::io::ErrorKind::NotFound
        || e.raw_os_error() == Some(rustix::io::Errno::SRCH.raw_os_error())
}

/// A /proc to read: the host's, or (in tests) a folder laid out like it.
#[derive(Debug, Clone)]
pub struct Proc {
    root: PathBuf,
}

impl Proc {
    #[must_use]
    pub fn host() -> Proc {
        Proc::at(Path::new("/proc"))
    }

    #[must_use]
    pub fn at(root: &Path) -> Proc {
        Proc {
            root: root.to_path_buf(),
        }
    }

    /// The boot id.
    #[must_use]
    pub fn boot(&self) -> Look<String> {
        let path = self.root.join("sys/kernel/random/boot_id");
        match fs::read_to_string(&path) {
            Ok(t) => Look::Is(t.trim().to_string()),
            Err(e) if exited(&e) => Look::Gone,
            Err(e) => Look::Unknown(format!("{}: {e}", path.display())),
        }
    }

    /// PID's stat; a file that is not one is unknown.
    #[must_use]
    pub fn stat(&self, pid: i32) -> Look<Stat> {
        let path = self.root.join(pid.to_string()).join("stat");
        match fs::read(&path) {
            Ok(t) => parse_stat(&t).map_or_else(
                || Look::Unknown(format!("{}: not a stat", path.display())),
                Look::Is,
            ),
            Err(e) if exited(&e) => Look::Gone,
            Err(e) => Look::Unknown(format!("{}: {e}", path.display())),
        }
    }

    /// Every pid listed.
    ///
    /// # Errors
    /// The listing can't be read.
    pub fn pids(&self) -> Result<Vec<i32>, String> {
        let at = |e: std::io::Error| format!("{}: {e}", self.root.display());
        let mut out = vec![];
        for e in fs::read_dir(&self.root).map_err(at)? {
            if let Some(pid) = e.map_err(at)?.file_name().to_str().and_then(|n| n.parse().ok()) {
                out.push(pid);
            }
        }
        Ok(out)
    }
}

/// A process of the run's helpers': its pid and start time (to signal it only while it is that process).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Member {
    pub pid: i32,
    pub start: u64,
}

/// What of REC's helpers still runs, as P shows it: each recorded leader that runs with its start time, and, until
/// nothing more is found, every process of a found one's session, and every child of a found one (see the module's
/// doc). Empty: confirmed gone.
///
/// # Errors
/// Anything that can't be read (the boot id, the listing, a process's stat): whether a helper runs can't be told.
pub fn members(rec: &Record, p: &Proc) -> Result<Vec<Member>, String> {
    match p.boot() {
        Look::Is(b) if b == rec.boot => {}
        // another boot: everything the record names ended with the last one
        Look::Is(_) => return Ok(vec![]),
        Look::Gone => return Err("the boot id is missing".into()),
        Look::Unknown(e) => return Err(e),
    }
    let mut out: Vec<Member> = vec![];
    // the sessions that are the run's: each a found process's pid, and its start time
    let mut roots: Vec<Leader> = vec![];
    for l in &rec.helpers {
        match p.stat(l.pid) {
            Look::Is(s) if s.start == l.start => {
                if s.state != b'Z' {
                    out.push(Member {
                        pid: l.pid,
                        start: s.start,
                    });
                }
                roots.push(*l);
            }
            // its pid is another process's: its session ended (its id is never reused while it has a member)
            Look::Is(_) => {}
            // the leader exited; its session may live on in its workers
            Look::Gone => roots.push(*l),
            Look::Unknown(e) => return Err(e),
        }
    }
    if roots.is_empty() {
        return Ok(out);
    }
    let mut unknown: Vec<String> = vec![];
    let mut table: Vec<(i32, Stat)> = vec![];
    for pid in p.pids()? {
        match p.stat(pid) {
            Look::Is(s) if s.state != b'Z' => table.push((pid, s)),
            Look::Is(_) | Look::Gone => {}
            Look::Unknown(e) => unknown.push(e),
        }
    }
    if !unknown.is_empty() {
        return Err(unknown.join("; "));
    }
    // a child starts no earlier than its parent, a session's process no earlier than its leader
    loop {
        let found: Vec<Member> = table
            .iter()
            .filter(|(pid, _)| !out.iter().any(|m| m.pid == *pid))
            .filter(|(_, s)| {
                roots.iter().any(|r| s.session == r.pid && s.start >= r.start)
                    || out.iter().any(|m| s.ppid == m.pid && s.start >= m.start)
            })
            .map(|(pid, s)| Member {
                pid: *pid,
                start: s.start,
            })
            .collect();
        if found.is_empty() {
            return Ok(out);
        }
        for m in found {
            roots.push(Leader {
                pid: m.pid,
                start: m.start,
            });
            out.push(m);
        }
    }
}

/// How a teardown ended.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Teardown {
    /// Every recorded helper and every process of its session is confirmed gone (or none was recorded); the record
    /// is removed.
    Done,
    /// These still run after SIGKILL (another uid's, say): the record stays.
    Left(Vec<i32>),
    /// Whether one runs can't be told (an unreadable /proc entry, a record this pot can't read): the record stays.
    Unknown(String),
}

/// SIG sent to M, only while its pid is still M (its start time checked with a pidfd held). An exited M is no error.
fn signal(m: Member, sig: rustix::process::Signal) {
    let Some(pid) = rustix::process::Pid::from_raw(m.pid) else {
        return;
    };
    let Ok(fd) = rustix::process::pidfd_open(pid, rustix::process::PidfdFlags::empty()) else {
        return;
    };
    if matches!(Proc::host().stat(m.pid), Look::Is(s) if s.start == m.start) {
        let _ = rustix::process::pidfd_send_signal(&fd, sig);
    }
}

/// The run's helpers, as the record at PATH names them, stopped and confirmed gone: each process [`members`] finds
/// gets SIGTERM, then whatever is left after 2 s SIGKILL, then up to 2 s more to go. Confirmed gone: the record is
/// removed ([`Teardown::Done`]). No record: nothing was started, done.
#[must_use]
pub fn stop_recorded(path: &Path) -> Teardown {
    let mut rec = match Record::read(path) {
        Ok(None) => return Teardown::Done,
        Ok(Some(r)) => r,
        Err(e) => return Teardown::Unknown(e),
    };
    let p = Proc::host();
    // each process found is remembered as a root for the scans after it: a worker whose parent exits (killed with it)
    // still has its own session and children found
    let look = |rec: &mut Record| -> Result<Vec<Member>, String> {
        let found = members(rec, &p)?;
        for m in &found {
            let l = Leader {
                pid: m.pid,
                start: m.start,
            };
            if !rec.helpers.contains(&l) {
                rec.helpers.push(l);
            }
        }
        Ok(found)
    };
    let mut left = match look(&mut rec) {
        Ok(l) => l,
        Err(e) => return Teardown::Unknown(e),
    };
    for sig in [rustix::process::Signal::TERM, rustix::process::Signal::KILL] {
        if left.is_empty() {
            break;
        }
        for m in &left {
            signal(*m, sig);
        }
        let start = Instant::now();
        left = loop {
            match look(&mut rec) {
                Ok(l) if l.is_empty() || start.elapsed() >= Duration::from_secs(2) => break l,
                Ok(_) => std::thread::sleep(Duration::from_millis(20)),
                Err(e) => return Teardown::Unknown(e),
            }
        };
    }
    if !left.is_empty() {
        return Teardown::Left(left.iter().map(|m| m.pid).collect());
    }
    match fs::remove_file(path) {
        Ok(()) => Teardown::Done,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Teardown::Done,
        Err(e) => Teardown::Unknown(format!("{}: {e}", path.display())),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::process::{Command, Stdio};

    fn scratch(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("pot-sessions-{name}-{}", std::process::id()));
        let _ = crate::files::remove_tree(&d);
        fs::create_dir(&d).unwrap();
        d
    }

    /// A /proc laid out in D: the boot id, and each (pid, stat line).
    fn fake(d: &Path, boot: &str, procs: &[(i32, &str)]) -> Proc {
        fs::create_dir_all(d.join("sys/kernel/random")).unwrap();
        fs::write(d.join("sys/kernel/random/boot_id"), format!("{boot}\n")).unwrap();
        for (pid, stat) in procs {
            fs::create_dir_all(d.join(pid.to_string())).unwrap();
            fs::write(d.join(pid.to_string()).join("stat"), stat).unwrap();
        }
        Proc::at(d)
    }

    /// A stat line: STATE, SESSION, START (fields 3, 6, 22), the name with a `)` and spaces in it; its parent 1.
    fn stat(pid: i32, state: char, session: i32, start: u64) -> String {
        child(pid, 1, state, session, start)
    }

    /// The same, its parent PPID (field 4).
    fn child(pid: i32, parent: i32, state: char, session: i32, start: u64) -> String {
        format!(
            "{pid} (a) b c) {state} {parent} {session} {session} 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 {start} 0 0\n"
        )
    }

    #[test]
    fn a_stat_line_gives_its_state_session_and_start() {
        assert_eq!(
            parse_stat(stat(7, 'S', 5, 1234).as_bytes()),
            Some(Stat {
                state: b'S',
                ppid: 1,
                session: 5,
                start: 1234
            })
        );
        assert_eq!(parse_stat(b"7 (x) S 1"), None);
    }

    /// The record round trip, its version written, and what a later pot or a stranger writes refused.
    #[test]
    fn a_record_is_written_and_read() {
        let d = scratch("record");
        let path = d.join("helpers.json");
        assert_eq!(Record::read(&path), Ok(None));
        let rec = Record {
            boot: "b-1".into(),
            helpers: vec![Leader { pid: 100, start: 5 }, Leader { pid: 200, start: 6 }],
        };
        rec.save(&path).unwrap();
        assert!(!d.join("helpers.json.tmp").exists());
        assert_eq!(
            fs::read_to_string(&path).unwrap(),
            "{\"version\":1,\"boot\":\"b-1\",\"helpers\":[{\"pid\":100,\"start\":5},{\"pid\":200,\"start\":6}]}\n"
        );
        assert_eq!(Record::read(&path), Ok(Some(rec.clone())));
        // saved again over it: renamed over, never appended
        let mut more = rec.clone();
        more.helpers.push(Leader { pid: 300, start: 7 });
        more.save(&path).unwrap();
        assert_eq!(Record::read(&path), Ok(Some(more)));
        for bad in [
            &b"{\"version\":2,\"boot\":\"b\",\"helpers\":[]}"[..],
            b"{\"boot\":\"b\",\"helpers\":[]}",
            b"{\"version\":1,\"boot\":\"b\",\"helpers\":[{\"pid\":1,\"start\":0}]}",
            b"{\"version\":1,\"boot\":\"b\",\"helpers\":[],\"x\":1}",
            b"nonsense",
        ] {
            assert!(Record::parse(bad).is_err(), "{}", String::from_utf8_lossy(bad));
        }
        assert!(
            Record::parse(b"{\"version\":2,\"boot\":\"b\",\"helpers\":[]}")
                .unwrap_err()
                .contains("version 2")
        );
        // a link where the record goes is refused, never followed
        fs::remove_file(&path).unwrap();
        std::os::unix::fs::symlink(d.join("elsewhere"), &path).unwrap();
        assert!(Record::read(&path).is_err());
        crate::files::remove_tree(&d).unwrap();
    }

    /// The leader that runs with its start time, its session's other processes (whatever their folder or program),
    /// nothing of another session, a zombie never; a leader's pid now another process's (a start time not the
    /// recorded one) ends its session; another boot ends everything.
    #[test]
    fn members_are_the_leaders_and_their_sessions() {
        let d = scratch("members");
        let rec = Record {
            boot: "b".into(),
            helpers: vec![
                Leader { pid: 100, start: 50 },
                Leader { pid: 200, start: 60 },
                Leader { pid: 300, start: 70 },
            ],
        };
        let p = fake(
            &d,
            "b",
            &[
                (100, &stat(100, 'S', 100, 50)),
                (101, &stat(101, 'S', 100, 55)),
                (102, &stat(102, 'Z', 100, 56)),
                (103, &stat(103, 'S', 999, 57)),
                // 200's leader exited: its worker lives on
                (201, &stat(201, 'S', 200, 61)),
                // 300's pid is another process now: its session ended; this one's own session is not the run's
                (300, &stat(300, 'S', 300, 900)),
                (301, &stat(301, 'S', 300, 901)),
            ],
        );
        let pids = |m: Vec<Member>| {
            let mut v: Vec<i32> = m.iter().map(|m| m.pid).collect();
            v.sort_unstable();
            v
        };
        assert_eq!(pids(members(&rec, &p).unwrap()), [100, 101, 201]);
        let other = fake(&d, "c", &[]);
        assert_eq!(members(&rec, &other), Ok(vec![]));
        crate::files::remove_tree(&d).unwrap();
    }

    /// A worker in a session of its own (the broker's ssh and workmux: `start_new_session`) is the run's while its
    /// parent is, and so is its own session's and its children's, at any depth; a process that started before the
    /// one it would descend from is not (that pid was another process's then).
    #[test]
    fn a_workers_own_session_and_children_are_the_runs() {
        let d = scratch("workers");
        let rec = Record {
            boot: "b".into(),
            helpers: vec![Leader { pid: 100, start: 50 }],
        };
        let p = fake(
            &d,
            "b",
            &[
                (100, &stat(100, 'S', 100, 50)),
                // the broker's ssh, a session of its own; its child; that one's child, reparented elsewhere
                (400, &child(400, 100, 'S', 400, 70)),
                (401, &child(401, 400, 'S', 400, 71)),
                (402, &child(402, 1, 'S', 400, 72)),
                (403, &child(403, 401, 'S', 403, 73)),
                // a child of 100's pid from before 100 started, and a stranger
                (500, &child(500, 100, 'S', 500, 10)),
                (600, &child(600, 1, 'S', 600, 80)),
            ],
        );
        let mut v: Vec<i32> = members(&rec, &p).unwrap().iter().map(|m| m.pid).collect();
        v.sort_unstable();
        assert_eq!(v, [100, 400, 401, 402, 403]);
        crate::files::remove_tree(&d).unwrap();
    }

    /// Pid reuse: a process with the leader's pid and another start time is not the run's, nor its session.
    #[test]
    fn a_reused_pid_is_not_the_helper() {
        let d = scratch("reuse");
        let rec = Record {
            boot: "b".into(),
            helpers: vec![Leader { pid: 100, start: 50 }],
        };
        let p = fake(
            &d,
            "b",
            &[(100, &stat(100, 'S', 100, 51)), (101, &stat(101, 'S', 100, 52))],
        );
        assert_eq!(members(&rec, &p), Ok(vec![]));
        crate::files::remove_tree(&d).unwrap();
    }

    /// An entry that can't be read (here a folder where its stat goes) is unknown, never absent; one that is gone is
    /// absent.
    #[test]
    fn an_unreadable_entry_is_unknown() {
        let d = scratch("unknown");
        let rec = Record {
            boot: "b".into(),
            helpers: vec![Leader { pid: 200, start: 60 }],
        };
        let p = fake(&d, "b", &[(5, &stat(5, 'S', 5, 1))]);
        assert_eq!(members(&rec, &p), Ok(vec![]));
        fs::create_dir_all(d.join("7/stat")).unwrap();
        let e = members(&rec, &p).unwrap_err();
        assert!(e.contains("7/stat"), "{e}");
        // the leader's own entry unreadable
        fs::create_dir_all(d.join("200/stat")).unwrap();
        assert!(members(&rec, &p).is_err());
        // no boot id: unknown
        let q = Proc::at(&d.join("nothing"));
        assert!(members(&rec, &q).is_err());
        crate::files::remove_tree(&d).unwrap();
    }

    /// The real thing, with processes of this test's own: a helper started in a session of its own whose worker left
    /// its folder (`cd /`), and one that is not python at all, are both stopped and confirmed gone, worker and all; the
    /// record goes. A record this pot can't read keeps everything: unknown.
    #[test]
    fn a_recorded_helper_and_its_session_are_stopped_whatever_they_run() {
        let Some(setsid) = which("setsid") else {
            eprintln!("no setsid on PATH: skipped");
            return;
        };
        let d = scratch("stop");
        let path = d.join("helpers.json");
        let mut rec = Record::new().unwrap();
        rec.save(&path).unwrap();
        let mut kids = vec![];
        for script in [
            // a worker that changed folder, one in a session of its own (the broker's `start_new_session`), and a
            // leader that ignores SIGTERM
            "trap '' TERM; cd / && { sleep 60 & } && { setsid sleep 62 & } ; wait",
            "exec sleep 61",
        ] {
            let c = Command::new(&setsid)
                .args(["sh", "-c", script])
                .current_dir(&d)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
                .unwrap();
            rec.add(c.id()).unwrap();
            rec.save(&path).unwrap();
            kids.push(c);
        }
        // should an assertion fail, the test's own processes are torn down all the same
        let _guard = Guard(rec.clone(), d.join("guard.json"));
        // the first one's workers, once they run: both started and the second in a session of its own (its `setsid`
        // may not have run yet when it is first seen)
        let workers = || -> Vec<i32> {
            members(&rec, &Proc::host())
                .unwrap()
                .iter()
                .map(|m| m.pid)
                .filter(|p| kids.iter().all(|k| i32::try_from(k.id()).unwrap() != *p))
                .collect()
        };
        let own_session = |w: &[i32]| {
            w.iter()
                .any(|w| matches!(Proc::host().stat(*w), Look::Is(s) if s.session == *w))
        };
        let start = Instant::now();
        let worker = loop {
            let w = workers();
            if w.len() == 2 && own_session(&w) {
                break w;
            }
            assert!(
                start.elapsed() < Duration::from_secs(5),
                "the workers did not start, or none leads a session of its own: {w:?}"
            );
            std::thread::sleep(Duration::from_millis(20));
        };
        for w in &worker {
            assert_eq!(fs::read_link(format!("/proc/{w}/cwd")).unwrap(), Path::new("/"));
        }
        // a record of a later pot's: nothing touched
        fs::write(&path, "{\"version\":2,\"boot\":\"x\",\"helpers\":[]}\n").unwrap();
        assert!(matches!(stop_recorded(&path), Teardown::Unknown(e) if e.contains("version 2")));
        assert_eq!(members(&rec, &Proc::host()).unwrap().len(), 4);
        rec.save(&path).unwrap();
        // reaped as they go (they are this test's children), so none is left a zombie
        let reaper = std::thread::spawn(move || {
            for mut k in kids {
                let _ = k.wait();
            }
        });
        assert_eq!(stop_recorded(&path), Teardown::Done);
        reaper.join().unwrap();
        assert!(!path.exists());
        assert_eq!(members(&rec, &Proc::host()), Ok(vec![]));
        // no record: done
        assert_eq!(stop_recorded(&path), Teardown::Done);
        crate::files::remove_tree(&d).unwrap();
    }

    /// On drop: the record saved at the path, then torn down (the test's own processes only).
    struct Guard(Record, PathBuf);

    impl Drop for Guard {
        fn drop(&mut self) {
            if self.0.save(&self.1).is_ok() {
                let _ = stop_recorded(&self.1);
            }
        }
    }

    fn which(name: &str) -> Option<PathBuf> {
        std::env::var_os("PATH")?
            .to_str()?
            .split(':')
            .map(|p| Path::new(p).join(name))
            .find(|p| p.is_file())
    }
}
