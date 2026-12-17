//! The helpers' supervisor on macOS (lead decision 7; design §5; review H1, M2, M3, M6), in place of Linux's helpers'
//! holder ([`crate::holder::Helpers`]): macOS has no PID namespace whose end takes every helper, so the helpers run in
//! a session of their own, led by `pot-msb supervise`, and its end kills every process left in that session.
//!
//! `run` starts it ([`Session::start`]) with `RUNDIR/msb/run.lock`'s open file as its stdin (so the lock, which is the
//! open file's, stays held while the supervisor lives: `after` and `cleanup` see 75 until it has exited, M3) and one
//! end of a socket pair as its stdout, the channel both ways. It calls `setsid`, reads the helpers to start (one JSON
//! line, [`Spec`]), writes `msb/helpers-session` (0600, whole: `session SID START BOOT`, its pid, which is the
//! session's id, its start time in microseconds, `kern.bootsessionuuid`), starts each helper as its child, each in a
//! process group of its own in the session, waits for their sockets and answers `ready SID`. Then `client PID` lines
//! register each msb client `run` starts (M2). The channel's end (EOF: `run` ended it, or `run` is gone) or SIGTERM
//! ends it: the registered clients that are still the same process (the pinned msb, the same start time) get SIGTERM,
//! then SIGKILL after 2 s, and the session is torn down. Then it answers `gone` (and removes the record) or `kept WHY`
//! (and keeps it), and exits.
//!
//! **Teardown, live leader** ([`teardown`]): list the caller's processes in the session; SIGKILL each process group
//! but the supervisor's own, and the members of its own group one by one; again, every 50 ms, until none but the
//! supervisor is left, 10 s at most (M6). A descendant that moved to a group of its own, or forks while the teardown
//! runs, is in the session still, and caught by a later round. One that called `setsid` itself has left the session,
//! and is not torn down (documented).
//!
//! **Teardown from the record** ([`end_recorded`], the supervisor gone: SIGKILLed): only while the boot session is the
//! recorded one, the session's leader, if there, has the recorded start time, and every process in the session started
//! at or after it (H1: a session id names nothing once its last member is gone, and could be taken again); else
//! whether the session is the run's can't be told, and nothing is signalled. A record of another boot is a session
//! already gone.
//!
//! Every signal goes through [`Target`], which refuses 0, 1, negative values and the caller's own pid, group and
//! session.

use std::fs;
use std::io::{BufRead as _, BufReader, Read as _, Write as _};
use std::os::fd::OwnedFd;
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitCode, Stdio};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use pot_backend::files::{read_own, write_whole};
use rustix::process::Signal;
use serde::{Deserialize, Serialize};

use crate::machine::Proc;
use crate::procs::{self, Read, Target};

/// `msb/helpers-session`: the supervisor's record.
pub const RECORD: &str = "helpers-session";

/// How long a teardown may take (Linux's holder waits as long).
const TEARDOWN: Duration = Duration::from_secs(10);
/// How often a teardown or a wait looks again.
const POLL: Duration = Duration::from_millis(50);
/// How long the helpers' sockets may take to appear.
const SOCKETS: Duration = Duration::from_secs(5);
/// How long a registered msb client has between SIGTERM and SIGKILL.
const CLIENT_GRACE: Duration = Duration::from_secs(2);

/// A helper to start: its argv, in CWD, with only the caller's variables KEEP names, its stdout and stderr appended to
/// the files named (each a regular file of the caller's, never through a link; None: `/dev/null`), and the sockets it
/// makes, waited for up to 5 s.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Helper {
    pub argv: Vec<String>,
    pub cwd: PathBuf,
    pub keep: Vec<String>,
    pub stdout: Option<PathBuf>,
    pub stderr: Option<PathBuf>,
    pub sockets: Vec<PathBuf>,
}

/// What `run` sends first: the pinned msb (a registered client must be it) and the helpers.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
struct Spec {
    msb: Option<PathBuf>,
    helpers: Vec<Helper>,
}

/// The record's line: the session's id (the supervisor's pid), the supervisor's start time, the boot session.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Recorded {
    pub sid: i32,
    pub start: u64,
    pub boot: String,
}

impl Recorded {
    #[must_use]
    pub fn line(&self) -> String {
        format!("session {} {} {}\n", self.sid, self.start, self.boot)
    }

    /// The line [`Recorded::line`] wrote, read back strictly.
    #[must_use]
    pub fn parse(s: &str) -> Option<Recorded> {
        let s = s.strip_suffix('\n')?;
        let f: Vec<&str> = s.split(' ').collect();
        let [tag, sid, start, boot] = f[..] else {
            return None;
        };
        let digits = |x: &str| !x.is_empty() && x.bytes().all(|b| b.is_ascii_digit());
        if !digits(sid) || !digits(start) {
            return None;
        }
        let sid: i32 = sid.parse().ok().filter(|p| *p > 1)?;
        let start: u64 = start.parse().ok()?;
        (tag == "session" && procs::is_uuid(boot)).then(|| Recorded {
            sid,
            start,
            boot: boot.to_string(),
        })
    }
}

/// What the record at a path holds.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Record {
    None,
    Session(Recorded),
    /// Not a record pot-msb wrote (an empty file included: pot-msb writes it whole).
    Other,
}

/// The record at PATH, never through a link.
///
/// # Errors
///
/// It can't be read.
pub fn read_record(path: &Path) -> Result<Record, String> {
    match read_own(path) {
        Ok(b) => Ok(String::from_utf8(b)
            .ok()
            .and_then(|t| Recorded::parse(&t))
            .map_or(Record::Other, Record::Session)),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(Record::None),
        Err(e) => Err(e.to_string()),
    }
}

/// Remove the record at PATH while it still holds R's line.
fn remove_record(path: &Path, r: &Recorded) -> Result<(), String> {
    if read_own(path).ok().as_deref() == Some(r.line().as_bytes()) {
        fs::remove_file(path).map_err(|e| format!("{}: {e}", path.display()))?;
    }
    Ok(())
}

// ---------------------------------------------------------------------------------------------------------------
// run's side

/// The helpers' session, as `run` holds it: the supervisor (its child) and its end of the channel.
pub struct Session {
    pub sid: i32,
    child: Option<Child>,
    stream: Option<UnixStream>,
    record: PathBuf,
}

impl Session {
    /// Start the supervisor (this program's `supervise`) for `MSB_DIR` (`RUNDIR/msb`), its stdin LOCK (`run.lock`, held),
    /// MSB the pinned msb its clients must be, and start HELPERS in its session. A record already there is a refusal.
    ///
    /// # Errors
    ///
    /// The supervisor or a helper did not start (said why); what did start is torn down.
    pub fn start(msb_dir: &Path, lock: &fs::File, msb: &Path, helpers: &[Helper]) -> Result<Session, String> {
        let exe = std::env::current_exe().map_err(|e| format!("this program's path: {e}"))?;
        Session::start_with(&exe, msb_dir, lock, Some(msb), helpers)
    }

    /// [`Session::start`], with EXE as pot-msb.
    pub(crate) fn start_with(
        exe: &Path,
        msb_dir: &Path,
        lock: &fs::File,
        msb: Option<&Path>,
        helpers: &[Helper],
    ) -> Result<Session, String> {
        let record = msb_dir.join(RECORD);
        if record.symlink_metadata().is_ok() {
            return Err(format!(
                "{} names the helpers' session of an earlier start, which may still run: run cleanup, then prepare \
                 again",
                record.display()
            ));
        }
        let (ours, theirs) = UnixStream::pair().map_err(|e| format!("the supervisor's channel: {e}"))?;
        let lock = lock.try_clone().map_err(|e| format!("run.lock: {e}"))?;
        let child = Command::new(exe)
            .arg("supervise")
            .arg(msb_dir)
            .stdin(Stdio::from(lock))
            .stdout(Stdio::from(OwnedFd::from(theirs)))
            .spawn()
            .map_err(|e| format!("can't start the helpers' supervisor ({}): {e}", exe.display()))?;
        let mut s = Session {
            sid: 0,
            child: Some(child),
            stream: Some(ours),
            record,
        };
        let spec = Spec {
            msb: msb.map(Path::to_path_buf),
            helpers: helpers.to_vec(),
        };
        let answer = s
            .send(&format!("{}\n", serde_json::json!(spec)))
            .and_then(|()| s.answer(Duration::from_secs(60)));
        match answer {
            Ok(Some(a)) if a.starts_with("ready ") => {
                s.sid = a["ready ".len()..]
                    .parse()
                    .map_err(|_| format!("the helpers' supervisor said {a:?}"))?;
                Ok(s)
            }
            Ok(Some(a)) if a.starts_with("error ") => {
                let _ = s.end_inner();
                Err(a["error ".len()..].to_string())
            }
            Ok(a) => {
                let why = s.end_inner().err();
                Err(format!(
                    "the helpers' supervisor did not start{}{}",
                    a.map(|a| format!(" (it said {a:?})")).unwrap_or_default(),
                    why.map(|w| format!(": {w}")).unwrap_or_default()
                ))
            }
            Err(e) => {
                let why = s.end_inner().err();
                Err(format!(
                    "the helpers' supervisor: {e}{}",
                    why.map(|w| format!("; {w}")).unwrap_or_default()
                ))
            }
        }
    }

    fn send(&mut self, line: &str) -> Result<(), String> {
        let s = self.stream.as_mut().ok_or("the helpers' supervisor has ended")?;
        s.write_all(line.as_bytes())
            .map_err(|e| format!("the helpers' supervisor's channel: {e}"))
    }

    /// The supervisor's next line, within WAIT; None at its end.
    fn answer(&mut self, wait: Duration) -> Result<Option<String>, String> {
        let s = self.stream.as_ref().ok_or("the helpers' supervisor has ended")?;
        s.set_read_timeout(Some(wait)).map_err(|e| e.to_string())?;
        let mut line = String::new();
        // one byte at a time, so nothing past the line is taken from the channel
        let mut r = BufReader::with_capacity(1, s);
        match r.read_line(&mut line) {
            Ok(0) => Ok(None),
            Ok(_) => Ok(Some(line.trim_end_matches('\n').to_string())),
            Err(e) => Err(format!(
                "no answer from the helpers' supervisor in {} s ({e})",
                wait.as_secs()
            )),
        }
    }

    /// Register PID, an msb client `run` started: killed at the session's end while it is still that process.
    ///
    /// # Errors
    ///
    /// The supervisor can't be told (it has ended).
    pub fn register(&mut self, pid: u32) -> Result<(), String> {
        self.send(&format!("client {pid}\n"))
    }

    /// End it: the channel closed, the supervisor tears the session down and says whether every process in it is
    /// gone. A supervisor gone without saying (SIGKILLed): the session is ended from its record ([`end_recorded`]).
    ///
    /// # Errors
    ///
    /// Not confirmed gone (the record kept), with what to do.
    pub fn end(mut self) -> Result<(), String> {
        self.end_inner()
    }

    fn end_inner(&mut self) -> Result<(), String> {
        let Some(mut child) = self.child.take() else {
            return Ok(());
        };
        let mut said = None;
        if let Some(s) = self.stream.as_ref() {
            let _ = s.shutdown(std::net::Shutdown::Write);
            while let Ok(Some(l)) = self.answer(TEARDOWN + CLIENT_GRACE + Duration::from_secs(10)) {
                said = Some(l);
            }
        }
        self.stream = None;
        let pid = child.id();
        let deadline = Instant::now() + Duration::from_secs(5);
        while matches!(child.try_wait(), Ok(None)) {
            if Instant::now() >= deadline {
                return Err(format!(
                    "the helpers' supervisor (pid {pid}) has not exited: run cleanup again once it has"
                ));
            }
            std::thread::sleep(POLL);
        }
        match said.as_deref() {
            Some("gone") => Ok(()),
            Some(l) if l.starts_with("kept ") => Err(l["kept ".len()..].to_string()),
            _ => end_recorded(&self.record),
        }
    }
}

impl Drop for Session {
    fn drop(&mut self) {
        let _ = self.end_inner();
    }
}

// ---------------------------------------------------------------------------------------------------------------
// after's and cleanup's side

/// End the helpers' session RECORD names (a killed supervisor's, for `after` and `cleanup`): none recorded is done;
/// a record of another boot names a session already gone (removed); else the session is torn down only while it can
/// be told to be the run's, then the record is removed.
///
/// # Errors
///
/// Not confirmed gone, the record kept, saying what to do.
pub fn end_recorded(record: &Path) -> Result<(), String> {
    let r = match read_record(record)? {
        Record::None => return Ok(()),
        Record::Other => {
            return Err(format!(
                "{} is not a helpers' session's record: if no helper of the run's runs, remove it",
                record.display()
            ));
        }
        Record::Session(r) => r,
    };
    if procs::boot_session()? != r.boot {
        return remove_record(record, &r);
    }
    let deadline = Instant::now() + TEARDOWN;
    loop {
        let members = procs::in_session(r.sid)?;
        if members.is_empty() {
            return remove_record(record, &r);
        }
        untold(&r, &members).map_err(|why| {
            format!(
                "the helpers' session {} can't be told to be the run's ({why}): nothing was signalled; if no helper \
                 of the run's runs, remove {}",
                r.sid,
                record.display()
            )
        })?;
        if Instant::now() >= deadline {
            return Err(still(&members));
        }
        let mut groups: Vec<i32> = members.iter().map(|m| m.pgid).collect();
        groups.sort_unstable();
        groups.dedup();
        for g in groups {
            let t = Target::new(g).map_err(|e| format!("the helpers' session {}: {e}", r.sid))?;
            let _ = procs::killpg(t, Signal::KILL);
        }
        std::thread::sleep(POLL);
    }
}

/// Why MEMBERS can't be told to be R's session, if they can't: the leader there with another start time, or a member
/// that started before the leader did.
fn untold(r: &Recorded, members: &[procs::Facts]) -> Result<(), String> {
    for m in members {
        if m.pid == r.sid && m.start != r.start {
            return Err(format!(
                "pid {} leads it, started at another time than the recorded one",
                m.pid
            ));
        }
        if m.start < r.start {
            return Err(format!("pid {} in it started before its supervisor", m.pid));
        }
    }
    Ok(())
}

fn still(members: &[procs::Facts]) -> String {
    format!(
        "the helpers' session still holds pid {} after SIGKILL; run cleanup again once they have exited",
        members
            .iter()
            .map(|m| m.pid.to_string())
            .collect::<Vec<_>>()
            .join(", ")
    )
}

// ---------------------------------------------------------------------------------------------------------------
// the supervisor

/// `pot-msb supervise MSB_DIR`: the supervisor's whole life. Its exit: 0 once the session is confirmed gone, 1 when
/// not (said on the channel), 2 when it could not start.
#[must_use]
pub fn main(dir: &Path) -> ExitCode {
    let out = std::io::stdout();
    let stream = match std::os::fd::AsFd::as_fd(&out).try_clone_to_owned() {
        Ok(fd) => UnixStream::from(fd),
        Err(e) => {
            eprintln!("pot-msb supervise: its channel: {e}");
            return ExitCode::from(2);
        }
    };
    let mut sup = Supervisor {
        stream,
        pending: vec![],
        children: vec![],
        clients: vec![],
        msb: None,
        me: 0,
    };
    // first, so a SIGTERM while the helpers start ends the session once they have
    let term = Arc::new(AtomicBool::new(false));
    for sig in [signal_hook::consts::SIGTERM, signal_hook::consts::SIGHUP] {
        let _ = signal_hook::flag::register(sig, Arc::clone(&term));
    }
    let (record, r) = match sup.begin(dir) {
        Ok(x) => x,
        Err(e) => {
            // whatever started is torn down, then the record (if this supervisor wrote it) removed
            let left = sup
                .teardown()
                .and_then(|()| match read_record(&dir.join(RECORD)) {
                    Ok(Record::Session(r)) if r.sid == sup.me => remove_record(&dir.join(RECORD), &r),
                    _ => Ok(()),
                });
            let _ = sup.say(&format!("error {e}"));
            return ExitCode::from(if left.is_ok() { 2 } else { 1 });
        }
    };
    sup.serve(&term);
    sup.end_clients();
    match sup.teardown().and_then(|()| remove_record(&record, &r)) {
        Ok(()) => {
            let _ = sup.say("gone");
            ExitCode::SUCCESS
        }
        Err(e) => {
            let _ = sup.say(&format!("kept {e}"));
            ExitCode::from(1)
        }
    }
}

struct Supervisor {
    stream: UnixStream,
    pending: Vec<u8>,
    children: Vec<Child>,
    clients: Vec<Proc>,
    /// The pinned msb's real path.
    msb: Option<PathBuf>,
    /// This process's pid: the session's id once `setsid` is done.
    me: i32,
}

impl Supervisor {
    fn say(&mut self, line: &str) -> std::io::Result<()> {
        self.stream.write_all(format!("{line}\n").as_bytes())
    }

    /// The channel's next line, within WAIT; None at EOF or after WAIT.
    fn line(&mut self, wait: Duration) -> Result<Option<String>, std::io::Error> {
        let deadline = Instant::now() + wait;
        loop {
            if let Some(i) = self.pending.iter().position(|b| *b == b'\n') {
                let l: Vec<u8> = self.pending.drain(..=i).collect();
                return Ok(Some(String::from_utf8_lossy(&l[..i]).into_owned()));
            }
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Ok(None);
            }
            self.stream.set_read_timeout(Some(left.min(POLL)))?;
            let mut buf = [0u8; 512];
            match self.stream.read(&mut buf) {
                Ok(0) => return Err(std::io::ErrorKind::UnexpectedEof.into()),
                Ok(n) => self.pending.extend_from_slice(&buf[..n]),
                // nothing yet: again, until WAIT is up
                Err(e)
                    if matches!(
                        e.kind(),
                        std::io::ErrorKind::WouldBlock
                            | std::io::ErrorKind::TimedOut
                            | std::io::ErrorKind::Interrupted
                    ) => {}
                Err(e) => return Err(e),
            }
        }
    }

    /// Everything up to `ready`: the lock checked, the session made, the spec read, the record written, the helpers
    /// started and their sockets there.
    fn begin(&mut self, dir: &Path) -> Result<(PathBuf, Recorded), String> {
        check_lock(dir)?;
        rustix::process::setsid().map_err(|e| format!("setsid: {e}"))?;
        self.me = rustix::process::getpid().as_raw_nonzero().get();
        let spec = match self.line(Duration::from_secs(10)) {
            Ok(Some(l)) => l,
            Ok(None) => return Err("no helpers were sent in 10 s".into()),
            Err(e) => return Err(format!("the channel: {e}")),
        };
        let spec: Spec = serde_json::from_str(&spec).map_err(|e| format!("the helpers sent: {e}"))?;
        self.msb = match &spec.msb {
            Some(m) => Some(fs::canonicalize(m).map_err(|e| format!("the pinned msb {}: {e}", m.display()))?),
            None => None,
        };
        let Read::Facts(f) = procs::facts(self.me)? else {
            return Err("this process can't be read".into());
        };
        let r = Recorded {
            sid: self.me,
            start: f.start,
            boot: procs::boot_session()?,
        };
        let record = dir.join(RECORD);
        if record.symlink_metadata().is_ok() {
            return Err(format!(
                "{} is there already: run cleanup, then prepare again",
                record.display()
            ));
        }
        write_whole(&record, r.line().as_bytes(), 0o600).map_err(|e| format!("{}: {e}", record.display()))?;
        for h in &spec.helpers {
            let c = start_helper(h)?;
            self.children.push(c);
        }
        self.wait_sockets(&spec.helpers)?;
        self.say(&format!("ready {}", self.me))
            .map_err(|e| format!("the channel: {e}"))?;
        Ok((record, r))
    }

    fn wait_sockets(&mut self, helpers: &[Helper]) -> Result<(), String> {
        use std::os::unix::fs::FileTypeExt as _;
        let start = Instant::now();
        let up = |p: &PathBuf| p.symlink_metadata().is_ok_and(|m| m.file_type().is_socket());
        loop {
            if helpers.iter().flat_map(|h| &h.sockets).all(up) {
                return Ok(());
            }
            for (h, c) in helpers.iter().zip(&mut self.children) {
                if let Ok(Some(s)) = c.try_wait() {
                    return Err(format!(
                        "{} exited ({s}) before it was ready: {}",
                        h.argv[0],
                        last_line(h)
                    ));
                }
            }
            if start.elapsed() >= SOCKETS {
                let h = helpers
                    .iter()
                    .find(|h| !h.sockets.iter().all(up))
                    .map_or("a helper", |h| h.argv[0].as_str());
                return Err(format!("{h} did not make its socket in {} s", SOCKETS.as_secs()));
            }
            std::thread::sleep(Duration::from_millis(10));
        }
    }

    /// Serve the channel until its EOF or a signal in TERM.
    fn serve(&mut self, term: &AtomicBool) {
        while !term.load(Ordering::Relaxed) {
            for c in &mut self.children {
                let _ = c.try_wait();
            }
            match self.line(POLL) {
                Ok(Some(l)) => self.request(&l),
                Ok(None) => {}
                Err(_) => return,
            }
        }
    }

    fn request(&mut self, l: &str) {
        let Some(pid) = l.strip_prefix("client ").and_then(|p| p.parse::<i32>().ok()) else {
            eprintln!("pot-msb supervise: not a request: {}", pot_backend::visible(l));
            return;
        };
        match self.client(pid) {
            Ok(p) => self.clients.push(p),
            Err(e) => eprintln!("pot-msb supervise: client {pid} not registered: {e}"),
        }
    }

    /// PID as a client: the pinned msb's, the caller's, a pid that may be signalled.
    fn client(&self, pid: i32) -> Result<Proc, String> {
        Target::new(pid)?;
        let msb = self.msb.as_deref().ok_or("no msb was named")?;
        let Read::Facts(f) = procs::facts(pid)? else {
            return Err("not a live process of this user's".into());
        };
        if procs::exe(pid).as_deref() != Some(msb) {
            return Err("not the pinned msb".into());
        }
        // the same process before and after its executable was read
        match procs::facts(pid)? {
            Read::Facts(g) if g.start == f.start => Ok(Proc { pid, start: f.start }),
            _ => Err("not a live process of this user's".into()),
        }
    }

    /// Whether P is still the client registered: the pinned msb, the same start time.
    fn same_client(&self, p: Proc) -> bool {
        matches!(procs::facts(p.pid), Ok(Read::Facts(f)) if f.start == p.start)
            && procs::exe(p.pid).as_deref() == self.msb.as_deref()
    }

    /// SIGTERM to every registered client that is still the same process, SIGKILL to those left after 2 s.
    fn end_clients(&mut self) {
        let clients = std::mem::take(&mut self.clients);
        let signal = |sig| {
            for p in &clients {
                if self.same_client(*p) {
                    if let Ok(t) = Target::new(p.pid) {
                        let _ = procs::kill(t, sig);
                    }
                }
            }
        };
        signal(Signal::TERM);
        let deadline = Instant::now() + CLIENT_GRACE;
        while clients.iter().any(|p| self.same_client(*p)) && Instant::now() < deadline {
            std::thread::sleep(POLL);
        }
        signal(Signal::KILL);
    }

    /// The live leader's teardown: every process left in its session killed, until none but itself is left.
    fn teardown(&mut self) -> Result<(), String> {
        if self.me == 0 {
            // setsid never ran: nothing was started
            return Ok(());
        }
        teardown(self.me, &mut self.children)
    }
}

/// SID's teardown by its live leader (this process; its CHILDREN reaped as they exit): SIGKILL each other group of the
/// session and each other member of its own, every 50 ms, until none but it is left, 10 s at most.
fn teardown(sid: i32, children: &mut [Child]) -> Result<(), String> {
    let deadline = Instant::now() + TEARDOWN;
    loop {
        for c in children.iter_mut() {
            let _ = c.try_wait();
        }
        let members = procs::in_session(sid)?;
        if members.is_empty() {
            return Ok(());
        }
        if Instant::now() >= deadline {
            return Err(still(&members));
        }
        let mut groups: Vec<i32> = members.iter().map(|m| m.pgid).filter(|g| *g != sid).collect();
        groups.sort_unstable();
        groups.dedup();
        for g in groups {
            if let Ok(t) = Target::new(g) {
                let _ = procs::killpg(t, Signal::KILL);
            }
        }
        for m in members.iter().filter(|m| m.pgid == sid) {
            if let Ok(t) = Target::new(m.pid) {
                let _ = procs::kill(t, Signal::KILL);
            }
        }
        std::thread::sleep(POLL);
    }
}

/// The supervisor's stdin must be DIR's `run.lock` (the same file), which `run` holds.
fn check_lock(dir: &Path) -> Result<(), String> {
    let path = dir.join("run.lock");
    let stdin = std::io::stdin();
    let s = rustix::fs::fstat(std::os::fd::AsFd::as_fd(&stdin)).map_err(|e| format!("its stdin: {e}"))?;
    let m = rustix::fs::lstat(&path).map_err(|e| format!("{}: {e}", path.display()))?;
    let file = rustix::fs::FileType::from_raw_mode(m.st_mode) == rustix::fs::FileType::RegularFile;
    if !file || (s.st_dev, s.st_ino) != (m.st_dev, m.st_ino) {
        return Err(format!("its stdin is not {}", path.display()));
    }
    Ok(())
}

/// Start H in a process group of its own (in the supervisor's session).
fn start_helper(h: &Helper) -> Result<Child, String> {
    use std::os::unix::process::CommandExt as _;
    let Some((prog, args)) = h.argv.split_first() else {
        return Err("a helper with no argv".into());
    };
    let mut c = Command::new(prog);
    c.args(args).current_dir(&h.cwd).env_clear();
    for k in &h.keep {
        if let Some(v) = std::env::var_os(k) {
            c.env(k, v);
        }
    }
    c.stdin(Stdio::null())
        .stdout(output(h.stdout.as_deref())?)
        .stderr(output(h.stderr.as_deref())?)
        .process_group(0)
        .spawn()
        .map_err(|e| format!("can't start {prog}: {e}"))
}

/// PATH opened for appending, a regular file never reached through a link; None: `/dev/null`.
fn output(path: Option<&Path>) -> Result<Stdio, String> {
    use std::os::unix::fs::OpenOptionsExt as _;
    let Some(p) = path else { return Ok(Stdio::null()) };
    let f = fs::OpenOptions::new()
        .append(true)
        .custom_flags(crate::capped::nofollow())
        .open(p)
        .map_err(|e| format!("{}: {e}", p.display()))?;
    match f.metadata() {
        Ok(m) if m.is_file() => Ok(Stdio::from(f)),
        _ => Err(format!("{}: not a regular file", p.display())),
    }
}

/// H's stderr's last line, for a helper that did not start.
fn last_line(h: &Helper) -> String {
    let said = h
        .stderr
        .as_deref()
        .and_then(|p| read_own(p).ok())
        .unwrap_or_default();
    let said = String::from_utf8_lossy(&said);
    said.lines()
        .last()
        .map_or("(nothing in its log)".to_string(), pot_backend::visible)
}

#[cfg(test)]
#[allow(clippy::many_single_char_names)] // a test's pids (a, b, c), its session (s) and record (r)
mod tests;
