---
status: working
---
# Development

How to change pot, test it, and release it.

## Layout

| Path | Contents |
|---|---|
| `flake.nix` | `lib.mkRoot`, `lib.pot.kitsFor`, `kits.claude-code`, `kits.pi`, `apis`, `homeManagerModules.pot` (and `.default`), pot with its default root (`packages.default`, `apps.default`, both also named `pot`), and the checks. It declares no `inputs.self.submodules`: pot is other flakes' input. |
| `core/` | pot's Python: the command (`pot.py`, which holds `VERSION`), composition and checks (`compose.py`), the backends (`bwrap.py`, `seatbelt.py`), the host's look at a clone for the backends built apart (`clonelook.py` for the container's, `msblook.py` for msb's), the proxy, the broker, clones, runs, siblings, check/1's notes writer (`facts.py`) and the shims. Only its `.py` files reach the store, so a change elsewhere changes no root. |
| `lib/` | `kits-for.nix` (`kitsFor`, [pot-lib/1](../contracts/pot-lib-1.md): the bundle a producer gives) and `kit.nix` (a kit as a manifest). |
| `nix/` | `root.nix` (`mkRoot`, the standard set), `hm.nix` (`homeManagerModules.pot`), `rust.nix` (the Rust backends, `pot-container` and `pot-msb`, from one workspace), `msb.nix` (msb, pinned for the msb backend), `release.nix` (`packages.pot-release`, the [release tarball](reference/release.md)) and `rex-lua.nix` (the Rex module's check). |
| `kits/` | The agent kits, `claude-code.nix` and `pi.nix`, and `apis.nix`. |
| `rex/` | pot's [Rex module](guides/rex.md), `pot.lua` (installed as the package's `share/rex/pot.lua`), its tests `test_pot.lua` (Lua 5.1 and dkjson, `nix/rex-lua.nix`) and `testdata/`. |
| `contracts/` | [pot's contracts](../contracts/README.md): the formats pot shares, each versioned, with schemas and fixtures where they have them. |
| `tests/` | The unit tests (`test_*.py`, with `output/`, the expected text), the golden grant test (`golden.nix`, `golden.py`, `golden.json`), and the end-to-end test, `run.sh`. |
| `dev/flake.nix` | Development-only inputs (knowledge-base-kit) and the docs check, kept out of pot's lock and so out of every root's and producer's. |
| `docs/`, `README.md`, `AGENTS.md` | Documentation, checked against knowledge-base-kit's conventions. |

`backends/container/` is pot's first Rust code, the [container backend](reference/container.md) (draft); beside it
`backends/msb/`, the [msb backend](reference/msb.md) (draft: a microVM per run), and `backends/common/`
(`pot-backend`, the policy reader and launch facts both share). Each is a member of
the Cargo workspace at the root (`Cargo.toml`, `Cargo.lock`, `deny.toml`, `rustfmt.toml`), built by `nix/rust.nix`
with crane, on grove's conventions (clippy pedantic with warnings denied, `unsafe` forbidden, few dependencies with
a reason each, trycmd transcripts under `docs/reference/container/` and `docs/reference/msb/`). `nix develop` has cargo, clippy, rustfmt and
cargo-deny.

## Test

```
nix flake check                  # bash -n and shellcheck, the unit tests, the golden grant test, roots and kits build
nix flake check ./dev            # the docs check
tests/run.sh                     # contracts kits pot pi dispatch sibling msb, against throwaway repositories and roots
POT_TEST_MSB=1 tests/run.sh msb  # the msb backend's microVMs (x86_64 Linux with a /dev/kvm you can open, or an Apple-silicon Mac; else skipped)
POT_TEST_MSB=$(nix build --print-out-paths .#msb)/bin/msb cargo test -p pot-msb  # its tests/vm.rs (boots VMs)
tests/run.sh kits pot            # some sections only
tests/run.sh rollback            # graft v2.21.0's pot on this pot's state (a release check; fetches graft)
KEEP=1 tests/run.sh              # the same, and keep the work directory to debug a failure
tests/consumer-eval.sh           # a consumer (tests/consumer) evaluated read-only, as tuteur ci check does on a fresh runner
```

`tests/run.sh` takes minutes; do not run two at once. Runs need unprivileged user namespaces; without them, the
parts that start runs are skipped, saying so. What is skipped prints a `skip …` line as it goes; where a
section's runs need user namespaces the line is `skip pot: runs (…)`, `skip pi:`, `skip dispatch:` or `skip nest:`
(the sibling section), and the section returns there. The run still ends "all passed", with no summary. The
container and msb backends are skipped on any host unless asked for (`POT_TEST_PODMAN`, `POT_TEST_DOCKER`,
`POT_TEST_MSB`). So in a sandbox, where bubblewrap can't create a user namespace, a green run covers none of
dispatch, clones or retention: read its `skip` lines, and let an unsandboxed run on a Linux host decide. On macOS the `pot` section runs the Seatbelt backend's own part
(`pot_seatbelt`). It is what proves that a Seatbelt run reads no other process's arguments or environment, with
`tests/test_seatbelt.py`'s `ProcessInfo` run directly on a Mac under a nix python
(`python3 -m unittest test_seatbelt` from a folder holding `core/`'s modules and the test): `nix flake check`'s
`pot-unit` skips it, since a profile can't be applied inside nix's build sandbox.

`nix flake check` runs `shellcheck`, the Rust backends' builds, tests (their unit tests and transcripts),
clippy, rustfmt and cargo-deny (`pot-container`, `pot-msb`, `pot-container-test`, `-clippy`, `-fmt`, `-deny`, workspace-wide; in `nix develop`, `cargo test`
and `TRYCMD=overwrite cargo test` to rewrite a transcript's output), the unit tests (`pot-unit`, and `pot-unit-python311` under the release's floor, Python 3.11; `tests/test_release.py` checks that core imports only the standard library and names no store path), the golden grant test (`pot-golden`: the
canonical grant items and digests of the default root's `claude-code@personal` and of `tests/golden.nix`'s root,
equal `tests/golden.json` byte for byte; never regenerate it to make the check pass), and checks that roots, the
kits and the home-manager module build, and that the release tarball holds what it should (`pot-release`, `pot-root`, `pot-root-claude`, `pot-gateway`, `pot-pi`, `pot-root-pi`,
`pot-removed`, `pot-markers`, `pot-hm`; the msb backend's root on x86_64 Linux and its refusals when a root
evaluates, `pot-root-msb`, `pot-msb-refused`; on aarch64-darwin, `pot-root-msb`'s guest table and `pot-guest-store`, a run's guest store built from cached Linux paths with no Linux builder; `pot-kits-just`, kitsFor's `kitsJust` equal across systems), and the Rex module's tests under Lua 5.1 (`rex-lua`, `nix/rex-lua.nix`; by
hand, `cd rex && lua test_pot.lua` with dkjson).

On macOS the Rust backends build and their tests pass, but both backends are Linux's: the tests that need Linux
(`/proc`, pidfds, the holders' PID namespaces, the container's `tests/prepare.rs` and `tests/run.rs`, the msb
[probe transcripts](reference/msb/probe.md)) are compiled on Linux only. So is every test that runs one of the msb
guest's scripts (`backends/msb/src/guest.rs`): some end with `kill -KILL -1`, which on the host would end every
process of the user's, and only Linux gives each its own PID namespace. Never run them on the host any other way.
The unit tests (`pot-unit`, `pot-unit-python311`) pass on macOS too: those that watch processes read `/proc` on
Linux and ask `ps` elsewhere, and the broker's `PR_SET_PDEATHSIG` test is skipped off Linux (there a SIGKILLed
broker leaves its workers running). Under `pot-unit-python311` on macOS, whose Python 3.11 has no `os.waitid`, the
tests that start the broker or run `msblook.py` are skipped, saying so, and the refusal both give is tested instead.

On an Apple-silicon Mac, `POT_TEST_MSB=1 tests/run.sh msb` also tests composition: `--package hello`, a root's
`msb.guestTools` and a repo kit's tool run in the guest from the run's own store (no Mach-O file in it), a root kit's
darwin tool and a kit command (exit 126) are gaps. Its repo kit is a builder-free fixture: kitsFor's own bundle for
`packages.aarch64-linux.pot-kits`, called with the darwin package set whose `bash`, `coreutils` and `gnugrep` are
the Linux ones and with Linux tools, so the bundle is a darwin build of cached Linux paths. A real kitsFor bundle for
aarch64-linux needs a [Linux builder](guides/linux-builder.md): without one the section checks the refusal and says
it skipped the run.

**A test-only fault point.** `POT_TEST_FAULT=after` (an error in the host's look at a clone) and
`POT_TEST_FAULT=after-exit` (a backend that prints no `after` event) let `tests/run.sh dispatch` check that such a
run lands in `review` with `fetch failed: the host's look failed (…)`, listed and kept. The backend reads it from
the environment of the pot that starts the run, on the host; a run's own environment never reaches it. It can only
make a run's look fail, which lands the run in `review`: it widens nothing. `POT_TEST_FAULT=start-barrier` with
`POT_TEST_BARRIER=DIR` holds a start, its pins resolved and its prepare not begun, until a second start reaches
the same step (30 seconds at most), so `tests/run.sh pot` can start two runs in two worktrees of one repository at
the same moment every time. It only delays a start: it widens nothing.

**The docs check** is in `dev/flake.nix`, so that knowledge-base-kit is in no root's or producer's lock. It reads
the whole repository, so run it from the checkout as a git flake, `nix flake check ./dev`, never as `path:`; like
any git flake it sees only what git tracks, so `git add` a new page before you check it. To move knowledge-base-kit,
set its tag in `dev/flake.nix` and run `XDG_CACHE_HOME=$(mktemp -d) nix flake update knowledge-base-kit --flake ./dev`
(an empty fetch cache, so a tag is locked from the forge, never from a tree a local checkout left in the cache),
then commit both.

## Release checks

pot's grants and state outlive any one release, and a root must be able to move back. Before a release:

1. **The golden grant test, against graft v2.21.0.** `tests/golden.json` is byte-identical to graft v2.21.0's
   `pot/tests/golden.json`, and `nix flake check` (`pot-golden`) passes against it. The same canonical items and
   digests mean every grant a person made under graft's pot still applies:

   ```
   git -C ../graft show v2.21.0:pot/tests/golden.json | cmp - tests/golden.json
   nix build .#checks.x86_64-linux.pot-golden
   ```

   A release that must change a digest is a new canonical version ([grants/1](../contracts/grants-1.md)), never an
   edit of the fixture.
2. **Rollback.** `tests/run.sh rollback` builds two roots with the same arguments, one from this checkout and one
   from graft v2.21.0 (`POT_ROLLBACK_FROM`, default `github:danielnaab/graft/v2.21.0`), on one grants file and one
   state folder in its work directory (never your own). This pot grants, runs and dispatches; graft's pot then runs
   with no grant asked again, lists this pot's runs (its `runs --json` checked against the runs/N its `version`
   names: runs/1 for graft's pot, runs/2 for pot since v0.10.0) and fetches them, and leaves the grants file unchanged; then this pot
   reads what graft's pot wrote. So reverting a root to graft's pot works ([CHANGELOG](../CHANGELOG.md)). For a
   later release, point `POT_ROLLBACK_FROM` at the previous pot release (`github:danielnaab/pot/v0.1.0`).
3. `nix flake check`, `nix flake check ./dev` and `tests/run.sh` pass.

## Release

1. Set `VERSION` in `core/pot.py` and add the CHANGELOG section `## vX.Y.Z - DATE` (`tests/run.sh dispatch`
   checks that `pot doctor` prints the CHANGELOG's latest). `pot init` pins `github:danielnaab/pot/vVERSION`.
2. Run the [release checks](#release-checks).
3. Tag it, annotated and signed: `git tag -s vX.Y.Z -m "pot vX.Y.Z"`. Never move a tag: a fix is the next patch.
4. Attach the release for hosts without Nix ([pot without Nix](reference/release.md), decided 2026-12-01): build
   `nix build .#pot-release` for each Linux system, sign each `.sha256` as the tag is signed
   (`ssh-keygen -Y sign -n file -f KEY pot-VERSION-SYSTEM.tar.gz.sha256`), and attach the `.tar.gz`, the `.sha256`
   and its `.sig` to the GitHub release `vX.Y.Z`. pot-action's callers pin the tarball's sha256.

Below 1.0, a contract may change in a new `0.y`, never in a patch; a reader changes first
([pot's contracts](../contracts/README.md#how-a-contract-changes)).

## Sources

- [flake.nix](../flake.nix): the outputs and checks
- [tests/run.sh](../tests/run.sh): the sections, `rollback`
- [tests/golden.py](../tests/golden.py): the golden grant test
- [core/pot.py](../core/pot.py): `VERSION`
