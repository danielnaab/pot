---
status: draft
---
# pot-msb on macOS

The msb backend on Apple-silicon macOS ([the msb backend](../msb.md#macos)): its probe's first checks, a config
built for the other OS, and what `prepare` says to a macOS run, `--print` included. These transcripts run on macOS
only (`backends/msb/tests/transcripts.rs` skips them elsewhere, and skips the Linux pages here); a Mac whose msb
boots VMs is tested by `backends/msb/tests/vm/macos.rs` instead.

They run in `macos.in/`. `config.json` is a darwin root's: host paths (darwin) and guest paths (Linux) named apart,
the guest's programs in its own base, guest and shim closures (each guest program must be in the run's store), and
`bin/msb` probe's stand-in (`--version` only). The run folders are the [refusals](refusals.md)' clone policy,
made macOS's (`system` `aarch64-linux`, each package a Linux build, `closure-store` proved), and a launch.json whose
closure holds those packages and whose `guestStore` names the run's own guest store, written by the test before the
pages run. No store path named here exists: `prepare --print` checks the guest store's path, not what it holds,
which `prepare` checks.

## Probe

msb and sandbox-exec are named, absolute files; a config built for Linux is refused whatever else it says; the
pinned msb is checked by its code signature, which the stand-in lacks:

```console
$ pot-msb --config linux-key.json probe .
{"error":"the backend's --config linux-key.json has a Linux key (bwrap): this pot-msb is macOS's, and a config built for one OS fails closed on the other","guarantees":[]}

$ pot-msb --config no-sandbox.json probe .
{"error":"the backend's --config names no sandboxExec program: give its absolute path (pot-msb never runs a sandbox-exec it finds on PATH)","guarantees":[]}

$ pot-msb --config config.json probe .
{"error":"msb has no code signature that codesign can read (the pinned build's identifier is msb-55554944e6c7309cd30536eaadec7def3171b8a4)","guarantees":[]}

```

## Refusals

A run's packages are aarch64-linux builds, which pot names in the policy (`system`) and puts in the run's own guest
store. A package not in that store (here a kit's darwin build), the nix binding, a policy naming no system (its
packages are the host's), and a launch.json naming no guest store, or one that is not a store path, are refused
before anything is placed (so is a guest program the config names outside the run's store, `the guest's KEY (…)`:
[msb.md](../msb.md#refusals-on-macos)):

```console
$ pot-msb --config config.json prepare --print darwin-package
? 1
pot (vm): the msb backend does not carry out yet: a package built for macOS (/nix/store/k0k0k0k0k0k0k0k0k0k0k0k0k0k0k0k0-kit-tool, from kit repo:/tmp/pot-test/nc): not in the run's Linux store (the msb backend on macOS runs packages built for aarch64-linux only)

$ pot-msb --config config.json prepare --print nix
? 1
pot (vm): the msb backend does not carry out yet: a nix binding (the msb backend on macOS has no nix relay)

$ pot-msb --config config.json prepare --print no-system
? 1
pot (vm): the msb backend does not carry out yet: packages built for the host (policy.json names no system: the msb backend on macOS runs packages built for aarch64-linux only)

$ pot-msb --config config.json prepare --print no-store
? 1
pot (vm): the msb backend does not carry out yet: no guest store (launch.json names no guestStore: on macOS pot builds each run's own)

$ pot-msb --config config.json prepare --print not-a-store
? 1
pot (vm): the msb backend does not carry out yet: a guest store that is not a store path (/tmp/pot-test/guest-store)

$ pot-msb --config long-short.json prepare --print clone
? 1
pot (vm): the msb backend's short folder (/tmp/ssssssssssssssssssssssssssssssssssssssss/00000000) is too long for macOS's socket paths (54 bytes; 51 at most): set programs.pot.stateDir shorter

```

## The plan

Every msb runs under the backend's Seatbelt profile; the guest's store is the run's guest store, whole; each package
is on `PATH` as the policy names it; no guest launcher:

```console
$ pot-msb --config config.json prepare --print clone
# the msb backend's commands for this run (pot explain --backend-command); NAME is pot-RUN and 8 random hex digits
# each msb runs under Seatbelt, with umask 077 and an environment of HOME and MSB_HOME (SHORTDIR/ID, a link to $RUNDIR/msb/home; ID is NAME's random part), TMPDIR (SHORTDIR/ID/tmp) and PATH=/nonexistent, as: /usr/bin/sandbox-exec -f '$RUNDIR/msb/msb.sb' -D MSB_PKG=[CWD]/bin/msb -D 'MSB_HOME=$RUNDIR/msb/home' -D IMAGE=/nix/store/4m1f6x9q2kz7v8b3c0d5e1g7h2j9k3l4-docker-image-pot-msb-default.tar -D STORE=/nix/store/0123456789abcdfghijklmnpqrsvwxyz-pot-guest-store -D 'VSOCK=$RUNDIR/msb/vsock' -D VSOCK_LINK=SHORTDIR -D LINK_HOME=SHORTDIR/ID -D LINK_VSOCK=SHORTDIR/IDv -D MSB_ID=msb-55554944e6c7309cd30536eaadec7def3171b8a4 -D TTY=/dev/null [CWD]/bin/msb ARGS
# SHORTDIR is /tmp/pot-test/m; $RUNDIR/msb/msb.sb is the backend's profile (prepare writes it); exec -t gives TTY the caller's terminal, and an exec without one runs in a process group of its own
# the helpers' supervisor, pot-msb supervise $RUNDIR/msb, in a session of its own, starts the host helpers in it and kills that session, and the run's msb clients, when run ends
msb load -i /nix/store/4m1f6x9q2kz7v8b3c0d5e1g7h2j9k3l4-docker-image-pot-msb-default.tar -t localhost/pot-msb-default:4m1f6x9q2kz7v8b3c0d5e1g7h2j9k3l4
msb create -q --pull never --no-net --name NAME --label pot-run=7446 -c 2 -m 4096M --root-disk 16384M --max-duration 45000s -v /nix/store/0123456789abcdfghijklmnpqrsvwxyz-pot-guest-store:/nix/store:ro localhost/pot-msb-default:4m1f6x9q2kz7v8b3c0d5e1g7h2j9k3l4
msb exec --stream -u 0:0 NAME -- /nix/store/llllllllllllllllllllllllllllllll-bash-interactive-5.3p9/bin/bash -c "$SETUP" pot-msb /nix/store/llllllllllllllllllllllllllllllll-coreutils-9.11/bin:/nix/store/llllllllllllllllllllllllllllllll-util-linux-2.42.4-bin/bin:/nix/store/llllllllllllllllllllllllllllllll-git-minimal-2.54.0/bin:/nix/store/llllllllllllllllllllllllllllllll-gnutar-1.35/bin 1000 100 u users /home/u /nix/store/llllllllllllllllllllllllllllllll-bash-interactive-5.3p9/bin/bash /nix/store/llllllllllllllllllllllllllllllll-nss-cacert-3.131/etc/ssl/certs/ca-bundle.crt /nix/store/llllllllllllllllllllllllllllllll-bash-interactive-5.3p9/bin/sh /nix/store/llllllllllllllllllllllllllllllll-coreutils-9.11/bin/env /tmp/pot-test/nc   # the host checks its kernel and boot id
msb exec --stream -u 0:0 NAME -- /nix/store/llllllllllllllllllllllllllllllll-bash-interactive-5.3p9/bin/bash -c "$POLICY" pot-msb /nix/store/llllllllllllllllllllllllllllllll-coreutils-9.11/bin:/nix/store/llllllllllllllllllllllllllllllll-util-linux-2.42.4-bin/bin:/nix/store/llllllllllllllllllllllllllllllll-git-minimal-2.54.0/bin:/nix/store/llllllllllllllllllllllllllllllll-gnutar-1.35/bin /home/u 1000 100 '' '(the hidden items)' < policy.json explain.txt why.json (NUL-terminated)
/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin/tar -C [CWD]/clone/clone --numeric-owner --no-xattrs --no-acls --one-file-system --anchored --no-wildcards --exclude=./.git/config --exclude=./.git/modules/NAME/config… -cf - .; then the git configs with no URL (remote.*.url, pushurl, submodule.*.url, url.*.insteadOf) | msb exec --stream -u 1000:100 NAME -- /nix/store/llllllllllllllllllllllllllllllll-gnutar-1.35/bin/tar -C /tmp/pot-test/nc --ignore-zeros -xf -
msb exec --stream -u 1000:100 NAME -- /nix/store/llllllllllllllllllllllllllllllll-bash-interactive-5.3p9/bin/bash -c "$HEAD" pot-msb /nix/store/llllllllllllllllllllllllllllllll-coreutils-9.11/bin:/nix/store/llllllllllllllllllllllllllllllll-util-linux-2.42.4-bin/bin:/nix/store/llllllllllllllllllllllllllllllll-git-minimal-2.54.0/bin:/nix/store/llllllllllllllllllllllllllllllll-gnutar-1.35/bin /tmp/pot-test/nc   # must be 4f1c2b7e9a0d3c5b8e6f1a2d4c7b9e0f3a5d8c1b
msb exec --stream -u 0:0 NAME -- /nix/store/llllllllllllllllllllllllllllllll-bash-interactive-5.3p9/bin/bash -c "$PINS" pot-msb /nix/store/llllllllllllllllllllllllllllllll-coreutils-9.11/bin:/nix/store/llllllllllllllllllllllllllllllll-util-linux-2.42.4-bin/bin:/nix/store/llllllllllllllllllllllllllllllll-git-minimal-2.54.0/bin:/nix/store/llllllllllllllllllllllllllllllll-gnutar-1.35/bin 1000 100 /home/u < (the clone's pins: pins.py clone, at prepare; then 0 fixed files in the home)
msb exec --stream -u 1000:100 NAME -- /nix/store/llllllllllllllllllllllllllllllll-bash-interactive-5.3p9/bin/bash -c "$ENV" pot-msb /nix/store/llllllllllllllllllllllllllllllll-coreutils-9.11/bin:/nix/store/llllllllllllllllllllllllllllllll-util-linux-2.42.4-bin/bin:/nix/store/llllllllllllllllllllllllllllllll-git-minimal-2.54.0/bin:/nix/store/llllllllllllllllllllllllllllllll-gnutar-1.35/bin < (the run's variables, NUL-separated: HOME LANG LOGNAME NIX_SSL_CERT_FILE PATH POT POT_CLONE POT_POLICY POT_RUN POT_TOOLS PS1 SHELL SSL_CERT_FILE TERMINFO_DIRS TZ TZDIR USER TERM COLORTERM AGTOK)
msb exec [-t, when stdin is a terminal, else --stream] -u 1000:100 NAME -- /nix/store/llllllllllllllllllllllllllllllll-bash-interactive-5.3p9/bin/bash -c "$ENTRY" pot-msb /run/pot-env/env 20 HOME LANG LOGNAME NIX_SSL_CERT_FILE PATH POT POT_CLONE POT_POLICY POT_RUN POT_TOOLS PS1 SHELL SSL_CERT_FILE TERMINFO_DIRS TZ TZDIR USER TERM COLORTERM AGTOK /nix/store/llllllllllllllllllllllllllllllll-coreutils-9.11/bin/env /tmp/pot-test/nc agent
msb exec --stream -u 1000:100 NAME -- /nix/store/llllllllllllllllllllllllllllllll-bash-interactive-5.3p9/bin/bash -c "$KILL" pot-msb /nix/store/llllllllllllllllllllllllllllllll-coreutils-9.11/bin:/nix/store/llllllllllllllllllllllllllllllll-util-linux-2.42.4-bin/bin:/nix/store/llllllllllllllllllllllllllllllll-git-minimal-2.54.0/bin:/nix/store/llllllllllllllllllllllllllllllll-gnutar-1.35/bin 2   # 10 with SIGTERM, SIGHUP or past maxDuration
msb exec --stream -u 1000:100 NAME -- /nix/store/llllllllllllllllllllllllllllllll-bash-interactive-5.3p9/bin/bash -c "$STATUS" pot-msb /nix/store/llllllllllllllllllllllllllllllll-coreutils-9.11/bin:/nix/store/llllllllllllllllllllllllllllllll-util-linux-2.42.4-bin/bin:/nix/store/llllllllllllllllllllllllllllllll-git-minimal-2.54.0/bin:/nix/store/llllllllllllllllllllllllllllllll-gnutar-1.35/bin /tmp/pot-test/nc > msb/look/status.txt
msb exec --stream -u 1000:100 NAME -- /nix/store/llllllllllllllllllllllllllllllll-bash-interactive-5.3p9/bin/bash -c "$GITS" pot-msb /nix/store/llllllllllllllllllllllllllllllll-coreutils-9.11/bin:/nix/store/llllllllllllllllllllllllllllllll-util-linux-2.42.4-bin/bin:/nix/store/llllllllllllllllllllllllllllllll-git-minimal-2.54.0/bin:/nix/store/llllllllllllllllllllllllllllllll-gnutar-1.35/bin /tmp/pot-test/nc > msb/look/gits.z
msb exec --stream -u 1000:100 NAME -- /nix/store/llllllllllllllllllllllllllllllll-bash-interactive-5.3p9/bin/bash -c "$BUNDLE" pot-msb /nix/store/llllllllllllllllllllllllllllllll-coreutils-9.11/bin:/nix/store/llllllllllllllllllllllllllllllll-util-linux-2.42.4-bin/bin:/nix/store/llllllllllllllllllllllllllllllll-git-minimal-2.54.0/bin:/nix/store/llllllllllllllllllllllllllllllll-gnutar-1.35/bin /tmp/pot-test/nc/.git 4f1c2b7e9a0d3c5b8e6f1a2d4c7b9e0f3a5d8c1b > msb/look/top.bundle
msb exec --stream -u 1000:100 NAME -- /nix/store/llllllllllllllllllllllllllllllll-bash-interactive-5.3p9/bin/bash -c "$BUNDLE" pot-msb /nix/store/llllllllllllllllllllllllllllllll-coreutils-9.11/bin:/nix/store/llllllllllllllllllllllllllllllll-util-linux-2.42.4-bin/bin:/nix/store/llllllllllllllllllllllllllllllll-git-minimal-2.54.0/bin:/nix/store/llllllllllllllllllllllllllllllll-gnutar-1.35/bin /tmp/pot-test/nc/.git/modules/scions/nkp 9e8d7c6b5a4f3e2d1c0b9a8f7e6d5c4b3a2f1e0d > msb/look/scion-scions%2Fnkp.bundle
msb stop NAME; msb rm -f NAME; msb rm -f --label pot-run=7446   # rm once every item is collected
# the guest's scripts
SETUP='set -eu; PATH=$1 u=$2 g=$3 user=$4 group=$5 home=$6 shell=$7 ca=$8 sh=$9 envp=${10}; shift 10; read -r k </proc/sys/kernel/osrelease; read -r b </proc/sys/kernel/random/boot_id; printf '/''%s/n%s/n'/'' "$k" "$b"; echo 0 >/proc/sys/user/max_user_namespaces; printf '/''%s:x:%s:%s::%s:%s/n'/'' "$user" "$u" "$g" "$home" "$shell" >>/etc/passwd; have=; while IFS=: read -r _ _ id _; do if [ "$id" = "$g" ]; then have=1; fi; done </etc/group; if [ -z "$have" ]; then printf '/''%s:x:%s:/n'/'' "$group" "$g" >>/etc/group; fi; mkdir -p /etc/ssl/certs /bin /usr/bin /run/pot /run/pot-env; ln -sfn -- "$ca" /etc/ssl/certs/ca-certificates.crt; ln -sfn -- "$sh" /bin/sh; ln -sfn -- "$envp" /usr/bin/env; mount -t tmpfs -o "mode=0700,uid=$u,gid=$g,size=4m,nosuid,nodev" pot-env /run/pot-env; for d in /.msb/scripts /.msb/tls; do if [ -d "$d" ]; then mount --bind "$d" "$d"; mount -o remount,bind,ro "$d"; fi; done; mkuser() { local p= c rest=${1#/}; while [ -n "$rest" ]; do c=${rest%%/*}; if [ "$c" = "$rest" ]; then rest=; else rest=${rest#*/}; fi; p=$p/$c; if [ ! -d "$p" ]; then mkdir -- "$p"; case $p in "$home"|"$home"/*|"$1") chown "$u:$g" -- "$p" ;; esac; fi; done; }; mkuser "$home"; chown "$u:$g" -- "$home"; chmod 0700 -- "$home"; for w; do mkuser "$w"; chown "$u:$g" -- "$w"; done'   # setup (root)
POLICY='set -eu; PATH=$1 home=$2 u=$3 g=$4 potbin=$5 hidden=$6; umask 022; ro() { mount --bind -- "$1" "$1"; mount -o remount,bind,ro -- "$1"; }; for n in policy.json explain.txt why.json; do IFS= read -r -d '/'''/'' t || { echo "pot: the run'/''s $n did not arrive" >&2; exit 2; }; printf '/''%s'/'' "$t" >"/run/pot/$n"; chmod 0444 "/run/pot/$n"; ro "/run/pot/$n"; done; printf '/''%s'/'' "$hidden" >"$home/.pot-hidden"; ro "$home/.pot-hidden"; if [ -n "$potbin" ]; then ln -sfn -- "$potbin/pot" /run/pot/launcher; if [ ! -d "$home/.config" ]; then mkdir -- "$home/.config"; chown "$u:$g" -- "$home/.config"; fi; mkdir -p -- "$home/.config/pot"; ln -sfn -- /run/pot/launcher "$home/.config/pot/launcher"; ro "$home/.config/pot"; fi'   # policy (root)
PINS='set -eu; PATH=$1 u=$2 g=$3 home=$4; ro() { mount --bind -- "$1" "$1"; mount -o remount,bind,ro -- "$1"; }; mkuser() { local p= c rest=${1#/}; while [ -n "$rest" ]; do c=${rest%%/*}; if [ "$c" = "$rest" ]; then rest=; else rest=${rest#*/}; fi; p=$p/$c; if [ ! -d "$p" ]; then mkdir -- "$p"; case $p in "$home"|"$home"/*) chown "$u:$g" -- "$p" ;; esac; fi; done; }; while IFS= read -r -d '/'''/'' k; do case $k in P) IFS= read -r -d '/'''/'' kind; IFS= read -r -d '/'''/'' p; IFS= read -r -d '/'''/'' t; if [ "$kind" = folder ]; then mkdir -- "$p"; else (set -C; printf '/''%s'/'' "$t" >"$p"); fi; chown -h "$u:$g" -- "$p" ;; D) IFS= read -r -d '/'''/'' p; mount --bind -- "$p" "$p" ;; R) IFS= read -r -d '/'''/'' p; ro "$p" ;; F) IFS= read -r -d '/'''/'' t; IFS= read -r -d '/'''/'' s; mkuser "${t%/*}"; (set -C; : >"$t"); mount --bind -- "$s" "$t"; mount -o remount,bind,ro -- "$t" ;; *) echo "pot: a pin record this script does not know" >&2; exit 2 ;; esac; done'   # pins (root)
RELAYS='set -eu; PATH=$1 u=$2 g=$3 socat=$4 py=$5 shim=$6; shift 6; umask 022; bad() { echo "pot: $1" >&2; exit 2; }; ro() { mount --bind -- "$1" "$1"; mount -o remount,bind,ro -- "$1"; }; case $u in '/'''/''|*[!0-9]*) bad "the relays'/'' uid is not a number" ;; esac; case $g in '/'''/''|*[!0-9]*) bad "the relays'/'' gid is not a number" ;; esac; shims=(); for r; do case $r in tcp:*) p=${r#tcp:} ;; unix:relay:*|unix:git:*|unix:nix:*) p=${r#unix:*:} ;; *) bad "a relay this script does not know: $r" ;; esac; case $p in '/'''/''|*[!0-9]*) bad "a relay this script does not know: $r" ;; esac; case $r in unix:relay:*) shims+=(workmux:workmux) ;; unix:git:*) shims+=(pot-ssh:ssh) ;; esac; done; chown 0:0 /run/pot; chmod 0755 /run/pot; if [ "${#shims[@]}" != 0 ]; then mkdir -- /run/pot/bin || bad "/run/pot/bin is there already"; for s in "${shims[@]}"; do printf '/''#!/bin/sh/nexec %s -I -S %s %s "$@"/n'/'' "$py" "$shim" "${s#*:}" >"/run/pot/bin/${s%%:*}"; chmod 0555 "/run/pot/bin/${s%%:*}"; done; ro /run/pot/bin; fi; start() { setsid -f "$@" </dev/null >/dev/null 2>&1; }; for r; do case $r in tcp:*) p=${r#tcp:}; start "$socat" -lf /dev/null "TCP-LISTEN:$p,bind=127.0.0.1,fork,reuseaddr" "VSOCK-CONNECT:2:$p" ;; unix:*) n=${r#unix:}; n=${n%%:*}; p=${r#unix:*:}; start "$socat" -lf /dev/null "UNIX-LISTEN:/run/pot/$n.sock,fork,unlink-early,mode=600,user=$u,group=$g" "VSOCK-CONNECT:2:$p" ;; esac; done; listening() { local _ a st; while read -r _ a _ st _; do [ "$a $st" != "$1 0A" ] || return 0; done </proc/net/tcp; return 1; }; up() { local r n; for r; do case $r in tcp:*) listening "0100007F:$(printf %04X "${r#tcp:}")" || return 1 ;; unix:*) n=${r#unix:}; [ -S "/run/pot/${n%%:*}.sock" ] || return 1 ;; esac; done; }; i=0; until up "$@"; do i=$((i + 1)); [ "$i" -lt 300 ] || bad "the guest'/''s relays did not start"; sleep 0.01; done'   # relays (root)
ENV='set -eu; PATH=$1; umask 077; cat >/run/pot-env/env'   # env (the user)
ENTRY='__pot_f=$1 __pot_n=$2; shift 2; __pot_names=("${@:1:__pot_n}"); shift "$__pot_n"; __pot_env=$1 __pot_cwd=$2; shift 2; __pot_recs=(); __pot_whole=; __pot_i=0; exec {__pot_fd}<"$__pot_f" || exit 125; while IFS= read -r -d '/'''/'' -u "$__pot_fd" __pot_r; do if [ "$__pot_r" = . ]; then [ "$__pot_i" = "$__pot_n" ] && __pot_whole=1; break; fi; [ "$__pot_i" -lt "$__pot_n" ] && [ "${__pot_r%%=*}" = "${__pot_names[__pot_i]}" ] || break; case $__pot_r in *=*) __pot_recs+=("$__pot_r") ;; esac; __pot_i=$((__pot_i + 1)); done; exec {__pot_fd}<&-; : >"$__pot_f"; [ "$__pot_whole" = 1 ] || { echo "pot: the run'/''s variables did not arrive as planned: nothing runs" >&2; exit 125; }; trap : INT TERM HUP QUIT; "$__pot_env" -i -C "$__pot_cwd" -- "${__pot_recs[@]}" "$@"; __pot_s=$?; kill -KILL -1 2>/dev/null; exit "$__pot_s"'   # entry (the user)
KILL='PATH=$1 n=$(($2 * 10)); kill -TERM -1 2>/dev/null; others() { local d; for d in /proc/[0-9]*; do [ "${d#/proc/}" = "$$" ] && continue; [ -O "$d" ] && return 0; done; return 1; }; i=0; while others && [ "$i" -lt "$n" ]; do sleep 0.1; i=$((i + 1)); done; kill -KILL -1 2>/dev/null; exit 0'   # kill (the user)
HEAD='PATH=$1; export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null HOME=/nonexistent; exec git -C "$2" -c core.hooksPath=/dev/null -c core.fsmonitor=false rev-parse --verify HEAD'   # head (the user)
FACTS='PATH=$1; read -r k </proc/sys/kernel/osrelease; read -r b </proc/sys/kernel/random/boot_id; printf '/''%s/n%s/n'/'' "$k" "$b"'   # facts (the user)
STATUS='PATH=$1; export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null HOME=/nonexistent; exec git -C "$2" -c core.hooksPath=/dev/null -c core.fsmonitor=false --no-optional-locks status --porcelain --ignore-submodules=dirty'   # status (the user)
GITS='PATH=$1; cd -- "$2" || exit 2; shopt -s globstar dotglob nullglob; for p in **/.git; do printf '/''%s/0'/'' "$p"; done'   # gits (the user)
BUNDLE='PATH=$1 gd=$2 base=$3; [ -d "$gd" ] || exit 3; export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null HOME=/nonexistent; n=$(git --git-dir="$gd" -c core.hooksPath=/dev/null -c core.fsmonitor=false rev-list --count HEAD --branches --not "$base") || exit 2; [ "$n" != 0 ] || exit 3; exec git --git-dir="$gd" -c core.hooksPath=/dev/null -c core.fsmonitor=false bundle create -q - HEAD --branches --not "$base"'   # bundle (the user)

```

## Sources

- [backends/msb/tests/transcripts.rs](../../../backends/msb/tests/transcripts.rs): writes `macos.in`'s run folders
  and runs this page on macOS only
- [backends/msb/src/probe.rs](../../../backends/msb/src/probe.rs) (`probe_macos`, `signing_gap`),
  [plan.rs](../../../backends/msb/src/plan.rs) (the macOS gaps), [darwin.rs](../../../backends/msb/src/darwin.rs)
  (the profile, the short paths), [config.rs](../../../backends/msb/src/config.rs) (`platform_gaps`)
- [contracts/launch-1.md](../../../contracts/launch-1.md) (`guestStore`) and
  [contracts/policy-1.md](../../../contracts/policy-1.md) (`system`)
