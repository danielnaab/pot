# Agent entrypoint

pot runs a command, such as a coding agent, in a sandbox whose reach each repository's kits ask for and a root
grants. Read [README.md](README.md), then [Concepts](docs/concepts.md). This file is for agents working on pot
itself.

## Orientation

- **Configuration:** [knowledge-base.yaml](knowledge-base.yaml): the docs' conventions are knowledge-base-kit's
  (v2.1.0), taken as a development input in [dev/flake.nix](dev/flake.nix), never as a dependency of pot's flake
- **Docs:** [guides](docs/guides/), [reference](docs/reference/pot.md), [decisions](docs/decisions.md),
  [development](docs/development.md) (layout, tests, release checks)
- **Code:** `core/` (Python), `lib/` (kitsFor), `nix/` (mkRoot, the home-manager module), `kits/` (agent kits)
- **Contracts:** [contracts/](contracts/README.md): what pot shares with producers and readers, each versioned

## Rules

1. **pot depends on nothing of tuteur's (or graft's).** Its flake never names them; it reads only bundles that its
   own `kitsFor` wrote, and git facts. A producer calls pot ([pot-lib/1](contracts/pot-lib-1.md)), never the reverse.
2. **Behaviour and docs change together.** A change to a command, argument, message or file format updates its
   reference page, and its contract when it touches one, in the same commit.
3. **Contracts change reader first,** and a new field is a new version ([How a contract changes](contracts/README.md#how-a-contract-changes)).
   `tests/golden.json` is never regenerated to make a check pass: a moved digest re-asks every grant.
4. Do not change `CHANGELOG.md` sections of released versions. pot's version is `VERSION` in `core/pot.py`, alone.
5. Test first for a change in behaviour: a failing case in `tests/run.sh` or `tests/test_*.py`, then the change.
6. **This repository is public.** Code, tests, docs, examples, commit messages and pull request bodies carry no
   private detail: no private repository, host, worktree or organisation names, no commit ids from private
   repositories. What a public tool of the same family documents may be named; anything specific to one
   installation belongs in that installation's own configuration.

## Verify

1. `nix flake check`: shellcheck, the unit tests, the golden grant test, roots and kits build.
2. `nix flake check ./dev`: the docs check. Run it from this checkout, never as `path:`, and `git add` new pages
   first.
3. `tests/run.sh` after a change to `core/`, `lib/`, `nix/` or `kits/`. It takes minutes; do not run two at once.
   Before a release, also `tests/run.sh rollback` ([Release checks](docs/development.md#release-checks)).
4. **The host gate.** Inside a sandbox, where bubblewrap can't create a user namespace, `tests/run.sh` ends "all
   passed" with the runs of its pot, pi, dispatch and sibling sections skipped ([Test](docs/development.md#test));
   on macOS the runs of pi, dispatch and sibling are skipped too. A sandboxed agent's green run does not cover
   dispatch, clones or retention: its report names the skipped sections and reasons from the fixtures, and
   `nix flake check`, `nix flake check ./dev` and `tests/run.sh`, run unsandboxed on a Linux host, pass before a
   pull request.
