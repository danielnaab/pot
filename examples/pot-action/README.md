# pot-action (draft)

A GitHub Actions composite action that runs one pot command on a hosted runner with no Nix: pot phase 2, plan
step 8. Its intended home is its own repository, `danielnaab/pot-action` (not created); until then the draft lives
here, beside the release it installs ([pot without Nix](../../docs/reference/release.md)).

The caller names only the command and the variables. What the run may reach is the repository's exported root,
built where Nix is and committed or fetched before this step, never the workflow's:

```yaml
jobs:
  triage:
    runs-on: ubuntu-24.04
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@v4
        with:
          persist-credentials: false
      - uses: danielnaab/pot-action@v0
        with:
          pot-version: 0.9.0
          pot-sha256: 0000000000000000000000000000000000000000000000000000000000000000
          command: |
            dispatch
            --recipe
            triage
          variables: |
            CLAUDE_CODE_OAUTH_TOKEN=${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
```

## What it does

1. **Install pot** (`install.sh`): downloads `pot-VERSION-SYSTEM.tar.gz` from the pot release (or `pot-url`), checks
   it against the caller's `pot-sha256` (never the release's own `.sha256`), unpacks it under `$RUNNER_TEMP`, and
   checks for `python3` 3.11 or later and `git`.
2. **Fetch the closure image**: pulls the image `ROOT/image` names, which must be pinned by digest.
3. **Run pot** (`run.sh`): the `variables` become variables of pot's process only (no `$GITHUB_ENV`, so no later
   step sees a secret), through a 0600 file in `$RUNNER_TEMP` removed once read; names are checked and `PATH`,
   `HOME` and `POT_*` refused. The `command` lines become pot's arguments one for one, with no shell splitting or
   expansion. The engine is resolved to an absolute path once and handed to pot, which never looks one up on `PATH`.

Every input reaches a script through `env:`, never by `${{ }}` in the script's text.

**docker is the default engine.** ubuntu-24.04's rootless podman 4.9.3 refused the runroot pot's tests give it
("longer than 50 characters", pot's CI, 2026-11), and bubblewrap can't run there (unprivileged user namespaces
are blocked).

## What is unverified

- **No GitHub run.** There is no repository to run it from, so the composite wiring (`$GITHUB_ACTION_PATH`,
  `$GITHUB_OUTPUT`, the inputs' `env:`) is untested on GitHub.
- **The run itself.** The release has no `bin/pot` yet, and there is no exported root or closure image
  ([What is next](../../docs/reference/release.md#what-is-next)): `run.sh` stops with a message saying so. The
  interface it assumes (`bin/pot --root ROOT`, `ROOT/image`, `POT_ENGINE_PROGRAM`) is a proposal for that slice.
- **The release asset.** pot's releases do not attach `pot-release` yet, so the default URL does not exist.
- **docker on the runner** gives the runner user root through the docker group; pot's container backend treats the
  engine as trusted, as it does on a host.

Exercised (2026-12-01) in `python:3.12-alpine` with git added, no Nix: `install.sh` against the 0.8.0 tarball from
`nix build .#pot-release` (a wrong sha256 refused, the right one unpacked); the image step with a stub `docker`;
`run.sh` stopping without `bin/pot`, and with a stub `bin/pot`: the arguments arrived one for one (`triage *`
unexpanded), a value with spaces, quotes and `$(…)` arrived byte for byte and ran nothing, both files were removed,
and bad names (`PATH`, `1X`, `POT_POLICY`, a line with no `=`) were refused. `shellcheck -s sh` passes on both
scripts.

A variable's value can't hold a newline (one per line).
