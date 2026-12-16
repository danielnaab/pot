//! pot's host helpers for a run, as bwrap's `run` and `start_bindings` start them: the network proxy (`proxy.py`),
//! the broker (`broker.py`: status.relay, git.fetch) and the nix relay (socat running `nix-relay` per connection).
//! Shared by the container backend (helpers in the run folder) and pot-msb (helpers in `RUNDIR/msb/vsock`).
//!
//! Each helper starts in a working folder, `cwd`, where its sockets are relative names (a run folder's path may be
//! longer than `sun_path`'s 108 bytes); its log is a path of its own. The run's denials file is always
//! `RUNDIR/denials`, which is how a helper is known as this run's ([`helper_program`], [`stop_helpers`]: the
//! container's). pot-msb starts each in a PID namespace of the run's own instead (each argv behind a bubblewrap that
//! joins it), and ends them all with it.
//!
//! Public API (frozen for pot-msb's network slice):
//!
//! ```text
//! pub const PROXY_KEEP: &[&str];
//! pub const BROKER_KEEP: &[&str];
//! pub const RELAY_KEEP: &[&str];
//! pub const NIX_SCRIPT: &str;                       // "nix-relay"
//! pub const CHILDREN_SOCK: &str;                    // "children.sock"
//!
//! pub fn proxy_argv(python: &str, proxy: &str, context: &str, l: &Launch, denials: &str, allow: &[String]) -> Vec<String>;
//! pub fn broker_argv(python: &str, broker: &str, p: &Policy, l: &Launch, denials: &str, limits: BrokerLimits) -> Vec<String>;
//! #[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
//! pub struct BrokerLimits { pub max_fetches: Option<u32>, pub max_status: Option<u32> }
//! pub fn nix_relay_argv(socat: &str, max_children: Option<u32>) -> Vec<String>;
//! pub fn nix_script(nix: &str) -> String;
//!
//! pub const PROXY_LOG_READ: u64;
//! pub const PROXY_LIST_MAX: usize;
//! pub fn read_proxy_log(path: &Path, max: u64) -> std::io::Result<String>;
//! pub fn proxy_refusals(log: &str) -> (Vec<serde_json::Value>, Vec<serde_json::Value>);
//! pub fn names_proxy(cmdline: &[u8], rundir: &str) -> bool;
//! pub fn helper_program(cmdline: &[u8], rundir: &str) -> Option<Helper>;
//! #[derive(Debug, Clone, Copy, PartialEq, Eq)]
//! pub enum Helper { Python, Socat, Nix }
//! pub fn expand_home(f: &str, getenv: &dyn Fn(&str) -> Option<OsString>) -> PathBuf;
//! pub fn expand_key_files(argv: &[String], getenv: &dyn Fn(&str) -> Option<OsString>) -> Vec<String>;
//!
//! pub fn make_room(path: &Path) -> Result<(), String>;
//! pub fn fresh_log(path: &Path) -> Result<fs::File, String>;
//! pub fn stop_process(child: &mut Child);
//! pub fn start_proxy(cwd: &Path, log_path: &Path, argv: &[String]) -> Result<Child, String>;
//! pub fn binding_socks(broker: Option<&[String]>, nix_relay: bool) -> Vec<&'static str>;
//! pub fn start_bindings(cwd: &Path, log_path: &Path, broker: Option<&[String]>,
//!                       nix: Option<(&[String], &str)>, procs: &mut Vec<Child>, files: &mut Vec<PathBuf>)
//!                       -> Result<(), String>;
//! #[derive(Debug, Default)]
//! pub struct HelperExes { pub python: Option<PathBuf>, pub socat: Option<PathBuf>, pub nix: Option<PathBuf> }
//! impl HelperExes {
//!     pub fn new(python: Option<&str>, socat: Option<&str>, rundir: &Path) -> Self;
//!     pub fn of(&self, h: Helper) -> Option<&PathBuf>;
//! }
//! pub fn stop_helpers(cwd: &Path, rundir: &Path, exes: &HelperExes) -> Vec<String>;
//! ```

use std::ffi::OsString;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Child;

use crate::files::{read_own, read_own_head, write_new};
use crate::launch::Launch;
use crate::policy::{Binding, Policy};

/// The caller's variables pot's proxy keeps (when set): what it needs to show a denial on the caller's tmux pane. The
/// rest of the caller's environment (its secrets among them) never reaches the proxy.
pub const PROXY_KEEP: &[&str] = &[
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "TMUX",
    "TMUX_TMPDIR",
    "XDG_RUNTIME_DIR",
];

/// The caller's variables pot's broker keeps (when set): the proxy's, and the ssh agent's socket (git.fetch's
/// `key.agent`). Host workmux gets the pane from the broker (`TMUX_PANE`), never from the run.
pub const BROKER_KEEP: &[&str] = &[
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "TMUX",
    "TMUX_TMPDIR",
    "XDG_RUNTIME_DIR",
    "SSH_AUTH_SOCK",
    // A4: GSSAPI ssh's credential cache, for `key.agent`'s fetches (msb network review 3, finding 1: broker.py drops
    // it from a key file's ssh, whose config turns GSSAPI off)
    "KRB5CCNAME",
];

/// The caller's variables the nix relay keeps (when set): what host nix reads to reach the caller's store and its
/// configuration. The run is an untrusted client whatever they say (`--force-untrusted`).
pub const RELAY_KEEP: &[&str] = &[
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "TMPDIR",
    "XDG_RUNTIME_DIR",
    "XDG_CONFIG_HOME",
    "XDG_CONFIG_DIRS",
    "XDG_CACHE_HOME",
    "NIX_REMOTE",
    "NIX_CONF_DIR",
    "NIX_USER_CONF_FILES",
    "NIX_CONFIG",
    // A4: where host nix finds the caller's daemon and store
    "NIX_DAEMON_SOCKET_PATH",
    "NIX_STATE_DIR",
    "NIX_STORE_DIR",
];

/// The nix relay's script in the helpers' folder (bwrap's `nix-relay`), which run writes and socat runs for each
/// connection.
pub const NIX_SCRIPT: &str = "nix-relay";

/// The run's children broker's socket (v2.20.0, siblings.py), in the helpers' folder.
pub const CHILDREN_SOCK: &str = "children.sock";

/// The nix relay's listening address (socat's), before any `max-children`.
const NIX_LISTEN: &str = "UNIX-LISTEN:nix.sock,fork,unlink-early,mode=600";

/// pot's proxy as bwrap's `run` starts it, in the helpers' folder (its socket `proxy.sock`, relative), with the run's
/// denials file, its tmux notices, the fix a denial names, and the allowlist: the effective network reach items.
#[must_use]
pub fn proxy_argv(
    python: &str,
    proxy: &str,
    context: &str,
    l: &Launch,
    denials: &str,
    allow: &[String],
) -> Vec<String> {
    let mut v: Vec<String> = [
        python,
        "-I",
        "-S",
        proxy,
        "proxy.sock",
        "--denials",
        denials,
        "--context",
        context,
    ]
    .map(String::from)
    .to_vec();
    if let (Some(tmux), Some(pane)) = (&l.host_tools.tmux, &l.pane) {
        v.extend(["--tmux".to_string(), tmux.clone(), "--pane".into(), pane.clone()]);
    }
    v.extend([
        "--fix".to_string(),
        l.net_fix
            .clone()
            .unwrap_or_else(|| "the repo kit's requests.network".into()),
    ]);
    if l.sibling_of.as_ref().is_some_and(|s| !s.is_null()) {
        // no one-run line: pot --net is the host's
        v.extend(["--sibling".to_string(), "1".into()]);
    }
    v.extend(allow.iter().cloned());
    v
}

/// The broker's opt-in limits (`broker.py --max-fetches N --max-status N`): how many fetches and status updates run at
/// once before another is answered `ERR busy`. None: no limit (bubblewrap's and the container's broker).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct BrokerLimits {
    pub max_fetches: Option<u32>,
    pub max_status: Option<u32>,
}

/// pot's broker as bwrap's `start_bindings` starts it, in the helpers' folder (its sockets relative there):
/// status.relay's socket and host workmux (`/bin/false` when the host has none) aimed at the caller's pane; git.fetch's
/// socket, host ssh, and for each binding `--binding`, its remotes and its key file (as written: [`expand_key_files`]
/// expands its `~` at run).
/// Each limit in LIMITS follows its binding's arguments, only with that binding.
#[must_use]
#[allow(clippy::many_single_char_names)] // p, l, v, w: the policy, launch, argv, workmux (bwrap.py's names)
pub fn broker_argv(
    python: &str,
    broker: &str,
    p: &Policy,
    l: &Launch,
    denials: &str,
    limits: BrokerLimits,
) -> Vec<String> {
    let mut v: Vec<String> = [
        python,
        "-I",
        "-S",
        broker,
        "--context",
        p.context.as_str(),
        "--denials",
        denials,
    ]
    .map(String::from)
    .to_vec();
    let caps = |c: &str| -> Vec<&Binding> { p.bindings.iter().filter(|b| b.capability == c).collect() };
    if !caps("status.relay").is_empty() {
        v.extend(["--status".to_string(), "relay.sock".into(), "--workmux".into()]);
        match &l.host_tools.workmux {
            Some(w) => {
                v.push(w.clone());
                if let Some(pane) = &l.pane {
                    v.extend(["--pane".to_string(), pane.clone()]);
                }
            }
            None => v.push("/bin/false".into()),
        }
        if let Some(n) = limits.max_status {
            v.extend(["--max-status".to_string(), n.to_string()]);
        }
    }
    if !caps("git.fetch").is_empty() {
        v.extend(["--git".to_string(), "git.sock".into(), "--ssh".into()]);
        v.push(l.host_tools.ssh.clone().unwrap_or_default());
        for b in caps("git.fetch") {
            // one group per binding, its remotes and its own key file: the broker runs a fetch with the key of the
            // binding that allows it, never another's (msb network review 1, finding 1)
            v.push("--binding".into());
            for r in b.remotes.iter().flatten() {
                v.extend(["--remote".to_string(), r.clone()]);
            }
            if let Some(f) = b
                .key
                .as_ref()
                .and_then(|k| k.get("file"))
                .and_then(|f| f.as_str())
                .filter(|f| !f.is_empty())
            {
                // A2: as written; run expands `~` with the caller's HOME (bwrap's expanduser)
                v.extend(["--key-file".to_string(), f.to_string()]);
            }
        }
        if let Some(n) = limits.max_fetches {
            v.extend(["--max-fetches".to_string(), n.to_string()]);
        }
    }
    v
}

/// The nix relay (bwrap's): socat listening on `nix.sock` in the helpers' folder, running `./nix-relay` for each
/// connection; with `MAX_CHILDREN`, at most that many at once (socat's `max-children`, pot-msb's).
#[must_use]
pub fn nix_relay_argv(socat: &str, max_children: Option<u32>) -> Vec<String> {
    let listen = match max_children {
        Some(n) => format!("{NIX_LISTEN},max-children={n}"),
        None => NIX_LISTEN.to_string(),
    };
    vec![
        socat.into(),
        "-lf".into(),
        "/dev/null".into(),
        listen,
        format!("EXEC:./{NIX_SCRIPT}"),
    ]
}

/// The nix relay's script (`nix-relay`): host NIX's daemon on stdio, the run an untrusted client. NIX is one word
/// however it is spelled (msb network review 7: a nix under a folder with spaces).
#[must_use]
pub fn nix_script(nix: &str) -> String {
    let nix = sh_word(nix);
    // verified on Nix 2.34.6 (bwrap's): both features, every time
    format!(
        "#!/bin/sh\nexec {nix} daemon --stdio --force-untrusted --process-ops --extra-experimental-features 'daemon-trust-override mounted-ssh-store'\n"
    )
}

/// S as one word a POSIX shell reads back as S.
fn sh_word(s: &str) -> String {
    if !s.is_empty()
        && s.chars()
            .all(|c| c.is_ascii_alphanumeric() || "_@%+=:,./-".contains(c))
    {
        s.to_string()
    } else {
        format!("'{}'", s.replace('\'', "'\\''"))
    }
}

/// The bytes of `proxy.log` an after event reads (the proxy stops its log at 4 MiB: proxy.py's `LOG_MAX`); bwrap's
/// `PROXY_LOG_READ`.
pub const PROXY_LOG_READ: u64 = 8 << 20;

/// The destinations an after event lists, each of `denials` and `loopback` (proxy.py's `DENIED_MAX`); bwrap's
/// `PROXY_LIST_MAX`.
pub const PROXY_LIST_MAX: usize = 256;

/// The proxy's log for the after event, a regular file only ([`read_own`]): at most MAX bytes (msb network review 1,
/// finding 4). A longer one is cut at its last whole line within them and ends `LOGFULL`, as a log the proxy stopped
/// does, so [`proxy_refusals`] says it was full.
///
/// # Errors
///
/// The I/O error, naming PATH.
pub fn read_proxy_log(path: &Path, max: u64) -> std::io::Result<String> {
    let (mut b, more) = read_own_head(path, max)?;
    if more {
        b.truncate(b.iter().rposition(|c| *c == b'\n').map_or(0, |i| i + 1));
        b.extend_from_slice(b"LOGFULL\n");
    }
    Ok(String::from_utf8_lossy(&b).into_owned())
}

/// What the proxy refused, from its log (bwrap's `after`): each `DENY host:port` (or `DENY (malformed)`) counted, and
/// each `LOOPBACK host:port address` (a host that resolved to the host's own loopback), sorted. Run-chosen text is
/// made safe for a terminal. Bounded (msb network review 1, finding 4): [`PROXY_LIST_MAX`] destinations of each kind,
/// in the order they came; the rest counted in one denial `(more)`, after the sorted ones; a log the proxy stopped
/// (`LOGFULL`) adds the denial `(log full)`, last.
#[must_use]
pub fn proxy_refusals(log: &str) -> (Vec<serde_json::Value>, Vec<serde_json::Value>) {
    use std::collections::BTreeMap;
    let mut denied: BTreeMap<String, u64> = BTreeMap::new();
    let mut local: BTreeMap<(String, String), u64> = BTreeMap::new();
    let (mut more, mut full) = (0u64, false);
    for line in log.lines() {
        let parts: Vec<&str> = line.split_whitespace().collect();
        match parts.first() {
            Some(&"DENY") => {
                let k = parts[1..].join(" ");
                if denied.contains_key(&k) || denied.len() < PROXY_LIST_MAX {
                    *denied.entry(k).or_default() += 1;
                } else {
                    more += 1;
                }
            }
            Some(&"LOOPBACK") if parts.len() == 3 => {
                let k = (parts[1].to_string(), parts[2].to_string());
                if local.contains_key(&k) || local.len() < PROXY_LIST_MAX {
                    *local.entry(k).or_default() += 1;
                } else {
                    more += 1;
                }
            }
            Some(&"LOGFULL") if parts.len() == 1 => full = true,
            _ => {}
        }
    }
    let mut d: Vec<serde_json::Value> = denied
        .into_iter()
        .map(|(h, n)| serde_json::json!({ "host": crate::visible(&h), "count": n }))
        .collect();
    if more > 0 {
        d.push(serde_json::json!({ "host": "(more)", "count": more }));
    }
    if full {
        d.push(serde_json::json!({ "host": "(log full)", "count": 1 }));
    }
    (
        d,
        local
            .into_iter()
            .map(|((h, a), n)| serde_json::json!({ "host": crate::visible(&h), "address": crate::visible(&a), "count": n }))
            .collect(),
    )
}

/// Whether CMDLINE is pot's proxy for this run: its socket `proxy.sock` and the run's own `--denials RUNDIR/denials`
/// ([`stop_helpers`] checks its working folder too).
#[must_use]
pub fn names_proxy(cmdline: &[u8], rundir: &str) -> bool {
    let r = rundir.trim_end_matches('/');
    let args: Vec<&[u8]> = cmdline.split(|b| *b == 0).collect();
    let denials = format!("{r}/denials");
    args.iter().any(|a| *a == b"proxy.sock")
        && args
            .windows(2)
            .any(|w| w[0] == b"--denials" && w[1] == denials.as_bytes())
}

/// Which of pot's helpers for this run CMDLINE is, by the program it must be ([`stop_helpers`] checks that program,
/// `/proc/PID/exe`, and the working folder too: A3): the proxy ([`names_proxy`]) and the broker (its socket
/// `relay.sock` or `git.sock` and the run's `--denials`) and the children broker (`children.sock` and `--run RUNDIR`)
/// are the config's python; the nix relay (socat listening on `nix.sock`, with or without `max-children`, running
/// `./nix-relay`) is the config's socat; a daemon it started for a connection (`nix daemon --stdio
/// --force-untrusted`) is `hostTools.nix`.
#[must_use]
pub fn helper_program(cmdline: &[u8], rundir: &str) -> Option<Helper> {
    let denials = format!("{}/denials", rundir.trim_end_matches('/'));
    let args: Vec<&[u8]> = cmdline.split(|b| *b == 0).collect();
    let has = |w: &str| args.contains(&w.as_bytes());
    let broker = (has("relay.sock") || has("git.sock"))
        && args
            .windows(2)
            .any(|w| w[0] == b"--denials" && w[1] == denials.as_bytes());
    // v2.20.0: the children broker (siblings.py): its socket and the run's own `--run RUNDIR`
    let children = has(CHILDREN_SOCK)
        && args
            .windows(2)
            .any(|w| w[0] == b"--run" && w[1] == rundir.trim_end_matches('/').as_bytes());
    let listens = args.iter().any(|a| {
        a.strip_prefix(NIX_LISTEN.as_bytes()).is_some_and(|rest| {
            rest.is_empty()
                || rest
                    .strip_prefix(b",max-children=")
                    .is_some_and(|n| !n.is_empty() && n.iter().all(u8::is_ascii_digit))
        })
    });
    if names_proxy(cmdline, rundir) || broker || children {
        Some(Helper::Python)
    } else if listens && has("EXEC:./nix-relay") {
        Some(Helper::Socat)
    } else if has("daemon") && has("--stdio") && has("--force-untrusted") {
        Some(Helper::Nix)
    } else {
        None
    }
}

/// The program a helper runs: the config's python or socat, or `hostTools.nix`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Helper {
    Python,
    Socat,
    Nix,
}

/// Python's `os.path.expanduser` for `~` and `~/…` (HOME, as the host has it).
pub fn expand_home(f: &str, getenv: &dyn Fn(&str) -> Option<OsString>) -> PathBuf {
    use std::os::unix::ffi::OsStrExt as _;
    match (f.strip_prefix('~'), getenv("HOME")) {
        (Some(rest), Some(home)) if rest.is_empty() || rest.starts_with('/') => {
            // posixpath: HOME without its trailing '/', then the rest; '/' when that is empty
            let home = home.as_bytes();
            let end = home.iter().rposition(|&b| b != b'/').map_or(0, |i| i + 1);
            let mut p = home[..end].to_vec();
            p.extend_from_slice(rest.as_bytes());
            if p.is_empty() {
                p.push(b'/');
            }
            PathBuf::from(std::ffi::OsStr::from_bytes(&p))
        }
        _ => PathBuf::from(f),
    }
}

/// A2 (QA 2026-11-22): git.fetch's key files in the broker's command, each `~` the caller's `HOME` (bwrap's
/// `expanduser`, as the credential bindings take it), never launch.json's `home`.
#[must_use]
pub fn expand_key_files(argv: &[String], getenv: &dyn Fn(&str) -> Option<OsString>) -> Vec<String> {
    let mut out: Vec<String> = Vec::with_capacity(argv.len());
    for a in argv {
        let key = out.last().is_some_and(|p| p == "--key-file");
        out.push(if key {
            expand_home(a, getenv).to_string_lossy().into_owned()
        } else {
            a.clone()
        });
    }
    out
}

/// Whatever is at PATH removed (a link: the link, never followed); a folder there refused.
///
/// # Errors
/// A folder at PATH, or the removal's error, as `PATH: why`.
pub fn make_room(path: &Path) -> Result<(), String> {
    match path.symlink_metadata() {
        Ok(m) if m.is_dir() => Err(format!("{}: a folder is in the way", path.display())),
        Ok(_) => fs::remove_file(path).map_err(|e| format!("{}: {e}", path.display())),
        Err(_) => Ok(()),
    }
}

/// A helper's log, made afresh: whatever is at its path removed first, then created exclusively (never through a
/// link), 0600, for appending.
///
/// # Errors
/// [`make_room`]'s, or the creation's as `PATH: why`.
pub fn fresh_log(path: &Path) -> Result<fs::File, String> {
    use std::os::unix::fs::OpenOptionsExt as _;
    make_room(path)?;
    fs::OpenOptions::new()
        .append(true)
        .create_new(true)
        .mode(0o600)
        .open(path)
        .map_err(|e| format!("{}: {e}", path.display()))
}

/// SIGTERM, then SIGKILL after 2 s (bwrap's `stop_helpers`); the child is reaped.
pub fn stop_process(child: &mut Child) {
    if matches!(child.try_wait(), Ok(Some(_))) {
        return;
    }
    if let Some(pid) = i32::try_from(child.id())
        .ok()
        .and_then(rustix::process::Pid::from_raw)
    {
        let _ = rustix::process::kill_process(pid, rustix::process::Signal::TERM);
    }
    let start = std::time::Instant::now();
    while start.elapsed() < std::time::Duration::from_secs(2) {
        if matches!(child.try_wait(), Ok(Some(_))) {
            return;
        }
        std::thread::sleep(std::time::Duration::from_millis(10));
    }
    let _ = child.kill();
    let _ = child.wait();
}

/// Start pot's proxy (ARGV, which `prepare` wrote) in CWD, as bwrap's `run` does: its log `LOG_PATH` (written afresh,
/// never through a link), its socket `proxy.sock` in CWD (whatever is there removed first, never a folder), the
/// caller's [`PROXY_KEEP`] variables only. It waits up to 5 s for the socket. It is this process's child: when the
/// backend is gone (even killed with SIGKILL), the proxy stops itself (`proxy.py`'s `orphaned`).
///
/// # Errors
/// The socket's or log's path, a failed start, or `the network proxy did not start: LAST LOG LINE`.
pub fn start_proxy(cwd: &Path, log_path: &Path, argv: &[String]) -> Result<Child, String> {
    use std::os::unix::fs::FileTypeExt as _;
    let sock = cwd.join("proxy.sock");
    make_room(&sock)?;
    let log = fresh_log(log_path)?;
    let err = log
        .try_clone()
        .map_err(|e| format!("{}: {e}", log_path.display()))?;
    let mut c = std::process::Command::new(&argv[0]);
    c.args(&argv[1..]).current_dir(cwd).env_clear();
    for k in PROXY_KEEP {
        if let Some(v) = std::env::var_os(k) {
            c.env(k, v);
        }
    }
    let mut child = c
        .stdin(std::process::Stdio::null())
        .stdout(log)
        .stderr(err)
        .spawn()
        .map_err(|e| format!("can't start the network proxy ({}): {e}", argv[0]))?;
    let start = std::time::Instant::now();
    let listening = || sock.symlink_metadata().is_ok_and(|m| m.file_type().is_socket());
    while !listening() && start.elapsed() < std::time::Duration::from_secs(5) {
        if matches!(child.try_wait(), Ok(Some(_))) {
            break;
        }
        std::thread::sleep(std::time::Duration::from_millis(10));
    }
    if listening() {
        return Ok(child);
    }
    stop_process(&mut child);
    let said = read_own(log_path).unwrap_or_default();
    let said = String::from_utf8_lossy(&said);
    Err(format!(
        "the network proxy did not start: {}",
        said.lines().last().unwrap_or("(nothing in its log)")
    ))
}

/// The bindings' sockets the helpers make, in this order: status.relay's and git.fetch's (those BROKER's argv names),
/// nix's (with `NIX_RELAY`).
#[must_use]
pub fn binding_socks(broker: Option<&[String]>, nix_relay: bool) -> Vec<&'static str> {
    let mut socks = vec![];
    if let Some(b) = broker {
        for s in ["relay.sock", "git.sock"] {
            if b.iter().any(|a| a == s) {
                socks.push(s);
            }
        }
    }
    if nix_relay {
        socks.push("nix.sock");
    }
    socks
}

/// The host side of the bindings, as bwrap's `start_bindings`: pot's broker (BROKER's argv, its key files'
/// `~` expanded with the caller's HOME, [`BROKER_KEEP`]) and the nix relay (NIX: socat's argv and the script, written
/// to `nix-relay` in CWD 0500, [`RELAY_KEEP`]), each in CWD with an environment of its own, their stderr in `LOG_PATH`
/// (made afresh). Whatever is at a socket's or the script's name is removed first (a link is removed, never followed).
/// Each child started is pushed to PROCS and each file made (sockets, the script) to FILES as it goes, so the caller
/// stops and removes them whatever this returns. It waits up to 5 s for every socket. Nothing to start: nothing done.
/// The broker stops itself when the backend is gone (`orphaned`); the relay does not, and [`stop_helpers`] stops it.
///
/// # Errors
/// A path in the way, a failed start, or `the run's bindings (SOCKS) did not start: LAST LOG LINE`.
pub fn start_bindings(
    cwd: &Path,
    log_path: &Path,
    broker: Option<&[String]>,
    nix: Option<(&[String], &str)>,
    procs: &mut Vec<Child>,
    files: &mut Vec<PathBuf>,
) -> Result<(), String> {
    use std::os::unix::fs::FileTypeExt as _;
    let socks = binding_socks(broker, nix.is_some());
    if socks.is_empty() {
        return Ok(());
    }
    for s in &socks {
        files.push(cwd.join(s));
        make_room(&cwd.join(s))?;
    }
    let log = fresh_log(log_path)?;
    let spawn = |argv: &[String], keep: &[&str]| -> Result<Child, String> {
        let mut c = std::process::Command::new(&argv[0]);
        c.args(&argv[1..]).current_dir(cwd).env_clear();
        for k in keep {
            if let Some(v) = std::env::var_os(k) {
                c.env(k, v);
            }
        }
        let err = log
            .try_clone()
            .map_err(|e| format!("{}: {e}", log_path.display()))?;
        c.stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(err)
            .spawn()
            .map_err(|e| format!("can't start the run's bindings ({}): {e}", argv[0]))
    };
    if let Some(b) = broker {
        procs.push(spawn(
            &expand_key_files(b, &|n| std::env::var_os(n)),
            BROKER_KEEP,
        )?);
    }
    if let Some((relay, script)) = nix {
        let path = cwd.join(NIX_SCRIPT);
        files.push(path.clone());
        write_new(&path, script.as_bytes(), 0o500).map_err(|e| e.to_string())?;
        procs.push(spawn(relay, RELAY_KEEP)?);
    }
    let start = std::time::Instant::now();
    let up = || {
        socks.iter().all(|s| {
            cwd.join(s)
                .symlink_metadata()
                .is_ok_and(|m| m.file_type().is_socket())
        })
    };
    while !up() && start.elapsed() < std::time::Duration::from_secs(5) {
        if procs.iter_mut().any(|c| matches!(c.try_wait(), Ok(Some(_)))) {
            break;
        }
        std::thread::sleep(std::time::Duration::from_millis(10));
    }
    if up() {
        return Ok(());
    }
    let said = read_own(log_path).unwrap_or_default();
    let said = String::from_utf8_lossy(&said);
    Err(format!(
        "the run's bindings ({}) did not start: {}",
        socks.join(", "),
        said.lines().last().unwrap_or("(nothing in bindings.log)")
    ))
}

/// A3 (QA 2026-11-22): the programs pot's helpers run, as their real files: the config's python (the proxy, the
/// broker) and socat (the nix relay), and launch.json's `hostTools.nix` (a relay daemon). A helper is stopped only when
/// its program is one of these.
#[derive(Debug, Default)]
pub struct HelperExes {
    pub python: Option<PathBuf>,
    pub socat: Option<PathBuf>,
    pub nix: Option<PathBuf>,
}

impl HelperExes {
    /// The real files of PYTHON and SOCAT (the backend's config) and of `hostTools.nix` in RUNDIR's launch.json; each
    /// that is not given or not found is None (no helper of it is stopped).
    #[must_use]
    pub fn new(python: Option<&str>, socat: Option<&str>, rundir: &Path) -> Self {
        let real = |p: Option<&str>| p.and_then(|p| fs::canonicalize(p).ok());
        let nix = read_own(&rundir.join("launch.json"))
            .ok()
            .and_then(|t| serde_json::from_slice::<serde_json::Value>(&t).ok())
            .and_then(|l| {
                l.pointer("/hostTools/nix")
                    .and_then(|n| n.as_str())
                    .map(String::from)
            });
        HelperExes {
            python: real(python),
            socat: real(socat),
            nix: real(nix.as_deref()),
        }
    }

    /// The real file helper H must run.
    #[must_use]
    pub fn of(&self, h: Helper) -> Option<&PathBuf> {
        match h {
            Helper::Python => self.python.as_ref(),
            Helper::Socat => self.socat.as_ref(),
            Helper::Nix => self.nix.as_ref(),
        }
    }
}

/// pot's helpers for the run in RUNDIR still alive, each started in CWD (the container's: the run folder; pot-msb's:
/// `RUNDIR/msb/vsock`): the proxy and the broker (a backend killed with SIGKILL a moment ago leaves them for up to a
/// second), the nix relay and a daemon it started for a connection (which never stop by themselves). A process is one
/// when its working folder is CWD, its arguments name it ([`helper_program`]) and its program is the one EXES gives.
/// Each is stopped, SIGTERM then SIGKILL after 2 s. Returns those that would not stop, as messages.
#[must_use]
pub fn stop_helpers(cwd: &Path, rundir: &Path, exes: &HelperExes) -> Vec<String> {
    let r = rundir.to_string_lossy().into_owned();
    let me = std::process::id().to_string();
    let find = || -> Vec<rustix::process::Pid> {
        let Ok(entries) = fs::read_dir("/proc") else {
            return vec![];
        };
        entries
            .flatten()
            .map(|e| e.file_name().to_string_lossy().into_owned())
            .filter(|pid| pid.bytes().all(|b| b.is_ascii_digit()) && *pid != me)
            .filter(|pid| {
                fs::read_link(format!("/proc/{pid}/cwd")).is_ok_and(|c| c == cwd)
                    && fs::read(format!("/proc/{pid}/cmdline"))
                        .ok()
                        .and_then(|c| helper_program(&c, &r))
                        .and_then(|h| exes.of(h))
                        .is_some_and(|want| {
                            fs::read_link(format!("/proc/{pid}/exe")).is_ok_and(|e| &e == want)
                        })
            })
            .filter_map(|pid| pid.parse().ok().and_then(rustix::process::Pid::from_raw))
            .collect()
    };
    // a zombie's cmdline is empty: a stopped proxy is no longer found
    let gone_within = |d: std::time::Duration| {
        let start = std::time::Instant::now();
        while start.elapsed() < d {
            if find().is_empty() {
                return true;
            }
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
        find().is_empty()
    };
    for sig in [rustix::process::Signal::TERM, rustix::process::Signal::KILL] {
        let left = find();
        if left.is_empty() {
            return vec![];
        }
        for pid in &left {
            let _ = rustix::process::kill_process(*pid, sig);
        }
        if gone_within(std::time::Duration::from_secs(2)) {
            return vec![];
        }
    }
    vec![format!("the helpers of {} would not stop", rundir.display())]
}

#[cfg(test)]
mod tests {
    use super::*;

    fn relays() -> (Policy, Launch) {
        let p = include_str!("../../../docs/reference/container/prepare.in/relays/policy.json");
        let l = include_str!("../../../docs/reference/container/prepare.in/relays/launch.json");
        (
            crate::policy::decode(serde_json::from_str(p).unwrap()).unwrap(),
            serde_json::from_str(l).unwrap(),
        )
    }

    /// The container's broker (no limits): its transcript's argv (docs/reference/container/prepare.md, relays).
    #[test]
    fn the_broker_without_limits_is_bwraps() {
        let (p, l) = relays();
        let v = broker_argv("/py", "/b.py", &p, &l, "/r/denials", BrokerLimits::default());
        assert_eq!(
            v.join(" "),
            "/py -I -S /b.py --context review --denials /r/denials --status relay.sock --workmux \
             /nix/store/4w3kq0c3l2v2m1xz8ls6n5p0qk7d9r1a-workmux-0.1.0/bin/workmux --pane %3 --git git.sock --ssh \
             /run/current-system/sw/bin/ssh --binding --remote ssh://git@github.com/u/*"
        );
    }

    /// msb network review 1, finding 1: each git.fetch binding is a group of its own, `--binding`, its remotes and its
    /// key file, so the broker runs a fetch with the key of the binding that allows it (once a flat list, where the
    /// broker kept the last key file for every remote).
    #[test]
    fn each_git_fetch_binding_is_a_group_with_its_own_key() {
        let (_, l) = relays();
        let mut policy: serde_json::Value = serde_json::from_str(include_str!(
            "../../../docs/reference/container/prepare.in/relays/policy.json"
        ))
        .unwrap();
        let all = policy["bindings"].as_array_mut().unwrap();
        let at = all.iter().position(|x| x["capability"] == "git.fetch").unwrap();
        let mut one = all.remove(at);
        let mut two = one.clone();
        one["remotes"] = serde_json::json!(["ssh://git@a.example/*", "git@c.example:x/*"]);
        one["key"] = serde_json::json!({ "file": "~/.ssh/id_a" });
        two["remotes"] = serde_json::json!(["ssh://git@b.example/*"]);
        two["key"] = serde_json::json!({ "agent": true });
        all.extend([one, two]);
        let p = crate::policy::decode(policy).unwrap();
        let v = broker_argv("/py", "/b.py", &p, &l, "/r/denials", BrokerLimits::default()).join(" ");
        assert!(
            v.ends_with(
                "--git git.sock --ssh /run/current-system/sw/bin/ssh --binding --remote ssh://git@a.example/* \
                 --remote git@c.example:x/* --key-file ~/.ssh/id_a --binding --remote ssh://git@b.example/*"
            ),
            "{v}"
        );
    }

    /// pot-msb's: each limit after its binding's arguments.
    #[test]
    fn the_brokers_limits_follow_their_bindings() {
        let (p, l) = relays();
        let limits = BrokerLimits {
            max_fetches: Some(8),
            max_status: Some(4),
        };
        let v = broker_argv("/py", "/b.py", &p, &l, "/r/denials", limits).join(" ");
        assert!(v.contains("--pane %3 --max-status 4 --git git.sock"), "{v}");
        assert!(
            v.ends_with("--remote ssh://git@github.com/u/* --max-fetches 8"),
            "{v}"
        );
    }

    #[test]
    fn the_nix_relay_and_its_script() {
        assert_eq!(
            nix_relay_argv("/socat", None),
            [
                "/socat",
                "-lf",
                "/dev/null",
                "UNIX-LISTEN:nix.sock,fork,unlink-early,mode=600",
                "EXEC:./nix-relay"
            ]
        );
        assert_eq!(
            nix_relay_argv("/socat", Some(8))[3],
            "UNIX-LISTEN:nix.sock,fork,unlink-early,mode=600,max-children=8"
        );
        // a nix under a folder with spaces (msb network review 7): one word, as the shell reads it back
        assert_eq!(
            nix_script("/opt/my nix/bin/nix's"),
            "#!/bin/sh\nexec '/opt/my nix/bin/nix'\\''s' daemon --stdio --force-untrusted --process-ops \
             --extra-experimental-features 'daemon-trust-override mounted-ssh-store'\n"
        );
        assert_eq!(
            nix_script("/nix"),
            "#!/bin/sh\nexec /nix daemon --stdio --force-untrusted --process-ops --extra-experimental-features \
             'daemon-trust-override mounted-ssh-store'\n"
        );
    }

    /// The helpers are known by their arguments: the relay with or without `max-children`, never another listener.
    #[test]
    fn each_helper_is_known_by_its_program() {
        let r = "/s/runs/abc";
        let join = |v: &[String]| v.join("\0").into_bytes();
        assert_eq!(
            helper_program(&join(&nix_relay_argv("/socat", None)), r),
            Some(Helper::Socat)
        );
        assert_eq!(
            helper_program(&join(&nix_relay_argv("/socat", Some(8))), r),
            Some(Helper::Socat)
        );
        assert_eq!(
            helper_program(
                b"socat\0UNIX-LISTEN:nix.sock,fork,unlink-early,mode=600,max-children=\0EXEC:./nix-relay",
                r
            ),
            None
        );
        assert_eq!(
            helper_program(
                b"socat\0UNIX-LISTEN:nix.sock,fork,unlink-early,mode=600,x\0EXEC:./nix-relay",
                r
            ),
            None
        );
        let (p, l) = relays();
        let b = broker_argv(
            "/py",
            "/b.py",
            &p,
            &l,
            "/s/runs/abc/denials",
            BrokerLimits::default(),
        );
        assert_eq!(helper_program(&join(&b), r), Some(Helper::Python));
        assert_eq!(helper_program(&join(&b), "/s/runs/other"), None);
        assert_eq!(
            helper_program(b"/nix\0daemon\0--stdio\0--force-untrusted", r),
            Some(Helper::Nix)
        );
        assert_eq!(
            helper_program(b"py\0siblings.py\0--socket\0children.sock\0--run\0/s/runs/abc", r),
            Some(Helper::Python)
        );
    }

    /// bwrap's after: DENY lines counted per host:port, LOOPBACK lines per host and address; other lines ignored;
    /// run-chosen text made safe for a terminal.
    #[test]
    fn the_proxy_log_gives_denials_and_loopback() {
        let log = "ALLOW example.com:443\nDENY example.org:443\nDENY example.org:443\nDENY (malformed)\n\
                   LOOPBACK localhost:8080 127.0.0.1\nLOOPBACK localhost:8080 127.0.0.1\nNOTOKEN\nDENY a\u{1b}b:1\n";
        let (d, l) = proxy_refusals(log);
        assert_eq!(
            d,
            [
                serde_json::json!({ "host": "(malformed)", "count": 1 }),
                serde_json::json!({ "host": "a\\x1bb:1", "count": 1 }),
                serde_json::json!({ "host": "example.org:443", "count": 2 }),
            ]
        );
        assert_eq!(
            l,
            [serde_json::json!({ "host": "localhost:8080", "address": "127.0.0.1", "count": 2 })]
        );
        assert_eq!(proxy_refusals(""), (vec![], vec![]));
    }

    /// Bounded (msb network review 1, finding 4): `PROXY_LIST_MAX` destinations of each kind, the rest counted as
    /// `(more)`; the proxy's `LOGFULL` is `(log full)`.
    #[test]
    fn the_proxy_logs_lists_are_bounded() {
        use std::fmt::Write as _;
        let mut log = String::new();
        for i in 0..PROXY_LIST_MAX + 44 {
            let _ = writeln!(log, "DENY d{i:04}.example:443");
        }
        for i in 0..PROXY_LIST_MAX + 3 {
            let _ = writeln!(log, "LOOPBACK l{i:04}:1 127.0.0.1");
        }
        log.push_str("DENY d0000.example:443\nLOGFULL\n");
        let (d, l) = proxy_refusals(&log);
        assert_eq!(d.len(), PROXY_LIST_MAX + 2);
        assert_eq!(
            d[0],
            serde_json::json!({ "host": "d0000.example:443", "count": 2 })
        );
        assert_eq!(
            d[PROXY_LIST_MAX],
            serde_json::json!({ "host": "(more)", "count": 47 })
        );
        assert_eq!(
            d[PROXY_LIST_MAX + 1],
            serde_json::json!({ "host": "(log full)", "count": 1 })
        );
        assert_eq!(l.len(), PROXY_LIST_MAX);
    }

    /// The after event reads at most `max` bytes of proxy.log, up to its last whole line, and says the log was full;
    /// a log within the bound is read whole; a link is refused.
    #[test]
    fn the_proxy_log_read_is_capped() {
        let d = std::env::temp_dir().join(format!("pot-backend-proxylog-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        let path = d.join("proxy.log");
        fs::write(&path, "DENY a.example:443\n".repeat(100)).unwrap();
        let got = read_proxy_log(&path, 100).unwrap();
        assert_eq!(got, format!("{}LOGFULL\n", "DENY a.example:443\n".repeat(5)));
        let (d0, _) = proxy_refusals(&got);
        assert_eq!(d0[0], serde_json::json!({ "host": "a.example:443", "count": 5 }));
        assert_eq!(d0[1], serde_json::json!({ "host": "(log full)", "count": 1 }));
        assert_eq!(
            read_proxy_log(&path, 1900).unwrap(),
            "DENY a.example:443\n".repeat(100)
        );
        std::os::unix::fs::symlink(&path, d.join("link")).unwrap();
        assert!(read_proxy_log(&d.join("link"), 100).is_err());
        fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn the_runs_proxy_is_known_by_its_socket_and_denials() {
        let c = b"/nix/store/p/bin/python3\0-I\0-S\0/x/proxy.py\0proxy.sock\0--denials\0/s/runs/abc/denials\0--context\0w\0";
        assert!(names_proxy(c, "/s/runs/abc"));
        assert!(names_proxy(c, "/s/runs/abc/"));
        assert!(!names_proxy(c, "/s/runs/ab"));
        assert!(!names_proxy(
            b"tail\0-f\0/s/runs/abc/denials\0proxy.sock\0",
            "/s/runs/abc"
        ));
        assert!(!names_proxy(
            b"python3\0proxy.py\0x.sock\0--denials\0/s/runs/abc/denials\0",
            "/s/runs/abc"
        ));
    }

    /// A2 (QA 2026-11-22): git.fetch's key file's `~` is the caller's `HOME` at run, as bwrap's `expanduser` and the
    /// credential bindings take it, never launch.json's `home`; nothing else in the broker's command changes.
    #[test]
    fn a_key_files_tilde_is_the_callers_home() {
        let argv: Vec<String> = [
            "py",
            "broker.py",
            "--key-file",
            "~/.ssh/id_pot",
            "--remote",
            "~/x",
            "--key-file",
            "/k",
        ]
        .map(String::from)
        .to_vec();
        let home = |n: &str| (n == "HOME").then(|| OsString::from("/home/caller/"));
        assert_eq!(
            expand_key_files(&argv, &home),
            [
                "py",
                "broker.py",
                "--key-file",
                "/home/caller/.ssh/id_pot",
                "--remote",
                "~/x",
                "--key-file",
                "/k"
            ]
        );
    }

    #[test]
    fn binding_socks_follow_the_argv() {
        let b: Vec<String> = ["py", "--git", "git.sock"].map(String::from).to_vec();
        assert_eq!(binding_socks(Some(&b), true), ["git.sock", "nix.sock"]);
        assert!(binding_socks(None, false).is_empty());
    }

    #[test]
    fn make_room_removes_a_link_never_a_folder() {
        let d = std::env::temp_dir().join(format!("pot-backend-helpers-{}", std::process::id()));
        fs::create_dir(&d).unwrap();
        std::os::unix::fs::symlink(&d, d.join("l")).unwrap();
        make_room(&d.join("l")).unwrap();
        assert!(d.join("l").symlink_metadata().is_err() && d.is_dir());
        fs::create_dir(d.join("f")).unwrap();
        assert!(
            make_room(&d.join("f"))
                .unwrap_err()
                .ends_with("a folder is in the way")
        );
        crate::files::remove_tree(&d).unwrap();
    }
}
