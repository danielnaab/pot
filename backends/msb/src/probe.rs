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
/// `protected-as-mounts` (the pins are the guest's mounts, not the host's), `private-proxy` (it is offline),
/// `root-files`, `resource-limits` (the VM's limits are msb's, outside pot's scope) or `nest`.
pub const GUARANTEES: &[&str] = &[
    "separate-kernel",
    "own-netns",
    "own-pidns",
    "no-tiocsti",
    "local-listen",
    "same-path-clone",
    "closure-store",
];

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
    let dev = m.rdev();
    let (major, minor) = (rustix::fs::major(dev), rustix::fs::minor(dev));
    if !m.file_type().is_char_device() || (major, minor) != (10, 232) {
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
    Ok(GUARANTEES.to_vec())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A limit the config gets wrong is said by probe, before anything runs.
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
    }
}
