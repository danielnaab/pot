---
status: working
---
# kit/1: one kit

| | |
|---|---|
| Version | 1.x: the field `version`, `"1.0"`, `"1.1"`, `"1.2"` or `"1.3"`. A missing `version` means `"1.0"`. |
| Producer | a provider (`kit` in tuteur's `tuteur.nix`, graft's `graft.nix`), a repository's own kit (tuteur's `perSystem.kit`), a root's `programs.pot.kits.<name>` and `repoKits."<origin>"` |
| Reader | pot: [kitsFor](pot-lib-1.md) when it writes a bundle, mkRoot when it builds a root, and pot at run start |
| Owner | pot |

A kit is what a repository or a root ships: tools, commands, limits and requests for reach. Its identity is not
part of it: pot establishes that from host facts ([Identity](#identity)).

## Shape

```nix
kit = {
  version = "1.3";                       # optional; "1.0" when missing
  # see
  tools = [ ];                           # packages on PATH
  env.set = { };
  files."~/.claude/settings.json" = { source = <store path>; mode = "fixed"; };   # fixed | seed | reassert
  # limits
  protect = [ ];
  # reach: literal requests, inert until granted
  requests = {
    read = [ ]; write = [ ]; socket = [ ];
    network = [ "api.anthropic.com" ];
    env = [ "WM_TOKEN" { name = "AWS_SESSION_TOKEN"; secret = true; } ];
    state = [ { name = "claude"; at = "~/.claude"; } ];
    capabilities = [ { name = "git.fetch"; remote = "origin"; } ];
    unsandboxed = false;
  };
  commands.<name> = { program; args; access; requests; description; settings; dirs; hook; };
  recipes.<name> = "<command> <args>";   # or, in 1.2, { run = "<command> <args>"; description = "…"; }
                                         # 1.3 adds params.<p> = { type; …; flag | position; } and produces
  agent = { markers; select; resume; hooks; };   # 1.1, a root's kit only
};
```

| Field | Since | Type | Meaning |
|---|---|---|---|
| `version` | 1.0 (v2.16.0 readers) | string | the minor the kit is written against |
| `tools` | 1.0 (v2.16.0 readers) | list of packages | On `PATH`. A repo kit's tools reach every run in its workspace; a submodule kit's do not. |
| `packages` | 1.0 | list of packages | `tools`' old name. Deprecated in v2.16.0. Since v2.17.0 kitsFor and mkRoot refuse it; pot still reads it in a bundle that an older graft built ([Compatibility](#compatibility)). |
| `env.set` | 1.0 | attrs of strings | Fixed values, for the kit's own commands. Names that pot owns are refused. |
| `files."<path>"` | 1.0 | `{ source; mode; keys; }` | A file in the run, at `~/…` or `/…`; `/…` needs the `root-files` guarantee. |
| `protect` | 1.0 | list of strings | Workspace paths, read-only inside: relative to the repository's top, or `**/NAME`. |
| `requests.<kind>` | 1.0 | per kind | Requests, inert until granted ([Requests](#requests)). |
| `commands.<name>` | 1.0 | attrs | A program the kit ships ([Commands](#commands)). |
| `recipes.<name>` | 1.0; attrs form 1.2; `params` and `produces` 1.3 | string, or `{ run; description; params; produces; }` | A just recipe that runs one of the kit's commands ([Recipes](#recipes)), generated into `kits.just`; in 1.3 with typed params for `pot dispatch --recipe NAME --params JSON` ([Params](#params)), and the fact it produces ([Produces](#produces)). |
| `agent` | 1.1 | attrs | How pot recognises an agent and its instances ([Agent kits](#agent-kits)). Only a root's kit may declare it. |

The `files` modes: `fixed`, bound read-only; `seed`, copied into state on first use, then the run's own; and
`reassert`, the listed `keys` copied in from `source` at each start.

### Requests

Requests are literal. A kit may compute them from its consumer's Nix arguments (`kitArgs`), never from a file in
the workspace at run time.

| Kind | Form | Class |
|---|---|---|
| `read` | a host path | ordinary |
| `network` | `"host"` (port 443), `"host:port"` | ordinary; a wildcard host is powerful |
| `env` | a name, or `{ name; secret = true; }` | ordinary |
| `state` | `{ name; at; shared; }` | ordinary; `shared = true` is powerful |
| `write`, `socket` | a host path | powerful |
| `unsandboxed` | a boolean | powerful |
| `capabilities` | `{ name; … }` | `status.relay` and `git.fetch` ordinary; `credential`, `mcp`, `nix`, `git.push`, `git.sign`, `ops.read` and `delegate` powerful |

Each request has one canonical string, which the [grants file](grants-1.md#canonical-requests) stores and digests.
`version`, `tools`, `recipes`, `agent`, `dirs` and `hook` are not requests: they change no canonical item and no digest.

### Commands

| Field | Since | Type | Meaning |
|---|---|---|---|
| `program` | 1.0 | a store path, or `{ host = "~/…"; }` | resolved on the host at each start |
| `args` | 1.0 | list of strings or store paths | put before the caller's arguments |
| `access` | 1.0 | `"read"` or `"write"` | can only narrow the context's |
| `requests` | 1.0 | as the kit's | the command's own reach |
| `description`, `settings` | 1.0 | string, attrs | shown by `pot explain` |
| `fixedDirs`, `realDirs`, `skillDirs`, `memory` | 1.0 only | `memory`: `{ at = "~/…"; host = "~/…"; }` | host folders the command sees; pot reads them as `dirs`. A 1.1 or 1.2 kit that gives one is refused: `… commands.NAME.fixedDirs is not a command field (kit 1.1: dirs)`. |
| `dirs` | 1.1 | attrs | host folders the command sees, read-only ([below](#dirs)) |
| `hook` | 1.2 | one of `pre-commit`, `commit-msg`, `prepare-commit-msg`, `pre-push`, `post-checkout`, `post-merge` | the git hook this command serves ([Hook commands](#hook-commands)) |

### Recipes

A recipe is data from which pot generates a just recipe; kits ship no hand-written `.just` files. The string form
(1.0) is `"<command> <args>"`; the attrs form (1.2) is `{ run = "<command> <args>"; description = "…"; }`. The first
word of `run` must be a command of the same kit, and the rest are literal words. pot checks this in every kit
version, when kitsFor builds, at run start, and inside the generated text itself (so `nix eval` refuses too):

- the name is `[A-Za-z][A-Za-z0-9_-]*`: `pot: FILE: recipes.N: a recipe's name is letters, digits, _ and -
  (starting with a letter)`;
- the words are `[A-Za-z0-9._/=:,@+%-]+`, one space apart: `pot: FILE: recipes.N: literal words only (letters,
  digits and . _ / = : , @ + % -, one space apart)`;
- the first word is one of the kit's commands: `pot: FILE: recipes.N: runs X, which is not one of this kit's
  commands (A, B)`;
- the attrs form in a 1.0 or 1.1 kit: `pot: FILE: recipes.N: { run; description; } (kit 1.2), or one line`;
- in a 1.2 kit, a field other than `run` and `description`: the same text; `params` or `produces` there:
  `pot: FILE: recipes.N.params is kit 1.3's (version = "1.3")` (and `recipes.N.produces is kit 1.3's …`);
- in a 1.3 kit, another field: `pot: FILE: recipes.N: { run; description; params; produces; } (kit 1.3), or one line`.

### Params

Kit 1.3 gives a recipe typed params, which `pot dispatch --recipe NAME --params JSON` checks and appends to the
recipe's words ([exports/1](exports-1.md) lists them for readers that do not evaluate Nix):

```nix
recipes.meeting-briefing = {
  run = "meeting-kit briefing"; description = "Brief one meeting";
  params.meeting = { type = "string"; pattern = "[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9-]+"; required = true; flag = "--meeting"; };
  params.dry_run = { type = "bool"; default = true; flag = "--dry-run"; description = "Print it, write nothing"; };
};
```

| Field | Type | Meaning |
|---|---|---|
| `type` | one of `string`, `bool`, `int`, `date`, `path`, `enum`, `set` | the closed type set: no free JSON |
| `description` | string or null | one line: no ASCII control character (C0, such as a newline or a tab, and DEL) |
| `required` | boolean, default false | a value must be given; never with a `default` |
| `default` | a value of `type`, or null | filled in when no value is given |
| `pattern` | string, for `string` and `path` | a regular expression **matched against the whole value** (Python's `re.fullmatch`), never a search: a value never widens what a recipe does, and an unanchored pattern would be a trap |
| `options` | list of distinct strings, for `enum` and `set` (needed there) | the values allowed, each without an ASCII control character |
| `flag` | `-X` or `--NAME` | pot emits the flag, then the value as its own word (`bool`: the flag alone, when true) |
| `position` | integer from 1 | a positional: pot inserts `--`, then the positionals by position; a `set` positional comes last |

Exactly one of `flag` and `position`. **Values never add reach:** a `path` is a word in the argv, never a binding,
and `params` change no canonical grant item and no digest, as `recipes` do not. A value is checked by its type: a
`string` or `path` is a string with no NUL that matches `pattern` when there is one, and a flag's with no `pattern`
does not start with `-` (a program may read `--evil` as an option: a pattern that allows it, such as `-.*`, decides
alone; a positional follows `--`, so it may); a `bool` is `true` or `false`; an
`int` an integer (not a boolean); a `date` a real `YYYY-MM-DD` date; an `enum` one of `options`; a `set` a list of
distinct `options`, which pot puts in the options' order.

**The argv** is a list, never a shell string: the recipe's words, then each flag param by name (`string`, `path`,
`int`, `date`, `enum`: the flag and the value; `bool`: the flag when true; `set`: the flag and a value for each value),
then, when a positional has a value, `--` and each positional by position (a `set`: one word per value).

pot refuses a malformed param where it checks recipes (kitsFor, the bundle's build, run start); P is the param:

- `pot: FILE: recipes.N.params: { NAME = { type; … }; }`
- `pot: FILE: recipes.N.params.P: a param's name is lowercase letters, digits and _ (starting with a letter)`
- `pot: FILE: recipes.N.params.P: { type; description; required; default; pattern; options; flag | position; }`
- `pot: FILE: recipes.N.params.P.type: one of string, bool, int, date, path, enum, set`
- `pot: FILE: recipes.N.params.P.description: one line of text`
- `pot: FILE: recipes.N.params.P.required: true or false`
- `pot: FILE: recipes.N.params.P: exactly one of flag and position`
- `pot: FILE: recipes.N.params.P.flag: -X or --NAME (letters, digits and -)`
- `pot: FILE: recipes.N.params.P.position: an integer from 1`
- `pot: FILE: recipes.N.params.P: a bool is a flag (position is for values)`
- `pot: FILE: recipes.N.params.P.pattern: for string and path`
- `pot: FILE: recipes.N.params.P.pattern: a regular expression, matched against the whole value`
- `pot: FILE: recipes.N.params.P.options: for enum and set`
- `pot: FILE: recipes.N.params.P.options: a list of distinct strings, at least one`
- `pot: FILE: recipes.N.params.P: required, or a default: not both`
- `pot: FILE: recipes.N.params.P.default: REASON`, REASON as for a value given (`an int`, `one of a, b`,
  `a value that starts with - (give a pattern that allows it)`, …)
- `pot: FILE: recipes.N.params: positions are 1 to K, each once`
- `pot: FILE: recipes.N.params.P: a set positional comes last` (it gives any number of words)
- `pot: FILE: recipes.N.params.P: an optional positional with no default comes last`
- `pot: FILE: recipes.N.params: two params give the flag F (P and Q)`
- `pot: FILE: recipes.N: a recipe with params has no -- in its run (pot inserts it before the positionals)`: a `--`
  in the words would end the options before the flag params pot appends

The values a dispatch is given are refused with exit 2, and nothing starts ([pot's reference](../docs/reference/pot.md#recipes)).

### Produces

`produces` names a contract that pot's host side writes when a `pot dispatch --recipe` run of the recipe ends. In
this release the one value is `"check/1"`: a line in a git note on the base commit's tree ([check/1](check-1.md)).
Another value: `pot: FILE: recipes.N.produces: "check/1", the one contract pot writes (or leave it out)`.

Kits 1.0 and 1.1 take the string form only. pot's kitsFor generates one file, `kits.just`, from every kit's recipes
([pot-kits/1](pot-kits-1.md#shape)), which the producer writes into the repository; before v2.18.0 it checked them
and generated nothing.

### Hook commands

`commands.<name>.hook` names the git hook that the command serves. The consumer's `.githooks/<hook>` execs the
command's wrapper, and `git commit` inside a run gets that command's own policy from the children table (since
v2.18.0; v2.17.x checks the field and does nothing with it). Another value:
`pot: FILE: commands.NAME.hook: one of pre-commit, commit-msg, prepare-commit-msg, pre-push, post-checkout,
post-merge`; in a 1.1 kit, `commands.NAME.hook is not a command field (…)`.

There is no field that runs a command unsandboxed: running kit code outside the sandbox stays a granted
`unsandboxed` request.

### dirs

```nix
commands.claude.dirs = {
  "~/.claude/skills"  = { from = "~/.claude-accounts/flexion/skills"; real = [ "synced" ]; };
  "~/.claude/plugins" = { from = "~/.claude-accounts/flexion/plugins"; real = true; };
  "~/.claude/projects/{workspace}/memory" = {
    mode = "mirror"; from = "~/.claude-accounts/flexion/projects/{workspace}/memory";
    copy = [ "MEMORY.md" ]; label = "memory";
  };
};
```

The key is a path in the run's `HOME` (`~/…`). Each entry is `{ from; mode; real; copy; label; }`:

| Field | Mode | Meaning |
|---|---|---|
| `from` | both | the host folder: `~/…`, `/…`, or `null` for an empty read-only folder. A folder the host lacks is an empty read-only one too. |
| `mode` | | `links` (the default) or `mirror` |
| `real` | `links` | the real entries of `from` to bind (a list of names), or `true` for all |
| `copy` | `mirror` | the files that are writable copies |
| `label` | `mirror` | one lowercase word, default `mirror`, that names the mirror in messages and its out folder |

- **`links`:** the run path is a read-only folder that pot builds in the run directory. Each host entry that is a
  link is there by its target, one level deep: a store path, or a path under the run's granted `read` requests. A
  real entry is there only when `real` names it. Others are left out: the startup line counts them, and
  `pot explain` names them.
- **`mirror`:** the host folder's files, read-only, file by file. Each file that `copy` names is a writable copy
  instead, copied in at each start. When the run ends, new files and changed copies are copied out to
  `<run dir>/<label>-out/<key>/`, for a person to review. Nothing is written back to the host. `{workspace}`, in
  the key and in `from`, stands for each workspace (the working directory and the repository's top), written as
  its absolute path with every character outside `[A-Za-z0-9]` as `-`. Only a mirror may use it.

The architecture named `mirror` a files mode. v2.16.0 makes it a `dirs` mode instead: a kit's `files` come from
the store, while a mirror is a host folder, as `links` is.

### Agent kits

```nix
agent = {
  markers = [ "CLAUDECODE" ];
  select.env = { CLAUDE_CONFIG_DIR = "~/.claude-accounts/flexion"; CLAUDE_CODE_USE_BEDROCK = "1"; };
  resume = { transcripts = "~/.claude/projects/**/*.jsonl"; args = [ "--resume" "{id}" ]; render = <program>; };
  hooks = [ "PreToolUse Bash|WebFetch (pot's --settings overlay; /hooks does not list it)" ];
};
```

Every field is optional. Only a root's kit may declare `agent`; anywhere else it is refused:
`pot: FILE: agent: only a root's kit may declare it (an agent kit is the root's)`.

| Field | Type | Meaning |
|---|---|---|
| `markers` | list of variable names | A caller with any of these set is an agent: `pot grant` refuses, and a stale grant exits 125 instead of prompting. pot's markers are a floor, `CODEX_SANDBOX` and `CLAUDECODE` (root data in pot's Nix, `baseAgentMarkers`, which no root removes), plus `POT`, the root kits' `markers` and the root's `agentMarkers` (default `[ ]`), which add to the floor. So `pot grant` refuses under Claude Code even in a root with no claude-code kit. |
| `select.env` | attrs of strings | How the caller's environment names this instance ([Instances](#instances)). |
| `resume.transcripts` | a glob in the run's `HOME` | where the agent writes its transcripts, under one of its `state` requests |
| `resume.args` | list of strings | the arguments that resume a session; `{id}` is the newest transcript's name without its suffix |
| `resume.render` | a program | prints a transcript file's text, for `pot host --resume` |
| `hooks` | list of strings | rows that `pot explain` shows as `hooks` |

### Instances

A root names each instance of an agent kit: `kits."claude-code@flexion" = …`, with the identity
`root:claude-code@flexion`. A run's instance is the first of:

1. `CMD@NAME` on the command line;
2. `--instance NAME`;
3. the caller's variables: an instance matches when its `agent.select.env` is not empty and every variable in it
   equals the caller's. A value that starts with `~` or `/` is a path, and both sides are compared after `~`
   expansion and `realpath`; other values are compared as exact strings, so `CLAUDE_CODE_USE_BEDROCK=true` does
   not match `"1"`. An unset variable never matches. **The most
   specific match wins:** the instance whose `select.env` names the most variables. A tie goes to the default
   when it is among the matches; otherwise pot stops and names them;
4. the kit's default: the root's `defaultInstance.<kit>`, or the only instance. mkRoot checks each
   `defaultInstance.<kit>` when it evaluates: `pot.lib.mkRoot: defaultInstance.KIT = "X": the root declares
   KIT@a, KIT@b`, or `pot.lib.mkRoot: defaultInstance.KIT: the root has no kit KIT@NAME (kits: …)`. The home-manager
   module names its own options: `programs.pot.defaultInstance.KIT = "X": programs.pot.kits declares KIT@a, …` and `programs.pot.defaultInstance.KIT: programs.pot.kits has no KIT@NAME`.

Each instance is granted on its own.

## Identity

pot decides who a kit is from facts it observes on the host. Nothing that a repository, a caller's environment or
a wrapper's arguments says is taken as fact. These forms are frozen:

| Kit | Identity | Established by |
|---|---|---|
| Root kit | `root:<name>[@<instance>]` | the root's store manifest. A workspace kit that claims a `root:` name is an error. |
| Submodule kit (a git submodule at a release tag) | `git:<url>` | `.gitmodules` at the workspace's `HEAD`, verified: the gitlink commit is a release tag (`vX.Y.Z`) at that URL, cached per URL and commit. An unverified kit is listed, and its grant does not apply. |
| Repo kit | `repo:<normalised origin>`; with no remote, `repo:<machine>:<git common dir>` | `git remote get-url origin`, so `insteadOf` applies |

The origin normalisation is frozen:

1. The scp form `[user@]host:path` becomes `ssh://host/path`.
2. The scheme, the user and any token are dropped.
3. The host is lowercased. The port is dropped only when it is the scheme's default (https 443, http 80, ssh 22,
   git 9418).
4. `//` is collapsed. A trailing `/`, then `.git`, then `/` is stripped.
5. The path is lowercased only on case-insensitive forges: github.com, gitlab.com, codeberg.org, bitbucket.org.
6. The query and fragment are dropped.

So `ssh://forgejo@platform-vm:2222/daniel/graft.git` is `repo:platform-vm:2222/daniel/graft`. Different ports stay
different identities. ssh host aliases are not resolved. Worktrees share their common directory, so they share an
identity.

## Compatibility

- **Reader first.** pot reads a minor before any producer writes it. pot 0.15.0 reads 1.3 (its kitsFor too); a producer
  writes 1.3 once the roots that read its kits are on 0.15.0 or later. v2.17.0 reads 1.2; a producer writes 1.2 from
  v2.18.0, once the roots that read its kits are on v2.17.0 or later. A kit that writes 1.1 needs roots on v2.16.0
  or later. The claude-code kit writes 1.1. A kit's `commands` (any minor) are wrapped once its consumer's
  producer calls a kitsFor from graft v2.18.0 or pot 0.1.0 on; under a root older than that, the wrappers run their programs unwrapped
  ([pot-kits/1](pot-kits-1.md#shape)).
- **A newer minor gets one refusal, checked before any other field:**
  `pot: FILE: kit version 1.4 is newer than this pot reads (1.0, 1.1, 1.2, 1.3): take a newer pot`. Another major, or a
  `version` that is not a string: `pot: FILE: kit version 'X': this pot reads kit 1.0, 1.1, 1.2 and 1.3`; a number such
  as `version = 1.1`: `FILE: version is a string: "1.1"`. At run start, a bundle's refusal ends `, or run pot host
  CMD`.
- **Unknown fields within a known minor are errors:** `pot: FILE: FIELD is not a kit field (…)`, listing that
  minor's fields. So are unknown request kinds, capability names and fields, command fields, `dirs` fields,
  `agent` fields and `hook` values. A provider learns of a mistake when its consumer builds, not when a run starts.
- **A merged repo kit is read at its newest minor.** A repository's own kit and the root's matching `repoKits`
  entries are one repo kit, read at the newest `version` among them, so a 1.0 entry (no `version`) adds to a 1.2
  kit. A 1.0 kit that gives `fixedDirs`, `skillDirs`, `realDirs` or `memory` counts as 1.1 (alone too), and
  merged with a 1.1 or 1.2 kit it is refused, naming both: `OLD: commands.NAME.FIELD is kit 1.0's, and NEW is kit
  VERSION: write it as commands.NAME.dirs (version = "1.1")`, or for `skillDirs` or `realDirs` without
  `fixedDirs` or `memory`, `…: remove it (without fixedDirs it gives no dirs)`. This is how pot reads, not a
  field; up to v0.14.0 the merge dropped `version` and read every merged repo kit as 1.0
  ([Merge rules](../docs/reference/pot.md#merge-rules)). A `null` in any of them is a field not given, as in one
  kit: up to v0.14.1 a later one's `null` replaced the merged value (`protect = null` erased `protect`).
- **Values are added, not fields,** within a minor. A new field is a new minor. (v2.16.0 was the one exception: it
  widened what a 1.0 reader accepts with `tools` and `version`.)
- **`packages`, removed at the source.** Since v2.17.0, kitsFor and mkRoot refuse a kit that gives `packages`:
  `pot: FILE: packages is tools' old name, gone in v2.17.0: give tools` (FILE is the kit's file, such as
  `.patterns/x/tuteur.nix` or `flake.nix (perSystem)`; for a root's kit, `pot: the root (programs.pot.kits.NAME): …`). pot
  still reads `packages` as `tools`, with no warning, in a bundle that graft v2.16.x built, so a consumer that has
  not moved its producer keeps working under a newer root. Giving both is an error.
- **The last planned change.** 1.2 adds every field that v2.18.0's wrapped commands, generated recipes, hook
  commands and children table read. Nesting is in [runs/2](runs-2.md) and [run-env/1](run-env-1.md), and the
  `pi` kit is written in 1.1's fields, so neither changes kit/1. This is what lets v2.18.0 and v2.19.0 be the two
  releases with `kit/1` unchanged that pot's split waits for ([pot's contracts](README.md#how-a-contract-changes)).
  v2.18.0 left it unchanged.
- **1.3 (pot 0.15.0)** is a new minor after pot's split: a recipe's `params` and `produces`, for repository facts
  ([check/1](check-1.md), [exports/1](exports-1.md)). It adds recipe fields only; kit and command fields are 1.2's.

## Sources

- [core/compose.py](../core/compose.py): `kit_version`, `validate_kit`, `check_dirs`, `check_agent`,
  `normalise_kit`, `merge_manifests`, `merged_version`, `normalise_origin`, `repo_identity`, `scion_identity`;
  kit 1.3's `check_params`, `param_value`, `resolve_params`, `recipe_plan`
- [lib/kits-for.nix](../lib/kits-for.nix): `recipeOf` and `paramsOf`, the same recipe and param checks at evaluation
- [core/pot.py](../core/pot.py): choosing the instance, mirrors, resume
- [kits/claude-code.nix](../kits/claude-code.nix): a 1.1 kit
- [kits/pi.nix](../kits/pi.nix): a 1.1 kit (v2.19.0)
- [pot's reference: Kits](../docs/reference/pot.md#kits)
