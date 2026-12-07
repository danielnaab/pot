---
status: draft
---
# doctor/1: pot doctor, for other programs

`pot doctor --json`: what `pot doctor` checks on a host, as one JSON document, the same facts as its text. grove's
host report reads it (whether pot is on for the host, its root, the root's pot and its backend) instead of
parsing the text or reading Nix profiles.

| | |
|---|---|
| Version | 1: the `version` of `pot doctor --json` |
| Producer | `pot doctor --json`, on the host |
| Reader | grove (`grove here --report`), any program that asks a host about its pot |
| Owner | pot |
| Schema | [doctor-1.schema.json](doctor-1.schema.json) (JSON Schema 2020-12) |
| Fixtures | [fixtures/doctor-1/](fixtures/doctor-1/) |

## Shape

```
pot doctor --json
```

One JSON object, on stdout. Each row of the text is an object here with the row's `text` (as the text prints it,
for people: its wording may change within a version) and `marked` (the row starts `!`); a reader acts on the other
fields.

| Field | Value |
|---|---|
| `version` | `1` |
| `pot` | pot's version (`VERSION`): the pot this root was built with |
| `root` | `{ name, manifest }`: the root's name (`home-manager` for `programs.pot`'s root) and its manifest, an absolute path (a store path for a built root) |
| `machine` | this host's short hostname, as the grants file's `machines` names it |
| `active` | pot is on for this host: its launcher (`~/.config/pot/launcher`) names this pot, so a kit command's wrapper runs through it |
| `ok` | no row is marked: `pot doctor` exits 0 when `true`, 1 when `false` |
| `backends` | every backend the root offers, the one `pot CMD` runs under first: `{ name, kind, engine, works, proves, lacks, resourceLimits, selected, error, text, marked }`. `works`: its probe proves guarantees; `selected`: the root selects it (its `defaultBackend`, or a context's `backend`), so a broken one is marked; `error`: why no run starts under it |
| `runsUnder` | `{ backend, why, context }`: the backend `pot CMD` runs under in the default context, and why; `null` when it selects none the root offers |
| `resources` | `{ scope, limits, text, marked }`: whether user systemd's scope works, and what runs without a terminal get (`MemoryMax=… TasksMax=…`), or `limits: null` |
| `grants` | `{ path, present, parses, kits, machineKits, tracked, text, marked }`: the grants file; `parses`, `kits` and `machineKits` are `null` when it is missing; `tracked` is `{ repo, committed }` when a git repository holds it |
| `bindings` | the root's bindings, `{ capability, selector, via, file, present, mode, fix, text, marked }`: a file by its absolute path, its presence and its mode (`"0600"`), never its contents; `fix` is what makes a marked one right (its `refresh` command, `chmod 600 PATH`). A binding whose source is a variable of the shell doctor runs in, not of the host (`git.fetch`'s ssh agent, `SSH_AUTH_SOCK`), is never marked: unset there, its `text` is a note naming the binding, and `ok` stays `true` |
| `instances` | `{ kit, instances, default, selects }` for each agent kit with instances; `selects` is the instance this shell's variables select (`null` for none, or a tie) |
| `workspace` | the repository around the current directory, `{ path, name, id, repoKit, scions, text, marked }` (`repoKit` its flake directory, `.` for the top, or `null`; `scions` `{ name, tag }`, `tag: null` unverified); `null` outside a repository |
| `state` | `{ path, runs, states, clones, clonesSize, maxSize, keepDays, overMaxSize, text, marked }`: pot's state folder, its runs (`states`: a count per [runs/2](runs-2.md#states) state) and its clones' size (bytes) against `clones.maxSize` |
| `launcher` | `{ path, present, target, thisPot, text, marked }` |

Paths are absolute (the text shortens them to `~`). Like the text, it reads no secret, and probes nothing beyond
what the text does: each backend's probe, the resource scope, the grants file, each binding file's mode, and,
inside a repository, its repo kit (cached).

The graft or tuteur release a host activated is not here: a home-manager generation's inputs are its own, and a
reader takes them from the generation (grove reads its configuration repository's pins), not through pot.

## Exit status

The text's: 0 when nothing is marked, 1 when a row is (`ok: false`); the document is printed either way. Inside a
run, 2 with `pot doctor runs on the host; inside a run, pot explain and pot why` on stderr, and nothing on stdout.
pot doctor never exits 125, pot's own refusal of a run.

## Fixtures

`on.json` is a host whose pot is on (`programs.pot`'s root, its launcher naming it, a tracked grants file, a
workspace with submodule kits) and nothing is marked, though its shell has no ssh agent (the `git.fetch` binding's row a note); `off.json` a root whose launcher is missing, with no grants
file and a binding file missing (marked). `invalid/` holds documents the schema refuses: one without `ok`, a
`version` 2, and a binding with its file's contents. pot's tests hold pot to them: `tests/run.sh contracts`
validates the fixtures, and `tests/run.sh dispatch` validates what `pot doctor --json` really prints, beside the
text's checks; [tests/test_doctor.py](../tests/test_doctor.py) checks its facts against a scratch root.

## Compatibility

- **Values are added, never fields,** within version 1: a new backend kind, a guarantee, a capability, a run state
  in `state.states`. A reader takes a value it does not know as one it does not act on.
- **`text` is for people.** Its wording follows `pot doctor`'s text, which may change in any release.
- A new field, or a changed meaning, is doctor/2.

## Sources

- [core/pot.py](../core/pot.py): `doctor`
- [tests/test_doctor.py](../tests/test_doctor.py): the facts, against a scratch root
- [tests/run.sh](../tests/run.sh): the `contracts` section, and `pot doctor` in the `dispatch` section
- [pot's reference: pot doctor](../docs/reference/pot.md#pot-doctor)
- grove's design (potting-shed, `2026-11-19-grove-design`): the ask, "pot on or off and its root"
