---
status: draft
---
# check/1: a gate's result for a tree, as a git note

When a recipe that `produces = "check/1"` ends, pot's host side writes one line into a git note on the tree of
the commit the run checked: whether the gate passed on that tree, which run says so, and on which host. A program
that shows a repository's state (grove) reads the notes instead of a CI service or pot's per-host run log, and
sees the same result on every machine the notes reach.

| | |
|---|---|
| Version | 1: the `contract` field, `"check/1"`, and the notes ref's suffix `check-1` |
| Producer | pot's host side, at the end of a run of a recipe that `produces = "check/1"` (kit 1.3), since 0.15.0 |
| Reader | grove (`check.failed`, `check.unrun`), any program that reads git notes |
| Owner | pot |
| Schema | [check-1.schema.json](check-1.schema.json) (JSON Schema 2020-12): one line |
| Fixtures | [fixtures/check-1/](fixtures/check-1/) |

## Where

The note on the checked commit's **tree** (`COMMIT^{tree}`) in `refs/notes/facts/check-1`, one of the repository
facts notes refs (`refs/notes/facts/<name>-<major>`). The note is JSON Lines: one object per line, each line ending in
`\n`, one line per run. The subject is the annotated tree; no line names it, or the commit.

**Why the tree.** A gate's result depends on the files alone: submodules are gitlinks in the tree, and the tools are
pinned by the tree's flake lock. A merge, squash or rebase makes a new commit, but when its tree is the one that was
checked (an up-to-date branch merged), the result still holds, and a reader of the default branch's head finds it
with `git notes --ref refs/notes/facts/check-1 show HEAD^{tree}`. A changed tree needs a new run. Daniel,
2026-12-24.

pot writes the note locally and never pushes it. grove shows local notes the remote lacks as an item whose step
pushes `refs/notes/facts/*`, confirmed by the person. A reader fetches them into
`refs/notes/remotes/<remote>/facts/*` and reads its local and remote refs together, so a fetch never overwrites a
line that has not been pushed.

## When pot writes a line

Only for a result that is a fact about the tree:

- the run's workspace is clean when the run starts (no change to a tracked file, no untracked file that is not
  ignored, submodules included), every gitlink of the tree has its submodule checked out at its commit, and `HEAD`
  is the same commit when the run ends. A `pot dispatch` run's clone holds no change at its base, but it checks out
  only the submodules initialised in the repository's main git dir (nested ones at any depth since 0.15.1, each from
  its parent's module directory): a submodule with no checkout in the clone (one never initialised in the
  repository's main git dir, including one initialised only in a linked worktree, one whose gitlink commit its
  module directory lacks, or one left out for a `.gitmodules` name that is another's module directory, nested ones
  included) refuses the line, as does a run that moved `HEAD`. Before 0.15.1
  the clone checked out the first level only, so a repository with nested submodules got no check/1 line;
- the run ended with an `exit` event in [runs/2](runs-2.md), its command started, and nothing interrupted it: pot
  passed it no hang-up or `SIGTERM` (a closed pane is not a verdict), and no ^C (`SIGINT`) ended it.

A line is a verdict on the tree, so **when in doubt pot writes no line and logs why.** The run is logged as usual,
and runs/2's `after` event, logged after pot's attempt, gains `no_fact`:

| `no_fact` | when |
|---|---|
| `dirty` | the workspace was not clean at the start (never a clone's) |
| `interrupted` | pot passed the run a hang-up or `SIGTERM`, or a ^C ended it: pot got `SIGINT`, or the command ended of `SIGHUP`, `SIGINT`, `SIGQUIT`, `SIGKILL` (an OOM kill too) or `SIGTERM` (129, 130, 131, 137, 143): a killed command is no verdict. At a terminal the run is its own foreground group, so the command gets the ^C, not pot: a command that catches it and exits with another status is read as its own exit |
| `not started` | the backend failed before it started the sandbox, or the command could not be run (126, 127) |
| `submodules missing` | a submodule with no checkout in the clone, at any depth (one never initialised in the repository's main git dir, including one initialised only in a linked worktree, one whose gitlink commit its module directory lacks, or one left out for its name; before 0.15.1, any nested one), or a tree pot could not list |
| `head unknown` | the backend cannot report the clone's `HEAD` when the run ends |
| `head moved` | the clone's `HEAD` is not the base when the run ends |
| `write failed` | pot could not write the note (it also says why on stderr; since 0.15.1 also whenever the run's staging failed, `fetch_failed` in its `after` event, so what it left is not known), or the run's `after` was completed later by a reader (pot writes a note only at the run's own end) |

A `lost` or `stopped` run writes nothing.

**What each backend can tell.** Only bubblewrap passes a hang-up or `SIGTERM` on to the command; under another
backend pot ends at once and the run is `lost`. Bubblewrap, Seatbelt and the container backend write the run's status
only once they ran the sandbox (bwrap, sandbox-exec, the container engine), so pot tells a failure before that apart
(`not started`): the container's refusals before its engine runs among them, and the engine's own failure, its
exit 125 (podman's and docker's for an error of the engine). A failure inside the sandbox or the engine's run, before
the command's exec, with another status, is recorded as the command's exit (a `fail`). Bubblewrap, Seatbelt and the container stage the clone's `HEAD`
whatever it is. msb's bundle (`HEAD --branches --not BASE`) leaves `HEAD` out when the base holds it, so pot cannot
tell `HEAD` at the base from `HEAD` moved back onto an older commit: under msb, until it reports the clone's `HEAD`,
pot writes no line (`head unknown`). Daniel, 2026-12-24.

## How pot writes it

The run never touches the notes ref: host code writes it after the run's `exit` is logged.

- **Append only.** The new note is the old note's bytes plus one line. A note is never rewritten, so two hosts' notes
  join with `git notes merge -s cat_sort_uniq` without a conflict.
- **Signed.** `git notes` cannot sign, so pot builds the notes commit itself: the note blob, the notes tree with git's
  fan-out, a commit signed as the host signs its commits (`commit-tree -S` when the repository's `commit.gpgsign` is
  true, with its `user.signingkey` and `gpg.format`; unsigned otherwise), then `update-ref` with the old value. When
  another writer moved the ref first, or holds its lock, pot reads it again and appends again, backing off, and stops
  after 10 attempts (`write failed`). Each git call gets no stdin and ends after 120 seconds. The commit carries the
  host's identity as its commits do (`user.name` and `user.email`, or `GIT_AUTHOR_*` and `GIT_COMMITTER_*`), and
  replace refs (`refs/replace/*`) never decide which tree the note annotates. The notes commit's message is
  `check/1: EXPORT on tree SHORT of COMMIT-SHORT (pass|fail), run RUN on HOST`: the commit is in the message
for people only.

## Shape

One line:

```json
{"contract":"check/1","producer":{"tool":"pot","version":"0.15.0"},"export":"gate","kit":"self","params_digest":"sha256-RBNvo1WzZ4oRRq0W9+hknpT7T8If536DEMBg9hyq/4o=","host":"platform-vm","run":"7c1e","outcome":"pass","exit":0,"started_at":"2026-12-24T10:02:11Z","ended_at":"2026-12-24T10:03:40Z"}
```

| field | type | meaning |
|---|---|---|
| `contract` | `"check/1"` | |
| `producer` | `{ tool, version }` | `pot` and its version; informational, never trusted |
| `export` | string | the recipe's name, as [exports/1](exports-1.md) lists it |
| `kit` | string | the kit that holds the recipe: `self` (the repo kit) or `scions.<name>`, as [pot-kits/1](pot-kits-1.md) names them |
| `params_digest` | string | the params the run was given ([below](#params-digest)) |
| `host` | string | the host's short hostname, as `pot doctor`'s `machine` |
| `run` | string | the run's id in that host's run log (four hex digits, as [runs/2](runs-2.md)); `host` and `run` together name the run |
| `outcome` | `"pass"` or `"fail"` | `pass` exactly when `exit` is 0 |
| `exit` | integer | the run's exit status, as runs/2's `exit` event records it |
| `started_at`, `ended_at` | string | UTC, `YYYY-MM-DDTHH:MM:SSZ`: the run's `start` and `exit` times |

There is no `not run` value. A tree with no line for an export has not been checked, and a reader says so.

A time is allowed in a note line, unlike in a committed facts document: a note is an event beside the tree, and
writing it never changes the tree or a commit.

### Params digest

`sha256-` and the base64 of the SHA-256 of the params' canonical JSON: an object of the values the run was given
after defaults, keys sorted, no whitespace, UTF-8. A recipe with no params has the digest of `{}`,
`sha256-RBNvo1WzZ4oRRq0W9+hknpT7T8If536DEMBg9hyq/4o=`. runs/2's `start` event carries the same value as
`params_digest`.

## Reading

- **Several lines are several runs.** A reader that wants one answer for (tree, `export`, `params_digest`) takes
  the line with the latest `ended_at`, and may show the others (a fail on one host after a pass on another).
- **A line that does not validate** is reported as invalid and gives no result; the note's other lines still count.
- **The facts are the host's own.** Every field is what pot's host side observed; nothing comes from the run.
  Provenance is the signed notes commit and the run in `host`'s log, not the line's `producer`.
- A commit's result is its tree's: two commits with one tree share it. pot never writes a note on a commit
  object.

## Fixtures

`pass.jsonl` is a note with one passing run; `hosts.jsonl` a note with a pass on one host and a later fail on
another; `params.jsonl` a run of a recipe with params. `invalid/` holds lines the schema refuses: `pass` with a
non-zero exit, a line that names its commit, and a `not run` outcome. `tests/run.sh contracts` validates them.

## Compatibility

- **Values are added, never fields,** within version 1. A reader takes a value it does not know (a new `kit` form) as
  one it does not act on.
- A new field, or a changed meaning, is `check/2`, in its own notes ref (`refs/notes/facts/check-2`).

## Sources

- The repository facts design, step 2 (potting-shed, `2026-12-24-commit-facts/design.md`): the decisions this
  contract follows
- [runs/2](runs-2.md): run ids, the `exit` event, `lost`
- [core/facts.py](../core/facts.py): `check_line`, `write_check`; [core/pot.py](../core/pot.py): `check_fact`,
  `recipe_start_keys`, `interrupted_run`
- `git notes -h`, git 2.56.0: no signing option
