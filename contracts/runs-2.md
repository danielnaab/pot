---
status: draft
---
# runs/2: runs, for other programs

A run's record and its log, as pot reads them back. `pot runs` lists runs and follows one, and `pot review` uses the
same records for the runs that need a person. grove, meeting-kit's agent jobs and other programs read this contract instead
of pot's state folder.

| | |
|---|---|
| Version | 2 (since 0.10.0): the `version` of `pot runs --json` |
| Producer | pot, which writes each run's log on the host |
| Reader | `pot runs` and `pot review`; grove, meeting-kit's agent jobs |
| Owner | pot |
| Schema | [runs-2.schema.json](runs-2.schema.json): `pot runs --json`, `pot runs ID --json`, `pot review --json`; [runs-2.event.schema.json](runs-2.event.schema.json): one line of `log.jsonl` (JSON Schema 2020-12) |
| Fixtures | [fixtures/runs-2/](fixtures/runs-2/) |

## Shape

```
pot runs [ID] [--json] [--follow] [--all]
```

### The run log

Each run's log, `log.jsonl`, is written by the host, one JSON object per line, and hidden from every run. **A record
is computed from the log alone:** there is no second record file, so a record always agrees with its events.

Every event has `ev` and `by`:

| `by` | Meaning |
|---|---|
| `host` | a fact the host observed |
| `parent` | v2.18.0 to v2.19.2: written by a nested parent's in-run pot. Not written since v2.20.0, and not read. |
| `run` | a claim the run reported: data, never evidence |

| `ev` | When | Keys |
|---|---|---|
| `start` | the run starts (also `pot host`: since v2.21.0 with `mode` `none` and `pid`, `pidStart`, `boot`) | `run`, `context`, `backend`, `argv`, `kits`, `invoker`, `time`; `mode`, `workspace`, `command`, `pid`, `boot`, `pidStart`, `pane`, `detached`, `parent`, `oneRun`, in clone mode `clone` (`{ base, branch, path, nested }`), and for a sibling (since v2.20.0) `caller` (the id of the run that asked) and `depth` (1 for a sibling of a top-level run); since 0.3.0 `resources`, policy.json's `backend.resources`: `{ limits }`, or `{ limits: null, why }`; since 0.15.0, for `pot dispatch --recipe`, `export` (the recipe's name) and `params_digest` ([check/1](check-1.md#params-digest)), and for a recipe that produces a contract `produces` (`"check/1"`) and `subject` (`{ commit, tree }`, the base's full ids); since 0.10.0 `rexBlock` (`pot host` too), the id of the Rex pane pot was started from (its `REX_BLOCK`), or `null` outside Rex and under tmux: where to look for the run, not evidence of who started it. Each of `kits` is `{ id, grant }` (`grant` a status word: `match`, `none`, …); since 0.6.0 a kit whose grant held by [release moves](../docs/reference/pot.md#release-moves) also has `accepted`, a list of `{ input` or `submodule, url, commit, tag, signer }`; since 0.8.0 an [edge move](../docs/reference/pot.md#edge-moves) in it has `branch` in place of `tag` |
| `thread` | since 0.10.0, right after `start`, by `run`: the thread the run claims, when pot's environment named one | `thread` (`POT_THREAD`: a task record's path, or free text, one line of at most 512 bytes; pot reads nothing from it; `null` when only `external` is known), `external` (another tool's id of the same work: `{ axel }`, from `AXEL_THREAD`), `time` |
| `stop` | pot refused to start the run with exit 125 | `reason` (`grant` or `guarantee`), `kits` (each `{ id, status, digest, source }`: what was wanted), `fix` (such as `pot grant flexion-assistant`), `text` (the 125 lines), `workspace`, `time` |
| `net` | a network decision | `host`, `port`, `verdict`, `count`, `bytes_out`; a request the proxy could not read is `{ "host": null, "port": null, "verdict": "malformed" }` |
| `cap`, `notfound` | in the shape; not written yet | |
| `exit` | the command ended | `status`, `time` |
| `after` | the host's look at what the run left | `commits`, `unsigned`, `touches_host_run`, `repo_kit_change`, `root_repo_change`, `base`; `signed` (since 0.17.0, a run with the `git.sign` binding: the full ids of the commits the host's relay signed for it, in order; then `unsigned` counts the `commits` whose id is not there); `sealed_left` (since v2.19.1: what the run left in its sealed folders, `{ path, type, size }`, discarded) and `hidden_blanked` (since v2.19.1: hidden tracked paths a new commit holds empty); in clone mode also `agent_config` (since v2.19.1: the proposed agent configuration its commits change, links' targets and scions' paths included), `refs` (the clone's branches that moved: `{ "main": "e91d2c7…" }`), `scions` (`{ "<path>": { "commits": [ … ], "tips": { "<ref>": "<commit>" } } }`; `tips` since the release after 0.11.1: each staged ref the run moved in that submodule, `refs/heads/…` or `refs/pot/head`, and its full commit id, which `--fetch` checks the staging still holds; optional, an older event has none), `uncommitted`, `size` (bytes), `gitlinks`, `new_git_metadata`, `root_attention` and, when the host's staging fetch failed, `fetch_failed` (for each ref that failed, git's first `error:` line, else its first line; since 0.15.1 a ref git rejects while exiting 0 gives its `fatal:` line, else its `warning: rejected` line, else `<ref>: not staged`; a scion's prefixed with its path), `refCommits` (`{ "<ref>": N }`, the commits of each moved ref); always `signs` (whether the host's git signs, which decides whether unsigned commits are shown); `recovered: true` when `pot runs` or `pot review` completed it after pot had ended; since 0.15.0, for a run whose `start` has `produces`, `no_fact` when pot wrote no note line: `interrupted`, `not started`, `submodules missing`, `head unknown`, `head moved` or `write failed` ([check/1](check-1.md#when-pot-writes-a-line); `dirty` is check/1's, never a clone's). pot attempts the note after the `exit` and before it logs `after`, so the event says why; an `after` a reader completed later (`recovered`) says `write failed`, since pot writes a note only at the run's own end |
| `after` (`pot host`) | since v2.21.0, when `pot host`'s command ran in a git checkout: what it left on the checkout's `HEAD` | `commits` (up to 200, 12 hex digits each, newest first), `more` (how many beyond 200, when there are), `unsigned`, `signs` (whether host git signs there), `base` (`HEAD` at the start), `signatures` (each `{ commit, status, signer, key, subject }`: `status` is git's `%G?`, `signer` the principal from `gpg.ssh.allowedSignersFile` or `null`, `key` its fingerprint or `null`, `subject` escaped, 120 characters); since 0.10.0 `fetched` (those of `commits` that a fetch brought during the run, by the remote-tracking reflogs; they stay in `commits` and `signatures`, and are left out of `unsigned`, `unknown_signers` and `bad`), `fetched_more` (fetched commits beyond the 200, when there are), `no_reflog` (the remote-tracking branches that moved with no reflog entry to say how: then nothing is told apart and `fetched` is absent), `unknown_signers` (`[ { key, commits } ]`, one per key: good signatures by a key the signers file doesn't list, `%G?` `U`) and `bad` (how many `B` or `R` signatures); each only when it has something |
| `fetch` | `pot review ID --fetch` | `refs` (`refs/remotes/pot-<id>/…`), `time` |
| `discard` | a clone was removed | `why`: `person` (`--discard`), `keepDays`, `maxSize`, or (since 0.16.0) `clean`, pot's own at the end of a read-only run that left nothing in its clone. `time`. `keepDays` and `maxSize` remove only a clone that was fetched, discarded, or has no commits: pot never removes unfetched commits on its own. |

The shapes of `start`, `net`, `cap`, `notfound`, `exit` and `after` are frozen (pot's design, Appendix A). The other
kinds, and the keys added to the frozen ones, are values that this version adds.

### States

Each record has one state:

| State | When |
|---|---|
| `running` | a `start`, no `exit` or `stop`, and its process alive: `pid` exists with the start time `pidStart`, on the boot `boot`. For a run started with `--detach`, the pid is the background pot's. |
| `exited` | an `exit`. Also a `start` whose process is gone with no `exit` (a crash, a reboot, `kill -9`): then `exit` is `null` and `lost` is `true`. A clone-mode run that was fetched or discarded is `exited` too, with `fetched` or `discarded` set. A `pot host` run, or a bubblewrap run that is not a sibling, whose pot is hung up or sent `SIGTERM` (a closed terminal pane) passes the signal on to the command and still writes `exit`, with the command's (or bwrap's) status, and its `after` event: such a run is not `lost`. Under another backend that pot ends at once, as before, and its run is `lost`. |
| `stopped` | a `stop`: exit 125, for a grant or a missing guarantee. The command never started; `stop.fix` says what unblocks it. When every kit it waited for now has a grant of that digest and source on this machine, `stop.grantedSince` is `true`: start it again. A `stop` written before v2.17.0's fix round (no `digest`) is never granted since. |
| `review` | clone mode, ended, with commits (its own or a submodule's), neither fetched nor discarded; or ended with a failed staging fetch (`fetch_failed`), which `keepDays` and `maxSize` never remove. |
| `pending` | reserved for a request waiting for approval (phase 3). Not written. |

When pot finds a clone-mode run that ended without its `after` event (its pot was killed), the next `pot runs` or
`pot review` that reads the run completes the host's look first, as the run's end does, records it with
`recovered: true`, then shows it: a clone with commits is `review`, as for any run that ended. One pot recovers a run at
a time (`runs/<id>/recover.lock`): another reader waits for it, up to 15 seconds, then reads the log again; while the
lock is still held, the record is `running` with `recovering: true`.

### The record

`pot runs ID --json` prints one record. `pot runs --json` prints `{ "version": 2, "runs": [ record, … ] }`.

```json
{ "version": 2, "id": "9b0e", "state": "review", "context": "dispatch", "mode": "clone",
  "command": { "name": "claude", "kit": "root:claude-code@flexion", "instance": "flexion",
               "typed": [ "claude@flexion", "-p", "migrate tasks to schema v3" ] },
  "argv": [ "claude", "-p", "migrate tasks to schema v3" ],
  "workspace": [ { "id": "repo:platform-vm:2222/daniel/flexion-assistant", "path": "/home/daniel/src/flexion-assistant", "name": "flexion-assistant" } ],
  "invoker": "person", "detached": true, "pane": null, "rexBlock": null,
  "thread": { "by": "run", "name": "notebook/tasks/2026-11/schema-v3.md", "external": { } },
  "parent": null, "children": [ ],
  "started": "2026-11-17T14:02:11", "ended": "2026-11-17T14:31:40", "exit": 0, "lost": false,
  "stop": null,
  "clone": { "base": "c9996c5…", "branch": "main", "commits": 3, "unsigned": 1, "refs": { "main": "e91d2c7…" },
             "uncommitted": 0, "size": 201326592, "fetched": null, "discarded": null, "keptUntil": "2026-12-01" },
  "attention": [ "1 unsigned", "host-run: justfile", "2 denied: registry.npmjs.org" ] }
```

| Field | Type | Meaning |
|---|---|---|
| `version` | number | `2` |
| `id` | string | the run's id, four hex digits |
| `state` | string | one of the [states](#states) |
| `context`, `mode` | strings | the context; `in-place`, `clone`, or `none` for `pot host` |
| `command` | object | `name`, the command kit's identity `kit` (or `null`), `instance` (or `null`), and `typed`, the command as the person typed it. Text shows `typed`. (A log from before the field: `command` is `null`.) |
| `argv` | list of strings | the command as pot started it: the kit's program and arguments |
| `workspace` | list | each repository's identity `id`, `path`, and `name`, the short name the startup line uses: the normalised origin's last path part, else the checkout's folder |
| `invoker` | string | `person` (at a terminal), `script`, or `run` for a sibling (a nested child until v2.19.2) |
| `via` | string, or absent | `"wrapper"` for a start through a [wrapper](pot-kits-1.md#shape) on the host (`pot run`), `"sibling"` for one a run asked for (since v2.20.0); `"dispatch"` was a nested dispatch (v2.18.0 to v2.19.2). Its `start` event has `via`, and `hook` when the command declares one. `pot runs` hides such runs that exited 0 unless `--all` |
| `detached` | boolean | started with `--detach` |
| `pane` | string or `null` | the tmux pane the run held |
| `rexBlock` | string or `null` | the id of the Rex pane pot was started from (the `start` event's), for `rex -b`; `null` outside Rex, under tmux, inside a run, and for a log from before 0.10.0. The pane may be gone, or hold something else by now |
| `thread` | object or `null` | the [thread](../docs/reference/pot.md#threads) the run claims (its `thread` event): `{ by, name, external }`. `by` is always `"run"`: data, never evidence. `name` is `POT_THREAD`'s text, or `null`; `external` holds other tools' ids of the same work (`{ "axel": … }`), or is `{ }` |
| `parent`, `children` | `null`; `[ ]` | since v2.20.0 always: a run starts no child inside it (decision 20). v2.18.0 to v2.19.2 listed nested children here, as `PARENT/CHILD`; their folders are not read any more. A sibling names the run that asked in its `start` event's `caller`. |
| `started`, `ended` | strings or `null` | local times |
| `exit`, `lost` | number or `null`; boolean | the exit status; whether pot ended without one |
| `killed` | `"caller"`, or absent | since v2.20.0: a sibling whose request went away before it started (its `exit` is 143). `"parent"` (v2.18.0 to v2.19.2) is not written any more |
| `stop` | object or `null` | for `stopped`: `{ reason, kits, fix, grantedSince }` |
| `recovering` | `true`, or absent | another pot is completing the run's staging (its `recover.lock`), still after a reader's 15-second wait, or the run's backend said its `after` is not final (exit 75: busy, or a recovery it can retry; no `after` event yet, and `pot runs ID` shows the backend's line): the state is `running` until a reader completes it, or `pot review ID --discard` |
| `commits` | list, or absent | since v2.21.0, a `pot host` run's (mode `none`) only: its `after` event's `signatures`, each `{ commit, status, signer, key, subject }` |
| `signed` | list of strings, or absent | since 0.17.0, a run with the `git.sign` binding only: the full ids (40 or 64 hex digits) of the commits the host's relay signed for it, in order. From its `after` event's `signed` once there is one; before that (the run alive, or its `after` not yet written), read live from the run folder's log, which the host writes, a line not yet whole left out. Absent for a run without the binding (so absent and `[ ]`, bound with nothing signed, differ) |
| `clone` | object or `null` | in clone mode: the `base` commit and `branch`, `commits` and `unsigned`, `submoduleCommits`, `nested` (the scions whose own submodules were not cloned), `fetchFailed` (the after event's `fetch_failed`, else `null`), the moved `refs`, `uncommitted` files left in the clone (for a run whose `start` names backend `msb`, left on the run's VM disk, which is discarded with the VM: counted, never kept), its `size`, when it was `fetched` or `discarded`, `keptUntil`, and, since v2.19.1, `agentConfig` (the after event's `agent_config`; `[ ]` when none) |
| `attention` | list of strings | what the host's look found, as `pot review` shows it: `N unsigned` (when the host signs, until fetched), `root: …` or `root changed`, `host-run: …`, `repo kit: …`, `gitlinks: …`, `N new git metadata paths`, `N denied: …`, `fetch failed: …`; since 0.10.0, for a `pot host` run, `N bad signatures` and `unknown signer KEY` (one per key), never for a fetched commit. Never a bare commit count. |

Every string from the run (`argv`, ref names) is JSON in `--json`, and escaped in text.

### --follow

- `pot runs ID --follow` prints the run's events as they are appended, until `exit`, `after` or `stop`, and exits
  with the run's status: 125 when it stopped, 1 when it was lost, else the command's. With `--json` it prints the log's own
  lines, verbatim.
- `pot runs --follow` prints the list, then one line for each change of any run's state, until interrupted.

Both read the logs again every half second.

### Inside a run

`pot runs` inside a run shows that run, from its policy (`id`, `state` (`running`), `context`, `mode` and
`workspace`; the other fields are `null`), alone. The host's logs stay hidden, its siblings' too.

## Schema and fixtures

- [runs-2.schema.json](runs-2.schema.json) is a list (`{ "version": 2, "runs": [ … ] }`) or one record. A record's
  fields are closed (`additionalProperties: false`): a new field is runs/3, but for the kind the contracts allow
  within a version, an optional field that a reader ignoring it could only run narrower for ([How a contract
  changes](README.md#how-a-contract-changes)): since 0.17.0, `signed` (a reader that ignores it credits no commit as
  host-signed). It accepts the records that this pot
  computes from older logs too (`command` without `typed`, or `null`; v2.18.0's `parent`, `via` and `killed`),
  since `pot runs --all` reads every log still in pot's state.
- [runs-2.event.schema.json](runs-2.event.schema.json) is one line of a run's log. Every event needs `ev` and `by`;
  each known kind's keys have their types, and the kinds and keys that this version may add are allowed.
- [fixtures/runs-2/](fixtures/runs-2/) holds five runs' logs (`<id>.log.jsonl`: a clone in review, since 0.17.0
  with two of its three commits signed by the host's relay (`signed`, in its `after` event and its record), a stop for a
  grant, a `pot host` run with its signatures, a sibling whose caller went away, and since 0.15.0 a gate's
  `pot dispatch --recipe` run that was interrupted, with its `export`, `params_digest`, `produces`, `subject` and
  `no_fact`), each run's record as pot computes it from that log (`<id>.record.json`), the list of the five (`list.json`), and a record as `pot runs --json`
  prints it inside a run (`inside-run.record.json`). Readers test against these.
- pot's tests hold pot to them: `tests/run.sh contracts` validates the fixtures and checks that each record is
  what `core/runs.py` computes from its log; the `pot`, `dispatch`, `sibling` and `pi` sections validate every
  log line their runs wrote, and `pot runs --json --all` and `pot runs ID --json`, against the schemas.
- The schemas describe what this release emits. A reader takes a value that it does not know as one it does not
  act on, and never rejects a newer pot's output with them.

## Compatibility

- **Values are added, never fields,** within version 2: new event kinds, new keys in an event, new `attention`
  strings. A reader ignores what it does not know, and treats a state it does not know as one it does not act on.
- **`by` decides trust.** Only `by: host` lines are evidence. `by: run` lines are claims (and v2.18.0 to v2.19.2's `by: parent` lines).
- **The state folder is not the contract.** A reader uses `pot runs --json`. The layout of `runs/<id>/` is pot's
  own, and may change in any release.

## From runs/1

| runs/1 | runs/2 |
|---|---|
| no field | `rexBlock`, `thread` |
| `clone.scionCommits` | `clone.submoduleCommits` |

Nothing else in a record changed. The log did not change: an `after` event keeps its key `scions`, since a pot reads
logs that older and newer pots wrote in the same state folder. pot prints one version, so a reader accepts 2 before
the host's pot is 0.10.0. A reader that takes `scionCommits // 0` with no look at `version` counts a run with only
submodule commits as one with none.

## Sources

- [core/runs.py](../core/runs.py): a record from a run's log, the states
- [tests/run.sh](../tests/run.sh): the `contracts` section, and `runs_valid`
- [core/pot.py](../core/pot.py): the run log, `pot runs`, `pot review`
- [pot's reference: State](../docs/reference/pot.md#state)
