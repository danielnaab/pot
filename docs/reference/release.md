---
status: draft
---
# pot without Nix: the release tarball and the closure image

pot phase 2, plan step 7 (decided 2026-11-22): a CI host without Nix, such as a GitHub-hosted runner, runs pot
with only `python3`, `git` and an engine (podman or docker). Everything Nix makes is made ahead, where Nix is: pot
itself as a **release tarball**, and a root's store paths as a **closure image**. Dev machines keep what they have:
the `/nix/store` bind and flake kits. bubblewrap is not an option there: GitHub's Ubuntu runners block unprivileged
user namespaces (phase 2 spike, 2026-11-21), so a run on them uses the [container backend](container.md).

This page is a draft. Built: the evidence that the core needs only `python3`, the release tarball with its `bin/pot`,
the closure image, the backend's image mode, the exported root with its resolved kits and grants (the second slice,
2026-12-01). [What is next](#what-is-next) lists what is not.

## The core needs only python3

Checked (2026-12-01) and kept by tests:

- **The standard library only.** Every module of `core/` imports only Python's standard library and core's own
  modules (`tests/test_release.py`, which parses each module's imports). The one exception is `tiocsti.py`, which
  imports libseccomp's bindings to write bubblewrap's TIOCSTI filter while a root builds; no run, backend or verb
  imports it, and the test fails if one does.
- **No store path in the code.** No module of `core/` names a store path (`/nix/store/` and a hash). The core does
  reason about store paths as data (a kit's program, a closure's paths), which a root names; it bakes in none.
- **Python 3.11 or later** (decided 2026-12-01: 3.11 is the floor; Ubuntu 22.04's 3.10 is not supported).
  `checks.pot-unit-python311` runs every unit test under Python 3.11, beside `pot-unit`
  under the root's. They also passed under 3.12 (Ubuntu 24.04's `python3`) on 2026-12-01. Python 3.10 (Ubuntu
  22.04's) is untested: nixpkgs 26.05 no longer has it.
- **Programs the core runs on the host** are named by the root's manifest (`git`, the backend, `ssh-keygen`), or are
  host tools it looks up by name only for host-side conveniences (`workmux`, `tmux`, `systemd-run`) and, for a repo
  kit, `nix` (`nix build` of the repository's `pot-kits`), which a host without Nix replaces with resolved kits
  ([Resolved kits](#resolved-kits)).

## The release tarball

`nix build .#pot-release` (Linux systems) makes `pot-VERSION-SYSTEM.tar.gz` and its `.sha256` (`sha256sum`'s
format), from `nix/release.nix`:

| Path | What |
|---|---|
| `pot-VERSION-SYSTEM/bin/pot` | pot for an exported root: `bin/pot --root ROOT ARGS` runs `core/release.py` with the host's `python3` (`POT_PYTHON` names another) ([A root for a host without Nix](#a-root-for-a-host-without-nix)) |
| `pot-VERSION-SYSTEM/bin/pot-container` | The container backend, statically linked against musl (`pkgsStatic`): no loader and no store path, so it runs on any Linux of its architecture |
| `pot-VERSION-SYSTEM/lib/pot/*.py` | pot's core, as the root's `potSrc` holds it |
| `pot-VERSION-SYSTEM/README.md` | The layout and what the host needs |

It is reproducible (names sorted, owner 0, one mtime, `gzip -n`; `nix build --rebuild` checks it). `checks.pot-release`
unpacks it and checks that it holds exactly these files, that `pot-container` has no program interpreter, that no
file names a store path, that it matches its `.sha256`, and that the core compiles under Python 3.11 and imports
with nothing but `lib/pot` on `sys.path`, at `VERSION`, and that `bin/pot` with no root prints its usage (exit 2).

Not in it: bubblewrap's programs (bwrap and its TIOCSTI filter): the release is for the container backend.

**Releases attach it** (decided 2026-12-01): each GitHub release carries `pot-VERSION-SYSTEM.tar.gz` and its
`.sha256`, the `.sha256` signed as the tags are ([Release](../development.md#release), step 4).

Exercised by hand (2026-12-01): unpacked in `python:3.12-alpine` (no `/nix`, musl, `--network none`), the checksum
verified, `pot-container --help` ran, the core imported at 0.8.0 and `tests/test_release.py` passed; on the host,
the static `pot-container probe` with a config naming only docker proved its guarantees.

## The second slice: built

### The closure image

Built (2026-12-01). A root built where Nix is offers `passthru.closureImage` (Linux): `pkgs.dockerTools.streamLayeredImage`
of every store path a run of the root can bind (the root's `closure`, the base, network, shims' and git's closures,
the kits' programs and files), so roots and versions share layers. streamLayeredImage gives the most shared store
paths a layer each, up to 100 layers, and puts the rest in the last; a run needs no more than the engines' layer
limits. The image has no configuration (no entrypoint, command, variables, user or working directory), as docker's
empty image must (container.md, R4), and nothing outside `/nix/store` but `/pot/store-paths`, the list of its store
paths. A repository's resolved kits (below) add their own layers to an export's image.

**Pinned.** `passthru.pin` is a JSON file, built by streaming the image once into `nix/image.py pin`: `id` (the config's
digest, `sha256:…`, the image ID podman and docker's classic store report), `layers` (the uncompressed layer digests,
`RootFS.Layers`, the same in every store), `ref` (`pot-root-NAME:TAG`, the name `docker load` gives it) and `config`
(empty). `passthru.paths` is the list. `checks.pot-closure-image` streams a root's image again and checks that it has
no configuration, nothing outside `/nix/store` but the list, every listed store path in a layer, and the pinned ID
and layers. The image reaches the runner as a file (`docker load` or `podman load`): it is built on the homelab
runner, where Nix is, in a release job, and carried as a file artifact, with no registry (decided 2026-12-01).

### The backend's image mode

Built (2026-12-01): `store = "image"` in the container backend's config ([The closure image](container.md#the-closure-image)).
podman runs the image by its ID from the store it was loaded into (an additional image store beside the run's own
store, runroot and tmpdir), docker by its name, both with `--pull never`; `run` refuses, before the engine starts, an
image that is missing or whose layers, configuration or (podman) ID are not the pinned ones. No store path is bound;
a bind whose source is a store file (`/bin/sh`, `/usr/bin/env`, the CA bundle, a kit's fixed files, pot's launcher)
takes the export's copy of it. What the run runs (the entry's shell and `stat`, `socat`, the shims' `runPython` and
`shim.py`) is checked against the image's list; what runs on the host (`python`, `proxy.py`, `broker.py`, `pins.py`,
`git`, the engine) on the host. **closure-store is not claimed:** the run sees the root's whole closure, not only its
own kits' (narrower than the `/nix/store` bind it replaces, wider than bubblewrap's per-run closure); `probe` does not
list it and every start of an exported root says `container lacks closure-store` (decided 2026-12-01: one image per
root in v1). Refused under the image: the `nix` binding. Clone mode (`pot dispatch`) runs under it
([below](#clone-mode-under-the-image)).

### A root for a host without Nix

Built (2026-12-01). A root built where Nix is offers `passthru.export` (and `passthru.exportWith { repoKits; grants;
machine; }`), a folder the workflow carries, and `passthru.export.passthru.image`, its closure image:

| Path | What |
|---|---|
| `root.json` | The root's manifest, with `export` (version 1, naming the files below), `machine` (default `ci`), `defaultBackend = "container"`, and `grantsFile` `./grants.json` when the export has grants |
| `container.json` | The backend's config: `store = "image"`, the store paths a run binds and runs as the image holds them, the image's `imageId`, `imageLayers` and name (`image`), `runPython` (the image's python), `runGit` (the image's git, for clone mode's look), `imagePaths` and `hostStore` |
| `image.json` | The image's pin: `id`, `layers`, `ref`, `config` |
| `image-paths`, `image-bins` | The image's store paths, and every program under their `bin/` (the core's "is this command in the run", which reads no store here) |
| `store/` | Copies of the store files the host reads or binds, at their paths below `/nix/store`: the closure list, `/bin/sh`'s, `env`, the CA bundle, every file source a manifest names, pot's launcher, the signers files, each resolved kit's `kit.json`, `closure` and `bin/` |
| `kits.json`, `grants.json` | The resolved kits ([below](#resolved-kits)) and the grants file ([below](#grants)) |

The release's `bin/pot --root ROOT ARGS` reads it (`core/release.py`): the export's paths made absolute; the host's
programs by absolute path, never looked up on `PATH` (QA B2): `POT_ENGINE_PROGRAM` (podman's or docker's; `POT_ENGINE`
names the engine when the file's name does not), `POT_GIT_PROGRAM`, and optionally `POT_SSH_KEYGEN_PROGRAM`; under
podman `POT_IMAGE_STORE` (by default `~/.local/share/containers/storage`, where `podman load` puts it). The python
running it runs the proxy, broker and look; `lib/pot/` holds them. It writes the resolved manifest, the backend's
config and the backend's program (a script running `bin/pot-container --config …`) to `STATE/release/ID/`, then runs
the core with that manifest, as a root's own `bin/pot` does. Under an export the core reads a store file through its
copy in `store/`, asks `image-bins` whether a command is in the run, computes no closure (the image holds it) and runs
no `nix` or `nix-store`.

`checks.pot-export` builds a root's export and checks its files, the backend config's pin and store paths against
the image's list, and the copies in `store/`.

So the table the design drew is kept: what the core reads on the host is copied into the export; what runs on the
host is the release's and the host's, at the paths the workflow gives; what is bound into the run stays as the root
named it, in the image.

### Resolved kits

Built (2026-12-01). Where Nix is, the workflow builds the repository's `pot-kits` from the same commit and passes it
to `exportWith { repoKits = [ { tree = "TREE"; kits = POT_KITS; } ]; }`, where `TREE` is `git rev-parse HEAD:DIR`
(the flake directory's tree; `kits = null` for a commit with none). Its paths join the export's image, its
`kit.json`, `closure` and `bin/` the export's `store/`, and `kits.json` records `{ tree, out }`. Under an exported
root, pot uses it only when the checkout's flake directory is that tree (`HEAD:DIR`), with no change to its files
(`git status`, untracked included) and every submodule at its commit; otherwise it refuses, naming why and asking for
a new export from this commit. It never runs `nix build` (`exported_kit`, `tests/test_release.py`).

### Grants

Built (2026-12-01): a grants file in the export (decided 2026-12-01). The export's manifest names a machine (`machine`,
default `ci`), which every host that runs it is, so its grants file's `machines.ci` entry applies on any runner (pot
otherwise takes the host's name). Daniel makes it where Nix is: `pot grant` with the release's `bin/pot` against the
exported root and the repository at that commit, which writes `machines.ci`; `exportWith { grants = ./grants.json; }`
carries it as `grants.json`. A grant names the kits' digests, so a changed kit asks for a new export and grant, as a
changed kit asks a person. Tested with fixture grants (`tests/test_release.py`); no grant was made for this slice.

### Clone mode under the image

Built (2026-12-03). `pot dispatch` with an exported root, as binding the store: pot's core makes the clone on the host
with the host's git (`POT_GIT_PROGRAM`), the run sees it at the workspace's original path (`same-path-clone`), and
`pot review RUN --fetch` takes its commits. The host's look after the run (`clonelook.py`, bwrap's `clone_after`) runs
each of the clone's git commands in a container of its own; under the image that container starts from the same
pinned image, checked before its engine starts as a run's is, binds no store path, and runs the export's `runGit`
(the image's `gitMinimal`), where binding the store it binds `gitClosure` and runs the root's git. Its other limits
are unchanged: the clone read-only at `/clone`, no network, no capability, a read-only root, no system or global git
configuration, no hooks. It sees the image's whole closure, read-only, as the run does: the closure-store decision
(one image per root), not a new one. An export from before this has no `runGit`, and pot refuses clone mode under
it as before, naming `runGit`.

### The GitHub action

[examples/pot-action](../../examples/pot-action/README.md) (plan step 8) installs this tarball against a pinned
sha256, loads the root's image from a file artifact (`docker load`, no registry), and runs one pot command with the
caller's variables through `bin/pot --root ROOT`. Its home is `danielnaab/pot-action`.

### Exercised end to end

On 2026-12-01, on a NixOS workstation: a root with one kit command (`hello`), its `passthru.export`, its image streamed
to a file and loaded into docker 27.5.1 (`docker load`) and into a scratch store of rootless podman 5.8.9 (`podman
load`); the release tarball unpacked; then `bin/pot --root EXPORT hello` in a git checkout, under `env -i` with a
`PATH` of `python3`, `git`, `sh` and coreutils only (no `nix`), printed `Hello, world!` under each engine, with the
startup line `pot: work · ws · … · container lacks closure-store · pot explain`, and left only the run's record. The
host's `python3` and `git` were themselves Nix-built here; a host without `/nix` is not exercised yet.

On 2026-12-03, the same way (the export of a root with one kit command, `sh`, with git and coreutils as its tools;
docker 27.5.1 and rootless podman 5.8.9, the image in a scratch store): `bin/pot --root EXPORT dispatch sh -c '…'` in
a git checkout, under `env -i` with a `PATH` of `python3`, `git`, `sh`, coreutils and the setuid wrappers only (no
`nix`), committed in the clone at the checkout's own path, and the host's look staged the commit (`1 commit on
main`); `pot review RUN --fetch` brought it into the checkout as `pot-RUN/main`, with the checkout's files untouched
and no look's engine state left, under each engine.

## What is next

- A run on a GitHub-hosted runner, through `danielnaab/pot-action`, and a host without `/nix` at all.
- The homelab release job that builds the export and image ([Decisions](#decisions)).

## Decisions

Daniel's answers to the slice's open questions, 2026-12-01 ("take the recommendations", lead session):

1. The closure image and the exported root are built on the homelab runner, where Nix is, in a release job, and
   carried as a file artifact (`docker load`); no registry.
2. CI's grant: a grants file in the exported root, made with `pot grant` against the export and the repository at
   that commit, as a CI machine name.
3. One image per root in v1; `closure-store` is not claimed under the image, and the startup line and docs say so.
4. Python 3.11 is the minimum (`checks.pot-unit-python311`).
5. Releases attach the `pot-release` tarball and sign its `.sha256` (the release checklist).
6. `danielnaab/pot-action` is Daniel's to create; the draft stays in `examples/` and follows the built interface.

## Sources

- [nix/release.nix](../../nix/release.nix): the tarball
- [flake.nix](../../flake.nix): `packages.pot-release`, `checks.pot-release`, `checks.pot-unit-python311`
- [tests/test_release.py](../../tests/test_release.py): the core's imports and store paths
- [nix/root.nix](../../nix/root.nix): what a root names (the manifest, `linuxConfig`, the container config),
  `passthru.closureImage`, `passthru.export`
- [nix/image.py](../../nix/image.py): the image's pin and check, the export's `image-bins` and `store/`
- [core/release.py](../../core/release.py): the release's `bin/pot`; [core/pot.py](../../core/pot.py) `exported_kit`,
  `host_file`, `store_x`
- [core/pot.py](../../core/pot.py) `repo_kit`: how a repo kit is built and cached
- [The container backend](container.md): the empty image (R4), `--rootfs`, the store paths it checks
- [examples/pot-action](../../examples/pot-action/README.md): the draft action
