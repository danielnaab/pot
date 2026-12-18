---
status: working
---
# A Linux builder for the msb backend on macOS

On an Apple-silicon Mac, the [msb backend](../reference/msb.md#macos) runs each dispatch clone in an aarch64-linux
VM. Every package in the run is an aarch64-linux build. Nix fetches most of them from the binary cache. Nix has to
build the rest, and only a Linux builder can build them. This guide says what needs a builder, how to check whether
your Nix has one, and the ways to get one. pot never sets up a builder: it reads your Nix's settings, and the
builder is yours to add.

## What needs a builder

Without a builder:

- **Works.** The root's standard set, the backend's own guest programs, and any nixpkgs package that the binary
  cache has for aarch64-linux. These are `--package NAME` and `msb.guestTools`
  ([mkRoot's `msb`](../reference/pot.md)) entries such as `hello`, `ripgrep`, `jq`, `git`, `python3` or `nodejs`.
  The root builds on the Mac. Each run's guest store is a darwin build too.
- **Needs a builder.** Any aarch64-linux derivation that the cache does not have. Even a trivial one needs it
  (`writeShellScriptBin`, `runCommand`, `buildEnv`). That includes:
  - **every repository's kits bundle** for the guest, `packages.aarch64-linux.pot-kits`. kitsFor builds it with
    aarch64-linux `runCommand`s: a typical bundle has about 20 small derivations to build. pot builds one bundle per
    flake directory, and the repo kit and its submodule kits are all inside it;
  - a `msb.guestTools` entry or a `--package` attribute that the cache does not have: an overridden package, an
    overlay's, or a nixpkgs revision the cache has not built yet.

Without a builder, a run that needs one is refused before any VM starts:

```
pot (vm): the repo kit (path:/…/clone#packages.aarch64-linux.pot-kits) needs builds for aarch64-linux, and this Nix has no Linux builder: set one up (docs/guides/linux-builder.md), or run on the host
```

The same refusal names `--package NAME` or `the root's guest tool NAME`. pot gives it only when Nix's settings show
no aarch64-linux builder. Otherwise Nix's own error stands.

## Check

A build is the check. This one builds a trivial aarch64-linux derivation that no cache has (its name holds the
time), with nixpkgs' standard environment, which the cache has:

```
nix build --impure --no-link --print-out-paths --expr 'with (builtins.getFlake "nixpkgs").legacyPackages.aarch64-linux; runCommand "linux-builder-check-${toString builtins.currentTime}" { } "uname -m > $out"'
```

It plans `this derivation will be built` (one: the rest is cached). With a builder it prints a store path, and
the file there says `aarch64`. Without one, Nix stops (Determinate Nix 3.15.2's words):

```
error: Cannot build '/nix/store/…-linux-builder-check-….drv'.
       Reason: required system or feature not available
       Required system: 'aarch64-linux' with features {}
```

`builtins.getFlake "nixpkgs"` takes nixpkgs from your flake registry.

`pot doctor` on a Mac has a `builder` row for the guest's system, a hint:

```
builder    aarch64-linux: none (no builder for aarch64-linux (system, extra-platforms, builders, external-builders)); what no cache has can't be built (docs/guides/linux-builder.md)
```

The row reads four Nix settings, one at a time (`nix config show KEY`): `system`, `extra-platforms`, `builders`
(including the lines of an `@FILE` that exists) and `external-builders`. `builds here` means one of them names
aarch64-linux. It can say `none` while builds work: whether Determinate Nix's native Linux builder shows in any of
these settings has not been checked. pot refuses a run for want of a builder only after the build fails, so a row
that says `none` never stops a build; trust the build above.

To see what a repository's bundle would build, without building it, run this from the repository:

```
nix build --dry-run "path:$PWD#packages.aarch64-linux.pot-kits"
```

`these N derivations will be built` lists what needs a builder. `these N paths will be fetched` lists what comes
from the cache. A bundle whose one kit has a cached tool plans 3 builds; a real repository's, about 20.

## Get a builder

Each of these is a system-wide change: it adds a builder to the Nix daemon's configuration, or to its machines
file. pot passes no `--builders` to Nix, so a builder must be in the daemon's own configuration. Which one to use
is your choice. Follow its own documentation: the steps below are what that documentation says, as of the date in
Sources.

### Determinate Nix's native Linux builder

Determinate Nix 3.8.4 and later has a native Linux builder. It runs Linux builds in a VM under Apple's
Virtualization framework, for aarch64-linux and x86_64-linux. Determinate's documentation says that it is available
to every macOS user of Determinate Nix who is logged in to FlakeHub, and that it is then enabled automatically. The
FlakeHub signup is free.

1. Check your login: `determinate-nixd status`.
2. If it is not enabled, Determinate's troubleshooting page suggests logging out and in again
   (`determinate-nixd auth logout`, then `determinate-nixd auth login`), or restarting the daemon
   (`sudo launchctl kickstart -k system/systems.determinate.nix-daemon`).
3. Check it with the build that page gives, or the one under [Check](#check).

The builder VM's memory defaults to 8 GiB. `builder.memoryBytes` in determinate-nixd's configuration changes it.

### nix-darwin's `nix.linux-builder`

nix-darwin's `nix.linux-builder.enable` runs nixpkgs' `darwin.linux-builder`, a NixOS VM, as a launchd daemon. It
registers that VM as a build machine (`nix.buildMachines`, `nix.distributedBuilds`) and sets
`builders-use-substitutes`. It needs `nix.enable`. nix-darwin asserts "`nix.linux-builder.enable` requires
`nix.enable`". With Determinate Nix, Determinate's nix-darwin guide sets `nix.enable = false` (or uses its
`determinateNix` module), so that Determinate Nix manages the Nix configuration. So with Determinate Nix, use its
native builder above.

### nixpkgs' `darwin.linux-builder`, by hand

nixpkgs' manual runs the same VM without nix-darwin: `nix run nixpkgs#darwin.linux-builder` (it asks for `sudo` to
install its SSH key). You also need to be a trusted user (`extra-trusted-users = YOUR_USER` in
`/etc/nix/nix.conf`), a `builders = ssh-ng://builder@linux-builder aarch64-linux /etc/nix/builder_ed25519 …` line
(copy the whole line, with its host key, from the manual), an SSH host entry for `linux-builder`, and a daemon
restart. The manual warns that the VM's default SSH host key is publicly known. That is acceptable only when the
builder runs on the same machine and nothing else can reach it.

### A remote aarch64-linux machine

Any aarch64-linux machine that you can reach over SSH and that has Nix can be a remote builder. Nix's
distributed-builds page has the steps:

- On the remote machine, the SSH user must be in `trusted-users`.
- On the Mac, add a line to `/etc/nix/machines` (Nix's default `builders` is `@/etc/nix/machines`). Its fields are,
  in order: the store URI (`ssh://[username@]hostname[:port]`, or `ssh-ng://`), the systems (`aarch64-linux`), the
  SSH identity file, the maximum parallel builds, the speed factor, the supported features, the mandatory features,
  and the base64 public host key. Only the URI is required, and `-` leaves a field at its default.
- The Nix daemon builds as root, so root's SSH must reach the machine with that identity.
- Restart the Nix daemon after a change to `nix.conf`.
- Check the connection with `nix store info --store ssh://USER@HOST`.

Which machine, user and key to use is your choice. Mind that `trusted-users` is close to root on that machine.

## Notes

- **The caches see each run's store.** Each run's guest store is a darwin derivation that is never fetched
  (`allowSubstitutes = false`). Determinate Nix sets `always-allow-substitutes = true`, which overrides that, so
  for each new package set Nix first asks the configured caches for its narinfo (0.2-0.4 s). That sends the store
  path's hash. pot does not work around it.
- **A builder is used only for what the cache lacks.** With a builder, runs whose packages are all cached still
  fetch them and build nothing for Linux. A new bundle's builds take as long as the builder does, once per change
  to its flake directory: pot caches the bundle by the directory's tree.
- **pot never configures a builder.** It never edits `nix.conf` or `/etc/nix/machines`, and it never passes
  `--builders`.

## Sources

- [msb: macOS](../reference/msb.md#macos); [core/pot.py](../../core/pot.py): `builder_capability`, `no_builder`, the
  doctor row
- Checked on an Apple-silicon Mac with Determinate Nix 3.15.2 and no builder (2026-12-18, review round 1): the
  check build above (one derivation planned; the error quoted) and a dry run of a one-kit `kitsFor` bundle for
  aarch64-linux (3 derivations planned)
- Probes on an Apple-silicon Mac with Determinate Nix 3.15.2 (2026-12-17, the composition slice): no builder
  configured; nixpkgs' aarch64-linux packages substitute with no builder; any uncached aarch64-linux derivation can't
  be built; a repository's `packages.aarch64-linux.pot-kits` needed 20 derivations built; a per-run store's cost
  and its narinfo queries under `always-allow-substitutes`
- Determinate Systems, read 2026-12-18:
  [Native Linux builder](https://docs.determinate.systems/determinate-nix/native-linux-builder/),
  [troubleshooting the native Linux builder](https://docs.determinate.systems/troubleshooting/native-linux-builder/),
  [nix-darwin with Determinate](https://docs.determinate.systems/guides/nix-darwin/)
- nix-darwin: [manual](https://nix-darwin.github.io/nix-darwin/manual/index.html) (`nix.linux-builder.*`),
  [modules/nix/linux-builder.nix](https://github.com/nix-darwin/nix-darwin/blob/master/modules/nix/linux-builder.nix)
  (the `nix.enable` assertion, the build machine it registers), read 2026-12-18
- nixpkgs manual: [darwin.linux-builder](https://github.com/NixOS/nixpkgs/blob/master/doc/packages/darwin-builder.section.md),
  read 2026-12-18
- Nix manual (2.33): [distributed builds](https://nix.dev/manual/nix/latest/advanced-topics/distributed-builds),
  [configuration file](https://nix.dev/manual/nix/2.33/command-ref/conf-file) (`builders`, `trusted-users`,
  `extra-platforms`, `always-allow-substitutes`), read 2026-12-18
