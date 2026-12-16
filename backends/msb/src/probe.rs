//! `probe`: what this host's KVM and the pinned msb prove. It boots no VM (about 2 s on every run): `separate-kernel`
//! rests here on KVM being usable and the pinned msb running under its confinement, and every run proves it again in
//! the guest before its command starts (the guest's `boot_id` differs from the host's, its kernel is `guestKernel`).
//!
//! The checks run in a fixed order, each with its own message, so the transcripts fail the same way everywhere; the
//! pure parts ([`version_gap`], [`kvm_gap`]) are unit-tested.

use std::os::unix::fs::{FileTypeExt, MetadataExt};

use crate::config::Config;
use crate::confine;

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
pub fn relay_gaps(cfg: &Config, files: bool) -> Vec<String> {
    let mut out = vec![];
    for (key, v) in [
        ("socat", &cfg.socat),
        ("setpriv", &cfg.setpriv),
        ("netClosure", &cfg.net_closure),
    ] {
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
        if files && !real_file(socat) {
            out.push(format!("socat {socat} is not a real file (no link)"));
        }
    }
    if let Some(sp) = cfg.setpriv.as_deref().filter(|_| files) {
        if !is_file(sp) {
            out.push(format!("setpriv {sp} is not a file"));
        }
    }
    out
}

/// The network's programs (design §2, the container's `net_gaps`): python and proxy.py run on the host, and every
/// route's ([`relay_gaps`]). Empty: probe lists `private-proxy`, and prepare carries out network reach. Probe and
/// prepare share it; `prepare --print` reads only the config (FILES false).
pub fn net_gaps(cfg: &Config, files: bool) -> Vec<String> {
    let mut out = host_files(&[("python", &cfg.python), ("proxy", &cfg.proxy)], files);
    out.extend(relay_gaps(cfg, files));
    out
}

/// The broker's and the shims' programs (status.relay, git.fetch): python and broker.py run on the host; the shims run
/// python and shim.py in the guest, so each, and python's real path, must be under a path of `shimClosure`, which the
/// guest's store then shares; and every route's ([`relay_gaps`]).
pub fn broker_gaps(cfg: &Config, files: bool) -> Vec<String> {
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
    out.extend(relay_gaps(cfg, files));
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
    let lines = |f: &Option<String>, what: &str| {
        f.as_deref()
            .and_then(|f| crate::config::closure_lines(f, what).ok())
            .unwrap_or_default()
    };
    crate::plan::NetTools {
        python: cfg.python.clone(),
        proxy: cfg.proxy.clone(),
        broker: cfg.broker.clone(),
        shim: cfg.shim.clone(),
        socat: cfg.socat.clone(),
        setpriv: cfg.setpriv.clone(),
        net_closure: lines(&cfg.net_closure, "net"),
        shim_closure: lines(&cfg.shim_closure, "shim"),
        net_gaps: net_gaps(cfg, files),
        broker_gaps: broker_gaps(cfg, files),
        relay_gaps: relay_gaps(cfg, files),
    }
}

/// The guarantees a host whose checks all passed proves: [`GUARANTEES`], and `private-proxy` when the config's
/// proxy programs are there.
pub fn guarantees(cfg: &Config) -> Vec<&'static str> {
    let mut g = GUARANTEES.to_vec();
    if net_gaps(cfg, true).is_empty() {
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
fn is_kvm(_dev: u64) -> bool {
    false
}

/// An io error's words without its code: "Permission denied".
fn plain(e: &std::io::Error) -> String {
    let s = e.to_string();
    s.split(" (os error").next().unwrap_or(&s).to_string()
}

/// What clone mode, this slice's only mode, needs of the config.
pub const CLONE_TOOLS: &str = "python, pins, msblook, git, tar, mount and guestClosure";

/// The clone's programs are named and each is a file (`guestClosure` a file of store paths).
pub fn clone_tools(cfg: &Config) -> bool {
    let file = |v: &Option<String>| v.as_deref().is_some_and(|f| std::path::Path::new(f).is_file());
    [
        &cfg.python,
        &cfg.pins,
        &cfg.msblook,
        &cfg.git,
        &cfg.tar,
        &cfg.mount,
        &cfg.guest_closure,
    ]
    .into_iter()
    .all(file)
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

/// The guarantees, or why this host proves none.
pub fn probe(cfg: &Config) -> Result<Vec<&'static str>, String> {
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
    let c = confine::Confine::new(cfg).map_err(|e| format!("msb's confinement: {e}"))?;
    let argv = c.argv(None, None, &confine::Shape::Plain, &["--version".into()]);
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

    /// Off Linux, probe refuses before it reads the config: this release's msb backend is Linux's.
    #[cfg(not(target_os = "linux"))]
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
        assert_eq!(net_gaps(&c, true), Vec::<String>::new());
        assert_eq!(broker_gaps(&c, true), Vec::<String>::new());
        assert!(guarantees(&c).contains(&"private-proxy"));
        let link = Config {
            socat: Some(d.join("net/bin/socat").to_string_lossy().into_owned()),
            ..c.clone()
        };
        assert_eq!(
            net_gaps(&link, true),
            [format!(
                "socat {}/net/bin/socat is not a real file (no link)",
                d.display()
            )]
        );
        assert!(!guarantees(&link).contains(&"private-proxy"));
        // not under netClosure: told by the config alone (prepare --print)
        let elsewhere = Config {
            socat: Some(d.join("pot/proxy.py").to_string_lossy().into_owned()),
            ..c.clone()
        };
        assert_eq!(
            net_gaps(&elsewhere, false),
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
        assert_eq!(net_gaps(&none, true), ["no proxy", "no netClosure"]);
        assert_eq!(guarantees(&none), GUARANTEES);
        let missing = Config {
            net_closure: Some(d.join("gone.txt").to_string_lossy().into_owned()),
            ..c.clone()
        };
        assert!(
            net_gaps(&missing, true)[0].starts_with("can't read the net closure"),
            "{:?}",
            net_gaps(&missing, true)
        );
        // a file that is not there: only with FILES
        std::fs::remove_file(d.join("pot/proxy.py")).unwrap();
        assert_eq!(net_gaps(&c, false), Vec::<String>::new());
        assert_eq!(
            net_gaps(&c, true),
            [format!("proxy {}/pot/proxy.py is not a file", d.display())]
        );
        pot_backend::files::remove_tree(&d).unwrap();
    }

    /// The shims run in the guest: python, its real path and shim.py under shimClosure.
    #[test]
    fn the_broker_needs_the_shims_under_their_closure() {
        let (d, c) = tools("broker");
        std::fs::write(d.join("shim.txt"), format!("{}\n", d.join("pot").display())).unwrap();
        let py = d.join("py/bin/python3");
        assert_eq!(
            broker_gaps(&c, true),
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
            broker_gaps(&none, false),
            ["no broker", "no shimClosure", "no socat"]
        );
        pot_backend::files::remove_tree(&d).unwrap();
    }
}
