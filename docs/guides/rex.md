---
status: draft
---
# Use pot from Rex

pot ships a module for [Rex](https://www.superlogical.com/rex), Superlogical's terminal, in
[`rex/pot.lua`](../../rex/pot.lua). pot's package installs it as `share/rex/pot.lua`. It adds five actions to Rex's
command palette, under **pot**, each acting on the repository or the run in the focused pane:

| action | title | what it does |
|---|---|---|
| `pot_start` | pot: Start… | Pick an agent and a context (`work`, `dispatch`, `inspect`, `host`). A split beside the focused pane shows `pot explain CONTEXT CMD`, and Enter there starts `pot CONTEXT CMD` in the focused repository |
| `pot_recipe` | pot: Recipe… | Pick one of the repository's [recipes](kit-commands.md). A split below the focused pane, focused, runs `pot dispatch --recipe NAME --detach` |
| `pot_review` | pot: Review this run | A split beside the focused pane runs `pot review RUN` (and the diff, once fetched), prints the `--fetch` and `--discard` commands, and leaves a shell in the repository |
| `pot_grant` | pot: Grant | Focuses the pane where pot waits at a grant prompt, or opens a split running `pot grant` |
| `pot_why` | pot: Why? | Asks for a host, path or URL, and shows `pot why VALUE` in a floating pane |

The module does not expose `pot run --command` (the [wrappers'](../reference/pot.md#wrapped-commands) entry),
`trailer` or `doctor` (grove's module reports doctor/1 for every host).

The module follows the ground rules of the Rex modules design (potting-shed's notebook, 2026-12-06):

- **An action opens a block; it never acts in the background.** Each action opens a pane on the session's host,
  so you see what runs. The pickers only read pot's JSON. The recipe's split shows the dispatch's output
  and waits.
- **Authority stays in the terminal.** The picker only chooses a command. Starting it, answering a grant, and
  `--fetch` or `--discard` happen in the pane, where you type the answer, as at any terminal. No Rex button ever
  answers for pot. Rex only shortens the way to the prompt.
- **JSON contracts only.** The module reads [policy.json/1](../../contracts/policy-1.md) (`pot explain --json`),
  the bundle's `kit.json` ([pot-kits/1](../../contracts/pot-kits-1.md)), [runs/2](../../contracts/runs-2.md)
  (`pot runs --json`, `pot review --json`), and two of Rex's terminal block methods, `process` (the working
  directory) and `program_status` (the [terminal status](../reference/pot.md#terminal-status) pot writes). It
  never reads a screen.
- **The module binds no keys and writes no files.** Your config loads it, and binds its actions if you want them on
  keys.

## The focused repository

Each action starts from the focused pane (the action's `ctx.block_id`, else the focused block of the session's
active window), and asks Rex for its working directory: the block method `process`, which gives the foreground
process's `cwd` (an agent's, a shell's), else the terminal's own process's. That directory is on the session's
host, where the pane runs. Each pane the module opens `cd`s there first. When Rex gives no directory (a pane that is
not a terminal, a process Rex cannot read), the pane runs in your home directory and says so on its first line.

## Start

The agent picker lists the commands of the root's agent kits. `pot explain --json` lists every root kit in its
`grants` (`root:claude-code@flexion`, `root:pi`, …), but not their commands, so the module knows the command of each
agent kit pot ships (`claude-code` ships `claude`, `pi` ships `pi`), and a root kit's row in the policy's
children table names its own. Each kit gives a row `CMD`, its default instance, and one row `CMD@INSTANCE` for each
of its instances. Add a root's own agent kit with `opts.agent_kits` ([below](#the-modules-api)).

Then the context: `work` (in place, pot's default), `dispatch` (in a clone), `inspect` (read only) or `host` (no
sandbox). Rex's picker has no preview, so the split beside the focused pane shows `pot explain CONTEXT CMD` and
asks:

```text
Start pot dispatch claude@flexion in /home/daniel/src/flexion-assistant? Enter starts it; Ctrl-C closes this pane.
```

Enter starts the run there. If a kit needs a grant, the run's own grant prompt appears in that pane, as at any
terminal. When the run ends, the pane shows pot's exit lines and waits for Enter.

## Recipe

The picker lists the recipes of the repository's kits: the repo kit's and each submodule kit's, which are the
recipes `pot dispatch --recipe` runs. The module finds them in two steps, through contracts: `pot explain --json`
names the repository's pot-kits bundle (the `package` item its kit gives as `tools`), and the bundle's `kit.json`
holds each kit's `recipes`. A producer's own recipes are only in `kits.just`, so they are not listed, and dispatch
does not run them either. A name that two kits have is listed with `two kits have it (…): pot dispatch refuses it`.

Choosing a recipe is safe as one choice: a recipe's words are fixed, and dispatch refuses arguments. The picker
gives no `--params` (kit 1.3's typed params, 0.15.0): a param gets its default, and a recipe with a required param
is refused (`recipe NAME needs param P`). The split below
the focused pane takes the focus. It runs `pot dispatch --recipe NAME --detach`, which prints the run's id, and
waits for Enter. If a kit needs a grant, the dispatch asks in that pane before it detaches, where you answer it. The
pane is focused because a `--detach` run writes no [terminal status](../reference/pot.md#terminal-status): an
unfocused pane waiting at a grant prompt would carry no `blocked` record, and **pot: Grant** could not find it.

The list comes from the bundle of your working tree, and dispatch reads the bundle at the base commit: a recipe
you added and have not committed is listed, and dispatch refuses it (`no recipe NAME in this repository's kits`).

A repository with no pot-kits bundle has no recipes, and the action says so.

## Review this run

The run is, in order:

1. the run started in the focused pane: the newest record of `pot runs --json` whose `rexBlock` is the pane's block
   id (pot keeps `REX_BLOCK` in the run's `start` event) and that has a clone or is in review. A run that worked in
   place has nothing to fetch, so the pane's newer in-place runs are passed over;
2. else the newest run in `review` whose workspace holds the focused directory;
3. else the one you pick from `pot review --json`, the runs that need a person.

The split runs in the run's own repository (its record's `workspace[0].path`, where `--fetch` puts
`refs/remotes/pot-RUN/*`), else in the focused directory. It runs `pot review RUN` (the record, the commits and the
diffstat). For a run with no clone (in place, or
`pot host`), that is all: it says there is nothing to fetch or discard, and leaves a shell. For a clone, when its commits are already
fetched (`refs/remotes/pot-RUN/BRANCH`), it shows them with `git log --stat -p BASE..pot-RUN/BRANCH`; before that,
they are in pot's staging, and `--fetch` brings them in. Then it prints the two commands and leaves a shell in the
repository, where you type the one you choose:

```text
To bring its commits in, or to remove its clone, type one of:
  pot review 9b0e --fetch
  pot review 9b0e --discard
```

## Grant

The module looks at each terminal pane of the session, the focused one first, for pot's
[terminal status](../reference/pot.md#terminal-status) record (id and app `pot`) at `blocked`, kind `permission`:
a run waiting at its grant prompt. It focuses the first one it finds. When there is none, it opens a split beside the
focused pane running `pot grant` in the focused repository. Either way, you answer pot's prompt there.

## Why?

A prompt asks for a host, a path or a URL (`pypi.org`, `~/src/other`, `https://…`). Typing a host is not authority:
`pot why` only explains. The floating pane runs `pot why VALUE` in the focused repository, so it answers for a run of
the default context there, and waits for Enter. A value that starts with `-` (a flag) is refused, and so is one with
a control character. The same holds for what the module takes from pot's JSON and passes on as a word: a Start
command and a clone's base or branch that start with `-` are refused, never given to pot or git. The prompt starts empty: no JSON of pot's gives a run's last denial cheaply
([Open questions](#open-questions)).

## Where things run

The panes run on the server that owns the session, so on a session that lives on another host, pot runs there,
without ssh. Each pane's command is a small `/bin/sh` script (`pot.BLOCK_SH`) that puts the Home Manager profiles
(`/etc/profiles/per-user/$USER/bin`, `~/.nix-profile/bin`) in front of the block's `PATH`, `cd`s to the focused
directory, and runs pot. Where pot is not installed, it says so and waits for Enter.

The pickers' data is read wherever the action runs: Rex for Mac runs actions from the Mac's own config, and
`rex.exec` runs on the Mac; Rex for iOS runs them on the session's server. By default the module runs pot (`pot
explain --json`, `pot runs --json`, `pot review --json`, and `cat BUNDLE/kit.json`) on the machine running the
action, in the focused directory. On a Mac showing a session on another host, that directory is the host's, so the
read fails there, and the action says why. To read on the session's host, pass `exec` to `setup`, as grove's module
takes it:

```lua
-- Sessions on these servers read over ssh (a key or agent must work without a prompt).
local pot_hosts = { ["rex-platform-vm"] = "platform-vm-ts" }

pot.setup {
  exec = function(ctx, argv, timeout)
    local server = type(ctx.server) == "table" and (ctx.server.label or ctx.server.address) or ctx.server
    local alias = server and pot_hosts[(tostring(server):match("^[%w-]+"))]
    if alias == nil then
      return pot.default_exec(ctx, argv, timeout)
    end
    local words = {}
    for i, a in ipairs(pot.host_argv(argv)) do words[i] = pot.shq(a) end
    return rex.exec({ "/usr/bin/ssh", "-n", "-oBatchMode=yes", "-oConnectTimeout=5", alias,
      table.concat(words, " ") }, { timeout = timeout })
  end,
}
```

`exec` gets the action's `ctx`, `argv` (`pot.read_argv(DIR, { "pot", "runs", "--json" })`: `sh -c IN_DIR_SH sh DIR
pot runs --json`, a tool and its arguments to run with the Home Manager profiles on `PATH`) and a timeout in seconds
(25: an action may spend 30 s outside its prompts, and `pot explain --json` builds the repository's kits when they
changed). It returns what `rex.exec` returns: a result with `ok`, `code`, `stdout`, `stderr` and `timed_out`, or
`nil` and a message. A read that exits non-zero fails the action with pot's last line of stderr.

## Install

1. **Install pot's package** on every machine whose Rex runs actions: the machine with the session's server, and
   the Mac whose app you use. With `programs.pot` (the home-manager module), the root's pot is in `home.packages`,
   and the module is at `~/.nix-profile/share/rex/pot.lua` (standalone Home Manager) or
   `/etc/profiles/per-user/$USER/share/rex/pot.lua` (the nix-darwin or NixOS module).

2. **Load it from `~/.config/rex/init.lua`**, guarded, so a machine without pot still loads its config, and a broken
   module still reports its error. With the profiles' `share/rex` on `package.path`, as for grove's module:

   ```lua
   -- pot's Rex module (pot's docs/guides/rex.md), from the Home Manager profiles.
   do
     local home, user = os.getenv("HOME") or "", os.getenv("USER") or ""
     package.path = "/etc/profiles/per-user/" .. user .. "/share/rex/?.lua;"
       .. home .. "/.nix-profile/share/rex/?.lua;" .. package.path
   end
   local pot_ok, pot = pcall(require, "pot")
   if pot_ok then
     pot.setup()
   elseif not tostring(pot):find("module '?pot'? not found") then
     error(pot, 0)
   end
   ```

   Then `rex config reload`. The actions are in the palette under **pot**; bind them in your config if you want
   them on keys (`rex.bind(KEY, "pot_review")`).

To try it without touching your config, load it in a script and run one action, with `rex do` (prompts need a Rex
app attached to the server):

```lua
-- try-pot.lua: rex do try-pot.lua -a pot_why
package.path = os.getenv("HOME") .. "/.nix-profile/share/rex/?.lua;" .. package.path
require("pot").setup()
```

## The module's API

`require("pot")` returns a table:

| name | what it is |
|---|---|
| `setup(opts)` | registers the five actions. `opts.exec` as [above](#where-things-run); `opts.agent_kits`, more agent kits for Start, by kit name: `{ ["my-agent"] = "agent" }` (the kit's name without its instance, and its command). Returns the module |
| `default_exec(ctx, argv, timeout)` | `rex.exec` of `host_argv(argv)` on this machine |
| `host_argv(argv)`, `read_argv(dir, argv)`, `shq(s)` | the `PATH`-setting `/bin/sh -c` wrapper, the one that runs a tool in a directory, and POSIX quoting, for your own `exec` |
| `focused_block(ctx)`, `focused_dir(ctx)`, `read_json(ctx, exec, dir, argv, what)` | the focused pane, its directory, and a JSON read through `exec` |
| `agent_rows`, `context_rows`, `bundle_of`, `recipe_rows`, `runs_of`, `run_in_block`, `review_run_in`, `review_rows`, `review_args`, `pot_permission`, `terminal_blocks`, `why_value`, `cwd_of`, `focused_in_view`, `parse_json`, `inside`, `typed`, `no_prompts`, `block_layout`, `split_spec`, `layer_spec` | the pure parts, without `rex`; tested in `rex/test_pot.lua` (the actions too, against a stub `rex` with the server's shapes) |
| `AGENT_KITS`, `CONTEXTS`, `BLOCK_SH`, `HOST_SH`, `IN_DIR_SH` | pot's agent kits and their commands; Start's contexts; the panes' and the reads' `/bin/sh` scripts |
| `READ_TIMEOUT`, `BOUNDS`, `SPLIT_RATIO`, `RECIPE_RATIO`, `VERSION` | 25 s; the floating pane's `{ x, y, width, height }`; the focused pane's share beside a split (0.5) and above a recipe's (0.75); the module's version |

The module is Lua 5.1, as Rex 1.0 runs it. `nix flake check` runs its tests (`checks.rex-lua`, `nix/rex-lua.nix`)
with a plain Lua 5.1 and dkjson, against pot's contract fixtures (`contracts/fixtures/policy-1`, `runs-2`) and
[`rex/testdata/kit.json`](../../rex/testdata/kit.json), a pot-kits/1 `kit.json` with recipes. The panes' scripts
run under `/bin/sh` against a stub pot.

## Troubleshooting

- **`pot: this Rex server has no prompts (rex.ui)`.** The pickers need a Rex server from 18 Nov 2026 or later
  (`rex server status`: API revision 31 on Rex 1.0.1). Rex for Mac can keep running an older server: in Settings →
  Server, choose the included server and restart it.
- **`pot explain --json: pot is not installed on HOST`**, or **`… is not a directory on HOST`.** The read ran on a
  machine without pot, or one where the focused pane's directory does not exist: a Mac showing a session on another
  host. Pass `opts.exec` ([Where things run](#where-things-run)).
- **`pot runs --json printed one run's record: inside a pot run, …`.** The read ran inside a pot run, where
  `pot runs` shows that run alone: run Rex's server (or `opts.exec`'s reads) on the host, outside pot.

## Open questions

- **No JSON lists a root's agent commands.** `pot explain --json` lists the root kits (`grants`) but not their
  commands, and its children table lists a root kit's only when the context's `commands` names it. So the module
  names the commands of pot's own agent kits (`AGENT_KITS`) and takes others from `opts.agent_kits`. The smallest
  addition: doctor/2's `instances` rows gain `commands` (each agent kit's command names), or a new `agents` list;
  either is a new field, so a new version.
- **No JSON gives a run's last denial cheaply.** A record's `attention` has `N denied: HOST` as text for people, and
  the `net` events are in the log (`pot runs ID --follow --json`, which waits while the run lives). So Why?'s prompt
  starts empty. The smallest addition: runs/3's record gains `denied` (`[ { host, port, count } ]`, from the `net`
  events), which grove could read too.
- **`ctx.server` in the ssh sketch** is grove's pattern; whether an action's `ctx` carries it on Rex 1.0.1 is not yet
  checked (a `rex do -a` action's ctx had `session_id`, `block_id` and `origin`).
- **Not yet run on the live server.** The actions ran on a private Rex 1.0.1 server (`rex server run`) through a
  `rex do` script, with the prompts answered by the script, since no Rex app was attached. The palette, the pickers
  in Rex's apps, and loading from `init.lua` on a Mac are not yet checked.
