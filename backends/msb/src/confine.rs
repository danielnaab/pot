//! The bubblewrap around every msb process (design §5, lead decision 5): msb's host side (its VMM, virtiofs server,
//! DNS forwarder and port-80 filter, all in the `msb machine` process) sees only its closure, the CA bundle it loads,
//! KVM, the run's own `msb/home` (its `MSB_HOME`) and, for `create` and `start`, the store paths it shares into the
//! guest. No home of the caller's, no run folder beyond `msb/home`, no workspace, no `/etc` (so neither
//! `/etc/microsandbox/managed.json` nor the host's resolver), and no network: the seed and the bundles travel over
//! msb's stdio.
//!
//! A run's msb processes share one PID namespace of the run's own, the holder's ([`Confine::holder_argv`]): msb's
//! clients find the machine by the pid it recorded, so they must see the pids it sees, and none of them, the machine
//! least, sees a process of the host's. Each joins the holder's user namespace (which owns the PID namespace), then
//! its inner one, where no further user namespace can be made (`--userns2`, `--assert-userns-disabled`).

use std::path::Path;

use crate::config::{Config, closure_lines};

/// Where the run's `MSB_HOME` is inside every bubblewrap: one short, fixed path, so msb's socket paths are the same in
/// every invocation (the machine made in `create`'s is reached from `exec`'s).
pub const HOME: &str = "/pot-msb/home";
/// Where `load` sees the image archive.
pub const IMAGE: &str = "/pot-msb/image.tar";
/// Where `create` and `start` see the store paths they share into the guest as its `/nix/store`.
pub const STORE: &str = "/pot-store";
/// Where `create` and `start` see the run's vsock sockets (`RUNDIR/msb/vsock`, read-only: connecting is not a write).
pub const VSOCK: &str = crate::vsock::INNER;

/// What the guest's `/nix/store` shares: the run's store paths, each read-only under [`STORE`]; or, with a nix
/// binding, the whole host store read-only at [`STORE`], so the host daemon's new outputs appear in the guest.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Store {
    Paths(Vec<String>),
    Whole,
}

/// The run's namespaces, each an inheritable descriptor in this process (`crate::holder::Joined`): the holder's user
/// namespace (the PID namespace's owner), its inner user namespace (no user namespace can be made in it), its PID
/// namespace.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Ns {
    pub user: i32,
    pub user2: i32,
    pub pid: i32,
}

/// What one msb invocation needs beyond the common confinement.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Shape {
    /// `--version`, `stop`, `rm`, `ls`.
    Plain,
    /// `load`: the image archive, read-only.
    Load(String),
    /// `create`, `start`: the guest's store under [`STORE`] and, with VSOCK (the run's `RUNDIR/msb/vsock`), its
    /// sockets read-only at [`VSOCK`]; the machine outlives this process.
    Boot { store: Store, vsock: Option<String> },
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

    /// The command that runs `msb ARGS` confined, with HOME (the run's `msb/home`) as its `MSB_HOME`: in the run's
    /// namespaces NS (every msb of a run's VM), or in user and PID namespaces of its own (`--version`, no VM).
    pub fn argv(&self, ns: Option<Ns>, home: Option<&Path>, shape: &Shape, args: &[String]) -> Vec<String> {
        let mut v: Vec<String> = vec![self.bwrap.clone()];
        let s = |v: &mut Vec<String>, a: &[&str]| v.extend(a.iter().map(|x| (*x).to_string()));
        match ns {
            Some(n) => s(
                &mut v,
                &[
                    "--userns",
                    &n.user.to_string(),
                    "--userns2",
                    &n.user2.to_string(),
                    "--pidns",
                    &n.pid.to_string(),
                    "--assert-userns-disabled",
                ],
            ),
            None => s(&mut v, &["--unshare-user", "--unshare-pid", "--disable-userns"]),
        }
        s(
            &mut v,
            &[
                "--unshare-ipc",
                "--unshare-uts",
                "--unshare-net",
                "--unshare-cgroup-try",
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
            Shape::Boot { store, vsock } => {
                match store {
                    Store::Paths(paths) => {
                        // 0755: msb's virtiofs shows the folder as it is, and the guest's user must be able to enter it
                        s(&mut v, &["--perms", "0755", "--dir", STORE]);
                        for p in paths {
                            let name = p.strip_prefix("/nix/store/").unwrap_or(p);
                            s(&mut v, &["--ro-bind", p, &format!("{STORE}/{name}")]);
                        }
                    }
                    Store::Whole => s(&mut v, &["--ro-bind", "/nix/store", STORE]),
                }
                if let Some(d) = vsock {
                    s(&mut v, &["--ro-bind", d, VSOCK]);
                }
            }
            Shape::Exec { tty } => {
                if !tty {
                    v.push("--new-session".into());
                }
            }
        }
        // the machine `create` and `start` make outlives them; every other msb process ends with pot-msb
        if !matches!(shape, Shape::Boot { .. }) {
            v.push("--die-with-parent".into());
        }
        v.push("--".into());
        v.push(self.msb.clone());
        v.extend(args.iter().cloned());
        v
    }

    /// The run's holder: PID 1 of the run's PID namespace, in the user namespace that owns it, and under it a second
    /// bubblewrap whose `sleep SECS` is in an inner user namespace where none can be made; every msb of the run joins
    /// the three ([`Ns`]). The PID namespace, and every msb process in it, ends with PID 1: when its sleep ends (the
    /// run's time limit and msb's backstop past) or it is killed (the run's teardown). It outlives a killed `run`, so
    /// the VM does too, for `after` to collect.
    ///
    /// No `/dev`: with one, bubblewrap maps the caller to root and makes a second user namespace, and PID 1 would not
    /// be in the namespace that owns the PID namespace. The outer bubblewrap's root (the store, read-only) is the
    /// host's and no process in the run's namespace can open it; the sleep's, which they can, holds BASE only (the run's
    /// base closure: the guest's own store paths). NAME is in the environment of each, so the run's holder is found by
    /// it. No `--die-with-parent`: a killed `run` leaves the holder.
    pub fn holder_argv(&self, name: &str, base: &[String], sleep: &str, secs: u64) -> Vec<String> {
        let mut v: Vec<String> = vec![self.bwrap.clone()];
        let s = |v: &mut Vec<String>, a: &[&str]| v.extend(a.iter().map(|x| (*x).to_string()));
        s(
            &mut v,
            &[
                "--unshare-user",
                "--unshare-pid",
                "--unshare-ipc",
                "--unshare-uts",
                "--unshare-net",
                "--unshare-cgroup-try",
                "--clearenv",
                "--setenv",
                "POT_MSB_VM",
                name,
                "--ro-bind",
                "/nix/store",
                "/nix/store",
                "--proc",
                "/proc",
                "--tmpfs",
                "/tmp",
                "--new-session",
                "--",
                &self.bwrap,
                "--unshare-user",
                "--disable-userns",
                "--die-with-parent",
                "--clearenv",
                "--setenv",
                "POT_MSB_VM",
                name,
            ],
        );
        for p in base {
            s(&mut v, &["--ro-bind", p, p]);
        }
        s(&mut v, &["--", sleep, &secs.to_string()]);
        v
    }

    /// The run's helpers' holder (msb network review 2, findings 2-5): PID 1 of a PID namespace of its own, in a user
    /// namespace of its own, with the host's network, IPC, UTS and filesystem (`--dev-bind / /`, and a `/proc` of the
    /// namespace's), and under it `sleep SECS`. pot's proxy, broker and nix relay start in it ([`Confine::in_helpers`]),
    /// so when PID 1 dies the kernel ends every process they started, in whatever session, orphans included (they are
    /// reparented to PID 1). The caller is uid and gid 1000 there as on the host; any other id (root's files) shows as
    /// `nobody`, so ssh needs its config named (`-F`).
    ///
    /// `--die-with-parent`, unlike the VM's holder: a killed `run` takes the helpers with it at once (each of bubblewrap's
    /// processes gets SIGKILL when its parent dies), since they serve nothing once `run` is gone and `after`'s recovery
    /// starts none. `after` and `cleanup` still end the recorded holder and confirm it gone.
    pub fn helpers_holder_argv(&self, sleep: &str, secs: u64) -> Vec<String> {
        [
            &self.bwrap,
            "--unshare-user",
            "--unshare-pid",
            "--dev-bind",
            "/",
            "/",
            "--proc",
            "/proc",
            "--die-with-parent",
            "--",
            sleep,
        ]
        .iter()
        .map(|x| (*x).to_string())
        .chain(std::iter::once(secs.to_string()))
        .collect()
    }

    /// ARGV, a host helper, started in the helpers' holder NS (its user and PID namespaces; [`Ns::user2`] unused) with
    /// the same view of the host, in CWD, in a session of its own (no terminal's signal reaches it). Bubblewrap's host
    /// process stays its parent; ARGV and everything it starts is in the holder's PID namespace. No
    /// `--die-with-parent`: the helper ends with the holder, whatever happens to that host process.
    pub fn in_helpers(&self, ns: Ns, cwd: &Path, argv: &[String]) -> Vec<String> {
        let cwd = cwd.to_string_lossy();
        [
            self.bwrap.as_str(),
            "--userns",
            &ns.user.to_string(),
            "--pidns",
            &ns.pid.to_string(),
            "--dev-bind",
            "/",
            "/",
            "--proc",
            "/proc",
            "--chdir",
            &cwd,
            "--new-session",
            "--",
        ]
        .iter()
        .map(|x| (*x).to_string())
        .chain(argv.iter().cloned())
        .collect()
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
    #[allow(clippy::many_single_char_names)] // a, j, v, t, b: each argv, joined
    fn every_msb_runs_confined() {
        let ns = Ns {
            user: 3,
            user2: 4,
            pid: 5,
        };
        let a = c().argv(
            Some(ns),
            Some(Path::new("/r/msb/home")),
            &Shape::Exec { tty: false },
            &["ls".into()],
        );
        let j = a.join(" ");
        // the run's namespaces, joined: no user or PID namespace of its own, none it could make
        assert!(
            j.starts_with(
                "/b/bwrap --userns 3 --userns2 4 --pidns 5 --assert-userns-disabled --unshare-ipc --unshare-uts --unshare-net"
            ),
            "{j}"
        );
        assert!(
            !j.contains("--unshare-user") && !j.contains("--unshare-pid"),
            "{j}"
        );
        for want in [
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
        // no VM (msb --version): namespaces of its own
        let v = c()
            .argv(None, None, &Shape::Plain, &["--version".into()])
            .join(" ");
        assert!(
            v.starts_with("/b/bwrap --unshare-user --unshare-pid --disable-userns --unshare-ipc"),
            "{v}"
        );
        let t = c()
            .argv(Some(ns), None, &Shape::Exec { tty: true }, &[])
            .join(" ");
        assert!(
            !t.contains("--new-session") && t.contains("--die-with-parent"),
            "{t}"
        );
        let b = c()
            .argv(
                Some(ns),
                None,
                &Shape::Boot {
                    store: Store::Paths(vec!["/nix/store/x-bash".into()]),
                    vsock: None,
                },
                &["create".into()],
            )
            .join(" ");
        assert!(
            b.contains("--perms 0755 --dir /pot-store --ro-bind /nix/store/x-bash /pot-store/x-bash -- "),
            "{b}"
        );
        assert!(!b.contains("--die-with-parent") && !b.contains("vsock"), "{b}");
        // design §3, §7: with a nix binding the whole store, and the run's sockets read-only
        let w = c()
            .argv(
                Some(ns),
                None,
                &Shape::Boot {
                    store: Store::Whole,
                    vsock: Some("/r/msb/vsock".into()),
                },
                &["start".into()],
            )
            .join(" ");
        assert!(
            w.contains("--ro-bind /nix/store /pot-store --ro-bind /r/msb/vsock /pot-msb/vsock -- /s/msb/bin/msb start"),
            "{w}"
        );
        assert!(
            !w.contains("--dir /pot-store") && !w.contains("--die-with-parent"),
            "{w}"
        );
    }

    /// The holder: PID 1 in the user namespace that owns the run's PID namespace (no /dev, so no second one), its
    /// sleep in an inner one where none can be made, which sees the base closure only; nothing ends it but its time or
    /// a kill (no --die-with-parent outside).
    #[test]
    fn the_holder_owns_the_runs_pid_namespace() {
        let a = c().holder_argv(
            "pot-7446-dead001f",
            &["/nix/store/c-coreutils".into()],
            "/nix/store/c-coreutils/bin/sleep",
            48_600,
        );
        let j = a.join(" ");
        let (outer, inner) = j.split_once(" -- /b/bwrap ").unwrap();
        assert!(
            outer.starts_with(
                "/b/bwrap --unshare-user --unshare-pid --unshare-ipc --unshare-uts --unshare-net"
            ),
            "{j}"
        );
        assert!(outer.contains("--setenv POT_MSB_VM pot-7446-dead001f"), "{j}");
        assert!(
            !outer.contains("--dev")
                && !outer.contains("--die-with-parent")
                && !outer.contains("--disable-userns"),
            "{j}"
        );
        assert!(
            inner.starts_with("--unshare-user --disable-userns --die-with-parent --clearenv"),
            "{j}"
        );
        assert!(
            inner.ends_with(
                "--ro-bind /nix/store/c-coreutils /nix/store/c-coreutils -- /nix/store/c-coreutils/bin/sleep 48600"
            ),
            "{j}"
        );
        assert!(!inner.contains("/nix/store /nix/store"), "{j}");
    }

    /// msb network review 2: the helpers' holder keeps the host's network, IPC and filesystem (no `--unshare-net`, no
    /// tmpfs or store-only root), with user and PID namespaces of its own, and dies with `run`; a helper joins its two
    /// namespaces, in its folder and a session of its own, and outlives its bubblewrap's host process.
    #[test]
    fn the_helpers_holder_keeps_the_hosts_network() {
        let j = c()
            .helpers_holder_argv("/nix/store/c-coreutils/bin/sleep", 48_600)
            .join(" ");
        assert_eq!(
            j,
            "/b/bwrap --unshare-user --unshare-pid --dev-bind / / --proc /proc --die-with-parent -- \
             /nix/store/c-coreutils/bin/sleep 48600"
        );
        let ns = Ns {
            user: 3,
            user2: 4,
            pid: 5,
        };
        let a = c().in_helpers(
            ns,
            Path::new("/r/msb/vsock"),
            &["/py".into(), "-I".into(), "proxy.py".into()],
        );
        assert_eq!(
            a.join(" "),
            "/b/bwrap --userns 3 --pidns 5 --dev-bind / / --proc /proc --chdir /r/msb/vsock --new-session -- \
             /py -I proxy.py"
        );
        for j in [j, a.join(" ")] {
            for no in [
                "--unshare-net",
                "--unshare-ipc",
                "--tmpfs",
                "--clearenv",
                "--userns2",
                "--disable-userns",
            ] {
                assert!(!j.contains(no), "{no}: {j}");
            }
        }
        assert!(!a.contains(&"--die-with-parent".to_string()));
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
