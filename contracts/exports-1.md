---
status: draft
---
# exports/1: a repository's recipes, for programs that cannot evaluate Nix

Every recipe a repository's kits declare, with its typed params and the fact it produces, as one committed JSON
document. It is a copy of the Nix kits, made for readers that may not evaluate Nix: grove learns from it which
repositories have a gate (`check.unrun`) and, later, what form a recipe's params need. It is not configuration:
nobody edits it, and the repository's check fails when it differs from what the kits generate.

| | |
|---|---|
| Version | 1: the `contract` field, `"exports/1"` |
| Producer | [kitsFor](pot-lib-1.md), as the bundle's `exports.facts.json` and `passthru.exportsFacts` (a string, so evaluation alone); a producer of the bundle copies it into the repository and compares it, as it does `kits.just` |
| Reader | grove, any program that shows or starts a repository's recipes without Nix |
| Owner | pot |
| Schema | [exports-1.schema.json](exports-1.schema.json) (JSON Schema 2020-12) |
| Fixtures | [fixtures/exports-1/](fixtures/exports-1/) |

## Where

`exports.facts.json` beside `kits.just`, wherever the bundle's producer writes `kits.just` (tuteur: the patterns
folder, such as `nix/workspace/.patterns/`), and only where it writes `kits.just`. The name ends in `.facts.json` so
that readers find it by name alone, anywhere in the tree. A repository whose kits declare no recipe has no file; `pot exports --json` there prints the document with
`"exports": []`.

## Shape

```json
{
  "contract": "exports/1",
  "producer": { "tool": "pot", "version": "X.Y.Z" },
  "exports": [ EXPORT, ... ]
}
```

- **`producer`**: informational, never trusted. A file that differs only in `producer.version` is current, so a pot
  release alone does not rewrite it.
- **`exports`**: one entry per recipe the bundle's kits declare; a producer's own recipes in `kits.just` are not
  exports. Sorted by `name`. Names are unique, as in `kits.just`.
- No timestamp, no store path and no commit: regenerating unchanged kits gives the same bytes (sorted keys, two-space
  indent, a trailing newline). Its subject is the commit that holds it.

### An export

| field | type | meaning |
|---|---|---|
| `name` | string | the recipe's name, `[A-Za-z][A-Za-z0-9_-]*` ([kit/1: Recipes](kit-1.md#recipes)) |
| `description` | string or null | the recipe's `description`; null for the string form, or an attrs form with none |
| `kit` | string | the kit that declares it: `self` or `scions.<name>` |
| `command` | string | the kit command the recipe runs (the first word of `run`), for display only |
| `params` | list of PARAM | its typed params, sorted by `name`; `[]` for none |
| `produces` | string or null | the contract pot writes when the recipe ends (`"check/1"`), or null |

The recipe's other literal words are not here. A reader never builds a command from this document: it asks pot to
start the export by name (`pot dispatch --recipe NAME --params JSON`), and pot checks the name and the values against
the kits themselves.

### A param

| field | type | meaning |
|---|---|---|
| `name` | string | `[a-z][a-z0-9_]*` |
| `type` | string | one of `string`, `bool`, `int`, `date`, `path`, `enum`, `set` |
| `description` | string or null | |
| `required` | boolean | |
| `default` | a value of `type`, or null | |
| `pattern` | string or null | for `string` and `path`: a regular expression matched against the whole value (Python's `re.fullmatch`), never a search |
| `options` | list of strings or null | for `enum` and `set` |
| `flag` | string or null | the flag pot emits before the value (`bool`: the flag alone). A `string` or `path` flag param with no `pattern` refuses a value that starts with `-`, which a program could read as an option: a `pattern` that matches it allows it |
| `position` | integer or null | a positional's place, after a `--` pot inserts; exactly one of `flag` and `position` is set |

Every field is always present.

## Fixtures

`gate.json`: a repo kit's gate that produces `check/1`, and a submodule kit's recipe with params. `none.json`: kits
with recipes but none that produces a fact. `invalid/` holds documents the schema refuses: an export with both
`flag` and `position` on a param, an unknown `produces`, and an export that carries its command line.
`tests/run.sh contracts` validates them.

## Compatibility

- **Values are added, never fields,** within version 1: a param `type`, a contract in `produces`. A reader takes an
  export whose `produces` or param type it does not know as one it shows but does not start.
- A new field, or a changed meaning, is `exports/2`.

## Sources

- The repository facts design, step 2 (potting-shed, `2026-12-24-commit-facts/design.md`): why a generated
  document and not a config file
- [kit/1: Recipes](kit-1.md#recipes), [pot-kits/1](pot-kits-1.md): `kits.just`, whose kit recipes this mirrors
- The ecosystem exports design (potting-shed, `2026-11-23-ecosystem-exports`): kit 1.3's `params` and their closed
  type set
- [core/compose.py](../core/compose.py): `exports_doc`, `exports_text`; [lib/kits-for.nix](../lib/kits-for.nix):
  `exportsFacts`, the same bytes at evaluation
