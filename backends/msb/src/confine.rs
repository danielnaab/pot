//! The bubblewrap around every msb process (design §5, lead decision 5): msb's host side (its VMM, virtiofs server,
//! DNS forwarder and port-80 filter, all in the `msb machine` process) sees only its closure, the CA bundle it loads,
//! KVM, the run's own `msb/home` (its `MSB_HOME`) and, for `create` and `start`, the store paths it shares into the
//! guest. No home of the caller's, no run folder beyond `msb/home`, no workspace, no `/etc` (so neither
//! `/etc/microsandbox/managed.json` nor the host's resolver), and no network: the seed and the bundles travel over
//! msb's stdio.

use std::path::Path;

use crate::config::{Config, closure_lines};

/// Where the run's `MSB_HOME` is inside every bubblewrap: one short, fixed path, so msb's socket paths are the same in
/// every invocation (the machine made in `create`'s is reached from `exec`'s).
pub const HOME: &str = "/pot-msb/home";
/// Where `load` sees the image archive.
pub const IMAGE: &str = "/pot-msb/image.tar";
/// Where `create` and `start` see the store paths they share into the guest as its `/nix/store`.
pub const STORE: &str = "/pot-store";

/// What one msb invocation needs beyond the common confinement.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Shape {
    /// `--version`, `stop`, `rm`, `ls`.
    Plain,
    /// `load`: the image archive, read-only.
    Load(String),
    /// `create`, `start`: the guest's store, each path read-only under [`STORE`]; the machine outlives this process.
    Boot(Vec<String>),
    /// `exec`; with `tty`, msb's client keeps the caller's terminal session (its window size), else a session of its
    /// own.
    Exec { tty: bool },
}

#[derive(Debug, Clone)]
pub struct Confine {
    pub bwrap: String,
    pub msb: String,
    pub closure: Vec<String>,
    pub cacert: String,
    pub kvm: String,
}

impl Confine {
    pub fn new(cfg: &Config) -> Result<Self, String> {
        let closure = match &cfg.msb_closure {
            Some(f) => closure_lines(f, "msb")?,
            None => return Err("the backend's --config names no msbClosure".into()),
        };
        Ok(Confine {
            bwrap: cfg.bwrap()?.to_string(),
            msb: cfg.msb()?.to_string(),
            closure,
            cacert: cfg
                .cacert
                .clone()
                .ok_or("the backend's --config names no cacert (msb loads its CA bundle)")?,
            kvm: cfg.kvm().to_string(),
        })
    }

    /// The command that runs `msb ARGS` confined, with HOME (the run's `msb/home`) as its `MSB_HOME`.
    pub fn argv(&self, home: Option<&Path>, shape: &Shape, args: &[String]) -> Vec<String> {
        let mut v: Vec<String> = vec![self.bwrap.clone()];
        let s = |v: &mut Vec<String>, a: &[&str]| v.extend(a.iter().map(|x| (*x).to_string()));
        s(
            &mut v,
            &[
                "--unshare-user",
                "--unshare-ipc",
                "--unshare-uts",
                "--unshare-net",
                "--unshare-cgroup-try",
                "--disable-userns",
                "--clearenv",
                "--setenv",
                "MSB_HOME",
                HOME,
                "--setenv",
                "HOME",
                HOME,
                "--setenv",
                "PATH",
                "/nonexistent",
                "--setenv",
                "SSL_CERT_FILE",
            ],
        );
        v.push(self.cacert.clone());
        for p in &self.closure {
            s(&mut v, &["--ro-bind", p, p]);
        }
        s(&mut v, &["--ro-bind", &self.cacert, &self.cacert]);
        s(
            &mut v,
            &[
                "--dev",
                "/dev",
                "--dev-bind",
                &self.kvm,
                "/dev/kvm",
                "--proc",
                "/proc",
                "--tmpfs",
                "/tmp",
            ],
        );
        if let Some(h) = home {
            s(&mut v, &["--bind", &h.to_string_lossy(), HOME]);
        }
        match shape {
            Shape::Plain => {}
            Shape::Load(image) => s(&mut v, &["--ro-bind", image, IMAGE]),
            Shape::Boot(store) => {
                // 0755: msb's virtiofs shows the folder as it is, and the guest's user must be able to enter it
                s(&mut v, &["--perms", "0755", "--dir", STORE]);
                for p in store {
                    let name = p.strip_prefix("/nix/store/").unwrap_or(p);
                    s(&mut v, &["--ro-bind", p, &format!("{STORE}/{name}")]);
                }
            }
            Shape::Exec { tty } => {
                if !tty {
                    v.push("--new-session".into());
                }
            }
        }
        // the machine `create` and `start` make outlives them; every other msb process ends with pot-msb
        if !matches!(shape, Shape::Boot(_)) {
            v.push("--die-with-parent".into());
        }
        v.push("--".into());
        v.push(self.msb.clone());
        v.extend(args.iter().cloned());
        v
    }
}

/// A store path's top (`/nix/store/NAME`), the only thing the guest's store shares.
pub fn store_top(p: &str) -> Option<&str> {
    let rest = p.strip_prefix("/nix/store/")?;
    let name = rest
        .split('/')
        .next()
        .filter(|n| !n.is_empty() && *n != "." && *n != "..")?;
    Some(&p[.."/nix/store/".len() + name.len()])
}

#[cfg(test)]
mod tests {
    use super::*;

    fn c() -> Confine {
        Confine {
            bwrap: "/b/bwrap".into(),
            msb: "/s/msb/bin/msb".into(),
            closure: vec!["/nix/store/a-glibc".into(), "/nix/store/b-msb".into()],
            cacert: "/nix/store/c-ca/ca.crt".into(),
            kvm: "/dev/kvm".into(),
        }
    }

    /// Design §5: no /etc, no network, no user namespace inside, the run's msb home only; the machine outlives only
    /// `create`'s and `start`'s bubblewrap.
    #[test]
    fn every_msb_runs_confined() {
        let a = c().argv(
            Some(Path::new("/r/msb/home")),
            &Shape::Exec { tty: false },
            &["ls".into()],
        );
        let j = a.join(" ");
        assert!(
            j.starts_with("/b/bwrap --unshare-user --unshare-ipc --unshare-uts --unshare-net"),
            "{j}"
        );
        for want in [
            "--disable-userns",
            "--clearenv",
            "--setenv MSB_HOME /pot-msb/home",
            "--ro-bind /nix/store/a-glibc /nix/store/a-glibc",
            "--dev-bind /dev/kvm /dev/kvm",
            "--bind /r/msb/home /pot-msb/home",
            "--new-session --die-with-parent -- /s/msb/bin/msb ls",
        ] {
            assert!(j.contains(want), "{want}: {j}");
        }
        assert!(!j.contains("/etc"), "{j}");
        let t = c().argv(None, &Shape::Exec { tty: true }, &[]).join(" ");
        assert!(
            !t.contains("--new-session") && t.contains("--die-with-parent"),
            "{t}"
        );
        let b = c()
            .argv(
                None,
                &Shape::Boot(vec!["/nix/store/x-bash".into()]),
                &["create".into()],
            )
            .join(" ");
        assert!(
            b.contains("--perms 0755 --dir /pot-store --ro-bind /nix/store/x-bash /pot-store/x-bash"),
            "{b}"
        );
        assert!(!b.contains("--die-with-parent"), "{b}");
    }

    #[test]
    fn store_tops() {
        assert_eq!(store_top("/nix/store/abc-x/bin/sh"), Some("/nix/store/abc-x"));
        assert_eq!(store_top("/nix/store/abc-x"), Some("/nix/store/abc-x"));
        assert_eq!(store_top("/nix/store/"), None);
        assert_eq!(store_top("/nix/store/../etc"), None);
        assert_eq!(store_top("/usr/bin/sh"), None);
    }
}
