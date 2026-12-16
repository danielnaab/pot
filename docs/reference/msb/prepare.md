---
status: draft
---
# pot-msb prepare

`pot-msb --config CONFIG prepare RUNDIR` reads the run's `policy.json` ([policy.json/1](../../../contracts/policy-1.md))
and `launch.json`, refuses what this backend does not carry out ([refusals](refusals.md)), and places the run's files
in `RUNDIR/msb/`. `--print` prints the plan instead and writes nothing (`pot explain --backend-command`): each msb
command, confined as every msb process is, then the guest's scripts by name. The steps are explained in [the msb
backend](../msb.md#run).

These transcripts run in `prepare.in/`. `clone/` is policy-1's
[dispatch-clone fixture](../../../contracts/fixtures/policy-1/dispatch-clone.json) as a root offering the msb backend
composes it for `contexts.vm = { extends = "dispatch"; backend = "msb"; network = "none"; }`: `backend.name` msb, its
probe's guarantees proved, no resource scope, the network items not in effect. The test writes its `policy.json`
before the pages run (`backends/msb/tests/transcripts.rs`), since the workspace's `clone` must be the run folder's
own real path, `[CWD]/clone/clone`. Its `launch.json` names the clone's base and one scion. `config.json` names the
store paths and programs a root would; `bin/msb` and `bin/bwrap` are stand-ins that only have to be files, since
`--print` runs neither. No store path named here exists.

```console
$ pot-msb --config config.json prepare --print clone
# the msb backend's commands for this run (pot explain --backend-command); NAME is pot-RUN and 8 random hex digits
# the run's PID namespace, which every msb of the run joins (its PID 1, the holder, outlives a killed run): [CWD]/bin/bwrap --unshare-user --unshare-pid --unshare-ipc --unshare-uts --unshare-net --unshare-cgroup-try --clearenv --setenv POT_MSB_VM NAME --ro-bind /nix/store /nix/store --proc /proc --tmpfs /tmp --new-session -- [CWD]/bin/bwrap --unshare-user --disable-userns --die-with-parent --clearenv --setenv POT_MSB_VM NAME -- /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin/sleep 48600
# and the holder's inner bwrap adds --ro-bind P P for each of 6 store paths (the base closure) before --
# each msb runs confined, with umask 077, as: [CWD]/bin/bwrap --userns HOLDER_USERNS --userns2 SLEEP_USERNS --pidns HOLDER_PIDNS --assert-userns-disabled --unshare-ipc --unshare-uts --unshare-net --unshare-cgroup-try --clearenv --setenv MSB_HOME /pot-msb/home --setenv HOME /pot-msb/home --setenv PATH /nonexistent --setenv SSL_CERT_FILE /nix/store/7f6kqbjr4l3qkl1m2s0a9hb3s5z7r0bq-nss-cacert-3.111/etc/ssl/certs/ca-bundle.crt --ro-bind /nix/store/7f6kqbjr4l3qkl1m2s0a9hb3s5z7r0bq-nss-cacert-3.111/etc/ssl/certs/ca-bundle.crt /nix/store/7f6kqbjr4l3qkl1m2s0a9hb3s5z7r0bq-nss-cacert-3.111/etc/ssl/certs/ca-bundle.crt --dev /dev --dev-bind /dev/kvm /dev/kvm --proc /proc --tmpfs /tmp --bind $RUNDIR/msb/home /pot-msb/home --die-with-parent -- [CWD]/bin/msb
# and --ro-bind P P for each of 3 store paths (msb's closure); load adds --ro-bind IMAGE /pot-msb/image.tar; create and start add --perms 0755 --dir /pot-store and --ro-bind P /pot-store/NAME for each of 31 store paths (the guest's /nix/store) and no --die-with-parent; exec adds --new-session unless it runs with -t
msb load -i /pot-msb/image.tar -t localhost/pot-msb-default:4m1f6x9q2kz7v8b3c0d5e1g7h2j9k3l4   # /nix/store/4m1f6x9q2kz7v8b3c0d5e1g7h2j9k3l4-docker-image-pot-msb-default.tar
msb create -q --pull never --no-net --name NAME --label pot-run=7446 -c 2 -m 4096M --root-disk 16384M --max-duration 45000s -v /pot-store:/nix/store:ro localhost/pot-msb-default:4m1f6x9q2kz7v8b3c0d5e1g7h2j9k3l4
msb exec --stream -u 0:0 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$SETUP" pot-msb /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin:/nix/store/9a1kd0w7m3p2x5c8v4b6n1q0z7y3t2r5-util-linux-2.41-mount/bin:/nix/store/mv32qvnnwxw2h1i1kk9mwkr751z2b4jl-git-minimal-2.50.1/bin:/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin 1000 100 u users /home/u /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash /nix/store/7f6kqbjr4l3qkl1m2s0a9hb3s5z7r0bq-nss-cacert-3.111/etc/ssl/certs/ca-bundle.crt /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/sh /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin/env /tmp/pot-test/nc   # the host checks its kernel and boot id
msb exec --stream -u 0:0 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$POLICY" pot-msb /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin:/nix/store/9a1kd0w7m3p2x5c8v4b6n1q0z7y3t2r5-util-linux-2.41-mount/bin:/nix/store/mv32qvnnwxw2h1i1kk9mwkr751z2b4jl-git-minimal-2.50.1/bin:/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin /home/u 1000 100 /nix/store/7v2kq1n2h0b8yq1d4l3s1w8d0m2c9x3a-pot/bin '(the hidden items)' < policy.json explain.txt why.json (NUL-terminated)
/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin/tar -C [CWD]/clone/clone --numeric-owner --no-xattrs --no-acls --one-file-system --anchored --no-wildcards --exclude=./.git/config --exclude=./.git/modules/NAME/config… -cf - .; then the git configs with no URL (remote.*.url, pushurl, submodule.*.url, url.*.insteadOf) | msb exec --stream -u 1000:100 NAME -- /nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin/tar -C /tmp/pot-test/nc --ignore-zeros -xf -
msb exec --stream -u 1000:100 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$HEAD" pot-msb /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin:/nix/store/9a1kd0w7m3p2x5c8v4b6n1q0z7y3t2r5-util-linux-2.41-mount/bin:/nix/store/mv32qvnnwxw2h1i1kk9mwkr751z2b4jl-git-minimal-2.50.1/bin:/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin /tmp/pot-test/nc   # must be 4f1c2b7e9a0d3c5b8e6f1a2d4c7b9e0f3a5d8c1b
msb exec --stream -u 0:0 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$PINS" pot-msb /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin:/nix/store/9a1kd0w7m3p2x5c8v4b6n1q0z7y3t2r5-util-linux-2.41-mount/bin:/nix/store/mv32qvnnwxw2h1i1kk9mwkr751z2b4jl-git-minimal-2.50.1/bin:/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin 1000 100 /home/u < (the clone's pins: pins.py clone, at prepare; then 0 fixed files in the home)
msb exec --stream -u 1000:100 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$ENV" pot-msb /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin:/nix/store/9a1kd0w7m3p2x5c8v4b6n1q0z7y3t2r5-util-linux-2.41-mount/bin:/nix/store/mv32qvnnwxw2h1i1kk9mwkr751z2b4jl-git-minimal-2.50.1/bin:/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin < (the run's variables, NUL-separated: HOME LANG LOGNAME NIX_SSL_CERT_FILE PATH POT POT_CLONE POT_POLICY POT_RUN POT_TOOLS PS1 SHELL SSL_CERT_FILE TERMINFO_DIRS TZ TZDIR USER TERM COLORTERM AGTOK)
msb exec [-t, when stdin is a terminal, else --stream] -u 1000:100 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$ENTRY" pot-msb /run/pot-env/env 20 HOME LANG LOGNAME NIX_SSL_CERT_FILE PATH POT POT_CLONE POT_POLICY POT_RUN POT_TOOLS PS1 SHELL SSL_CERT_FILE TERMINFO_DIRS TZ TZDIR USER TERM COLORTERM AGTOK /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin/env /tmp/pot-test/nc agent
msb exec --stream -u 1000:100 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$KILL" pot-msb /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin:/nix/store/9a1kd0w7m3p2x5c8v4b6n1q0z7y3t2r5-util-linux-2.41-mount/bin:/nix/store/mv32qvnnwxw2h1i1kk9mwkr751z2b4jl-git-minimal-2.50.1/bin:/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin 2   # 10 with SIGTERM, SIGHUP or past maxDuration
msb exec --stream -u 1000:100 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$STATUS" pot-msb /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin:/nix/store/9a1kd0w7m3p2x5c8v4b6n1q0z7y3t2r5-util-linux-2.41-mount/bin:/nix/store/mv32qvnnwxw2h1i1kk9mwkr751z2b4jl-git-minimal-2.50.1/bin:/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin /tmp/pot-test/nc > msb/look/status.txt
msb exec --stream -u 1000:100 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$GITS" pot-msb /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin:/nix/store/9a1kd0w7m3p2x5c8v4b6n1q0z7y3t2r5-util-linux-2.41-mount/bin:/nix/store/mv32qvnnwxw2h1i1kk9mwkr751z2b4jl-git-minimal-2.50.1/bin:/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin /tmp/pot-test/nc > msb/look/gits.z
msb exec --stream -u 1000:100 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$BUNDLE" pot-msb /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin:/nix/store/9a1kd0w7m3p2x5c8v4b6n1q0z7y3t2r5-util-linux-2.41-mount/bin:/nix/store/mv32qvnnwxw2h1i1kk9mwkr751z2b4jl-git-minimal-2.50.1/bin:/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin /tmp/pot-test/nc/.git 4f1c2b7e9a0d3c5b8e6f1a2d4c7b9e0f3a5d8c1b > msb/look/top.bundle
msb exec --stream -u 1000:100 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$BUNDLE" pot-msb /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin:/nix/store/9a1kd0w7m3p2x5c8v4b6n1q0z7y3t2r5-util-linux-2.41-mount/bin:/nix/store/mv32qvnnwxw2h1i1kk9mwkr751z2b4jl-git-minimal-2.50.1/bin:/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin /tmp/pot-test/nc/.git/modules/scions/nkp 9e8d7c6b5a4f3e2d1c0b9a8f7e6d5c4b3a2f1e0d > msb/look/scion-scions%2Fnkp.bundle
msb stop NAME; msb rm -f NAME; msb rm -f --label pot-run=7446   # rm once every item is collected
# the guest's scripts
SETUP=[..]   # setup (root)
POLICY=[..]   # policy (root)
PINS=[..]   # pins (root)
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

With the network and the relay bindings, the plan has vsock routes (msb's `--vsock`, one per route), the host
helpers' commands and the guest's relays. `net/` is the same policy with its network in effect (`nothing.invalid:1`
and `:2`, so the probe's `private-proxy` proved) and policy-1's status.relay and git.fetch bindings; `nix/` the
offline policy with the nix binding (`closure-store` not proved: core drops it for a nix run). Both run with
`launch-net.json`, whose `hostTools` name tmux, ssh, workmux and nix, and whose pane is `%7`:

```console
$ pot-msb --config config.json prepare --print net
# the msb backend's commands for this run (pot explain --backend-command); NAME is pot-RUN and 8 random hex digits
...
# and --ro-bind P P for each of 3 store paths (msb's closure); load adds --ro-bind IMAGE /pot-msb/image.tar; create and start add --perms 0755 --dir /pot-store and --ro-bind P /pot-store/NAME for each of 33 store paths (the guest's /nix/store), --ro-bind $RUNDIR/msb/vsock /pot-msb/vsock and no --die-with-parent; exec adds --new-session unless it runs with -t
# the proxy, on the host in $RUNDIR/msb/vsock: /nix/store/jd20rkmqmkfkcvk2wl2lmzz7acq4svlr-python3-3.12.12/bin/python3 -I -S /nix/store/7v2kq1n2h0b8yq1d4l3s1w8d0m2c9x3a-pot/proxy.py proxy.sock --denials [CWD]/net/denials --context vm --tmux /nix/store/t1m2u3x4a5b6c7d8e9f0g1h2i3j4k5l6-tmux-3.5a/bin/tmux --pane %7 --fix 'the repo kit'[..]
# the broker, on the host in $RUNDIR/msb/vsock: /nix/store/jd20rkmqmkfkcvk2wl2lmzz7acq4svlr-python3-3.12.12/bin/python3 -I -S /nix/store/7v2kq1n2h0b8yq1d4l3s1w8d0m2c9x3a-pot/broker.py --context vm --denials [CWD]/net/denials --status relay.sock --workmux /nix/store/m4w5x6y7z8a9b0c1d2e3f4g5h6i7j8k9-workmux-0.1/bin/workmux --pane %7 --max-status 4 --git git.sock --ssh /nix/store/s9s8h7a6b5c4d3e2f1g0h9i8j7k6l5m4-openssh-10.0p2/bin/ssh --binding --remote 'ssh://git@fake.example/*' --max-fetches 8
# when the command ends, the pane is cleared: /nix/store/m4w5x6y7z8a9b0c1d2e3f4g5h6i7j8k9-workmux-0.1/bin/workmux set-window-status clear %7
...
msb create -q --pull never --no-net --name NAME --label pot-run=7446 -c 2 -m 4096M --root-disk 16384M --max-duration 45000s -v /pot-store:/nix/store:ro --vsock /pot-msb/vsock/proxy.sock:3128 --vsock /pot-msb/vsock/relay.sock:3129 --vsock /pot-msb/vsock/git.sock:3130 localhost/pot-msb-default:4m1f6x9q2kz7v8b3c0d5e1g7h2j9k3l4
...
/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin/tar -C [CWD]/net/clone --numeric-owner --no-xattrs --no-acls --one-file-system --anchored --no-wildcards --exclude=./.git/config --exclude=./.git/modules/NAME/config… -cf - .; then the git configs with no pushurl or url.*.insteadOf (git.fetch: the clone's remote.*.url and submodule.*.url stay) | msb exec --stream -u 1000:100 NAME -- /nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin/tar -C /tmp/pot-test/nc --ignore-zeros -xf -
...
msb exec --stream -u 0:0 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$PINS" pot-msb /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin:/nix/store/9a1kd0w7m3p2x5c8v4b6n1q0z7y3t2r5-util-linux-2.41-mount/bin:/nix/store/mv32qvnnwxw2h1i1kk9mwkr751z2b4jl-git-minimal-2.50.1/bin:/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin 1000 100 /home/u < (the clone's pins: pins.py clone, at prepare; then 0 fixed files in the home)
msb exec --stream -u 0:0 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$RELAYS" pot-msb /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin:/nix/store/9a1kd0w7m3p2x5c8v4b6n1q0z7y3t2r5-util-linux-2.41-mount/bin:/nix/store/mv32qvnnwxw2h1i1kk9mwkr751z2b4jl-git-minimal-2.50.1/bin:/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin 1000 100 /nix/store/w3d5p8f1q0a7z2x9c4v6b1n3m5k7j9h2-socat-1.8.1.3/bin/socat1 /nix/store/jd20rkmqmkfkcvk2wl2lmzz7acq4svlr-python3-3.12.12/bin/python3 /nix/store/7v2kq1n2h0b8yq1d4l3s1w8d0m2c9x3a-pot/shim.py tcp:3128 unix:relay:3129 unix:git:3130   # the guest's relays, as root, before the command
msb exec --stream -u 1000:100 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$ENV" pot-msb /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin:/nix/store/9a1kd0w7m3p2x5c8v4b6n1q0z7y3t2r5-util-linux-2.41-mount/bin:/nix/store/mv32qvnnwxw2h1i1kk9mwkr751z2b4jl-git-minimal-2.50.1/bin:/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin < (the run's variables, NUL-separated: ALL_PROXY GIT_SSH_COMMAND GIT_SSH_VARIANT HOME HTTPS_PROXY HTTP_PROXY LANG LOGNAME NIX_SSL_CERT_FILE NO_PROXY PATH POT POT_CLONE POT_POLICY POT_RUN POT_TOOLS PS1 SHELL SSL_CERT_FILE TERMINFO_DIRS TZ TZDIR USER all_proxy http_proxy https_proxy no_proxy TERM COLORTERM AGTOK)
msb exec [-t, when stdin is a terminal, else --stream] -u 1000:100 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$ENTRY" pot-msb /run/pot-env/env 30 ALL_PROXY GIT_SSH_COMMAND GIT_SSH_VARIANT HOME HTTPS_PROXY HTTP_PROXY LANG LOGNAME NIX_SSL_CERT_FILE NO_PROXY PATH POT POT_CLONE POT_POLICY POT_RUN POT_TOOLS PS1 SHELL SSL_CERT_FILE TERMINFO_DIRS TZ TZDIR USER all_proxy http_proxy https_proxy no_proxy TERM COLORTERM AGTOK /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin/env /tmp/pot-test/nc agent
...
msb stop NAME; msb rm -f NAME; msb rm -f --label pot-run=7446   # rm once every item is collected
# the guest's scripts
SETUP=[..]   # setup (root)
POLICY=[..]   # policy (root)
PINS=[..]   # pins (root)
RELAYS=[..]   # relays (root)
ENV=[..]   # env (the user)
ENTRY=[..]   # entry (the user)
KILL=[..]   # kill (the user)
HEAD=[..]   # head (the user)
FACTS=[..]   # facts (the user)
STATUS=[..]   # status (the user)
GITS=[..]   # gits (the user)
BUNDLE=[..]   # bundle (the user)

$ pot-msb --config config.json prepare --print nix
# the msb backend's commands for this run (pot explain --backend-command); NAME is pot-RUN and 8 random hex digits
...
# and --ro-bind P P for each of 3 store paths (msb's closure); load adds --ro-bind IMAGE /pot-msb/image.tar; create and start add --ro-bind /nix/store /pot-store (the whole store: the nix binding), --ro-bind $RUNDIR/msb/vsock /pot-msb/vsock and no --die-with-parent; exec adds --new-session unless it runs with -t
# the nix relay, on the host in $RUNDIR/msb/vsock: /nix/store/k6c2h8r1i9x7x6l5w0p4m2n8q3s1t7u5-util-linux-2.41-bin/bin/setpriv --pdeathsig TERM -- /nix/store/w3d5p8f1q0a7z2x9c4v6b1n3m5k7j9h2-socat-1.8.1.3/bin/socat1 -lf /dev/null UNIX-LISTEN:nix.sock,fork,unlink-early,mode=600,max-children=8 EXEC:./nix-relay
# its ./nix-relay, written there first (0500): exec /nix/store/n0i1x2a3b4c5d6e7f8g9h0i1j2k3l4m5-nix-2.34.6/bin/nix daemon --stdio --force-untrusted --process-ops --extra-experimental-features 'daemon-trust-override mounted-ssh-store'
...
msb create -q --pull never --no-net --name NAME --label pot-run=7446 -c 2 -m 4096M --root-disk 16384M --max-duration 45000s -v /pot-store:/nix/store:ro --vsock /pot-msb/vsock/nix.sock:3131 localhost/pot-msb-default:4m1f6x9q2kz7v8b3c0d5e1g7h2j9k3l4
...
msb exec --stream -u 0:0 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$RELAYS" pot-msb /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin:/nix/store/9a1kd0w7m3p2x5c8v4b6n1q0z7y3t2r5-util-linux-2.41-mount/bin:/nix/store/mv32qvnnwxw2h1i1kk9mwkr751z2b4jl-git-minimal-2.50.1/bin:/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin 1000 100 /nix/store/w3d5p8f1q0a7z2x9c4v6b1n3m5k7j9h2-socat-1.8.1.3/bin/socat1 /nix/store/jd20rkmqmkfkcvk2wl2lmzz7acq4svlr-python3-3.12.12/bin/python3 /nix/store/7v2kq1n2h0b8yq1d4l3s1w8d0m2c9x3a-pot/shim.py unix:nix:3131   # the guest's relays, as root, before the command
msb exec --stream -u 1000:100 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$ENV" pot-msb /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin:/nix/store/9a1kd0w7m3p2x5c8v4b6n1q0z7y3t2r5-util-linux-2.41-mount/bin:/nix/store/mv32qvnnwxw2h1i1kk9mwkr751z2b4jl-git-minimal-2.50.1/bin:/nix/store/76df6j9sq1ar58id3y3v4rkijany1wxp-gnutar-1.35/bin < (the run's variables, NUL-separated: HOME LANG LOGNAME NIX_CONFIG NIX_REMOTE NIX_SSL_CERT_FILE PATH POT POT_CLONE POT_POLICY POT_RUN POT_TOOLS PS1 SHELL SSL_CERT_FILE TERMINFO_DIRS TZ TZDIR USER TERM COLORTERM AGTOK)
msb exec [-t, when stdin is a terminal, else --stream] -u 1000:100 NAME -- /nix/store/nn27l879np49xvx6l1a8nqnqlp9apd8n-bash-interactive-5.2p37/bin/bash -c "$ENTRY" pot-msb /run/pot-env/env 22 HOME LANG LOGNAME NIX_CONFIG NIX_REMOTE NIX_SSL_CERT_FILE PATH POT POT_CLONE POT_POLICY POT_RUN POT_TOOLS PS1 SHELL SSL_CERT_FILE TERMINFO_DIRS TZ TZDIR USER TERM COLORTERM AGTOK /nix/store/zwplch93wbpj82bp7riwaixmdx2xi0ah-coreutils-9.7/bin/env /tmp/pot-test/nc agent
...
SETUP=[..]   # setup (root)
POLICY=[..]   # policy (root)
PINS=[..]   # pins (root)
RELAYS=[..]   # relays (root)
ENV=[..]   # env (the user)
ENTRY=[..]   # entry (the user)
KILL=[..]   # kill (the user)
HEAD=[..]   # head (the user)
FACTS=[..]   # facts (the user)
STATUS=[..]   # status (the user)
GITS=[..]   # gits (the user)
BUNDLE=[..]   # bundle (the user)

```

`--print` reads nothing of the host but the config's closure files and the run folder's real path. The clone's pins
(`pins.py clone`, run at `prepare` against the host clone) and the hidden items are named, not listed; the guest's
scripts are printed in full by `pot explain --backend-command`, and elided here (`[..]`), as their text is
`backends/msb/src/guest.rs`'s. NAME is chosen at `prepare` (`msb/name`). `--max-duration` is `maxDuration` and 30
minutes more: msb's own deadline is only a backstop, as pot-msb ends the command at `maxDuration` and then collects
([Limits](../msb.md#limits)).

A limit the backend can't read stops `prepare`:

```console
$ pot-msb --config bad-limit.json prepare --print clone
? 1
pot (vm): the backend's --config has memory = "lots": not a size (4G, 512M)

```

## Sources

- [backends/msb/src/main.rs](../../../backends/msb/src/main.rs): `prepare`, `print_plan`, `create_args`, `make_plan`
- [backends/msb/src/plan.rs](../../../backends/msb/src/plan.rs): `plan`, `environment`, `helpers` (the host helpers'
  argv)
- [backends/msb/src/vsock.rs](../../../backends/msb/src/vsock.rs): the ports, `routes`, `create_args`, `guest_ends`
- [backends/msb/src/confine.rs](../../../backends/msb/src/confine.rs): `Confine::argv`
- [backends/msb/src/config.rs](../../../backends/msb/src/config.rs): `Config::limits`, `mib`
- [backends/msb/src/guest.rs](../../../backends/msb/src/guest.rs): the guest's scripts
- [backends/msb/tests/transcripts.rs](../../../backends/msb/tests/transcripts.rs): `msb_clone_policy`, `msb_net_policy`,
  `with_bindings`, `run_dir`
