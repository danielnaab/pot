//! A run's msb processes on macOS, each under the backend's Seatbelt profile ([`crate::darwin::PROFILE`]), in place of
//! Linux's bubblewrap in the run's holder: `sandbox-exec -f RUNDIR/msb/msb.sb -D K=V… MSB ARGS`, its environment
//! `HOME` and `MSB_HOME` (the run's short link to `RUNDIR/msb/home`), `TMPDIR` (a folder in it) and
//! `PATH=/nonexistent`, nothing of the caller's. The VM's machine daemonizes out of every process group pot-msb
//! makes, so it is found by its command line every time ([`crate::machine::find`]), never by a record, and signalled
//! only after msb confirmed its stop ([`Seatbelt::wait_machine`]). Each msb client a `run` starts is registered with
//! the helpers' supervisor ([`crate::supervise::Session`]), which kills those left when `run` is gone.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use crate::config::Config;
use crate::darwin::{self, Params, Short};
use crate::supervise::{Helper, Session};

/// How long a machine has to go once msb confirmed its stop, before SIGKILL (Linux's wait).
const MACHINE_WAIT: Duration = Duration::from_secs(30);

/// The helpers' session of a `run`, shared by the run's helpers' guard (which ends it) and its VM (which registers
/// each msb client with it while it runs).
pub type Shared = Arc<Mutex<Option<Session>>>;

/// msb for one run's VM, under Seatbelt.
pub struct Seatbelt {
    sandbox: String,
    /// The pinned msb's real path.
    pub msb: PathBuf,
    profile: PathBuf,
    params: Params,
    pub short: Short,
    /// The run's `msb/home` (its real path), which the link names.
    pub home: PathBuf,
    pub session: Shared,
}

/// The profile at PATH: written whole (0600) unless it already holds [`darwin::PROFILE`].
///
/// # Errors
///
/// It can't be written.
pub fn place_profile(path: &Path) -> Result<(), String> {
    if pot_backend::files::read_own(path).ok().as_deref() == Some(darwin::PROFILE.as_bytes()) {
        return Ok(());
    }
    pot_backend::files::write_whole(path, darwin::PROFILE.as_bytes(), 0o600)
        .map_err(|e| format!("{}: {e}", path.display()))
}

fn real(p: &str, what: &str) -> Result<PathBuf, String> {
    fs::canonicalize(p).map_err(|e| format!("{what} {p}: {e}"))
}

impl Seatbelt {
    /// The run's msb under Seatbelt: DIR is `RUNDIR/msb` (its real path), NAME the VM's, STORE the run's guest store
    /// (the plan's: launch.json's `guestStore`, which prepare checked), the profile's `STORE`. The short folder is made
    /// (0700) when it is not there and checked (the caller's alone), the profile placed, the links checked or made
    /// (the routes' only with ROUTES).
    ///
    /// # Errors
    ///
    /// The config names no sandbox-exec, msb, short folder or signing identifier; the plan no guest store; the short
    /// folder is not the caller's alone; a link of another's is in the way.
    pub fn new(
        cfg: &Config,
        dir: &Path,
        name: &str,
        store: Option<&str>,
        routes: bool,
    ) -> Result<Seatbelt, String> {
        let sandbox = cfg.sandbox_exec()?.to_string();
        let msb = real(cfg.msb()?, "msb")?;
        let short_dir = cfg.short_dir()?;
        darwin::make_dir(&short_dir)?;
        let short_dir = real(&short_dir.to_string_lossy(), "the msb backend's short folder")?;
        let short =
            Short::new(&short_dir, name).ok_or("msb/name is not a name pot-msb made (run prepare first)")?;
        let store = store.ok_or("the run's plan names no guest store (launch.json's guestStore)")?;
        let msb_id = cfg
            .msb_signing_id
            .clone()
            .ok_or("the backend's --config names no msbSigningId (the pinned msb's signing identifier)")?;
        let pkg = darwin::msb_package(&msb)?;
        let image = cfg.image.as_deref().map_or_else(
            || PathBuf::from("/nonexistent"),
            |i| fs::canonicalize(i).unwrap_or_else(|_| i.into()),
        );
        let profile = dir.join("msb.sb");
        place_profile(&profile)?;
        let (home, vsock) = (dir.join("home"), dir.join("vsock"));
        darwin::link(&short.home, &home)?;
        if routes {
            darwin::link(&short.vsock, &vsock)?;
        }
        Ok(Seatbelt {
            sandbox,
            params: Params {
                msb_pkg: pkg,
                msb_home: home.clone(),
                image,
                store: real(store, "the guest store")?,
                vsock,
                vsock_link: short_dir,
                link_home: short.home.clone(),
                link_vsock: short.vsock.clone(),
                msb_id,
                tty: "/dev/null".into(),
            },
            msb,
            profile,
            short,
            home,
            session: Arc::new(Mutex::new(None)),
        })
    }

    /// `msb ARGS` under the profile: TTY the caller's terminal (`exec -t`), else `/dev/null`; GROUP, in a process
    /// group of its own (an exec with no terminal: no signal of the caller's terminal reaches it, as Linux's
    /// `--new-session`).
    pub fn command(&self, tty: Option<&Path>, group: bool, args: &[String]) -> Command {
        use std::os::unix::process::CommandExt as _;
        let mut params = self.params.clone();
        if let Some(t) = tty {
            params.tty = t.to_path_buf();
        }
        let full = darwin::sandbox_argv(
            &self.sandbox,
            &self.profile,
            &params,
            &self.msb.to_string_lossy(),
            args,
        );
        let mut c = Command::new(&full[0]);
        c.args(&full[1..])
            .env_clear()
            .env("HOME", &self.short.home)
            .env("MSB_HOME", &self.short.home)
            .env("TMPDIR", self.short.home.join("tmp"))
            .env("PATH", "/nonexistent");
        if group {
            c.process_group(0);
        }
        c
    }

    /// Start the run's helpers' session for DIR (`RUNDIR/msb`), LOCK (`run.lock`, held), with HELPERS: the clients it
    /// accepts run this Seatbelt's sandbox-exec or its msb, the ones [`Seatbelt::command`] starts (review round 2,
    /// L-d). Kept in [`Seatbelt::session`].
    ///
    /// # Errors
    ///
    /// The supervisor or a helper did not start (said why).
    pub fn start_session(&self, dir: &Path, lock: &fs::File, helpers: &[Helper]) -> Result<(), String> {
        let exe = std::env::current_exe().map_err(|e| format!("this program's path: {e}"))?;
        self.start_session_with(&exe, dir, lock, helpers)
    }

    /// [`Seatbelt::start_session`], with EXE as pot-msb.
    pub(crate) fn start_session_with(
        &self,
        exe: &Path,
        dir: &Path,
        lock: &fs::File,
        helpers: &[Helper],
    ) -> Result<(), String> {
        let session = Session::start_with(
            exe,
            dir,
            lock,
            Some(&self.msb),
            Some(Path::new(&self.sandbox)),
            helpers,
        )?;
        if let Ok(mut slot) = self.session.lock() {
            *slot = Some(session);
        }
        Ok(())
    }

    /// A Seatbelt for a test of its session: SANDBOX as its sandbox-exec, MSB as its msb, in DIR (nothing placed).
    #[cfg(test)]
    pub(crate) fn for_test(sandbox: &Path, msb: &Path, dir: &Path) -> Seatbelt {
        Seatbelt {
            sandbox: sandbox.to_string_lossy().into_owned(),
            msb: msb.to_path_buf(),
            profile: dir.join("msb.sb"),
            params: Params {
                msb_pkg: dir.into(),
                msb_home: dir.into(),
                image: dir.into(),
                store: dir.into(),
                vsock: dir.into(),
                vsock_link: dir.into(),
                link_home: dir.into(),
                link_vsock: dir.into(),
                msb_id: String::new(),
                tty: "/dev/null".into(),
            },
            short: Short::new(dir, "pot-7446-dead002f").unwrap(),
            home: dir.into(),
            session: Arc::new(Mutex::new(None)),
        }
    }

    /// PID, an msb client just started (still sandbox-exec, which execs msb once the profile is applied), registered
    /// with the run's helpers' supervisor at once (review round 1, M2: no window between its start and its
    /// registration): killed at the session's end while it is still that process. No session (after, cleanup):
    /// nothing; they end a killed run's clients themselves ([`Seatbelt::end_clients`]).
    pub fn register(&self, pid: u32) {
        if let Ok(mut s) = self.session.lock() {
            if let Some(session) = s.as_mut() {
                let _ = session.register(pid);
            }
        }
    }

    /// Wait until no machine of VM NAME runs (msb's VM process outlives `stop` for a moment); SIGKILL after 30 s, each
    /// only while it is still that machine. Only ever after a stop msb said succeeded.
    ///
    /// # Errors
    ///
    /// A machine still runs, or the caller's processes can't be read.
    pub fn wait_machine(&self, name: &str) -> Result<(), String> {
        let left =
            crate::machine::find(&self.msb, name).map_err(|e| format!("finding the VM's machine: {e}"))?;
        if left.is_empty() {
            return Ok(());
        }
        if crate::machine::wait_gone(&left, MACHINE_WAIT).is_ok() {
            return Ok(());
        }
        for p in &left {
            let _ = crate::machine::signal(&self.msb, name, *p, rustix::process::Signal::KILL);
        }
        crate::machine::wait_gone(&left, Duration::from_secs(10))
            .map_err(|_| format!("the VM's process still runs (pid {})", pids(&left)))
    }
}

impl Seatbelt {
    /// The msb clients of VM NAME a killed `run` left (review round 1, M2), once msb confirmed the VM stopped: each
    /// SIGTERM, then SIGKILL after 2 s, each only while it is still that client.
    ///
    /// # Errors
    ///
    /// One is still there after SIGKILL, or the caller's processes can't be read.
    pub fn end_clients(&self, name: &str) -> Result<(), String> {
        let left = crate::machine::clients(&self.msb, name)
            .map_err(|e| format!("finding the VM's msb clients: {e}"))?;
        if left.is_empty() {
            return Ok(());
        }
        let signal = |sig| {
            for p in &left {
                let _ = crate::machine::signal_client(&self.msb, name, *p, sig);
            }
        };
        signal(rustix::process::Signal::TERM);
        if crate::machine::wait_gone(&left, Duration::from_secs(2)).is_ok() {
            return Ok(());
        }
        signal(rustix::process::Signal::KILL);
        crate::machine::wait_gone(&left, Duration::from_secs(5))
            .map_err(|_| format!("the VM's msb clients still run (pid {})", pids(&left)))
    }
}

/// The pids, for a message.
pub fn pids(ps: &[crate::machine::Proc]) -> String {
    ps.iter().map(|p| p.pid.to_string()).collect::<Vec<_>>().join(" ")
}

/// `msb --version` under the profile (probe): the profile written into DIR (a private folder of probe's), every
/// parameter a path there (the guest store too: a probe has no run's) but msb's own and those the config names;
/// within 30 s.
///
/// # Errors
///
/// It did not run, or msb said why.
pub fn probe_seatbelt(cfg: &Config, msb: &str, sandbox: &str, dir: &Path) -> Result<String, String> {
    let dir = real(&dir.to_string_lossy(), "probe's folder")?;
    let home = dir.join("home");
    fs::create_dir(&home).map_err(|e| format!("{}: {e}", home.display()))?;
    let profile = dir.join("msb.sb");
    place_profile(&profile)?;
    let msb = real(msb, "msb")?;
    let pkg = darwin::msb_package(&msb)?;
    let or_dir = |p: &Option<String>| {
        p.as_deref()
            .and_then(|p| fs::canonicalize(p).ok())
            .unwrap_or_else(|| dir.clone())
    };
    let params = Params {
        msb_pkg: pkg,
        msb_home: home.clone(),
        image: or_dir(&cfg.image),
        // msb --version reads no store
        store: dir.clone(),
        vsock: dir.join("vsock"),
        vsock_link: dir.clone(),
        link_home: dir.join("l"),
        link_vsock: dir.join("lv"),
        msb_id: cfg.msb_signing_id.clone().unwrap_or_default(),
        tty: "/dev/null".into(),
    };
    let argv = darwin::sandbox_argv(
        sandbox,
        &profile,
        &params,
        &msb.to_string_lossy(),
        &["--version".into()],
    );
    let mut out = Vec::new();
    let mut c = Command::new(&argv[0]);
    c.args(&argv[1..])
        .env_clear()
        .env("HOME", &home)
        .env("MSB_HOME", &home)
        .env("PATH", "/nonexistent");
    match crate::capped::run(
        &mut c,
        crate::capped::Input::Null,
        crate::capped::Sink::Memory(&mut out),
        1 << 20,
        Duration::from_secs(30),
    ) {
        crate::capped::Outcome::Done { code: 0, .. } => Ok(String::from_utf8_lossy(&out).into_owned()),
        o => Err(o.why()),
    }
}
