//! `probe`: what this host's KVM and the pinned msb prove. It boots no VM (about 2 s on every run): `separate-kernel`
//! rests here on KVM being usable and the pinned msb running under its confinement, and every run proves it again in
//! the guest before its command starts (the guest's `boot_id` differs from the host's, its kernel is `guestKernel`).
//!
//! The checks run in a fixed order, each with its own message, so the transcripts fail the same way everywhere; the
//! pure parts ([`version_gap`], [`kvm_gap`]) are unit-tested.

use std::os::unix::fs::{FileTypeExt, MetadataExt};

use crate::config::Config;

/// What every run of this backend proves where its checks pass. Never `in-place` (it runs dispatch clones only),
/// `protected-as-mounts` (the pins are the guest's mounts, not the host's), `root-files`, `resource-limits` (the VM's
/// limits are msb's, outside pot's scope) or `nest`. `private-proxy` too where the config's proxy programs are there
/// ([`net_gaps`]): [`KNOWN`].
pub const GUARANTEES: &[&str] = &[
    "separate-kernel",
    "own-netns",
    "own-pidns",
    "no-tiocsti",
    "local-listen",
    "same-path-clone",
    "closure-store",
];

/// What every run proves on Apple-silicon macOS: [`GUARANTEES`] but `closure-store` (the macOS slice's lead decision
/// 3: the guest's store is one share of the root's guest closures, the same for every run, not the run's own).
/// `separate-kernel` rests there on Hypervisor.framework.
pub const MACOS_GUARANTEES: &[&str] = &[
    "separate-kernel",
    "own-netns",
    "own-pidns",
    "no-tiocsti",
    "local-listen",
    "same-path-clone",
];

/// The guarantees every run proves on this OS (MACOS: Apple silicon's).
#[must_use]
pub fn base(macos: bool) -> &'static [&'static str] {
    if macos { MACOS_GUARANTEES } else { GUARANTEES }
}

/// Whether this pot-msb is macOS's (its config's paths are named by side, its confinement Seatbelt).
pub const MACOS: bool = cfg!(target_os = "macos");

/// Every guarantee this backend's probe can list on its OS (MACOS: [`known`] without `closure-store`). A policy that
/// proves another is refused (plan.rs).
#[must_use]
pub fn known(macos: bool) -> Vec<&'static str> {
    KNOWN
        .iter()
        .copied()
        .filter(|g| !macos || *g != "closure-store")
        .collect()
}

/// Every guarantee this backend's probe can list: [`GUARANTEES`] and `private-proxy` (the run's only way to the
/// network is pot's proxy, over vsock). A policy that proves another is refused (plan.rs).
pub const KNOWN: &[&str] = &[
    "separate-kernel",
    "own-netns",
    "own-pidns",
    "no-tiocsti",
    "local-listen",
    "same-path-clone",
    "closure-store",
    "private-proxy",
];

/// What every route needs (design §1, §4): socat, which relays each route in the guest (a real file, never a link,
/// under a path of `netClosure`, which the guest's store then shares) and is the host's nix relay; and util-linux's
/// setpriv (the nix relay's `--pdeathsig`; `setsid` beside it starts the guest's relays). With FILES, each must be a
/// file on the host too; without (`prepare --print`), only the config is read: its keys and its closure files.
/// On macOS socat is the guest's, a real file in the guest store, and there is
/// no setpriv (no nix relay: the nix binding is refused there).
pub fn relay_gaps_on(cfg: &Config, files: bool, macos: bool) -> Vec<String> {
    let mut out = vec![];
    let keys: &[(&str, &Option<String>)] = if macos {
        &[("socat", &cfg.socat), ("netClosure", &cfg.net_closure)]
    } else {
        &[
            ("socat", &cfg.socat),
            ("setpriv", &cfg.setpriv),
            ("netClosure", &cfg.net_closure),
        ]
    };
    for (key, v) in keys {
        if v.is_none() {
            out.push(format!("no {key}"));
        }
    }
    if let (Some(socat), Some(nc)) = (&cfg.socat, &cfg.net_closure) {
        match crate::config::closure_lines(nc, "net") {
            Err(e) => out.push(e),
            Ok(lines) => {
                if !lines
                    .iter()
                    .any(|c| crate::plan::under(socat, c.trim_end_matches('/')))
                    || socat.ends_with('/')
                {
                    out.push(format!("socat {socat} is not under a path of netClosure"));
                }
            }
        }
        if files && !real_file(&guest_path(cfg, socat, macos)) {
            out.push(format!("socat {socat} is not a real file (no link)"));
        }
    }
    if let Some(sp) = cfg.setpriv.as_deref().filter(|_| files && !macos) {
        if !is_file(sp) {
            out.push(format!("setpriv {sp} is not a file"));
        }
    }
    out
}

/// The network's programs (design §2, the container's `net_gaps`): python and proxy.py run on the host, and every
/// route's ([`relay_gaps_on`]). Empty: probe lists `private-proxy`, and prepare carries out network reach. Probe and
/// prepare share it; `prepare --print` reads only the config (FILES false).
/// [`net_gaps`] for MACOS or Linux.
pub fn net_gaps_on(cfg: &Config, files: bool, macos: bool) -> Vec<String> {
    let mut out = host_files(&[("python", &cfg.python), ("proxy", &cfg.proxy)], files);
    out.extend(relay_gaps_on(cfg, files, macos));
    out
}

/// A guest program's path P as the host finds it: on macOS in the guest store (the guest's `/nix/store`), elsewhere P.
#[must_use]
pub fn guest_path(cfg: &Config, p: &str, macos: bool) -> String {
    match (macos, &cfg.guest_store, p.strip_prefix("/nix/store/")) {
        (true, Some(store), Some(rest)) => format!("{}/{rest}", store.trim_end_matches('/')),
        _ => p.to_string(),
    }
}

/// The broker's and the shims' programs (status.relay, git.fetch): python and broker.py run on the host; the shims run
/// python and shim.py in the guest, so each, and python's real path, must be under a path of `shimClosure`, which the
/// guest's store then shares; and every route's ([`relay_gaps_on`]).
/// [`broker_gaps`] for MACOS or Linux: on macOS the shims' python is the guest's (`guestPython`), and it and the shim
/// are files in the guest store.
pub fn broker_gaps_on(cfg: &Config, files: bool, macos: bool) -> Vec<String> {
    if macos {
        return broker_gaps_macos(cfg, files);
    }
    let mut out = host_files(
        &[
            ("python", &cfg.python),
            ("broker", &cfg.broker),
            ("shim", &cfg.shim),
            ("shimClosure", &cfg.shim_closure),
        ],
        files,
    );
    if let Some(sc) = &cfg.shim_closure {
        match crate::config::closure_lines(sc, "shim") {
            Err(e) => out.push(e),
            Ok(lines) => {
                let under = |f: &str| {
                    lines
                        .iter()
                        .any(|c| crate::plan::under(f, c.trim_end_matches('/')))
                };
                // python is a link in nixpkgs: its real path must be shared too (only with FILES: it is the host's)
                let real_py = cfg
                    .python
                    .as_deref()
                    .filter(|_| files)
                    .and_then(|p| std::fs::canonicalize(p).ok())
                    .map(|r| r.to_string_lossy().into_owned());
                for (key, f) in [
                    ("python", cfg.python.clone()),
                    ("python's real path", real_py),
                    ("shim", cfg.shim.clone()),
                ] {
                    if let Some(f) = f {
                        if !under(&f) {
                            let g = format!("{key} {f} is not under a path of shimClosure");
                            if !out.contains(&g) {
                                out.push(g);
                            }
                        }
                    }
                }
            }
        }
    }
    out.extend(relay_gaps_on(cfg, files, false));
    out.dedup();
    out
}

/// macOS's [`broker_gaps`]: python and broker.py on the host; guestPython and shim.py in the guest, each under a path
/// of `shimClosure` (and with FILES, a file in the guest store, python's real path under `shimClosure` too).
fn broker_gaps_macos(cfg: &Config, files: bool) -> Vec<String> {
    let mut out = host_files(
        &[
            ("python", &cfg.python),
            ("broker", &cfg.broker),
            ("shimClosure", &cfg.shim_closure),
        ],
        files,
    );
    for (key, v) in [("guestPython", &cfg.guest_python), ("shim", &cfg.shim)] {
        match v {
            None => out.push(format!("no {key}")),
            Some(f) if files && !is_file(&guest_path(cfg, f, true)) => {
                out.push(format!("{key} {f} is not a file in the guest store"));
            }
            Some(_) => {}
        }
    }
    if let Some(sc) = &cfg.shim_closure {
        match crate::config::closure_lines(sc, "shim") {
            Err(e) => out.push(e),
            Ok(lines) => {
                let under = |f: &str| {
                    lines
                        .iter()
                        .any(|c| crate::plan::under(f, c.trim_end_matches('/')))
                };
                // python is a link in nixpkgs: its real path must be shared too, as the guest store holds it
                let real_py = cfg.guest_python.as_deref().filter(|_| files).and_then(|p| {
                    let store = cfg.guest_store.as_deref()?.trim_end_matches('/');
                    let real = std::fs::canonicalize(guest_path(cfg, p, true)).ok()?;
                    let store = std::fs::canonicalize(store).ok()?;
                    let rest = real.strip_prefix(&store).ok()?;
                    Some(format!("/nix/store/{}", rest.display()))
                });
                for (key, f) in [
                    ("guestPython", cfg.guest_python.clone()),
                    ("guestPython's real path", real_py),
                    ("shim", cfg.shim.clone()),
                ] {
                    if let Some(f) = f {
                        let g = format!("{key} {f} is not under a path of shimClosure");
                        if !under(&f) && !out.contains(&g) {
                            out.push(g);
                        }
                    }
                }
            }
        }
    }
    out.extend(relay_gaps_on(cfg, files, true));
    out.dedup();
    out
}

/// Each KEY named; with FILES, each a file (closure files are read where they are used).
fn host_files(keys: &[(&str, &Option<String>)], files: bool) -> Vec<String> {
    let mut out = vec![];
    for (key, v) in keys {
        match v {
            None => out.push(format!("no {key}")),
            Some(f) if files && !key.ends_with("Closure") && !is_file(f) => {
                out.push(format!("{key} {f} is not a file"));
            }
            Some(_) => {}
        }
    }
    out
}

fn is_file(f: &str) -> bool {
    std::path::Path::new(f).is_file()
}

/// A regular file at its own real path: no link on the way.
fn real_file(f: &str) -> bool {
    std::fs::symlink_metadata(f).is_ok_and(|m| m.is_file())
        && std::fs::canonicalize(f).is_ok_and(|r| r.as_os_str() == f)
}

/// The config's network and relay programs for the plan, their closures' lines (one that can't be read: none, its
/// gap said) and the gaps; FILES as [`net_gaps`].
pub fn net_tools(cfg: &Config, files: bool) -> crate::plan::NetTools {
    net_tools_on(cfg, files, MACOS)
}

/// [`net_tools`] for MACOS or Linux.
pub fn net_tools_on(cfg: &Config, files: bool, macos: bool) -> crate::plan::NetTools {
    let lines = |f: &Option<String>, what: &str| {
        f.as_deref()
            .and_then(|f| crate::config::closure_lines(f, what).ok())
            .unwrap_or_default()
    };
    crate::plan::NetTools {
        guest_python: cfg.guest_python.clone(),
        python: cfg.python.clone(),
        proxy: cfg.proxy.clone(),
        broker: cfg.broker.clone(),
        shim: cfg.shim.clone(),
        socat: cfg.socat.clone(),
        setpriv: cfg.setpriv.clone(),
        net_closure: lines(&cfg.net_closure, "net"),
        shim_closure: lines(&cfg.shim_closure, "shim"),
        net_gaps: net_gaps_on(cfg, files, macos),
        broker_gaps: broker_gaps_on(cfg, files, macos),
        relay_gaps: relay_gaps_on(cfg, files, macos),
    }
}

/// The guarantees a host whose checks all passed proves: [`GUARANTEES`], and `private-proxy` when the config's
/// proxy programs are there.
pub fn guarantees(cfg: &Config) -> Vec<&'static str> {
    guarantees_on(cfg, MACOS)
}

/// [`guarantees`] for MACOS or Linux.
pub fn guarantees_on(cfg: &Config, macos: bool) -> Vec<&'static str> {
    let mut g = base(macos).to_vec();
    if net_gaps_on(cfg, true, macos).is_empty() {
        g.push("private-proxy");
    }
    g
}

/// msb's `--version` (`msb 0.8.5`) against the pinned version.
pub fn version_gap(want: &str, out: &str) -> Option<String> {
    let have = out.split_whitespace().last().unwrap_or_default();
    (have != want).then(|| {
        if have.is_empty() {
            format!("msb printed no version (the pinned is {want})")
        } else {
            format!("msb {have} is not the pinned {want}")
        }
    })
}

/// KVM's device: a character device, misc 10:232, that opens read-write.
#[cfg_attr(target_os = "macos", allow(dead_code))] // Linux's probe's
pub fn kvm_gap(path: &str) -> Option<String> {
    let need = "the msb backend needs KVM (the kvm group)";
    let m = match std::fs::metadata(path) {
        Ok(m) => m,
        Err(e) => return Some(format!("{path}: {}: {need}", plain(&e))),
    };
    if !m.file_type().is_char_device() || !is_kvm(m.rdev()) {
        return Some(format!("{path} is not KVM's device (10:232): {need}"));
    }
    match std::fs::OpenOptions::new().read(true).write(true).open(path) {
        Ok(_) => None,
        Err(e) => Some(format!(
            "{path}: can't open it read-write ({}): {need}",
            plain(&e)
        )),
    }
}

/// Misc 10:232, KVM's device number.
#[cfg(target_os = "linux")]
fn is_kvm(dev: u64) -> bool {
    (rustix::fs::major(dev), rustix::fs::minor(dev)) == (10, 232)
}

/// KVM is Linux's: no device elsewhere is its.
#[cfg(not(target_os = "linux"))]
#[cfg_attr(target_os = "macos", allow(dead_code))]
fn is_kvm(_dev: u64) -> bool {
    false
}

/// An io error's words without its code: "Permission denied".
#[cfg_attr(target_os = "macos", allow(dead_code))]
fn plain(e: &std::io::Error) -> String {
    let s = e.to_string();
    s.split(" (os error").next().unwrap_or(&s).to_string()
}

/// What clone mode, this slice's only mode, needs of the config.
pub const CLONE_TOOLS: &str = "python, pins, msblook, git, tar, mount and guestClosure";

/// The same on macOS, where git and tar are the host's and the guest's are named apart, in the guest store.
pub const CLONE_TOOLS_MACOS: &str =
    "python, pins, msblook, git, tar, mount, guestGit, guestTar, guestClosure and guestStore";

/// [`CLONE_TOOLS`] on this OS.
#[must_use]
pub fn clone_tools_text() -> &'static str {
    if MACOS { CLONE_TOOLS_MACOS } else { CLONE_TOOLS }
}

/// The clone's programs are named and each is a file (`guestClosure` a file of store paths); on macOS the guest's
/// (mount, guestGit, guestTar) files in the guest store, a folder.
pub fn clone_tools(cfg: &Config) -> bool {
    clone_tools_on(cfg, MACOS)
}

/// [`clone_tools`] for MACOS or Linux.
pub fn clone_tools_on(cfg: &Config, macos: bool) -> bool {
    let file = |v: &Option<String>| v.as_deref().is_some_and(|f| std::path::Path::new(f).is_file());
    let host = [
        &cfg.python,
        &cfg.pins,
        &cfg.msblook,
        &cfg.git,
        &cfg.tar,
        &cfg.guest_closure,
    ]
    .into_iter()
    .all(file);
    if !macos {
        return host && file(&cfg.mount);
    }
    let in_guest = |v: &Option<String>| {
        v.as_deref()
            .is_some_and(|f| std::path::Path::new(&guest_path(cfg, f, true)).is_file())
    };
    host && cfg.guest_store.as_deref().is_some_and(|s| {
        pot_backend::files::is_real_dir(std::path::Path::new(s)) || std::path::Path::new(s).is_dir()
    }) && [&cfg.mount, &cfg.guest_git, &cfg.guest_tar]
        .into_iter()
        .all(in_guest)
}

/// Run PROGRAM ARGS with an empty environment but `HOME` and `MSB_HOME`, a private folder of its own (removed after);
/// its stdout, or why it failed.
fn quiet(argv: &[String]) -> Result<String, String> {
    let dir = crate::private_dir("probe")?;
    let out = std::process::Command::new(&argv[0])
        .args(&argv[1..])
        .env_clear()
        .env("HOME", &dir)
        .env("MSB_HOME", &dir)
        .stdin(std::process::Stdio::null())
        .output();
    let _ = pot_backend::files::remove_tree(&dir);
    let out = out.map_err(|e| format!("can't run {}: {e}", argv[0]))?;
    if !out.status.success() {
        let why = String::from_utf8_lossy(&out.stderr);
        return Err(why
            .lines()
            .find(|l| !l.trim().is_empty())
            .unwrap_or("no message")
            .to_string());
    }
    Ok(String::from_utf8_lossy(&out.stdout).into_owned())
}

/// msb's signature, as `codesign -dv --entitlements - --xml MSB` says it (its stderr, then its stdout), against the
/// pinned signing identifier WANT (lead decision 1): the identifier, and the hypervisor entitlement, without which
/// msb can't run a VM (a re-signed copy loses it).
#[must_use]
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // macOS's probe's
pub fn signing_gap(want: &str, stderr: &str, stdout: &str) -> Option<String> {
    let id = stderr
        .lines()
        .find_map(|l| l.strip_prefix("Identifier="))
        .unwrap_or_default()
        .trim();
    if id != want {
        return Some(if id.is_empty() {
            format!(
                "msb has no code signature that codesign can read (the pinned build's identifier is {want})"
            )
        } else {
            format!("msb's signing identifier is {id}, not the pinned {want}")
        });
    }
    let compact: String = stdout.split_whitespace().collect();
    (!compact.contains("<key>com.apple.security.hypervisor</key><true/>")).then(|| {
        "msb has no com.apple.security.hypervisor entitlement: the msb backend runs the pinned build as it is signed"
            .to_string()
    })
}

/// `sysctl -n kern.hv_support`: 1 where Hypervisor.framework can run VMs.
#[must_use]
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // macOS's probe's
pub fn hv_gap(out: &str) -> Option<String> {
    (out.trim() != "1").then(|| {
        "this Mac has no Hypervisor.framework support (sysctl kern.hv_support is not 1): the msb backend needs it".into()
    })
}

/// A program's stdout and stderr, with an empty environment, stdin null.
#[cfg(target_os = "macos")]
fn plain_output(argv: &[&str]) -> Result<(String, String), String> {
    let out = std::process::Command::new(argv[0])
        .args(&argv[1..])
        .env_clear()
        .env("LC_ALL", "C")
        .stdin(std::process::Stdio::null())
        .output()
        .map_err(|e| format!("can't run {}: {e}", argv[0]))?;
    Ok((
        String::from_utf8_lossy(&out.stdout).into_owned(),
        String::from_utf8_lossy(&out.stderr).into_owned(),
    ))
}

/// macOS's probe (Apple silicon; design §10, lead decisions 1, 3 and 4): msb and sandbox-exec named, the pinned
/// version, its signature, Hypervisor.framework, msb under the backend's Seatbelt profile, the clone's tools and the
/// short folder. It lists [`MACOS_GUARANTEES`], and `private-proxy` with the network's programs.
#[cfg(target_os = "macos")]
fn probe_macos(cfg: &Config) -> Result<Vec<&'static str>, String> {
    if !cfg!(target_arch = "aarch64") {
        return Err("the msb backend runs on Linux and Apple-silicon macOS only in this release".into());
    }
    let msb = cfg.msb()?;
    let sandbox = cfg.sandbox_exec()?;
    cfg.limits()?;
    let want = cfg
        .msb_version
        .as_deref()
        .ok_or("the backend's --config names no msbVersion (the pinned msb's)")?;
    let out = quiet(&[msb.to_string(), "--version".into()]).map_err(|e| format!("msb --version: {e}"))?;
    if let Some(g) = version_gap(want, &out) {
        return Err(g);
    }
    let id = cfg
        .msb_signing_id
        .as_deref()
        .ok_or("the backend's --config names no msbSigningId (the pinned msb's signing identifier)")?;
    let (stdout, stderr) = plain_output(&["/usr/bin/codesign", "-dv", "--entitlements", "-", "--xml", msb])?;
    if let Some(g) = signing_gap(id, &stderr, &stdout) {
        return Err(g);
    }
    let (hv, _) = plain_output(&["/usr/sbin/sysctl", "-n", "kern.hv_support"])?;
    if let Some(g) = hv_gap(&hv) {
        return Err(g);
    }
    // the pinned msb, under the profile that wraps every msb process
    let dir = crate::private_dir("probe")?;
    let under = crate::jail::probe_seatbelt(cfg, msb, sandbox, &dir);
    let _ = pot_backend::files::remove_tree(&dir);
    match under {
        Ok(out) if version_gap(want, &out).is_none() => {}
        Ok(_) => return Err("msb under Seatbelt printed another version".into()),
        Err(e) => {
            return Err(format!(
                "sandbox-exec ({sandbox}) can't run msb under the backend's Seatbelt profile here: {e}"
            ));
        }
    }
    if !clone_tools(cfg) {
        return Err(format!(
            "the backend's --config names no {CLONE_TOOLS_MACOS}: clone mode, this slice's only mode"
        ));
    }
    let short = cfg.short_dir()?;
    if let Some(g) = crate::darwin::too_long(
        &short,
        &crate::vsock::PORTS.iter().map(|p| p.sock).collect::<Vec<_>>(),
    ) {
        return Err(g);
    }
    if short.symlink_metadata().is_ok() {
        crate::darwin::check_dir(&short)?;
    }
    Ok(guarantees(cfg))
}

/// The guarantees, or why this host proves none.
pub fn probe(cfg: &Config) -> Result<Vec<&'static str>, String> {
    #[cfg(target_os = "macos")]
    return probe_macos(cfg);
    #[cfg(not(target_os = "macos"))]
    probe_linux(cfg)
}

#[cfg(not(target_os = "macos"))]
fn probe_linux(cfg: &Config) -> Result<Vec<&'static str>, String> {
    if !cfg!(target_os = "linux") {
        return Err("the msb backend runs on Linux only in this release".into());
    }
    let msb = cfg.msb()?;
    let bwrap = cfg.bwrap()?;
    // the VM's limits, as prepare reads them: a bad one is this host's gap now, not every run's
    cfg.limits()?;
    let want = cfg
        .msb_version
        .as_deref()
        .ok_or("the backend's --config names no msbVersion (the pinned msb's)")?;
    let out = quiet(&[msb.to_string(), "--version".into()]).map_err(|e| format!("msb --version: {e}"))?;
    if let Some(g) = version_gap(want, &out) {
        return Err(g);
    }
    if let Some(g) = kvm_gap(cfg.kvm()) {
        return Err(g);
    }
    // the pinned msb, under the bubblewrap that wraps every msb process (no home: --version touches none)
    let c = crate::confine::Confine::new(cfg).map_err(|e| format!("msb's confinement: {e}"))?;
    let argv = c.argv(None, None, &crate::confine::Shape::Plain, &["--version".into()]);
    match quiet(&argv) {
        Ok(out) if version_gap(want, &out).is_none() => {}
        Ok(_) => return Err("msb under bubblewrap printed another version".into()),
        Err(e) => {
            return Err(format!(
                "bubblewrap ({bwrap}) can't run msb in its confinement here (a user namespace, no network): {e}"
            ));
        }
    }
    if !clone_tools(cfg) {
        return Err(format!(
            "the backend's --config names no {CLONE_TOOLS}: clone mode, this slice's only mode"
        ));
    }
    Ok(guarantees(cfg))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A limit the config gets wrong is said by probe, before anything runs.
    #[cfg(target_os = "linux")]
    #[test]
    fn probe_reads_the_limits() {
        let me = std::env::current_exe().unwrap().display().to_string();
        let c = Config {
            msb: Some(me.clone()),
            bwrap: Some(me),
            memory: Some("4Q".into()),
            ..Config::default()
        };
        assert_eq!(
            probe(&c).unwrap_err(),
            Config {
                memory: Some("4Q".into()),
                ..Config::default()
            }
            .limits()
            .unwrap_err()
        );
    }

    /// Off Linux and macOS, probe refuses before it reads the config.
    #[cfg(not(any(target_os = "linux", target_os = "macos")))]
    #[test]
    fn probe_refuses_off_linux() {
        let c = Config {
            memory: Some("4Q".into()),
            ..Config::default()
        };
        assert_eq!(
            probe(&c).unwrap_err(),
            "the msb backend runs on Linux only in this release"
        );
    }

    /// macOS: a limit the config gets wrong is said by probe before anything runs; before that, msb and sandbox-exec
    /// are named, absolute files.
    #[cfg(target_os = "macos")]
    #[test]
    fn macos_probe_reads_the_programs_then_the_limits() {
        let me = std::env::current_exe().unwrap().display().to_string();
        let bad = Config {
            memory: Some("4Q".into()),
            ..Config::default()
        };
        assert!(probe(&bad).unwrap_err().contains("names no msb program"));
        let no_sandbox = Config {
            msb: Some(me.clone()),
            ..bad.clone()
        };
        assert!(
            probe(&no_sandbox)
                .unwrap_err()
                .contains("names no sandboxExec program")
        );
        let c = Config {
            msb: Some(me),
            sandbox_exec: Some("/usr/bin/sandbox-exec".into()),
            ..bad.clone()
        };
        assert_eq!(probe(&c).unwrap_err(), bad.limits().unwrap_err());
    }

    #[test]
    fn the_version_must_be_the_pinned_one() {
        assert_eq!(version_gap("0.8.5", "msb 0.8.5\n"), None);
        assert_eq!(
            version_gap("0.8.5", "msb 0.8.4\n").unwrap(),
            "msb 0.8.4 is not the pinned 0.8.5"
        );
        assert_eq!(
            version_gap("0.8.5", "").unwrap(),
            "msb printed no version (the pinned is 0.8.5)"
        );
    }

    #[test]
    fn kvm_is_its_character_device() {
        let f = std::env::temp_dir().join(format!("pot-msb-kvm-{}", std::process::id()));
        std::fs::write(&f, "").unwrap();
        let p = f.to_string_lossy();
        assert_eq!(
            kvm_gap(&p).unwrap(),
            format!("{p} is not KVM's device (10:232): the msb backend needs KVM (the kvm group)")
        );
        std::fs::remove_file(&f).unwrap();
        assert_eq!(
            kvm_gap(&p).unwrap(),
            format!("{p}: No such file or directory: the msb backend needs KVM (the kvm group)")
        );
        // /dev/null: a character device, but not KVM's
        assert!(
            kvm_gap("/dev/null")
                .unwrap()
                .starts_with("/dev/null is not KVM's device")
        );
    }

    #[test]
    fn every_guarantee_is_one_policy_1_knows_and_none_is_claimed_it_lacks() {
        for g in GUARANTEES {
            assert!(pot_backend::policy::GUARANTEES.contains(g), "{g}");
        }
        for g in KNOWN {
            assert!(pot_backend::policy::GUARANTEES.contains(g), "{g}");
        }
        for never in [
            "in-place",
            "protected-as-mounts",
            "private-proxy",
            "root-files",
            "resource-limits",
            "nest",
        ] {
            assert!(!GUARANTEES.contains(&never), "{never}");
        }
        for never in [
            "in-place",
            "protected-as-mounts",
            "root-files",
            "resource-limits",
            "nest",
        ] {
            assert!(!KNOWN.contains(&never), "{never}");
        }
        assert_eq!(KNOWN.len(), GUARANTEES.len() + 1);
    }

    /// A folder of stand-ins: a real socat under the net closure, a link to it, python (a link, as nixpkgs' is),
    /// proxy, broker, shim and setpriv; the closure files list the folders.
    fn tools(name: &str) -> (std::path::PathBuf, Config) {
        let d = std::env::temp_dir().join(format!("pot-msb-probe-{name}-{}", std::process::id()));
        let _ = pot_backend::files::remove_tree(&d);
        for sub in ["net/bin", "py/bin", "pot", "ul/bin"] {
            std::fs::create_dir_all(d.join(sub)).unwrap();
        }
        let d = std::fs::canonicalize(&d).unwrap();
        for f in [
            "net/bin/socat1",
            "py/bin/python3.12",
            "pot/proxy.py",
            "pot/broker.py",
            "pot/shim.py",
            "ul/bin/setpriv",
        ] {
            std::fs::write(d.join(f), "").unwrap();
        }
        std::os::unix::fs::symlink("socat1", d.join("net/bin/socat")).unwrap();
        std::os::unix::fs::symlink("python3.12", d.join("py/bin/python3")).unwrap();
        std::fs::write(d.join("net.txt"), format!("{}\n", d.join("net").display())).unwrap();
        std::fs::write(
            d.join("shim.txt"),
            format!("{}\n{}\n", d.join("py").display(), d.join("pot").display()),
        )
        .unwrap();
        let s = |f: &str| Some(d.join(f).to_string_lossy().into_owned());
        let c = Config {
            python: s("py/bin/python3"),
            proxy: s("pot/proxy.py"),
            broker: s("pot/broker.py"),
            shim: s("pot/shim.py"),
            socat: s("net/bin/socat1"),
            setpriv: s("ul/bin/setpriv"),
            net_closure: s("net.txt"),
            shim_closure: s("shim.txt"),
            ..Config::default()
        };
        (d, c)
    }

    /// Design §2: private-proxy is listed when the network's programs are there, and never with socat a link or not
    /// under netClosure, or netClosure missing.
    #[test]
    fn private_proxy_needs_the_proxy_programs() {
        let (d, c) = tools("net");
        assert_eq!(net_gaps_on(&c, true, false), Vec::<String>::new());
        assert_eq!(broker_gaps_on(&c, true, false), Vec::<String>::new());
        assert!(guarantees_on(&c, false).contains(&"private-proxy"));
        let link = Config {
            socat: Some(d.join("net/bin/socat").to_string_lossy().into_owned()),
            ..c.clone()
        };
        assert_eq!(
            net_gaps_on(&link, true, false),
            [format!(
                "socat {}/net/bin/socat is not a real file (no link)",
                d.display()
            )]
        );
        assert!(!guarantees_on(&link, false).contains(&"private-proxy"));
        // not under netClosure: told by the config alone (prepare --print)
        let elsewhere = Config {
            socat: Some(d.join("pot/proxy.py").to_string_lossy().into_owned()),
            ..c.clone()
        };
        assert_eq!(
            net_gaps_on(&elsewhere, false, false),
            [format!(
                "socat {}/pot/proxy.py is not under a path of netClosure",
                d.display()
            )]
        );
        let none = Config {
            net_closure: None,
            proxy: None,
            ..c.clone()
        };
        assert_eq!(net_gaps_on(&none, true, false), ["no proxy", "no netClosure"]);
        assert_eq!(guarantees_on(&none, false), GUARANTEES);
        let missing = Config {
            net_closure: Some(d.join("gone.txt").to_string_lossy().into_owned()),
            ..c.clone()
        };
        assert!(
            net_gaps_on(&missing, true, false)[0].starts_with("can't read the net closure"),
            "{:?}",
            net_gaps_on(&missing, true, false)
        );
        // a file that is not there: only with FILES
        std::fs::remove_file(d.join("pot/proxy.py")).unwrap();
        assert_eq!(net_gaps_on(&c, false, false), Vec::<String>::new());
        assert_eq!(
            net_gaps_on(&c, true, false),
            [format!("proxy {}/pot/proxy.py is not a file", d.display())]
        );
        pot_backend::files::remove_tree(&d).unwrap();
    }

    /// Lead decisions 1 and 3: the pinned signing identifier and the hypervisor entitlement; Hypervisor.framework;
    /// macOS lists no closure-store, and a policy proving it is refused there.
    #[test]
    fn macos_signature_hypervisor_and_guarantees() {
        let id = "msb-55554944e6c7309cd30536eaadec7def3171b8a4";
        let err = format!("Executable=/nix/store/m/bin/msb\nIdentifier={id}\nFormat=Mach-O thin (arm64)\n");
        let ents = "<?xml version=\"1.0\"?><plist version=\"1.0\"><dict>\
            <key>com.apple.security.cs.disable-library-validation</key><true/>\
            <key>com.apple.security.hypervisor</key>\n  <true/></dict></plist>";
        assert_eq!(signing_gap(id, &err, ents), None);
        assert_eq!(
            signing_gap(id, "Identifier=msb-0\n", ents).unwrap(),
            format!("msb's signing identifier is msb-0, not the pinned {id}")
        );
        assert!(
            signing_gap(id, "code object is not signed at all\n", "")
                .unwrap()
                .contains("no code signature")
        );
        assert_eq!(
            signing_gap(id, &err, "<plist><dict></dict></plist>").unwrap(),
            "msb has no com.apple.security.hypervisor entitlement: the msb backend runs the pinned build as it is signed"
        );
        assert_eq!(hv_gap("1\n"), None);
        assert!(hv_gap("0\n").unwrap().contains("no Hypervisor.framework support"));
        assert!(hv_gap("").is_some());
        assert_eq!(base(false), GUARANTEES);
        assert_eq!(base(true), MACOS_GUARANTEES);
        assert!(!MACOS_GUARANTEES.contains(&"closure-store"));
        assert!(known(false).contains(&"closure-store"));
        assert!(!known(true).contains(&"closure-store") && known(true).contains(&"private-proxy"));
        assert_eq!(
            GUARANTEES
                .iter()
                .filter(|g| !MACOS_GUARANTEES.contains(g))
                .collect::<Vec<_>>(),
            [&"closure-store"]
        );
    }

    /// macOS's network and broker programs: socat, guestPython and shim.py the guest's, found in the guest store; no
    /// setpriv; python and the proxy and broker the host's. The clone's guest tools are in the guest store too.
    #[test]
    fn macos_programs_are_found_by_side() {
        let (d, c) = tools("mac");
        // the guest store: a copy of the guest's paths (net/, py/, pot/), under its own folder
        let store = d.join("gstore");
        std::fs::create_dir_all(store.join("n-socat/bin")).unwrap();
        std::fs::create_dir_all(store.join("p-python/bin")).unwrap();
        std::fs::create_dir_all(store.join("q-pot")).unwrap();
        std::fs::create_dir_all(store.join("u-ul/bin")).unwrap();
        std::fs::create_dir_all(store.join("g-git/bin")).unwrap();
        std::fs::create_dir_all(store.join("t-tar/bin")).unwrap();
        for f in [
            "n-socat/bin/socat",
            "p-python/bin/python3.13",
            "q-pot/shim.py",
            "u-ul/bin/mount",
            "g-git/bin/git",
            "t-tar/bin/tar",
        ] {
            std::fs::write(store.join(f), "").unwrap();
        }
        std::os::unix::fs::symlink("python3.13", store.join("p-python/bin/python3")).unwrap();
        std::fs::write(d.join("gnet.txt"), "/nix/store/n-socat\n").unwrap();
        std::fs::write(d.join("gshim.txt"), "/nix/store/p-python\n/nix/store/q-pot\n").unwrap();
        let s = |f: &str| Some(d.join(f).to_string_lossy().into_owned());
        let g = |f: &str| Some(format!("/nix/store/{f}"));
        let mac = Config {
            setpriv: None,
            socat: g("n-socat/bin/socat"),
            shim: g("q-pot/shim.py"),
            guest_python: g("p-python/bin/python3"),
            net_closure: s("gnet.txt"),
            shim_closure: s("gshim.txt"),
            guest_store: Some(store.to_string_lossy().into_owned()),
            ..c.clone()
        };
        assert_eq!(net_gaps_on(&mac, true, true), Vec::<String>::new());
        assert_eq!(broker_gaps_on(&mac, true, true), Vec::<String>::new());
        assert!(guarantees_on(&mac, true).contains(&"private-proxy"));
        assert!(!guarantees_on(&mac, true).contains(&"closure-store"));
        assert_eq!(
            guest_path(&mac, "/nix/store/n-socat/bin/socat", true),
            format!("{}/n-socat/bin/socat", store.display())
        );
        assert_eq!(
            guest_path(&mac, "/nix/store/n-socat/bin/socat", false),
            "/nix/store/n-socat/bin/socat"
        );
        // not in the guest store
        let missing = Config {
            shim: g("q-pot/gone.py"),
            ..mac.clone()
        };
        assert_eq!(
            broker_gaps_on(&missing, true, true),
            ["shim /nix/store/q-pot/gone.py is not a file in the guest store"]
        );
        let none = Config {
            guest_python: None,
            shim: None,
            socat: None,
            ..mac.clone()
        };
        assert_eq!(
            broker_gaps_on(&none, false, true),
            ["no guestPython", "no shim", "no socat"]
        );
        assert_eq!(net_gaps_on(&none, false, true), ["no socat"]);
        // the clone's tools: the host's files, the guest's in the guest store
        std::fs::write(d.join("gclosure.txt"), "/nix/store/g-git\n").unwrap();
        let clone = Config {
            pins: s("pot/proxy.py"),
            msblook: s("pot/proxy.py"),
            git: s("pot/proxy.py"),
            tar: s("pot/proxy.py"),
            guest_closure: s("gclosure.txt"),
            mount: g("u-ul/bin/mount"),
            guest_git: g("g-git/bin/git"),
            guest_tar: g("t-tar/bin/tar"),
            ..mac.clone()
        };
        assert!(clone_tools_on(&clone, true));
        assert!(
            !clone_tools_on(&clone, false),
            "the guest's mount is no host file"
        );
        assert!(!clone_tools_on(
            &Config {
                guest_tar: g("t-tar/bin/gone"),
                ..clone.clone()
            },
            true
        ));
        assert!(!clone_tools_on(
            &Config {
                guest_store: None,
                ..clone.clone()
            },
            true
        ));
        pot_backend::files::remove_tree(&d).unwrap();
    }

    /// The shims run in the guest: python, its real path and shim.py under shimClosure.
    #[test]
    fn the_broker_needs_the_shims_under_their_closure() {
        let (d, c) = tools("broker");
        std::fs::write(d.join("shim.txt"), format!("{}\n", d.join("pot").display())).unwrap();
        let py = d.join("py/bin/python3");
        assert_eq!(
            broker_gaps_on(&c, true, false),
            [
                format!("python {} is not under a path of shimClosure", py.display()),
                format!(
                    "python's real path {}/py/bin/python3.12 is not under a path of shimClosure",
                    d.display()
                ),
            ]
        );
        let none = Config {
            broker: None,
            shim_closure: None,
            socat: None,
            ..c.clone()
        };
        assert_eq!(
            broker_gaps_on(&none, false, false),
            ["no broker", "no shimClosure", "no socat"]
        );
        pot_backend::files::remove_tree(&d).unwrap();
    }
}
