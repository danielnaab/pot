# pot-action (draft)

A GitHub Actions composite action that runs one pot command on a hosted runner with no Nix: pot phase 2, plan
step 8. Its home is its own repository, `danielnaab/pot-action`; this copy stays in step with it, beside the
release it installs ([pot without Nix](../../docs/reference/release.md)).

The caller names only the command and the variables. What the run may reach is the repository's exported root
(a root's `passthru.export`), built where Nix is and fetched before this step with its closure image (a file
artifact), never the workflow's:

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
      # the exported root (.pot/root) and its closure image (.pot/image.tar), from the release job where Nix is
      - uses: actions/download-artifact@v4
        with:
          name: pot-root
          path: .pot
      - uses: danielnaab/pot-action@v0
        with:
          pot-version: 0.10.0
          pot-sha256: db0ebd5e48ab1fce188a6c87a9c157124053caa8dd01249bbe9324f69650bf19
          command: |
            triage
          variables: |
            CLAUDE_CODE_OAUTH_TOKEN=${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
```

## What it does

1. **Install pot** (`install.sh`): downloads `pot-VERSION-SYSTEM.tar.gz` from the pot release (or `pot-url`), checks
   it against the caller's `pot-sha256` (never the release's own `.sha256`), unpacks it under `$RUNNER_TEMP`, and
   checks for `python3` 3.11 or later and `git`.
2. **Load the closure image** from the file `image` names (`docker load`; no registry). pot checks the loaded
   image against the root's pin (its layers, no configuration, and under podman its ID) before every run.
3. **Run pot** (`run.sh`): the `variables` become variables of pot's process only (no `$GITHUB_ENV`, so no later
   step sees a secret), through a 0600 file in `$RUNNER_TEMP` removed once read; names are checked and `PATH`,
   `HOME` and `POT_*` refused. The `command` lines become pot's arguments one for one, with no shell splitting or
   expansion. The engine and git are resolved to absolute paths once and handed to pot (`POT_ENGINE_PROGRAM`,
   `POT_GIT_PROGRAM`), which never looks one up on `PATH`.

Every input reaches a script through `env:`, never by `${{ }}` in the script's text.

**docker is the default engine.** ubuntu-24.04's rootless podman 4.9.3 refused the runroot pot's tests give it
("longer than 50 characters", pot's CI, 2026-11), and bubblewrap can't run there (unprivileged user namespaces
are blocked).

## What is unverified

- **No GitHub run.** The composite wiring (`$GITHUB_ACTION_PATH`, `$GITHUB_OUTPUT`, the inputs' `env:`) is untested
  on GitHub.
- **The release asset.** v0.9.0 is the first pot release to attach `pot-release`; the example's `pot-sha256` is
  v0.10.0's `pot-0.10.0-x86_64-linux.tar.gz`, checked against the release's signed `.sha256` once it is attached.
- **`pot dispatch`** under the closure image is exercised on a workstation only (2026-12-03, [pot without
  Nix](../../docs/reference/release.md#exercised-end-to-end)); it needs an export built with this release or later
  (its `runGit`).
- **docker on the runner** gives the runner user root through the docker group; pot's container backend treats the
  engine as trusted, as it does on a host.

Exercised (2026-12-01) on a workstation: the release's `bin/pot --root EXPORT hello` with no `nix` on `PATH`, under
docker and rootless podman ([pot without Nix](../../docs/reference/release.md#exercised-end-to-end)). Before that, in
`python:3.12-alpine` with git added, no Nix: `install.sh` against the 0.8.0 tarball (a wrong sha256 refused, the
right one unpacked); `run.sh` with a stub `bin/pot`: the arguments arrived one for one (`triage *` unexpanded), a
value with spaces, quotes and `$(…)` arrived byte for byte and ran nothing, both files were removed, and bad names
(`PATH`, `1X`, `POT_POLICY`, a line with no `=`) were refused. `shellcheck -s sh` passes on both scripts.

A variable's value can't hold a newline (one per line).
