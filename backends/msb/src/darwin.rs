//! The msb backend on Apple-silicon macOS (the macOS slice's lead decisions 4, 6 and 8): the Seatbelt profile around
//! every msb process, in place of Linux's bubblewrap, and the short links msb's sockets need.
//!
//! **Seatbelt** ([`PROFILE`]): deny by default, `core/seatbelt.py`'s base (less its shell execs) and what msb 0.8.5
//! needs, as the second probe found it: its own package, the image, the guest store, its `MSB_HOME`, the vsock
//! routes' sockets, process information and Hypervisor.framework (which needs no rule). No IP networking, no reads
//! of the caller's home beyond those, no Mach services but the few libc needs (no `LaunchServices`, no `AppleEvents`, no
//! keychain, no DNS), no exec but msb's own, no other process's arguments or environment (`process-info*` denied but
//! toward msb's own signing identifier: `stop` and `remove` inspect the machine another `sandbox-exec` started), no
//! signal outside the sandbox (pot-msb never runs `msb stop -f`, so no signal rule is given for it). Every parameter
//! is a resolved path ([`Params`]); pot-msb writes the profile at `prepare` to `RUNDIR/msb/msb.sb` (0600) and runs
//! every msb as `sandbox-exec -f RUNDIR/msb/msb.sb -D K=V… MSB ARGS` ([`sandbox_argv`]).
//!
//! **Short links** ([`Short`]): macOS refuses Unix socket paths of 104 bytes or more, and msb puts a 52-byte suffix
//! under `MSB_HOME`, so `MSB_HOME` may be 51 bytes at most. The run's state stays in `RUNDIR/msb/` (pot prunes it
//! there); the root's short folder (`shortDir`, `STATEDIR/m`, 0700, the caller's) holds `ID` → `RUNDIR/msb/home` and
//! `IDv` → `RUNDIR/msb/vsock`, ID the VM name's 8 random hex digits. msb resolves a route on each connection, so the
//! folder must be the caller's alone: [`check_dir`] runs on every verb.
//!
//! The pure parts (the profile's text, the parameters, the lengths and their refusals, the link names) are compiled
//! and tested on every OS; what touches files is used on macOS only.

use std::path::{Path, PathBuf};

/// The most bytes macOS takes in a Unix socket's path (`sun_path`, its NUL excluded): 104 or more is refused.
pub const SOCKET_MAX: usize = 103;

/// The most bytes msb takes in `MSB_HOME`: it puts `run/sandboxes/<24 hex>/control.sock` (52 bytes) under it, and
/// counts the path as given (a link's own path, not its target's).
pub const MSB_HOME_MAX: usize = 51;

/// The Seatbelt profile around every msb process (probe-2's `msb-darwin.sb`, without its `stop -f` signal rule).
/// Parameters, each a resolved path but `MSB_ID`: `MSB_PKG` (msb's store path), `MSB_HOME` (the run's `msb/home`),
/// `IMAGE`, `STORE` (the guest store), `VSOCK` (the run's `msb/vsock`), `VSOCK_LINK` (the short folder), `MSB_ID`
/// (msb's signing identifier) and `TTY` (the caller's terminal for `exec -t`, else `/dev/null`).
pub const PROFILE: &str = r#"(version 1)
; pot-msb: msb under Seatbelt, deny by default (docs/reference/msb.md, Confinement on macOS): pot's core/seatbelt.py
; base (less its shell execs) and msb 0.8.5's needs. Hypervisor.framework needs no rule.
(deny default)

; processes: its own; no process-info and no signal toward a process outside the sandbox
(allow process-fork)
(allow signal (target same-sandbox))
; deny default does not cover process-info: without this explicit deny, sysctl kern.procargs2 reads any
; same-user process's arguments and environment
(deny process-info*)
(allow process-info* (target same-sandbox))
; msb stop/ls/remove: proc_pidinfo and proc_pidfdinfo on the machine, which another msb command started
(allow process-info-pidinfo process-info-pidfdinfo (target-signing-identifier (param "MSB_ID")))

; sysctls that libc reads. No kern.proc.all, but kern.proc.pid.N lets msb walk pids and read each process's
; kinfo_proc (command name, uid, ppid, any user's), never its arguments or environment (kern.procargs2 is denied)
(allow sysctl-read
  (sysctl-name "hw.activecpu") (sysctl-name "hw.busfrequency_compat") (sysctl-name "hw.byteorder")
  (sysctl-name "hw.cacheconfig") (sysctl-name "hw.cachelinesize_compat") (sysctl-name "hw.cpufamily")
  (sysctl-name "hw.cpufrequency") (sysctl-name "hw.cpufrequency_compat") (sysctl-name "hw.cputype")
  (sysctl-name "hw.l1dcachesize_compat") (sysctl-name "hw.l1icachesize_compat") (sysctl-name "hw.l2cachesize_compat")
  (sysctl-name "hw.l3cachesize_compat") (sysctl-name "hw.logicalcpu") (sysctl-name "hw.logicalcpu_max")
  (sysctl-name "hw.machine") (sysctl-name "hw.memsize") (sysctl-name "hw.model") (sysctl-name "hw.ncpu")
  (sysctl-name "hw.nperflevels") (sysctl-name "hw.packages") (sysctl-name "hw.pagesize")
  (sysctl-name "hw.pagesize_compat") (sysctl-name "hw.physicalcpu") (sysctl-name "hw.physicalcpu_max")
  (sysctl-name "hw.tbfrequency_compat") (sysctl-name "hw.vectorunit") (sysctl-name "kern.argmax")
  (sysctl-name "kern.hostname") (sysctl-name "kern.maxfiles") (sysctl-name "kern.maxfilesperproc")
  (sysctl-name "kern.maxproc") (sysctl-name "kern.ngroups") (sysctl-name "kern.osproductversion")
  (sysctl-name "kern.osrelease") (sysctl-name "kern.ostype") (sysctl-name "kern.osvariant_status")
  (sysctl-name "kern.osversion") (sysctl-name "kern.secure_kernel") (sysctl-name "kern.sysv.semmns")
  (sysctl-name "kern.usrstack64") (sysctl-name "kern.version") (sysctl-name "machdep.cpu.brand_string")
  (sysctl-name "machdep.ptrauth_enabled") (sysctl-name "sysctl.proc_cputype") (sysctl-name "vm.loadavg")
  (sysctl-name-prefix "hw.optional.") (sysctl-name-prefix "hw.perflevel") (sysctl-name-prefix "kern.proc.pgrp.")
  (sysctl-name-prefix "kern.proc.pid.") (sysctl-name-prefix "machdep.cpu.") (sysctl-name-prefix "net.routetable."))

; Mach services: getpwuid and group membership, confstr's user directories, logging, notify(3). No
; keychain (SecurityServer), no trustd, no DNS (mDNSResponder), no launch services, no pasteboard.
(allow mach-lookup
  (global-name "com.apple.system.opendirectoryd.libinfo")
  (global-name "com.apple.system.opendirectoryd.membership")
  (global-name "com.apple.bsd.dirhelper")
  (global-name "com.apple.system.logger")
  (global-name "com.apple.logd")
  (global-name "com.apple.system.notification_center"))
(allow ipc-posix-sem)
; AF_UNIX: socketpair(2). Binding or connecting to a socket path is network-bind and network-outbound, allowed
; below for msb's own sockets and the run's routes; no IP at all
(allow system-socket (socket-domain AF_UNIX))

; macOS, read-only
(allow file-read*
  (literal "/")
  (subpath "/usr/lib") (subpath "/usr/share") (subpath "/System/Library") (subpath "/System/Cryptexes")
  (subpath "/System/Volumes/Preboot/Cryptexes") (subpath "/Library/Apple") (subpath "/private/etc")
  (subpath "/private/var/db/timezone") (subpath "/private/var/db/dyld") (literal "/private/var/select/sh"))
; what realpath(3) and getcwd(3) stat on the way (names and attributes only, no listing)
(allow file-read-metadata
  (literal "/bin") (literal "/dev") (literal "/etc") (literal "/Library") (literal "/nix") (literal "/nix/store")
  (literal "/private") (literal "/private/var") (literal "/private/var/db") (literal "/private/var/select")
  (literal "/System") (literal "/System/Volumes") (literal "/System/Volumes/Preboot") (literal "/tmp")
  (literal "/usr") (literal "/usr/bin") (literal "/var") (literal "/Users"))

; devices. ttyname(3) lists /dev and stats its entries: names and attributes only, no device's data
(allow file-read-data (literal "/dev"))
(allow file-read-metadata (subpath "/dev"))
(allow file-read* file-write-data file-ioctl (literal "/dev/null") (literal "/dev/zero") (literal "/dev/dtracehelper"))
(allow file-read* (literal "/dev/random") (literal "/dev/urandom"))
(allow file-read* file-write-data (literal "/dev/stdin") (literal "/dev/stdout") (literal "/dev/stderr") (subpath "/dev/fd"))
; the controlling terminal, and the caller's terminal by name (msb exec -t; TTY is /dev/null without one): never
; every /dev/ttys*, for another terminal of the same user could be read
(allow file-read* file-write-data file-ioctl (literal "/dev/tty"))
(allow file-read* file-write-data file-ioctl (literal (param "TTY")))
; pseudo-terminals msb opens itself: new ones only
(allow pseudo-tty)
(allow file-read* file-write* file-ioctl (literal "/dev/ptmx"))
(allow file-read* file-write* file-ioctl (require-all (regex #"^/dev/ttys[0-9]+$") (extension "com.apple.sandbox.pty")))

; ---- msb 0.8.5 (microsandbox)
(define (parent s) (let loop ((i (- (string-length s) 1)))
  (cond ((<= i 0) #f) ((char=? (string-ref s i) #\/) (substring s 0 i)) (else (loop (- i 1))))))
(define (ancestors s) (let ((p (parent s))) (if p (cons p (ancestors p)) '())))
; realpath(3) on every path msb is given
(for-each (lambda (a) (allow file-read-metadata (literal a)))
  (append (ancestors (param "MSB_HOME")) (ancestors (param "IMAGE")) (ancestors (param "VSOCK"))
          (ancestors (param "VSOCK_LINK"))))
; msb opens every directory above MSB_HOME (its trampoline rootfs) and above a shared folder (the virtiofs
; mount's access check): names only, of those directories alone
(for-each (lambda (a) (allow file-read-data (literal a)))
  (append (ancestors (param "MSB_HOME")) (ancestors (param "STORE"))))
; msb itself, and its re-exec as `msb machine`; libkrunfw beside it
(allow file-read* process-exec (subpath (param "MSB_PKG")))
; the image tar (msb load) and the guest store (virtiofs, read-only)
(allow file-read* (literal (param "IMAGE")) (subpath (param "STORE")))
; msb's state: database, images, rootfs, logs, the machine's control sockets, TMPDIR
(allow file-read* file-write* (subpath (param "MSB_HOME")))
(allow network-bind network-inbound (local unix-socket (subpath (param "MSB_HOME"))))
(allow network-outbound (remote unix-socket (subpath (param "MSB_HOME"))))
; vsock routes: connect(2) is matched on the resolved socket path; the run's two short links (and their folder) are
; looked up on the way: no other run's link
(allow network-outbound (remote unix-socket (subpath (param "VSOCK"))))
(allow file-read-metadata (literal (param "VSOCK_LINK")) (literal (param "LINK_HOME")) (literal (param "LINK_VSOCK")))
; metrics shared memory (/msb-met-*): only `msb metrics` uses it
(allow ipc-posix-shm-read* ipc-posix-shm-write* (ipc-posix-name-prefix "/msb-"))
; msb's managed (admin) configuration: never read (design review L1)
(deny file-read* (subpath "/private/etc/microsandbox"))
"#;

/// The profile's parameters, each a resolved path but `msb_id` and the run's two links (`link_home`, `link_vsock`:
/// the links' own paths, in `vsock_link`, the short folder).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Params {
    pub msb_pkg: PathBuf,
    pub msb_home: PathBuf,
    pub image: PathBuf,
    pub store: PathBuf,
    pub vsock: PathBuf,
    pub vsock_link: PathBuf,
    pub link_home: PathBuf,
    pub link_vsock: PathBuf,
    pub msb_id: String,
    pub tty: PathBuf,
}

impl Params {
    /// `-D K=V` for each, in the profile's order.
    #[must_use]
    pub fn args(&self) -> Vec<String> {
        let p = |x: &Path| x.to_string_lossy().into_owned();
        [
            ("MSB_PKG", p(&self.msb_pkg)),
            ("MSB_HOME", p(&self.msb_home)),
            ("IMAGE", p(&self.image)),
            ("STORE", p(&self.store)),
            ("VSOCK", p(&self.vsock)),
            ("VSOCK_LINK", p(&self.vsock_link)),
            ("LINK_HOME", p(&self.link_home)),
            ("LINK_VSOCK", p(&self.link_vsock)),
            ("MSB_ID", self.msb_id.clone()),
            ("TTY", p(&self.tty)),
        ]
        .into_iter()
        .flat_map(|(k, v)| ["-D".to_string(), format!("{k}={v}")])
        .collect()
    }
}

/// msb's package, the store path (`/nix/store/HASH-NAME`) its real path MSB is in, which the profile lets it read and
/// run (lead decision 1: the root's pinned build): an msb anywhere else is refused, never a folder around it.
///
/// # Errors
///
/// MSB is not in the Nix store.
pub fn msb_package(msb: &Path) -> Result<PathBuf, String> {
    crate::confine::store_top(&msb.to_string_lossy())
        .map(PathBuf::from)
        .ok_or_else(|| {
            format!(
                "msb {} is not in the Nix store: the msb backend on macOS runs the root's pinned msb, whose store path \
                 alone its Seatbelt profile lets it read",
                msb.display()
            )
        })
}

/// `SANDBOX_EXEC -f PROFILE -D K=V… MSB ARGS`: msb under the profile.
#[must_use]
pub fn sandbox_argv(
    sandbox_exec: &str,
    profile: &Path,
    params: &Params,
    msb: &str,
    args: &[String],
) -> Vec<String> {
    let mut v = vec![
        sandbox_exec.to_string(),
        "-f".into(),
        profile.to_string_lossy().into_owned(),
    ];
    v.extend(params.args());
    v.push(msb.to_string());
    v.extend(args.iter().cloned());
    v
}

/// The run's short links: `DIR/ID` (msb's `MSB_HOME`) → `RUNDIR/msb/home`, and `DIR/IDv` (the routes' folder) →
/// `RUNDIR/msb/vsock`, ID the VM name's 8 random hex digits.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Short {
    pub dir: PathBuf,
    pub home: PathBuf,
    pub vsock: PathBuf,
}

impl Short {
    /// The links for VM NAME (`pot-RID-XXXXXXXX`) in DIR; None for a name that is not pot-msb's.
    #[must_use]
    pub fn new(dir: &Path, name: &str) -> Option<Short> {
        if !crate::lifecycle::is_vm_name(name) {
            return None;
        }
        let id = name.rsplit('-').next()?;
        Some(Short {
            dir: dir.to_path_buf(),
            home: dir.join(id),
            vsock: dir.join(format!("{id}v")),
        })
    }

    /// A route's socket as msb is given it: `DIR/IDv/SOCK`.
    #[must_use]
    pub fn route(&self, sock: &str) -> PathBuf {
        self.vsock.join(sock)
    }
}

/// The length refusal for DIR, a short folder (its links for VM names of 8 hex digits) and the routes' sockets SOCKS
/// in it: `MSB_HOME` (`DIR/ID`) over 51 bytes, or a socket's path over 103. None: they fit.
#[must_use]
pub fn too_long(dir: &Path, socks: &[&str]) -> Option<String> {
    let s = Short::new(dir, "pot-0000-00000000")?;
    let n = s.home.as_os_str().len();
    if n > MSB_HOME_MAX {
        return Some(format!(
            "the msb backend's short folder ({}) is too long for macOS's socket paths ({n} bytes; {MSB_HOME_MAX} at \
             most): set programs.pot.stateDir shorter",
            s.home.display()
        ));
    }
    for sock in socks {
        let p = s.route(sock);
        let n = p.as_os_str().len();
        if n > SOCKET_MAX {
            return Some(format!(
                "the msb backend's socket path ({}) is too long for macOS's socket paths ({n} bytes; {SOCKET_MAX} at \
                 most): set programs.pot.stateDir shorter",
                p.display()
            ));
        }
    }
    None
}

/// What [`check_dir`] finds wrong with a short folder of MODE, OWNER (UID the caller's), a link or not: None when it
/// is a real folder of the caller's that no one else can write to.
#[must_use]
pub fn dir_fault(link: bool, dir: bool, owner: u32, uid: u32, mode: u32) -> Option<&'static str> {
    if link {
        Some("a link")
    } else if !dir {
        Some("not a folder")
    } else if owner != uid {
        Some("not the caller's")
    } else if mode & 0o022 != 0 {
        Some("writable by others")
    } else {
        None
    }
}

/// The short folder DIR is a real folder of the caller's that no group or other user can write to (msb resolves a
/// route's link on each connection, so another writer could re-point it): checked on every verb.
///
/// # Errors
///
/// Why not, naming DIR.
pub fn check_dir(dir: &Path) -> Result<(), String> {
    use std::os::unix::fs::MetadataExt as _;
    let m = dir
        .symlink_metadata()
        .map_err(|e| format!("the msb backend's short folder {}: {e}", dir.display()))?;
    let uid = rustix::process::geteuid().as_raw();
    match dir_fault(m.file_type().is_symlink(), m.is_dir(), m.uid(), uid, m.mode()) {
        None => Ok(()),
        Some(why) => Err(format!(
            "the msb backend's short folder {} is {why}: it must be a folder of the caller's that no one else can \
             write to (0700)",
            dir.display()
        )),
    }
}

/// The short folder made (0700) when it is not there, its parents too; then [`check_dir`].
///
/// # Errors
///
/// It can't be made, or [`check_dir`]'s.
pub fn make_dir(dir: &Path) -> Result<(), String> {
    use std::os::unix::fs::DirBuilderExt as _;
    if dir.symlink_metadata().is_err() {
        std::fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(dir)
            .map_err(|e| format!("the msb backend's short folder {}: {e}", dir.display()))?;
    }
    check_dir(dir)
}

/// LINK → TARGET, made with `symlink()`, which never replaces what is there (design review L7): a link already there
/// is taken only when it names TARGET.
///
/// # Errors
///
/// Something else at LINK, or the link can't be made.
pub fn link(link: &Path, target: &Path) -> Result<(), String> {
    match std::os::unix::fs::symlink(target, link) {
        Ok(()) => Ok(()),
        Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => match std::fs::read_link(link) {
            Ok(t) if t == target => Ok(()),
            _ => Err(format!(
                "{} is there already, and is not this run's link to {}: run cleanup for the run that made it",
                link.display(),
                target.display()
            )),
        },
        Err(e) => Err(format!("{}: {e}", link.display())),
    }
}

/// LINK removed while it is a link to TARGET (never another's, never followed). Missing is done.
///
/// # Errors
///
/// The removal's.
pub fn unlink(link: &Path, target: &Path) -> Result<(), String> {
    match std::fs::read_link(link) {
        Ok(t) if t == target => std::fs::remove_file(link).map_err(|e| format!("{}: {e}", link.display())),
        _ => Ok(()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Lead decision 4: the profile is probe-2's, deny by default, with no rule for `msb stop -f`'s signal, the
    /// process rules scoped to msb's signing identifier, no IP and msb's admin config denied.
    #[test]
    fn the_profile_denies_by_default() {
        assert!(PROFILE.starts_with("(version 1)\n"));
        assert!(PROFILE.contains("\n(deny default)\n"));
        assert!(!PROFILE.contains("(allow signal (target-signing-identifier"));
        assert!(PROFILE.contains("(allow signal (target same-sandbox))"));
        assert!(PROFILE.contains("(deny process-info*)\n(allow process-info* (target same-sandbox))"));
        assert!(PROFILE.contains(
            "(allow process-info-pidinfo process-info-pidfdinfo (target-signing-identifier (param \"MSB_ID\")))"
        ));
        assert!(PROFILE.contains("(deny file-read* (subpath \"/private/etc/microsandbox\"))"));
        // no IP, no exec but msb's, no default allow
        for never in [
            "(allow default",
            "network*",
            "remote ip",
            "local ip",
            "(allow process-exec)",
            "/bin/sh",
        ] {
            assert!(!PROFILE.contains(never), "{never}");
        }
        assert_eq!(PROFILE.matches("process-exec").count(), 1);
        // every parameter the profile names is one Params gives
        let p = params();
        let given: Vec<String> = p
            .args()
            .chunks(2)
            .map(|kv| kv[1].split('=').next().unwrap().to_string())
            .collect();
        let mut named: Vec<&str> = PROFILE
            .match_indices("(param \"")
            .map(|(i, _)| {
                let rest = &PROFILE[i + 8..];
                &rest[..rest.find('"').unwrap()]
            })
            .collect();
        named.sort_unstable();
        named.dedup();
        let mut g: Vec<&str> = given.iter().map(String::as_str).collect();
        g.sort_unstable();
        assert_eq!(named, g);
    }

    fn params() -> Params {
        Params {
            msb_pkg: "/nix/store/m-msb-0.8.5".into(),
            msb_home: "/Users/u/.local/state/pot/runs/R/msb/home".into(),
            image: "/nix/store/i-image.tar".into(),
            store: "/nix/store/s-guest-store".into(),
            vsock: "/Users/u/.local/state/pot/runs/R/msb/vsock".into(),
            vsock_link: "/Users/u/.local/state/pot/m".into(),
            link_home: "/Users/u/.local/state/pot/m/0a1b2c3d".into(),
            link_vsock: "/Users/u/.local/state/pot/m/0a1b2c3dv".into(),
            msb_id: "msb-5555".into(),
            tty: "/dev/null".into(),
        }
    }

    #[test]
    fn msb_runs_under_the_profile_with_its_parameters() {
        let a = sandbox_argv(
            "/usr/bin/sandbox-exec",
            Path::new("/r/msb/msb.sb"),
            &params(),
            "/nix/store/m-msb-0.8.5/bin/msb",
            &["ls".into()],
        );
        assert_eq!(
            a.join(" "),
            "/usr/bin/sandbox-exec -f /r/msb/msb.sb -D MSB_PKG=/nix/store/m-msb-0.8.5 \
             -D MSB_HOME=/Users/u/.local/state/pot/runs/R/msb/home -D IMAGE=/nix/store/i-image.tar \
             -D STORE=/nix/store/s-guest-store -D VSOCK=/Users/u/.local/state/pot/runs/R/msb/vsock \
             -D VSOCK_LINK=/Users/u/.local/state/pot/m -D LINK_HOME=/Users/u/.local/state/pot/m/0a1b2c3d \
             -D LINK_VSOCK=/Users/u/.local/state/pot/m/0a1b2c3dv -D MSB_ID=msb-5555 -D TTY=/dev/null \
             /nix/store/m-msb-0.8.5/bin/msb ls"
        );
    }

    /// Review round 1, L1 and L2: msb only from the store; the short folder's metadata only for this run's links.
    #[test]
    fn msb_from_the_store_and_only_the_runs_links() {
        assert_eq!(
            msb_package(Path::new("/nix/store/5j4c-msb-0.8.5/bin/msb")).unwrap(),
            Path::new("/nix/store/5j4c-msb-0.8.5")
        );
        let e = msb_package(Path::new("/opt/homebrew/bin/msb")).unwrap_err();
        assert!(
            e.starts_with("msb /opt/homebrew/bin/msb is not in the Nix store"),
            "{e}"
        );
        assert!(!PROFILE.contains("(subpath (param \"VSOCK_LINK\"))"));
        assert!(PROFILE.contains(
            "(allow file-read-metadata (literal (param \"VSOCK_LINK\")) (literal (param \"LINK_HOME\")) (literal (param \"LINK_VSOCK\")))"
        ));
    }

    /// Design §6: the links' names are the VM name's random part; `MSB_HOME` 51 bytes at most, a socket path 103.
    #[test]
    fn the_short_paths_and_their_limits() {
        let s = Short::new(Path::new("/Users/u/.local/state/pot/m"), "pot-7446-0a1b2c3d").unwrap();
        assert_eq!(s.home, Path::new("/Users/u/.local/state/pot/m/0a1b2c3d"));
        assert_eq!(s.vsock, Path::new("/Users/u/.local/state/pot/m/0a1b2c3dv"));
        assert_eq!(
            s.route("proxy.sock"),
            Path::new("/Users/u/.local/state/pot/m/0a1b2c3dv/proxy.sock")
        );
        assert_eq!(Short::new(Path::new("/m"), "not-a-name"), None);
        assert_eq!(
            too_long(Path::new("/Users/u/.local/state/pot/m"), &["proxy.sock"]),
            None
        );
        // 42 bytes of folder: MSB_HOME 51, just fits
        let fits = format!("/{}", "a".repeat(41));
        assert_eq!(too_long(Path::new(&fits), &["proxy.sock", "relay.sock"]), None);
        let over = format!("/{}", "a".repeat(42));
        assert_eq!(
            too_long(Path::new(&over), &[]).unwrap(),
            format!(
                "the msb backend's short folder ({over}/00000000) is too long for macOS's socket paths (52 bytes; 51 \
                 at most): set programs.pot.stateDir shorter"
            )
        );
        // a socket's name long enough to pass 103 with a folder that fits (none of pot's is)
        let name = format!("{}.sock", "s".repeat(60));
        let e = too_long(Path::new(&fits), &[name.as_str()]).unwrap();
        assert!(
            e.starts_with(&format!("the msb backend's socket path ({fits}/00000000v/s")),
            "{e}"
        );
        assert!(
            e.ends_with("(118 bytes; 103 at most): set programs.pot.stateDir shorter"),
            "{e}"
        );
    }

    #[test]
    fn the_short_folder_is_the_callers_alone() {
        use std::os::unix::fs::PermissionsExt as _;
        assert_eq!(dir_fault(false, true, 501, 501, 0o40_700), None);
        assert_eq!(dir_fault(false, true, 501, 501, 0o40_755), None);
        assert_eq!(dir_fault(true, false, 501, 501, 0o120_777), Some("a link"));
        assert_eq!(dir_fault(false, false, 501, 501, 0o100_600), Some("not a folder"));
        assert_eq!(dir_fault(false, true, 0, 501, 0o40_700), Some("not the caller's"));
        assert_eq!(
            dir_fault(false, true, 501, 501, 0o40_770),
            Some("writable by others")
        );
        assert_eq!(
            dir_fault(false, true, 501, 501, 0o40_702),
            Some("writable by others")
        );
        let d = std::env::temp_dir().join(format!("pot-msb-short-{}", std::process::id()));
        let _ = pot_backend::files::remove_tree(&d);
        let short = d.join("state/m");
        make_dir(&short).unwrap();
        assert_eq!(
            std::fs::metadata(&short).unwrap().permissions().mode() & 0o777,
            0o700
        );
        std::fs::set_permissions(&short, std::fs::Permissions::from_mode(0o777)).unwrap();
        assert!(check_dir(&short).unwrap_err().contains("is writable by others"));
        std::fs::set_permissions(&short, std::fs::Permissions::from_mode(0o700)).unwrap();
        let ln = d.join("ln");
        std::os::unix::fs::symlink(&short, &ln).unwrap();
        assert!(check_dir(&ln).unwrap_err().contains("is a link"));
        assert!(make_dir(&ln).unwrap_err().contains("is a link"));
        // links: made, taken again when they name the target, never replaced, removed only while they name it
        let (a, b) = (d.join("run/home"), d.join("other/home"));
        let l = short.join("0a1b2c3d");
        link(&l, &a).unwrap();
        link(&l, &a).unwrap();
        assert!(link(&l, &b).unwrap_err().contains("is there already"));
        assert_eq!(std::fs::read_link(&l).unwrap(), a);
        unlink(&l, &b).unwrap();
        assert!(l.symlink_metadata().is_ok());
        unlink(&l, &a).unwrap();
        assert!(l.symlink_metadata().is_err());
        unlink(&l, &a).unwrap();
        // a file in the way is never removed
        std::fs::write(&l, "").unwrap();
        assert!(link(&l, &a).unwrap_err().contains("is there already"));
        unlink(&l, &a).unwrap();
        assert!(l.is_file());
        pot_backend::files::remove_tree(&d).unwrap();
    }
}
