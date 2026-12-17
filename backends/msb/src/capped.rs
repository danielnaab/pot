//! A child's stdout into a file of the run's (created exclusively, never through a link) or into memory, with a cap
//! and a deadline: over the cap or past the deadline the child is killed, and a partial file removed. The return
//! channel from the VM (the collect's bundles, status and gits list) goes through here, so a run can't fill the
//! host's disk through it or hold `after` forever.

use std::io::{Read as _, Write as _};
use std::path::Path;
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::time::Duration;

#[derive(Debug, PartialEq, Eq)]
pub enum Outcome {
    /// The child exited (its code, or 128 + a signal), having written BYTES.
    Done { code: u8, bytes: u64, stderr: String },
    /// It wrote more than the cap: killed, nothing kept.
    OverCap(u64),
    /// Past the deadline: killed, nothing kept.
    TimedOut,
    /// It could not run, or its output could not be kept.
    Failed(String),
}

impl Outcome {
    /// The last line the child said on stderr, or how it failed: for a `failed: …` item.
    pub fn why(&self) -> String {
        match self {
            Outcome::Done { code, stderr, .. } => {
                let line = stderr.lines().rev().find(|l| !l.trim().is_empty()).unwrap_or("");
                pot_backend::visible(&format!(
                    "exit {code}{}{line}",
                    if line.is_empty() { "" } else { ": " }
                ))
            }
            Outcome::OverCap(n) => format!("over cap ({n} bytes)"),
            Outcome::TimedOut => "timed out".into(),
            Outcome::Failed(m) => m.clone(),
        }
    }
}

/// What the child reads.
pub enum Input {
    Null,
    Bytes(Vec<u8>),
    /// Another child's stdout (the seed: host tar into the guest's tar).
    Pipe(Stdio),
}

/// Where the output goes.
pub enum Sink<'a> {
    File(&'a Path),
    Memory(&'a mut Vec<u8>),
}

/// The most of a child's stderr kept (its last line is what a message says).
const STDERR_MAX: usize = 64 << 10;

/// `O_NOFOLLOW`, as `OpenOptionsExt::custom_flags` takes it.
pub fn nofollow() -> i32 {
    i32::try_from(rustix::fs::OFlags::NOFOLLOW.bits()).unwrap_or(0)
}

/// Run CMD with STDIN, its stdout into SINK, at most CAP bytes, within TIMEOUT.
pub fn run(cmd: &mut Command, stdin: Input, sink: Sink, cap: u64, timeout: Duration) -> Outcome {
    run_watched(cmd, stdin, sink, cap, timeout, &|_| {})
}

/// [`run`], STARTED told the child's pid once it is started (macOS: an msb client registered with the helpers'
/// supervisor).
#[allow(clippy::too_many_lines)] // the sink's file, the child, its stdin, its two outputs and the deadline, in order
pub fn run_watched(
    cmd: &mut Command,
    stdin: Input,
    sink: Sink,
    cap: u64,
    timeout: Duration,
    started: &dyn Fn(u32),
) -> Outcome {
    use std::os::unix::fs::OpenOptionsExt as _;
    let mut file = None;
    let path = match &sink {
        Sink::File(p) => {
            if p.symlink_metadata().is_ok() {
                return Outcome::Failed(format!("{} is there already", p.display()));
            }
            match std::fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o600)
                .custom_flags(nofollow())
                .open(p)
            {
                Ok(f) => file = Some(f),
                Err(e) => return Outcome::Failed(format!("{}: {e}", p.display())),
            }
            Some(p.to_path_buf())
        }
        Sink::Memory(_) => None,
    };
    let remove = |p: &Option<std::path::PathBuf>| {
        if let Some(p) = p {
            let _ = std::fs::remove_file(p);
        }
    };
    let (stdin_cfg, bytes_in) = match stdin {
        Input::Null => (Stdio::null(), None),
        Input::Bytes(b) => (Stdio::piped(), Some(b)),
        Input::Pipe(p) => (p, None),
    };
    let mut child = match cmd
        .stdin(stdin_cfg)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
    {
        Ok(c) => c,
        Err(e) => {
            remove(&path);
            return Outcome::Failed(format!("can't run {:?}: {e}", cmd.get_program()));
        }
    };
    started(child.id());
    let feeder = bytes_in.map(|data| {
        let mut w = child.stdin.take();
        std::thread::spawn(move || {
            if let Some(w) = w.as_mut() {
                let _ = w.write_all(&data);
            }
        })
    });
    let mut err_pipe = child.stderr.take();
    let errs = std::thread::spawn(move || {
        let mut buf = Vec::new();
        if let Some(e) = err_pipe.as_mut() {
            let mut chunk = [0u8; 8192];
            while let Ok(n) = e.read(&mut chunk) {
                if n == 0 {
                    break;
                }
                if buf.len() < STDERR_MAX {
                    buf.extend_from_slice(&chunk[..n]);
                }
            }
        }
        String::from_utf8_lossy(&buf).into_owned()
    });
    // the deadline: the child is killed (its pid is not reaped before the watchdog has ended, so never reused)
    let pid = rustix::process::Pid::from_child(&child);
    let (done_tx, done_rx) = mpsc::channel::<()>();
    let watchdog = std::thread::spawn(move || {
        if let Err(mpsc::RecvTimeoutError::Timeout) = done_rx.recv_timeout(timeout) {
            let _ = rustix::process::kill_process(pid, rustix::process::Signal::KILL);
            return true;
        }
        false
    });
    let mut out = child.stdout.take();
    let mut sink = sink;
    let mut bytes: u64 = 0;
    let mut over = false;
    let mut write_err = None;
    if let Some(o) = out.as_mut() {
        let mut chunk = vec![0u8; 1 << 16];
        loop {
            let n = match o.read(&mut chunk) {
                Ok(0) | Err(_) => break,
                Ok(n) => n,
            };
            bytes += n as u64;
            if bytes > cap {
                over = true;
                let _ = child.kill();
                break;
            }
            let w = match (&mut sink, file.as_mut()) {
                (Sink::Memory(v), _) => {
                    v.extend_from_slice(&chunk[..n]);
                    Ok(())
                }
                (Sink::File(_), Some(f)) => f.write_all(&chunk[..n]),
                (Sink::File(_), None) => Ok(()),
            };
            if let Err(e) = w {
                write_err = Some(e.to_string());
                let _ = child.kill();
                break;
            }
        }
    }
    drop(out);
    let status = child.wait();
    let _ = done_tx.send(());
    let timed_out = watchdog.join().unwrap_or(false);
    if let Some(f) = feeder {
        let _ = f.join();
    }
    let stderr = errs.join().unwrap_or_default();
    if over {
        remove(&path);
        return Outcome::OverCap(bytes);
    }
    if timed_out {
        remove(&path);
        return Outcome::TimedOut;
    }
    if let Some(e) = write_err {
        remove(&path);
        return Outcome::Failed(e);
    }
    if let Some(f) = file.as_mut() {
        if let Err(e) = f.sync_all() {
            remove(&path);
            return Outcome::Failed(e.to_string());
        }
    }
    match status {
        Ok(s) => Outcome::Done {
            code: crate::exit_code(s),
            bytes,
            stderr,
        },
        Err(e) => {
            remove(&path);
            Outcome::Failed(e.to_string())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn dir(name: &str) -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!("pot-msb-capped-{name}-{}", std::process::id()));
        let _ = pot_backend::files::remove_tree(&d);
        std::fs::create_dir(&d).unwrap();
        d
    }

    fn sh(script: &str) -> Command {
        let mut c = Command::new("sh");
        c.arg("-c").arg(script);
        c
    }

    /// Exactly the cap is kept; one byte over kills the child and removes the file.
    #[test]
    fn the_cap_is_exact() {
        let d = dir("cap");
        let f = d.join("out");
        let o = run(
            &mut sh("head -c 1000 /dev/zero"),
            Input::Null,
            Sink::File(&f),
            1000,
            Duration::from_secs(10),
        );
        assert!(
            matches!(
                o,
                Outcome::Done {
                    code: 0,
                    bytes: 1000,
                    ..
                }
            ),
            "{o:?}"
        );
        assert_eq!(std::fs::metadata(&f).unwrap().len(), 1000);
        std::fs::remove_file(&f).unwrap();
        let o = run(
            &mut sh("head -c 1001 /dev/zero; sleep 30"),
            Input::Null,
            Sink::File(&f),
            1000,
            Duration::from_secs(10),
        );
        assert_eq!(o, Outcome::OverCap(1001));
        assert_eq!(o.why(), "over cap (1001 bytes)");
        assert!(f.symlink_metadata().is_err());
        let _ = pot_backend::files::remove_tree(&d);
    }

    /// Never through a link: a link where the output goes is refused, and what it names is untouched.
    #[test]
    fn never_through_a_link() {
        let d = dir("link");
        std::fs::write(d.join("target"), "kept").unwrap();
        std::os::unix::fs::symlink(d.join("target"), d.join("out")).unwrap();
        let o = run(
            &mut sh("echo x"),
            Input::Null,
            Sink::File(&d.join("out")),
            10,
            Duration::from_secs(10),
        );
        assert!(matches!(o, Outcome::Failed(_)), "{o:?}");
        assert_eq!(std::fs::read_to_string(d.join("target")).unwrap(), "kept");
        let _ = pot_backend::files::remove_tree(&d);
    }

    /// The deadline kills, and a child that keeps its output open is not waited for past it.
    #[test]
    fn the_deadline_kills() {
        let mut v = Vec::new();
        let start = std::time::Instant::now();
        let o = run(
            &mut sh("echo a; exec sleep 30"),
            Input::Null,
            Sink::Memory(&mut v),
            100,
            Duration::from_millis(300),
        );
        assert_eq!(o, Outcome::TimedOut);
        assert!(start.elapsed() < Duration::from_secs(10));
    }

    #[test]
    fn stdin_status_and_stderr() {
        let mut v = Vec::new();
        let o = run(
            &mut sh("cat; echo oops >&2; exit 3"),
            Input::Bytes(b"in".to_vec()),
            Sink::Memory(&mut v),
            100,
            Duration::from_secs(10),
        );
        assert_eq!(v, b"in");
        assert_eq!(o.why(), "exit 3: oops");
        let o = run(
            &mut sh("kill -TERM $$"),
            Input::Null,
            Sink::Memory(&mut v),
            100,
            Duration::from_secs(10),
        );
        assert!(matches!(o, Outcome::Done { code: 143, .. }), "{o:?}");
    }
}
