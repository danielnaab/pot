//! pot-msb: pot's microVM backend (policy.json/1, "For backend authors"), on microsandbox's `msb`.
//!
//! `pot-msb [--config CONFIG] probe|prepare|run|after|cleanup RUNDIR [--print]`
//!
//! This slice: dispatch clones only, offline, no bindings. The clone goes into the VM over `msb exec`'s stdin (a tar)
//! and its commits come back over its stdout (bundles), so the VM sees no host folder but the store paths it is
//! given. See docs/reference/msb.md.

mod capped;
mod config;
mod confine;
// the profile's text, the short paths and their checks: pure, tested on every OS, used on macOS
#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
mod darwin;
mod guest;
mod holder;
#[cfg(target_os = "macos")]
mod jail;
mod lifecycle;
#[cfg(target_os = "macos")]
mod machine;
mod plan;
mod probe;
#[cfg(target_os = "macos")]
mod procs;
#[cfg(target_os = "macos")]
mod supervise;
mod vsock;

use std::fmt::Write as _;
use std::fs;
use std::os::unix::fs::PermissionsExt as _;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use clap::{Parser, Subcommand};
use pot_backend::files::{dir_new, is_own_file, is_real_dir, read_own, remove_tree, write_new, write_whole};
use pot_backend::launch::{Kind, Launch, WsPins};
use pot_backend::policy::{self, Policy, Refusal};
use pot_backend::visible;

use capped::{Input, Outcome, Sink};
use config::Config;
use confine::{Confine, Shape};
use lifecycle::Collect;
use plan::Plan;

/// This backend's name in `backend.name`.
pub const BACKEND: &str = "msb";

#[derive(Parser)]
#[command(
    name = "pot-msb",
    version,
    about = "pot's microVM backend: a dispatch clone's policy.json carried out in a microsandbox (msb) VM"
)]
struct Cli {
    /// The backend's configuration (JSON): the pinned msb, the guest's image, the store paths and the VM's limits
    #[arg(long, global = true, value_name = "CONFIG")]
    config: Option<PathBuf>,
    #[command(subcommand)]
    verb: Verb,
}

#[derive(Subcommand)]
enum Verb {
    /// Print the guarantees this host proves: { "guarantees": [...] }, or an error beside none
    Probe { rundir: PathBuf },
    /// Check the run's policy.json and launch.json and place the run's files (msb/); --print shows the plan instead
    Prepare {
        rundir: PathBuf,
        /// Print the msb commands and the guest's scripts for this run, and write nothing (pot explain --backend-command)
        #[arg(long)]
        print: bool,
    },
    /// Boot the run's VM, seed the clone, run the command, collect its commits; exit with the command's status
    Run { rundir: PathBuf },
    /// Print the run's after event (core's msblook stages the collected commits)
    After { rundir: PathBuf },
    /// Remove the run's VM and what prepare placed; name what could not be removed
    Cleanup {
        rundir: PathBuf,
        /// Remove the VM and its disk, and the bundles, even when not every commit came back or staged (pot review
        /// --discard); still only a VM msb confirmed stopped
        #[arg(long)]
        discard: bool,
    },
    /// The helpers' supervisor (macOS; `run` starts it, its stdin run.lock and its stdout a socket to `run`)
    #[command(hide = true)]
    Supervise { msb_dir: PathBuf },
}

/// The command's status as a shell, bwrap's `run` and pot record it: its exit code, or 128 + the signal.
#[must_use]
pub fn exit_code(s: std::process::ExitStatus) -> u8 {
    use std::os::unix::process::ExitStatusExt as _;
    match (s.code(), s.signal()) {
        (Some(c), _) => u8::try_from(c & 0xff).unwrap_or(u8::MAX),
        (None, Some(sig)) => u8::try_from(128 + (sig & 0x7f)).unwrap_or(u8::MAX),
        (None, None) => u8::MAX,
    }
}

/// A new private folder (0700) in the temporary directory, which did not exist: never one another user placed.
///
/// # Errors
///
/// The folder's path and the error, when it can't be made.
pub fn private_dir(what: &str) -> Result<PathBuf, String> {
    use std::os::unix::fs::DirBuilderExt as _;
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.subsec_nanos());
    let dir = std::env::temp_dir().join(format!("pot-msb-{what}-{}-{nanos}", std::process::id()));
    fs::DirBuilder::new()
        .mode(0o700)
        .create(&dir)
        .map_err(|err| format!("{}: {err}", dir.display()))?;
    Ok(dir)
}

/// A word as a POSIX shell reads it back.
fn quote(s: &str) -> String {
    if !s.is_empty()
        && s.chars()
            .all(|c| c.is_ascii_alphanumeric() || "_@%+=:,./-".contains(c))
    {
        s.to_string()
    } else {
        format!("'{}'", s.replace('\'', "'\\''"))
    }
}

fn words(a: &[String]) -> String {
    a.iter().map(|w| quote(w)).collect::<Vec<_>>().join(" ")
}

// ---------------------------------------------------------------------------------------------------------------
// The run folder's files

/// `RUNDIR/msb/`, and what is in it (design §8's layout).
struct Files {
    rundir: PathBuf,
    dir: PathBuf,
}

impl Files {
    fn new(rundir: &Path) -> Self {
        Files {
            rundir: rundir.to_path_buf(),
            dir: rundir.join("msb"),
        }
    }
    fn at(&self, name: &str) -> PathBuf {
        self.dir.join(name)
    }
    /// The host helpers' folder, `RUNDIR/msb/vsock`.
    fn vsock(&self) -> PathBuf {
        self.rundir.join(vsock::FOLDER)
    }
    fn look(&self, name: &str) -> PathBuf {
        self.dir.join("look").join(name)
    }
    fn has(&self, name: &str) -> bool {
        is_own_file(&self.at(name))
    }
    fn mark(&self, name: &str) -> Result<(), String> {
        write_new(&self.at(name), b"", 0o600).map_err(|e| e.to_string())
    }
    fn name(&self) -> Option<String> {
        let n = String::from_utf8(read_own(&self.at("name")).ok()?).ok()?;
        let n = n.trim().to_string();
        lifecycle::is_vm_name(&n).then_some(n)
    }
    fn plan(&self) -> Result<Plan, String> {
        read_own(&self.at("plan.json"))
            .map_err(|e| format!("{e} (run prepare first)"))
            .and_then(|b| serde_json::from_slice(&b).map_err(|e| format!("msb/plan.json: {e}")))
    }
    fn collect(&self) -> Option<Collect> {
        serde_json::from_slice(&read_own(&self.look("collect.json")).ok()?).ok()
    }
    /// The run's holder, as `msb/holder` records it.
    /// `msb/holder`, strictly: none recorded (`Ok(None)`: an empty record, which an earlier pot killed while writing it
    /// left, is none, for no msb process joins a holder before its record is whole), or a record that can't be read
    /// or is not one pot-msb wrote (`Err`: a holder may be running, and nothing may replace it). A v0.12.0 record's
    /// holder is told by the run's VM name, `msb/name` (msb network review 4, finding 1).
    fn holder_record(&self) -> Result<Option<holder::Holder>, String> {
        let path = self.at("holder");
        match holder::read_record(&path)? {
            holder::Record::None | holder::Record::Empty => Ok(None),
            holder::Record::Holder(h) => Ok(Some(match self.name() {
                Some(n) => h.of_vm(&n),
                None => h,
            })),
            holder::Record::Other => Err(format!("{} is not a holder's record", path.display())),
        }
    }
}

/// The host helpers' folder (`RUNDIR/msb/vsock`) made, 0700: it must not be there (a link included).
fn vsock_dir(path: &Path) -> std::io::Result<()> {
    use std::os::unix::fs::DirBuilderExt as _;
    fs::DirBuilder::new()
        .mode(0o700)
        .create(path)
        .map_err(pot_backend::files::at(path))?;
    fs::set_permissions(path, fs::Permissions::from_mode(0o700)).map_err(pot_backend::files::at(path))
}

/// The run's lock (`msb/run.lock`, flock): `run` holds it for its whole life, `after` and `cleanup` wait for it.
struct Lock(#[allow(dead_code)] fs::File);

/// `after`'s exit when `run` still holds the run (core's `AFTER_BUSY`): nothing on stdout, one line on stderr; pot asks
/// again later.
const AFTER_BUSY: u8 = 75;

/// Why the lock was not taken.
enum NoLock {
    /// `run` holds it still (its message).
    Busy(String),
    /// The lock file could not be opened.
    Failed(String),
}

impl NoLock {
    fn text(self) -> String {
        match self {
            NoLock::Busy(m) | NoLock::Failed(m) => m,
        }
    }
}

impl Lock {
    /// Take it, waiting up to WAIT; the pid of the run that holds it otherwise.
    fn take(f: &Files, wait: Duration) -> Result<Lock, NoLock> {
        use std::io::{Read as _, Seek as _, Write as _};
        use std::os::unix::fs::OpenOptionsExt as _;
        let path = f.at("run.lock");
        let mut file = fs::OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .mode(0o600)
            .custom_flags(capped::nofollow())
            .open(&path)
            .map_err(|e| NoLock::Failed(format!("{}: {e}", path.display())))?;
        let start = Instant::now();
        loop {
            match rustix::fs::flock(&file, rustix::fs::FlockOperation::NonBlockingLockExclusive) {
                Ok(()) => break,
                Err(_) if start.elapsed() < wait => std::thread::sleep(Duration::from_millis(100)),
                Err(_) => {
                    let mut pid = String::new();
                    let _ = file.read_to_string(&mut pid);
                    return Err(NoLock::Busy(format!(
                        "the msb backend's run is still running (pid {})",
                        pid.trim()
                    )));
                }
            }
        }
        let _ = file.set_len(0);
        let _ = file.rewind();
        let _ = write!(file, "{}", std::process::id());
        Ok(Lock(file))
    }
}

// ---------------------------------------------------------------------------------------------------------------
// prepare

fn load(rundir: &Path) -> Result<(Policy, Launch), Refusal> {
    let read = |n: &str| {
        read_own(&rundir.join(n))
            .map_err(|e| Refusal::new("run", format!("can't read {e}")))
            .map(|b| String::from_utf8_lossy(&b).into_owned())
    };
    let p = policy::parse(&read("policy.json")?)?;
    policy::check_backend(&p, BACKEND)?;
    let l: Launch = serde_json::from_str(&read("launch.json")?)
        .map_err(|e| e.to_string())
        .and_then(policy::decode)
        .map_err(|e| Refusal::new(&p.context, format!("launch.json: {e}")))?;
    Ok((p, l))
}

/// The context's name, for a refusal before or without a valid policy.
fn context_of(rundir: &Path) -> String {
    fs::read_to_string(rundir.join("policy.json"))
        .ok()
        .and_then(|t| serde_json::from_str::<serde_json::Value>(&t).ok())
        .and_then(|v| v.get("context").and_then(|c| c.as_str()).map(String::from))
        .filter(|c| !c.is_empty())
        .unwrap_or_else(|| "run".into())
}

fn paths(cfg: &Config) -> Result<plan::Paths, String> {
    let get = |v: &Option<String>, k: &str| {
        v.clone()
            .ok_or_else(|| format!("the backend's --config has no {k}"))
    };
    Ok(plan::Paths {
        sh: get(&cfg.sh, "sh")?,
        shell: get(&cfg.shell, "shell")?,
        env: get(&cfg.env, "env")?,
        cacert: get(&cfg.cacert, "cacert")?,
        terminfo: get(&cfg.terminfo, "terminfo")?,
        tzdir: get(&cfg.tzdir, "tzdir")?,
        // the guest's (on Linux the host's: the same store paths)
        git: get(
            &cfg.guest_git().cloned(),
            if probe::MACOS { "guestGit" } else { "git" },
        )?,
        tar: get(
            &cfg.guest_tar().cloned(),
            if probe::MACOS { "guestTar" } else { "tar" },
        )?,
        mount: get(&cfg.mount, "mount")?,
    })
}

fn make_plan(cfg: &Config, rundir: &Path, print: bool) -> Result<(Policy, Launch, Plan), Refusal> {
    let (p, l) = load(rundir)?;
    let refuse = |m: String| Refusal::new(&p.context, m);
    let paths = paths(cfg).map_err(refuse)?;
    let lines = |f: &Option<String>, what: &str| match f {
        Some(f) => config::closure_lines(f, what),
        None => Err(format!("the backend's --config names no {what}Closure")),
    };
    let base = lines(&cfg.base_closure, "base").map_err(refuse)?;
    let guest = lines(&cfg.guest_closure, "guest").map_err(refuse)?;
    let abs = fs::canonicalize(rundir)
        .map_err(|e| refuse(format!("the run directory {}: {e}", rundir.display())))?;
    let limits = cfg.limits().map_err(refuse)?;
    // macOS: the guest's packages are the Linux builds the config maps, its store the guest store (its names read)
    let empty = std::collections::BTreeMap::new();
    let (packages, store, names) = if probe::MACOS {
        let store = cfg.guest_store.clone().ok_or_else(|| {
            refuse("the backend's --config names no guestStore (the guest's /nix/store)".into())
        })?;
        let names: std::collections::BTreeSet<String> = fs::read_dir(&store)
            .map_err(|e| refuse(format!("the guest store {store}: {e}")))?
            .flatten()
            .map(|e| e.file_name().to_string_lossy().into_owned())
            .collect();
        let packages = cfg
            .guest_packages
            .as_ref()
            .ok_or_else(|| refuse("the backend's --config names no guestPackages".into()))?;
        (packages, store, names)
    } else {
        (&empty, String::new(), std::collections::BTreeSet::new())
    };
    let plan = plan::plan(&plan::Inputs {
        guest: probe::MACOS.then_some(plan::Guest {
            packages,
            store: &store,
            names: &names,
        }),
        policy: &p,
        launch: &l,
        paths: &paths,
        base_closure: &base,
        guest_closure: &guest,
        rundir: &named_rundir(&p, &abs),
        limits,
        // --print reads the config and its closure files only
        net: &probe::net_tools(cfg, !print),
    })
    .map_err(|gaps| {
        refuse(format!(
            "the msb backend does not carry out yet: {}",
            gaps.join("; ")
        ))
    })?;
    // macOS: msb's socket paths through the short folder fit macOS's 104 bytes (design §6)
    if probe::MACOS {
        let short = cfg.short_dir().map_err(refuse)?;
        let socks: Vec<&str> = plan.routes.iter().map(|r| r.sock.as_str()).collect();
        if let Some(m) = darwin::too_long(&short, &socks) {
            return Err(refuse(m));
        }
    }
    Ok((p, l, plan))
}

/// The run folder as the policy names it: the folder of its clone (`workspace[].clone`) when that is the run folder
/// ABS (its real path) reached through a link (a stateDir under `/tmp` on macOS, a linked home), else ABS. pot names the
/// clone by the stateDir it was given, never resolved, and the plan compares the two as text.
fn named_rundir(p: &Policy, abs: &Path) -> String {
    p.workspace
        .iter()
        .filter_map(|w| w.clone.as_deref())
        .filter_map(|c| Path::new(c).parent())
        .find(|d| fs::canonicalize(d).is_ok_and(|r| r == abs))
        .map_or_else(
            || abs.to_string_lossy().into_owned(),
            |d| d.to_string_lossy().into_owned(),
        )
}

/// The host's look by pot's own code: `python -I -S SCRIPT VERB GIT RUNDIR` (`pins.py clone|before`) or `python -I -S
/// MSBLOOK GIT RUNDIR`, in the look's environment (X4), stdin null; its stdout, JSON.
fn look(cfg: &Config, script: &str, verb: Option<&str>, rundir: &Path) -> Result<serde_json::Value, String> {
    let (Some(python), Some(git)) = (&cfg.python, &cfg.git) else {
        return Err(format!(
            "the backend's --config names no {}",
            probe::clone_tools_text()
        ));
    };
    let mut cmd = Command::new(python);
    cmd.env_clear();
    for k in LOOK_KEEP {
        if let Some(v) = std::env::var_os(k) {
            cmd.env(k, v);
        }
    }
    cmd.args(["-I", "-S", script]);
    if let Some(v) = verb {
        cmd.arg(v);
    }
    let out = cmd
        .arg(git)
        .arg(rundir)
        .stdin(std::process::Stdio::null())
        .output()
        .map_err(|e| format!("can't run {python}: {e}"))?;
    let what = verb.unwrap_or("after");
    if !out.status.success() {
        let why = String::from_utf8_lossy(&out.stderr);
        return Err(format!(
            "the host's look ({what}) failed: {}",
            visible(why.lines().last().unwrap_or("no message"))
        ));
    }
    serde_json::from_slice(&out.stdout).map_err(|e| format!("the host's look ({what}): {e}"))
}

/// The caller's variables the host's look keeps (X4, the container's).
const LOOK_KEEP: &[&str] = &[
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "TMPDIR",
    "XDG_CONFIG_HOME",
    "GNUPGHOME",
];

/// The clone's pins (pins.py clone: bwrap's `Pins` over the host clone, nothing placed), each mapped onto the
/// workspace's path where the guest has the clone: the placeholders first, then the writable folders, then the
/// read-only paths.
fn guest_pins(plan: &Plan, cps: &[WsPins]) -> Result<Vec<guest::Pin>, String> {
    let mut out = vec![];
    let map = |p: &str| {
        plan.in_guest(p)
            .ok_or_else(|| format!("pins.py clone named {p}, outside the clone"))
    };
    for w in cps {
        if let Some(r) = &w.refused {
            return Err(r.message.clone());
        }
        for ph in &w.placeholders {
            out.push(guest::Pin::Placeholder {
                path: map(&ph.path)?,
                folder: ph.kind == Kind::Folder,
                text: ph.text.clone().unwrap_or_default(),
            });
        }
        for d in &w.dirs {
            out.push(guest::Pin::Dir { path: map(d)? });
        }
        for r in &w.ro {
            out.push(guest::Pin::Ro { path: map(&r.path)? });
        }
    }
    Ok(out)
}

/// A tree's size as bwrap's `tree_size` counts it: each file's blocks, never through a link.
fn tree_size(p: &Path) -> u64 {
    use std::os::unix::fs::MetadataExt as _;
    let Ok(m) = p.symlink_metadata() else {
        return 0;
    };
    if !m.is_dir() {
        return m.blocks() * 512;
    }
    fs::read_dir(p)
        .into_iter()
        .flatten()
        .flatten()
        .map(|e| tree_size(&e.path()))
        .sum()
}

/// What `run` hands msb to make the VM (after `msb`): its name and label, the limits, no network, the guest's store
/// (Linux: the run's paths at the fixed path in msb's bubblewrap; macOS: the guest store), the routes in `ROUTES_IN`.
fn create_args(plan: &Plan, name: &str, image_ref: &str, routes_in: &str) -> Vec<String> {
    let l = plan.limits;
    [
        "create",
        "-q",
        "--pull",
        "never",
        "--no-net",
        "--name",
        name,
        "--label",
        &format!("pot-run={}", plan.run),
        "-c",
        &l.cpus.to_string(),
        "-m",
        &config::mib(l.memory),
        "--root-disk",
        &config::mib(l.disk),
        "--max-duration",
        &format!("{}s", l.max_duration + config::BACKSTOP_SECS),
        "-v",
        &format!(
            "{}:/nix/store:ro",
            plan.guest_store.as_deref().unwrap_or(confine::STORE)
        ),
    ]
    .map(String::from)
    .into_iter()
    .chain(vsock::create_args_in(&plan.routes, routes_in))
    .chain([image_ref.to_string()])
    .collect()
}

fn random4() -> Result<[u8; 4], String> {
    use std::io::Read as _;
    let mut b = [0u8; 4];
    fs::File::open("/dev/urandom")
        .and_then(|mut f| f.read_exact(&mut b))
        .map_err(|e| format!("/dev/urandom: {e}"))?;
    Ok(b)
}

#[allow(clippy::too_many_lines)] // what prepare checks and places, in order
fn prepare(cfg: &Config, rundir: &Path, print: bool) -> Result<(), Refusal> {
    let (p, l, mut plan) = make_plan(cfg, rundir, print)?;
    let refuse = |m: String| Refusal::new(&p.context, m);
    let image_ref = cfg
        .image_ref
        .clone()
        .ok_or_else(|| refuse("the backend's --config names no imageRef".into()))?;
    if print {
        // macOS: Seatbelt, no bubblewrap
        let c = if probe::MACOS {
            None
        } else {
            Some(Confine::new(cfg).map_err(refuse)?)
        };
        print!("{}", print_plan(&plan, c.as_ref(), cfg, &image_ref));
        return Ok(());
    }
    let image = cfg
        .image
        .clone()
        .ok_or_else(|| refuse("the backend's --config names no image".into()))?;
    if !Path::new(&image).is_file() {
        return Err(refuse(format!("the guest's image {image} is not a file")));
    }
    if !probe::clone_tools(cfg) {
        return Err(refuse(format!(
            "the backend's --config names no {}: clone mode, this slice's only mode",
            probe::clone_tools_text()
        )));
    }
    if rustix::process::geteuid().as_raw() != l.uid {
        return Err(refuse(format!(
            "launch.json's uid {} is not this process's",
            l.uid
        )));
    }
    let f = Files::new(rundir);
    if !is_real_dir(Path::new(&plan.clone)) {
        return Err(refuse(format!(
            "the clone {} is not a folder (a link, or missing)",
            plan.clone
        )));
    }
    if f.has("created") || is_real_dir(&f.at("home")) {
        return Err(refuse(
            "this run's VM was made already: run cleanup, then prepare again".into(),
        ));
    }
    let size = tree_size(Path::new(&plan.clone));
    if size > plan.limits.disk {
        return Err(refuse(format!(
            "the msb backend does not carry out yet: the clone ({}) does not fit the VM's disk (msb.disk = {})",
            config::human(size),
            cfg.disk.as_deref().unwrap_or("16G")
        )));
    }
    let pins_py = cfg.pins.clone().unwrap_or_default();
    let v = look(cfg, &pins_py, Some("clone"), rundir).map_err(refuse)?;
    let cps: Vec<WsPins> =
        serde_json::from_value(v["clones"].clone()).map_err(|e| refuse(format!("pins.py clone: {e}")))?;
    let mut pins = guest_pins(&plan, &cps).map_err(refuse)?;
    pins.append(&mut plan.pins);
    plan.pins = pins;
    // an earlier prepare's short links (macOS), named by its VM name, go with it
    #[cfg(target_os = "macos")]
    let earlier = f.name();
    let place = || -> std::io::Result<String> {
        dir_new(&f.dir)?;
        fs::set_permissions(&f.dir, fs::Permissions::from_mode(0o700))?;
        for stale in ["started", "collected"] {
            let _ = fs::remove_file(f.at(stale));
        }
        remove_tree(&f.dir.join("look"))?;
        // the host helpers' folder, which the VM's routes name: made afresh and empty (whatever was there removed,
        // a link never followed), 0700; none without a route
        remove_tree(&f.vsock())?;
        if !plan.routes.is_empty() {
            vsock_dir(&f.vsock())?;
        }
        let name = lifecycle::vm_name(&plan.run, random4().map_err(std::io::Error::other)?);
        write_new(&f.at("name"), format!("{name}\n").as_bytes(), 0o600)?;
        Ok(name)
    };
    let name = place().map_err(|e| refuse(format!("can't place the run's files: {e}")))?;
    // where the VM's routes are, as msb is given them: on Linux the fixed inner path of msb's bubblewrap; on macOS the
    // run's short link, made now with the other (MSB_HOME), the short folder checked and the Seatbelt profile placed
    #[cfg(target_os = "macos")]
    let routes_in = {
        let dir = fs::canonicalize(&f.dir).map_err(|e| refuse(format!("{}: {e}", f.dir.display())))?;
        if let Some(old) = earlier.and_then(|n| darwin::Short::new(&cfg.short_dir().ok()?, &n)) {
            let _ = darwin::unlink(&old.home, &dir.join("home"));
            let _ = darwin::unlink(&old.vsock, &dir.join("vsock"));
        }
        let sb = jail::Seatbelt::new(cfg, &dir, &name, !plan.routes.is_empty()).map_err(refuse)?;
        sb.short.vsock.to_string_lossy().into_owned()
    };
    #[cfg(not(target_os = "macos"))]
    let routes_in = vsock::INNER.to_string();
    let place = || -> std::io::Result<()> {
        let mut argv = Vec::new();
        for a in create_args(&plan, &name, &image_ref, &routes_in) {
            argv.extend_from_slice(a.as_bytes());
            argv.push(0);
        }
        write_new(&f.at("create.argv"), &argv, 0o600)?;
        let text = serde_json::to_string(&plan).map_err(std::io::Error::other)?;
        write_new(&f.at("plan.json"), format!("{text}\n").as_bytes(), 0o600)
    };
    place().map_err(|e| refuse(format!("can't place the run's files: {e}")))?;
    // the look before the run (before.json, which core's msblook reads), and the start notes
    let before = look(cfg, &pins_py, Some("before"), rundir).map_err(refuse)?;
    let mut notes: Vec<String> = before["notes"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|n| n.as_str().map(String::from))
        .collect();
    if p.children.values().any(|c| c.how.as_deref() == Some("sibling")) {
        notes.push(
            "the msb backend starts no siblings yet: a sibling's command fails in this run (exit 126)".into(),
        );
    }
    if probe::MACOS && l.pot_bin.is_some() {
        notes.push(NO_LAUNCHER.into());
    }
    if !notes.is_empty() {
        // a backend built apart adds only notes to launch.json (launch.json/1)
        let path = rundir.join("launch.json");
        let mut lj: serde_json::Value = read_own(&path)
            .map_err(|e| e.to_string())
            .and_then(|b| serde_json::from_slice(&b).map_err(|e| format!("launch.json: {e}")))
            .map_err(refuse)?;
        let mut all: Vec<serde_json::Value> = lj["notes"].as_array().cloned().unwrap_or_default();
        all.extend(notes.into_iter().map(serde_json::Value::from));
        lj["notes"] = all.into();
        write_new(&path, format!("{lj}\n").as_bytes(), 0o644).map_err(|e| refuse(e.to_string()))?;
    }
    Ok(())
}

/// The start note of a run on macOS whose launch.json names the run's pot: the guest gets none (pot's Linux build needs
/// a Linux builder), so `pot explain` and `pot why` in the run don't answer; `/run/pot/policy.json` is still placed.
const NO_LAUNCHER: &str = "the msb backend on macOS puts no pot in the VM: pot explain and pot why are not \
                           available inside the run";

/// `prepare --print`'s confinement on Linux: the run's holder and the bubblewrap around every msb.
fn print_bwrap(out: &mut String, plan: &Plan, c: &Confine, cfg: &Config) {
    let shown = Confine {
        closure: vec![],
        ..c.clone()
    };
    let ns = confine::Ns {
        user: 1001,
        user2: 1002,
        pid: 1003,
    };
    let base = cfg
        .base_closure
        .as_deref()
        .map_or(0, |f| config::closure_lines(f, "base").map_or(0, |l| l.len()));
    let hold = shown.holder_argv("NAME", &[], &sleep_of(cfg), holder_secs(plan));
    let _ = writeln!(
        *out,
        "# the run's PID namespace, which every msb of the run joins (its PID 1, the holder, outlives a killed run): {}",
        words(&hold)
    );
    let _ = writeln!(
        *out,
        "# and the holder's inner bwrap adds --ro-bind P P for each of {base} store paths (the base closure) before --"
    );
    let bw = shown.argv(Some(ns), Some(Path::new("RUNDIR/msb/home")), &Shape::Plain, &[]);
    let _ = writeln!(
        *out,
        "# each msb runs confined, with umask 077, as: {}",
        words(&bw).replace("RUNDIR", "$RUNDIR").replace(
            "--userns 1001 --userns2 1002 --pidns 1003",
            "--userns HOLDER_USERNS --userns2 SLEEP_USERNS --pidns HOLDER_PIDNS"
        )
    );
    let store = if plan.whole_store {
        format!(
            "--ro-bind /nix/store {} (the whole store: the nix binding)",
            confine::STORE
        )
    } else {
        format!(
            "--perms 0755 --dir {} and --ro-bind P {}/NAME for each of {} store paths (the guest's /nix/store)",
            confine::STORE,
            confine::STORE,
            plan.store.len()
        )
    };
    let vsock_bind = if plan.routes.is_empty() {
        String::new()
    } else {
        format!(", --ro-bind $RUNDIR/{} {}", vsock::FOLDER, confine::VSOCK)
    };
    let _ = writeln!(
        *out,
        "# and --ro-bind P P for each of {} store paths (msb's closure); load adds --ro-bind IMAGE {}; create and \
         start add {store}{vsock_bind} and no --die-with-parent; exec adds --new-session unless it runs with -t",
        c.closure.len(),
        confine::IMAGE,
    );
}

/// Where `prepare --print` shows the VM's routes: Linux's fixed inner path; on macOS the run's short link,
/// `SHORTDIR/IDv`.
fn routes_shown() -> String {
    if probe::MACOS {
        "SHORTDIR/IDv".into()
    } else {
        vsock::INNER.into()
    }
}

/// `prepare --print`'s confinement on macOS: every msb under the run's Seatbelt profile, its parameters; the helpers'
/// supervisor.
fn print_seatbelt(out: &mut String, plan: &Plan, cfg: &Config) {
    let short = cfg
        .short_dir()
        .map_or_else(|e| format!("(no short folder: {e})"), |d| d.display().to_string());
    let msb = cfg.msb.clone().unwrap_or_default();
    let params = darwin::Params {
        msb_pkg: confine::store_top(&msb).unwrap_or(&msb).into(),
        msb_home: "$RUNDIR/msb/home".into(),
        image: cfg.image.clone().unwrap_or_default().into(),
        store: plan.guest_store.clone().unwrap_or_default().into(),
        vsock: "$RUNDIR/msb/vsock".into(),
        vsock_link: "SHORTDIR".into(),
        link_home: "SHORTDIR/ID".into(),
        link_vsock: "SHORTDIR/IDv".into(),
        msb_id: cfg.msb_signing_id.clone().unwrap_or_default(),
        tty: "/dev/null".into(),
    };
    let argv = darwin::sandbox_argv(
        cfg.sandbox_exec.as_deref().unwrap_or("/usr/bin/sandbox-exec"),
        Path::new("$RUNDIR/msb/msb.sb"),
        &params,
        &msb,
        &["ARGS".into()],
    );
    let _ = writeln!(
        out,
        "# each msb runs under Seatbelt, with umask 077 and an environment of HOME and MSB_HOME (SHORTDIR/ID, a link to \
         $RUNDIR/msb/home; ID is NAME's random part), TMPDIR (SHORTDIR/ID/tmp) and PATH=/nonexistent, as: {}",
        words(&argv)
    );
    let _ = writeln!(
        out,
        "# SHORTDIR is {short}; $RUNDIR/msb/msb.sb is the backend's profile (prepare writes it); exec -t gives TTY the \
         caller's terminal, and an exec without one runs in a process group of its own"
    );
    let _ = writeln!(
        out,
        "# the helpers' supervisor, pot-msb supervise $RUNDIR/msb, in a session of its own, starts the host helpers in \
         it and kills that session, and the run's msb clients, when run ends"
    );
}

/// `prepare --print`: the msb commands, each confined (C: Linux's bubblewrap; none: macOS's Seatbelt), and the guest's
/// scripts. Nothing is read of the host but the config's closure files; the clone's pins are pins.py's, at prepare.
#[allow(clippy::too_many_lines)] // every step of the run, in its order, as the run takes it
fn print_plan(plan: &Plan, c: Option<&Confine>, cfg: &Config, image_ref: &str) -> String {
    let mut out = String::from(
        "# the msb backend's commands for this run (pot explain --backend-command); NAME is pot-RUN and 8 random hex digits\n",
    );
    match c {
        Some(c) => print_bwrap(&mut out, plan, c, cfg),
        None => print_seatbelt(&mut out, plan, cfg),
    }
    // the host helpers, started before the VM boots, each in RUNDIR/msb/vsock
    let h = &plan.helpers;
    for (what, argv) in [
        ("the proxy", &h.proxy),
        ("the broker", &h.broker),
        ("the nix relay", &h.nix_relay),
    ] {
        if let Some(a) = argv {
            let _ = writeln!(
                out,
                "# {what}, on the host in $RUNDIR/{}: {}",
                vsock::FOLDER,
                words(a)
            );
        }
    }
    if let Some(script) = &h.nix_script {
        let line = script.lines().find(|l| l.starts_with("exec ")).unwrap_or(script);
        let _ = writeln!(out, "# its ./nix-relay, written there first (0500): {line}");
    }
    if let Some(a) = &h.clear {
        let _ = writeln!(out, "# when the command ends, the pane is cleared: {}", words(a));
    }
    let image = cfg.image.clone().unwrap_or_default();
    if c.is_some() {
        let _ = writeln!(
            out,
            "msb load -i {} -t {}   # {}",
            confine::IMAGE,
            quote(image_ref),
            quote(&image)
        );
    } else {
        let _ = writeln!(out, "msb load -i {} -t {}", quote(&image), quote(image_ref));
    }
    let _ = writeln!(
        out,
        "msb {}",
        words(&create_args(plan, "NAME", image_ref, &routes_shown()))
    );
    let shell = &plan.shell;
    let p = &plan.tools_path;
    let paths = paths(cfg).unwrap_or_else(|_| plan::Paths {
        sh: String::new(),
        shell: String::new(),
        env: String::new(),
        cacert: String::new(),
        terminfo: String::new(),
        tzdir: String::new(),
        git: String::new(),
        tar: String::new(),
        mount: String::new(),
    });
    let ug = format!("{}:{}", plan.uid, plan.gid);
    let exec = |user: &str, script: &str, args: &[String]| {
        format!(
            "msb exec --stream -u {user} NAME -- {} -c \"${script}\" pot-msb {}",
            quote(shell),
            words(args)
        )
    };
    let mut setup = vec![
        p.clone(),
        plan.uid.to_string(),
        plan.gid.to_string(),
        plan.user.clone(),
        plan.group.clone(),
        plan.home.clone(),
        plan.shell.clone(),
        paths.cacert.clone(),
        paths.sh.clone(),
        paths.env.clone(),
    ];
    setup.push(plan.workspace.clone());
    let _ = writeln!(
        out,
        "{}   # the host checks its kernel and boot id",
        exec("0:0", "SETUP", &setup)
    );
    let _ = writeln!(
        out,
        "{} < policy.json explain.txt why.json (NUL-terminated)",
        exec(
            "0:0",
            "POLICY",
            &[
                p.clone(),
                plan.home.clone(),
                plan.uid.to_string(),
                plan.gid.to_string(),
                plan.pot_bin.clone().unwrap_or_default(),
                "(the hidden items)".into()
            ]
        )
    );
    let _ = writeln!(
        out,
        "{} -C {} --numeric-owner --no-xattrs --no-acls --one-file-system --anchored --no-wildcards --exclude=./.git/config --exclude=./.git/modules/NAME/config… -cf - .; then the git configs {} | msb exec --stream -u {ug} NAME -- {} -C {} --ignore-zeros -xf -",
        quote(cfg.tar.as_deref().unwrap_or(&paths.tar)),
        quote(&plan.clone),
        if plan.keep_urls {
            "with no pushurl or url.*.insteadOf (git.fetch: the clone's remote.*.url and submodule.*.url stay)"
        } else {
            "with no URL (remote.*.url, pushurl, submodule.*.url, url.*.insteadOf)"
        },
        quote(&paths.tar),
        quote(&plan.workspace)
    );
    let _ = writeln!(
        out,
        "{}   # must be {}",
        exec(&ug, "HEAD", &[p.clone(), plan.workspace.clone()]),
        plan.base
    );
    let _ = writeln!(
        out,
        "{} < (the clone's pins: pins.py clone, at prepare; then {} fixed files in the home)",
        exec(
            "0:0",
            "PINS",
            &[
                p.clone(),
                plan.uid.to_string(),
                plan.gid.to_string(),
                plan.home.clone()
            ]
        ),
        plan.pins.len()
    );
    if !plan.relay_args.is_empty() {
        let _ = writeln!(
            out,
            "{}   # the guest's relays, as root, before the command",
            exec("0:0", "RELAYS", &plan.relay_args)
        );
    }
    let _ = writeln!(
        out,
        "{} < (the run's variables, NUL-separated: {})",
        exec(&ug, "ENV", std::slice::from_ref(p)),
        plan.names().join(" ")
    );
    let mut entry = vec![guest::ENV_FILE.to_string(), plan.names().len().to_string()];
    entry.extend(plan.names());
    entry.extend(plan.last_hop(&paths.env));
    let _ = writeln!(
        out,
        "msb exec [-t, when stdin is a terminal, else --stream] -u {ug} NAME -- {} -c \"$ENTRY\" pot-msb {}",
        quote(shell),
        words(&entry)
    );
    let _ = writeln!(
        out,
        "{}   # 10 with SIGTERM, SIGHUP or past maxDuration",
        exec(&ug, "KILL", &[p.clone(), "2".into()])
    );
    let _ = writeln!(
        out,
        "{} > msb/look/status.txt",
        exec(&ug, "STATUS", &[p.clone(), plan.workspace.clone()])
    );
    let _ = writeln!(
        out,
        "{} > msb/look/gits.z",
        exec(&ug, "GITS", &[p.clone(), plan.workspace.clone()])
    );
    let _ = writeln!(
        out,
        "{} > msb/look/top.bundle",
        exec(
            &ug,
            "BUNDLE",
            &[p.clone(), format!("{}/.git", plan.workspace), plan.base.clone()]
        )
    );
    for s in &plan.scions {
        let _ = writeln!(
            out,
            "{} > msb/look/{}.bundle",
            exec(
                &ug,
                "BUNDLE",
                &[
                    p.clone(),
                    format!("{}/.git/modules/{}", plan.workspace, s.name),
                    s.commit.clone()
                ]
            ),
            s.key
        );
    }
    let _ = writeln!(
        out,
        "msb stop NAME; msb rm -f NAME; msb rm -f --label pot-run={}   # rm once every item is collected",
        plan.run
    );
    out.push_str("# the guest's scripts\n");
    for (name, s) in guest::ALL {
        let var = name.split(' ').next().unwrap_or_default().to_uppercase();
        let _ = writeln!(out, "{var}={}   # {name}", quote(s));
    }
    out
}

// ---------------------------------------------------------------------------------------------------------------
// The VM

/// The run's VM, through its confined msb: on Linux in bubblewrap, in the run's PID namespace (its holder,
/// [`Bwrap`]); on macOS under Seatbelt ([`jail::Seatbelt`]).
struct Vm {
    jail: Jail,
    name: String,
    plan: Plan,
    shell: String,
}

/// How the run's msb processes are confined.
enum Jail {
    Bwrap(Bwrap),
    #[cfg(target_os = "macos")]
    Seatbelt(jail::Seatbelt),
}

/// Linux: bubblewrap, in the run's PID namespace (its holder). Dropped once no machine of the VM runs in that
/// namespace (it was stopped, or never made), it ends the holder too; while one runs (msb's stop failed, or `after`
/// could not tell how it was) the holder stays, and the VM in it, for a later `after` to collect from: a holder is
/// never killed under a running VM, which would lose what its guest has not yet written to its disk. A killed
/// pot-msb leaves both.
struct Bwrap {
    confine: Confine,
    home: PathBuf,
    holder: holder::Holder,
    joined: holder::Joined,
    /// The holder's bubblewrap, when this process started it (reaped once it ends).
    child: Option<std::process::Child>,
    /// `msb/holder`.
    record: PathBuf,
}

impl Drop for Bwrap {
    fn drop(&mut self) {
        // only a namespace that provably holds nothing but the holder (round 4, finding 1)
        if !holder::occupants(&self.holder).is_ok_and(|o| o.is_empty()) {
            return;
        }
        // the record goes only with the holder (round 5, finding 2)
        let ended = holder::kill(&self.holder).is_ok();
        if let Some(c) = &mut self.child {
            let _ = c.kill();
            let _ = c.wait();
        }
        if ended && read_own(&self.record).ok().as_deref() == Some(self.holder.line().as_bytes()) {
            let _ = fs::remove_file(&self.record);
        }
    }
}

/// `msb exec` without a terminal: pipes, streamed both ways (msb 0.8.5's `--no-tty` holds the output back until the
/// command ends, so a run's output, a bundle's cap and a SIGTERM's collect would all wait for it).
const PIPES: &str = "--stream";

/// How long the steps around the command may take: msb's own commands, the scripts, and each collected item (stage's
/// timeout, bwrap.py's).
const MSB_WAIT: Duration = Duration::from_secs(120);
const ITEM_WAIT: Duration = Duration::from_secs(600);
/// How much a small output may be (msb's messages, the facts, a HEAD).
const SMALL: u64 = 1 << 20;

impl Vm {
    fn command(&self, shape: &Shape, args: &[String]) -> Command {
        match &self.jail {
            Jail::Bwrap(b) => {
                let full = b.confine.argv(Some(b.joined.ns()), Some(&b.home), shape, args);
                let mut c = Command::new(&full[0]);
                c.args(&full[1..]).env_clear();
                c
            }
            // the image, the store and the routes are in msb's arguments; the profile allows them
            #[cfg(target_os = "macos")]
            Jail::Seatbelt(s) => match shape {
                Shape::Exec { tty: true } => s.command(stdin_tty().as_deref(), false, args),
                Shape::Exec { tty: false } => s.command(None, true, args),
                _ => s.command(None, false, args),
            },
        }
    }

    /// The run's `msb/home` (its real path), msb's state.
    fn home(&self) -> &Path {
        match &self.jail {
            Jail::Bwrap(b) => &b.home,
            #[cfg(target_os = "macos")]
            Jail::Seatbelt(s) => &s.home,
        }
    }

    /// An msb client this process just started (PID): on macOS registered with the run's helpers' supervisor, which
    /// kills it once `run` is gone (review M2; on Linux bubblewrap's `--die-with-parent` does).
    #[cfg_attr(not(target_os = "macos"), allow(clippy::unused_self))]
    fn started(&self, pid: u32) {
        #[cfg(target_os = "macos")]
        if let Jail::Seatbelt(s) = &self.jail {
            s.register(pid);
        }
        let _ = pid;
    }

    /// `msb load` the guest's image (IMAGE, as REF) into the run's `MSB_HOME`: on Linux bound at a fixed path in
    /// msb's bubblewrap, on macOS by its own path, which the profile allows.
    fn load(&self, image: String, image_ref: String) -> Result<String, String> {
        match &self.jail {
            Jail::Bwrap(_) => self.msb(
                &Shape::Load(image),
                &[
                    "load".into(),
                    "-i".into(),
                    confine::IMAGE.into(),
                    "-t".into(),
                    image_ref,
                ],
            ),
            #[cfg(target_os = "macos")]
            Jail::Seatbelt(_) => self.msb(
                &Shape::Plain,
                &["load".into(), "-i".into(), image, "-t".into(), image_ref],
            ),
        }
    }

    /// `msb ARGS` (shape SHAPE), its output in memory; `Err` with msb's word when it fails.
    fn msb(&self, shape: &Shape, args: &[String]) -> Result<String, String> {
        let mut out = Vec::new();
        match capped::run(
            &mut self.command(shape, args),
            Input::Null,
            Sink::Memory(&mut out),
            SMALL,
            MSB_WAIT,
        ) {
            Outcome::Done { code: 0, .. } => Ok(String::from_utf8_lossy(&out).into_owned()),
            o => Err(o.why()),
        }
    }

    /// One of the guest's scripts as USER (`UID:GID`), through `msb exec`: stdout into SINK.
    #[allow(clippy::too_many_arguments)] // capped::run's five, plus who runs which script
    fn script(
        &self,
        user: &str,
        script: &str,
        args: &[String],
        stdin: Input,
        sink: Sink,
        cap: u64,
        wait: Duration,
    ) -> Outcome {
        let mut a: Vec<String> = [
            "exec",
            PIPES,
            "-u",
            user,
            &self.name,
            "--",
            &self.shell,
            "-c",
            script,
            "pot-msb",
        ]
        .map(String::from)
        .to_vec();
        a.extend(args.iter().cloned());
        capped::run_watched(
            &mut self.command(&Shape::Exec { tty: false }, &a),
            stdin,
            sink,
            cap,
            wait,
            &|pid| self.started(pid),
        )
    }

    fn user(&self) -> String {
        format!("{}:{}", self.plan.uid, self.plan.gid)
    }

    /// A script that must succeed; its stdout.
    fn must(
        &self,
        root: bool,
        what: &str,
        script: &str,
        args: &[String],
        stdin: Input,
    ) -> Result<String, String> {
        let user = if root { "0:0".to_string() } else { self.user() };
        let mut out = Vec::new();
        match self.script(
            &user,
            script,
            args,
            stdin,
            Sink::Memory(&mut out),
            SMALL,
            MSB_WAIT,
        ) {
            Outcome::Done { code: 0, .. } => Ok(String::from_utf8_lossy(&out).into_owned()),
            o => Err(format!("{what} in the VM failed: {}", o.why())),
        }
    }

    /// Stop it: a name msb does not have is stopped.
    fn stop(&self) -> Result<(), String> {
        match self.msb(&Shape::Plain, &["stop".into(), self.name.clone()]) {
            Err(e) if !lifecycle::not_found(&e) => Err(format!("msb stop: {e}")),
            _ => Ok(()),
        }
    }

    /// Remove it, then anything else of this run's label in its msb home (lead decision 2: a VM of the run's whose
    /// name was lost), then wait for its machine. A name msb does not have, or a label nothing carries, is done.
    fn remove(&self) -> Result<(), String> {
        match self.msb(&Shape::Plain, &["rm".into(), "-f".into(), self.name.clone()]) {
            Err(e) if !lifecycle::not_found(&e) => return Err(format!("msb rm: {e}")),
            _ => {}
        }
        if let Some(run) = lifecycle::run_of(&self.name) {
            self.msb(
                &Shape::Plain,
                &[
                    "rm".into(),
                    "-f".into(),
                    "--label".into(),
                    format!("pot-run={run}"),
                ],
            )
            .map_err(|e| format!("msb rm --label: {e}"))?;
        }
        self.wait_machine()
    }

    /// Wait until no `msb machine` of this VM's runs in the run's namespace (msb's VM process outlives `stop` for a
    /// moment); SIGKILL after 30 s. Only ever after a stop msb said succeeded: never under a VM that may be running.
    fn wait_machine(&self) -> Result<(), String> {
        // (off macOS the jail has one variant, Bwrap)
        #[allow(clippy::infallible_destructuring_match)]
        let b = match &self.jail {
            Jail::Bwrap(b) => b,
            #[cfg(target_os = "macos")]
            Jail::Seatbelt(s) => return s.wait_machine(&self.name),
        };
        let start = Instant::now();
        let mut killed = false;
        loop {
            let left = holder::machines(&b.holder, &self.name);
            if left.is_empty() {
                return Ok(());
            }
            if start.elapsed() > Duration::from_secs(30) && !killed {
                killed = true;
                for pid in &left {
                    if let Some(p) = rustix::process::Pid::from_raw(*pid) {
                        let _ = rustix::process::kill_process(p, rustix::process::Signal::KILL);
                    }
                }
            }
            if start.elapsed() > Duration::from_secs(40) {
                return Err(format!(
                    "the VM's process still runs (pid {})",
                    left.iter().map(ToString::to_string).collect::<Vec<_>>().join(" ")
                ));
            }
            std::thread::sleep(Duration::from_millis(50));
        }
    }

    /// macOS: the msb clients a killed `run` left of this VM, once msb confirmed it stopped (review round 1, M2), each
    /// ended only while it is still that client; Linux: bubblewrap's `--die-with-parent` ended them with `run`.
    #[cfg_attr(
        not(target_os = "macos"),
        allow(clippy::unused_self, clippy::unnecessary_wraps)
    )]
    fn end_clients(&self) -> Result<(), String> {
        #[cfg(target_os = "macos")]
        if let Jail::Seatbelt(s) = &self.jail {
            return s.end_clients(&self.name);
        }
        Ok(())
    }

    /// Every process of the run's user in the guest: SIGTERM, then SIGKILL after SECS.
    fn kill_user(&self, secs: u32) -> Result<(), String> {
        let wait = MSB_WAIT + Duration::from_secs(u64::from(secs));
        let mut out = Vec::new();
        match self.script(
            &self.user(),
            guest::KILL,
            &[self.plan.tools_path.clone(), secs.to_string()],
            Input::Null,
            Sink::Memory(&mut out),
            SMALL,
            wait,
        ) {
            Outcome::Done { code: 0, .. } => Ok(()),
            o => Err(format!(
                "stopping the run's processes in the VM failed: {}",
                o.why()
            )),
        }
    }

    /// The collect (design §3): the guest's facts, the clone's status, its git folders and a bundle per git directory,
    /// each its own exec, capped; `msb/look/collect.json`, and `collected` when every item came back. What an earlier
    /// collect (PREV) took is kept, never taken again or removed (review round 2, finding 1: a bundle may be the only
    /// copy of its commits); each other item is written to `NAME.part` and renamed into place once whole, and
    /// collect.json is replaced the same way.
    #[allow(clippy::many_single_char_names)] // c, p, t, o, f: the collect, plan, tools' PATH, outcome, files
    fn collect(&self, f: &Files, prev: Option<&Collect>) -> Result<Collect, String> {
        let look = f.dir.join("look");
        dir_new(&look).map_err(|e| format!("{}: {e}", look.display()))?;
        let mut c = Collect {
            vm: "collected".into(),
            kernel: prev.and_then(|p| p.kernel.clone()),
            boot_id_differs: prev.and_then(|p| p.boot_id_differs),
            ..Collect::default()
        };
        let p = &self.plan;
        let t = p.tools_path.clone();
        if let Ok(out) = self.must(
            false,
            "reading the guest's facts",
            guest::FACTS,
            std::slice::from_ref(&t),
            Input::Null,
        ) {
            let mut it = out.lines();
            c.kernel = it.next().map(String::from).or(c.kernel);
            let host = host_boot_id();
            c.boot_id_differs = it
                .next()
                .map(|b| !b.trim().eq_ignore_ascii_case(host.trim()))
                .or(c.boot_id_differs);
        }
        let user = self.user();
        let have = |name: &str| is_own_file(&f.look(name));
        let mut item = |name: &str, script: &str, args: Vec<String>, cap: u64| -> u64 {
            if let Some(said) = lifecycle::kept(prev, name, have) {
                let bytes = fs::symlink_metadata(f.look(name)).map_or(0, |m| m.len());
                c.items.insert(name.to_string(), said);
                return bytes;
            }
            let part = f.look(&format!("{name}.part"));
            let _ = fs::remove_file(&part);
            let o = self.script(
                &user,
                script,
                &args,
                Input::Null,
                Sink::File(&part),
                cap,
                ITEM_WAIT,
            );
            let (said, bytes) = match &o {
                Outcome::Done { code: 0, bytes, .. } => match durable_rename(&part, &f.look(name)) {
                    Ok(()) => ("ok".to_string(), *bytes),
                    Err(e) => (format!("failed: {name}: {e}"), 0),
                },
                Outcome::Done { code: 3, .. } if name.ends_with(".bundle") => ("none".to_string(), 0),
                Outcome::OverCap(_) => (o.why(), 0),
                _ => (format!("failed: {}", o.why()), 0),
            };
            // only ever the part: a file at the final path is whole, a success (kept above), never removed
            let _ = fs::remove_file(&part);
            c.items.insert(name.to_string(), said);
            bytes
        };
        item(
            "status.txt",
            guest::STATUS,
            vec![t.clone(), p.workspace.clone()],
            4 << 20,
        );
        item(
            "gits.z",
            guest::GITS,
            vec![t.clone(), p.workspace.clone()],
            1 << 20,
        );
        let mut left = p.limits.bundle_max;
        left -= item(
            "top.bundle",
            guest::BUNDLE,
            vec![t.clone(), format!("{}/.git", p.workspace), p.base.clone()],
            left,
        )
        .min(left);
        for s in &p.scions {
            let gd = format!("{}/.git/modules/{}", p.workspace, s.name);
            left -= item(
                &format!("{}.bundle", s.key),
                guest::BUNDLE,
                vec![t.clone(), gd, s.commit.clone()],
                left,
            )
            .min(left);
        }
        write_collect(f, &c)?;
        Ok(c)
    }
}

/// PART renamed to PATH durably: PART's data on disk first, then the rename, then its folder, so after a crash PATH is
/// either absent or whole.
fn durable_rename(part: &Path, path: &Path) -> Result<(), String> {
    use std::os::unix::fs::OpenOptionsExt as _;
    let at = |p: &Path, e: std::io::Error| format!("{}: {e}", p.display());
    fs::OpenOptions::new()
        .read(true)
        .custom_flags(capped::nofollow())
        .open(part)
        .and_then(|f| f.sync_all())
        .map_err(|e| at(part, e))?;
    fs::rename(part, path).map_err(|e| at(path, e))?;
    let dir = path.parent().unwrap_or(Path::new("."));
    fs::File::open(dir)
        .and_then(|d| d.sync_all())
        .map_err(|e| at(dir, e))
}

/// BYTES at PATH, whole or not at all: written to `PATH.part`, then renamed over PATH, durably.
fn publish(path: &Path, bytes: &[u8]) -> Result<(), String> {
    let mut part = path.as_os_str().to_owned();
    part.push(".part");
    let part = PathBuf::from(part);
    write_new(&part, bytes, 0o600).map_err(|e| e.to_string())?;
    durable_rename(&part, path)
}

/// `msb/look/collect.json` (replaced whole), and `msb/look/collected` once every item came back (the VM's disk may
/// go).
fn write_collect(f: &Files, c: &Collect) -> Result<(), String> {
    let look = f.dir.join("look");
    dir_new(&look).map_err(|e| e.to_string())?;
    let text = serde_json::to_string(c).map_err(|e| e.to_string())?;
    publish(&f.look("collect.json"), format!("{text}\n").as_bytes())?;
    if c.complete() {
        write_new(&f.look("collected"), b"", 0o600).map_err(|e| e.to_string())?;
    }
    Ok(())
}

/// The files the collect takes, by name: what [`Collect::lost`] names when nothing came back.
fn collect_files(plan: &Plan) -> Vec<String> {
    let mut v: Vec<String> = ["status.txt", "gits.z", "top.bundle"].map(String::from).to_vec();
    v.extend(plan.scions.iter().map(|s| format!("{}.bundle", s.key)));
    v
}

/// The holder's sleep: coreutils', beside the config's env.
fn sleep_of(cfg: &Config) -> String {
    let env = cfg.env.as_deref().unwrap_or("/nonexistent/env");
    format!("{}/sleep", env.rsplit_once('/').map_or("", |(d, _)| d))
}

/// How long a holder lives at most: the run's time limit and msb's backstop, and an hour for the boot and the collect.
fn holder_secs(plan: &Plan) -> u64 {
    plan.limits.max_duration + config::BACKSTOP_SECS + 3600
}

/// The run's VM: in the holder `msb/holder` records when it still runs and FRESH is false (`after`, `cleanup`), else
/// in a new one, recorded (`run`; or the holder is gone, and the VM with it).
fn vm_for(cfg: &Config, f: &Files, plan: Plan, fresh: bool) -> Result<Vm, String> {
    let name = f
        .name()
        .ok_or("msb/name is missing or not a name pot-msb made (run prepare first)")?;
    // macOS: no holder; each msb under Seatbelt, the machine found by its command line every time
    #[cfg(target_os = "macos")]
    {
        let _ = fresh;
        let dir = fs::canonicalize(&f.dir).map_err(|e| format!("{}: {e}", f.dir.display()))?;
        let s = jail::Seatbelt::new(cfg, &dir, &name, !plan.routes.is_empty())?;
        return Ok(Vm {
            jail: Jail::Seatbelt(s),
            name,
            shell: plan.shell.clone(),
            plan,
        });
    }
    #[allow(unreachable_code)]
    let confine = Confine::new(cfg)?;
    let record = f.at("holder");
    // the recorded holder, joined; a new one only where it is confirmed gone (or `run`'s, FRESH): one that can't be
    // joined but may be running keeps its record, and this fails (round 5, finding 1)
    let running = if fresh {
        None
    } else {
        match f.holder_record()? {
            None => None,
            Some(h) => holder::attach(&h)
                .map_err(|e| {
                    format!(
                        "the run's holder (pid {}) could not be joined, so it is kept: {e}",
                        h.pid1
                    )
                })?
                .map(|j| (h, j)),
        }
    };
    let (holder, joined, child) = if let Some((h, j)) = running {
        (h, j, None)
    } else {
        let base = match &cfg.base_closure {
            Some(b) => config::closure_lines(b, "base")?,
            None => return Err("the backend's --config names no baseClosure".into()),
        };
        let argv = confine.holder_argv(&name, &base, &sleep_of(cfg), holder_secs(&plan));
        let (h, mut child) = holder::start(&argv, holder::Nest::Vm)?;
        let placed = remove_tree(&record)
            .and_then(|()| write_whole(&record, h.line().as_bytes(), 0o600))
            .map_err(|e| format!("{}: {e}", record.display()));
        match placed.and_then(|()| holder::join(&h)) {
            Ok(j) => (h, j, Some(child)),
            Err(e) => {
                let _ = holder::kill(&h);
                let _ = child.kill();
                let _ = child.wait();
                return Err(e);
            }
        }
    };
    Ok(Vm {
        jail: Jail::Bwrap(Bwrap {
            confine,
            home: fs::canonicalize(&f.dir)
                .map_err(|e| format!("{}: {e}", f.dir.display()))?
                .join("home"),
            holder,
            joined,
            child,
            record,
        }),
        name,
        shell: plan.shell.clone(),
        plan,
    })
}

/// The host's boot id, which the guest's must differ from (`separate-kernel`, checked by every run): Linux's
/// `/proc/sys/kernel/random/boot_id`; on macOS `kern.bootsessionuuid`, which a Linux guest's can't match, so there the
/// check proves nothing and `separate-kernel` rests on Hypervisor.framework (review L6).
fn host_boot_id() -> String {
    #[cfg(target_os = "macos")]
    return procs::boot_session().unwrap_or_default();
    #[cfg(not(target_os = "macos"))]
    fs::read_to_string("/proc/sys/kernel/random/boot_id").unwrap_or_default()
}

/// The caller's terminal, when stdin is one (`msb exec -t` under Seatbelt may open it by name): `/usr/bin/tty`'s
/// answer, else none.
#[cfg(target_os = "macos")]
fn stdin_tty() -> Option<PathBuf> {
    let out = Command::new("/usr/bin/tty")
        .env_clear()
        .stdin(std::process::Stdio::inherit())
        .stderr(std::process::Stdio::null())
        .output()
        .ok()?;
    let t = String::from_utf8(out.stdout).ok()?;
    let t = t.trim();
    (out.status.success() && t.starts_with("/dev/")).then(|| PathBuf::from(t))
}

// ---------------------------------------------------------------------------------------------------------------
// run

/// What `run` reached, for its teardown.
#[derive(Default)]
struct Reached {
    created: bool,
    started: bool,
    stopped: Option<&'static str>,
}

/// The host helpers' folder as `create` and `start` bind it ([`Shape::Boot`]'s vsock): `RUNDIR/msb/vsock`, with any
/// route.
fn vsock_of(f: &Files, p: &Plan) -> Option<String> {
    (!p.routes.is_empty()).then(|| f.vsock().to_string_lossy().into_owned())
}

/// Boot the VM and make it the run's: steps 1-7 of design §2. Every early return is a refusal; the teardown stops and
/// removes the VM (the command never started).
#[allow(clippy::too_many_lines)] // the run's steps before the command, in order
fn boot(cfg: &Config, f: &Files, vm: &Vm, stop: &AtomicBool, reached: &mut Reached) -> Result<(), String> {
    use std::os::unix::fs::DirBuilderExt as _;
    let p = &vm.plan;
    let paths = paths(cfg)?;
    let image = cfg.image.clone().ok_or("the backend's --config names no image")?;
    let image_ref = cfg
        .image_ref
        .clone()
        .ok_or("the backend's --config names no imageRef")?;
    let argv: Vec<String> = read_own(&f.at("create.argv"))
        .map_err(|e| format!("{e} (run prepare first)"))?
        .strip_suffix(&[0])
        .unwrap_or_default()
        .split(|b| *b == 0)
        .map(|a| String::from_utf8_lossy(a).into_owned())
        .collect();
    if argv.first().map(String::as_str) != Some("create")
        || !argv.contains(&vm.name)
        || argv.last() != Some(&image_ref)
    {
        return Err("msb/create.argv was not prepared for this VM and image: run prepare again".into());
    }
    let stopped = || stop.load(Ordering::Relaxed);
    fs::DirBuilder::new()
        .mode(0o700)
        .create(vm.home())
        .map_err(|e| format!("{}: {e}", vm.home().display()))?;
    // macOS: msb's TMPDIR, in its home (the profile allows writes there alone)
    #[cfg(target_os = "macos")]
    fs::DirBuilder::new()
        .mode(0o700)
        .create(vm.home().join("tmp"))
        .map_err(|e| format!("{}/tmp: {e}", vm.home().display()))?;
    vm.load(image, image_ref).map_err(|e| format!("msb load: {e}"))?;
    if stopped() {
        return Ok(());
    }
    f.mark("created")?;
    reached.created = true;
    vm.msb(
        &Shape::Boot {
            store: p.store_shape(),
            vsock: vsock_of(f, p),
        },
        &argv,
    )
    .map_err(|e| format!("msb create: {e}"))?;
    // macOS: the VM's machine daemonized out of pot-msb's reach; msb returned once it runs, found by its command line
    #[cfg(target_os = "macos")]
    if let Jail::Seatbelt(s) = &vm.jail {
        if machine::find(&s.msb, &vm.name)
            .map_err(|e| format!("finding the VM's machine: {e}"))?
            .is_empty()
        {
            return Err("msb create returned, but no machine of the VM runs".into());
        }
    }
    // the guest's own kernel, before anything of the run's enters it
    let mut setup = vec![
        p.tools_path.clone(),
        p.uid.to_string(),
        p.gid.to_string(),
        p.user.clone(),
        p.group.clone(),
        p.home.clone(),
        p.shell.clone(),
        paths.cacert.clone(),
        paths.sh.clone(),
        paths.env.clone(),
    ];
    setup.push(p.workspace.clone());
    let out = vm.must(true, "the VM's setup", guest::SETUP, &setup, Input::Null)?;
    let mut lines = out.lines();
    let (kernel, boot_id) = (lines.next().unwrap_or(""), lines.next().unwrap_or(""));
    let host_boot = host_boot_id();
    if boot_id.is_empty() || boot_id.trim().eq_ignore_ascii_case(host_boot.trim()) {
        return Err("the run's VM shares the host's kernel: nothing runs".into());
    }
    if let Some(want) = &cfg.guest_kernel {
        if kernel != want {
            return Err(format!(
                "the VM's kernel is {kernel}, not the pinned {want}: nothing runs"
            ));
        }
    }
    if stopped() {
        return Ok(());
    }
    let policy = read_own(&f.rundir.join("policy.json")).map_err(|e| e.to_string())?;
    let explain = read_own(&f.rundir.join("explain.txt")).ok();
    let why = read_own(&f.rundir.join("why.json")).ok();
    vm.must(
        true,
        "placing the policy",
        guest::POLICY,
        &[
            p.tools_path.clone(),
            p.home.clone(),
            p.uid.to_string(),
            p.gid.to_string(),
            p.pot_bin.clone().unwrap_or_default(),
            p.hidden.clone(),
        ],
        Input::Bytes(guest::policy_records(&policy, explain.as_deref(), why.as_deref())),
    )?;
    // the seed: pot's clone, as tar, into the guest at the workspace's path, the user's; its git configs with no URL
    // (round 2, finding 6: a remote's URL can carry a credential), but with git.fetch the clone's remote and submodule
    // URLs, which pot's clone holds credential-free (lead decision 1)
    // the host's tar and git (on Linux the guest's own store paths; on macOS the darwin builds, run by the host's
    // bash), and the guest's tar
    let tar = paths.tar.clone();
    let host_tar = cfg.tar.clone().ok_or("the backend's --config names no tar")?;
    let host_git = cfg.git.clone().ok_or("the backend's --config names no git")?;
    let host_bash = if probe::MACOS {
        "/bin/bash"
    } else {
        p.shell.as_str()
    };
    let configs = private_dir("seed")?;
    let made = seed_configs(&host_git, p, &configs);
    let argv = made.map(|made| seed_tar_argv(host_bash, &host_tar, &p.clone, &configs, &seed_rels(p), &made));
    let argv = match argv {
        Ok(a) => a,
        Err(e) => {
            let _ = remove_tree(&configs);
            return Err(e);
        }
    };
    let mut seed = Command::new(&argv[0])
        .args(&argv[1..])
        .env_clear()
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped())
        .spawn()
        .map_err(|e| format!("can't run {host_tar}: {e}"))?;
    let pipe = seed.stdout.take().ok_or("the seed's tar has no output")?;
    let mut out = Vec::new();
    let into = capped::run_watched(
        &mut vm.command(
            &Shape::Exec { tty: false },
            &[
                "exec",
                PIPES,
                "-u",
                &vm.user(),
                &vm.name,
                "--",
                &tar,
                "-C",
                &p.workspace,
                "--ignore-zeros",
                "-xf",
                "-",
            ]
            .map(String::from),
        ),
        Input::Pipe(pipe.into()),
        Sink::Memory(&mut out),
        SMALL,
        Duration::from_secs(3600),
        &|pid| vm.started(pid),
    );
    let host = seed.wait_with_output().map_err(|e| e.to_string());
    let _ = remove_tree(&configs);
    let host = host?;
    if !host.status.success() {
        let why = String::from_utf8_lossy(&host.stderr);
        return Err(format!(
            "the seed's tar of {} failed: {}",
            p.clone,
            visible(why.lines().last().unwrap_or(""))
        ));
    }
    if !matches!(into, Outcome::Done { code: 0, .. }) {
        return Err(format!("the seed into the VM failed: {}", into.why()));
    }
    let head = vm.must(
        false,
        "reading the clone's HEAD",
        guest::HEAD,
        &[p.tools_path.clone(), p.workspace.clone()],
        Input::Null,
    )?;
    if head.trim() != p.base {
        return Err(format!(
            "the clone in the VM is at {}, not the clone's base {}: nothing runs",
            visible(head.trim()),
            p.base
        ));
    }
    if stopped() {
        return Ok(());
    }
    vm.must(
        true,
        "making the clone's pins",
        guest::PINS,
        &[
            p.tools_path.clone(),
            p.uid.to_string(),
            p.gid.to_string(),
            p.home.clone(),
        ],
        Input::Bytes(guest::pin_records(&p.pins)),
    )?;
    // the guest's relays, as root, before anything of the user's runs: each route's guest end listening
    if !p.relay_args.is_empty() {
        let mut out = Vec::new();
        match vm.script(
            "0:0",
            guest::RELAYS,
            &p.relay_args,
            Input::Null,
            Sink::Memory(&mut out),
            SMALL,
            MSB_WAIT,
        ) {
            Outcome::Done { code: 0, .. } => {}
            Outcome::Done { code: 2, .. } => return Err("the guest's relays did not start".into()),
            o => {
                return Err(format!(
                    "starting the guest's relays in the VM failed: {}",
                    o.why()
                ));
            }
        }
    }
    let recs = guest::env_records(&p.records(|n| std::env::var_os(n)));
    vm.must(
        false,
        "placing the run's variables",
        guest::ENV,
        std::slice::from_ref(&p.tools_path),
        Input::Bytes(recs),
    )?;
    Ok(())
}

/// The clone's git configs as the seed carries them (the top's `.git/config` and each scion's
/// `.git/modules/NAME/config`), copied into DIR at the same paths with every URL removed: `remote.*.url` and
/// `pushurl`, `submodule.*.url` and `url.*.insteadOf` (a remote's or a mirror's URL can hold a credential or a signed
/// query, and the guest is offline); with a git.fetch binding the clone's `remote.*.url` and `submodule.*.url` stay
/// (`Plan::seed_url_keys`), unless one still carries a credential ([`url_carries_credential`]: then it goes too). A
/// submodule whose URL went stays active (`submodule.NAME.active`), as its URL
/// made it. Host git, on pot's own copies only, reading no config but the file; no value is ever an argument.
/// The paths written, relative (`./.git/config`, …).
/// A config that is not there is not carried; any other read error (an unreadable file, one that is not a regular
/// file) stops the seed: the first archive leaves out every expected config whatever was read (review round 3,
/// finding 6), so nothing of an original reaches the guest either way.
fn seed_configs(git: &str, p: &Plan, dir: &Path) -> Result<Vec<String>, String> {
    let mut made = vec![];
    for rel in seed_rels(p) {
        let bytes = match read_own(&Path::new(&p.clone).join(&rel)) {
            Ok(b) => b,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
            Err(e) => return Err(format!("the seed's git config can't be read: {e}")),
        };
        let dst = dir.join(&rel);
        if let Some(parent) = dst.parent() {
            fs::create_dir_all(parent).map_err(|e| format!("{}: {e}", parent.display()))?;
        }
        write_new(&dst, &bytes, 0o600).map_err(|e| e.to_string())?;
        let cfg = |args: &[&str]| {
            Command::new(git)
                .arg("config")
                .arg("--file")
                .arg(&dst)
                .args(args)
                .env_clear()
                .env("GIT_CONFIG_NOSYSTEM", "1")
                .env("GIT_CONFIG_GLOBAL", "/dev/null")
                .env("HOME", "/nonexistent")
                .stdin(std::process::Stdio::null())
                .output()
                .map_err(|e| format!("can't run {git}: {e}"))
        };
        let names = cfg(&["-z", "--name-only", "--get-regexp", p.seed_url_keys()])?;
        // 1: none matched
        if !names.status.success() && names.status.code() != Some(1) {
            return Err(format!(
                "the seed's {rel}: git config failed: {}",
                visible(
                    String::from_utf8_lossy(&names.stderr)
                        .lines()
                        .last()
                        .unwrap_or("")
                )
            ));
        }
        let mut names: Vec<String> = String::from_utf8_lossy(&names.stdout)
            .split('\0')
            .filter(|n| !n.is_empty())
            .map(str::to_string)
            .collect();
        if p.keep_urls {
            // the kept URLs too, when one still carries a credential (msb network review 1, finding 5): pot's clone
            // strips them, so only an older clone's would; the values come on git's stdout, never as an argument
            let kept = cfg(&["-z", "--get-regexp", KEPT_URL_KEYS])?;
            names.extend(
                String::from_utf8_lossy(&kept.stdout)
                    .split('\0')
                    .filter_map(|kv| kv.split_once('\n'))
                    .filter(|(_, v)| url_carries_credential(v))
                    .map(|(k, _)| k.to_string()),
            );
            names.dedup();
        }
        for name in names.iter().map(String::as_str) {
            let o = cfg(&["--unset-all", name])?;
            if !o.status.success() {
                return Err(format!("the seed's {rel}: git config --unset-all failed"));
            }
            if let Some(sub) = lifecycle::submodule_of_url(name) {
                let active = format!("submodule.{sub}.active");
                if !cfg(&["--get", &active])?.status.success() {
                    cfg(&[&active, "true"])?;
                }
            }
        }
        made.push(rel);
    }
    Ok(made)
}

/// The URL keys the seed keeps with a git.fetch binding ([`plan::FETCH_URL_KEYS`] removes the others).
const KEPT_URL_KEYS: &str = r"^(remote\..*\.url|submodule\..*\.url)$";

/// Whether core/clones.py's `without_credentials` would change URL: in a URL with a scheme, a userinfo (an ssh user
/// name alone is kept), a query or a fragment. A URL with no scheme (scp-like, a path) is never changed.
fn url_carries_credential(url: &str) -> bool {
    let Some((scheme, rest)) = url.split_once("://") else {
        return false;
    };
    let auth = rest.split('/').next().unwrap_or("");
    if let Some((user, _)) = auth.rsplit_once('@') {
        let ssh = matches!(
            scheme.to_ascii_lowercase().as_str(),
            "ssh" | "git+ssh" | "ssh+git"
        );
        if !ssh || user.contains([':', '?', '#']) {
            return true;
        }
    }
    rest.contains(['?', '#'])
}

/// The git configs the seed carries only as copies with no URL: the top's and each scion's, relative to the clone.
fn seed_rels(p: &Plan) -> Vec<String> {
    let mut rels = vec!["./.git/config".to_string()];
    rels.extend(
        p.scions
            .iter()
            .map(|s| format!("./.git/modules/{}/config", s.name)),
    );
    rels
}

/// The seed's host side: one stream of two tar archives, pot's clone without any of the git configs `left_out` (every
/// expected one, [`seed_rels`], whatever was read), then the copies in DIR that [`seed_configs`] `made`, which the
/// guest's `tar --ignore-zeros` unpacks as one. Run by bash, every value an argument.
fn seed_tar_argv(
    bash: &str,
    tar: &str,
    clone: &str,
    dir: &Path,
    left_out: &[String],
    made: &[String],
) -> Vec<String> {
    let mut v: Vec<String> = vec![
        bash.into(),
        "-c".into(),
        concat!(
            r#"set -e; t=$1 c=$2 d=$3 k=$4; shift 4; x=("${@:1:k}"); shift "$k"; "#,
            r#""$t" -C "$c" --numeric-owner --no-xattrs --no-acls --one-file-system --anchored --no-wildcards "${x[@]}" -cf - .; "#,
            r#"if [ "$#" != 0 ]; then "$t" -C "$d" --numeric-owner --no-xattrs --no-acls --no-recursion -cf - "$@"; fi"#
        )
        .into(),
        "pot-msb-seed".into(),
        tar.into(),
        clone.into(),
        dir.to_string_lossy().into_owned(),
        left_out.len().to_string(),
    ];
    v.extend(left_out.iter().map(|r| format!("--exclude={r}")));
    v.extend(made.iter().cloned());
    v
}

/// Run the command (step 8): the caller's stdio, `-t` when stdin is a terminal. SIGTERM or SIGHUP, or the run's time
/// limit, stops it: every process of the user's gets SIGTERM, then SIGKILL after 10 s.
fn command(cfg: &Config, vm: &Vm, stop: &AtomicBool, reached: &mut Reached) -> Result<u8, String> {
    use std::io::IsTerminal as _;
    let p = &vm.plan;
    let env = cfg.env.clone().ok_or("the backend's --config has no env")?;
    let tty = std::io::stdin().is_terminal();
    let mut a: Vec<String> = vec!["exec".into(), if tty { "-t".into() } else { PIPES.into() }];
    a.extend([
        "-u".into(),
        vm.user(),
        vm.name.clone(),
        "--".into(),
        p.shell.clone(),
        "-c".into(),
    ]);
    a.extend([guest::ENTRY.to_string(), "pot-msb".into(), guest::ENV_FILE.into()]);
    let names = p.names();
    a.push(names.len().to_string());
    a.extend(names);
    a.extend(p.last_hop(&env));
    let mut cmd = vm.command(&Shape::Exec { tty }, &a);
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("can't run {}: {e}", cmd.get_program().to_string_lossy()))?;
    vm.started(child.id());
    let deadline = Instant::now() + Duration::from_secs(p.limits.max_duration);
    let mut asked: Option<Instant> = None;
    let status = loop {
        match child.try_wait() {
            Ok(Some(s)) => break s,
            Ok(None) => {}
            Err(e) => return Err(format!("waiting for msb exec: {e}")),
        }
        if asked.is_none() && (stop.load(Ordering::Relaxed) || Instant::now() >= deadline) {
            reached.stopped = Some(if stop.load(Ordering::Relaxed) {
                "a signal"
            } else {
                "its time limit"
            });
            asked = Some(Instant::now());
            let _ = vm.kill_user(10);
        }
        if asked.is_some_and(|t| t.elapsed() > Duration::from_secs(20)) {
            let _ = child.kill();
        }
        std::thread::sleep(Duration::from_millis(20));
    };
    if reached.stopped.is_some() {
        return Ok(143);
    }
    Ok(exit_code(status))
}

/// The host helpers `run` starts before the VM boots (design §5), each in `RUNDIR/msb/vsock`, all in the helpers'
/// holder (msb network review 2: [`holder::Helpers`], recorded in `msb/helpers-holder` before any starts): pot's
/// proxy, its broker, the nix relay. Dropped after the command and its user's processes ended (and on every early
/// return), it ends the holder, and with it every helper and whatever they started, wherever it moved (the kernel ends
/// a PID namespace's processes with its PID 1), then clears the caller's pane (status.relay, once the command
/// started; [`clear_pane`], 2 s at most); once the holder's end is confirmed, its record goes and their sockets and the nix relay's script are removed,
/// never through a link. Not confirmed: all are kept, and said, for `after` and `cleanup`. A `run` killed with
/// SIGKILL takes the holder with it (`--die-with-parent`); `after` and `cleanup` confirm it from the record.
struct HostHelpers {
    /// bubblewrap's host process of each helper (its parent; the helper is in the holder).
    procs: Vec<std::process::Child>,
    files: Vec<PathBuf>,
    /// workmux's `set-window-status clear` and the pane, set once the command started.
    clear: Option<Vec<String>>,
    /// The helpers' holder, once recorded; None: nothing was started.
    holder: Option<holder::Helpers>,
    /// macOS: the helpers' session, its supervisor `run`'s child (shared with the VM, which registers its msb
    /// clients with it); None: nothing was started.
    #[cfg(target_os = "macos")]
    session: Option<jail::Shared>,
}

impl HostHelpers {
    /// The helpers ended: Linux's holder, or macOS's session (its supervisor tears it down). Not confirmed gone: why.
    fn end(&mut self) -> Option<String> {
        #[cfg(target_os = "macos")]
        if let Some(shared) = self.session.take() {
            let session = shared.lock().ok().and_then(|mut s| s.take());
            return session.and_then(|s| lifecycle::helpers_left(&s.end()));
        }
        self.holder.take().and_then(|h| lifecycle::helpers_left(&h.end()))
    }
}

impl Drop for HostHelpers {
    fn drop(&mut self) {
        // the holder first (msb network review 3, finding 7): no helper is left to set the pane after it is cleared,
        // and nothing of the teardown waits on workmux
        let left = self.end();
        if let Some(c) = self.clear.as_ref() {
            clear_pane(c, PANE_WAIT);
        }
        if let Some(m) = left {
            eprintln!("{}", visible(&format!("pot: {m}")));
            return;
        }
        // each exits once its helper has (the holder's end waited for that)
        for c in &mut self.procs {
            let _ = c.kill();
            let _ = c.wait();
        }
        for f in &self.files {
            if f.symlink_metadata().is_ok_and(|m| !m.is_dir()) {
                let _ = fs::remove_file(f);
            }
        }
    }
}

/// How long the pane's clear may take: then workmux, and whatever it started in its process group, is killed.
const PANE_WAIT: Duration = Duration::from_secs(2);

/// workmux's `set-window-status clear` and the pane (C: the command, its two words, the pane), in a process group of
/// its own, for WAIT at most: then the group is killed (msb network review 3, finding 7: a stalled workmux kept `run`
/// holding the lock, and `after` at 75), and it is reaped off this path, by a thread of its own that nothing waits for
/// (msb network review 4, finding 6: a workmux in uninterruptible I/O outlives SIGKILL until that I/O ends, and
/// waiting for it kept the lock all the same). Whether it cleared is not said: a pane left set is cosmetic.
fn clear_pane(c: &[String], wait: Duration) {
    clear_pane_with(c, wait, |g| {
        let _ = rustix::process::kill_process_group(g, rustix::process::Signal::KILL);
    });
}

/// [`clear_pane`], its group's SIGKILL KILL (a test's stands in for a workmux that outlives it).
fn clear_pane_with(c: &[String], wait: Duration, kill: impl FnOnce(rustix::process::Pid)) {
    use std::os::unix::process::CommandExt as _;
    let [cmd, a, b, pane] = c else { return };
    let mut command = Command::new(cmd);
    command.args([a, b]).env_clear();
    for k in pot_backend::helpers::PROXY_KEEP {
        if let Some(v) = std::env::var_os(k) {
            command.env(k, v);
        }
    }
    let Ok(mut child) = command
        .env("TMUX_PANE", pane)
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .process_group(0)
        .spawn()
    else {
        return;
    };
    let deadline = Instant::now() + wait;
    while matches!(child.try_wait(), Ok(None)) {
        if Instant::now() >= deadline {
            // its group: the child's pid, not yet reaped, so the group's id is still its own
            if let Some(g) = i32::try_from(child.id())
                .ok()
                .and_then(rustix::process::Pid::from_raw)
            {
                kill(g);
            }
            // reaped once it has exited, by a thread nothing joins: `run` goes on, and exits, without it
            std::thread::spawn(move || {
                let _ = child.wait();
            });
            return;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
}

/// Start the host helpers PLAN names in F's `msb/vsock` (which prepare made: a real folder), as the container does:
/// the proxy (its log `RUNDIR/proxy.log`), then the broker and the nix relay (their log `RUNDIR/bindings.log`, the
/// script `nix-relay` written 0500, the broker's key files' `~` the caller's HOME), each socket waited for up to 5 s.
/// First the helpers' holder is started and recorded (`msb/helpers-holder`); each helper then starts in it
/// ([`Confine::in_helpers`]), so a `run` killed at any moment leaves no helper, or a recorded holder that holds every
/// one. A record already there (an earlier start's holder, not confirmed gone) is a refusal. With no route, nothing.
/// An error is a refusal before any VM exists; what did start is ended (the guard's drop).
fn start_host_helpers(cfg: &Config, f: &Files, vm: &Vm, lock: &Lock) -> Result<HostHelpers, String> {
    use pot_backend::helpers as h;
    let plan = &vm.plan;
    let mut g = HostHelpers {
        procs: vec![],
        files: vec![],
        clear: None,
        holder: None,
        #[cfg(target_os = "macos")]
        session: None,
    };
    // (off macOS the jail has one variant, Bwrap)
    #[allow(clippy::infallible_destructuring_match)]
    let bw = match &vm.jail {
        Jail::Bwrap(b) => b,
        #[cfg(target_os = "macos")]
        Jail::Seatbelt(s) => return start_session(f, vm, lock, s, g),
    };
    let _ = lock;
    let path = f.at(lifecycle::HELPERS_RECORD);
    if path.symlink_metadata().is_ok() {
        return Err(format!(
            "{} names the helpers' holder of an earlier start, which may still run: run cleanup, then prepare again",
            path.display()
        ));
    }
    if plan.routes.is_empty() {
        return Ok(g);
    }
    let cwd = f.vsock();
    if !is_real_dir(&cwd) {
        return Err(format!(
            "{} is not a folder (a link, or missing): run prepare again",
            cwd.display()
        ));
    }
    let argv = bw.confine.helpers_holder_argv(&sleep_of(cfg), holder_secs(plan));
    let ns = g.holder.insert(holder::Helpers::start(&argv, &path)?).ns()?;
    let held = |a: &Option<Vec<String>>| a.as_ref().map(|a| bw.confine.in_helpers(ns, &cwd, a));
    let hp = &plan.helpers;
    if let Some(proxy) = held(&hp.proxy) {
        g.files.push(cwd.join("proxy.sock"));
        g.procs
            .push(h::start_proxy(&cwd, &f.rundir.join("proxy.log"), &proxy)?);
    }
    let relay = held(&hp.nix_relay);
    let nix = match (&relay, &hp.nix_script) {
        (Some(r), Some(s)) => Some((r.as_slice(), s.as_str())),
        (None, _) => None,
        (Some(_), None) => return Err("the plan's nix relay has no script: run prepare again".into()),
    };
    h::start_bindings(
        &cwd,
        &f.rundir.join("bindings.log"),
        held(&hp.broker).as_deref(),
        nix,
        &mut g.procs,
        &mut g.files,
    )?;
    if let Some(h) = &mut g.holder {
        h.seal();
    }
    Ok(g)
}

/// macOS's host helpers (design §5, lead decision 7): the helpers' supervisor, `pot-msb supervise RUNDIR/msb`, started
/// with `run.lock` (LOCK, held: `after` and `cleanup` wait until it has exited) as its stdin, in a session of its own,
/// starts pot's proxy and broker (`--worker-groups`) in it, each in `RUNDIR/msb/vsock` with the caller's variables it
/// keeps, their logs made afresh, and waits for their sockets. Started for every run, with no helper when it has no
/// route: the run's msb clients are registered with it (review M2). Its end (the guard's drop, or `run` gone) tears
/// the session down. A helper that does not start is a refusal, and no VM is made.
#[cfg(target_os = "macos")]
fn start_session(
    f: &Files,
    vm: &Vm,
    lock: &Lock,
    s: &jail::Seatbelt,
    mut g: HostHelpers,
) -> Result<HostHelpers, String> {
    use pot_backend::helpers as h;
    let keep = |k: &[&str]| k.iter().map(|x| (*x).to_string()).collect::<Vec<_>>();
    let plan = &vm.plan;
    let cwd = f.vsock();
    let mut specs = vec![];
    if !plan.routes.is_empty() {
        if !is_real_dir(&cwd) {
            return Err(format!(
                "{} is not a folder (a link, or missing): run prepare again",
                cwd.display()
            ));
        }
        if let Some(proxy) = &plan.helpers.proxy {
            let sock = cwd.join("proxy.sock");
            h::make_room(&sock)?;
            g.files.push(sock.clone());
            let log = f.rundir.join("proxy.log");
            h::fresh_log(&log)?;
            specs.push(supervise::Helper {
                argv: proxy.clone(),
                cwd: cwd.clone(),
                keep: keep(h::PROXY_KEEP),
                stdout: Some(log.clone()),
                stderr: Some(log),
                sockets: vec![sock],
            });
        }
        if let Some(broker) = &plan.helpers.broker {
            let mut sockets = vec![];
            for n in h::binding_socks(Some(broker), false) {
                let sock = cwd.join(n);
                h::make_room(&sock)?;
                g.files.push(sock.clone());
                sockets.push(sock);
            }
            let log = f.rundir.join("bindings.log");
            h::fresh_log(&log)?;
            specs.push(supervise::Helper {
                argv: h::expand_key_files(broker, &|n| std::env::var_os(n)),
                cwd: cwd.clone(),
                keep: keep(h::BROKER_KEEP),
                stdout: None,
                stderr: Some(log),
                sockets,
            });
        }
        if plan.helpers.nix_relay.is_some() {
            return Err(
                "the plan has a nix relay, which the msb backend on macOS does not run: run prepare again"
                    .into(),
            );
        }
    }
    s.start_session(&f.dir, &lock.0, &specs)?;
    g.session = Some(std::sync::Arc::clone(&s.session));
    Ok(g)
}

/// Run the command `prepare` planned in a VM of its own; return its status once its commits are collected and the VM
/// stopped (and removed, when the collect took everything).
fn run(cfg: &Config, rundir: &Path) -> Result<u8, Refusal> {
    let ctx = context_of(rundir);
    let refuse = |m: String| Refusal::new(&ctx, m);
    // S6: the handlers first, so a SIGTERM before the command starts ends the run as a stopped one
    let stop = Arc::new(AtomicBool::new(false));
    let int = Arc::new(AtomicBool::new(false));
    for (sig, flag) in [
        (signal_hook::consts::SIGTERM, &stop),
        (signal_hook::consts::SIGHUP, &stop),
        (signal_hook::consts::SIGINT, &int),
    ] {
        signal_hook::flag::register(sig, Arc::clone(flag))
            .map_err(|err| refuse(format!("can't handle signal {sig}: {err}")))?;
    }
    let abs = fs::canonicalize(rundir)
        .map_err(|e| refuse(format!("the run directory {}: {e}", rundir.display())))?;
    let f = Files::new(&abs);
    if !is_real_dir(&f.dir) {
        return Err(refuse(format!("{}: no msb/ (run prepare first)", abs.display())));
    }
    let lock = Lock::take(&f, Duration::ZERO).map_err(|e| refuse(e.text()))?;
    let plan = f.plan().map_err(refuse)?;
    if f.has("created") || f.at("home").symlink_metadata().is_ok() {
        return Err(refuse(
            "this run's VM was made already: run cleanup, then prepare again".into(),
        ));
    }
    let vm = vm_for(cfg, &f, plan, true).map_err(refuse)?;
    // the host helpers, before the VM boots: a helper that does not start is a refusal, and no VM is made
    let mut helpers = start_host_helpers(cfg, &f, &vm, &lock).map_err(refuse)?;
    let mut reached = Reached::default();
    let booted = boot(cfg, &f, &vm, &stop, &mut reached);
    let mut code = None;
    let mut problems: Vec<String> = vec![];
    if booted.is_ok() && !stop.load(Ordering::Relaxed) {
        if let Err(e) = f.mark("started") {
            problems.push(e);
        } else {
            reached.started = true;
            helpers.clear.clone_from(&vm.plan.helpers.clear);
            match command(cfg, &vm, &stop, &mut reached) {
                Ok(c) => code = Some(c),
                Err(e) => problems.push(e),
            }
        }
    }
    // the teardown, on every path: nothing of the user's runs on, the host helpers stop (the collect needs no
    // route), the commits come out, the VM stops
    let mut collected = false;
    if reached.started {
        if let Err(e) = vm.kill_user(2) {
            problems.push(e);
        }
    }
    drop(helpers);
    if reached.started {
        match vm.collect(&f, None) {
            Ok(c) => collected = c.complete(),
            Err(e) => problems.push(format!("the collect: {e}")),
        }
    } else {
        let _ = write_collect(
            &f,
            &Collect {
                vm: "not started".into(),
                ..Collect::default()
            },
        );
    }
    if reached.created {
        // a VM msb could not stop is left running in its holder (never waited for and killed: its guest may not have
        // written everything to its disk yet), for `after`
        if let Err(e) = vm.stop() {
            problems.push(e);
        } else if lifecycle::may_remove_vm(collected, reached.started) {
            if let Err(e) = vm.remove() {
                problems.push(e);
            }
        } else if let Err(e) = vm.wait_machine() {
            problems.push(e);
        }
    }
    if let Some(why) = reached.stopped {
        eprintln!(
            "{}",
            visible(
                &refuse(format!(
                    "the run was stopped by {why}: its commits were collected"
                ))
                .to_string()
            )
        );
    }
    let code = match (booted, code) {
        (_, Some(c)) => c,
        (Err(e), None) => return Err(refuse(e)),
        (Ok(()), None) if stop.load(Ordering::Relaxed) => 143,
        (Ok(()), None) => return Err(refuse(problems.join("; "))),
    };
    write_new(&abs.join("status"), code.to_string().as_bytes(), 0o644)
        .map_err(|err| refuse(format!("can't record the status: {err}")))?;
    for p in problems {
        eprintln!("{}", visible(&refuse(p).to_string()));
    }
    Ok(code)
}

/// A killed run's host helpers ended from their record (`after`, `cleanup`): Linux's helpers' holder
/// (`msb/helpers-holder`), macOS's helpers' session (`msb/helpers-session`, [`supervise::end_recorded`]). Not
/// confirmed gone, or can't be told to be the run's: why (`after` 75, `cleanup` 1).
fn end_recorded_helpers(f: &Files) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    return supervise::end_recorded(&f.at(supervise::RECORD));
    #[cfg(not(target_os = "macos"))]
    holder::end_recorded(&f.at(lifecycle::HELPERS_RECORD))
}

// ---------------------------------------------------------------------------------------------------------------
// after

/// How a recovery ended that left the run's commits where they were.
enum Again {
    /// It may yet succeed (msb's listing failed, the VM would not start, an item failed again): `after` exits 75 with
    /// this line, the disk and the plan kept, and pot asks again later.
    Later(String),
    /// It can't (its plan is gone): exit 1.
    Never(String),
}

/// A run whose commits did not all come back (pot killed, the VM or its holder crashed, an item failed): its VM is
/// started again from its disk when it is not running, what the user left running is stopped, and what did not come
/// back is collected (what did is kept: [`Vm::collect`]). msb listing the VMs without it is final (`gone: …`). msb's
/// listing failing, a VM it lists but can't start (`unreachable: …`) and a collect that is still not complete are
/// [`Again::Later`]: the disk, the plan and every item already collected stay.
fn recover(cfg: &Config, f: &Files) -> Result<(), Again> {
    let plan = f.plan().map_err(Again::Never)?;
    let files = collect_files(&plan);
    let prev = f.collect();
    let have = |name: &str| is_own_file(&f.look(name));
    let vm = vm_for(cfg, f, plan, false).map_err(Again::Later)?;
    let unknown = "so the VM may be there still (its disk is kept)";
    let listed = vm
        .msb(&Shape::Plain, &["ls".into(), "--format".into(), "json".into()])
        .map_err(|e| Again::Later(format!("msb ls failed, {unknown}: {e}")))?;
    let all: serde_json::Value = serde_json::from_str(&listed)
        .map_err(|e| Again::Later(format!("msb ls printed no list, {unknown}: {e}")))?;
    let Some(all) = all.as_array() else {
        return Err(Again::Later(format!("msb ls printed no list, {unknown}")));
    };
    let status = all
        .iter()
        .find(|s| s["name"] == vm.name.as_str())
        .map(|s| s["status"].as_str().map(str::to_lowercase).unwrap_or_default());
    match status.as_deref() {
        None => {
            let c = Collect::lost("gone: msb has no such VM", &files, prev.as_ref(), have);
            return write_collect(f, &c).map_err(Again::Never);
        }
        Some("running") => {}
        Some(_) => {
            // stopped or crashed: started again with its disk, in the run's namespace, as its create was: its routes
            // name the helpers' folder, made again (empty) when it went; no helper listens, so each connection is
            // reset
            let started = if vm.plan.routes.is_empty() || is_real_dir(&f.vsock()) {
                Ok(())
            } else {
                remove_tree(&f.vsock())
                    .and_then(|()| vsock_dir(&f.vsock()))
                    .map_err(|e| e.to_string())
            };
            if let Err(e) = started.and_then(|()| {
                vm.msb(
                    &Shape::Boot {
                        store: vm.plan.store_shape(),
                        vsock: vsock_of(f, &vm.plan),
                    },
                    &["start".into(), vm.name.clone()],
                )
                .map(drop)
            }) {
                let _ = vm.stop();
                let why = format!("unreachable: msb start: {e}");
                write_collect(f, &Collect::lost(&why, &files, prev.as_ref(), have)).map_err(Again::Never)?;
                return Err(Again::Later(format!(
                    "the VM could not be started again (its disk is kept): msb start: {e}"
                )));
            }
        }
    }
    let _ = vm.kill_user(2);
    let c = vm.collect(f, prev.as_ref()).map_err(Again::Later)?;
    vm.stop().map_err(Again::Later)?;
    vm.end_clients().map_err(Again::Later)?;
    if c.complete() {
        return vm.remove().map_err(Again::Later);
    }
    vm.wait_machine().map_err(Again::Later)?;
    let failed: Vec<String> = c
        .items
        .iter()
        .filter(|(_, v)| !(*v == "ok" || *v == "none" || v.starts_with("over cap")))
        .map(|(k, v)| format!("{k} {v}"))
        .collect();
    if failed.is_empty() {
        Ok(())
    } else {
        Err(Again::Later(format!(
            "the collect is still incomplete (its disk is kept): {}",
            failed.join("; ")
        )))
    }
}

fn after(cfg: &Config, rundir: &Path) -> Result<u8, Refusal> {
    let (p, l) = load(rundir)?;
    let refuse = |m: String| Refusal::new(&p.context, format!("the msb backend's after: {m}"));
    let abs = fs::canonicalize(rundir).map_err(|e| refuse(format!("{}: {e}", rundir.display())))?;
    let f = Files::new(&abs);
    if is_real_dir(&f.dir) {
        let _lock = match Lock::take(&f, Duration::from_secs(15)) {
            Ok(l) => l,
            Err(NoLock::Busy(m)) => {
                // core's AFTER_BUSY: nothing on stdout, and the run's after stays pending
                eprintln!("{}", visible(&Refusal::new(&p.context, m).to_string()));
                return Ok(AFTER_BUSY);
            }
            Err(e) => return Err(Refusal::new(&p.context, e.text())),
        };
        // a killed run's host helpers, first, from their holder's record: no helper serves a recovery (its VM's
        // connections are reset). Not confirmed gone keeps after pending, and no recovery runs: a recovered VM's
        // routes would reach it (msb network review 1, finding 3; review 2)
        let teardown = end_recorded_helpers(&f);
        if let Some(m) = lifecycle::helpers_left(&teardown) {
            eprintln!("{}", visible(&refuse(m).to_string()));
            return Ok(AFTER_BUSY);
        }
        let again = lifecycle::needs_recovery(
            f.has("created") && f.has("started"),
            is_real_dir(&f.at("home")),
            is_own_file(&f.look("collected")),
            f.collect().as_ref(),
        );
        if again {
            match recover(cfg, &f) {
                Ok(()) => {}
                // not final: the same exit as busy, its line saying why; pot asks again later
                Err(Again::Later(m)) => {
                    eprintln!("{}", visible(&refuse(m).to_string()));
                    return Ok(AFTER_BUSY);
                }
                Err(Again::Never(m)) => return Err(refuse(m)),
            }
        }
        if f.collect().is_none() {
            write_collect(
                &f,
                &Collect {
                    vm: "not started".into(),
                    ..Collect::default()
                },
            )
            .map_err(refuse)?;
        }
    }
    let msblook = cfg.msblook.clone().ok_or_else(|| {
        refuse(format!(
            "the backend's --config names no {}",
            probe::clone_tools_text()
        ))
    })?;
    let looked = look(cfg, &msblook, None, &abs).map_err(refuse)?;
    // what pot's proxy refused, from its log: a regular file only, never through a link, at most PROXY_LOG_READ bytes;
    // none, nothing refused
    let log = abs.join("proxy.log");
    let log = match pot_backend::helpers::read_proxy_log(&log, pot_backend::helpers::PROXY_LOG_READ) {
        Ok(s) => s,
        Err(_) if log.symlink_metadata().is_err() => String::new(),
        Err(e) => return Err(refuse(e.to_string())),
    };
    let ev = lifecycle::after_event(&l, looked, &log).map_err(refuse)?;
    let _ = std::io::Write::write_all(&mut std::io::stdout(), format!("{ev}\n").as_bytes());
    Ok(0)
}

// ---------------------------------------------------------------------------------------------------------------
// cleanup

/// Idempotent, never through a link: the run's host helpers stopped and their sockets removed first; the VM stopped,
/// removed once its commits are out (or nothing ever ran, or DISCARD), its disk with it, and the helpers' folder; the
/// bundles once staged (or DISCARD); prepare's files. `proxy.log`, `bindings.log` and `denials` stay. Each removal it
/// can't or may not make is named. Exit 0 only when no helper of the run's and no machine of the VM runs and none of
/// its state is left (stopped and removed, or never there): pot may then delete `msb/` (review round 3, finding 1). 75 when `run` still holds the run; 1 with a
/// line for everything else, the VM, its holder and record, the disk and the plan left as they are.
#[allow(clippy::too_many_lines)] // what cleanup removes, in order, each kept one named
fn cleanup(cfg: Result<&Config, &String>, rundir: &Path, discard: bool) -> Result<u8, Refusal> {
    let ctx = context_of(rundir);
    let refuse = |m: String| Refusal::new(&ctx, m);
    let abs = fs::canonicalize(rundir)
        .map_err(|e| refuse(format!("the run directory {}: {e}", rundir.display())))?;
    let f = Files::new(&abs);
    if f.dir.symlink_metadata().is_err() {
        return Ok(0);
    }
    if !is_real_dir(&f.dir) {
        return Err(refuse(format!("kept {}: not a folder", f.dir.display())));
    }
    let _lock = match Lock::take(&f, Duration::from_secs(15)) {
        Ok(l) => l,
        // `run` still holds the run: its VM may be running; nothing is touched, and pot asks again later
        Err(NoLock::Busy(m)) => {
            eprintln!("{}", visible(&refuse(m).to_string()));
            return Ok(AFTER_BUSY);
        }
        Err(e) => return Err(refuse(e.text())),
    };
    let mut kept: Vec<String> = vec![];
    // the host helpers first (a killed run's), from their holder's record, whatever the config: once the holder, and
    // with it every process in its namespace, is confirmed gone (the record removed), their sockets and the nix
    // relay's script, never through a link; else the folder and the record are kept, and said (msb network review 1,
    // finding 3; review 2)
    let vs = f.vsock();
    let teardown = end_recorded_helpers(&f);
    let helpers_gone = teardown.is_ok();
    kept.extend(lifecycle::helpers_kept(&teardown, &vs));
    if helpers_gone && is_real_dir(&vs) {
        for n in lifecycle::HELPER_FILES {
            let file = vs.join(n);
            if file.symlink_metadata().is_ok_and(|m| !m.is_dir()) {
                if let Err(e) = fs::remove_file(&file) {
                    kept.push(format!("{}: {e}", file.display()));
                }
            }
        }
    }
    let collected = is_own_file(&f.look("collected"));
    let started = f.has("started");
    let home = f.at("home");
    let mut home_free = home.symlink_metadata().is_err();
    if is_real_dir(&home) {
        let plan = f.plan().unwrap_or_else(|_| empty_plan());
        match cfg.map_err(Clone::clone).and_then(|c| vm_for(c, &f, plan, false)) {
            Ok(vm) => {
                // a VM msb could not stop stays running, in its holder (round 2, finding 3)
                let ok = vm.stop().map_err(|e| kept.push(e)).is_ok()
                    && vm.end_clients().map_err(|e| kept.push(e)).is_ok();
                if discard || lifecycle::may_remove_vm(collected, started) {
                    home_free = ok && vm.remove().map_err(|e| kept.push(e)).is_ok();
                } else {
                    if ok {
                        let _ = vm.wait_machine().map_err(|e| kept.push(e));
                    }
                    kept.push(format!(
                        "kept {}: the VM's disk holds commits pot could not collect (pot review {} --discard removes it)",
                        home.display(),
                        vm.plan.run
                    ));
                }
            }
            Err(e) => kept.push(format!("kept {}: {e}", home.display())),
        }
        if home_free {
            if let Err(e) = remove_tree(&home) {
                kept.push(format!("{}: {e}", home.display()));
                home_free = false;
            }
        }
    } else if !home_free {
        // a link or a file where the VM's home was: removed, never followed
        if let Err(e) = remove_tree(&home) {
            kept.push(format!("{}: {e}", home.display()));
        }
        home_free = true;
    }
    // the holder goes with the VM (a vm_for's ended with its Vm; this is one a killed run left, or one whose VM could
    // not be named) only once its namespace provably holds nothing but the holder: whatever else runs there, named or
    // not, or a namespace that can't be read, keeps it and its record, for `after` (round 4, finding 1)
    // macOS: no holder; the VM is gone for certain once no machine of it runs (found by its command line, lead
    // decision 6)
    #[cfg(target_os = "macos")]
    let (holder_ended, holder_free) = (true, machine_free(cfg, &f, &mut kept));
    #[cfg(not(target_os = "macos"))]
    let mut holder_ended = false;
    #[cfg(not(target_os = "macos"))]
    let holder_free = match f.holder_record() {
        // none, or an empty record (removed: msb/holder is in the removals once the holder ended)
        Ok(None) => {
            holder_ended = true;
            true
        }
        Err(e) => {
            kept.push(format!("kept the run's holder: {e}"));
            false
        }
        Ok(Some(h)) => match holder::occupants(&h) {
            // its record goes only once it has exited (round 5, finding 2)
            Ok(o) if o.is_empty() => match holder::kill(&h) {
                Ok(()) => {
                    holder_ended = true;
                    true
                }
                Err(e) => {
                    kept.push(format!("kept the run's holder (pid {}): {e}", h.pid1));
                    false
                }
            },
            Ok(o) => {
                kept.push(format!(
                    "kept the run's holder (pid {}): its VM still runs, which cleanup could not establish stopped (pid {} in its namespace)",
                    h.pid1,
                    o.iter().map(ToString::to_string).collect::<Vec<_>>().join(" ")
                ));
                false
            }
            Err(e) => {
                kept.push(format!(
                    "kept the run's holder (pid {}): what runs in it can't be told: {e}",
                    h.pid1
                ));
                false
            }
        },
    };
    // the VM is gone for certain: removed (or never there), and nothing left in its holder
    let vm_gone = home_free && holder_free;
    // the bundles: the run's commits until core's msblook staged them; --discard removes them only once the VM is gone
    let look = f.dir.join("look");
    if is_real_dir(&look) {
        let staged = is_own_file(&f.look("staged"));
        let bundles: Vec<PathBuf> = fs::read_dir(&look)
            .into_iter()
            .flatten()
            .flatten()
            .map(|e| e.path())
            .filter(|p| p.extension().is_some_and(|x| x == "bundle"))
            .collect();
        for b in bundles {
            if (discard && vm_gone) || lifecycle::may_remove_bundles(staged) {
                if let Err(e) = remove_tree(&b) {
                    kept.push(format!("{}: {e}", b.display()));
                }
            } else {
                // msblook stages at `after` only; pot review --fetch reads the staging, never a bundle
                kept.push(format!(
                    "kept {}: the run's commits, which after could not stage (pot review {} --discard removes them)",
                    b.display(),
                    lifecycle::run_of(&f.name().unwrap_or_default()).unwrap_or("RUN")
                ));
            }
        }
    }
    // `started` and the plan go with the VM only: kept beside a kept disk, `started` keeps a second cleanup from
    // removing that disk as a VM whose command never ran, and `after` recovers from the plan (msblook reads its
    // bundleMax); the helpers' folder with them, once no helper is left in it
    // macOS: the short links, named by the VM's name, read before it goes
    #[cfg(target_os = "macos")]
    let short = cfg
        .ok()
        .and_then(|c| c.short_dir().ok())
        .and_then(|d| fs::canonicalize(d).ok())
        .zip(f.name())
        .and_then(|(d, n)| darwin::Short::new(&d, &n));
    for n in lifecycle::cleanup_removals(holder_ended, vm_gone, helpers_gone) {
        if let Err(e) = remove_tree(&f.at(n)) {
            kept.push(format!("{}: {e}", f.at(n).display()));
        }
    }
    // macOS: the profile with the VM; each short link once what it names is gone
    #[cfg(target_os = "macos")]
    {
        if vm_gone {
            if let Err(e) = remove_tree(&f.at("msb.sb")) {
                kept.push(format!("{}: {e}", f.at("msb.sb").display()));
            }
        }
        if let Some(s) = short {
            for (link, target) in [(&s.home, f.at("home")), (&s.vsock, f.at("vsock"))] {
                if target.symlink_metadata().is_err() {
                    if let Err(e) = darwin::unlink(link, &target) {
                        kept.push(e);
                    }
                }
            }
        }
    }
    if kept.is_empty() {
        Ok(0)
    } else {
        Err(refuse(kept.join("; ")))
    }
}

/// macOS: whether no machine of the run's VM runs (cleanup's exit 0 needs it): none can when the VM was never made
/// (no `created`), else the caller's processes are searched for the pinned msb's `machine --name NAME` (lead decision
/// 6); one running, or a search that can't be made, is kept, and said.
#[cfg(target_os = "macos")]
fn machine_free(cfg: Result<&Config, &String>, f: &Files, kept: &mut Vec<String>) -> bool {
    if !f.has("created") {
        return true;
    }
    let Some(name) = f.name() else {
        kept.push(
            "kept the run's VM: msb/name is missing or not a name pot-msb made, so whether its machine runs \
                   can't be told"
                .into(),
        );
        return false;
    };
    let found = cfg
        .map_err(Clone::clone)
        .and_then(|c| c.msb().map(PathBuf::from))
        .and_then(|msb| machine::find(&msb, &name));
    match found {
        Ok(m) if m.is_empty() => true,
        Ok(m) => {
            kept.push(format!(
                "kept the run's VM {name}: its machine still runs, which cleanup could not establish stopped (pid {})",
                jail::pids(&m)
            ));
            false
        }
        Err(e) => {
            kept.push(format!(
                "kept the run's VM {name}: whether its machine runs can't be told: {e}"
            ));
            false
        }
    }
}

/// A plan with nothing in it: cleanup still stops and removes a VM whose plan.json is gone.
fn empty_plan() -> Plan {
    Plan {
        context: String::new(),
        run: "ID".into(),
        workspace: String::new(),
        clone: String::new(),
        base: String::new(),
        scions: vec![],
        uid: 0,
        gid: 0,
        user: String::new(),
        group: String::new(),
        home: String::new(),
        shell: String::new(),
        cwd: String::new(),
        argv: vec![],
        set: vec![],
        pass: vec![],
        defaults: std::collections::BTreeMap::new(),
        hidden: String::new(),
        pot_bin: None,
        store: vec![],
        tools_path: String::new(),
        pins: vec![],
        limits: plan::PlanLimits {
            cpus: 1,
            memory: 0,
            disk: 0,
            bundle_max: 0,
            max_duration: 0,
        },
        whole_store: false,
        routes: vec![],
        helpers: plan::Helpers::default(),
        relay_args: vec![],
        keep_urls: false,
        guest_store: None,
    }
}

/// `pot-msb supervise MSB_DIR`: macOS's helpers' supervisor ([`supervise::main`]).
#[cfg(target_os = "macos")]
fn supervise(msb_dir: &Path) -> ExitCode {
    supervise::main(msb_dir)
}

/// `pot-msb supervise` off macOS: refused (Linux's helpers run in a holder: `msb/helpers-holder`).
#[cfg(not(target_os = "macos"))]
fn supervise(_msb_dir: &Path) -> ExitCode {
    eprintln!("pot-msb supervise is macOS's helpers' supervisor; on Linux the helpers run in a holder");
    ExitCode::from(2)
}

fn main() -> ExitCode {
    let cli = match Cli::try_parse() {
        Ok(c) => c,
        Err(e) => {
            let _ = e.print();
            return if e.use_stderr() {
                ExitCode::from(2)
            } else {
                ExitCode::SUCCESS
            };
        }
    };
    // msb's files and the run's are the caller's alone (msb follows the caller's umask: GHSA-p3pm)
    rustix::process::umask(rustix::fs::Mode::from_raw_mode(0o077));
    if let Verb::Supervise { msb_dir } = &cli.verb {
        return supervise(msb_dir);
    }
    let cfg = config::read(cli.config.as_deref());
    let mut exit = 0;
    let result = match &cli.verb {
        Verb::Probe { .. } => {
            let doc = match cfg.and_then(|c| probe::probe(&c)) {
                Ok(g) => serde_json::json!({ "guarantees": g }),
                Err(err) => serde_json::json!({ "guarantees": [], "error": err }),
            };
            let _ = std::io::Write::write_all(&mut std::io::stdout(), format!("{doc}\n").as_bytes());
            Ok(())
        }
        Verb::Prepare { rundir, print } => match cfg {
            Ok(c) => prepare(&c, rundir, *print),
            Err(m) => Err(Refusal::new(&context_of(rundir), m)),
        },
        Verb::Run { rundir } => match &cfg {
            Ok(c) => run(c, rundir).map(|code| exit = code),
            Err(m) => Err(Refusal::new(&context_of(rundir), m.clone())),
        },
        Verb::After { rundir } => match &cfg {
            Ok(c) => after(c, rundir).map(|code| exit = code),
            Err(m) => Err(Refusal::new(&context_of(rundir), m.clone())),
        },
        Verb::Cleanup { rundir, discard } => cleanup(cfg.as_ref(), rundir, *discard).map(|code| exit = code),
        Verb::Supervise { msb_dir } => return supervise(msb_dir),
    };
    match result {
        Ok(()) => ExitCode::from(exit),
        Err(r) => {
            eprintln!("{}", visible(&r.to_string()));
            ExitCode::from(1)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quote_round_trips_through_a_shell() {
        assert_eq!(quote("/nix/store/x-y:z,ro"), "/nix/store/x-y:z,ro");
        assert_eq!(quote("it's"), "'it'\\''s'");
        assert_eq!(quote(""), "''");
    }

    /// policy-1's schema names this backend in `backend.name` (a new value within version 1).
    #[test]
    fn the_schema_names_this_backend() {
        let schema: serde_json::Value =
            serde_json::from_str(include_str!("../../../contracts/policy-1.schema.json")).unwrap();
        let names = &schema["properties"]["backend"]["properties"]["name"]["enum"];
        assert!(names.as_array().unwrap().iter().any(|n| n == BACKEND), "{names}");
    }

    /// The VM's limits as msb reads them: its deadline the command's and the backstop.
    #[test]
    fn create_args_carry_the_limits_and_no_network() {
        let mut p = empty_plan();
        p.run = "7446".into();
        p.limits = plan::PlanLimits {
            cpus: 2,
            memory: 4 << 30,
            disk: 16 << 30,
            bundle_max: 1,
            max_duration: 3600,
        };
        assert_eq!(
            words(&create_args(
                &p,
                "pot-7446-00000000",
                "localhost/pot-msb:1",
                vsock::INNER
            )),
            "create -q --pull never --no-net --name pot-7446-00000000 --label pot-run=7446 -c 2 -m 4096M \
             --root-disk 16384M --max-duration 5400s -v /pot-store:/nix/store:ro localhost/pot-msb:1"
        );
    }

    fn on_path(name: &str) -> Option<String> {
        let path = std::env::var_os("PATH")?;
        std::env::split_paths(&path)
            .map(|d| d.join(name))
            .find(|p| p.is_file())
            .map(|p| p.display().to_string())
    }

    /// A GNU tar on PATH, as production's Nix-pinned one is: `tar` when it says "GNU tar", else `gtar`. macOS's
    /// `/usr/bin/tar` is bsdtar, which rejects the seed's `--anchored`.
    fn gnu_tar() -> Option<String> {
        ["tar", "gtar"].into_iter().filter_map(on_path).find(|t| {
            Command::new(t)
                .arg("--version")
                .output()
                .is_ok_and(|o| String::from_utf8_lossy(&o.stdout).contains("GNU tar"))
        })
    }

    /// msb network review 3, finding 7: the pane's clear is bounded: a workmux that stalls is killed at the deadline,
    /// with what it started in its group, so the teardown and the collect go on.
    #[test]
    fn a_stalled_pane_clear_is_killed() {
        let (Some(sh), Some(_)) = (on_path("sh"), on_path("sleep")) else {
            eprintln!("skipped: no sh or sleep on PATH");
            return;
        };
        let d = std::env::temp_dir().join(format!("pot-msb-pane-test-{}", std::process::id()));
        let _ = remove_tree(&d);
        fs::create_dir(&d).unwrap();
        let pidf = d.join("pid");
        let stall = format!(
            "sleep 30 & echo $! > {}; wait",
            quote(&pidf.display().to_string())
        );
        let c = [sh.clone(), "-c".into(), stall, "%7".into()];
        let t = Instant::now();
        clear_pane(&c, Duration::from_millis(500));
        assert!(t.elapsed() < Duration::from_secs(5), "{:?}", t.elapsed());
        let pid = fs::read_to_string(&pidf).unwrap().trim().to_string();
        let gone = || {
            fs::read_to_string(format!("/proc/{pid}/stat")).map_or(true, |st| {
                st.rsplit(')')
                    .next()
                    .is_some_and(|r| r.trim_start().starts_with('Z'))
            })
        };
        let t = Instant::now();
        while !gone() {
            assert!(
                t.elapsed() < Duration::from_secs(5),
                "the stalled workmux's child {pid} outlived it"
            );
            std::thread::sleep(Duration::from_millis(20));
        }
        // one that ends is waited for; the pane reaches it
        let c = [
            sh,
            "-c".into(),
            format!("echo \"$TMUX_PANE\" > {}", quote(&pidf.display().to_string())),
            "%7".into(),
        ];
        clear_pane(&c, Duration::from_secs(5));
        assert_eq!(fs::read_to_string(&pidf).unwrap(), "%7\n");
        remove_tree(&d).unwrap();
    }

    /// msb network review 4, finding 6: a workmux that outlives its SIGKILL (uninterruptible I/O; here a kill that
    /// does nothing stands in) is never waited for: the clear returns at its deadline, and the workmux is reaped once
    /// it has exited, off that path.
    #[test]
    fn a_pane_clear_that_outlives_its_kill_is_not_waited_for() {
        let (Some(sh), Some(_)) = (on_path("sh"), on_path("sleep")) else {
            eprintln!("skipped: no sh or sleep on PATH");
            return;
        };
        let d = std::env::temp_dir().join(format!("pot-msb-pane-reap-test-{}", std::process::id()));
        let _ = remove_tree(&d);
        fs::create_dir(&d).unwrap();
        let pidf = d.join("pid");
        let stall = format!("echo $$ > {}; exec sleep 30", quote(&pidf.display().to_string()));
        let c = [sh, "-c".into(), stall, "%7".into()];
        let t = Instant::now();
        clear_pane_with(&c, Duration::from_millis(300), |_| {});
        let took = t.elapsed();
        let pid = fs::read_to_string(&pidf).unwrap().trim().to_string();
        // this test's own child: ended here, then reaped by the clear's thread
        let _ = Command::new("kill").args(["-KILL", &pid]).status();
        assert!(
            took < Duration::from_secs(5),
            "the clear waited for workmux: {took:?}"
        );
        let t = Instant::now();
        while Path::new(&format!("/proc/{pid}")).exists() {
            assert!(
                t.elapsed() < Duration::from_secs(5),
                "workmux {pid} was never reaped"
            );
            std::thread::sleep(Duration::from_millis(20));
        }
        remove_tree(&d).unwrap();
    }

    /// The seed's stream carries the clone and its git configs with no URL (round 2, finding 6): a remote's with a
    /// signed query, a mirror's, a submodule's (which stays active); everything else as it was, the files' modes too.
    #[test]
    fn the_seed_carries_no_url() {
        let (Some(git), Some(tar), Some(bash)) = (on_path("git"), gnu_tar(), on_path("bash")) else {
            eprintln!("skipped: no git, GNU tar (tar or gtar) or bash on PATH");
            return;
        };
        let d = std::env::temp_dir().join(format!("pot-msb-seed-test-{}", std::process::id()));
        let _ = remove_tree(&d);
        let clone = d.join("clone");
        fs::create_dir_all(clone.join(".git/modules/a/b")).unwrap();
        fs::write(
            clone.join(".git/config"),
            "[core]\n\tbare = false\n[remote \"origin\"]\n\turl = https://example.invalid/r.git?X-Amz-Signature=sekrit\n\
             \tfetch = +refs/heads/*:refs/remotes/origin/*\n[submodule \"a/b\"]\n\turl = https://sekrit@example.invalid/s.git\n\
             [url \"https://sekrit@example.invalid/\"]\n\tinsteadOf = gh:\n[branch \"main\"]\n\tremote = origin\n",
        )
        .unwrap();
        fs::write(
            clone.join(".git/modules/a/b/config"),
            "[core]\n\tworktree = ../../../../a/b\n[remote \"origin\"]\n\turl = https://x.invalid/s?sig=sekrit\n\tpushurl = ssh://sekrit@x.invalid/s\n",
        )
        .unwrap();
        fs::write(clone.join("README"), "kept\n").unwrap();
        let mut p = empty_plan();
        p.clone = clone.display().to_string();
        p.scions = vec![plan::Scion {
            name: "a/b".into(),
            path: "a/b".into(),
            commit: "b".repeat(40),
            key: plan::scion_key("a/b"),
        }];
        let configs = d.join("configs");
        fs::create_dir(&configs).unwrap();
        let rels = seed_configs(&git, &p, &configs).unwrap();
        assert_eq!(rels, ["./.git/config", "./.git/modules/a/b/config"]);
        let argv = seed_tar_argv(&bash, &tar, &p.clone, &configs, &seed_rels(&p), &rels);
        assert!(!argv.join(" ").contains("sekrit"));
        let out = d.join("out");
        fs::create_dir(&out).unwrap();
        let mut host = Command::new(&argv[0])
            .args(&argv[1..])
            .stdout(std::process::Stdio::piped())
            .spawn()
            .unwrap();
        let pipe = host.stdout.take().unwrap();
        let x = Command::new(&tar)
            .arg("-C")
            .arg(&out)
            .args(["--ignore-zeros", "-xf", "-"])
            .stdin(pipe)
            .status()
            .unwrap();
        assert!(host.wait().unwrap().success() && x.success());
        let top = fs::read_to_string(out.join(".git/config")).unwrap();
        let sub = fs::read_to_string(out.join(".git/modules/a/b/config")).unwrap();
        for t in [&top, &sub] {
            assert!(!t.contains("sekrit") && !t.contains("invalid"), "{t}");
        }
        assert!(
            top.contains("fetch = +refs/heads/*") && top.contains("remote = origin"),
            "{top}"
        );
        assert!(top.contains("[submodule \"a/b\"]\n\tactive = true"), "{top}");
        assert!(sub.contains("worktree = ../../../../a/b"), "{sub}");
        assert_eq!(fs::read_to_string(out.join("README")).unwrap(), "kept\n");
        remove_tree(&d).unwrap();
    }

    /// Lead decision 1: with git.fetch the seed keeps the clone's `remote.*.url` and `submodule.*.url` (pot's clone
    /// holds them credential-free) and still drops `pushurl` and `url.*.insteadOf`.
    #[test]
    fn the_seed_keeps_the_fetch_urls_with_git_fetch() {
        let Some(git) = on_path("git") else {
            eprintln!("skipped: no git on PATH");
            return;
        };
        let d = std::env::temp_dir().join(format!("pot-msb-seed-urls-{}", std::process::id()));
        let _ = remove_tree(&d);
        let clone = d.join("clone");
        fs::create_dir_all(clone.join(".git")).unwrap();
        fs::write(
            clone.join(".git/config"),
            "[remote \"origin\"]\n\turl = https://example.invalid/r.git\n\tpushurl = ssh://git@push.invalid/r\n\
             [submodule \"a\"]\n\turl = https://example.invalid/a.git\n[url \"https://mirror.invalid/\"]\n\tinsteadOf = gh:\n",
        )
        .unwrap();
        let mut p = empty_plan();
        p.clone = clone.display().to_string();
        p.keep_urls = true;
        let configs = d.join("configs");
        fs::create_dir(&configs).unwrap();
        assert_eq!(seed_configs(&git, &p, &configs).unwrap(), ["./.git/config"]);
        let top = fs::read_to_string(configs.join(".git/config")).unwrap();
        assert!(top.contains("url = https://example.invalid/r.git"), "{top}");
        assert!(top.contains("url = https://example.invalid/a.git"), "{top}");
        assert!(
            !top.contains("push.invalid") && !top.contains("mirror.invalid"),
            "{top}"
        );
        remove_tree(&d).unwrap();
    }

    /// With git.fetch, a kept URL that still carries a credential (a clone pot made before it stripped
    /// `submodule.*.url`, msb network review 1, finding 5) is dropped like the others, its submodule kept active; the
    /// clean ones (pot's clone holds them so) stay.
    #[test]
    fn the_seed_drops_a_kept_url_with_a_credential() {
        let Some(git) = on_path("git") else {
            eprintln!("skipped: no git on PATH");
            return;
        };
        let d = std::env::temp_dir().join(format!("pot-msb-seed-cred-{}", std::process::id()));
        let _ = remove_tree(&d);
        let clone = d.join("clone");
        fs::create_dir_all(clone.join(".git")).unwrap();
        fs::write(
            clone.join(".git/config"),
            "[remote \"origin\"]\n\turl = https://example.invalid/r.git\n\
             [submodule \"a\"]\n\turl = https://user:sekrit@example.invalid/a.git\n\
             [submodule \"b\"]\n\turl = https://example.invalid/b.git?sig=sekrit\n\
             [submodule \"c\"]\n\turl = ssh://git@example.invalid/c.git\n\
             [submodule \"e\"]\n\turl = ../e.git\n",
        )
        .unwrap();
        let mut p = empty_plan();
        p.clone = clone.display().to_string();
        p.keep_urls = true;
        let configs = d.join("configs");
        fs::create_dir(&configs).unwrap();
        assert_eq!(seed_configs(&git, &p, &configs).unwrap(), ["./.git/config"]);
        let top = fs::read_to_string(configs.join(".git/config")).unwrap();
        assert!(!top.contains("sekrit"), "{top}");
        assert!(top.contains("url = https://example.invalid/r.git"), "{top}");
        assert!(top.contains("url = ssh://git@example.invalid/c.git"), "{top}");
        assert!(top.contains("url = ../e.git"), "{top}");
        assert!(top.contains("[submodule \"a\"]\n\tactive = true"), "{top}");
        assert!(top.contains("[submodule \"b\"]\n\tactive = true"), "{top}");
        remove_tree(&d).unwrap();
    }

    /// The URL forms clones.py's `without_credentials` changes: userinfo (an ssh user alone is kept), a query, a
    /// fragment; scp-like and relative URLs are left.
    #[test]
    fn a_url_with_a_credential_is_known() {
        for u in [
            "https://u:p@h/x",
            "https://tok@h/x",
            "https://h/x?sig=1",
            "https://h/x#f",
            "ssh://u:p@h/x",
            "ssh://u?x@h/x",
        ] {
            assert!(url_carries_credential(u), "{u}");
        }
        for u in [
            "https://h/x",
            "ssh://git@h/x",
            "git@h:x.git",
            "../x.git",
            "/srv/x.git",
            "file:///srv/x.git",
        ] {
            assert!(!url_carries_credential(u), "{u}");
        }
    }

    /// An expected config that can't be read stops the seed, and the first archive leaves out every expected config
    /// whatever was read, so an original never follows (review round 3, finding 6); one that is not there is not
    /// carried.
    #[test]
    fn an_unreadable_config_stops_the_seed() {
        use std::os::unix::fs::PermissionsExt as _;
        let Some(git) = on_path("git") else {
            eprintln!("skipped: no git on PATH");
            return;
        };
        let d = std::env::temp_dir().join(format!("pot-msb-seed-unreadable-{}", std::process::id()));
        let _ = remove_tree(&d);
        let clone = d.join("clone");
        fs::create_dir_all(clone.join(".git/modules/a")).unwrap();
        fs::write(clone.join(".git/config"), "[core]\n\tbare = false\n").unwrap();
        let sub = clone.join(".git/modules/a/config");
        fs::write(
            &sub,
            "[remote \"origin\"]\n\turl = https://x.invalid/?sig=sekrit\n",
        )
        .unwrap();
        fs::set_permissions(&sub, fs::Permissions::from_mode(0o000)).unwrap();
        let mut p = empty_plan();
        p.clone = clone.display().to_string();
        let scion = |name: &str| plan::Scion {
            name: name.into(),
            path: name.into(),
            commit: "b".repeat(40),
            key: plan::scion_key(name),
        };
        p.scions = vec![scion("a"), scion("missing")];
        let configs = d.join("configs");
        fs::create_dir(&configs).unwrap();
        let readable = fs::read(&sub).is_ok(); // root reads it anyway
        let got = seed_configs(&git, &p, &configs);
        if !readable {
            let e = got.unwrap_err();
            assert!(
                e.contains("the seed's git config can't be read") && e.contains("modules/a/config"),
                "{e}"
            );
        }
        // the exclusions are every expected config, the copies only what was made
        let argv = seed_tar_argv(
            "/b/bash",
            "/t/tar",
            &p.clone,
            &configs,
            &seed_rels(&p),
            &["./.git/config".into()],
        );
        let j = argv.join(" ");
        for x in [
            "--exclude=./.git/config",
            "--exclude=./.git/modules/a/config",
            "--exclude=./.git/modules/missing/config",
        ] {
            assert!(j.contains(x), "{j}");
        }
        assert!(j.ends_with(" 3 --exclude=./.git/config --exclude=./.git/modules/a/config --exclude=./.git/modules/missing/config ./.git/config"), "{j}");
        fs::set_permissions(&sub, fs::Permissions::from_mode(0o600)).unwrap();
        remove_tree(&d).unwrap();
    }

    /// The run folder as the policy names it: through a link (a stateDir under macOS's `/tmp`), the plan compares the
    /// clone with that path, not the resolved one, which pot never wrote.
    #[test]
    fn the_run_folder_as_the_policy_names_it() {
        let d = std::env::temp_dir().join(format!("pot-msb-named-{}", std::process::id()));
        let _ = remove_tree(&d);
        fs::create_dir_all(d.join("real/run")).unwrap();
        std::os::unix::fs::symlink(d.join("real"), d.join("ln")).unwrap();
        let abs = fs::canonicalize(d.join("real/run")).unwrap();
        let with_clone = |c: &str| {
            let mut v: serde_json::Value = serde_json::from_str(include_str!(
                "../../../contracts/fixtures/policy-1/dispatch-clone.json"
            ))
            .unwrap();
            v["backend"]["name"] = "msb".into();
            v["workspace"][0]["clone"] = c.into();
            policy::parse(&v.to_string()).unwrap()
        };
        let linked = d.join("ln/run");
        let p = with_clone(&format!("{}/clone", linked.display()));
        assert_eq!(named_rundir(&p, &abs), linked.display().to_string());
        // another run's folder, or none: the real path
        let p = with_clone("/elsewhere/run/clone");
        assert_eq!(named_rundir(&p, &abs), abs.display().to_string());
        remove_tree(&d).unwrap();
    }

    #[test]
    fn tree_size_never_follows_a_link() {
        let d = std::env::temp_dir().join(format!("pot-msb-size-{}", std::process::id()));
        let _ = remove_tree(&d);
        fs::create_dir_all(d.join("a")).unwrap();
        fs::write(d.join("a/f"), vec![1u8; 10_000]).unwrap();
        std::os::unix::fs::symlink("/usr", d.join("ln")).unwrap();
        let n = tree_size(&d);
        assert!((10_000..100_000).contains(&n), "{n}");
        remove_tree(&d).unwrap();
    }
}
