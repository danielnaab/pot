---
status: draft
---
# The container backend (pot-container)

pot's third backend, beside bubblewrap and Seatbelt: it carries out a run's [policy.json/1](../../contracts/policy-1.md)
as one `podman run` or `docker run`, a fresh container per run, on any host or CI that has either. It is pot's
first Rust code, a binary of its own behind the policy-1 contract (`backends/container/`, the flake's
`packages.pot-container`). This page is its seventh slice (pot phase 2, plan step 3): it probes, renders the
command and runs it, for runs in place with read access, write access or none and for dispatch clones, with siblings, with the network through pot's proxy
and the `credential`, `mcp`, `status.relay`, `git.fetch` and `nix` bindings. A root offers it with `pot.lib.mkRoot`'s
`container = { engine = "podman"; }` (or `"docker"`), and makes it the default with `defaultBackend = "container"`
([Which backend](pot.md#which-backend)); the root builds its config ([Inputs](#inputs)). The transcripts
that test it are the pages under [container/](container/probe.md).

```
pot-container [--config CONFIG] probe|prepare|run|after|cleanup RUNDIR [--print]
```

| Verb | This slice |
|---|---|
| `probe` | Prints `{ "guarantees": [ … ] }`, or none beside an `error` ([transcript](container/probe.md)) |
| `prepare` | Checks the policy and refuses what it can't carry out; places the run's files and `container.argv` (the command, NUL-separated). `--print` prints the command and writes nothing ([transcript](container/prepare.md)) |
| `run` | Reads the bindings' values on the host, then runs `container.argv` with the engine environment `prepare` recorded; exits with the command's status once the container is gone ([Run and cleanup](#run-and-cleanup), [Bindings](#bindings)) |
| `after` | Prints the run's `after` event: bwrap's, with the proxy's `denials` and `loopback`; with write access, the host's look after the run (commits, changed host-run files, new git metadata, sealed leftovers: [Write access](#write-access)) |
| `cleanup` | Stops the run's helpers if they still run (the proxy, the broker, the nix relay and its daemons), removes the run's container and store through the engine, then what `prepare` and `run` placed (a via-file binding's values, the bindings' sockets, the placeholders, the sealed folders' bases among them); names every removal it could not make (exit 1) |

A refusal is one line on stderr, `pot (<context>): …`, exit 1.

## Inputs

A root that offers the backend (mkRoot's `container`) writes this config itself: bubblewrap's programs and closures
by the same names, `engine` and its program (always named: the root's `pkgs.podman` by default, never the engine on
`PATH`), `image`, `pins` (core's `pins.py`), `shimClosure` (python's and pot's
closure) and `socat` as its real file (`bin/socat` is a link to `socat1`); its `pot-backend-container` runs
`pot-container --config` with it.

**`--config`** (JSON; unknown keys refused): `engine` (`podman` or `docker`; by default the one whose program is
named), `podman` and `docker` (the programs: the engine's is required, an absolute path, or `./NAME` in the config
file's folder; the backend never looks an engine up on `PATH`, where a repository's `bin` or a run could put one, and
refuses without it: [probe](container/probe.md)), `image` (docker's empty image, default `localhost/pot-empty:1`),
and the store paths bound into every run, named as bwrap's config names them: `sh`, `shell`, `env`, `cacert`,
`terminfo`, `tzdir` and `baseClosure` (a file of store paths). `prepare` needs all of the store paths. The network's
programs, also named as bwrap's config names them: `python` and `proxy` (pot's `proxy.py`), which run on the host,
`socat`, which runs in the run, and `netClosure` (a file of store paths: socat's closure, bound into a run with the
network under `closure-store`). Unless `python` and `proxy` are files and `socat` a real file under a path of
`netClosure` (one test, which `probe` and `prepare` share), `probe` does not prove `private-proxy` and `prepare`
refuses the network and `private-proxy`. No contract field is added: these are the backend's own config, and the proxy's other
inputs are launch.json/1's existing fields (below). Write access (0.3.0) needs `pins` (pot's `core/pins.py`) and
`git` (host git) beside `python`, each a file: the host's look before and after the run. Without them `probe` does
not prove `protected-as-mounts` and `prepare` refuses write access. The `status.relay` and `git.fetch` bindings
(this slice) need `broker` (pot's `core/broker.py`, which `python` runs on the host) and `shim` (pot's
`core/shim.py`, which the run's shims run with the same `python`), and `shimClosure` (a file of store paths: python's
and the shim's closure, bound into a run with either binding under `closure-store`); `prepare` refuses either binding
without `python`, `broker` and `shim`, and refuses unless `python` and `broker` are files and `python` and `shim`, and
each one's real path, are files under a path the run binds (`render::broker_gaps`). The `nix` binding needs `socat`
(the relay, on the host), a file. These are bwrap's config names; no contract field is added. Clone mode needs `gitClosure` (bwrap's name: git's closure, bound into the
container the host's look runs the clone's git in) beside the look's programs ([Clone mode](#clone-mode)); under the
closure image, `runGit` instead ([The closure image](#the-closure-image)).

**`launch.json`** ([launch.json/1](../../contracts/launch-1.md)) is read leniently, and only these fields:

| Field | Used for |
|---|---|
| `argv` | The command |
| `cwd` | Where it starts (`env -C`); under `access: none`, the home instead, always |
| `home` | The run's `HOME`: an empty tmpfs, owned by the run's user |
| `user`, `group` | The run's `/etc/passwd` and `/etc/group` |
| `uid`, `gid` | `--user`; with podman, the id `--userns=keep-id` keeps. `prepare` refuses a `uid` that is not the caller's |
| `closure` | The store paths bound read-only under `closure-store` |
| `potBin` | `/run/pot/launcher` and `~/.config/pot/launcher`, and on `PATH` |
| `pane`, `hostTools.tmux` | The proxy's notices of a denial on the caller's tmux pane (`--tmux`, `--pane`), as bwrap's |
| `pane`, `hostTools.workmux` | status.relay's broker relays to host workmux on the caller's pane, and `run` clears the pane when the command ends ([The relays](#the-relays)) |
| `hostTools.ssh` | git.fetch's broker runs host ssh; without it `prepare` stops with bwrap's message |
| `hostTools.nix` | The nix relay runs host nix; its `bin/` is on the run's `PATH`; without it `prepare` stops with bwrap's message |
| `netFix` | The permanent fix a denial names (the proxy's `--fix`) |
| `siblingOf` | A sibling's proxy shows no one-run fix (`--sibling`); its `cleanup` leaves the tree's slots to the top run |
| `hostPot`, `tree` | The run's children broker ([Siblings](#siblings)): the host pot it starts each sibling with, and the top run whose tree of slots it takes one from |
| `hookEnv` | A sibling's or a pre-commit hook's `GIT_INDEX_FILE` and `GIT_PREFIX`, set last (bwrap's `env.update(hookEnv)`: they beat an item, a binding's variable and pot's values); another name is refused |
| `pins` | Write access: each workspace's pins, as pot's core resolved them ([Write access](#write-access)); read strictly (an unknown key is refused) |
| `repoKitPaths` | Write access: the look's `repo_kit_change` (read by `pins.py`) |

## The closure image

pot phase 2, step 7 ([pot without Nix](release.md)): on a host without Nix, `store = "image"` in the config starts the
run from the root's closure image instead of binding the host's store. The config then names (unknown keys still
refused):

- `imageId` (`sha256:` and 64 hex digits, the image's config digest) and `imageLayers` (its `RootFS.Layers`), as the
  root pinned them; `imagePaths`, the file listing the image's store paths;
- `image`: docker's name for it (`pot-root-NAME:TAG`, as `docker load` gave it), refused when it is still the empty
  image's; `imageStore`: podman's store the image was loaded into (`podman load`'s, by default
  `~/.local/share/containers/storage`), required under podman;
- `hostStore`: a folder holding copies of the store files a run binds from the host (`/bin/sh`, `/usr/bin/env`, the CA
  bundle, a kit's fixed files, pot's launcher), each at its path below `/nix/store` (an exported root's `store/`);
- `runPython`: the python the run's shims run, in the image; `python` (which runs the proxy, the broker and the look)
  is the host's. By default `runPython` is `python`, as before.
- `runGit`: the git clone mode's look runs in its container, in the image (an exported root's `gitMinimal`); `git`
  stays the host's, which runs only in pot's own staging repositories. Clone mode needs it under the image, and
  needs the image to hold it; `gitClosure` is not read.

What changes:

- **The root.** podman runs the image by its ID (`podman … --storage-opt additionalimagestore=IMAGESTORE run …
  --pull never ID`): the run's store, runroot and tmpdir stay the run's own, with the store the image was loaded into
  beside them, read-only. docker runs it by `image` with `--pull never`, as it runs the empty image. No store path is
  bound: they are in the image. A bind whose source is a store path takes the host's copy under `hostStore`, so
  `prepare` refuses one the export does not hold (`a bind's source does not exist`).
- **Checked before the engine.** `run` inspects the image through the run's own engine options and refuses, before
  the engine starts, an image that is missing (never pulled: `load it first`) or not the pinned one
  (`lifecycle::closure_image_gaps`): other layers, a configuration (`Entrypoint`, `Cmd`, `Env` and the rest, as for
  the empty image), or under podman another ID. docker's containerd image store reports the manifest's digest as the
  ID, so under docker the layers and the empty configuration are what is compared.
- **closure-store is not proved.** The run sees the root's whole closure, not only its own kits' (narrower than the
  `/nix/store` bind it replaces, wider than bubblewrap's per-run closure, decided 2026-12-01: one image per root in
  v1). `probe` does not list it, `prepare` refuses a policy that proves it, and the exported root's startup line
  names it (`container lacks closure-store`).
- **What the run runs is checked against the image's list**, not the host's files: the entry's shell and `stat`,
  `socat` (under `netClosure`, which defaults to the image's list), `runPython` and `shim` (`render::ImageHost`: a
  store path exists when its store path is in the list, and is its own real path, since the image is pinned). What
  runs on the host (`python`, `proxy`, `broker`, `pins`, `git`, the engine) is checked on the host as before.
- **Clone mode** (`pot dispatch`, 2026-12-03): the run is as binding the store gives it (the clone at the
  workspace's original path, `same-path-clone`), from the image. The host's look runs each of the clone's git
  commands in a container of its own started from the same pinned image, checked the same way before its engine
  starts (podman by ID beside `imageStore`, docker by `image`, `--pull never`), with no store path bound, running
  `runGit`; everything else about that container is as below ([Clone mode](#clone-mode)). That container, like the
  run, sees the root's whole closure (read-only, no network) where binding the store it sees only git's: the
  closure-store decision above, not a new one.
- **Refused:** the `nix` binding (the host has no store to bind).

## Probe

The engine must run as the caller and filter system calls; the checks are the phase 2 spike's:

- **podman:** rootless (`podman info`: never root); the caller's `NoNewPrivs` is 0 (rootless podman's setuid
  `newuidmap` fails under it, and systemd's `DynamicUser` sets it); its seccomp filter is on; version 4.4 or later.
- **docker:** its seccomp profile is on; version 20.10 or later. docker-group membership is root-equivalent: use
  docker only where the caller already is (a CI VM).
- `resource-limits` under podman, when it reports the memory and pids controllers (its delegated controllers):
  podman keeps the container in the scope of the pot that starts it. Never under docker, whose daemon starts the
  container in a cgroup of its own. pot claims it for a run only where the probe lists it and the run is in its
  user systemd scope ([Resource limits](pot.md#resource-limits)): a run under docker has no limits, and its policy,
  its start record, its startup line, `pot explain` and `pot doctor` say so.

Guarantees, in bubblewrap's vocabulary (no new names):

| Guarantee | How |
|---|---|
| `closure-store` | Each store path of the closure bound read-only; never the whole store |
| `own-netns` | `--network none`: only `lo` |
| `own-pidns` | The engine's own PID namespace |
| `no-tiocsti` | The container never holds the host's terminal: the engine relays its streams through pipes (or a pty of its own with `-t`) |
| `local-listen` | Its own loopback |
| `in-place` | The workspace at its own path |
| `root-files` | A `file` item at `/…`, bound into the container's own root |
| `resource-limits` | podman only: `--cgroups=split` keeps the container in the cgroup of the pot that starts it, so the scope's `MemoryMax` and `TasksMax` apply (seen in a smoke run: the container's cgroup is a child of its caller's) |
| `same-path-clone` | When the config names clone mode's programs ([Clone mode](#clone-mode)): the clone bound at the workspace's original path |
| `protected-as-mounts` | When the config names the look's programs (`python`, `pins`, `git`, each a file): write access binds each pin pot's core resolved onto itself, read-only over the writable workspace, a mount point the run can't write, rename, remove or replace ([Write access](#write-access)) |
| `private-proxy` | When the config's network programs pass the one test `prepare` applies too (`render::net_gaps`, V2): `python` and `proxy` files, `socat` a real file (not a link) under a path of `netClosure`, which is required. The proxy listens on a socket in the run folder, which only the caller can reach, and the run serves it on 127.0.0.1:3128 in its own network namespace ([The network](#the-network)) |

Never proved: `nest`,
`separate-kernel`.

**pot must not cache this probe.** pot caches a backend's probe per build; this one's answer depends on the caller
(its `NoNewPrivs`, the engine's state and configuration), so pot must probe it for every run.

### User namespaces

No run creates a user namespace (decided 2026-11-23, L1), as under bubblewrap (`--disable-userns`): one trust rule for
every backend, since pot v2.20 runs a narrower command as a sibling, never in a namespace of the run's. docker's
default seccomp profile refuses one to a container without `CAP_SYS_ADMIN`; podman's allows `unshare` and `clone`
with any flag, so a run under podman could `unshare -U` (QA, 2026-11-23). So every container a run starts, the
look's git containers and siblings' included, gets docker's default profile from the run folder,
`--security-opt seccomp=RUNDIR/seccomp.json`, under both engines: moby v27.5.1's `profiles/seccomp/default.json`
(Apache-2.0), unchanged, built into `pot-container` (`render::SECCOMP_PROFILE`) and written by `prepare` (mode 0444;
`run` refuses it as a link, `cleanup` removes it). Under `--cap-drop all` its `CAP_SYS_ADMIN` rules never apply:

- `unshare` and `setns` are refused (EPERM);
- `clone` is allowed only with no `CLONE_NEW*` flag (`CLONE_NEWUSER` among them): a fork or a thread is a `clone`;
- `clone3`, whose flags are in a struct seccomp can't read, is ENOSYS, so libc falls back to `clone`.

The profile is on the engine's command line, so no containers.conf or daemon default replaces it: podman reads only
the run's containers.conf, and docker's daemon applies a container's own profile over its `seccomp-profile`.
Tested in `run.rs` under both engines (`*_no_run_creates_a_user_namespace`: `unshare -U` refused, `clone` with
`CLONE_NEWUSER` EPERM, `clone3` ENOSYS, a fork and a thread work; without the profile, podman's run creates one) and
end to end by `tests/run.sh sibling` (the caller and its sibling, under each engine).

Under podman the profile is narrower than podman's own default (containers/common, podman 5.4.1) in most places: it
also refuses `mount`, `umount2`, `pivot_root`, the new mount API (`fsopen`, `open_tree`, …), `keyctl`, `add_key`,
`pidfd_getfd`, `syslog`, `reboot`, `mbind` and `AF_VSOCK` sockets. It allows a few that podman's refuses, all in
docker's default for every docker container: `vmsplice`, `io_pgetevents`, `futex_waitv`, `cachestat`,
`map_shadow_stack`, and a `NETLINK_AUDIT` socket (opened, but the kernel refuses its messages: ECONNREFUSED in
podman's user namespace, EPERM without `CAP_AUDIT_WRITE` under docker). Neither allows `bpf`, `perf_event_open`,
`userfaultfd` or `io_uring`; both allow `ptrace`, which the kernel limits as before (QA, 2026-11-27, x86_64, each
syscall tried under both).

## The engine's configuration

podman and docker read configuration that changes every container: `CONTAINERS_CONF_OVERRIDE` and the user's
`~/.config/containers/containers.conf` can add a volume, a variable or `seccomp_profile = "unconfined"`;
`~/.config/containers/mounts.conf` adds mounts; `CONTAINER_HOST` and `DOCKER_HOST` (or a docker context) send the
command to another engine. The conformance audit (2026-11-21) saw each widen a run while the probe claimed every
guarantee. So the engine starts with:

- **an environment of pot's**: the caller's cleared, but for `PATH HOME USER LOGNAME XDG_RUNTIME_DIR
  DBUS_SESSION_BUS_ADDRESS TMPDIR LANG TERM COLORTERM` (`engine::KEEP`) and the run's variables passed by name;
  a `TMPDIR` longer than 88 bytes is `/tmp` (`engine::tmpdir`): with `--tty`, podman's conmon makes its console
  socket there (`conmon-term.XXXXXX`), and a socket's path holds 107 bytes, so a longer one failed the run
  (`crun: open console socket`);
- **podman:** `CONTAINERS_CONF` the run's `containers.conf` (it replaces every other containers.conf; no default
  mounts file, volumes, variables or devices); `CONTAINERS_STORAGE_CONF` the run's
  `storage.conf` (native overlay, no `mount_program`: a user's storage.conf named a program the engine ran at the
  run's start); and `HOME` the run's `enginehome`, emptied at each `prepare`, since podman reads
  `~/.config/containers/mounts.conf` from `$HOME` whatever containers.conf says;
- **docker:** `DOCKER_CONFIG` an empty folder of the run's (probe: one that does not exist).

**The store is the run's own** (`enginestore`, removed by `cleanup`): with `--rootfs` there are no image layers to
keep, and a fresh store cost about 10 ms a start against a persistent one (rootless podman 5.4.1 on platform-vm,
2026-11-21: 105 ms against 96 ms, mean of five `true` runs); native rootless overlay works on kernel 6.6, so no
`mount_program` is needed. **So is its runtime state**: podman's global options name the store (`--root`), the
runroot (`--runroot RUNDIR/engineroot`: the mount table, the container's runtime files) and the temporary files
(`--tmpdir RUNDIR/enginetmp`: exit codes). A runroot in the run's storage.conf is not enough: podman ignores it for
a rootless user when `CONTAINERS_STORAGE_CONF` names the file (podman 5.4.1, 2026-11-21). The sockets are no limit
on the run folder's path: conmon's attach socket is in the store (218 bytes in a smoke run), bound and reached
through `/proc/self/fd`, and with `--network none` the runroot has none. **probe** runs the engine in a temporary folder of its own (`$TMPDIR/pot-container-probe-…`,
made 0700, holding podman's home, storage.conf and store) and removes it: it leaves nothing in the folder pot gives
it, which is often pot's state.

**A run's plain variables reach the container through the engine's environment** (`--env NAME`: the engine reads
the value, so no value is in an argument). The engine writes that value into the container's configuration
(`enginestore/overlay-containers/ID/userdata/config.json`, `$XDG_RUNTIME_DIR/crun/ID/config.json`, docker's
container config), which is acceptable for a plain variable and not for a secret (policy-1 rule 6: never in the
run's files; the conformance audit of 2026-11-21 found a secret there, R3). **A secret variable** (an `env` item with
`secret: true`) never reaches the engine, and neither does a `credential` or `mcp` binding's ([Bindings](#bindings)).
With either, every variable passed by name (the secrets, the bindings', `TERM`, `COLORTERM` and the plain items) goes
over a pipe instead. `run` writes `NAME=value` records, each ended by a NUL, then the
sentinel record `.`. The pipe is a named pipe, `RUNDIR/secrets.fifo` (decided 2026-11-22, for both engines: docker
passes no file descriptor, and podman's `--preserve-fd` passed one of the caller's): `run` makes it just before the
engine starts, whatever is at its path removed first (a link is removed, never followed), mode 0600, and checks that
it is a pipe of the caller's with that mode. The plan binds it read-only at `/run/pot/secrets.fifo`; the container's
user is the caller (podman's `keep-id`, docker's `--user` with no user namespace), so it can open it under both
engines. `run` opens it without following a link and without blocking (retried until the container has it open), and
writes in a thread without blocking, until the engine exits, so `run` never waits on a container that ended before it
read. Once it has written the sentinel it unlinks the pipe from the run folder (V3): the container's bind holds the
pipe's own inode and the entry has it open, so the run is unaffected, and no host process can open it any more. It
removes the pipe when the command ends if it is still there, and `cleanup` does too. No fd of the caller's reaches the
container. The read-only bind does not stop a process in the container from opening the pipe for writing (a mount's
read-only flag does not apply to a pipe's I/O); that is harmless: the command starts only after the entry has read
every record and closed the pipe, so nothing in the run reads what is written there afterwards, and `run` has
finished with it (a blocking open waits for a reader that never comes; a non-blocking one fails).
The entry starts with `/usr/bin/env -i --`, which clears what the engine set. Then the run's bash (the config's `shell`) opens the pipe read-write
(so its open never waits for `run`), collects the records up to the sentinel, each within 30 s, and closes it. It holds
the stream to the planned names (V1), which it is given as arguments (their count, then each: names are not secret):
exactly one record per planned name, in the planned order, `NAME=value`, or the bare `NAME` for a variable the host has
unset (it stays unset in the run), then the sentinel. `run` writes every planned name so. Any other stream exits 125
and nothing runs: no pipe, a short read, a timeout, a name not planned (`LD_PRELOAD` written by a process of the same
user that opened the pipe first), a name twice, a name missing, or a sentinel before the last planned name. Otherwise it declares each record in bash (`unset -v NAME`, which drops
a special meaning such as `RANDOM`'s, then `declare -x`). A record is never an argument: an earlier version passed
the records to `env -i`, and the audit read a secret in that process's `/proc/PID/cmdline` (T1). Bash then execs the
last hop, `/usr/bin/env -u _ -u SHLVL -u PWD -u OLDPWD -C CWD -- POT'S VALUES… ARGV`, whose arguments hold only names
and pot's values, which are not secret. The command's environment is then exactly the planned one: pot's values,
`env.set`, the items and the secrets. Nothing of bash's (`SHLVL`, `PWD`, `_`) or the engine's (`HOSTNAME`) is
added, and a secret named like a bash variable (`RANDOM`, `SECONDS`, `IFS`) keeps its value (audit S1, S3, T1). For
this to hold, `prepare` refuses, for every `env` item and under either engine, a name bash can't hand over: read-only
in bash (`UID`, `EUID`, `PPID`, `BASHOPTS`, `SHELLOPTS`), set by bash itself at its start, its exec or after every
command (`SHLVL`, `PWD`, `OLDPWD`, `_`, `PIPESTATUS`), unset by it (`PS1`, `PS2`), `BASH_*`, or the script's own
`__pot_*` (`engine::bash_sets`). Without a secret, `env -C CWD -u HOSTNAME --` removes the one variable podman adds, unless the plan sets it. The
value is in no file, no argument and not in the engine's environment (checked in a real run: a marker value was in
no file of the run folder or of `$XDG_RUNTIME_DIR/crun`, and in no engine process's arguments or environment, while
the command printed it; and with every process on the host watched while a 100 000-byte variable slowed the
script's reads, no process's arguments ever held a record's value). With a secret, a binding or the network, `prepare` refuses a shell that is not a real file under a path the run binds
(S5), and with the network a `socat` that is not one. The run's bash is used
rather than this binary, which would need its own closure (glibc, libgcc) bound, a closure the config does not name. A plain variable may not be one the engine reads as configuration: `prepare` refuses an effective `env` item named `CONTAINERS_*`,
`_CONTAINERS_*`, `CONTAINER_*`, `DOCKER_*`, `PODMAN_*`, `BUILDAH_*`, `STORAGE_*`, `XDG_*`, `DBUS_*`, `LD_*`, `LISTEN_*`, `HOME`,
`PATH`, `TMPDIR`, `NOTIFY_SOCKET`, `REGISTRY_AUTH_FILE`, `SSH_AUTH_SOCK`, or one of Go's runtime variables (`GODEBUG`,
`GOGC`, `GOMAXPROCS`, `GOMEMLIMIT`, `GOTRACEBACK`) (`engine::configures_engine`). For a secret variable
this list is no longer needed, since the engine never sees it: only the names pot sets itself (`HOME`, `PATH` and the
rest of pot's variables) would stay refused. It still applies to secret variables for now; lifting it is a later
change. Plain variables already take the same pipe when a secret, a binding or the network is there; otherwise they do
not.

`prepare` writes these as `container.env` for `run`: the names kept, the values set, the names that go over the
pipe (and whether the pipe is used), the proxy's command, the broker's and the nix relay's commands and the relay's
script, workmux's clear, the `credential` and `mcp` bindings (their `capability`,
`selector`, `env`, `from` and `via`: references, never a value), and the kind (file or folder) of every file of the
run's that the plan binds, but for the pipe and the sockets, which `run`'s helpers make. It holds no secret's value.
`prepare --print` shows them, and the helpers' commands ([transcript](container/prepare.md#the-relays)). pot's default hidden list holds `~/.config/containers` and
`~/.docker/config.json` (unreleased): no run can read or change the configuration of a later container run.

## Policy to flags

| Policy | podman | docker |
|---|---|---|
| (always) | `--root RUNDIR/enginestore --runroot RUNDIR/engineroot --tmpdir RUNDIR/enginetmp`, before `run` | none |
| (always) | `run --interactive --log-driver none --cidfile RUNDIR/container.id --hostname pot --ipc private --cgroupns private`; no `--rm` ([Run and cleanup](#run-and-cleanup)) | the same, and `--name pot-HASH` (16 hex digits of the run folder's path, FNV-1a) |
| (always) | `--init`: the engine's init is PID 1 (catatonit, or docker's `docker-init`), a read-only bind of the engine's own file; the command is never PID 1, which ignores a signal it has no handler for | the same |
| stdin a terminal | `--tty`, added by `run` | the same |
| a secret `env` item, a `credential` or `mcp` binding, or the network | `--volume RUNDIR/secrets.fifo:/run/pot/secrets.fifo:ro`; no `--env NAME`; the entry is `/usr/bin/env -i -- SHELL --noprofile --norc -c SCRIPT pot-entry /run/pot/secrets.fifo SOCAT N NAMES… /usr/bin/env -u _ -u SHLVL -u PWD -u OLDPWD -C CWD -- POT'S VALUES… ARGV` (`SOCAT` empty without the network) | the same, with `--mount` |
| (always) | `--cap-drop all --security-opt no-new-privileges --read-only`, and `--security-opt seccomp=RUNDIR/seccomp.json`: docker's default profile ([User namespaces](#user-namespaces)) | the same |
| the run's user (`launch.json` `uid`, `gid`) | `--userns keep-id --user UID:GID --passwd=false` | `--user UID:GID` |
| the root | `--rootfs RUNDIR/rootfs:O` (an empty folder, an overlay so nothing is written to it); options before it | an empty imported image, `--pull never --entrypoint ""` |
| the working directory | `/usr/bin/env -C CWD -u HOSTNAME -- ARGV` (podman takes no `-w` with `--rootfs`); with a secret, a binding or the network, as above | the same |
| `/tmp`, `/run`, `HOME` | `--tmpfs …,notmpcopyup` (podman's default copies the folder below into the tmpfs); the home `mode=0700,U` | `--tmpfs`; the home `mode=0700,uid=UID,gid=GID` |
| (always, with the network or without) | `--network none`: only `lo` | the same |
| an effective network reach item | `--volume RUNDIR/proxy.sock:/run/pot/proxy.sock:ro`; socat's closure (`netClosure`) bound read-only with the closure; the entry starts socat on 127.0.0.1:3128 ([The network](#the-network)) | the same, with `--mount` |
| the same | `--env` `HTTPS_PROXY`, `https_proxy`, `HTTP_PROXY`, `http_proxy`, `ALL_PROXY`, `all_proxy` `=http://127.0.0.1:3128`, `NO_PROXY`, `no_proxy` `=localhost,127.0.0.1,::1` (bwrap's `run_env`, set last: they beat `env.set` and an item of the same name) | the same |
| a bind | `--volume SRC:DEST:ro` (or `:rw`) | `--mount type=bind,source=SRC,target=DEST[,readonly]`: docker's `--volume` creates a missing source, as root |
| `closure-store` proved | a read-only bind for each path of `launch.json` `closure` and the config's base closure | the same |
| `closure-store` not proved, or the `nix` binding | `/nix/store` bound read-only (bwrap's, for nix: new build outputs appear at once) | the same |
| `status.relay`, `git.fetch`, `nix` | `--volume RUNDIR/relay.sock:/run/pot/relay.sock:ro` (`git.sock`, `nix.sock`: the binding's `socket`), each made by `run`'s helpers before the engine ([The relays](#the-relays)) | the same, with `--mount` |
| `status.relay` or `git.fetch` | `--volume RUNDIR/bin:/run/pot/bin:ro` (the shims `workmux`, `pot-ssh`); `/run/pot/bin` first on `PATH`; with `git.fetch`, `GIT_SSH_COMMAND=/run/pot/bin/pot-ssh GIT_SSH_VARIANT=ssh` | the same |
| `nix` | `NIX_REMOTE=unix:///run/pot/nix.sock`, `NIX_CONFIG=experimental-features = nix-command flakes`, `hostTools.nix`'s folder on `PATH` (bwrap's `run_env`) | the same |
| `/bin/sh`, `/usr/bin/env`, the CA bundle, `/etc/passwd`, `/etc/group`, `/etc/hosts` | read-only binds | the same |
| `access: read` (in place) | `PATH` bound read-only, and `common` when it is outside (a worktree's); in each, sockets and hidden paths masked | the same |
| `access: write` (in place) | `PATH` bound writable, and `common` when it is outside (a worktree's); then launch.json's `pins`: each of `dirs` bound writable onto itself and each of `ro` read-only onto itself; sockets and hidden paths masked as with read access; each sealed folder a folder of the run's (`RUNDIR/sealed/N`) bound writable at its path with its entries bound read-only into it ([Write access](#write-access)) | the same, with `--mount` (`readonly` for `ro`) |
| a bind under a bound host folder, or a pin (read or write access) | the entry checks it first: `SHELL --noprofile --norc -c PIN_CHECK pot-pins STAT /run/pot/binds.txt`, then the rest of the entry; without the pipe the last hop is `/usr/bin/env -u _ -u SHLVL -u PWD -u OLDPWD -C CWD …` ([Write access](#write-access)) | the same |
| `access: none` | no workspace at all (pot 0.2.0): `PATH` and `common` masked where a bound folder would show them (bwrap's `unseen`); the command starts in the home | the same |
| `read`, `write` items | bound read-only or writable, where the path exists and is not hidden | the same |
| `socket` items | bound; every other socket under a bound folder or the workspace is masked | the same |
| `hidden` items | under a bound folder or the workspace: a read-only bind of an empty folder (or file) over it; nothing is bound inside a hidden folder | the same |
| `mounts.state` | `DIR` bound writable at `HOME/AT` (`prepare` creates `DIR`) | the same |
| `file`, mode `fixed` | `SOURCE` bound read-only at `PATH` | the same |
| `env.set` | `--env NAME=VALUE` (`~` as the home) | the same |
| `env` items (not secret), `TERM`, `COLORTERM` | `--env NAME`: the engine reads the value from its own environment, so no value is in an argument | the same |
| an `env` item named like one of pot's values | passed by name, with no `--env NAME=VALUE`; pot's value is its default, which `run` uses when the host has it unset (bwrap's order: pot's values, the host's `TERM` and `COLORTERM`, `env.set`, then the items the host has set) | the same |
| pot's variables | `HOME USER LOGNAME SHELL PATH LANG TERMINFO_DIRS SSL_CERT_FILE NIX_SSL_CERT_FILE TZDIR POT POT_POLICY POT_RUN PS1`, `POT_TOOLS`, `POT_CLONE` (bwrap's `run_env`) | the same |
| `mounts.run` | `/run/pot/policy.json`, `/run/pot/denials` and `/run/pot/mcp.json` (bwrap's, for every run), read-only | the same |
| a `credential` or `mcp` binding | its variables over the named pipe, last (they beat pot's values, `env.set`, the items and the proxy's variables), never `--env` ([Bindings](#bindings)) | the same |
| a binding with `via: file` | `--volume RUNDIR/secrets:/run/pot/secrets:ro` (a folder of the run's, 0700) | the same, with `--mount` |
| `mounts.launcher` | `POTBIN/pot` at `/run/pot/launcher`; `~/.config/pot/launcher` links to it | the same |
| `resource-limits` proved | `--cgroups split` | refused |

A mask is a read-only bind of an empty file or folder of the run's, never a `--tmpfs`: the first smoke run's tmpfs
mask showed the hidden folder's contents (podman's `tmpcopyup` fills a tmpfs with what is below it; every podman
tmpfs now says `notmpcopyup`). The engines mount by destination depth.

**Paths are compared as strings**, so `prepare` refuses a bound path, a workspace top or common, or a socket that is
not its own real path (a link, or `..`), naming it. A hidden path that is a link (pot lists a hidden link and its
real path; Home Manager's files are links) is not refused: the link is masked where a bound folder shows it, and so
is its real path, by the kind of what it points to. And it refuses a bind whose source does not exist (the run folder's own files and the state
directories aside), since docker would create it.

## Write access

`access: write` in place (0.3.0) carries out what bubblewrap's `Pins` did, from the list pot's core resolved once as
the run started (launch.json/1's [`pins`](../../contracts/launch-1.md#pins), `core/pins.py`; decided 2026-11-21: one
implementation, no port of `Pins` here):

- **Binds.** The workspace's top (and a worktree's common directory, outside it) writable at its own path; each of
  `dirs` (every git directory, and every folder between a pin and its root) writable onto itself; each of `ro` (a
  git directory's `config`, `config.worktree`, `hooks`, `info`, `commondir` and `gitdir`, a `.git` file, what a
  `**/NAME` pattern names, each protected path that exists) read-only onto itself. A pin is a mount point: the run
  can't write it (EROFS), or rename, remove or replace it, or rename a file over it (EBUSY); a folder above a pin is
  a mount point too, so a pin can't be moved away with its folder. So `git config` fails (its rename over
  `.git/config`), while a commit works (objects, refs and the index are writable). podman and docker mount by
  destination depth, so each pin lands over the writable workspace (tested under both: `tests/run.rs`,
  `write_access_in_place_holds_every_pin`). Sockets and hidden paths in the workspace are masked as with read
  access, and nothing is bound inside a hidden folder, a pin neither (bwrap's K4). A protected path that does not
  exist at the start is not pinned, as under bubblewrap: the run can create it, and `after` reports it.
- **Placeholders.** `prepare` creates each of `pins`' placeholders before the engine binds them (a file exclusively,
  never through a link; one there already stops the run), records the files in `placeholders.json` (bwrap's), and
  binds them read-only: a run can't create `commondir`, `config.worktree` or `gitdir` in a git directory, or a hooks
  folder where git had none. `cleanup` removes each file that still holds what `prepare` wrote, and leaves a folder,
  as bwrap does.
- **Refusals.** A `refused` entry (a link on or above a protected path, a protected file with a second hard link)
  stops `prepare` with its message, bwrap's, before anything is placed. `prepare` then checks each pin again (no
  link, its kind, a protected file with one link, no placeholder there yet): the host may have changed it since pot
  resolved it.
- **Checked again before the engine.** `prepare` records each workspace path the plan binds (the top, each pin, each
  sealed entry) with its device and inode, and a file's size and status-change time (X3: a file replaced by one
  that reuses its inode, or rewritten in place, is not taken for it), in `container.env`; `run`, just before it
  starts the engine, refuses one that is now another file or changed, a link, of another kind, or (a protected
  file) has a second hard link: `the workspace changed since prepare: PATH (…); run prepare again`, and the engine
  never starts.
- **Checked inside the container, before the command** (X1, Y1: QA 2026-11-22). The engines resolve a bind's source
  and destination by path when they mount it, so a process that can rename in a bound folder (a process of the
  caller's, or a concurrent run, sandboxed or not, whose own pins do not cover that folder) can swap a folder for a
  link in the moment between `run`'s check and the engine's mount: the engine then binds another folder at a pin
  (under podman the QA's swap won 6 of 22 tries, and the run read and wrote the outside folder), or lands a mask or a
  pin elsewhere (a hidden folder's mask landed on a decoy and the command read the hidden secret: podman 3 of 30 with
  write access and 11 of 30 with read access, docker 2 of 30). Binding from a descriptor `run` holds open is not
  possible: rootless podman can't open another process's `/proc/PID/fd/N` (`statfs …: permission denied`), and runc
  refuses to bind a mount from another mount namespace (`mount src=/proc/PID/fd/3 …: invalid argument`), both tried
  on platform-vm. So the entry checks first, from inside, under read and write access alike: `prepare` writes
  `binds.txt`, bound read-only at `/run/pot/binds.txt`, a line `DEV:INO PATH` for every bind whose destination is
  under a bound host folder (a pin, a hidden path's or a socket's mask, a socket, a `read` or `write` item, a state
  folder or a seal there; a destination in the container's own tmpfs or root can't be reached from outside) and for
  every pin, with its source's device and inode (a mask's source is the run folder's `empty` or `emptydir`). The run's
  bash, before anything else, checks that each is a mount point (`/proc/self/mountinfo`) whose file has that device and
  inode (coreutils' `stat`, beside the config's `env`). Otherwise nothing runs: exit 125, naming each with the mount
  found there (Y2: its source and root, mountinfo's fields 10 and 4): `pot: the container is not the binds prepare
  recorded: PATH (another file: mounted from /dev/sda, root /…/victim) …; the engine may have bound another folder
  there and made mount points in it; nothing ran`. Tested under both engines with the QA's swaps
  (`a_pin_swapped_for_a_link_while_run_starts_is_never_used`, `a_mask_swapped_away_while_run_starts_never_shows_the_hidden_path`,
  read and write): no try read or wrote the outside folder or read the hidden path; most were stopped by this check.
- **By path, in a workspace others can write.** A hidden path is hidden where it is named: a writer of the workspace
  that renames its parent before the run (or moves a mounted mask's folder into its place in the last instant) shows
  its contents under another name, under bwrap too. The check compares the device the container's `stat` reports
  with the host's; a filesystem whose binds show another device (some overlay or btrfs subvolume setups) would fail
  every run with 125, closed (only ext4 is tested).
- **What the check leaves** (Y2). It detects, and does not prevent, the engine making a mount point (an empty file or
  folder named like the pin below it) in a folder it was handed by the swap: podman left some in 9 of the QA's 220
  tries. The run never writes there, and `cleanup` does not remove them, since they are in a folder that is not the
  run's: the 125 message names the root, the host path the engine bound. Under rootless podman they belong to one of
  the caller's subordinate ids; remove them with `podman unshare rm -- ROOT/NAME` (docker's are root's).
- **During the run** (Y6). A mount inside the container follows its folder when it is renamed on the host, but a file
  renamed over a pin from outside (a host process, under bubblewrap too) replaces the host's entry: the pin inside
  is detached from the workspace's view, and `after` reports the change to a protected path. The checks above hold
  for what the command starts with, not against the host changing the workspace while it runs.
- **A changed pin** (Y5). A file pin whose status-change time changed between `prepare` and `run`, even by `touch`
  or `chmod` with the same contents, is refused as `another file, or changed`: run `prepare` again.
- **Sealed folders**, as bwrap's `seal`: each of `pins`' `sealed` folders (not hidden, at most 256 entries) is the run
  folder's `sealed/N`, bound writable at its path, with each entry of the host's bound read-only into it (`prepare`
  makes its mount point in `sealed/N` first, so no engine creates one as root) and a link made there as the same
  link. No entry can be written, replaced, renamed or removed, and a new entry (pi's `settings.json.lock`) lands in
  `sealed/N`, never on the host. A folder with more entries stays as it is, with bwrap's start note. `cleanup`
  removes `sealed/`, making a folder the run left unwritable writable first.
- **The host's look.** `prepare` runs pot's own code, `PYTHON -I -S PINS before GIT RUNDIR` (the config's programs, in
  pot's environment, as bwrap's `prepare` runs), which writes `before.json` (bwrap's: the git metadata fingerprint,
  the host-run files' hashes, the refs) and prints the start notes for hidden paths git tracks; `prepare` adds those
  and a sealed folder's note to launch.json's `notes`, the one key a backend built apart adds. It runs in an
  environment of its own (X4): `PATH`, `HOME`, `USER`, `LOGNAME`, the locale, `TZ`, `TMPDIR`, `XDG_CONFIG_HOME` and `GNUPGHOME` (git's configuration and its
  signature check), and no other variable of the caller's, a `GIT_*` one neither. `after` runs `PINS
  after`, which reports what bwrap's `after` does for an in-place write run: `commits`, `unsigned`, `base`,
  `touches_host_run`, `repo_kit_change`, `new_git_metadata`, `hidden_blanked`, and `sealed_left` (from the seals
  `prepare` recorded in `sealed.json`); a missing `before.json` is an empty look, as bwrap's (X6). It reads the run
  folder's files never through a link, and its arguments hold paths only. `agent_config` stays empty, as it is for
  bwrap's in-place runs. launch.json's keys come back in serde_json's order when `prepare` adds notes (pot reads them
  by name; keeping the order would need serde_json's `preserve_order` and a new crate, so it is left: X6).

## Run and cleanup

**`run`** reads `container.argv` and `container.env` (regular files only, never a link). Just before it starts the
engine, it checks that the run folder's engine paths are as `prepare` left them (audit R2), since the engine writes
through a link and binds the run's files. `enginestore`, `enginehome` and `rootfs` (docker: `dockercfg`) must be real
folders. `engineroot`, `enginetmp`, `emptydir` and `potcfg` must be real folders or absent. The run's files must be
regular files or absent. Every file and folder of the run's that the plan binds (`policy.json`, `denials`,
`passwd` and the rest, S4) must still be the kind `prepare` recorded. `container.id` must be absent, and `status` a
file or nothing (an empty folder there is removed). Otherwise `run` refuses, naming each path, and the engine
never starts. It starts the engine with the caller's environment cleared but for the names `container.env`
keeps, then the values it sets. stdin, stdout and stderr are the engine's. It adds `--tty` when stdin is a terminal.
Before the engine it makes the named pipe ([above](#the-engines-configuration)), starts the proxy
([The network](#the-network)) and the bindings' helpers ([The relays](#the-relays)), then
checks the run folder again, the pipe and the sockets included (each must be what `run` just made: a pipe, a socket). Whatever it started is stopped and removed when the command ends, and on
every early return. docker's root is the config's image, by default
`localhost/pot-empty:1`. `run` imports it from an empty tar when it is missing (`docker import`) and refuses an image
that is not the one empty layer with no configuration (R4): `Entrypoint`, `Cmd`, `Env`, `Volumes`, `User`,
`WorkingDir`, `OnBuild`, `Labels`, `ExposedPorts`, `Healthcheck`, `StopSignal`, `Shell` and `ArgsEscaped` must be
empty, null or unset. Its name is content-stable, so runs share it and `cleanup` leaves it.

**`run` returns only once the container is gone** (audit N7). With `--rm`, conmon's cleanup (its exit command, a
`podman container cleanup`) outlived `podman run` and recreated `enginestore` after `cleanup`. So there is no
`--rm`: once the engine exits, `run` removes the container (podman: `rm --all --force --time 0` in the run's own
store, so a container whose id never reached the cidfile goes too; docker: `rm --force --volumes` with the run's name,
R1, R4). It then waits until none of the engine's processes for this run is left, up to 30 s. Those are a podman
named as the configured program is (its name, its real file's, or nix's `.NAME-wrapped`, S7) whose arguments hold
the exact pair `--root RUNDIR/enginestore` (its `run`, `rm`, `stop` and conmon's exit command),
and a conmon whose bundle (`-b`) is in the run's store, whose `--exit-dir` is the run's, or whose pidfile is in the
run's runroot. A process that only names a path there is not one of them (R5). A conmon still there 3 s after a
successful `rm` is an orphan (L2): its podman was killed with SIGKILL during the create, before it recorded the
container, so no `rm` can name it, and its `crun create` waits for that podman forever. It is stopped with SIGKILL,
everything below it first (the runtime, and a container process it reaped), so the wait ends and `cleanup` and the
next look remove the state instead of keeping it. What such a create leaves outside the run folder is crun's own
state for the container (`$XDG_RUNTIME_DIR/crun/ID`: its config, `exec.fifo`, `status`), on a tmpfs, which pot
does not remove. It writes the status to `RUNDIR/status`, as bwrap's `run` does, and exits with it: the command's
exit code, or 128 and the signal's number when a signal ended the engine. A removal that failed is one line on
stderr; the status is still the command's.

**Signals.** SIGINT is the command's: `run` keeps running, and the terminal sends it to the engine too, which passes
it on (bwrap's `run` ignores it the same way). SIGTERM or SIGHUP stops the container through the engine (`stop
--time 10`: SIGTERM, then SIGKILL after 10 s), then `run` removes it as above. A stop before the container exists is
retried each second until it does, so the engine's create is never cut off half done (R1: an early SIGTERM had left
a docker container behind). podman with still no container after 10 s is killed; its store is the run's alone. The
handlers are in place before `run` checks anything: a SIGTERM before the engine starts ends the run with 143, its
status recorded, and no engine started (S6). `status` exists once `run` has finished, as pot's `helpers_alive`
reads it.

**`after` without a `status`** (QA of the siblings slice): when `run` never finished (pot killed with its process
group, then a recovered `after`), the container outlives it, the engine's own processes keeping it, and its command
goes on writing. For a look (write access in place, a clone) `after` first removes the run's container and engine
state as `cleanup` does, so the look sees what the run left, as under bubblewrap, where that SIGKILL ends the command;
when it can't, `after` fails, naming why, and pot keeps the run in review (K1).

**`cleanup`** (audit N6) removes, in order:

- The run's helpers, if they still run, each a process whose working folder is the run folder, whose arguments are a
  helper's and whose program (`/proc/PID/exe`) is that helper's real file (`lifecycle::helper_program`; A3, QA
  2026-11-22: a decoy with the same words is left alone): the proxy (`proxy.sock` and the run's own `--denials
  RUNDIR/denials`) and the broker (`relay.sock` or `git.sock` and the same `--denials`), the config's python, which a
  `run` killed with SIGKILL leaves for up to a second; the nix relay (socat on `nix.sock` running `./nix-relay`), the
  config's socat, and a daemon it started for a connection (`daemon --stdio --force-untrusted`), `hostTools.nix`,
  which never stop by themselves. Each is stopped with SIGTERM, then SIGKILL
  after 2 s; one that would not stop is named.
- The container, through the engine (podman's when the run's store is not empty; docker's by the run's name),
  waiting for the engine's processes as `run` does. The engine is never handed a linked path (R2). When
  `engineroot`, `enginetmp` or `enginehome` is not a real folder, or the removal or the wait fails, the engine's
  state is kept whole and named, never deleted under a container that may still run. So it is when `enginestore`
  is not a real folder, and whenever a process of this run's engine is alive, whatever the store is (S2: deleting the
  runroot under a live container left its mounts in podman's namespace, which no later cleanup could remove).
- The engine's state (`enginestore`, `engineroot`, `enginetmp`). What the user can't remove (files of another id of
  the user namespace, an overlay's mode-000 `work/work`) is removed with `podman unshare rm -rf`, run by a podman
  whose own store is a private temporary folder, never the run's.
- The engine's home, what `prepare` placed (`bin/` among it), the named pipe, the proxy's and the bindings' sockets
  and the nix relay's script. `proxy.log` and `bindings.log` stay, as bwrap's do (the run's record; `after` reads
  the proxy's). It never follows a link planted in the run folder (a
link is removed, not followed) and never empties a folder that should be empty (`rootfs`, `emptydir`). Every
removal it could not make is named in one refusal (exit 1); what it removed stays removed, so it can run again.

Outside the run folder, as with any rootless podman: the OCI runtime's state for a running container
(`$XDG_RUNTIME_DIR/crun/ID`, gone once the container is removed) and the user's podman pause process, which keeps
the user namespace for later podman commands and is shared with them.

## The network

An effective `network` item of class `reach` is carried out with pot's own proxy, as bubblewrap does: the run reaches
exactly the allowlist, through the proxy, and nothing else (policy-1 rule 5). The container keeps `--network none`,
so it has only `lo`: a connection that bypasses the proxy has no route, and 127.0.0.1 is the run's own loopback,
never the host's.

- **The proxy, on the host.** `run` starts `PYTHON -I -S PROXY proxy.sock --denials RUNDIR/denials --context CTX
  [--tmux TMUX --pane PANE] --fix FIX [--sibling 1] HOST:PORT…` (bwrap's command; `prepare` writes it in
  `container.env`), in the run folder, before the engine. Its socket is `proxy.sock`, relative to its working folder:
  a run folder's path may be longer than `sun_path`'s 108 bytes. Its log is `proxy.log`, made afresh, never through a
  link. Its environment is the caller's `PATH HOME USER LOGNAME LANG TMUX TMUX_TMPDIR XDG_RUNTIME_DIR` and nothing
  else (bwrap passes the whole environment; the caller's secrets never reach this proxy). `run` waits up to 5 s for
  the socket, else refuses with the log's last line. The proxy refuses a host not allowed (403), records it once in
  `denials` (the run's `/run/pot/denials`), and never reaches the host's loopback: a name that resolves to it is
  refused (`LOOPBACK`).
- **In the run.** The run folder's `proxy.sock` is bound read-only at `/run/pot/proxy.sock`, a short path whatever
  the run folder's. The entry's bash (always used with the network) starts the config's `socat` on 127.0.0.1:3128,
  forwarding to that socket, with its streams `/dev/null`, its arguments pot's and its environment bash's own (no
  variable of the run's is declared yet), and waits until it listens (`/proc/net/tcp`, as bwrap's `netwrap`), then
  declares the variables and execs the command. socat is the command's child, as under bubblewrap; when the command
  ends, the engine's init (PID 1) exits and the kernel ends every other process of the container, socat included, so
  it never keeps the container alive. socat and its closure (`netClosure`) are bound read-only.
- **The variables**, bwrap's `run_env`'s, set last: `HTTPS_PROXY`, `https_proxy`, `HTTP_PROXY`, `http_proxy`,
  `ALL_PROXY` and `all_proxy` are `http://127.0.0.1:3128`, and `NO_PROXY` and `no_proxy` `localhost,127.0.0.1,::1`.
  With the network every variable passed by name goes over the named pipe, as with a secret, so the command's
  environment is exactly the plan's.
- **The end.** When the command ends, `run` stops the proxy (SIGTERM, then SIGKILL after 2 s, bwrap's
  `stop_helpers`) and removes its socket. The proxy is `run`'s child and stops itself once its parent is gone
  (`proxy.py`'s `orphaned`, checked each second), so a `run` killed with SIGKILL leaves no proxy behind (tested: gone
  within a second or two); `cleanup` stops one still there.
- **`after`** reads `proxy.log` (a regular file only) as bwrap's does: each `DENY host:port` counted in `denials`,
  each `LOOPBACK host:port address` in `loopback`.
- **Bounds.** What a run can make the proxy keep or write on the host is bounded, however many destinations it tries
  (msb network review 1, finding 4). The proxy remembers 256 refused destinations: past them it writes one line to
  `denials`, `pot (CTX): the run tried more than 256 refused destinations: the rest are not listed here.`, and shows
  nothing more for them. The pane shows at most 3 messages in 10 seconds; what it drops is said in one message when
  the 10 seconds end, `pot (CTX): the run tried N more refused destinations · the exit line lists them`. A host name
  longer than 253 characters is a malformed request. Its log stops at 4 MiB with one line, `LOGFULL`. The broker's
  denials are each written once, at most 256, then one line; its log stops at 4 MiB with `broker: log full`. `after`
  (bwrap's, the container's, msb's) reads the first 8 MiB of `proxy.log` and lists 256 destinations of each kind; the
  rest are counted in one denial `{ "host": "(more)", "count": N }`, and a full log (`LOGFULL`, or one longer than
  what is read) adds `{ "host": "(log full)", "count": 1 }`: the counts before it are exact, nothing after it is
  counted. The exit line says each: `pot (CTX): the run tried N more refused destinations (not listed)`, `pot (CTX):
  the proxy's log is full: later requests are not counted`; neither is a `net` event.

## Bindings

A `credential` or `mcp` binding (policy-1 `bindings[]`) is carried out as bwrap.py carries it out (`credentials`,
`deliver`, `mcp_servers`; `bindings.rs`). A binding holds references only, and so do `prepare`'s files.

- **The values, at run time.** Before it starts anything, `run` reads each binding's variables on the host, from its
  `from`: `file` or `envFile`, a key file of `NAME=VALUE` lines (`export NAME=VALUE`, `#` comments, one pair of quotes
  stripped; a leading `~` or `~/` is the caller's `HOME`; `~user/` is not expanded, so such a path is refused as missing, where
  bwrap's `expanduser` would read it), or for a `credential` of one variable with no such line in `file`, the whole
  file, stripped (a token file); `env`, a host variable of another name (a binding of one variable); nothing, the
  host's variables of the same names. A variable the host has unset is left out. A key file that can't be read, has
  no `NAME=VALUE` line where one is needed, or lacks a variable (but `AWS_CREDENTIAL_EXPIRATION`) stops the run before
  the engine starts, with bwrap's message, which names the binding and the file and never the value: `the credential
  binding SELECTOR reads FILE: No such file or directory`. So does a via-file mcp key with a quote, a backslash or a
  control character (below), and a NUL in a value that goes as a variable (bwrap would pass it truncated).
- **`via: env`.** The value goes over the named pipe as the variable's record, as a secret's does: never in a file, an
  argument or the engine's environment. Every run with a binding uses the pipe, under both engines.
- **`via: file`.** `prepare` makes the run folder's `secrets/` (mode 0700, emptied) and binds it read-only at
  `/run/pot/secrets`, as bwrap binds its own. `run` opens it without following a link (it must be the caller's, 0700)
  and writes each value to `NAME` there, created exclusively (`openat` with `O_EXCL|O_NOFOLLOW`, whatever was at the
  name removed first), mode 0400, owned by the caller, which is the run's user under both engines (podman's
  `keep-id`, docker's `--user` with no user namespace). Just before the engine starts it checks the folder again: the
  caller's, 0700, holding exactly those files, each a regular file of the caller's, 0400. The variable's record is the
  file's path in the run, `/run/pot/secrets/NAME`. The run reads the file, and can't write, replace, `chmod` or remove
  it, or add one beside it (a read-only bind; every process of the run is its user, with no capability). `run`
  removes `secrets/` when the command ends and on every early return after it writes the files (a run that stops
  reading a value leaves the empty folder `prepare` made, holding nothing, for `cleanup`); after a `run` killed with SIGKILL, `cleanup`
  removes it, and so does the next `prepare`, before anything else, even when it then stops. This is the one file
  policy-1 rule 6 allows.
- **Precedence**, as bwrap's `run` (`env.update(deliver(credentials()))` after `run_env`): a binding's variable beats
  pot's values, `env.set`, the items and the proxy's variables. So a binding's variable is never set by the entry's
  last hop: it goes over the pipe, and when the binding has no value at run time, its record is what the plan would
  have given it (the host's value when it is also an env item, `TERM` or `COLORTERM`, else pot's value, else unset).
- **`mcp.json`** is bwrap's, byte for byte (`json.dump(…, indent=2)`, ASCII only): `{"mcpServers": {SERVER: {"type":
  "http", "url": URL, …}}}`, written by `prepare` for every run (`{"mcpServers": {}}` without an mcp binding) and bound
  read-only at `/run/pot/mcp.json`. With `via: env`, `headers` holds `HEADER: "SCHEME ${NAME}"`: the client expands the
  variable, and no value is in the file. With `via: file`, a `headersHelper`, `read -r v < "$NAME"; printf '%s%s%s'
  '{"HEADER": "SCHEME ' "$v" '"}'`, reads the key with shell builtins and prints the header; `run` refuses a key with a
  quote, a backslash or a control character, which that JSON could not carry (bwrap's message, `… use via = "env"`).
- **Shown**, as bwrap's `print_command`: `prepare --print` names each binding's variable, a via-file one with its
  file's path, another as `(the run holds it)`.
- **Names.** `prepare` refuses a binding's variable bash can't hand over (`engine::bash_sets`, as for an env item) or
  that is not a `NAME`. The engine list (`engine::configures_engine`) does not apply: no binding's variable reaches
  the engine.

## The relays

The `status.relay`, `git.fetch` and `nix` bindings are carried out as bwrap.py carries them out (`write_own`,
`run_env`, `start_bindings`): the run reaches a helper on the host over a socket, and the helper decides.

- **What the run sees.** Each binding's socket at its `socket` (`/run/pot/relay.sock`, `git.sock`, `nix.sock`): the
  run folder's socket of that name, bound read-only (connecting to a socket is not a write to the mount; tested under
  both engines). The container keeps `--network none`: a Unix socket reached by path through a bind crosses network
  namespaces, so no relay inside is needed (the proxy needs socat only to turn TCP into its socket). With
  `status.relay` or `git.fetch`, the shims in the run folder's `bin/`, bound read-only at `/run/pot/bin`, first on
  `PATH`: `workmux` and `pot-ssh`, bwrap's text (`#!/bin/sh` then `exec PYTHON -I -S SHIM workmux|ssh "$@"`), which
  run pot's `shim.py` with the config's python, both under a path the run binds (`shimClosure`). bwrap places `bin/`
  for every run; here it is placed only with one of these two bindings, so a run without them has no `/run/pot/bin`
  on `PATH`. With `git.fetch`, `GIT_SSH_COMMAND=/run/pot/bin/pot-ssh` and `GIT_SSH_VARIANT=ssh`. With `nix`, the whole
  store read-only (`/nix/store` bound onto itself, so the host daemon's new outputs appear at once), `NIX_REMOTE=
  unix:///run/pot/nix.sock`, `NIX_CONFIG=experimental-features = nix-command flakes`, and `hostTools.nix`'s folder on
  `PATH`, after pot's. The variables are pot's values (`--env NAME=VALUE`, or the last hop's with the pipe), in
  bwrap's order: after `env.set`, before the items. `prepare` refuses `closure-store` with the nix binding (pot drops
  it; this backend never claims it while binding the whole store).
- **What runs on the host,** started by `run` in the run folder, after the proxy and before the engine, each with an
  environment of its own and its stderr in `bindings.log` (made afresh, never through a link):
  - **pot's broker** (`status.relay`, `git.fetch`): `PYTHON -I -S BROKER --context CTX --denials RUNDIR/denials
    [--status relay.sock --workmux WORKMUX [--pane PANE]] [--git git.sock --ssh SSH (--binding --remote PATTERN…
    [--key-file FILE])…]`, bwrap's command: one `--binding` group per git.fetch binding, its remotes and its own key
    file (`/bin/false` as workmux when the host has none; a key file's `~` is the caller's `HOME`, expanded by `run`,
    as bwrap's `expanduser` and the credential bindings take it: A2).
    It relays only `set-window-status` and `register-agent` to host workmux, on the pane that launched the run, and
    brokers only `git-upload-pack` to a bound remote: what host ssh would reach (`ssh -F ~/.ssh/config -G`, the
    caller's `HOME`'s config), run with a config of the fetch's own in the run folder (`BatchMode`, no connection
    sharing, the key of the binding that allows it its only identity; [git.fetch](pot.md#capabilities)); a refused
    fetch is recorded in `denials`. Its environment is the proxy's list (`PATH HOME USER LOGNAME LANG TMUX TMUX_TMPDIR
    XDG_RUNTIME_DIR`), `SSH_AUTH_SOCK` (for `key.agent`) and `KRB5CCNAME` (GSSAPI ssh, for `key.agent` only: a `key.file`
    fetch's ssh never gets it, and its config turns GSSAPI off), nothing else of the
    caller's (bwrap passes the whole environment; what is dropped fails narrower: ssh lacks that credential).
    It stops itself once `run` is gone (`broker.py`'s `orphaned`), and on SIGTERM; either way it first kills and
    reaps its workers (host ssh, its `ssh -G`, host workmux: each the leader of a process group of its own, in the
    run folder, dying with the broker through `PR_SET_PDEATHSIG`, its whole group killed before it is reaped).
  - **the nix relay** (`nix`): `SOCAT -lf /dev/null UNIX-LISTEN:nix.sock,fork,unlink-early,mode=600 EXEC:./nix-relay`,
    bwrap's, where `nix-relay` (written by `run`, mode 0500, never through a link) is `exec NIX daemon --stdio
    --force-untrusted --process-ops --extra-experimental-features 'daemon-trust-override mounted-ssh-store'`: the run
    is an untrusted client of the host's daemon (tested: `nix store info` says `Trusted: 0`), and builds and adds to
    the store through it. Its environment is `PATH HOME USER LOGNAME LANG TMPDIR XDG_RUNTIME_DIR XDG_CONFIG_HOME
    XDG_CONFIG_DIRS XDG_CACHE_HOME NIX_REMOTE NIX_CONF_DIR NIX_USER_CONF_FILES NIX_CONFIG NIX_DAEMON_SOCKET_PATH
    NIX_STATE_DIR NIX_STORE_DIR` (A4: what reaches the caller's daemon and store). It does not stop by itself
    (socat has no parent-death option, and a backend without `unsafe` can't set one): `run` stops it, and `cleanup`
    after a SIGKILL of `run`, as bwrap's `cleanup` would have to.

  Each socket is relative to the run folder (a run folder's path may be longer than `sun_path`'s 108 bytes). Whatever
  is at a socket's or the script's name is removed first (a link is removed, never followed; a folder refuses); `run`
  waits up to 5 s for every socket, else refuses with `bindings.log`'s last line. A missing `hostTools.ssh` (git.fetch) or `hostTools.nix` stops `prepare` with bwrap's
  message (`git.fetch's broker needs ssh on the host's PATH`, `the nix capability's relay needs nix on the host's
  PATH`); a missing workmux does not. `prepare --print` stops so too (A5). A daemon that builds without its sandbox,
  or binds host paths into it, never gets here, nor one the root doesn't trust with the run's builds (`trustDaemon =
  true` on the nix binding: the builds run with the daemon's authority and environment, a fixed-output build can read
  that environment, a proxy's credentials say, and its `impure-env`, and its remote `builders` and hooks act on
  them): pot's core refuses the nix binding before `prepare`, for every backend ([the nix
  capability](pot.md#capabilities)).
- **The run-folder files, checked as the pins are** (A1, QA 2026-11-22). The engine binds `bin/` and each socket by
  path, so a process that can write the run folder (the caller's uid: a process of the caller's, never the run, which
  can't write pot's state) could hand the run another file between a check and the engine's mount: the review won
  that race 11 of 15 times under podman and 10 of 10 under docker with a socket swapped for a link, before these
  checks. Now: `prepare` records `bin/`'s and each shim's device, inode, size and status-change time, each shim with
  one link, and `run` refuses one that changed before the engine starts (`the run folder changed since prepare: …;
  run prepare again`: a shim replaced by a hard link, a second hard link, `bin/` replaced). Just before the engine,
  `run` checks that each socket is a socket (`lstat`, never through a link) and appends its device and inode to
  `binds.txt`. The entry's check ([Write access](#write-access): `PIN_CHECK`) then compares, inside the container and
  before the command, `/run/pot/bin` and each `/run/pot/*.sock` (each a mount point of the recorded inode) and each
  shim in `/run/pot/bin` (`=DEV:INO:1`: the recorded inode with one link), and stops the run (125, naming each) on a
  mismatch: the command never reaches a socket or shim swapped in after `run`'s check (tested: 10 tries of the race
  under each engine, `a_socket_swapped_for_a_link_while_run_starts_is_never_used`, the decoy never reached). What
  stays out of reach, as under bubblewrap: a writer of the run folder that replaces a socket with another socket
  before `run`'s check, rewrites a shim in place after it, or rewrites `binds.txt` itself; such a writer is the
  caller.
- **The end.** When the command ends (and on every early return), `run` clears the caller's pane when it relayed to
  workmux (`WORKMUX set-window-status clear` with `TMUX_PANE`, bwrap's), stops the broker and the relay (SIGTERM, then
  SIGKILL after 2 s), stops a relay daemon still serving a connection, and removes the sockets and `nix-relay`. A
  SIGTERM of `run` does the same once the container has stopped. After a SIGKILL of `run`, `cleanup` stops what is
  left and removes them ([Run and cleanup](#run-and-cleanup)).

## Clone mode

A dispatch clone (`pot dispatch`, design §9) as bubblewrap carries it out (`prepare`'s clone branch, `clone_after`,
`sandboxed_git`), with the same code where the code is pot's own:

- **Same path.** The clone (in pot's state) is bound writable at the workspace's original path, so the backend proves
  `same-path-clone` (`probe`, when the config names the look's programs, `python`, `pins` and `git`, and `gitClosure`, a
  file of store paths holding `git`'s real file, or under the closure image `runGit`, a git the image holds, and core's
  `clonelook.py` and `bwrap.py` are beside `pins`). Without
  them `probe` does not prove it and `prepare` refuses clone mode, named; a policy whose backend did not prove it (a
  clone at its own path, Seatbelt's way) is refused too: this backend never runs a clone where the run's paths would
  not be the repository's.
- **Its pins.** `prepare` runs `PYTHON -I -S PINS clone GIT RUNDIR` (core's `pins.py`): bwrap's `Pins` over the clone,
  with its hooks pinned, nothing placed, and a proposal path (agent configuration) that is a link, or under one, refused
  with bwrap's message. Each of the clone's git directories is bound writable and its config, hooks, `.git` files and
  protected paths read-only, each onto the same place under the original path; the placeholders are created in the
  clone first (and removed by `cleanup` while they hold what `prepare` wrote). Every pin is recorded and checked again by
  `run` and by the entry inside the container (X1), as with write access in place. Hidden paths and sockets are not
  masked in a clone, which holds only what git holds, as under bubblewrap.
- **before.json** records each clone the run's `after` stages (`pins.py before`), but for a sibling in its caller's
  clone (`inClone`), whose caller stages it. `cleanup` keeps `before.json`, as bubblewrap does: a recovered `after`
  (`pot review`) reads it again.
- **The host's look** (`after`) is bwrap's `clone_after` itself: `PYTHON -I -S CLONELOOK GIT RUNDIR SELF --config
  CONFIG git` (core's `clonelook.py`, which imports `bwrap.py`), in the look's environment plus the engine's variables.
  The clone's branches are staged into `RUNDIR/staging` with fsck through an upload-pack, and its status read, never
  by host git in the clone: each of those git commands runs in a container of its own, by this binary's hidden `git`
  verb (`pot-container --config CONFIG git RUNDIR CLONE CWD -- ARGS`), where bubblewrap runs bwrap and Seatbelt
  sandbox-exec. That container has the clone read-only at `/clone` (one of the policy's clones, its own real path),
  `gitClosure` read-only (under the closure image: the image as its root, and `runGit`), `--network none`, no capability, an empty read-only root with its own `/tmp` as `HOME`, and
  runs `GIT -C CWD -c safe.directory=* -c core.hooksPath=/dev/null -c core.fsmonitor=false ARGS` with
  `GIT_CONFIG_NOSYSTEM=1` and `GIT_CONFIG_GLOBAL=/dev/null`. Its engine state is a folder of its own under
  `RUNDIR/gitlook/`, removed with the container (and waited for) before git's status goes back; the next look and
  `cleanup` remove one an interrupted look left, through the engine, and keep and name a folder whose container they
  could not remove (QA: a recovered look had removed `gitlook/` whole, and docker's container of the interrupted look,
  its record gone, was left to no one). The event's clone fields (`base`, `refs`, `refCommits`, `commits`,
  `unsigned`, `scions`, `gitlinks`, `touches_host_run`, `agent_config`, `repo_kit_change`, `root_repo_change`,
  `root_attention`, `uncommitted`, `new_git_metadata`, `size`, `fetch_failed`) are bwrap's.
- **Removal** of the clone is pot's core (`pot review --discard`, `prune`), never following a link, whatever the backend.

## Siblings

v2.20.0's siblings, not nesting ([pot-siblings](pot-siblings.md)), as bubblewrap carries them out (`has_siblings`,
`start_bindings`, `stop_helpers`, `cleanup`): a narrower child is never started inside the container; the host starts it
beside the run, under its own policy only.

- **When.** A children row of `how: sibling` and launch.json's `hostPot` (bwrap's `has_siblings`). Without `hostPot` no
  broker starts, as under bubblewrap, and a wrapper in the run finds none (exit 126: run it on the host).
- **The broker.** `run` starts pot's `siblings.py` (beside the config's `broker`) with the config's `python`, in the run
  folder, before the engine: `PYTHON -I -S SIBLINGS --socket children.sock --run RUNDIR --tree STATE/trees/TOP --context
  CTX --entry HOSTPOT`, bwrap's command (`STATE` the run folder's grandparent, `TOP` the name of launch.json's `tree`).
  Its stderr is appended to `bindings.log`. It gets the caller's whole environment, as bubblewrap's does, and unlike
  this backend's other helpers: each sibling is a host start of pot (`pot run --sibling`), which composes and admits
  the sibling and reads its own bindings' values from the caller's variables, as `pot CONTEXT KIT:CMD` on the host
  would. The engine never sees that environment.
- **What the run sees.** The run folder's `children.sock`, bound read-only at `/run/pot/children.sock` (connecting is not
  a write to the mount), checked as the relays' sockets are: `run` checks it is a socket and records its device and
  inode in `binds.txt`, and the entry's check stops the command (125) when the engine bound another file there.
- **fds 0-2** cross the container's boundary by `SCM_RIGHTS` as they cross bubblewrap's: the client and the broker take
  only a terminal (the engine's own pty with `--tty`), a pipe (the engine's, or the client's own in front of anything
  else), a socket or `/dev/null`.
- **The sibling's backend** is its caller's (pot's `sibling_entry` asks for the caller's `backend.name`): a sibling of a
  container run is a container run of its own, never a container in the caller's container.
- **The end.** When the command ends (and on every early return) `run` sends the broker SIGTERM and gives it 12 s
  (bwrap's), which it spends stopping each sibling (SIGTERM to its session, again each second, SIGKILL after 10 s); the
  broker also stops itself once `run` is gone. **A sibling that is a container run** (its own `siblingOf`) is stopped
  with `stop --time 3` (Seatbelt's 3 s), and its stop and removal run in a process group of their own: its broker sends
  SIGTERM to its whole session each second and SIGKILL after 10 s, which before this ended the engine's own `stop` each
  time and then `run`, leaving a command that ignores SIGTERM running in its container (found in this slice's own
  review, under podman; `a_container_sibling_stops_within_the_brokers_grace`, both engines). Such a command's status is
  then 137 under podman; docker's client reports 1.
- **Differences from bubblewrap, stated.** A sibling's standard input is its container's: the engine's pipe (or pty),
  never the fd its caller handed over, so a sibling given `/dev/null` reads that through a pipe (`[ -p /dev/stdin ]` is
  true); nothing of the caller's crosses either way. A container run has no generated `~/.gitconfig` yet (above), so a
  commit in it, a hook's included, names its author (`git -c user.name=… -c user.email=…`) or fails as git does. `cleanup` stops one still there (a process in the run folder whose
  arguments hold `children.sock` and `--run RUNDIR`, and whose program is the config's python), removes `children.sock`,
  and, for a top run (no `siblingOf`), the tree's slots, `STATE/trees/NAME`.

Tested in `run.rs` under both engines with a fake host entry (`podman_a_sibling_is_started_by_the_host`,
`docker_…`): the request reaches the host entry with the run folder, the row's key, the arguments and the cwd; the
entry is a session leader on the host; its output is the run's and its stdin the run's pipe; its status (7) comes back;
the client killed stops it (SIGTERM); the run's end stops it before `run` returns; no broker, socket or tree is left.
End to end through pot, `tests/run.sh sibling` under each engine given (`POT_TEST_PODMAN`, `POT_TEST_DOCKER`): the
same siblings, a dispatch clone and its look, a killed dispatch recovered, and a dispatch whose look is interrupted
(`look_left`). Under docker a run proves no `resource-limits`, and says why (before 0.3.0 pot claimed it for every
run without a terminal, which `prepare` refuses under docker, so the docker leg was skipped).

## Refusals

`prepare` refuses, naming every gap in one line, never running without one (policy-1 rules 1-5):

**What the contract says a backend built apart must refuse** (the policy is read strictly: an unknown field is
refused, since a field this backend does not know could narrow the run):

1. a `version` other than 1; a `backend.name` other than `container`;
2. a guarantee in `backend.proved` or `requires` this contract does not know, or a `requires` the probe did not
   prove; a proved guarantee this slice does not uphold;
3. an effective item of an unknown kind; a malformed item (the schema's conditionals and patterns);
4. a binding of a reserved or unknown capability; an effective `unsandboxed` item.

**What this slice does not carry out yet** (each is refused, never dropped):

- write access when launch.json has no `pins` for a workspace (a pot before 0.3.0), or the config names no `python`,
  `pins` and `git`;
- clone mode, when the config names no `python`, `pins`, `git` and `gitClosure` (or `clonelook.py` and `bwrap.py` are
  not beside `pins`), and a clone at its own path (`same-path-clone` not proved) ([Clone mode](#clone-mode));
- the network, and `private-proxy`, when the config's `python`, `proxy`, `socat` and `netClosure` do not pass
  `probe`'s test (above);
- `status.relay` or `git.fetch` when the config names no `python`, `broker` and `shim`, or they fail
  `render::broker_gaps` (above); `nix` when it names no `socat`, or that is not a file; `closure-store` with `nix`;
- a children table with a `sibling` row, with launch.json's `hostPot`, when the config names no `python`, `broker` and
  `shim`, or `siblings.py` is not a file beside `broker` ([Siblings](#siblings));
- a `hookEnv` naming a variable other than `GIT_INDEX_FILE` and `GIT_PREFIX`;
- inspect's `view`;
- `dir` items (folders of links) and `file` items in mode `seed` or `reassert`;
- `resource-limits` under docker (pot never claims it there: its probe does not list it);
- a path a bind can't name (`:`, `,`, `"` or a control character, such as a newline: X5), a sealed entry whose name is not
  UTF-8 (named), and a command whose name holds `=` (`env` would read it as a variable);
- a run's variable that configures the container engine, or that bash can't hand over (above); a binding's variable
  that bash can't hand over, or that is not a `NAME`;
- a path that is not its real path, and a bind source that does not exist (above).

It stops the run, as bwrap does and not as a gap, on a binding's host program missing from `hostTools` (ssh for
git.fetch, nix for the nix relay: bwrap's messages), on a pin pot's core could not make (launch.json's `refused`: a
link, a hard link), with its message, and on a pin that changed since ([Write access](#write-access)).

A decoding error names where it is and what was expected there (`items[2].effective: expected a boolean`), never the
value found: a secret misplaced into a field is never printed. `prepare` can run again: it replaces its files, never
writing through a link planted in the run folder, and names the file it could not write.

Not placed yet, which leaves the run narrower than bubblewrap's, never wider: `/run/pot/README.md`, `explain.txt`,
`why.json`, `bin/` without `status.relay` or `git.fetch` (bwrap's holds only their shims), `notfound/` and `bash_env`
(the not-found advice), `~/.gitconfig`, and `/run/current-system`. So the command's environment is bwrap's but for
`BASH_ENV`, the exported not-found handler, `/run/pot/notfound` on `PATH`, and `/run/pot/bin` on it without those
bindings (tested against bwrap.py's own `run_env` and `deliver`, with and without them). With read
access a sealed folder stays plainly read-only, as the whole workspace is (bwrap seals it there too); with write
access it is sealed as bwrap seals it ([Write access](#write-access)). The hidden-path start notes are given for
write runs only.

## What's next

1. The conformance review with executed evidence per guarantee, siblings and clones included (plan step 4).
2. pot choosing the backend from a root, probing it for every run.

## Sources

- [backends/common/src/policy.rs](../../backends/common/src/policy.rs) (reading policy.json/1, shared with the
  [msb backend](msb.md)); [backends/container/src/](../../backends/container/src/): `policy.rs` (this backend's name), `probe.rs`,
  `render.rs` (the flags, the relays' binds, shims and commands), `bindings.rs` (the credential and mcp bindings),
  `lifecycle.rs` (run's and cleanup's commands, the helpers cleanup knows, the after event), `main.rs` (the verbs,
  the helpers `run` starts)
- [backends/container/tests/run.rs](../../backends/container/tests/run.rs): real containers, when `POT_TEST_PODMAN`
  or `POT_TEST_DOCKER` names the engine (rootless podman 5.4.1 and docker 27.5.1 on platform-vm, 2026-11-21): `true`
  and `exit 3` with no engine process or container left at return, SIGTERM stopping the run (143), a killed run's
  container, store and subuid-owned files removed by `cleanup`, and `cleanup` run twice
- The run slice's conformance audit (2026-11-21, flexion-assistant session record
  `2026-11-21-pot-phase-2/container-qa-2.md`) and the fixes for its findings R1-R6, each with a test in `run.rs`: an
  early SIGTERM leaves no container (podman and docker); a link planted after `prepare` is refused by `run`; `cleanup`
  keeps the store when it could not remove the container; a secret's value in no file or engine process; a docker
  image with a configuration refused; a bystander process naming the store not waited for; a mode-000 folder of
  another id removed through `podman unshare`, or named
- This slice's tests in `run.rs` (rootless podman 5.4.1 and docker 27.5.1 on platform-vm, 2026-11-22), under both
  engines: a secret arrives exactly over the named pipe and its marker is in no file of the run folder or
  `$XDG_RUNTIME_DIR/crun`, not in the engine's `container inspect`, and in no exec's arguments (`strace -f -e
  execve` of `run`, which under podman follows into the container's bash and its last hop); a link planted at the
  pipe's path is removed, never written through; a container that never opens the pipe does not hang `run`; with the
  network, `https://example.com` (allowed) answers 200, `https://example.org` is refused (403) and is in `denials` and
  the after event, a direct connection fails, `localhost:PORT` through the proxy is refused as the host's loopback
  (`loopback` in the after event) and the host's listener on 127.0.0.1 is never reached, `/proc/net/dev` shows only
  `lo`; the command's environment with the network is exactly the plan's; the proxy is gone within seconds of a
  SIGKILL of `run`; `cleanup` stops a live proxy and removes its socket
- The bindings slice's tests (rootless podman 5.4.1 and docker 27.5.1 on platform-vm, 2026-11-22), under both
  engines, with fake key files: a marker from each `from` kind (key file, `envFile`, a host variable, the same-named
  one) arrives in each `via` mode; no marker is in a file of the run folder (but its via-file file) or of
  `$XDG_RUNTIME_DIR/crun`, in `container inspect`, in `container.argv`, or in any exec's arguments (`strace -f -e
  execve`); the via-file file is 0400 and the caller's, inside and out, and the run can't write, replace, `chmod` or
  remove it, or create one beside it; `secrets/` is gone when the command ends, after a SIGKILL of `run` then
  `cleanup`, and after a `prepare` that stops (a link planted there is removed, not followed); `mcp.json` has bwrap's
  shape with no value; a via-file mcp key with a quote, and a missing key file, are refused before the engine starts,
  naming the binding and file; the command's environment equals what bwrap.py's `run_env` plus `deliver` computes for
  the same policy (but for what is not placed yet, above)
- The write slice's tests in `run.rs` (rootless podman 5.4.1 and docker on platform-vm, 2026-11-22), under both
  engines, with the pins resolved by `core/pins.py` as pot does: the workspace is writable and a commit works; a
  write, `rm`, `mv` and a rename over each of `flake.nix`, `sub/flake.nix`, `AGENTS.md`, `.git/config`, `.git/hooks`,
  `.git`, the placeholders and a sealed entry fail, so do `mv sub` (a pin's folder), `git config` and a write or
  `mkdir` outside the workspace; a sealed folder's new entry stays in the run folder and is in `sealed_left`; a
  created `missing.md` (protected, absent at the start) is in `touches_host_run`, as under bwrap; in a worktree, the
  common `config`, `hooks`, the worktree's git directory and its `.git` file hold and a commit works; a link on a
  pin and a hard-linked protected file stop `prepare` with bwrap's message and place nothing; a pin replaced, rewritten
  in place, linked or hard-linked after `prepare` stops `run` before the engine starts; after the QA audit
  (2026-11-22, X1-X6, Y1-Y6): a pin swapped for a link while `run` starts is never used (12 to 50 tries under each
  engine), nor is a mask swapped away, with read or write access (15 tries each), a pin path ending with a space is
  checked as it is,
  a pin the container does not see as recorded stops the entry (125) before the command, the command's environment
  gains nothing from the check, and the look's environment holds no caller variable but its own list
- The relays slice's tests in `run.rs` (rootless podman 5.4.1 and docker 27.5.1 on platform-vm, nix 2.34.6,
  2026-11-22), under both engines, with a fake host ssh (it answers `ssh -G` from its arguments and `-F` config, and
  runs `git-upload-pack` on the host for the path asked)
  and a fake workmux: the run's `workmux` reaches host workmux on the caller's pane through the broker, a verb not
  allowed is not relayed, and the pane is cleared when the command ends; `git clone` over ssh through the broker
  fetches a local remote, with a config of its own (`-F`: the binding's key file its one identity, `BatchMode`, no
  connection sharing), and a remote not bound is refused and in
  `denials`; nix through the relay is untrusted (`Trusted: 0`), adds a file to the store and builds a derivation,
  each new path read in the run at once; no helper is left when `run` returns, after a SIGTERM (143), or after a
  SIGKILL then `cleanup` (the broker, the relay and a relay daemon serving a held connection); links planted after
  `prepare` at `relay.sock`, `nix.sock`, `nix-relay` and `bindings.log` are removed, never followed (the decoy
  listener is never reached, the decoy script never runs); the command's environment equals bwrap.py's `run_env`
  plus `deliver` for the same policy (but for what is not placed yet); with `strace -f -v -e execve`, git.fetch's key
  file's contents are in no exec, and the caller's `SSH_AUTH_SOCK` reaches only the broker and the host ssh and
  workmux it runs, never the engine, the relay or the run; `cleanup` stops a live broker and relay (not orphaned) and
  removes their sockets; a missing `hostTools.ssh` or `.nix` stops `prepare` with bwrap's message
- Two fixes' tests in `run.rs` (rootless podman 5.4.1 and docker on platform-vm, 2026-11-28): at a terminal under
  `script`, with a `TMPDIR` and a run folder each over 108 bytes, the command sees a terminal and exits 0 (I1; exit
  127, `crun: open console socket`, before); a clone look's `git` verb killed with SIGKILL as a process group at each
  25 ms from 0 to 600 ms after its start, then `cleanup`: it exits 0 each time, with `gitlook/` gone and no process
  naming it (L2; before, a kill at 75-100 ms left conmon and `crun create` waiting, and `cleanup` kept the store after
  30 s)
- [core/broker.py](../../core/broker.py) (status.relay's and git.fetch's broker), [core/shim.py](../../core/shim.py)
  (the run's shims)
- [backends/common/src/helpers.rs](../../backends/common/src/helpers.rs) (`pot_backend::helpers`, shared with pot-msb):
  the proxy's, broker's and nix relay's commands, starting them and `stop_helpers`; `proxy_refusals` (the after
  event's denials and loopback)
- [core/pins.py](../../core/pins.py): `Pins`, `resolve_workspace` (the pins), `before_look`, `look_after` (the look)
- [core/bwrap.py](../../core/bwrap.py): `prepare`, `run_env`, `credentials`, `deliver`, `mcp_servers`, `write_own`,
  `start_bindings`, `stop_helpers`, `masked`, `Pins`, `cleanup`, `run` (the proxy, workmux's clear),
  `after` (denials and loopback) (the reference backend); [core/proxy.py](../../core/proxy.py)
- [core/pot.py](../../core/pot.py): `launch_facts` (launch.json), `scope_for` (resource-limits)
- The phase 2 spike, executed on platform-vm on 2026-11-21 (flexion-assistant session record
  `2026-11-21-pot-phase-2/spike.md`): rootless podman and docker flags, `--rootfs DIR:O`, no `-w` with `--rootfs`,
  options before `--rootfs`, keep-id against `--user`, docker's `noexec` tmpfs, NoNewPrivileges and `newuidmap`
- A smoke run of this slice's command under rootless podman 5.4.1 on platform-vm (2026-11-21): the run's uid and
  gid kept, the workspace read-only (EROFS), the home and state writable, `CapEff` 0, `NoNewPrivs` 1, seccomp
  filter on, 17 store paths visible, a secret variable passed by name, the container's cgroup under its caller's
  with `--cgroups split`; a `--tmpfs` mask under the workspace bind did not hide the folder, a bind did
- The conformance audit (2026-11-21, real containers) and the smoke runs after its fixes: with `access: none` and
  the workspace's parent bound, the workspace was empty and the command started in the home; with a hostile
  `~/.config/containers` (a volume, a variable, `seccomp_profile = "unconfined"`, a mounts.conf) and
  `CONTAINERS_CONF_OVERRIDE`, the run had `Seccomp: 2`, no variable and neither mount (before: `Seccomp: 0`, both);
  a home tmpfs under a bound folder was empty (before, with podman's default: a copy of the host folder); a `..`
  path and a linked workspace were refused
- The re-audit (2026-11-21) and its smoke run: a granted `CONTAINERS_CONF_OVERRIDE` variable is refused; a caller
  storage.conf with a `mount_program` no longer runs it (before: it ran at the run's start); a mounts.conf left in
  the engine's home is gone after `prepare`; probe leaves its folder empty; a hidden link under a bound folder and
  its real path are both empty in the run
