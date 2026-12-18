---
status: draft
---
# The msb backend (pot-msb)

pot's fourth backend, beside bubblewrap, Seatbelt and the [container backend](container.md): it carries out a run's
[policy.json/1](../../contracts/policy-1.md) in a microVM of its own, booted by a pinned
[microsandbox](https://github.com/superradcompany/microsandbox) (`msb` 0.8.5, its guest kernel Linux 6.12.118) under
KVM, or on Apple-silicon macOS under Hypervisor.framework ([macOS](#macos), unreleased). The run's command runs under a kernel that is not the host's, so this backend proves `separate-kernel`, which no
other backend does. It is a binary of its own behind the policy-1 contract (`backends/msb/`, the flake's
`packages.pot-msb`), sharing the strict policy reader with the container backend (`backends/common/`, `pot-backend`).

It runs dispatch clones only, on x86_64 Linux and (unreleased) Apple-silicon macOS. The clone goes into the VM over `msb exec`'s stdin (a tar) and its
commits come back over its stdout (git bundles), which the host validates and stages as it stages a bubblewrap
clone's; the VM sees no host folder but the store paths it is given. Since its second slice (0.13.0; 0.12.0 was
offline, with no bindings) the run's network goes through pot's proxy on the host, and the `status.relay`,
`git.fetch` and `nix` bindings are carried out, each over a vsock route to a host helper
([The network and the relays](#the-network-and-the-relays)); credentials, MCP and secret variables are still refused.
The transcripts that test it are the pages under [msb/](msb/probe.md).

```
pot-msb [--config CONFIG] probe|prepare|run|after|cleanup RUNDIR [--print]
```

| Verb | This slice | Exit |
|---|---|---|
| `probe` | Prints `{ "guarantees": [ … ] }`, or none beside an `error`; boots no VM ([Probe](#probe), [transcript](msb/probe.md)) | always 0 |
| `prepare` | Checks the policy and refuses what it can't carry out; places `RUNDIR/msb/` (the VM's name, `create.argv`, `plan.json`) and `before.json`. `--print` prints the msb commands and the guest's scripts and writes nothing ([Prepare](#prepare), [transcript](msb/prepare.md)) | 0, or 1 with one line |
| `run` | Starts the run's host helpers, boots the VM, seeds the clone, runs the command, stops the helpers, collects its commits, stops the VM ([Run](#run)) | the command's status; 143 when stopped; 1 when it refused before the command |
| `after` | Recovers a VM whose commits did not all come back, then prints the run's `after` event: bwrap's, with core's `msblook.py` staging the bundles ([After](#after)) | 0; 75 with one line when it is not final: the run's `run` still holds it, a helper of the run's is not confirmed gone, or a recovery that can be retried ([After](#after)); pot asks again later; else 1 with one line |
| `cleanup` | Stops the run's host helpers, then stops and removes the run's VM once its commits are out (`--discard`: even when they are not), then what `prepare` placed; names what it kept ([Cleanup](#cleanup)) | 0 only when no helper of the run's and no machine of the VM runs and none of its state is left (pot may delete `msb/`); 75 with one line when `run` still holds the run; else 1 naming each removal kept |

A refusal is one line on stderr, `pot (<context>): …`; a usage error is clap's, exit 2.

## Opting in

A root offers the backend with mkRoot's `msb` (home-manager: `programs.pot.msb`), and a context names it:

```nix
pot.lib.mkRoot {
  inherit pkgs;
  msb = { };   # or { cpus = 2; memory = "4G"; disk = "16G"; maxDuration = "12h"; bundleMax = "2G"; }
  contexts.vm = { extends = "dispatch"; backend = "msb"; network = "none"; };
}
```

Then `pot vm CMD` runs CMD in a VM, in a dispatch clone of the repository. The root builds the backend's config
([Inputs](#inputs)) and a `pot-backend-msb` wrapper, and adds `backends.msb = { kind = "msb"; program = …; }` to its
manifest. Checked when the root evaluates ([Home-manager options](pot.md#home-manager-options)):

- x86_64 Linux and Apple-silicon macOS (aarch64-darwin, unreleased): `nix/msb.nix` pins msb's build for each, by its
  sha256 in the release's `checksums.sha256`; the macOS one as shipped, its ad-hoc signature, hypervisor entitlement
  and signing identifier checked when it builds. Elsewhere, `pot.lib.mkRoot: msb: the msb backend's msb is pinned for
  x86_64-linux and aarch64-darwin only in this release (this root is aarch64-linux's)`. A pot-msb built for another
  OS proves nothing: `the msb backend runs on Linux and Apple-silicon macOS only in this release`; each OS's
  pot-msb refuses a config built for the other (`the backend's --config C has a Linux key (bwrap): this pot-msb is
  macOS's, and a config built for one OS fails closed on the other`).
- On macOS the guest is aarch64-linux, and every program it runs is an aarch64-linux build: core resolves each run's
  packages for the guest's system ([Composition on macOS](#composition-on-macos)) and builds the run's own guest
  store, one folder holding exactly the run's closure, which the VM sees as its `/nix/store` through one read-only
  share; so `closure-store` is claimed on macOS too. What is cached for aarch64-linux needs no Linux builder; a
  repository's kits bundle and anything else uncached need one ([A Linux builder](../guides/linux-builder.md)).
- Never the default backend, which runs every context: `pot.lib.mkRoot: defaultBackend = "msb": the msb backend runs
  dispatch clones only, …`. A context under it that is not a clone fails when the root builds: `the root's contexts:
  vm: backend = "msb" runs dispatch clones only: give mode = "clone" (or extends = "dispatch")`.
- Unknown keys and malformed limits ([Limits](#limits)).

A run in place under it is usage, refused by pot before any clone or run folder exists (exit 2): `pot (work): the
msb backend runs dispatch clones only: pot dispatch CMD, or pot --clone CMD`. pot probes it for every run, never from
a cache: KVM's and msb's state change under one build ([Which backend](pot.md#which-backend)).

## Inputs

**`--config`** (JSON; unknown keys refused; `./NAME` and `../NAME` are the config file's folder's):

| Key | What |
|---|---|
| `msb`, `msbVersion` | The pinned `bin/msb`, an absolute path to a file (never one on `PATH`), and the version it must report (`0.8.5`) |
| `msbClosure` | A file of store paths: msb's closure, bound read-only into its bubblewrap |
| `guestKernel` | The guest kernel's release (`6.12.118`): every run checks it in the guest before the command starts |
| `kvm` | KVM's device, default `/dev/kvm` |
| `bwrap` | bubblewrap, which wraps every msb process ([Confinement](#confinement)) |
| `image`, `imageRef` | The guest's image (an uncompressed image archive: nothing but `/etc/passwd`, `group`, `nsswitch.conf` and empty folders) and the reference it is loaded as |
| `sh`, `shell`, `env`, `cacert`, `terminfo`, `tzdir`, `baseClosure` | The store paths every run sees, named as bwrap's config names them |
| `git`, `tar`, `mount`, `guestClosure` | The clone's round trip: git and tar on the host (tar of pot's clone, git in pot's staging) and in the guest (the seed's check, the collect), util-linux's mount in the guest (the pins); `guestClosure` their closure, shared into the guest beside the run's |
| `python`, `pins`, `msblook` | The host's look: `python -I -S PINS clone\|before GIT RUNDIR` at `prepare`, `python -I -S MSBLOOK GIT RUNDIR` at `after` |
| `proxy`, `broker`, `shim`, `socat`, `setpriv`, `netClosure`, `shimClosure` | The network's and the relays' programs (bwrap's names). pot's proxy and broker run on the host; the shims (python, `shim.py`) run in the guest under `shimClosure`; socat is a real file under `netClosure` (the guest's relays, and the host's nix relay under setpriv's `--pdeathsig`). `netClosure` joins the guest's store with any route, `shimClosure` with `status.relay` or `git.fetch` |
| `cpus`, `memory`, `disk`, `maxDuration`, `bundleMax` | The VM's limits ([Limits](#limits)) |

On macOS (aarch64-darwin, unreleased) the host and the guest have different store paths, so each shared name keeps
its meaning by side, and the config has no `msbClosure`, `kvm`, `bwrap` or `setpriv` (a Linux config has none of
the keys below):

| Key | Side | What |
|---|---|---|
| `msb`, `python`, `pins`, `msblook`, `proxy`, `broker`, `git`, `tar` | host (darwin) | As on Linux; `git` is pot's staging's, `tar` GNU tar (the seed) |
| `msbSigningId` | host | msb's ad-hoc signing identifier (`msb-55554944e6c7309cd30536eaadec7def3171b8a4`), which pot-msb's Seatbelt profile scopes msb's process rules to |
| `sandboxExec` | host | `/usr/bin/sandbox-exec`, which wraps every msb process in place of bubblewrap |
| `shortDir` | host | The root's `stateDir` and `/m` (`~/.local/state/pot/m`, `~` as the root gives it): the folder of short links for msb's sockets (macOS refuses socket paths of 104 bytes or more) |
| `sh`, `shell`, `env`, `cacert`, `terminfo`, `tzdir`, `mount`, `socat`, `shim` | guest (aarch64-linux) | As on Linux, the guest's builds; `shim` is pot's `shim.py`, run by `guestPython` |
| `guestGit`, `guestTar`, `guestPython` | guest | git and tar in the guest (the seed's check, the collect) and the shims' python |
| `baseClosure`, `guestClosure`, `netClosure`, `shimClosure` | guest | Closure lists of the guest's programs: the base set, git, tar and util-linux, socat, and python with pot's sources. Each is in every run's guest store |

The guest's `/nix/store` is not the config's: it is launch.json's `guestStore`, the run's own
([Composition on macOS](#composition-on-macos)).

### Limits

| Limit | mkRoot's `msb` key, default | Enforced by |
|---|---|---|
| vCPUs | `cpus`, `2` | msb (`-c`) |
| Memory | `memory`, `"4G"` | msb (`-m`) |
| Disk | `disk`, `"16G"` | msb (`--root-disk`): the VM's disk holds the clone; `prepare` refuses a clone bigger than it: `the clone (9.1 GB) does not fit the VM's disk (msb.disk = 8G)` |
| Time | `maxDuration`, `"12h"` | pot-msb: past it the command is stopped as by SIGTERM, then its commits are collected. msb's `--max-duration` is this and 30 minutes more, a backstop for a VM whose pot-msb is gone (it keeps the disk for `after`) |
| The way back | `bundleMax`, `"2G"` | pot-msb: the run's bundles together; the status is capped at 4 MiB and the git folders' list at 1 MiB |

Sizes are a number and an optional K, M, G or T (powers of 1024); durations a number and s, m or h. msb is always
given every limit (its own defaults are 1 vCPU and 512 MiB). The limits are the VM's, outside pot's systemd scope,
so `resource-limits` is never claimed. mkRoot checks them as the root evaluates (`pot.lib.mkRoot: msb.memory,
msb.disk and msb.bundleMax are sizes such as "4G" (a number, then K, M, G or T)`, `pot.lib.mkRoot: msb.maxDuration
is a duration such as "12h" (a number, then s, m or h)`, `pot.lib.mkRoot: msb.cpus is a whole number of vCPUs, 1 or
more (not 0)`); pot-msb checks them again at `prepare` ([transcript](msb/prepare.md)).

## Probe

Never cached, and it boots no VM (about 2 s on every run). The checks run in this order, each with its own message
([transcript](msb/probe.md)):

1. Linux, else `the msb backend runs on Linux only in this release` (macOS's checks: [Probe on macOS](#probe-on-macos)).
2. `msb` and `bwrap` named, absolute paths to files: `the backend's --config names no msb program: give its absolute
   path (pot-msb never runs an msb it finds on PATH)` (for bubblewrap, `… a bubblewrap it finds on PATH`).
   The VM's limits, read as `prepare` reads them: `the backend's --config has memory = "4Q": not a size …`.
3. `msb --version`, with an empty environment but `HOME` and `MSB_HOME`, a private folder of its own, reports
   `msbVersion`: `msb 0.8.4 is not the pinned 0.8.5`.
4. `kvm` is a character device, misc 10:232, that opens read-write: `/dev/kvm: can't open it read-write (Permission
   denied): the msb backend needs KVM (the kvm group)`.
5. `msb --version` again, under the bubblewrap that wraps every msb process: `bubblewrap (…) can't run msb in its
   confinement here (a user namespace, no network): …`.
6. The clone's tools named, each a file: `the backend's --config names no python, pins, msblook, git, tar, mount and
   guestClosure: clone mode, this slice's only mode`.

It then lists `separate-kernel`, `own-netns`, `own-pidns`, `no-tiocsti`, `local-listen`, `same-path-clone` and
`closure-store`, and `private-proxy` too when the network's programs are there: `python` and `proxy` files, `socat` a
real file (no link) under a path of `netClosure`, and `setpriv` a file (`net_gaps_on`, which `prepare` shares: a policy
that proves `private-proxy` without them is refused). It never lists `in-place` (dispatch clones only),
`protected-as-mounts` (the pins are the guest's mounts, not the host's), `root-files`, `resource-limits` or `nest`. `separate-kernel`
rests here on KVM being usable and the pinned msb running in its confinement; **every run proves it again**: before
anything of the run's enters the VM, `run` reads the guest's kernel release and boot id, and refuses unless the boot
id differs from the host's (`the run's VM shares the host's kernel: nothing runs`) and the release is `guestKernel`
(`the VM's kernel is X, not the pinned 6.12.118: nothing runs`). The collect records both (`msb/look/collect.json`:
`kernel`, `bootIdDiffers`).

## Prepare

`prepare` refuses every gap in one line ([Refusals](#refusals)), then, without `--print`: checks that the guest's
image is a file, that launch.json's uid is its own, that `RUNDIR/clone` is a real folder that fits the VM's disk, and
that no VM was made for the run already (`this run's VM was made already: run cleanup, then prepare again`). It runs
`pins.py clone` (the clone's pins, bwrap's own resolution against the host clone, nothing placed), maps each onto the
workspace's path in the guest, and writes, never through a link:

- `RUNDIR/msb/` (0700): `name` (the VM's, [Cleanup](#cleanup)), `create.argv` (msb's `create`, NUL-separated) and
  `plan.json` (the guest's paths, the pins, the variables' names, the command, the limits: `msblook.py` reads
  `limits.bundle_max` from it; with the network or a relay binding, the vsock routes, the host helpers' argv, the
  guest relays' arguments, and whether the guest shares the whole store);
- with any route, `RUNDIR/msb/vsock` (0700), made afresh and empty, whatever was there removed and a link never
  followed: the host helpers' folder ([The network and the relays](#the-network-and-the-relays));
- `RUNDIR/before.json`, by `pins.py before`, as the container backend writes it;
- start notes in `launch.json`'s `notes`: the look's, and for a children table with a `sibling` row, `the msb backend
  starts no siblings yet: a sibling's command fails in this run (exit 126)` ([Siblings](#siblings)).

Nothing is written into the clone; the placeholders are made in the guest. `--print` writes nothing and reads no
host fact but the config's closure files ([transcript](msb/prepare.md)).

## Run

`run` installs its signal handlers first, takes `msb/run.lock` (flock) for its whole life, refuses unless `prepare`
left its files and no VM was made yet, starts the run's holder (its PID namespace, recorded in `msb/holder`:
[Confinement](#confinement)), then **the host helpers**, before any VM exists: the helpers' holder first, recorded in
`msb/helpers-holder` ([The helpers' holder](#the-helpers-holder)), then in it pot's proxy, its broker and the nix
relay, each the run's needs, in `RUNDIR/msb/vsock`, each socket waited for up to 5 s
([The network and the relays](#the-network-and-the-relays)). A record already there (an earlier start's holder, not
confirmed gone) is a refusal: `RUNDIR/msb/helpers-holder names the helpers' holder of an earlier start, which may
still run: run cleanup, then prepare again`. A helper that does not start is a refusal and no VM is
made: `the network proxy did not start: LAST LINE OF proxy.log`, `the run's bindings (relay.sock, nix.sock) did not
start: LAST LINE OF bindings.log`, `can't start the network proxy (PROGRAM): …`, or a socket's path in the way
(`…/msb/vsock/proxy.sock: a folder is in the way`). Then, each msb command confined in the holder with umask 077:

1. `msb load` the guest's image into the run's own `MSB_HOME` (`RUNDIR/msb/home`, 0700); `msb create` the VM from
   `create.argv`: its name and `pot-run=RID` label, the limits, `--no-net`, a `--vsock /pot-msb/vsock/NAME.sock:PORT`
   per route, and the guest's `/nix/store` a read-only share of exactly the run's store paths (its closure, the
   base's and the guest tools', with `netClosure` and `shimClosure` as the routes need them), or with a `nix` binding
   the host's whole store.
2. As guest root, the setup: it prints the guest's kernel and boot id, which the host checks ([Probe](#probe)); turns
   user namespaces off in the guest (`max_user_namespaces` 0, so no `unshare` route past the pins); adds the caller's
   user and group to the guest's `/etc/passwd` and `/etc/group`; makes the home (0700), the workspace's path and
   `/run/pot`, both the caller's, and a tmpfs for the run's variables; makes msb's own guest folders read-only.
3. As guest root, `/run/pot/policy.json`, `explain.txt` and `why.json` (the run folder's; `why.json` is `{}` and
   `explain.txt` empty when it has none), each 0444 and bound read-only onto itself, so the guest's pot knows it is in
   a run (policy.json on a read-only mount) and `pot explain`, `pot explain --json` and `pot why` answer from them;
   the launcher (`/run/pot/launcher`, the run's own pot) and `~/.pot-hidden`, each read-only.
4. The seed ([The clone round trip](#the-clone-round-trip)); the clone's `HEAD` in the guest must be launch.json's
   `clone.base`, else `the clone in the VM is at X, not the clone's base Y: nothing runs`.
5. As guest root, the pins: placeholders created; writable folders bound onto themselves; protected paths bound
   read-only onto themselves; each fixed `file` item in the home bound read-only from the store. The run's user,
   holding no capability and no user namespace, can't undo a bind. This carries out the policy's `protect` items
   (policy-1 rule 3) without claiming `protected-as-mounts`, which is about the host's mounts.
6. With any route, as guest root, the guest's relays (`RELAYS`): `/run/pot` made root's (0755), so only root makes
   names in it; with `status.relay` or `git.fetch` the shims in
   `/run/pot/bin` (refused if it is there), then one detached socat per route, each waited for up to 3 s, else
   `the guest's relays did not start` (a refusal before the command; `starting the guest's relays in the VM failed:
   …` when the exec itself failed).
7. As the user, the run's variables (pot's values, `env.set`, the host's values of non-secret `env` items, `TERM`
   and `COLORTERM`) as NUL-separated records into that tmpfs, never in an argument. In bwrap's `run_env` order:
   `/run/pot/bin` first on `PATH` with the shims, host nix's folder after pot's with `nix`; after `env.set`,
   `GIT_SSH_COMMAND` (`/run/pot/bin/pot-ssh`) and `GIT_SSH_VARIANT=ssh` with git.fetch, `NIX_REMOTE`
   (`unix:///run/pot/nix.sock`) and `NIX_CONFIG` with nix; last, with the network, `HTTPS_PROXY`, `HTTP_PROXY`,
   `ALL_PROXY` and their lowercase forms `http://127.0.0.1:3128`, and `NO_PROXY`/`no_proxy`
   `localhost,127.0.0.1,::1`.
8. The command: `msb exec -u UID:GID`, with `-t` when stdin is a terminal, else `--stream` (every `msb exec` of
   this backend without a terminal is `--stream`: msb 0.8.5's `--no-tty` holds the output back until the command
   ends). The entry script reads and empties the records, then runs `env -i -C CWD -- RECORDS… COMMAND`, which
   execs the command with exactly the records as its environment: nothing msb or bash set reaches it, and every name
   is the record's, bash's own among them (`BASHOPTS`, `SHELLOPTS`, `PWD`, `SHLVL`, `_`), never bash's. The values
   are `env`'s arguments in the guest only, readable there by what can already read the command's
   `/proc/PID/environ` (the run's user, guest root); msb's command line on the host holds none. Stdin, stdout and
   stderr are the caller's. When the command ends, every other process of the user's in the guest goes too.
9. Every process of the user's in the guest gets SIGTERM, then SIGKILL after 2 s (10 s after a signal or past
   `maxDuration`): nothing of the run's goes on before the collect. Then the host helpers stop: their holder is
   ended, and with it every helper and whatever they started (a broker's ssh or workmux, a nix daemon still serving a
   connection); with status.relay, the caller's pane is cleared after that (host workmux's `set-window-status
   clear`, in a process group of its own, killed with its group after 2 s and then never waited for: a thread of
   `run`'s reaps it once it exits, so a workmux that stalls, even in uninterruptible I/O that outlives SIGKILL, never
   keeps `run` holding the lock, nor `after` at 75: msb network review 4, finding 6); once the holder's end is confirmed, the record, their sockets and the nix
   relay's script go, never through a link. Not confirmed: `pot: the run's helpers may still run (WHY): …`, and all
   of it is kept for `after` and `cleanup`. The collect needs no route, and nothing of it, nor of `after` or
   `cleanup`, waits on workmux. They stop on every early return too.
10. The collect ([below](#the-clone-round-trip)); `msb stop`; `msb rm -f` once every item came back, else the VM is
    kept stopped with its disk ([Cleanup](#cleanup)); `RUNDIR/status`; the holder ends (unless a machine of the VM
    still runs in it: [Confinement](#confinement)); exit with the command's status. `status` is written even when an
    item did not come back: `after` recovers by the collect, not by the status. A VM msb could not stop is left
    running in its holder, never waited for and killed (its guest may not have written everything to its disk yet),
    for `after`.

A failure before the command is a refusal (exit 1), the VM stopped and removed and the helpers stopped: nothing of
the run's ran in it. The status is the command's exit code, or 128 and the signal's number when a signal ended it (the command runs as bash's
child in the guest, since msb itself reports 255 for any signal).

**Signals.** SIGINT is the command's: `run` ignores it, and with `-t` it reaches the command through msb's terminal.
SIGTERM or SIGHUP, and `maxDuration` passing, stop the command (step 9 with 10 s), then the collect runs and the VM
stops as above: `run` says `pot (<context>): the run was stopped by a signal: its commits were collected` (or `by
its time limit`) and exits 143. The handlers are in place before `run` checks anything; a stop before the command
starts ends the run with 143 and no command.

## The clone round trip

**In.** pot's core makes the host clone, `RUNDIR/clone`, before `prepare` (a full clone, submodules absorbed). `run`
sends it into the VM as a tar over `msb exec`'s stdin (host tar on pot's own tree, never following a link, one
filesystem, no owners, xattrs or ACLs), unpacked as the caller's uid at the **workspace's own path**, on the VM's
disk. **The seed's git configs hold no URL** unless the run has a `git.fetch` binding: the top's `.git/config` and each
scion's `.git/modules/NAME/config` are left out of that tar and follow it in a second archive in the same stream
(`tar --ignore-zeros` in the guest unpacks both), as copies with every `remote.*.url` and `pushurl`,
`submodule.*.url` and `url.*.insteadOf` removed (host git, `git config --file` on pot's copies, no value an
argument). With `git.fetch` the copies keep `remote.*.url` and `submodule.*.url` as pot's clone holds them (with no
credential, query or fragment: the origin's since 0.12.0, and the `submodule.*.url` that `git submodule init` copies
from `.gitmodules` since this release), so git in the guest fetches through the broker; `pushurl` and
`url.*.insteadOf` still go, and so does a kept URL that still carries a credential, a query or a fragment (an older
clone's; its submodule stays active). These guarantees are the generated configs': the tracked `.gitmodules` is the
run's content and enters the guest as it is, a credential in it included. The first archive leaves out every expected
config whatever was read; a config that is not there is not carried, and one that can't be read (unreadable, not a
regular file) stops the seed: `the seed's git config can't be read: …`, a refusal before the command. A remote's or a mirror's URL can carry a
credential or a signed query; without git.fetch nothing in the guest fetches or pushes, and the collect reads only
refs and objects either way. A submodule whose URL went stays active (`submodule.NAME.active = true`), as its URL made it, so git
in the guest sees the scions as before. The host clone keeps its config. So `same-path-clone` holds as under bubblewrap: the run's paths are the repository's, and the absorbed
submodules' `gitdir:` links resolve. No host folder is shared for it, and no virtiofs is in the workspace's I/O.

**Out.** After step 9, each item is one `msb exec` as the user, its stdout copied into `RUNDIR/msb/look/` under a cap
and a 600 s deadline (over either, the exec is killed and nothing kept), with no system or global git config and no
hooks or fsmonitor:

| File | In the guest | Cap |
|---|---|---|
| `status.txt` | `git status --porcelain --ignore-submodules=dirty` in the clone | 4 MiB |
| `gits.z` | the clone's `.git` entries, relative to it, NUL-separated | 1 MiB |
| `top.bundle` | `git bundle create - HEAD --branches --not BASE`, only when there are commits past the base | `bundleMax`, shared |
| `KEY.bundle` | the same in each scion's git directory, `--not` the commit the clone records (KEY: `scion-` and its path with `%` as `%25` and `/` as `%2F`, so `a/b` is `scion-a%2Fb`, `a-b` `scion-a-b`, and a scion at `top` is never the top-level `top`) | `bundleMax`, shared |

Each item is written to `NAME.part` and, once whole, renamed into place durably (the part's data synced, then the
rename and its folder). A file at an item's final path is therefore always a success, whatever `collect.json` says or
lacks: a collector that died after the rename and before the manifest loses nothing. pot-msb writes `collect.json` (`{ kernel,
bootIdDiffers, items: { FILE: "ok" | "none" | "over cap (N bytes)" | "failed: …" | "gone: …" | "unreachable: …" },
vm }`, `vm` `collected`, `gone: …` (msb has no such VM), `unreachable: …` (msb has it but could not start it again)
or `not started`; an item nothing came back for is the `vm` word, so the look says why for each bundle), replaced
whole (`collect.json.part`, renamed), and `collected` when every item is `ok` or `none`. **A later collect keeps what
an earlier one took:** an `ok` item whose file is there, or a `none`, is never taken again, removed or given another
entry (a bundle may be the only copy of its commits), and a file at its final path counts as `ok` even when the
manifest has no entry for it, a stale one, or none at all (and when the VM is found gone); only the rest is
collected again.

**Staged.** At `after`, core's `msblook.py` runs bwrap's own `clone_after` with three of its parts replaced, so the
event and the staging are bubblewrap's: each bundle, a regular file opened never through a link, may name only
`HEAD` and branches that `git check-ref-format` accepts; its prerequisites must be present (`git bundle verify`); the
header read by pot (at most 1 MiB), at most 1,000 refs and `bundleMax` bytes across the run's bundles (from
`msb/plan.json`'s `limits.bundle_max`), one 600-second deadline, then one fetch of all accepted refs into the same
`RUNDIR/staging/NAME.git` with stage's options (fsck before any ref is installed). NAME is `top`, or the scion's KEY
(`staging/scion-a%2Fb.git`). Git reads the bundle from the file pot opened, never by its path in the run folder: as
`/dev/fd/N` on Linux, and on macOS, where `/dev/fd/N` shares pot's one file offset and git opens a bundle more than
once, from pot's private copy of it (`staging/NAME.git/pot-run.bundle`, removed once its fetch ends). The status comes from `status.txt`, the new git metadata from `gits.z`. A bundle that failed, was over
its cap or did not stage is `fetch_failed`, never "no commits". `pot review`, `--fetch`, the exit line and pruning
are unchanged.

**Uncommitted work is discarded with the VM.** Only commits come back: the VM's working tree never reaches the host,
and the host clone stays the seed. `uncommitted` is still counted, from the guest's status, and said so: the exit
line and `pot runs ID` read `N uncommitted (discarded with the VM)`, not bubblewrap's `they stay in the clone`
([pot.md](pot.md#which-backend)). Commit what should outlive the run.

A branch reset behind the base is not in a bundle made `--not BASE`, so it is not reported (bubblewrap reports it
with no commits).

## The network and the relays

Every route is a vsock port msb's VMM gives the guest (`--vsock`, guest to host only): for each connection the
guest makes to CID 2 at that port, the VMM connects to a socket in the run's folder, where a host helper listens.
Only the routes the policy carries out are given; any other port is reset.

| Port | Host socket in `RUNDIR/msb/vsock/` | Host helper | Guest end |
|---|---|---|---|
| 3128 | `proxy.sock` | pot's proxy (`proxy.py`), with the network | TCP `127.0.0.1:3128` |
| 3129 | `relay.sock` | pot's broker (`broker.py`), with `status.relay` | `/run/pot/relay.sock` |
| 3130 | `git.sock` | the broker, with `git.fetch` | `/run/pot/git.sock` |
| 3131 | `nix.sock` | socat to `nix daemon --stdio`, with `nix` | `/run/pot/nix.sock` |

**The socket folder.** `RUNDIR/msb/vsock` (0700, made empty by `prepare`) is bound read-only at the fixed inner path
`/pot-msb/vsock` into the bubblewrap of msb's `create` and `start` (connecting is not a write), so each socket's path
is short whatever the run folder's length; `after`'s `msb start` binds it again, made again (empty) when it went.
The helpers run there, the container backend's own (`pot_backend::helpers`): the proxy with `--denials
RUNDIR/denials`, its log `RUNDIR/proxy.log`; the broker (`--status relay.sock --workmux W --pane PANE`, `--git
git.sock --ssh SSH --binding --remote … [--key-file F]`, one `--binding` group per git.fetch binding), its log and the
nix relay's `RUNDIR/bindings.log`; the nix relay as `setpriv
--pdeathsig TERM -- socat … UNIX-LISTEN:nix.sock,…,max-children=8 EXEC:./nix-relay`, its script written there
(0500): `exec NIX daemon --stdio --force-untrusted …`. Each is started in the helpers' holder, as `BWRAP --userns U
--pidns P --dev-bind / / --proc /proc --chdir RUNDIR/msb/vsock --new-session -- ARGV` (U and P the holder's
namespaces, open in `run`): a session of its own, no terminal's signals, bubblewrap's host process its parent. A `run`
killed with SIGKILL takes the holder, and so every helper, with it ([The helpers' holder](#the-helpers-holder)). The
broker's workers (host ssh for a fetch, its `ssh -G`, host workmux for a status update) each lead a session of their
own (`start_new_session`), keep the broker's working folder, and die with the broker (`PR_SET_PDEATHSIG`); the broker
kills each one's whole group before it reaps it, at its request's end and when stopped (SIGTERM) or orphaned. Host
ssh runs as on every backend: what `ssh -F ~/.ssh/config -G` resolves is what a binding must allow, and ssh runs with
a config of the fetch's own, written in this folder and removed with the fetch (the binding's key its one identity,
no connection sharing; [git.fetch](pot.md#capabilities)). The explicit `-F` matters here too: in the holder a
root-owned file shows as `nobody`, and ssh refuses its default `~/.ssh/config` (a home-manager link into the store)
for that, but not a file it is given.

### The helpers' holder

The host helpers run in a holder of their own (msb network review 2), beside the VM's ([Confinement](#confinement)):
`BWRAP --unshare-user --unshare-pid --dev-bind / / --proc /proc --die-with-parent -- SLEEP SECS`, PID 1 of a PID
namespace in a user namespace of its own, with the host's network, IPC, UTS, cgroup and filesystem (a `/proc` of its
namespace over the host's). `SLEEP` is coreutils' beside the config's `env`, `SECS` the VM holder's. The caller is
uid and gid 1000 there as on the host, so the helpers reach the host's network, DNS, tmux, the nix daemon and the
agent's sockets as before; any other id shows as `nobody` (65534), root's files included, so ssh refuses a
`~/.ssh/config` that is a root-owned store file unless it is named with `-F`.

Why: a helper's work can leave its process, its session and its parent (a broker's ssh in a session of its own, a
nix daemon, an orphan reparented away), and finding all of that again from the host means walking `/proc`, which
races with what it looks for (a helper spawned before it was recorded, a session id taken again, an orphan, a
`/proc` entry of another user's that can't be read). A PID namespace needs no walk: when its PID 1 dies, Linux kills
every process in it, wherever it went, whatever session it made, orphans included (they are reparented to PID 1),
and reports PID 1's exit only once all of them are gone (`exit_notify` → `zap_pid_ns_processes`, which waits until
every other process of the namespace is released, zombies of a host parent included, before PID 1 is marked exited;
probed on 6.6).

`msb/helpers-holder` (0600) records it, in `msb/holder`'s line ([Confinement](#confinement): PID 1's host pid, the
sleep's, the user namespace twice, the PID namespace's inode, the boot id and PID 1's start time). `run` writes it
whole before any helper starts, and a helper can only join a holder that is recorded, so a `run` killed at any
moment leaves no helper, or a recorded holder that holds every one. Whole: written to `msb/helpers-holder.new`,
synced, then renamed over `msb/helpers-holder` (`msb/holder` likewise), so a `run` killed while writing it leaves no
record or a whole one, and at most a `.new`, which `cleanup` removes: no holder was joined through it. An empty
record, which an earlier pot killed between creating its record and writing it could leave, is no holder: nothing
joined it, so `after` and `cleanup` remove it and go on (before, each retry exited 75 or 1). Its holder may still run
then (only its sleep, until `--die-with-parent` or `SECS` ends it): it holds no helper. `--die-with-parent` ends that holder with `run` at once: the helpers serve nothing once `run` is
gone, and `after`'s recovery starts none.

Ending it (`run`'s teardown, `after`, `cleanup`): SIGKILL to PID 1 through a pidfd, then its exit awaited on the pidfd,
up to 10 s; that exit confirms every helper gone, and the record is removed. PID 1 is checked, the pidfd held, against
the record ([Confinement](#confinement)): a record of another boot, a pid that exited, runs in another namespace (a
process of the caller's that took it again), is another user's (its namespace can't be read, and `/proc/PID` belongs
to another uid: the caller's holder never does), or started at another time than the recorded one, is **confirmed
gone** without a signal, and the record is removed. A pid whose `/proc` entry is not there has exited only once its
pidfd says so (it is readable): a `/proc` that hides a live process (`hidepid=2`, a policy) says nothing of whose it
is (msb network review 4, finding 5). Else (still running 10 s after
SIGKILL, a namespace of the caller's process that can't be read, a live process `/proc` hides, a record that can't
be read or is not a holder's)
the record stays, `after` stays pending (`the run's helpers may still run (WHY): recovery waits until they are
confirmed gone`) and `cleanup` exits 1 (`kept RUNDIR/msb/vsock: the run's helpers may still run (WHY)`); WHY says what
to do (`run cleanup again once it has exited`, or for a record that is no holder's, `if no helper of the run's runs,
remove it`).

Limits: Linux only (macOS has no PID namespace: [The helpers' supervisor (macOS)](#the-helpers-supervisor-macos)). A `run` SIGKILLed between
bubblewrap's start and its `--die-with-parent` taking effect (before the record is written) can leave a holder with
only its sleep in it, unrecorded, until `SECS` end; it holds no helper. A process in the namespace that can't be
killed (stuck in the kernel) or a zombie whose host parent never reaps it keeps PID 1 from exiting: the teardown
then says so and keeps the record. The helpers are pot's own code and get no confinement from the holder: it is for
their lifetime only.

### The helpers' supervisor (macOS)

macOS has no PID namespace, so on macOS the helpers run in a session of their own instead, led by a supervisor,
`pot-msb supervise RUNDIR/msb` (a hidden verb). `run` starts it with `RUNDIR/msb/run.lock`'s open file as its stdin, so
the lock stays held while the supervisor lives and `after` and `cleanup` wait (75) until it has exited, and one end of
a socket pair as its stdout, the channel both ways. The supervisor checks that its stdin is that `run.lock`, calls
`setsid`, reads the helpers to start (one JSON line: each one's argv, folder, the names of the caller's variables it
keeps, its stdout and stderr files, the sockets it makes), writes `msb/helpers-session` and starts each helper as its
child, each in a process group of its own in the session (the broker with `--worker-groups`, so its ssh and workmux
stay in the session too: [the broker](pot.md#capabilities)). Once every socket is there (5 s at most) it answers
`ready SID`; a helper that exits first is a refusal with its log's last line. `run` then registers each msb client it
starts (`client PID`), right after its spawn: the supervisor takes a client of the caller's that runs the config's
`sandboxExec`, the one every client is started with (it execs the pinned msb once the profile is applied, keeping its
pid and start time), or the pinned msb, and keeps its pid and start time; it never waits for the exec. A client it
refuses is said on `run`'s stderr (`pot-msb supervise: client PID not registered: WHY`); `run` goes on. The
channel's end (`run` closed it, or `run` is gone, even killed) or SIGTERM ends it: each registered client still of
its registered start time, running the pinned msb or sandbox-exec still, gets SIGTERM, then SIGKILL after 2 s; then the session is torn down, and the supervisor answers
`gone` and removes the record, or `kept WHY` and keeps it.

`msb/helpers-session` (0600, written whole and renamed into place, as `msb/holder` is) starts with the line
`session SID START BOOT`: the supervisor's pid, which is the session's id, its start time in microseconds
(`proc_pidinfo`), and `kern.bootsessionuuid`. It is written before any helper starts, then again as each helper
starts, with one more line `helper PID START` for it: its pid and start time. A record of the first macOS slice (the
first line alone) reads as one with no helper. A record already there refuses a new start, as `msb/helpers-holder`
does on Linux.

**Sessions and groups are listed with every user's processes** (`proc_listpids`, each one's session from `getsid`,
which answers for any user's). libproc reads no other user's process, so one that can't be read is taken for
another user's. Another user's process in the session (a setuid descendant) is never signalled, nor a group that holds
one, and the session is not confirmed gone while it is there. Each group is read again immediately before its
`killpg`, and skipped when it is empty or no longer holds only the session's processes of the caller's (its id
taken again).

**Teardown by the supervisor:** list the session, SIGKILL each process group of the session but the supervisor's own,
and, one by one, each while it is still the process listed (its start time), the other members of its own group and
of a group that holds another user's process; look again every 50 ms until none of the caller's but the supervisor is
left, 10 s at most. A descendant that made a group of its own, became an orphan (reparented to launchd, still in the
session) or forks while the teardown runs is caught by a later round. Another user's process left in the session:
`kept the helpers' session SID holds pid N, another user's process or one this user can't read: it was not signalled;
run cleanup once it has exited`, and the record stays.

**Teardown from the record** (`after` and `cleanup`, once a supervisor was killed with SIGKILL and its helpers
outlived it): a record of another boot names a session already gone, and is removed, as is the record of a session
with nothing in it. Else the session is torn down as above (every group, every 50 ms, 10 s at most) only while it can
be told to be the run's:

- the process at pid SID, whoever's, if there, is the caller's and has the recorded start time (a root `login` or
  `sshd` leading a terminal's session with that id is never taken for the run's);
- every process in the session is the caller's and started at or after that time;
- at the first look, a helper the record names is in the session, with its recorded start time (a session's id is
  not taken again while that process lives in it; later looks, once the first round's signals have taken the helpers,
  need no helper).

Else nothing is signalled, the record stays and the message says so: `the helpers' session SID can't be told to be the
run's (WHY): nothing was signalled; if no helper of the run's runs, remove RUNDIR/msb/helpers-session` (`after` 75,
`cleanup` 1). WHY is, for example, `no helper its record names is in it`: the helpers have exited, leaving descendants
behind, and those are not torn down from the record.

**Every signal is checked**: no process or group id of 0, 1 (launchd) or below, nor the caller's own pid, group or
session, is ever signalled, whatever a record or a listing says. Processes are read through libproc
(`proc_listpids`, `proc_pidinfo`, `proc_pidpath`); a process's arguments come from `ps -o args=`, never its
environment (where `/bin/ps` can't run, finding the machine is an error, never "none running").

**The VM's machine** (`msb machine --name NAME …`) daemonizes into a session of its own under launchd, outside any
group pot-msb makes. It is found by its command line every time, never by a record: a process of the caller's whose
executable is the pinned msb (real paths compared) and whose arguments are `machine --name NAME …`. It is signalled
only while it is still that process: its start time read before and after its executable and arguments, all
matching, immediately before the signal.

A process of the caller's that libproc can't read, before or after (one that exec'd a setuid program such as
`/bin/ps` since it was listed), is never taken for the machine or one of the VM's msb clients, and is never
signalled: msb is not setuid, so a machine or a client is always readable. A wait for the machine or the clients to
end does not count such a process gone; it looks again until it is gone or the wait times out, which keeps the VM.
An error in finding them names the step (`finding the VM's machine: …`, `finding the VM's msb clients: …`).

Limits: a helper's descendant that calls `setsid` itself leaves the session and is not torn down (pot's helpers,
ssh, git, socat and workmux's client do not; a tmux server that workmux starts because none runs would). A descendant
that changes its user is never signalled, and keeps the record until it exits. Once its supervisor is killed, a
session whose recorded helpers have all exited, or one whose supervisor was killed between a helper's start and its
`helper` line, can't be told to be the run's, so what is left in it is not torn down (said, as above). macOS has no
pidfd: a process or group is read again immediately before its signal, but a pid or group id that changes hands
between that read and the signal (microseconds, after its process exited and the pid space wrapped) is not seen; and
between two rounds of a teardown from a record (50 ms) the session could empty and its id be taken again by a new
session whose leader exited within those 50 ms, every member of it started later. Where macOS differs from the rest
of this page: [macOS](#macos).

**The guest's relays** run as guest root, started by `RELAYS` after the pins: one `setsid -f socat` per route
(`TCP-LISTEN:3128,bind=127.0.0.1,fork` or `UNIX-LISTEN:/run/pot/NAME.sock,fork,mode=600` owned by the run's user,
each to `VSOCK-CONNECT:2:PORT`), with stdio on `/dev/null`, so it outlives its `msb exec`. The command's
`kill -TERM -1` and the entry's `kill -KILL -1` run as the user and can't end them; they last until the VM stops.
With `status.relay` or `git.fetch`, `/run/pot/bin` holds the shims, `workmux` and `pot-ssh` (`exec PYTHON -I -S SHIM
workmux|ssh "$@"`), 0555, root's, bound read-only onto itself. Any guest process, the run's user included, can open an AF_VSOCK socket to CID 2
itself and connect to any of the run's routes (only opening `/dev/vsock`, which socat tries for its own CID, is
refused to the user): the sockets' modes are a convenience, and every route is the run's own. A port that is no
route is reset; an offline run's VM has no vsock device at all (`No such device`).

**Limits.** The VMM takes at most 256 connections per route at once. Each connection can start host work outside
the VM's memory limit, so the helpers are capped: the nix relay starts at most 8 daemons at once (socat's
`max-children=8`), and the broker is given `--max-fetches 8` and `--max-status 4` (past them a request is answered
`ERR busy: 8 fetches at once` and closed before ssh or workmux starts). The proxy's own limits are bwrap's.

**nix.** With a `nix` binding the guest shares the host's whole store read-only (`--ro-bind /nix/store /pot-store`,
as bwrap binds `/nix/store`), so the daemon's new outputs appear in the guest at once; the guest's nix is an
untrusted client (`--force-untrusted`). core drops `closure-store` for a nix run, and a policy that proves both is
refused ([Refusals](#refusals)). That a nix run's guest sees the whole store and that the rest see only their
closure is this design's; `closure-store` under nix is not proved. The guest's builds are the host daemon's, which
`--force-untrusted` does not sandbox: pot's core refuses the nix binding, for every backend and before `prepare`,
where the host daemon builds without its sandbox (`sandbox` not `true`, or `sandbox-fallback = true`), binds host
paths into it (`sandbox-paths` beyond store paths, judged where nix's bind lands through any link, a
`pre-build-hook`, or `allowed-impure-host-deps`, which lets a build ask for host paths) or pot can't read those
settings. It reads them from nix's configuration files, not the running daemon: restart the daemon after changing
`nix.conf`. And the guest's builds run with that daemon's authority and environment: a fixed-output build can read the daemon's environment (a proxy's credentials, say) and its
`impure-env`, and its remote `builders`, `post-build-hook` and `diff-hook` act on them. So the relay starts only
where the root trusts the daemon with that, `trustDaemon = true` on the nix binding; without it core refuses the
binding too ([the nix capability](pot.md#capabilities)). Only set it for a daemon you trust with that. `prepare`
reads none of this again; a policy handed to it by hand is not gated.

**The seed's URLs** stay with `git.fetch` only ([The clone round trip](#the-clone-round-trip)).

## After

`after` takes `msb/run.lock`, waiting up to 15 s; when `run` still holds it, it says `pot (<context>): the msb
backend's run is still running (pid N)` and exits 75 with nothing on stdout, and pot asks again later.

A killed `run`'s host helpers are ended first, from their holder's record ([The helpers' holder](#the-helpers-holder)):
a nix relay, its daemons, a broker's ssh, wherever they went. Until they are confirmed gone, `after` exits 75 and
recovers nothing (a VM started again would reach a helper that survived): `the run's helpers may still run (WHY):
recovery waits until they are confirmed gone`.
Recovery starts none, so in a VM started again every route's connection is reset. It recovers the VM by the
collect's state, never by `status`: when the command started, the VM's disk is still there,
not every item came back (`msb/look/collected` is missing) and the last collect did not settle it. A collect settles
it when it reached the VM and every item is `ok`, `none` or over its cap (collecting again would find the same), or
when msb confirmed it has no such VM; no collect at all (pot killed), an item that `failed` (the VM or its holder
crashed during the run) or an `unreachable` VM is collected again. It joins the run's holder, or starts a new one when
it is gone (the VM went with it), then: `msb ls` for its name, `msb start` when it is stopped or crashed (in the run's
namespace, under the same confinement as its create, from its disk), step 9, the collect of what did not come back
(what did is kept: [The clone round trip](#the-clone-round-trip)), `msb stop`, and `msb rm -f` when the collect took
everything.

**Not final: exit 75**, with one line on stderr saying why and nothing on stdout, the disk, the plan and every item
already collected kept; pot leaves the run's `after` pending, shows the line, and asks again later (`pot review RID
--discard` stays the way out):

- `msb ls` fails or prints no list: `after` can't tell whether the VM is there, so it records nothing (`msb ls
  failed, so the VM may be there still (its disk is kept): …`); the VM, its holder and its disk stay;
- a helper of the run's is not confirmed gone (above);
- msb lists it but `msb start` fails: `the VM could not be started again (its disk is kept): msb start: …`, the items
  not yet collected recorded `unreachable: msb start: …`;
- the collect is still incomplete: an item failed again (`the collect is still incomplete (its disk is kept): FILE
  failed: …`);
- the run's holder could not be started, or the recorded one could not be joined though it may still run (`the
  run's holder (pid N) could not be joined, so it is kept: …`): nothing replaces it or its record. A holder caught
  exiting (its PID 1 killed, the kernel still ending its namespace, or PID 1's exit not yet reaped) can't be joined
  either, its sleep gone; it is gone, and replaced, only once PID 1's pidfd reports the exit, awaited up to 10 s.

**Final**, then the event: every item collected (or `none`), an item over its cap (collecting again would find the
same), or msb listing the VMs without it (`gone: msb has no such VM`, what was collected before kept). Its plan gone
is exit 1. Then it runs
`msblook.py` (stdin null, the look's environment) and prints the event: bwrap's keys, the clone's fields from the
look, `denials` and `loopback` counted from `RUNDIR/proxy.log` (`DENY HOST:PORT` and `LOOPBACK HOST:PORT ADDRESS`
lines, as the container's are; a regular file read never through a link, its first 8 MiB only; none, both `[]`;
bounded as the container's: [the proxy](container.md#the-network)), `sealed_left: []`. pot's existing recovery calls it: the next `pot runs` or `pot
review` for a clone run whose pot died.

## Cleanup

**Naming.** The VM is `pot-RID-XXXXXXXX` (8 random hex digits, chosen at `prepare`, in `msb/name`), labelled
`pot-run=RID`. Every run has its own `MSB_HOME` (`RUNDIR/msb/home`): no two runs share msb's database, image store or
sockets, and msb run from a shell of the caller's does not see them (`MSB_HOME=RUNDIR/msb/home msb ls` does).

`cleanup` is idempotent and never follows a link; it takes `msb/run.lock`, waiting up to 15 s: when `run` still
holds it, it touches nothing, says `pot (<context>): the msb backend's run is still running (pid N)` and exits 75.
Then:

0. The host helpers a killed run left are ended, from their holder's record, whatever the config
   ([The helpers' holder](#the-helpers-holder)). Only once the holder, and with it every process in its namespace, is
   confirmed gone do the record, their sockets and the nix relay's script go, never through a link. Else the folder
   and the record are kept: `kept RUNDIR/msb/vsock: the run's helpers may still run (WHY)`.
1. `msb stop` the VM (a name msb does not have, `sandbox not found`, is stopped). When the stop fails, the VM is
   left running: nothing below waits for it, kills it or removes it, and its holder stays.
2. `msb rm -f` it, with its disk, only once every item was collected (`msb/look/collected`), when the command
   never started, or with `--discard` (`pot review RID --discard`; still only after msb confirmed the stop), then `msb rm -f --label pot-run=RID` (any other VM of the run's in its msb home: lead decision
   2's reaping by label; none is done); then waits for its `msb machine` process (msb's own program, `machine … --name NAME`), SIGKILL
   after 30 s. Otherwise the stopped VM and its disk are kept: `kept RUNDIR/msb/home: the VM's disk holds commits pot
   could not collect (pot review RID --discard removes it)`.
3. The bundles, once `msblook.py` staged them all (`msb/look/staged`), or with `--discard` once the VM is gone for
   certain (removed or never there, its holder empty: step 4), never after a failed stop; until then they are the
   run's commits: `kept
   …/top.bundle: the run's commits, which after could not stage (pot review RID --discard removes them)`
   (`pot review --fetch` reads the staging only: it never stages a bundle).
4. The holder (any left: a killed `run`'s, or one whose VM could not be named because `msb/name` is missing or
   invalid) and its record `holder`, only once its PID namespace provably holds nothing but the holder's own three
   processes; a record of another boot, or whose PID 1 started at another time, is a holder already gone
   ([Confinement](#confinement)), and an empty record none. Anything else there, a machine whatever its name or an msb client, keeps both: `kept the run's holder
   (pid N): its VM still runs, which cleanup could not establish stopped (pid M in its namespace)`; so does a
   namespace that can't be fully inspected (`… what runs in it can't be told: …`: any error listing `/proc` or
   reading a status or namespace of a process of the caller's but its exit; a process of another uid, or with a
   single `NSpid`, is not in it), and a record that can't be read. Another user's process is told by its owner
   before anything in its `/proc` directory is read: the directory's owner (which `hidepid=1` still shows), and for
   one that is not the caller's uid a signal 0, which sends nothing (reached: the caller's). `EPERM` is another
   user's only once that is established, for under SELinux or AppArmor it can be a policy refusing a signal to one
   of the caller's own (msb network review 3): its status is read then, and names no uid of the caller's (another
   user's) or the caller's (the caller's, read on as such). A status that can't be read is another user's only where
   that is established (msb network review 4, finding 5): `/proc` itself refused it (`EPERM`, where it is mounted with
   `hidepid`; a policy refuses with `EACCES`), and the directory's owner is neither the caller's uid nor root's, so
   the process is dumpable and runs as that uid. A directory of root's is root's process or one of the caller's that
   is not dumpable; it is passed over only when its pidfd (`NSpid` in the caller's own `/proc/self/fdinfo`) puts it in
   the caller's PID namespace, outside every holder's. Anything else **can't be told**, which keeps the holder (`…
   what runs in it can't be told: pid N: signal 0 refused (EPERM) and …`): a policy's refusal, no `hidepid`, a
   root-owned process in a PID namespace below the caller's (a root container's, under `hidepid`). So on a host
   mounting `/proc` with `hidepid=1` or `hidepid=2`, other users' processes outside containers never keep the
   holder. The holder is ended with SIGKILL through a pidfd and its exit
   awaited on the pidfd; only then does its record go (`… still runs 10 s after SIGKILL` keeps both). This is done
   before step 3. Then
   `create.argv` and any `holder.new` or `helpers-holder.new`, and, once the VM is gone for certain, `plan.json`, `started`, `created`, `name` and `msb/home`, and
   `msb/vsock` too once its helpers are confirmed gone. A kept disk keeps `started`, so a second cleanup keeps it too, and
   `plan.json`, so `after` can still recover from it. `collect.json`, `status`, `proxy.log`, `bindings.log` and
   `denials` stay.

Each removal it kept is named in one refusal (exit 1). **Exit 0 is a guarantee pot relies on:** no helper of the
run's runs, no machine of the VM runs and none of its state is left (stopped and removed, or never there), no holder with a machine in it, no bundle
that did not stage, so pot may delete `msb/` and the run folder. Anything else (msb could not stop or remove the VM,
a disk with uncollected commits, unstaged bundles, a config that names no msb) is exit 1 with the VM, its holder and
record, the disk and the plan left as they are, and pot keeps the run. **Who reaps an orphaned VM:** `run`'s teardown on every path
out; pot's recovery (`after`, then `cleanup`); msb's own deadline, `maxDuration` and 30 minutes, which ends the VM but
keeps its disk; and `pot review RID --discard` (`cleanup --discard`) and pruning, which remove the run folder,
`msb/` with it, only once `cleanup` exited 0. There is no
daemon.

## Confinement

msb's host side, the `msb machine` process every `create` starts (the VMM, its virtiofs server, its DNS forwarder
and its port-80 HTTP filter), is code on the host that the guest talks to. Every msb process of a run runs in
bubblewrap, in **one PID namespace of the run's own**:

```
bwrap --userns HOLDER_USERNS --userns2 SLEEP_USERNS --pidns HOLDER_PIDNS --assert-userns-disabled
      --unshare-ipc --unshare-uts --unshare-net --unshare-cgroup-try
      --clearenv --setenv MSB_HOME /pot-msb/home --setenv HOME /pot-msb/home --setenv PATH /nonexistent
      --setenv SSL_CERT_FILE CACERT
      --ro-bind P P (each of msb's closure)  --ro-bind CACERT CACERT
      --dev /dev --dev-bind KVM /dev/kvm --proc /proc --tmpfs /tmp
      --bind RUNDIR/msb/home /pot-msb/home
      [load: --ro-bind IMAGE /pot-msb/image.tar]
      [create, start: --perms 0755 --dir /pot-store, --ro-bind P /pot-store/NAME for each of the run's store paths,
                      or with nix --ro-bind /nix/store /pot-store; with any route --ro-bind RUNDIR/msb/vsock /pot-msb/vsock]
      [exec: --new-session unless -t]  [--die-with-parent, but for create and start]
      -- MSB ARGS
```

**The run's PID namespace.** msb's clients find the machine by the pid it recorded and check it is alive with
`kill(pid, 0)`, so every msb of a run must see the pids the machine sees; and none of them, the machine least, may
see the host's processes (another process's `/proc/PID/environ` holds its secrets, `/proc/PID/root` its files).
`run` starts the run's **holder** first:

```
bwrap --unshare-user --unshare-pid --unshare-ipc --unshare-uts --unshare-net --unshare-cgroup-try
      --clearenv --setenv POT_MSB_VM NAME --ro-bind /nix/store /nix/store --proc /proc --tmpfs /tmp --new-session
      -- BWRAP --unshare-user --disable-userns --die-with-parent --clearenv --setenv POT_MSB_VM NAME
               --ro-bind P P (each of the base closure) -- SLEEP SECS
```

Its PID 1 is in the user namespace that owns the PID namespace (no `/dev`: with one, bubblewrap maps the caller to
root and makes a second user namespace); its `sleep` in an inner user namespace where no user namespace can be made.
Each msb joins all three (`--userns`, `--userns2`, `--pidns`, from `/proc/PID/ns/…` of PID 1 and the sleep, each
checked against the inode `msb/holder` records), and `--assert-userns-disabled` holds as `--disable-userns` did.

`msb/holder` (0600, written whole: [The helpers' holder](#the-helpers-holder)) is one line, `PID1 SLEEP USERNS
USERNS2 PIDNS BOOT START`: PID 1's host pid, the sleep's, the inode of each namespace, the boot id
(`/proc/sys/kernel/random/boot_id`) and PID 1's start time (field 22 of `/proc/PID1/stat`, clock ticks since boot,
read through a pidfd opened first and kept only while PID 1 still runs in its namespace after the read). Linux reuses
pids and namespace inodes: after a reboot, or once pids wrap, a new namespace of the caller's can have the recorded
PID 1's pid and inode (msb network review 3). So before a holder is joined or signalled, with a pidfd of its pid
open: a record of another boot is a holder that is gone, with no signal; in its namespace, a PID 1 that started at
another time is a process that took the pid again, and the holder is gone, with no signal. A matching start time
read after the pidfd was opened is the process the pidfd holds, so the signal reaches the holder or nothing.
**Records of pot v0.12.0** (five fields, no boot id or start time) are still read, but no time tells their holder:
the record's mtime against the boot's `btime` can't, for Linux moves `btime` when the wall clock is set, which could
make a live holder look gone (its record replaced while its VM runs) or a later process look old enough to signal
(msb network review 4, finding 1). A pid that exited, or runs in another PID namespace, is still a holder that is gone.
A live process in the recorded namespace is the holder only when shown to be, its pidfd held: its command line is a
holder's naming the run's VM (`msb/name`; `POT_MSB_VM NAME` in the bubblewrap arguments above, the inner bubblewrap
the same program), its user namespace is the recorded one, and the recorded sleep is in the recorded inner user
namespace and PID namespace. Anything less (no `msb/name`, another command line, a `/proc` that hides it) can't be
told: nothing joins, replaces or signals it, `after` stays pending (75) and `cleanup` exits 1, each saying `… whether
pid N is still that holder can't be told. Once you know it is not (ps -o args= -p N shows no POT_MSB_VM of the
run's), remove the record by hand`. **An older pot** (a downgrade)
reads a seven-field record as no holder's record: it signals nothing, keeps the record and says so (`… is not a
holder's record`), and `after` and `cleanup` wait for a newer pot, or for the record to be removed by hand once the
holder is known to be gone.
Seen from inside, `/proc` holds the holder (PID 1, the inner bubblewrap, the sleep), the machine and the run's msb
clients, nothing else ([backends/msb/tests/vm.rs](../../backends/msb/tests/vm.rs),
`the_runs_msb_processes_see_no_host_process`); the roots of PID 1 and the inner bubblewrap (the store, read-only)
can't be opened from it, and the sleep's holds only the base closure, store paths the guest itself is given. The
clients inherit the three namespaces' descriptors (bubblewrap leaves them open): entering the holder's user or PID
namespace takes a capability in the holder's user namespace, which no process below it has.

The holder's `sleep` lasts `maxDuration`, msb's 30-minute backstop and an hour more; the namespace, and every process
in it, ends with PID 1. `run` ends it once the VM is stopped, `after` and `cleanup` likewise, and never while a
machine of the VM runs in it (msb's stop failed, or `after` couldn't tell how the VM was): killing it then would
crash the VM. Nor is a machine waited for and killed after a stop msb said failed.
A killed `run` (SIGKILL) leaves the holder and the VM running, and `after` joins them. A holder that
died (killed, or its sleep ran out) takes the VM with it: once that is confirmed (PID 1 has exited, or its pid now
runs in another PID namespace or is another user's process, whose namespace can't be read: msb network review 2),
`after` starts a new holder in place of the recorded one and `msb start`s the VM from
its disk there. **What the guest had not yet written to the VM's disk is lost in such a crash** (a commit seconds
old may be among it: the guest's kernel writes back after a few seconds); everything on the disk comes back. In a
new namespace pids start again from 1, so a crashed VM's recorded pid can name a live process there, and msb then
takes the VM for running; `msb start` fails, the VM is `unreachable`, its disk kept.

What an msb process sees: msb's closure, the CA bundle it loads, KVM, the run's own `msb/home`, and for `create` and
`start` the store paths it shares into the guest and, with any route, the socket folder read-only. Not the caller's home, not the run folder beyond `msb/home`, not
the workspace or the host clone (the seed and the bundles travel over msb's stdio), no `/etc` (so neither
`/etc/microsandbox/managed.json`, an admin config msb reads when it exists, nor the host's resolver), no network, and
none of the host's processes. A later msb (`exec`, `stop`) reaches the machine `create` started over `MSB_HOME`'s
sockets at the same fixed path, and its pid in the run's namespace. `probe`'s `msb --version` boots no VM and joins
no holder: it runs with user and PID namespaces of its own (`--unshare-user --unshare-pid --disable-userns`).

What the guest sees of the host: the read-only store share and nothing else of the host's files; no network of its
own (msb's `--no-net`: direct TCP, UDP and IPv6 to public, private, host and loopback addresses are refused); and
the run's vsock routes, each to a host helper: pot's proxy (which refuses what the run was not granted, and the
host's loopback), the broker, the nix relay and the daemons it starts. **Two pieces of
msb's host-side code still answer the guest under `--no-net`:** its DNS forwarder (UDP and TCP port 53 at any
address, answered NXDOMAIN by msb) and its HTTP filter (TCP port 80 at any address, answered `403
network_policy_denied`). Both run in the `msb machine` process, in its bubblewrap, with no network of its own, and
probes of 0.8.5 saw nothing reach the host or upstream; but they are code on the host that a run can reach, so they
are part of this backend's attack surface, as the VMM and virtiofs are. So are, with the network or a binding, the
VMM's vsock and the host helpers behind it: pot's proxy and broker (python), socat and `nix daemon`, on the host
outside the VM's limits, reachable by any guest process, guest root included, up to 256 connections per route
(their caps: [Limits](#the-network-and-the-relays)). They run as the caller, outside msb's bubblewrap, as the
container backend's do; their holder keeps the host's network and filesystem and bounds their lifetime only. `private-proxy` holds: a run's routes are its VMM's alone. Another VM reaches none of them: an
offline VM has no vsock device, and a networked one's connections go to its own run's helpers
(`tests/vm.rs`, `a_vm_cannot_reach_another_runs_proxy`).

Two sandboxes at once can't reach each other (each VM has a private network of its own). msb follows the caller's
umask for its files (GHSA-p3pm), so pot-msb runs with umask 077.

## Refusals

`prepare` refuses, naming every gap in one line, `pot (<context>): the msb backend does not carry out yet: X; Y`, and
never runs without one ([transcripts](msb/refusals.md)).

**What the contract says a backend built apart must refuse** (policy-1 rules 1-4, read strictly by the shared
reader): a `version` other than 1, a `backend.name` other than `msb` (`policy.json is for the bubblewrap backend, not
msb`), an unknown guarantee, kind or field, a reserved or unknown capability, an effective `unsandboxed` item.

**What this slice does not carry out**, each in the gaps' words:

- in-place work: `in-place runs (it runs dispatch clones only: pot dispatch, or --clone)`; a clone not at its own
  path: `clone mode at the clone's own path (the policy does not prove same-path-clone)`; a clone not written:
  `a clone with access read (a clone is written)` (an in-place run gets the in-place gap alone);
- a guarantee its probe never lists, proved by the policy: `the protected-as-mounts guarantee`, and so for
  `in-place`, `root-files`, `resource-limits` and `nest`;
- network grants and relay bindings whose programs the config lacks: `the network (HOSTS: the config's proxy
  programs: G, …)`; `a status.relay binding (the config's broker programs: …)` (`git.fetch` likewise); `a nix
  binding (the config's relay programs: …)`. Each G is `no KEY`, `KEY F is not a file`, `socat F is not a real file
  (no link)`, or `F is not under a path of netClosure` (`shimClosure` for the shim and its python). `--print` checks
  only the config and its closure files ([transcripts](msb/refusals.md#the-network-and-the-relays));
- `git.fetch's broker needs ssh on the host's PATH`; `the nix capability's relay needs nix on the host's PATH`;
  `closure-store with the nix binding (it shares the whole store)` (only a hand-made policy: core drops it); `the
  private-proxy guarantee` where the probe would not list it;
- credentials: `a credential binding (credentials come later)`, `an mcp binding (credentials come later)`; a secret
  variable: `the secret variable AGTOK (credentials come later)`;
- `state mounts (~/.pi/agent)`, `read access to PATH` (and `write`, `socket`), `inspect's view`, `dir items`, and a
  `file` item other than a fixed one in the home: one in the home in another mode, `the reassert file
  ~/.st/conf.json (only a fixed file in the home)`, and one outside it, `a file at /etc/x (root-files)`;
- a command whose name holds `=`, no command, a run as root, a home or workspace path that is not plain, a working
  directory outside the workspace and the home, a clone that is not `RUNDIR/clone` (`a clone that is not the run
  folder's (X, not Y)`), more than one workspace's clone, and launch.json without the clone's base (`launch.json names
  no clone base (clone.base)`) or with an odd scion.

On macOS, also: a policy whose `system` is not aarch64-linux, a guest store that is missing or does not hold exactly
the run's closure, a package or a guest program outside it, the nix binding, a fixed file outside it and a short
folder too long for msb's sockets ([Refusals on macOS](#refusals-on-macos)). It stops the run, as bwrap does and not as a gap, on a pin `pins.py clone` refuses (a link,
a hard link), with its message. `prepare` can run again, until `run` has made the VM.

## macOS

On Apple-silicon macOS (aarch64-darwin; unreleased) the backend runs the same verbs, the same clone round trip, the
same guest scripts and, over vsock, the same proxy, `status.relay` and `git.fetch` as on Linux, with these
differences. The macOS slice's design and review are in pot's development records; the transcripts are
[msb/macos.md](msb/macos.md); `backends/msb/tests/vm/macos.rs` boots real VMs on a Mac (`POT_TEST_MSB`; GitHub's
macOS runners can't run nested VMs, so only on a Mac).

**Opting in.** As on Linux, mkRoot's `msb = { }` and a clone context; the root builds the darwin config
([Inputs](#inputs)): host programs (darwin) and guest programs (the root's nixpkgs' aarch64-linux builds, from the
binary cache) named apart, `sandboxExec`, `shortDir` and `msbSigningId`; and the root's manifest names the guest's
system, the expression each run's guest store is built from and the guest's packages
([Composition on macOS](#composition-on-macos)).

### Composition on macOS

Each run's packages are built for the system the guest runs, aarch64-linux; the host's darwin builds never reach the
VM. mkRoot on aarch64-darwin writes into the root's manifest `backends.msb.system = "aarch64-linux"`,
`backends.msb.guestStoreExpr` (a `.nix` file that evaluates no nixpkgs) and a `guest."aarch64-linux"` table: the
standard set's Linux builds, the closure every VM run holds (the standard set and the backend's guest programs) and
the root's guest tools ([pot: mkRoot's `msb`](pot.md#home-manager-options)). For a run under the msb backend, core resolves every
source for that system ([pot: Which backend](pot.md#which-backend)):

| Source | In a run on macOS |
|---|---|
| The standard set | `guest."aarch64-linux".standard` |
| The root's tools | `msb.guestTools = pkgs: [ … ]`, a function of the guest's package set, in place of `tools` (the Mac's); each realised when a run needs it (its `.drv`, which the root package's runtime closure keeps, root.json's and not `closure`, the root closure Seatbelt reads, adding the tools' build graph, `.drv` files and small sources, about 1.5 MB for hello, to the generation; built for its output; when that `.drv` is gone or its build fails, the output by its path from a binary cache; else a refusal naming it); one with no aarch64-linux build, unfree or broken is a refusal naming it (`the root's guest tool NAME is not available for aarch64-linux (meta.platforms): take it out of msb.guestTools, or run on the host`) |
| `--package NAME` | the root's nixpkgs' `legacyPackages.aarch64-linux.NAME` |
| A repo kit and its submodule kits | the flake directory's one bundle, `packages.aarch64-linux.pot-kits` (kitsFor's, as on Linux; the submodule kits are inside it); its packages and files' sources named by plain store-path strings have their closures added, as on Linux |
| The root's `repoKits` | gaps: their packages and files are the root's darwin builds, merged into the repo kit (below) |
| Root kits | unchanged: their packages and files are darwin builds, gaps (below) |

The policy names the system (`"system": "aarch64-linux"`, [policy-1](../../contracts/policy-1.md); a policy whose
packages are the root's own system names none). launch.json's `closure` is Linux builds alone: the guest's closure,
each bundle's closure and the bundles themselves, and the closures of the guest tools, `--package` and the store
paths a bundle's `kit.json` names; nothing of the root's darwin closure, root kits, the root's `repoKits`, other
files, folder links or argv. Core then builds the run's guest store from it,
`nix build --impure --out-link RUNDIR/msb-store --expr 'import EXPR { list = FILE; }'` with the root's
`guestStoreExpr`: a darwin derivation that clones each path of the closure into one folder (`cp -a --reflink=auto`:
APFS clones, about 5 MB of disk), named in launch.json's `guestStore` ([launch-1](../../contracts/launch-1.md)).
A package set seen for the first time costs about 9 to 12 s (Nix hashes every byte of the copy); a set built
before costs about 1 s (core caches it by the closure's digest, and Nix has it). The out-link is its GC root, gone
with the run folder. Determinate Nix's `always-allow-substitutes` makes Nix ask the caches for each new store's
narinfo first ([A Linux builder: Notes](../guides/linux-builder.md#notes)).

The backend checks it before any VM: `guestStore` is a store path (`/nix/store/`, 32 characters of Nix's base32,
`-NAME`), a folder (never a link) at its real path, whose entries are exactly the store paths of launch.json's
`closure` and of the config's `baseClosure`, `guestClosure`, `netClosure` and `shimClosure`, in both directions:
the net and shim closures are in every run's store, with or without a route or shim, since core builds the store
before the backend decides the routes. Every `package` item, fixed file's source and guest program the config names
must be in it. So the run's `/nix/store` is exactly its closure: **`closure-store`** is claimed on macOS.

What needs a Linux builder: anything uncached for aarch64-linux, above all every repository's kits bundle (kitsFor's
derivations are aarch64-linux's). Without one, the run is refused before any VM: `pot (CTX): the repo kit
(path:…#packages.aarch64-linux.pot-kits) needs builds for aarch64-linux, and this Nix has no Linux builder: set one
up (docs/guides/linux-builder.md), or run on the host` (likewise `--package NAME` and `the root's guest tool NAME`).
pot decides it from Nix's settings (`system`, `extra-platforms`, `builders` and an `@FILE` of it, Determinate Nix's
`external-builders`), never from Nix's error text; where they show a builder, or can't be read, Nix's own error
stands. `pot doctor` shows the same reading as its `builder` row. pot never configures a builder
([A Linux builder](../guides/linux-builder.md)).

### Probe on macOS

In order, each with its own message ([transcript](msb/macos.md#probe)): Apple silicon; `msb` and `sandboxExec`
named, absolute files (`… a sandbox-exec it finds on PATH`), the limits read; `msb --version` reports `msbVersion`,
with an empty environment but `HOME` and `MSB_HOME`; msb's code signature (`/usr/bin/codesign -dv --entitlements -`):
its identifier is `msbSigningId` (`msb's signing identifier is X, not the pinned Y`) and it carries
`com.apple.security.hypervisor` (a re-signed copy loses it); `sysctl kern.hv_support` is 1 (`this Mac has no
Hypervisor.framework support …`); `msb --version` again under the backend's Seatbelt profile; the clone's tools
(`python, pins, msblook, git, tar, mount, guestGit, guestTar and guestClosure`: the guest's found at
their own store paths); the short folder within macOS's socket limits, and when it is there, the caller's alone. It
lists `separate-kernel`, `own-netns`, `own-pidns`, `no-tiocsti`, `local-listen`, `same-path-clone` and
`closure-store` (the run's own guest store, checked at `prepare`: [Composition on macOS](#composition-on-macos)), and
`private-proxy` with the network's programs (python and the proxy on the host; socat a real file under
`netClosure`; no setpriv). `separate-kernel` rests on Hypervisor.framework: every run still compares
the guest's boot id with the host's, here `kern.bootsessionuuid`, which a Linux guest's can't match, so the check is
kept uniform but proves nothing on macOS; the guest's kernel release must still be `guestKernel`.

### Refusals on macOS

Beside [Linux's](#refusals), in the gaps' words ([transcripts](msb/macos.md#refusals)):

- `packages built for the host (policy.json names no system: the msb backend on macOS runs packages built for
  aarch64-linux only)`, and `packages built for S (…)` for another system.
- `no guest store (launch.json names no guestStore: on macOS pot builds each run's own)`, `a guest store that is not
  a store path (P)`, `the guest store P is a link` (or `is not a folder`, `is not its real path (R)`), and `the guest
  store P (it does not hold exactly the run's closure: N missing, as X; M more, as Y)`.
- `a package built for macOS (PATH, from SOURCE): not in the run's Linux store (the msb backend on macOS runs
  packages built for aarch64-linux only)`: a `package` item is carried out when it is in the run's store, on `PATH`
  and in `POT_TOOLS` as the policy names it. In practice this is a **root kit's** tool, a darwin build (root kits
  are not resolved for the guest's system in this release). SOURCE names the item's sources: `kit root:K`, `the
  root's tools`, `--package`. A darwin build can reach the run's closure, and so its store, too (a producer's
  `kit.json` naming it, a bundle's closure), where pot-msb's check would pass: so core, before it builds the run's
  store, reads the first bytes of each `package` item's `bin/` entries (a link followed only within `/nix/store`;
  nothing run) and refuses the run with this gap on a Mach-O file (thin or universal magic; a Java class file's
  `cafebabe` is told apart, as file(1) does). It looks at packages' `bin/` only: a darwin library or other file
  elsewhere is not refused, and fails in the guest (an exec format error). A package not in the host's store, or
  whose `bin/` can't be listed, is refused as well (`a package not in this host's store (PATH, from SOURCE)`, `a
  package whose bin/ could not be read (PATH, from SOURCE)`), never passed unread.
- `the guest's KEY (PATH: not in the run's guest store, the closures of launch.json and the config)`: a guest
  program the config names (`sh`, `shell`, `env`, `cacert`, `terminfo`, `tzdir`, `mount`, `guestGit`, `guestTar`,
  `socat`, `shim`, `guestPython`) outside the run's store: the guest could not run it.
- `a nix binding (the msb backend on macOS has no nix relay)`: a relay would need Linux builds. pot's core only
  notes it on macOS; this refusal is the barrier.
- `the fixed file ~/F (its source S is not in the run's Linux store: on macOS the guest shares the run's guest store
  only)`: a root kit's file is a darwin build, so a gap.
- `the msb backend's short folder (SHORTDIR/00000000) is too long for macOS's socket paths (N bytes; 51 at most): set
  programs.pot.stateDir shorter` (likewise a route's socket path over 103 bytes): a refusal of its own, not a gap.

The run's pot is not placed in the VM (pot's Linux build needs a Linux builder): `prepare` adds the start note `the
msb backend on macOS puts no pot in the VM: pot explain and pot why are not available inside the run`;
`/run/pot/policy.json`, `explain.txt` and `why.json` are still placed. So a repo kit's or submodule kit's **command**
(its wrapper in the bundle's `bin/`, which execs the run's launcher) does not run in the VM: it exits 126 with
`pot: NAME: this run's launcher (/run/pot/launcher) is missing, so its children table can't be reached: run NAME on
the host`, and a recipe that runs one fails the same way. The kit's tools run.

### Confinement on macOS: Seatbelt

Every msb process of a run runs as `/usr/bin/sandbox-exec -f RUNDIR/msb/msb.sb -D MSB_PKG=… -D MSB_HOME=… -D
IMAGE=… -D STORE=… -D VSOCK=… -D VSOCK_LINK=… -D LINK_HOME=… -D LINK_VSOCK=… -D MSB_ID=… -D TTY=… MSB ARGS`, with an environment of `HOME` and
`MSB_HOME` (the run's short link, below), `TMPDIR` (a folder in it) and `PATH=/nonexistent`, nothing of the
caller's, with umask 077. `prepare` writes the profile (0600; any verb writes it again when it is not the
backend's text), deny by default, the second probe's (`core/seatbelt.py`'s base less its shell execs, and msb's
needs): read and exec of msb's own package; read of the image and the guest store; read and write, and its control
sockets, under the run's `msb/home`; connect to the run's `msb/vsock` (matched on the resolved path; the metadata of
the short folder and this run's two links, never another run's); the names in each folder above `msb/home` and the
guest store (msb opens them: so a guest that escapes into msb's VMM can list the home folder and the runs folder, the
other runs' folders' names among them, never their contents); the caller's terminal by name for `exec -t` (else `/dev/null`);
`process-info` and nothing else toward msb's own signing identifier (`stop` and `rm` inspect the machine another
`sandbox-exec` started). Denied: IP networking (a VM made without `--no-net` still can't reach an address or resolve
a name: `tests/vm/macos.rs`), every other read of the caller's files, every Mach service but the few libc needs (no
LaunchServices, AppleEvents, keychain, DNS or pasteboard), exec of anything else, signals outside the sandbox (pot-msb
never runs `msb stop -f`, so no signal rule), other processes' arguments and environment (`kern.procargs2`; their `kinfo_proc` stays readable: [known
limits](#known-limits-on-macos)), and
`/etc/microsandbox` (msb's admin config). Each msb call has a deadline (an outbound socket denial makes `create`
hang). **Limit:** the `MSB_ID` scope lets a guest that escapes into msb's VMM inspect other runs' msb processes,
whose environment is only what pot-msb gives them.

msb's `machine` daemonizes into a session of its own under launchd, out of every group pot-msb makes. It is found
by its command line every time ([The helpers' supervisor (macOS)](#the-helpers-supervisor-macos)), never by a record:
after `create` (`msb create returned, but no machine of the VM runs` is a refusal), and when `run`, `after` or
`cleanup` waits for it to go after a stop msb confirmed: SIGKILL after 30 s, only while it is still that machine.
msb's own stale pid records never make pot-msb signal anything (msb 0.8.5 checks a recorded pid with `kill(pid, 0)`
in the host's pid space: after a reboot, a stale record can make msb take a crashed VM for running, and `after` then
finds it `unreachable`, its disk kept).

### Short paths

macOS refuses Unix socket paths of 104 bytes or more, and msb puts a fixed 52-byte path under `MSB_HOME`, so
`MSB_HOME` may be 51 bytes at most. The run's state stays in `RUNDIR/msb/`; the root's short folder, `shortDir`
(`STATEDIR/m`, its `~` the caller's HOME), holds two links per run, made with `symlink()`, which never replaces what
is there (a link of another run's is a refusal): `ID` → `RUNDIR/msb/home` (msb's `MSB_HOME`) and, with any route,
`IDv` → `RUNDIR/msb/vsock` (the routes are `--vsock SHORTDIR/IDv/NAME.sock:PORT`; the helpers bind relative to
`RUNDIR/msb/vsock`), ID the VM name's 8 random hex digits. msb resolves a route's link on each connection, so the
folder must be the caller's alone: on every verb it is made (0700) when missing and refused when it is a link, not
the caller's, or writable by group or others (`the msb backend's short folder F is writable by others: …`).
`cleanup` removes each link once what it names is gone (a link that names something else is never touched); a
second `prepare` removes the first one's.

### The helpers on macOS

`run` starts the helpers' supervisor ([The helpers' supervisor (macOS)](#the-helpers-supervisor-macos)) for every run,
before the VM, with no helper when the run has no route: it holds `run.lock` (so `after` and `cleanup` answer 75
until it has exited), starts pot's proxy (its log `RUNDIR/proxy.log`, made afresh) and broker (`--worker-groups`,
its log `RUNDIR/bindings.log`) in `RUNDIR/msb/vsock`, each with the caller's variables the container keeps, and waits
for their sockets; a helper that does not start is a refusal, and no VM is made (`proxy.py exited (…) before it was
ready: LAST LOG LINE`, or `… did not make its socket in 5 s`). Each msb client `run` starts (the boot's execs and
the command's) is registered with the supervisor as soon as it is started (as sandbox-exec, before it runs msb), so
the supervisor ends it once `run` is gone. A client of a `run` killed before its registration, or of a supervisor
killed with `run`, is left: `after` and `cleanup` find the VM's msb clients (the pinned msb with `exec … NAME`), once
msb confirmed the VM stopped, and end each with SIGTERM, then SIGKILL after 2 s, only while it is still that process;
until then a killed run's `exec -t` can hold the caller's terminal raw. The supervisor's session ends where the Linux
holder does (after the command and
the user's processes in the guest, before the collect); `after` and `cleanup` end a killed supervisor's session from
`msb/helpers-session`, and say so when it can't be told to be the run's (`after` 75, `cleanup` 1). No nix relay.

### Known limits on macOS

- **No guest launcher** (above): kit commands exit 126 in the VM; **no nix**.
- **Root kits and the root's `repoKits` are not composed for the guest:** their packages and files are darwin
  builds, refused (above).
- **Only `msb.guestTools` reach the guest** from the root: a root's `tools` list is the Mac's and is not used in a VM
  run.
- **A Linux builder for anything uncached,** every kits bundle among it ([A Linux builder](../guides/linux-builder.md)).
- **A new package set costs about 9 to 12 s** to build its store (about 1 s when seen before).
- **Darwin's case-hack names reach the guest:** Nix on macOS stores names that differ only by case with a
  `~nix~case~hack~N` suffix, and the guest store is a copy made on the Mac, so a few files keep that name in the
  guest (ncurses' terminfo has about 11, such as `a~nix~case~hack~1`). The guest's terminfo is the config's, so this
  touches little; known, not fixed.
- **`maxDuration` excludes sleep:** the deadline is a monotonic clock that stops while the Mac sleeps; msb's own
  backstop likewise.
- **`separate-kernel` rests on Hypervisor.framework** (above).
- **The `MSB_ID` scope** of the Seatbelt profile (above), and the names of the folders above `msb/home`.
- **Other processes' names are readable:** the profile allows the `kern.proc.pid.` and `kern.proc.pgrp.` sysctls
  libc reads, so a guest that escapes into msb's VMM can walk pids and process groups and read each process's
  `kinfo_proc` (its command name, uid and parent), any user's; never its arguments or environment (`kern.procargs2`
  is denied).
- A helper's descendant that calls `setsid` itself leaves the session and outlives the supervisor's teardown
  ([The helpers' supervisor (macOS)](#the-helpers-supervisor-macos)).

## Siblings

A children table with a `sibling` row is not refused: there is no children broker in the VM yet, so a sibling's
command run in it fails with exit 126, and `prepare` says so in a start note (`the msb backend starts no siblings yet:
a sibling's command fails in this run (exit 126)`). The guest's pot reaches its children table as in any run, so a
kit wrapper's command whose row is a sibling says `pot (<context>): NAME: this run's broker does not answer (No such
file or directory): run it on the host`, exit 126. A repository whose pre-commit hook is a pot-wrapped kit command
can't commit in the VM until siblings come.

## Known limits

- **^Z stays in the guest:** at a terminal it reaches the command through msb's terminal, which suspends it in the
  VM; pot and the caller's shell are not stopped.
- **Commits can be lost if the VM dies before the collect** (the host's OOM killer, msb's backstop deadline, a
  host crash, a killed holder): `after` starts it again from its disk and collects what is there, but what the guest
  had not yet written to the disk is gone, and a VM msb can't start again stays `unreachable: …`, its disk kept for
  `pot review RID --discard`.
- **Uncommitted work is discarded with the VM** ([above](#the-clone-round-trip)).
- **No Claude Code end to end yet:** credentials, MCP, secret variables and state mounts are still refused, so an
  agent kit can't run; siblings are not started either ([Siblings](#siblings)).
- **No `/run/pot/denials` in the guest:** a denial reaches the caller's pane (the proxy's tmux message), the exit
  line and the after event, but a hook in the run can't read it, as an agent kit's does under bubblewrap.
- **The helpers are outside the VM's limits:** each connection to a route can start host work; the caps above bound
  the nix daemons and the broker's fetches and status updates, not the proxy's tunnels (bwrap's).
- Seeding copies the whole clone into each VM, and each VM holds up to `memory`; nothing limits how many run at once.

## What's next

1. A `refs/pot/uncommitted` snapshot in the bundle, so uncommitted work comes back.
2. Siblings through a broker over vsock, and credentials (then agent kits end to end); `/run/pot/denials` in the
   guest.

## Sources

- [backends/msb/src/](../../backends/msb/src/): `main.rs` (the verbs, `print_plan`, `create_args`, the run's steps,
  `recover`, `cleanup`, the host helpers' start and stop), `probe.rs` (`probe`, `GUARANTEES`), `plan.rs` (the gaps, the environment, `scion_key`),
  `config.rs` (the keys, the limits and their defaults), `confine.rs` (the bubblewrap around msb, the holder's),
  `holder.rs` (the run's PID namespaces, the VM's and the helpers': starting, joining and ending them; the kernel's
  guarantee for a PID namespace's end, cited), `guest.rs` (the guest's scripts),
  `capped.rs` (the caps and deadlines of the way back), `lifecycle.rs` (the VM's name, `collect.json`, when `after`
  recovers, what cleanup may remove, the helpers' teardown messages, the after event)
- macOS: [backends/msb/src/darwin.rs](../../backends/msb/src/darwin.rs) (the Seatbelt profile, its parameters, the
  short paths and their checks), [jail.rs](../../backends/msb/src/jail.rs) (msb under Seatbelt, the clients'
  registration, the machine's wait), [supervise.rs](../../backends/msb/src/supervise.rs),
  [machine.rs](../../backends/msb/src/machine.rs), [procs.rs](../../backends/msb/src/procs.rs);
  [backends/msb/tests/vm/macos.rs](../../backends/msb/tests/vm/macos.rs) (with `POT_TEST_MSB` on a Mac)
- [backends/msb/src/vsock.rs](../../backends/msb/src/vsock.rs): the ports, the routes, `--vsock`, the guest ends;
  [backends/msb/src/guest.rs](../../backends/msb/src/guest.rs) `RELAYS`
- [backends/common/src/policy.rs](../../backends/common/src/policy.rs): the strict policy-1 reader, shared with the
  container backend; [backends/common/src/helpers.rs](../../backends/common/src/helpers.rs): the host helpers' argv,
  start and stop, `proxy_refusals`, shared with it
- [core/proxy.py](../../core/proxy.py), [core/broker.py](../../core/broker.py) (`--max-fetches`, `--max-status`),
  [core/shim.py](../../core/shim.py): the helpers and the shims, bwrap's and the container's
- [core/msblook.py](../../core/msblook.py): the bundles' validation and staging through bwrap's `clone_after`;
  [core/bwrap.py](../../core/bwrap.py): `clone_after`, `stage`; [core/pins.py](../../core/pins.py): `clone`, `before`
- [core/pot.py](../../core/pot.py): the msb probe never cached, the in-place refusal, `uncommitted_text`, the doctor
  row; [core/compose.py](../../core/compose.py): a context under msb must be a clone
- [nix/root.nix](../../nix/root.nix): mkRoot's `msb`, its checks, the guest's image and the config, the guest table,
  `msb.guestTools`, `guestStoreExpr`; [nix/guest-store.nix](../../nix/guest-store.nix): a run's guest store;
  [core/pot.py](../../core/pot.py): `ctx_system`, `guest_tools`, `guest_store`, `builder_capability`, `launch_facts`;
  [nix/msb.nix](../../nix/msb.nix): the pinned msb 0.8.5 and libkrunfw 5.6.1
- Probes on an Apple-silicon Mac (2026-12-17, the composition slice): what builds for aarch64-linux with no builder;
  a per-run guest store's cost (9.6 to 12.4 s new, 1.2 s repeat, about 5 MB; GNU `cp --reflink` clones on APFS in a
  darwin build); the case-hack names
- [tests/run.sh](../../tests/run.sh) `sec_msb` (with `POT_TEST_MSB=1` and a `/dev/kvm` that opens, or on an
  Apple-silicon Mac; there also `--package hello`, a guest tool and a repo kit's tool run in the guest from the run's
  store, no Mach-O file in it, a root kit's darwin tool refused, a kit command's 126, and a real kitsFor bundle
  refused without a Linux builder): a run in a VM under
  kernel 6.12.118 with a boot id not the host's, at the workspace's path, a top and a scion commit collected and
  fetched, the uncommitted file reported discarded, an in-place run refused with exit 2, a killed detached run
  recovered by `pot runs`; under `vmnet`, a repo kit's example.com reached through the proxy, `nix eval` through the
  relay, example.org refused on the exit line and in `pot runs ID --json`, `--discard` removing `msb/`
- [backends/msb/tests/vm.rs](../../backends/msb/tests/vm.rs) (with `POT_TEST_MSB`): the network through the proxy
  only, another run's proxy unreachable, the relays, a helper that does not start, a killed networked run recovered
  (its helpers gone with it), after pending and cleanup kept while the helpers' holder's record can't be read,
  cleanup ending a live recorded holder (a proxy, a helper that is no python, a descendant that left its session and
  was orphaned), the same orphan ended with `run`, `run` killed as its helpers start, a flood of the nix relay, the
  guest's relays root's
- Probes of the helpers' holder (2026-12-15, bubblewrap 0.12.0, Linux 6.6): uid 1000 inside, DNS and the network,
  the host's tmux and workmux's `set-window-status`, `nix store info --store daemon`; ssh refusing a root-owned
  `~/.ssh/config` unless given `-F`; a setsid'd, orphaned, SIGTERM-ignoring descendant gone once PID 1 was killed;
  PID 1's pidfd unreadable while a namespace process's zombie waited for a stopped host parent
- msb 0.8.5's `--vsock` read at its source and probed (2026-12-15, the network slice's findings): guest to host per
  connection, 256 at once per route, saved across `msb start`; a `setsid -f` root relay outliving its exec; a vsock
  connect from msb in pot's bubblewrap with the folder bound read-only
- The transcripts under [msb/](msb/probe.md) and their runner,
  [backends/msb/tests/transcripts.rs](../../backends/msb/tests/transcripts.rs)
- msb 0.8.5's build and probes on platform-vm (2026-12-14, the pot-msb design's build report): the release's
  checksum and GitHub attestation; under `--no-net`, TCP to port 80 answered by msb's filter (403) and DNS answered
  NXDOMAIN by its forwarder, with nothing reaching a host listener or upstream; piped stdin reaches EOF; exec passes
  20 MB byte-identical and exit codes through; `stop` and `rm` of a missing name exit 1 with `sandbox not found`; a
  killed VM leaves its sandbox `crashed`, cleaned by `stop` and `rm`; no two sandboxes reach each other; outside
  `MSB_HOME` msb reads only `/etc/microsandbox/managed.json`
- msb 0.8.5's source at v0.8.5: its clients check a recorded runtime pid with `kill(pid, 0)`
  (`crates/utils/lib/process.rs`, `pid_is_alive`; `crates/runtime/lib/client/maintenance.rs`, which notes a reused
  pid keeps a stale VM "running"); probes on platform-vm (2026-12-14, review round 1): msb's lifecycle in a holder's
  namespace, a crashed VM `msb start`ed from its disk in a new one (what the guest had synced came back, an unsynced
  write did not), `--disable-userns` with a joined `--userns` refused by bubblewrap, the holder's `--dev` making a
  second user namespace
