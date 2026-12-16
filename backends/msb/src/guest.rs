//! What runs in the guest, each script as `SHELL -c SCRIPT pot-msb ARGS…` through one `msb exec`: every value is a
//! positional argument or comes on stdin, never spliced into the script's text. The first argument is always the
//! script's `PATH` (store paths the guest's store shares), so nothing the run's user can write is ever looked up by
//! a script guest root runs.
//!
//! The order (design §2, run): [`SETUP`] (root) prints the guest's kernel and boot id, which the host checks before
//! anything of the run's enters the VM; [`POLICY`] (root); the seed (`tar` as the user); [`PINS`] (root); with any
//! vsock route, [`RELAYS`] (root); [`ENV`] (the user); [`ENTRY`] (the user: the command); [`KILL`] (the user); the collect, [`STATUS`], [`GITS`], [`BUNDLE`]
//! (the user).

/// Root, first: `PATH UID GID USER GROUP HOME SHELL CACERT SH ENV WORKSPACE…`. Prints the guest's kernel release and
/// boot id (two lines). Turns user namespaces off in the guest (container.md's L1 rule: no `unshare` route past the
/// pins), adds the user and group, places the CA bundle, `/bin/sh` and `/usr/bin/env` (links into the store), the
/// home (0700, the user's) and each workspace's path (the user's, and every folder made for it under the home), `/run/pot`,
/// and a tmpfs of the user's for the run's variables; msb's own folders in the guest the user may write
/// (`/.msb/scripts`, `/.msb/tls`, host folders msb shares) are made read-only.
pub const SETUP: &str = concat!(
    r#"set -eu; PATH=$1 u=$2 g=$3 user=$4 group=$5 home=$6 shell=$7 ca=$8 sh=$9 envp=${10}; shift 10; "#,
    r#"read -r k </proc/sys/kernel/osrelease; read -r b </proc/sys/kernel/random/boot_id; printf '%s\n%s\n' "$k" "$b"; "#,
    r#"echo 0 >/proc/sys/user/max_user_namespaces; "#,
    r#"printf '%s:x:%s:%s::%s:%s\n' "$user" "$u" "$g" "$home" "$shell" >>/etc/passwd; "#,
    r#"have=; while IFS=: read -r _ _ id _; do if [ "$id" = "$g" ]; then have=1; fi; done </etc/group; "#,
    r#"if [ -z "$have" ]; then printf '%s:x:%s:\n' "$group" "$g" >>/etc/group; fi; "#,
    r#"mkdir -p /etc/ssl/certs /bin /usr/bin /run/pot /run/pot-env; "#,
    r#"ln -sfn -- "$ca" /etc/ssl/certs/ca-certificates.crt; ln -sfn -- "$sh" /bin/sh; ln -sfn -- "$envp" /usr/bin/env; "#,
    r#"mount -t tmpfs -o "mode=0700,uid=$u,gid=$g,size=4m,nosuid,nodev" pot-env /run/pot-env; "#,
    r#"for d in /.msb/scripts /.msb/tls; do if [ -d "$d" ]; then mount --bind "$d" "$d"; mount -o remount,bind,ro "$d"; fi; done; "#,
    r#"mkuser() { local p= c rest=${1#/}; while [ -n "$rest" ]; do c=${rest%%/*}; if [ "$c" = "$rest" ]; then rest=; else rest=${rest#*/}; fi; p=$p/$c; if [ ! -d "$p" ]; then mkdir -- "$p"; case $p in "$home"|"$home"/*|"$1") chown "$u:$g" -- "$p" ;; esac; fi; done; }; "#,
    r#"mkuser "$home"; chown "$u:$g" -- "$home"; chmod 0700 -- "$home"; "#,
    r#"for w; do mkuser "$w"; chown "$u:$g" -- "$w"; done"#
);

/// Root: `PATH HOME UID GID POTBIN HIDDEN`, stdin [`policy_records`]: the run's policy.json, explain.txt and why.json,
/// each written to `/run/pot/` (0444) and bound read-only onto itself, so core's `pot` in the guest knows it is in a
/// run (`inside_run`: policy.json on a read-only mount) and plain `pot explain` and `pot why` read theirs. With POTBIN,
/// the launcher (`/run/pot/launcher`, the run's own pot) and `~/.config/pot/launcher` naming it; `~/.pot-hidden` lists
/// the hidden items (as the other backends place it). Each read-only, root's.
pub const POLICY: &str = concat!(
    r#"set -eu; PATH=$1 home=$2 u=$3 g=$4 potbin=$5 hidden=$6; umask 022; "#,
    r#"ro() { mount --bind -- "$1" "$1"; mount -o remount,bind,ro -- "$1"; }; "#,
    r#"for n in policy.json explain.txt why.json; do IFS= read -r -d '' t || { echo "pot: the run's $n did not arrive" >&2; exit 2; }; "#,
    r#"printf '%s' "$t" >"/run/pot/$n"; chmod 0444 "/run/pot/$n"; ro "/run/pot/$n"; done; "#,
    r#"printf '%s' "$hidden" >"$home/.pot-hidden"; ro "$home/.pot-hidden"; "#,
    r#"if [ -n "$potbin" ]; then ln -sfn -- "$potbin/pot" /run/pot/launcher; "#,
    r#"if [ ! -d "$home/.config" ]; then mkdir -- "$home/.config"; chown "$u:$g" -- "$home/.config"; fi; "#,
    r#"mkdir -p -- "$home/.config/pot"; ln -sfn -- /run/pot/launcher "$home/.config/pot/launcher"; ro "$home/.config/pot"; fi"#
);

/// [`POLICY`]'s stdin: policy.json, explain.txt and why.json (`{}` when the run folder has none, as bwrap writes it),
/// each NUL-terminated (none holds a NUL: JSON and core's text).
pub fn policy_records(policy: &[u8], explain: Option<&[u8]>, why: Option<&[u8]>) -> Vec<u8> {
    let mut out = Vec::new();
    for part in [policy, explain.unwrap_or(b""), why.unwrap_or(b"{}")] {
        out.extend(part.iter().copied().filter(|b| *b != 0));
        out.push(0);
    }
    out
}

/// Root: `PATH UID GID HOME`, stdin NUL-separated records, in order: `P KIND PATH TEXT` (a placeholder, created
/// exclusively, the user's), `D PATH` (a folder bound writable onto itself: a mount point, never renamed or removed),
/// `R PATH` (bound read-only onto itself), `F TARGET SOURCE` (a fixed file in the home: SOURCE, from the store,
/// bound read-only at TARGET). The user, holding no capability and no user namespace, can't undo a bind.
pub const PINS: &str = concat!(
    r#"set -eu; PATH=$1 u=$2 g=$3 home=$4; "#,
    r#"ro() { mount --bind -- "$1" "$1"; mount -o remount,bind,ro -- "$1"; }; "#,
    r#"mkuser() { local p= c rest=${1#/}; while [ -n "$rest" ]; do c=${rest%%/*}; if [ "$c" = "$rest" ]; then rest=; else rest=${rest#*/}; fi; p=$p/$c; if [ ! -d "$p" ]; then mkdir -- "$p"; case $p in "$home"|"$home"/*) chown "$u:$g" -- "$p" ;; esac; fi; done; }; "#,
    r#"while IFS= read -r -d '' k; do case $k in "#,
    r#"P) IFS= read -r -d '' kind; IFS= read -r -d '' p; IFS= read -r -d '' t; "#,
    r#"if [ "$kind" = folder ]; then mkdir -- "$p"; else (set -C; printf '%s' "$t" >"$p"); fi; chown -h "$u:$g" -- "$p" ;; "#,
    r#"D) IFS= read -r -d '' p; mount --bind -- "$p" "$p" ;; "#,
    r#"R) IFS= read -r -d '' p; ro "$p" ;; "#,
    r#"F) IFS= read -r -d '' t; IFS= read -r -d '' s; mkuser "${t%/*}"; (set -C; : >"$t"); mount --bind -- "$s" "$t"; mount -o remount,bind,ro -- "$t" ;; "#,
    r#"*) echo "pot: a pin record this script does not know" >&2; exit 2 ;; esac; done"#
);

/// Root, after [`PINS`] and before [`ENV`], with any vsock route (design §4): `PATH UID GID SOCAT PYTHON SHIM
/// ROUTE…`, each ROUTE a guest end of [`crate::vsock::PORTS`]: `tcp:3128` (127.0.0.1:3128, pot's proxy) or
/// `unix:NAME:PORT` (`/run/pot/NAME.sock`, NAME `relay`, `git` or `nix`). Every route is checked before anything
/// starts. With status.relay or git.fetch, the shims (`workmux`, `pot-ssh`: bwrap's text, `exec PYTHON -I -S SHIM
/// workmux|ssh "$@"`) are made in `/run/pot/bin` (refused if it is there), 0555 root's, the folder bound read-only
/// onto itself. Then one socat per route, as guest root, detached (`start`: `setsid -f`, stdio `/dev/null`), relaying
/// each connection to CID 2 (the host), PORT; a socket is the user's, 0600 (a convenience: any guest process can
/// open `AF_VSOCK` to CID 2 itself, and every route is the run's). [`ENTRY`]'s and [`KILL`]'s `kill -1` are the
/// user's and can't signal them; they live until the VM stops. It waits up to 3 s for each to listen (127.0.0.1:PORT
/// in `/proc/net/tcp`, each socket), else exit 2: `the guest's relays did not start`.
///
/// Should a `setsid -f` relay not outlive its `msb exec`, `start` becomes `"$@" </dev/null >/dev/null 2>&1 &` and
/// the script ends with `wait`, run by one long-lived root `msb exec` that the run keeps until the command ends.
/// Only ever in the guest.
pub const RELAYS: &str = concat!(
    r#"set -eu; PATH=$1 u=$2 g=$3 socat=$4 py=$5 shim=$6; shift 6; umask 022; "#,
    r#"bad() { echo "pot: $1" >&2; exit 2; }; "#,
    r#"ro() { mount --bind -- "$1" "$1"; mount -o remount,bind,ro -- "$1"; }; "#,
    r#"case $u in ''|*[!0-9]*) bad "the relays' uid is not a number" ;; esac; case $g in ''|*[!0-9]*) bad "the relays' gid is not a number" ;; esac; "#,
    r#"shims=(); for r; do case $r in "#,
    r#"tcp:*) p=${r#tcp:} ;; unix:relay:*|unix:git:*|unix:nix:*) p=${r#unix:*:} ;; *) bad "a relay this script does not know: $r" ;; esac; "#,
    r#"case $p in ''|*[!0-9]*) bad "a relay this script does not know: $r" ;; esac; "#,
    r#"case $r in unix:relay:*) shims+=(workmux:workmux) ;; unix:git:*) shims+=(pot-ssh:ssh) ;; esac; done; "#,
    r#"chown 0:0 /run/pot; chmod 0755 /run/pot; "#,
    r#"if [ "${#shims[@]}" != 0 ]; then mkdir -- /run/pot/bin || bad "/run/pot/bin is there already"; "#,
    r#"for s in "${shims[@]}"; do printf '#!/bin/sh\nexec %s -I -S %s %s "$@"\n' "$py" "$shim" "${s#*:}" >"/run/pot/bin/${s%%:*}"; "#,
    r#"chmod 0555 "/run/pot/bin/${s%%:*}"; done; ro /run/pot/bin; fi; "#,
    r#"start() { setsid -f "$@" </dev/null >/dev/null 2>&1; }; "#,
    r#"for r; do case $r in "#,
    r#"tcp:*) p=${r#tcp:}; start "$socat" -lf /dev/null "TCP-LISTEN:$p,bind=127.0.0.1,fork,reuseaddr" "VSOCK-CONNECT:2:$p" ;; "#,
    r#"unix:*) n=${r#unix:}; n=${n%%:*}; p=${r#unix:*:}; "#,
    r#"start "$socat" -lf /dev/null "UNIX-LISTEN:/run/pot/$n.sock,fork,unlink-early,mode=600,user=$u,group=$g" "VSOCK-CONNECT:2:$p" ;; "#,
    r#"esac; done; "#,
    r#"listening() { local _ a st; while read -r _ a _ st _; do [ "$a $st" != "$1 0A" ] || return 0; done </proc/net/tcp; return 1; }; "#,
    r#"up() { local r n; for r; do case $r in "#,
    r#"tcp:*) listening "0100007F:$(printf %04X "${r#tcp:}")" || return 1 ;; "#,
    r#"unix:*) n=${r#unix:}; [ -S "/run/pot/${n%%:*}.sock" ] || return 1 ;; esac; done; }; "#,
    r#"i=0; until up "$@"; do i=$((i + 1)); [ "$i" -lt 300 ] || bad "the guest's relays did not start"; sleep 0.01; done"#
);

/// The user: `PATH`, stdin the run's variables as NUL-separated records, written to the user's tmpfs (never the VM's
/// disk), for [`ENTRY`].
pub const ENV: &str = r"set -eu; PATH=$1; umask 077; cat >/run/pot-env/env";

/// Where [`ENV`] writes the records.
pub const ENV_FILE: &str = "/run/pot-env/env";

/// The user, the command: `RECORDS N NAMES… ENV CWD ARGV`. Reads the records (`NAME=value`, or `NAME` for a variable
/// that stays unset, in NAMES' order, then `.`), empties their file, and refuses (125) any other stream. The command's
/// environment is the records and nothing else: `ENV -i -C CWD -- RECORDS… ARGV`, which execs ARGV with exactly
/// that environment, so nothing msb or bash set reaches it and bash never takes a record's name as its own (BASHOPTS,
/// SHELLOPTS, PWD, SHLVL, `_`: each the record's value). The values are `env`'s arguments in the guest only: what the
/// run's user can read there, it can read in the command's own `/proc/PID/environ`; msb's command line on the host
/// holds none. The command runs as bash's child, so its status is a shell's (128 + a signal: msb says 255 for any
/// signal); when it ends, every other process of the user's goes too (`kill -KILL -1`: a background child holding the
/// output open would keep `msb exec` from returning, and the look must see the clone still).
/// Only ever in the guest: on a host it kills everything the user has running (the tests' `run` isolates it).
pub const ENTRY: &str = concat!(
    r#"__pot_f=$1 __pot_n=$2; shift 2; __pot_names=("${@:1:__pot_n}"); shift "$__pot_n"; __pot_env=$1 __pot_cwd=$2; shift 2; "#,
    r#"__pot_recs=(); __pot_whole=; __pot_i=0; "#,
    r#"exec {__pot_fd}<"$__pot_f" || exit 125; "#,
    r#"while IFS= read -r -d '' -u "$__pot_fd" __pot_r; do "#,
    r#"if [ "$__pot_r" = . ]; then [ "$__pot_i" = "$__pot_n" ] && __pot_whole=1; break; fi; "#,
    r#"[ "$__pot_i" -lt "$__pot_n" ] && [ "${__pot_r%%=*}" = "${__pot_names[__pot_i]}" ] || break; "#,
    r#"case $__pot_r in *=*) __pot_recs+=("$__pot_r") ;; esac; __pot_i=$((__pot_i + 1)); done; "#,
    r#"exec {__pot_fd}<&-; : >"$__pot_f"; "#,
    r#"[ "$__pot_whole" = 1 ] || { echo "pot: the run's variables did not arrive as planned: nothing runs" >&2; exit 125; }; "#,
    r#"trap : INT TERM HUP QUIT; "$__pot_env" -i -C "$__pot_cwd" -- "${__pot_recs[@]}" "$@"; __pot_s=$?; kill -KILL -1 2>/dev/null; exit "$__pot_s""#
);

/// The user: `PATH SECONDS`. Every process of the user's gets SIGTERM, then SIGKILL once none is left or after
/// SECONDS: nothing of the run's goes on before the look (the container's "only once the container is gone", N7).
/// Only ever in the guest, as [`ENTRY`].
pub const KILL: &str = concat!(
    r#"PATH=$1 n=$(($2 * 10)); kill -TERM -1 2>/dev/null; "#,
    r#"others() { local d; for d in /proc/[0-9]*; do [ "${d#/proc/}" = "$$" ] && continue; [ -O "$d" ] && return 0; done; return 1; }; "#,
    r#"i=0; while others && [ "$i" -lt "$n" ]; do sleep 0.1; i=$((i + 1)); done; kill -KILL -1 2>/dev/null; exit 0"#
);

/// The user: `PATH WORKSPACE`; stdout the clone's status (bwrap's `clone_after`'s, read in the guest).
pub const STATUS: &str = concat!(
    r#"PATH=$1; "#,
    r#"export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null HOME=/nonexistent; "#,
    r#"exec git -C "$2" -c core.hooksPath=/dev/null -c core.fsmonitor=false --no-optional-locks status --porcelain --ignore-submodules=dirty"#
);

/// The user: `PATH WORKSPACE`; stdout each `.git` under the workspace, relative to it, NUL-separated (never through a
/// link: bash's `**` follows none).
pub const GITS: &str = r#"PATH=$1; cd -- "$2" || exit 2; shopt -s globstar dotglob nullglob; for p in **/.git; do printf '%s\0' "$p"; done"#;

/// The user: `PATH GITDIR BASE`; stdout a bundle of HEAD and every branch, less what BASE holds; exit 3 when there
/// is nothing past BASE, or no GITDIR (no bundle).
pub const BUNDLE: &str = concat!(
    r#"PATH=$1 gd=$2 base=$3; [ -d "$gd" ] || exit 3; "#,
    r#"export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null HOME=/nonexistent; "#,
    r#"n=$(git --git-dir="$gd" -c core.hooksPath=/dev/null -c core.fsmonitor=false rev-list --count HEAD --branches --not "$base") || exit 2; "#,
    r#"[ "$n" != 0 ] || exit 3; "#,
    r#"exec git --git-dir="$gd" -c core.hooksPath=/dev/null -c core.fsmonitor=false bundle create -q - HEAD --branches --not "$base""#
);

/// The user: `PATH`; stdout the guest's kernel release and boot id, a line each (the collect records them).
pub const FACTS: &str = r#"PATH=$1; read -r k </proc/sys/kernel/osrelease; read -r b </proc/sys/kernel/random/boot_id; printf '%s\n%s\n' "$k" "$b""#;

/// The user: `PATH WORKSPACE`; stdout the clone's HEAD (the seed's check against the clone's base).
pub const HEAD: &str = concat!(
    r#"PATH=$1; "#,
    r#"export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null HOME=/nonexistent; "#,
    r#"exec git -C "$2" -c core.hooksPath=/dev/null -c core.fsmonitor=false rev-parse --verify HEAD"#
);

/// The scripts by name, for `prepare --print`.
pub const ALL: &[(&str, &str)] = &[
    ("setup (root)", SETUP),
    ("policy (root)", POLICY),
    ("pins (root)", PINS),
    ("relays (root)", RELAYS),
    ("env (the user)", ENV),
    ("entry (the user)", ENTRY),
    ("kill (the user)", KILL),
    ("head (the user)", HEAD),
    ("facts (the user)", FACTS),
    ("status (the user)", STATUS),
    ("gits (the user)", GITS),
    ("bundle (the user)", BUNDLE),
];

/// One pin record for [`PINS`]' stdin.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
#[serde(tag = "op", rename_all = "lowercase")]
pub enum Pin {
    Placeholder {
        path: String,
        folder: bool,
        text: String,
    },
    Dir {
        path: String,
    },
    Ro {
        path: String,
    },
    File {
        target: String,
        source: String,
    },
}

/// [`PINS`]' stdin: each record's fields NUL-terminated.
pub fn pin_records(pins: &[Pin]) -> Vec<u8> {
    let mut out = Vec::new();
    let mut put = |s: &str| {
        out.extend_from_slice(s.as_bytes());
        out.push(0);
    };
    for p in pins {
        match p {
            Pin::Placeholder { path, folder, text } => {
                put("P");
                put(if *folder { "folder" } else { "file" });
                put(path);
                put(text);
            }
            Pin::Dir { path } => {
                put("D");
                put(path);
            }
            Pin::Ro { path } => {
                put("R");
                put(path);
            }
            Pin::File { target, source } => {
                put("F");
                put(target);
                put(source);
            }
        }
    }
    out
}

/// [`ENTRY`]'s records: each name's `NAME=value`, or `NAME` (it stays unset), then the sentinel `.`.
pub fn env_records(recs: &[(String, Option<std::ffi::OsString>)]) -> Vec<u8> {
    use std::os::unix::ffi::OsStrExt as _;
    let mut out = Vec::new();
    for (n, v) in recs {
        out.extend_from_slice(n.as_bytes());
        if let Some(v) = v {
            out.push(b'=');
            out.extend_from_slice(v.as_bytes());
        }
        out.push(0);
    }
    out.extend_from_slice(b".\0");
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    #[cfg(target_os = "linux")]
    use std::process::{Command, Stdio};

    /// NAME on PATH (the dev shell's, the check's), else none.
    #[cfg(target_os = "linux")]
    fn on_path(name: &str) -> Option<std::path::PathBuf> {
        let path = std::env::var_os("PATH")?;
        std::env::split_paths(&path)
            .map(|d| d.join(name))
            .find(|p| p.is_file())
    }

    /// A bash that is PID 1 of its own PID namespace. The scripts are the guest's, and some end with `kill -KILL -1`:
    /// on the host that is every process of the user's (it took down a whole login session once). None where there is
    /// no bash or unshare, or no such namespace: the tests then pass without running, and say so. Linux only, as is
    /// every test that runs a script: elsewhere there is no PID namespace to hold one, so none is compiled there
    /// (`no_script_runs_off_linux`).
    #[cfg(target_os = "linux")]
    fn isolated() -> Option<Command> {
        let (unshare, bash) = (on_path("unshare")?, on_path("bash")?);
        let cmd = || {
            let mut c = Command::new(&unshare);
            // only PATH: a failed assertion prints what the script saw, never the caller's secrets
            c.env_clear()
                .env("PATH", std::env::var_os("PATH").unwrap_or_default());
            c.args([
                "--user",
                "--map-current-user",
                "--pid",
                "--fork",
                "--kill-child",
                "--mount-proc",
                "--",
            ]);
            c.arg(&bash).arg("-c");
            c
        };
        let ok = cmd()
            .arg(r#"[ "$$" = 1 ]"#)
            .output()
            .is_ok_and(|o| o.status.success());
        ok.then(cmd)
    }

    /// Run a guest's script, never in the host's PID namespace: the bash that would run it checks that it is PID 1
    /// first, so a change to the isolation refuses (99) instead of killing.
    #[cfg(target_os = "linux")]
    fn run(script: &str, args: &[&str], stdin: &[u8]) -> Option<(i32, String, String)> {
        use std::io::Write as _;
        let Some(mut c) = isolated() else {
            eprintln!(
                "skipped: no PID namespace of its own for the guest's script (bash, unshare, user namespaces)"
            );
            return None;
        };
        let mut c = c
            .arg(r#"[ "$$" = 1 ] || exit 99; s=$1; shift; exec "$BASH" -c "$s" pot-msb "$@""#)
            .arg("isolated")
            .arg(script)
            .args(args)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        c.stdin.take().unwrap().write_all(stdin).unwrap();
        let o = c.wait_with_output().unwrap();
        Some((
            o.status.code().unwrap_or(-1),
            String::from_utf8_lossy(&o.stdout).into_owned(),
            String::from_utf8_lossy(&o.stderr).into_owned(),
        ))
    }

    #[cfg(target_os = "linux")]
    fn tmp(name: &str) -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!("pot-msb-guest-{name}-{}", std::process::id()));
        let _ = pot_backend::files::remove_tree(&d);
        std::fs::create_dir(&d).unwrap();
        d
    }

    /// The command's environment is the records, exactly (a value holding shell syntax, a newline and `=` among them):
    /// bash's special names are the records' values (BASHOPTS and SHELLOPTS, which bash won't unset or set, PWD, SHLVL
    /// and `_`, which it sets for what it runs), nothing msb or bash set is there, the records' file is emptied, and
    /// the command runs as bash's child, with its status.
    #[cfg(target_os = "linux")]
    #[test]
    fn the_entry_takes_its_variables_from_the_records_only() {
        let d = tmp("entry");
        let f = d.join("env");
        let recs = env_records(&[
            ("A".into(), Some("$(touch /tmp/no) 'it''s'\nb=c".into())),
            ("UNSET".into(), None),
            ("PATH".into(), Some("/nonexistent".into())),
            ("BASHOPTS".into(), Some("mine".into())),
            ("SHELLOPTS".into(), Some("mine too".into())),
            ("PWD".into(), Some("/elsewhere".into())),
            ("SHLVL".into(), Some("9".into())),
            ("_".into(), Some("underscore".into())),
        ]);
        std::fs::write(&f, recs).unwrap();
        let env = on_path("env").unwrap();
        let env = env.to_str().unwrap();
        let args = [
            f.to_str().unwrap(),
            "8",
            "A",
            "UNSET",
            "PATH",
            "BASHOPTS",
            "SHELLOPTS",
            "PWD",
            "SHLVL",
            "_",
            env,
            "/",
            env,
            "-0",
        ];
        // KRUN_BOOT_START_NS stands for msb's variables, whatever their first letter: gone
        let Some((code, out, err)) = run(
            &format!("export KRUN_BOOT_START_NS=1 TERM=linux lower=1 _u=1 Z9=1; {ENTRY}"),
            &args,
            b"",
        ) else {
            return;
        };
        assert_eq!(code, 0, "{err}");
        let mut got: Vec<&str> = out.split('\0').filter(|s| !s.is_empty()).collect();
        got.sort_unstable();
        assert_eq!(
            got,
            [
                "A=$(touch /tmp/no) 'it''s'\nb=c",
                "BASHOPTS=mine",
                "PATH=/nonexistent",
                "PWD=/elsewhere",
                "SHELLOPTS=mine too",
                "SHLVL=9",
                "_=underscore"
            ]
        );
        assert_eq!(std::fs::read(&f).unwrap(), b"");
        // a record out of order, or no sentinel: nothing runs
        std::fs::write(&f, b"B=1\0.\0").unwrap();
        let (code, _, err) = run(
            ENTRY,
            &[f.to_str().unwrap(), "1", "A", env, "/", "/bin/true"],
            b"",
        )
        .unwrap();
        assert_eq!(code, 125);
        assert!(err.contains("did not arrive as planned"), "{err}");
        // a signal's status is a shell's (no record, so no PATH: the program by its path), in CWD
        std::fs::write(&f, b".\0").unwrap();
        let sh = on_path("sh").unwrap();
        let (code, out, _) = run(
            ENTRY,
            &[
                f.to_str().unwrap(),
                "0",
                env,
                d.to_str().unwrap(),
                sh.to_str().unwrap(),
                "-c",
                "echo \"$(pwd -P)\"; kill -TERM $$",
            ],
            b"",
        )
        .unwrap();
        assert_eq!(code, 143);
        assert_eq!(out.trim(), std::fs::canonicalize(&d).unwrap().to_str().unwrap());
        let _ = pot_backend::files::remove_tree(&d);
    }

    /// policy.json, explain.txt and why.json reach the policy script as three NUL-terminated records, in that order
    /// (why.json `{}` and explain.txt empty when the run folder has none).
    #[test]
    fn the_policy_records() {
        let recs = policy_records(b"{\"a\": 1}\n", Some(b"line 1\nline 2\n"), None);
        assert_eq!(recs, b"{\"a\": 1}\n\0line 1\nline 2\n\0{}\0");
        assert!(
            POLICY.contains(r#"ro "/run/pot/$n""#),
            "policy.json is bound read-only (inside_run)"
        );
    }

    /// The policy script's loop reads each of those records back whole.
    #[cfg(target_os = "linux")]
    #[test]
    fn the_policy_files_arrive_whole() {
        let recs = policy_records(b"{\"a\": 1}\n", Some(b"line 1\nline 2\n"), None);
        // the script's loop, reading the same records into files (no mount)
        let d = tmp("policy");
        let script = r#"cd "$1"; for n in policy.json explain.txt why.json; do IFS= read -r -d '' t || exit 2; printf '%s' "$t" >"$n"; done"#;
        if run(script, &[d.to_str().unwrap()], &recs).is_none() {
            return;
        }
        assert_eq!(std::fs::read(d.join("policy.json")).unwrap(), b"{\"a\": 1}\n");
        assert_eq!(std::fs::read(d.join("explain.txt")).unwrap(), b"line 1\nline 2\n");
        assert_eq!(std::fs::read(d.join("why.json")).unwrap(), b"{}");
        let _ = pot_backend::files::remove_tree(&d);
    }

    /// Every value is positional: a path with shell syntax round-trips through the pins' records as itself.
    #[cfg(target_os = "linux")]
    #[test]
    fn pin_records_carry_any_path() {
        let d = tmp("pins");
        let odd = d.join("a b$(x)'\"\n;c");
        let recs = pin_records(&[Pin::Placeholder {
            path: odd.to_string_lossy().into_owned(),
            folder: false,
            text: "held\n".into(),
        }]);
        // only the placeholder (no mount): the script's loop, reading the same records
        let script = r#"while IFS= read -r -d '' k; do IFS= read -r -d '' kind; IFS= read -r -d '' p; IFS= read -r -d '' t; (set -C; printf '%s' "$t" >"$p"); done"#;
        if run(script, &[], &recs).is_none() {
            return;
        }
        assert_eq!(std::fs::read_to_string(&odd).unwrap(), "held\n");
        // exclusively: a second time refuses (it appeared after pot resolved the pins)
        let (code, _, _) = run(script, &[], &recs).unwrap();
        assert_ne!(code, 0);
        let _ = pot_backend::files::remove_tree(&d);
    }

    #[test]
    fn the_scripts_take_their_path_first_and_git_reads_no_config_of_the_runs() {
        for (name, s) in ALL {
            if *name != "entry (the user)" {
                assert!(s.contains("PATH=$1"), "{name}");
            }
        }
        for s in [STATUS, BUNDLE, HEAD] {
            assert!(
                s.contains("export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null"),
                "{s}"
            );
            assert!(
                s.contains("core.hooksPath=/dev/null") && s.contains("core.fsmonitor=false"),
                "{s}"
            );
        }
    }

    /// Design §4, by its text only (RELAYS is the guest's root and never runs here): every route checked first, the
    /// shims bound read-only in a folder that must not be there, each relay detached as root with stdio /dev/null,
    /// relaying to the host's CID 2, the wait, exit 2; nothing in it signals a process.
    #[test]
    fn the_relays_script_by_its_text() {
        let s = RELAYS;
        assert!(
            s.starts_with("set -eu; PATH=$1 u=$2 g=$3 socat=$4 py=$5 shim=$6; shift 6;"),
            "{s}"
        );
        let checked = s.find("bad \"a relay this script does not know").unwrap();
        let started = s.find("start \"$socat\"").unwrap();
        assert!(checked < s.find("mkdir").unwrap() && checked < started);
        for want in [
            "mkdir -- /run/pot/bin || bad",
            r#"exec %s -I -S %s %s "$@"\n' "$py" "$shim" "${s#*:}""#,
            "shims+=(workmux:workmux)",
            "shims+=(pot-ssh:ssh)",
            "chmod 0555",
            "ro /run/pot/bin",
            "chown 0:0 /run/pot; chmod 0755 /run/pot;",
            r#"start() { setsid -f "$@" </dev/null >/dev/null 2>&1; }"#,
            r#""TCP-LISTEN:$p,bind=127.0.0.1,fork,reuseaddr" "VSOCK-CONNECT:2:$p""#,
            r#""UNIX-LISTEN:/run/pot/$n.sock,fork,unlink-early,mode=600,user=$u,group=$g" "VSOCK-CONNECT:2:$p""#,
            "-lf /dev/null",
            "</proc/net/tcp",
            r#"listening "0100007F:$(printf %04X "${r#tcp:}")""#,
            r#"[ -S "/run/pot/${n%%:*}.sock" ]"#,
            r#"[ "$i" -lt 300 ] || bad "the guest's relays did not start"; sleep 0.01"#,
            r#"bad() { echo "pot: $1" >&2; exit 2; }"#,
        ] {
            assert!(s.contains(want), "{want}");
        }
        assert!(!s.contains("kill"), "{s}");
        assert!(!s.contains("mkdir -p"), "{s}");
        // the guest ends it takes are the vsock table's
        for p in crate::vsock::PORTS {
            let name = p.guest.split(':').nth(1).unwrap();
            if p.guest.starts_with("unix:") {
                assert!(s.contains(&format!("unix:{name}:*")), "{name}");
            }
        }
        let names: Vec<&str> = ALL.iter().map(|(n, _)| *n).collect();
        let at = |n: &str| names.iter().position(|x| *x == n).unwrap();
        assert!(at("pins (root)") < at("relays (root)") && at("relays (root)") < at("env (the user)"));
    }

    /// The gits list: every `.git` under the workspace, relative, never through a link.
    #[cfg(target_os = "linux")]
    #[test]
    fn gits_lists_each_git_dir_and_follows_no_link() {
        let d = tmp("gits");
        std::fs::create_dir_all(d.join("w/.git")).unwrap();
        std::fs::create_dir_all(d.join("w/sub/.git")).unwrap();
        std::fs::create_dir_all(d.join("elsewhere/.git")).unwrap();
        std::os::unix::fs::symlink(d.join("elsewhere"), d.join("w/ln")).unwrap();
        let Some((code, out, _)) = run(GITS, &["/nonexistent", d.join("w").to_str().unwrap()], b"") else {
            return;
        };
        assert_eq!(code, 0);
        let mut got: Vec<&str> = out.split('\0').filter(|s| !s.is_empty()).collect();
        got.sort_unstable();
        assert_eq!(got, [".git", "sub/.git"]);
        let _ = pot_backend::files::remove_tree(&d);
    }

    /// Off Linux no test runs a guest's script: there is no PID namespace to hold its `kill -KILL -1`, which on the
    /// host would end every process of the user's. The runner and every test that calls it are compiled on Linux
    /// alone; this test stands in for them, so that a test run off Linux says so.
    #[cfg(not(target_os = "linux"))]
    #[test]
    fn no_script_runs_off_linux() {
        eprintln!("the guest's scripts are run only on Linux, each in a PID namespace of its own");
        assert!(ENTRY.contains("kill -KILL -1") && KILL.contains("kill -KILL -1"));
    }
}
