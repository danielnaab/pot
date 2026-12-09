-- pot's Rex module: the repository or run in the focused pane, from Rex's command palette.
--
--   local ok, pot = pcall(require, "pot")
--   if ok then pot.setup() end
--
-- Guide: docs/guides/rex.md in pot's repository. Five actions, in the palette under "pot"; the module binds no keys:
--
--   pot_start   "pot: Start…"         pick an agent (the root's agent kits in `pot explain --json`) and a context
--                                     (work, dispatch, inspect, host); a split beside the focused pane shows
--                                     `pot explain CONTEXT CMD`, and Enter there starts `pot CONTEXT CMD`.
--   pot_recipe  "pot: Recipe…"        pick a recipe of the repository's kits (the pot-kits bundle's kit.json, found
--                                     through `pot explain --json`); a focused split below the focused pane runs
--                                     `pot dispatch --recipe NAME --detach`.
--   pot_review  "pot: Review this run" the newest run started in the focused pane (runs/2's rexBlock) that has a clone
--                                     or is in review, else the newest run in review for the focused repository,
--                                     else a picker over `pot review --json`; a split in the run's own repository
--                                     runs `pot review RUN` and, once fetched, the diff, then prints the --fetch and
--                                     --discard commands and leaves a shell there.
--   pot_grant   "pot: Grant"          focus the pane where pot waits at a grant prompt (its OSC 7501 record:
--                                     blocked, kind permission), else open a split running `pot grant`.
--   pot_why     "pot: Why?"           ask for a host, path or URL (rex.ui.input) and show `pot why VALUE` in a
--                                     floating layer.
--
-- Not exposed: `pot run --command` (the wrappers' entry), `trailer`, and `doctor` (grove carries doctor/1).
--
-- Ground rules (the Rex modules design, 2026-12-06): an action opens a block on the session's host and never acts
-- in the background; authority stays in that terminal: a grant, a dispatch's start, --fetch and --discard are
-- answered or typed there, never in a rex.ui prompt. The module reads only pot's JSON contracts (policy.json/1
-- from `pot explain --json`, pot-kits/1's kit.json, runs/2 from `pot runs --json` and `pot review --json`) and Rex's
-- block methods (process, program_status), never a screen.
--
-- Where things run: a block's command runs on the server that owns the session, so pot runs on the session's host.
-- The focused pane's working directory comes from Rex (the block method `process`: the foreground process's cwd,
-- else the terminal's own process's), on that host. The pickers' data comes from opts.exec, which by default runs
-- pot on the machine running this file (Rex for Mac runs actions from the Mac's own config); pass your own opts.exec
-- to read it on the session's host over ssh (the guide has a sketch).
--
-- Lua 5.1, as Rex 1.0 runs it. Everything above M.setup is pure (no `rex`), so rex/test_pot.lua tests it with a
-- plain interpreter.

local M = { VERSION = 1 }

-- Seconds a read may take (an action has 30 s outside its prompts). `pot explain --json` builds the repository's
-- kits when they changed (cached otherwise); `pot runs --json` reads each run's log.
M.READ_TIMEOUT = 25
-- A floating layer's place in its window: x, y, width, height as fractions, as grove's module uses.
M.BOUNDS = { 0.15, 0.10, 0.70, 0.80 }
-- pick takes at most 2,000 items.
M.MAX_ITEMS = 2000
-- The share of the space the focused pane keeps beside a split (new_split's `ratio`, the before side's), and below
-- a recipe's background split.
M.SPLIT_RATIO = 0.5
M.RECIPE_RATIO = 0.75

-- The agent kits pot ships (kits/claude-code.nix, kits/pi.nix), by the kit's name without its instance, and the
-- command each ships. policy.json/1 lists every root kit (`grants`, as `root:NAME[@INSTANCE]`) but not its commands,
-- so this table names them; a children-table row in the same policy (a root kit's `command`) overrides it, and
-- setup's opts.agent_kits adds a root's own agent kits.
M.AGENT_KITS = { ["claude-code"] = "claude", pi = "pi" }

-- The contexts Start offers, in pot's order: the default first.
M.CONTEXTS = {
  { id = "work", title = "work", subtitle = "in place, in this checkout (pot's default)" },
  { id = "dispatch", title = "dispatch", subtitle = "in a clone; pot review RUN brings its commits in" },
  { id = "inspect", title = "inspect", subtitle = "read only: look around, change nothing" },
  { id = "host", title = "host", subtitle = "no sandbox: the command runs on the host, logged" },
}

-- A recipe's name, as kit/1 allows it (and the one word given to --recipe).
M.RECIPE_NAME = "^[A-Za-z][A-Za-z0-9_-]*$"

-- Runs `sh -c HOST_SH sh TOOL ARGS...`: PATH from the Home Manager profiles (a Rex server's PATH is bare), then TOOL
-- ARGS. Exit 127 with a sentence on stderr when TOOL is not installed. As grove's.
M.HOST_SH = [[
u=${USER:-$(id -un)}
PATH=/etc/profiles/per-user/$u/bin:$HOME/.nix-profile/bin:$HOME/.local/bin:/run/current-system/sw/bin:/nix/var/nix/profiles/default/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
export PATH
t=$1
command -v "$t" >/dev/null 2>&1 || {
  echo "$t is not installed on $(uname -n) (/etc/profiles/per-user/$u/bin, ~/.nix-profile/bin)" >&2; exit 127; }
exec "$@"
]]

-- A read: `sh -c IN_DIR_SH sh DIR TOOL ARGS...` runs TOOL ARGS in DIR (in $HOME when DIR is empty), on PATH as the
-- caller set it (HOST_SH). Exit 127 with a sentence on stderr when TOOL is not installed, 1 when DIR is gone.
M.IN_DIR_SH = [[
d=$1
shift
[ -n "$d" ] || d=$HOME
cd "$d" 2>/dev/null || { echo "pot: $d is not a directory on $(uname -n)" >&2; exit 1; }
command -v "$1" >/dev/null 2>&1 || {
  echo "$1 is not installed on $(uname -n) (/etc/profiles/per-user/${USER:-$(id -un)}/bin, ~/.nix-profile/bin)" >&2
  exit 127; }
exec "$@"
]]

-- A block's command: `sh -c BLOCK_SH pot VERB DIR ARGS...` runs on the session's host, in DIR (in $HOME, saying so,
-- when Rex gave no directory), with the Home Manager profiles in front of the block's PATH. Each VERB waits for Enter
-- after pot ends, so its last lines stay on screen; a review leaves a shell instead. Where pot is not installed it
-- says so and waits.
--
--   start CONTEXT CMD     pot explain CONTEXT CMD; Enter starts `pot CONTEXT CMD`, Ctrl-C closes the pane (a CMD
--                         that reads as a flag is refused, exit 2)
--   recipe NAME           pot dispatch --recipe NAME --detach
--   review RUN BASE BRANCH  pot review RUN; for a clone (BASE set), the diff when the run's commits are fetched
--                         (pot-RUN/BRANCH) and the --fetch and --discard commands; then a shell. DIR is the run's
--                         own repository. A BASE or BRANCH that reads as a flag is refused, exit 2
--   grant                 pot grant
--   why VALUE             pot why VALUE
M.BLOCK_SH = [[
u=${USER:-$(id -un)}
PATH=/etc/profiles/per-user/$u/bin:$HOME/.nix-profile/bin:$PATH
export PATH
verb=$1
dir=$2
shift 2
pause() {
  printf '\n%s Press Enter to close. ' "$1"
  read -r _
}
ended() {
  case $2 in
    0) pause "$1: done." ;;
    125) pause "$1: exit 125 (stopped: pot named what unblocks it)." ;;
    130) pause "$1: interrupted." ;;
    *) pause "$1: exit $2." ;;
  esac
}
if [ -z "$dir" ]; then
  echo "pot: Rex could not read the focused pane's working directory; this runs in $HOME."
  dir=$HOME
fi
if ! cd "$dir" 2>/dev/null; then
  pause "pot: $dir is not a directory on $(uname -n)."
  exit 1
fi
if ! command -v pot >/dev/null 2>&1; then
  pause "pot is not installed on $(uname -n) (/etc/profiles/per-user/$u/bin, ~/.nix-profile/bin)."
  exit 127
fi
case $verb in
start)
  case $2 in
    -*) pause "pot: $2 reads as a flag, not a command."; exit 2 ;;
  esac
  pot explain "$1" "$2"
  printf '\nStart pot %s %s in %s? Enter starts it; Ctrl-C closes this pane. ' "$1" "$2" "$PWD"
  read -r _ || exit 0
  pot "$1" "$2"
  rc=$?
  ended "pot $1 $2" "$rc"
  exit "$rc"
  ;;
recipe)
  pot dispatch --recipe "$1" --detach
  rc=$?
  ended "pot dispatch --recipe $1" "$rc"
  exit "$rc"
  ;;
review)
  pot review "$1"
  if [ -z "$2" ]; then
    printf '\n(run %s has no clone: nothing to fetch or discard)\n\n' "$1"
    exec "${SHELL:-/bin/sh}"
  fi
  case $2 in
    -*) pause "pot: run $1's base $2 reads as a flag."; exit 2 ;;
  esac
  case $3 in
    -*) pause "pot: run $1's branch $3 reads as a flag."; exit 2 ;;
  esac
  ref=pot-$1/$3
  if [ -n "$3" ] && git rev-parse -q --verify "refs/remotes/$ref" >/dev/null 2>&1; then
    git log --stat -p "$2..$ref"
  else
    printf '\n(the diff: its commits come into this repository with --fetch, as %s)\n' "$ref"
  fi
  printf '\nTo bring its commits in, or to remove its clone, type one of:\n  pot review %s --fetch\n  pot review %s --discard\n\n' "$1" "$1"
  exec "${SHELL:-/bin/sh}"
  ;;
grant)
  pot grant
  rc=$?
  ended "pot grant" "$rc"
  exit "$rc"
  ;;
why)
  pot why "$1"
  rc=$?
  ended "pot why" "$rc"
  exit "$rc"
  ;;
*)
  pause "pot: no such step: $verb."
  exit 2
  ;;
esac
]]

-- Quote one word for a POSIX shell, for an exec that goes through ssh.
function M.shq(s)
  return "'" .. (tostring(s):gsub("'", [['\'']])) .. "'"
end

-- The last non-empty line of s, or nil.
function M.last_line(s)
  local last
  for line in (s or ""):gmatch("[^\n]+") do
    if line:match("%S") then last = line end
  end
  return last
end

-- argv that runs ARGV (a tool and its arguments) through HOST_SH.
function M.host_argv(argv)
  local cmd = { "/bin/sh", "-c", M.HOST_SH, "sh" }
  for _, a in ipairs(argv) do cmd[#cmd + 1] = a end
  return cmd
end

-- The argv a read gives exec: TOOL ARGS (argv) in DIR, through IN_DIR_SH (DIR nil or "": $HOME).
function M.read_argv(dir, argv)
  local cmd = { "sh", "-c", M.IN_DIR_SH, "sh", dir or "" }
  for _, a in ipairs(argv) do cmd[#cmd + 1] = a end
  return cmd
end

-- A JSON document from an exec result (ok, code, stdout, stderr, timed_out), decoded with `decode`
-- (rex.json.decode: a value, or nil and a message). `what` names the command for the person. Returns the document,
-- or nil and a sentence.
function M.parse_json(r, decode, what)
  if type(r) ~= "table" then
    return nil, what .. ": no result"
  end
  if r.timed_out then
    return nil, what .. " timed out"
  end
  if r.code ~= 0 then
    return nil, what .. ": " .. (M.last_line(r.stderr) or ("exited with status " .. tostring(r.code)))
  end
  local doc, err = decode(r.stdout or "")
  if type(doc) ~= "table" then
    return nil, what .. " printed no JSON: " .. tostring(err)
  end
  return doc
end

-- The focused pane's working directory from the terminal block method `process`: the foreground process's cwd,
-- else the terminal's own process's (child); nil when Rex gives neither.
function M.cwd_of(process)
  if type(process) ~= "table" then return nil end
  for _, k in ipairs({ "foreground", "child" }) do
    local p = process[k]
    if type(p) == "table" and type(p.cwd) == "string" and p.cwd:sub(1, 1) == "/" then return p.cwd end
  end
  return nil
end

-- The focused block of a session.view result: its active window's focused_block_id, or nil.
function M.focused_in_view(view)
  if type(view) ~= "table" or type(view.windows) ~= "table" then return nil end
  for _, w in ipairs(view.windows) do
    if type(w) == "table" and w.window_id == view.active_window_id and type(w.focused_block_id) == "string" then
      return w.focused_block_id
    end
  end
  return nil
end

-- Start's rows: the root kits' commands in a policy.json/1 document (`pot explain --json`). Each root kit in
-- `grants` (`root:NAME` or `root:NAME@INSTANCE`) whose commands are known (the policy's children-table rows of a
-- root kit name them; else `kits`, by NAME: M.AGENT_KITS and opts.agent_kits) gives a row `CMD` (the default
-- instance), and, for a kit with instances, a row `CMD@INSTANCE` for each. Sorted by command, the bare command
-- first.
function M.agent_rows(policy, kits)
  kits = kits or M.AGENT_KITS
  -- each kit's commands, by the kit's name without its instance: a children-table row's, else the table's
  local commands_of = {}
  for _, row in pairs(type(policy) == "table" and type(policy.children) == "table" and policy.children or {}) do
    if type(row) == "table" and type(row.kit) == "string" and type(row.command) == "string" then
      local name = row.kit:match("^root:([^@]+)")
      if name and row.command:sub(1, 1) ~= "-" then
        commands_of[name] = commands_of[name] or {}
        commands_of[name][row.command] = true
      end
    end
  end
  for name, cmd in pairs(kits) do
    if commands_of[name] == nil and cmd:sub(1, 1) ~= "-" then commands_of[name] = { [cmd] = true } end
  end
  local by_cmd, order = {}, {}
  for _, g in ipairs(type(policy) == "table" and type(policy.grants) == "table" and policy.grants or {}) do
    local id = type(g) == "table" and g.id or nil
    local name, inst = nil, nil
    if type(id) == "string" then
      name = id:match("^root:([^@]+)")
      inst = id:match("^root:[^@]+@(.+)$")
    end
    for cmd in pairs(name and commands_of[name] or {}) do
      if by_cmd[cmd] == nil then
        by_cmd[cmd] = { kit = name, instances = {} }
        order[#order + 1] = cmd
      end
      if inst then table.insert(by_cmd[cmd].instances, inst) end
    end
  end
  table.sort(order)
  local rows = {}
  for _, cmd in ipairs(order) do
    if #rows >= M.MAX_ITEMS then break end
    local a = by_cmd[cmd]
    table.sort(a.instances)
    local n = #a.instances
    rows[#rows + 1] = {
      id = cmd,
      title = cmd,
      subtitle = n > 0 and (a.kit .. ", the default instance") or a.kit,
      detail = n > 0 and (n .. " instance" .. (n == 1 and "" or "s")) or nil,
    }
    for _, inst in ipairs(a.instances) do
      rows[#rows + 1] = { id = cmd .. "@" .. inst, title = cmd .. "@" .. inst, subtitle = a.kit .. "@" .. inst }
    end
  end
  return rows
end

-- The rows of the context picker.
function M.context_rows()
  local rows = {}
  for i, c in ipairs(M.CONTEXTS) do rows[i] = { id = c.id, title = c.title, subtitle = c.subtitle } end
  return rows
end

-- The repository's pot-kits bundle in a policy.json/1 document: the `package` item that a workspace's kit gives as
-- `tools` (policy.json/1's source `as: tools`, the bundle's out path), for the first repository of the workspace
-- (the one around the directory explain ran in). nil when the repository has no bundle.
function M.bundle_of(policy)
  if type(policy) ~= "table" or type(policy.items) ~= "table" then return nil end
  local first = type(policy.workspace) == "table" and type(policy.workspace[1]) == "table" and policy.workspace[1].id or nil
  local any
  for _, item in ipairs(policy.items) do
    if type(item) == "table" and item.kind == "package" and type(item.value) == "string" then
      for _, src in ipairs(type(item.sources) == "table" and item.sources or {}) do
        if type(src) == "table" and src.as == "tools" then
          if first == nil or src.kit == first then return item.value end
          any = any or item.value
        end
      end
    end
  end
  return any
end

-- A kit/1 recipe's words: its string form, or the attrs form's `run`.
local function recipe_run(r)
  if type(r) == "string" then return r end
  if type(r) == "table" and type(r.run) == "string" then return r.run end
  return nil
end

-- Recipe's rows from a pot-kits/1 kit.json: every recipe of the repo kit (`self`) and of each submodule kit
-- (`scions.NAME`), the kits `pot dispatch --recipe` reads, sorted by name. A name with a word kit/1 refuses is left
-- out. A name two kits have stays, and says that dispatch refuses it.
function M.recipe_rows(kitjson)
  local found, names = {}, {}
  local function add(slot, kit)
    if type(kit) ~= "table" or type(kit.recipes) ~= "table" then return end
    for name, r in pairs(kit.recipes) do
      local run = recipe_run(r)
      if type(name) == "string" and name:match(M.RECIPE_NAME) and run then
        if found[name] == nil then
          found[name] = {}
          names[#names + 1] = name
        end
        table.insert(found[name], { slot = slot, run = run,
          description = type(r) == "table" and type(r.description) == "string" and r.description or nil })
      end
    end
  end
  if type(kitjson) == "table" then
    add("self", kitjson.self)
    local scions = {}
    for n in pairs(type(kitjson.scions) == "table" and kitjson.scions or {}) do scions[#scions + 1] = n end
    table.sort(scions)
    for _, n in ipairs(scions) do add("scions." .. n, kitjson.scions[n]) end
  end
  table.sort(names)
  local rows = {}
  for _, name in ipairs(names) do
    if #rows >= M.MAX_ITEMS then break end
    local hits = found[name]
    local h = hits[1]
    local subtitle
    if #hits > 1 then
      local slots = {}
      for i, x in ipairs(hits) do slots[i] = x.slot end
      subtitle = "two kits have it (" .. table.concat(slots, ", ") .. "): pot dispatch refuses it"
    else
      subtitle = h.description and (h.description .. " · " .. h.run) or h.run
    end
    rows[#rows + 1] = { id = name, title = name, subtitle = subtitle, detail = h.slot == "self" and "repo kit" or h.slot }
  end
  return rows
end

-- A runs/2 list (`pot runs --json`, `pot review --json`): its records, or nil and a sentence.
function M.runs_of(doc, what)
  if type(doc) == "table" and doc.version == 2 and type(doc.runs) ~= "table" and type(doc.id) == "string" then
    return nil, what .. " printed one run's record: inside a pot run, pot runs shows that run alone"
  end
  if type(doc) ~= "table" or doc.version ~= 2 or type(doc.runs) ~= "table" then
    return nil, what .. " printed " .. (type(doc) == "table" and ("version " .. tostring(doc.version)) or "no list")
      .. ", not runs/2"
  end
  return doc.runs
end

-- Whether DIR is PATH or inside it.
function M.inside(dir, path)
  if type(dir) ~= "string" or type(path) ~= "string" or path == "" then return false end
  path = path:gsub("/+$", "")
  if path == "" then return false end
  return dir == path or dir:sub(1, #path + 1) == path .. "/"
end

-- The newest of `runs` (runs/2 records) that `keep` accepts: the latest `started` (local times, which sort as
-- text), and the first listed of equals.
local function newest(runs, keep)
  local best
  for _, r in ipairs(runs or {}) do
    if type(r) == "table" and type(r.id) == "string" and keep(r) then
      if best == nil or (type(r.started) == "string" and (type(best.started) ~= "string" or r.started > best.started)) then
        best = r
      end
    end
  end
  return best
end

-- The run started in Rex block BLOCK (its runs/2 `rexBlock`) that there is something to review in: the newest that
-- has a clone or is in review. nil otherwise, so an in-place run of the pane leaves the choice to review_run_in.
function M.run_in_block(runs, block)
  if type(block) ~= "string" or block == "" then return nil end
  return newest(runs, function(r)
    return r.rexBlock == block and (type(r.clone) == "table" or r.state == "review")
  end)
end

-- Where a run is reviewed: its own repository (runs/2 `workspace[1].path`), where `pot review --fetch` puts
-- refs/remotes/pot-RUN/*; else DIR, the focused pane's directory.
function M.review_dir(r, dir)
  local w = type(r) == "table" and type(r.workspace) == "table" and r.workspace[1] or nil
  if type(w) == "table" and type(w.path) == "string" and w.path:sub(1, 1) == "/" then return w.path end
  return dir
end

-- The newest run in review whose workspace holds DIR; nil otherwise.
function M.review_run_in(runs, dir)
  return newest(runs, function(r)
    if r.state ~= "review" then return false end
    for _, w in ipairs(type(r.workspace) == "table" and r.workspace or {}) do
      if type(w) == "table" and M.inside(dir, w.path) then return true end
    end
    return false
  end)
end

-- A run's command as the person typed it (runs/2 `command.typed`, else `argv`), as one line.
function M.typed(r)
  local words = type(r.command) == "table" and type(r.command.typed) == "table" and r.command.typed
    or type(r.argv) == "table" and r.argv or {}
  local parts = {}
  for i, w in ipairs(words) do parts[i] = tostring(w) end
  return table.concat(parts, " ")
end

-- The review picker's rows: `pot review --json`'s runs, in its order (newest first).
function M.review_rows(runs)
  local rows = {}
  for _, r in ipairs(runs or {}) do
    if #rows >= M.MAX_ITEMS then break end
    if type(r) == "table" and type(r.id) == "string" then
      local ws = type(r.workspace) == "table" and type(r.workspace[1]) == "table" and r.workspace[1].name or nil
      local att = type(r.attention) == "table" and table.concat(r.attention, " · ") or ""
      rows[#rows + 1] = {
        id = r.id,
        title = r.id .. " · " .. tostring(r.state or "?") .. " · " .. tostring(r.context or "?")
          .. (ws and (" · " .. ws) or ""),
        subtitle = M.typed(r),
        detail = att ~= "" and att or nil,
      }
    end
  end
  return rows
end

-- review's arguments for a record: RUN, its clone's base and branch ("" for a run with no clone); or nil and a
-- sentence when the base or branch reads as a flag (git log takes them).
function M.review_args(r)
  local c = type(r.clone) == "table" and r.clone or {}
  local base = type(c.base) == "string" and c.base or ""
  local branch = type(c.branch) == "string" and c.branch or ""
  for _, x in ipairs({ { "base", base }, { "branch", branch } }) do
    if x[2]:sub(1, 1) == "-" then
      return nil, "pot: run " .. tostring(r.id) .. "'s clone has a " .. x[1] .. " that reads as a flag: " .. x[2]
    end
  end
  return { r.id, base, branch }
end

-- pot's record in a program_status result (`{ records = { ... } }`) when it waits at a grant prompt: id `pot`, app
-- `pot`, state `blocked`, kind `permission`; nil otherwise.
function M.pot_permission(status)
  if type(status) ~= "table" or type(status.records) ~= "table" then return nil end
  for _, r in ipairs(status.records) do
    if type(r) == "table" and r.id == "pot" and (r.effective_app or r.app) == "pot"
        and r.state == "blocked" and r.kind == "permission" then
      return r
    end
  end
  return nil
end

-- The terminal blocks of a list_blocks result, the focused one (FIRST) first.
function M.terminal_blocks(listing, first)
  local out = {}
  if type(listing) ~= "table" or type(listing.blocks) ~= "table" then return out end
  for _, b in ipairs(listing.blocks) do
    if type(b) == "table" and type(b.block_id) == "string"
        and (b.creator_name == nil or b.creator_name == "com.superlogical.terminal") then
      if b.block_id == first then table.insert(out, 1, b.block_id) else out[#out + 1] = b.block_id end
    end
  end
  return out
end

-- What Why? passes to `pot why`, from what the person typed: trimmed, one word that is no flag and holds no control
-- character; or nil and a sentence. The value is never authority: pot why only explains.
function M.why_value(text)
  if type(text) ~= "string" then return nil, "pot why: nothing to explain" end
  local v = text:gsub("^%s+", ""):gsub("%s+$", "")
  if v == "" then return nil, "pot why: nothing to explain" end
  if v:sub(1, 1) == "-" then return nil, "pot why takes a host, path or URL, not a flag: " .. v end
  if v:find("%c") then return nil, "pot why takes one line" end
  return v
end

-- Why the pickers cannot open, given `rex.ui`: a sentence when this Rex server has no prompts, nil when it has.
function M.no_prompts(ui)
  if type(ui) == "table" and ui.pick ~= nil and ui.input ~= nil then return nil end
  return "pot: this Rex server has no prompts (rex.ui); update the Rex server (Rex for Mac: Settings → Server)"
end

-- A terminal block running `sh -c BLOCK_SH pot VERB DIR ARGS...`, labelled LABEL, closed when the script ends.
function M.block_layout(label, verb, dir, args)
  local command = { "/bin/sh", "-c", M.BLOCK_SH, "pot", verb, dir or "" }
  for _, a in ipairs(args or {}) do command[#command + 1] = a end
  return { block = {
    flavor = "com.superlogical.terminal.shell",
    label = label,
    options = { command = command, exit = { on_completion = true } },
  } }
end

-- The argument to rex.session.new_split: the block beside ANCHOR (the focused pane), focused; opts.below puts it
-- below instead, opts.focus = false leaves the focus where it is, opts.ratio is the share ANCHOR keeps.
function M.split_spec(session_id, anchor_id, label, verb, dir, args, opts)
  opts = opts or {}
  local spec = {
    session_id = session_id,
    direction = opts.below and "vertical" or "horizontal",
    side = "after",
    ratio = opts.ratio or M.SPLIT_RATIO,
    focus = opts.focus ~= false,
    layout = M.block_layout(label, verb, dir, args),
  }
  if anchor_id ~= nil then spec.anchor_id = anchor_id end
  return spec
end

-- The argument to rex.session.new_layer: the block in a floating layer, focused.
function M.layer_spec(session_id, label, verb, dir, args)
  return {
    session_id = session_id,
    bounds = { M.BOUNDS[1], M.BOUNDS[2], M.BOUNDS[3], M.BOUNDS[4] },
    focus = true,
    layout = M.block_layout(label, verb, dir, args),
  }
end

-- Below here, everything uses `rex`.

-- The default exec: ARGV through HOST_SH on the machine running this file, with rex.exec.
function M.default_exec(_, argv, timeout)
  return rex.exec(M.host_argv(argv), { timeout = timeout })
end

-- A JSON document from `TOOL ARGS` (argv) run in DIR with exec; raises a sentence otherwise.
function M.read_json(ctx, exec, dir, argv, what)
  local r, err = (exec or M.default_exec)(ctx, M.read_argv(dir, argv), M.READ_TIMEOUT)
  if r == nil then
    error(what .. ": " .. tostring(err), 0)
  end
  local doc, why = M.parse_json(r, rex.json.decode, what)
  if doc == nil then
    error(why, 0)
  end
  return doc
end

local function session_of(ctx)
  if type(ctx) ~= "table" or type(ctx.session_id) ~= "string" then
    error("pot: no session to open a pane in", 0)
  end
  return ctx.session_id
end

-- The focused block: the action's (ctx.block_id), else the active window's in session.view.
function M.focused_block(ctx)
  if type(ctx.block_id) == "string" and ctx.block_id ~= "" then return ctx.block_id end
  local view = rex.call("session.view", { session_id = ctx.session_id })
  return M.focused_in_view(view)
end

-- The focused block and its working directory on the session's host (nil when Rex cannot read it).
function M.focused_dir(ctx)
  local block = M.focused_block(ctx)
  if block == nil then return nil, nil end
  local process = rex.call("block.method", { session_id = ctx.session_id, block_id = block, method = "process", args = {} })
  return M.cwd_of(process), block
end

-- rex.ui.pick; nil when the person cancelled or the prompt timed out; raises when it could not open.
local function pick(spec)
  local id, why = rex.ui.pick(spec)
  if id == nil then
    if why ~= nil and why ~= "cancelled" and why ~= "timeout" then
      error("pot: the picker could not open (" .. tostring(why) .. ")", 0)
    end
    return nil
  end
  return id
end

local function need_prompts()
  local missing = M.no_prompts(rex.ui)
  if missing ~= nil then error(missing, 0) end
end

local function opened(r, err, what)
  if r == nil then
    error("pot: could not open " .. (what or "the pane") .. " (" .. tostring(err) .. ")", 0)
  end
  return type(r.block_ids) == "table" and r.block_ids[1] or nil
end

-- Register the actions. opts.exec(ctx, argv, timeout) runs argv (a tool and its arguments: M.read_argv's `sh -c
-- IN_DIR_SH sh DIR pot ...`) on the session's host with the Home Manager profiles on PATH, and returns a result
-- shaped like rex.exec's (ok, code, stdout, stderr, timed_out), or nil and a message; default M.default_exec.
-- opts.agent_kits adds agent kits to M.AGENT_KITS ({ ["my-agent"] = "agent" }: the kit's name, its command).
function M.setup(opts)
  opts = opts or {}
  local exec = opts.exec or M.default_exec
  local kits = {}
  for k, v in pairs(M.AGENT_KITS) do kits[k] = v end
  for k, v in pairs(opts.agent_kits or {}) do kits[k] = v end

  rex.action {
    name = "pot_start",
    title = "pot: Start…",
    description = "Pick an agent and a context; a pane beside this one shows pot explain, and Enter there starts it",
    category = "pot",
    keywords = "pot start run agent claude pi sandbox work dispatch inspect host explain",
    run = function(ctx)
      local session = session_of(ctx)
      need_prompts()
      local dir, block = M.focused_dir(ctx)
      local policy = M.read_json(ctx, exec, dir, { "pot", "explain", "--json" }, "pot explain --json")
      local agents = M.agent_rows(policy, kits)
      if #agents == 0 then
        error("pot: this root has no agent kit pot knows a command of (pot explain --json lists the root's kits)", 0)
      end
      local cmd = pick { title = "pot: Start… an agent", placeholder = "Filter agents", items = agents }
      if cmd == nil then return nil end
      if cmd:sub(1, 1) == "-" then error("pot: " .. cmd .. " reads as a flag, not a command", 0) end
      local context = pick { title = "pot: Start " .. cmd .. " in a context", placeholder = "Filter contexts",
        items = M.context_rows() }
      if context == nil then return nil end
      local spec = M.split_spec(session, block, "pot " .. context .. " " .. cmd, "start", dir, { context, cmd })
      return { block = opened(rex.session.new_split(spec)), context = context, command = cmd, dir = dir }
    end,
  }

  rex.action {
    name = "pot_recipe",
    title = "pot: Recipe…",
    description = "Pick a recipe of this repository's kits and dispatch it in the background (pot dispatch --recipe NAME --detach)",
    category = "pot",
    keywords = "pot recipe dispatch detach clone kit just background",
    run = function(ctx)
      local session = session_of(ctx)
      need_prompts()
      local dir, block = M.focused_dir(ctx)
      local policy = M.read_json(ctx, exec, dir, { "pot", "explain", "--json" }, "pot explain --json")
      local bundle = M.bundle_of(policy)
      if bundle == nil then
        error("pot: " .. (dir or "this directory") .. " has no pot-kits bundle, so no recipes", 0)
      end
      local kitjson = M.read_json(ctx, exec, dir, { "cat", bundle .. "/kit.json" }, "the bundle's kit.json")
      if kitjson.version ~= 1 then
        error("pot: the bundle's kit.json is version " .. tostring(kitjson.version) .. "; this module reads pot-kits/1", 0)
      end
      local rows = M.recipe_rows(kitjson)
      if #rows == 0 then
        error("pot: the kits of " .. (dir or "this repository") .. " have no recipes", 0)
      end
      local name = pick { title = "pot: Recipe… (dispatched in a clone)", placeholder = "Filter recipes", items = rows }
      if name == nil then return nil end
      if not name:match(M.RECIPE_NAME) then
        error("pot: " .. name .. " is not a recipe's name", 0)
      end
      local spec = M.split_spec(session, block, "pot dispatch --recipe " .. name, "recipe", dir, { name },
        { below = true, ratio = M.RECIPE_RATIO })
      return { block = opened(rex.session.new_split(spec)), recipe = name, dir = dir }
    end,
  }

  rex.action {
    name = "pot_review",
    title = "pot: Review this run",
    description = "Open pot review for the run in this pane (or this repository's newest in review, or one you pick) beside it",
    category = "pot",
    keywords = "pot review run diff fetch discard clone commits",
    run = function(ctx)
      local session = session_of(ctx)
      local dir, block = M.focused_dir(ctx)
      local runs, why = M.runs_of(M.read_json(ctx, exec, dir, { "pot", "runs", "--json" }, "pot runs --json"),
        "pot runs --json")
      if runs == nil then error(why, 0) end
      local run = M.run_in_block(runs, block) or M.review_run_in(runs, dir)
      if run == nil then
        need_prompts()
        local listed
        listed, why = M.runs_of(M.read_json(ctx, exec, dir, { "pot", "review", "--json" }, "pot review --json"),
          "pot review --json")
        if listed == nil then error(why, 0) end
        local rows = M.review_rows(listed)
        if #rows == 0 then
          error("pot: no runs need review", 0)
        end
        local id = pick { title = "pot: Review… a run that needs you", placeholder = "Filter runs", items = rows }
        if id == nil then return nil end
        for _, r in ipairs(listed) do
          if r.id == id then run = r end
        end
      end
      local args, bad = M.review_args(run)
      if args == nil then error(bad, 0) end
      local spec = M.split_spec(session, block, "pot review " .. run.id, "review", M.review_dir(run, dir), args)
      return { block = opened(rex.session.new_split(spec)), run = run.id, dir = dir }
    end,
  }

  rex.action {
    name = "pot_grant",
    title = "pot: Grant",
    description = "Focus the pane where pot waits at a grant prompt, or open pot grant beside this one",
    category = "pot",
    keywords = "pot grant permission blocked kit approve",
    run = function(ctx)
      local session = session_of(ctx)
      local block = M.focused_block(ctx)
      local listing = rex.session.list_blocks({ session_id = session })
      for _, b in ipairs(M.terminal_blocks(listing, block)) do
        local status = rex.call("block.method", { session_id = session, block_id = b, method = "program_status", args = {} })
        if M.pot_permission(status) ~= nil then
          local ok, err = rex.session.focus_block({ session_id = session, block_id = b })
          if ok == nil then
            error("pot: could not focus the pane at the grant prompt (" .. tostring(err) .. ")", 0)
          end
          return { block = b, focused = true }
        end
      end
      local dir
      dir, block = M.focused_dir(ctx)
      local spec = M.split_spec(session, block, "pot grant", "grant", dir, {})
      return { block = opened(rex.session.new_split(spec)), focused = false, dir = dir }
    end,
  }

  rex.action {
    name = "pot_why",
    title = "pot: Why?",
    description = "Ask pot why a run here does or does not reach a host, path or URL (pot why VALUE)",
    category = "pot",
    keywords = "pot why denied refused host path url network reach explain",
    run = function(ctx)
      local session = session_of(ctx)
      need_prompts()
      local text, why = rex.ui.input { title = "pot: Why? a host, path or URL", placeholder = "pypi.org, ~/src/other, https://…",
        confirm = "Explain" }
      if text == nil then
        if why ~= nil and why ~= "cancelled" and why ~= "timeout" then
          error("pot: the prompt could not open (" .. tostring(why) .. ")", 0)
        end
        return nil
      end
      local value, bad = M.why_value(text)
      if value == nil then error(bad, 0) end
      local dir = M.focused_dir(ctx)
      local r, err = rex.session.new_layer(M.layer_spec(session, "pot why " .. value, "why", dir, { value }))
      return { block = opened(r, err, "pot why"), value = value, dir = dir }
    end,
  }

  return M
end

return M
