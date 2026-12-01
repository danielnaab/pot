---
status: draft
---
# pot without Nix: the release tarball and the closure image

pot phase 2, plan step 7 (decided 2026-11-22): a CI host without Nix, such as a GitHub-hosted runner, runs pot
with only `python3`, `git` and an engine (podman or docker). Everything Nix makes is made ahead, where Nix is: pot
itself as a **release tarball**, and a root's store paths as a **closure image**. Dev machines keep what they have:
the `/nix/store` bind and flake kits. bubblewrap is not an option there: GitHub's Ubuntu runners block unprivileged
user namespaces (phase 2 spike, 2026-11-21), so a run on them uses the [container backend](container.md).

This page is a draft. The first slice has shipped: the evidence that the core needs only `python3`, and the
release tarball. The rest is designed below, not built ([What is next](#what-is-next)).

## The core needs only python3

Checked (2026-12-01) and kept by tests:

- **The standard library only.** Every module of `core/` imports only Python's standard library and core's own
  modules (`tests/test_release.py`, which parses each module's imports). The one exception is `tiocsti.py`, which
  imports libseccomp's bindings to write bubblewrap's TIOCSTI filter while a root builds; no run, backend or verb
  imports it, and the test fails if one does.
- **No store path in the code.** No module of `core/` names a store path (`/nix/store/` and a hash). The core does
  reason about store paths as data (a kit's program, a closure's paths), which a root names; it bakes in none.
- **Python 3.11 or later.** `checks.pot-unit-python311` runs every unit test under Python 3.11, beside `pot-unit`
  under the root's. They also passed under 3.12 (Ubuntu 24.04's `python3`) on 2026-12-01. Python 3.10 (Ubuntu
  22.04's) is untested: nixpkgs 26.05 no longer has it.
- **Programs the core runs on the host** are named by the root's manifest (`git`, the backend, `ssh-keygen`), or are
  host tools it looks up by name only for host-side conveniences (`workmux`, `tmux`, `systemd-run`) and, for a repo
  kit, `nix` (`nix build` of the repository's `pot-kits`), which a host without Nix replaces with resolved kits
  ([What is next](#what-is-next)).

## The release tarball

`nix build .#pot-release` (Linux systems) makes `pot-VERSION-SYSTEM.tar.gz` and its `.sha256` (`sha256sum`'s
format), from `nix/release.nix`:

| Path | What |
|---|---|
| `pot-VERSION-SYSTEM/bin/pot-container` | The container backend, statically linked against musl (`pkgsStatic`): no loader and no store path, so it runs on any Linux of its architecture |
| `pot-VERSION-SYSTEM/lib/pot/*.py` | pot's core, as the root's `potSrc` holds it |
| `pot-VERSION-SYSTEM/README.md` | The layout and what the host needs |

It is reproducible (names sorted, owner 0, one mtime, `gzip -n`; `nix build --rebuild` checks it). `checks.pot-release`
unpacks it and checks that it holds exactly these files, that `pot-container` has no program interpreter, that no
file names a store path, that it matches its `.sha256`, and that the core compiles under Python 3.11 and imports
with nothing but `lib/pot` on `sys.path`, at `VERSION`.

Not in it yet: a `bin/pot` launcher, which needs a root to name ([What is next](#what-is-next)), and bubblewrap's
programs (bwrap and its TIOCSTI filter): the release is for the container backend.

Exercised by hand (2026-12-01): unpacked in `python:3.12-alpine` (no `/nix`, musl, `--network none`), the checksum
verified, `pot-container --help` ran, the core imported at 0.8.0 and `tests/test_release.py` passed; on the host,
the static `pot-container probe` with a config naming only docker proved its guarantees.

## What is next

The second slice, designed here, not built. It needs Daniel's answers to the [open questions](#open-questions).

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

When the config names an image and `store = "image"`, `pot-container`:

- starts the container from the image (podman `run IMAGE` in place of `--rootfs RUNDIR/rootfs:O`; docker the image
  in place of `localhost/pot-empty:1`), with the run's store, runroot and tmpdir as now, `--pull never`, and binds
  no store path: they are in the image;
- does not prove `closure-store`: the run sees the root's whole closure, not only its own kits' (narrower than the
  `/nix/store` bind it replaces, wider than bubblewrap's per-run closure), and the startup line says so;
- checks the store paths it now checks on the host (`sh`, `shell`, `socat` under `netClosure`, the shims'
  `python`) against the image's list instead;
- separates the two pythons that are one today: `python` runs the proxy, broker and look on the host (the
  runner's `python3`), `runPython` the shims in the run (the image's).

### A root for a host without Nix

The release's `bin/pot` runs the core with a root's manifest, as a root's own `bin/pot` does. The manifest of a root
built where Nix is names store paths for three kinds of things, and an exported root (`passthru.export`, a folder
the workflow carries) maps each:

| Kind | Examples | On a host without Nix |
|---|---|---|
| Read by the core on the host | `root.json`, the closure lists, `releaseSigners`, `caBundle`, the backend's config | Copied into the export, the manifest naming them there |
| Run on the host | `python`, `proxy.py`, `broker.py`, `pins.py`, `git`, `ssh-keygen`, the engine | The release's `lib/pot`, and host programs at absolute paths the workflow gives (never looked up on `PATH`, as with the engine: QA B2) |
| Bound into the run | the kits' programs, the standard set, `sh`, `env`, the CA bundle | Left as they are: they name paths in the image |

The core's own host-side checks of store paths (a kit program's `os.access`, the closure's paths) read the image's
list under an exported root.

### Resolved kits

On a dev machine pot builds a repository's `pot-kits` with `nix build` and caches it by the flake directory's tree.
Where Nix is, the workflow's producer builds it ahead, from the same commit, and its paths join the closure image;
the export carries its `kit.json` and the tree it was built from. pot uses it only when the tree matches the
checkout's, and otherwise refuses (never `nix build`).

### Grants

A grant names a machine and the kits' digests. A runner has no person to run `pot grant`, so the export carries a
grants file made where Nix is (`pot grant` against the exported root and the repository at that commit, as a CI
machine name). Its digests are the kits', so a changed kit asks for a new export, as a changed kit asks a person.

### The GitHub action

A draft composite action for plan step 8, [examples/pot-action](../../examples/pot-action/README.md), installs this
tarball, pulls the root's image by digest and runs one pot command with the caller's variables. It assumes this
section's interface (`bin/pot --root ROOT`, `ROOT/image`) and stops before pot until it exists.

## Open questions

1. **Where the image and export are built and kept.** A Nix job in the same workflow (then the run job needs no
   Nix, but the workflow does), Daniel's machines on a release, or a homelab builder; and the registry (ghcr.io beside
   the repository, or a file artifact).
2. **The grant for CI**: a grants file in the export, as above, or the export itself is the grant (it is built
   from what was granted).
3. **`closure-store` under the image**: accept the root-wide view (proposed), or build one image per command.
4. **Python 3.10**: support Ubuntu 22.04's `python3` (untested; nixpkgs 26.05 has no 3.10), or require 3.11.
5. **Release assets**: attach `pot-release` to each GitHub release (a step in the release checklist), and sign
   the `.sha256` as the tags are signed.

## Sources

- [nix/release.nix](../../nix/release.nix): the tarball
- [flake.nix](../../flake.nix): `packages.pot-release`, `checks.pot-release`, `checks.pot-unit-python311`
- [tests/test_release.py](../../tests/test_release.py): the core's imports and store paths
- [nix/root.nix](../../nix/root.nix): what a root names (the manifest, `linuxConfig`, the container config)
- [core/pot.py](../../core/pot.py) `repo_kit`: how a repo kit is built and cached
- [The container backend](container.md): the empty image (R4), `--rootfs`, the store paths it checks
- [examples/pot-action](../../examples/pot-action/README.md): the draft action
