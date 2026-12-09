-- Tests for rex/pot.lua, with a plain Lua 5.1 and dkjson (no Rex):
--
--   cd rex && lua test_pot.lua        (nix flake check runs it as checks.rex-lua)
--
-- The fixtures are pot's contract fixtures (contracts/fixtures/: policy-1 for `pot explain --json`, runs-2 for
-- `pot runs --json` and `pot review --json`), found at $POT_FIXTURES or ../contracts/fixtures, and testdata/kit.json,
-- a pot-kits/1 kit.json with recipes. The actions run against a stub `rex` with the server's shapes (Rex 1.0.1). The
-- block and read scripts run under /bin/sh against a stub pot in a temporary directory, never the real one.

package.path = "./?.lua;" .. package.path
local pot = require("pot")
local dkjson = require("dkjson")

-- rex.json.decode's behavior: null becomes nil.
local function decode(s)
  local v, _, err = dkjson.decode(s, 1, nil)
  if v == nil then return nil, err end
  return v
end

local failures, count = 0, 0
local function test(name, fn)
  count = count + 1
  local ok, err = pcall(fn)
  if ok then
    io.write("ok   ", name, "\n")
  else
    failures = failures + 1
    io.write("FAIL ", name, "\n     ", tostring(err), "\n")
  end
end

local function show(v)
  if type(v) == "table" then
    local parts = {}
    for i, x in ipairs(v) do parts[i] = show(x) end
    return "{" .. table.concat(parts, ", ") .. "}"
  end
  return string.format("%q", tostring(v))
end

local function eq(got, want, what)
  if show(got) ~= show(want) then
    error((what or "value") .. ": got " .. show(got) .. ", want " .. show(want), 2)
  end
end

local function has(s, part)
  if type(s) ~= "string" or not s:find(part, 1, true) then
    error("missing " .. string.format("%q", part) .. " in " .. string.format("%q", tostring(s)), 2)
  end
end

local function read(path)
  local f = assert(io.open(path, "r"))
  local s = f:read("*a")
  f:close()
  return s
end

local FIXTURES = os.getenv("POT_FIXTURES") or "../contracts/fixtures"
local function fixture(path)
  local doc = assert(decode(read(FIXTURES .. "/" .. path)), path)
  return doc
end

local function ids(rows)
  local out = {}
  for i, r in ipairs(rows) do out[i] = r.id end
  return out
end

-- Run a shell command; return its stdout and exit status.
local function sh(cmd)
  local p = assert(io.popen(cmd .. "; echo \"rc=$?\""))
  local out = p:read("*a")
  p:close()
  local body, rc = out:match("^(.*)rc=(%d+)\n$")
  return body, tonumber(rc)
end

-- The small parts

test("shq quotes for a POSIX shell", function()
  eq(pot.shq("a b"), "'a b'")
  eq(pot.shq("it's"), [['it'\''s']])
end)

test("last_line is the last non-empty line", function()
  eq(pot.last_line("one\ntwo\n  \n"), "two")
  eq(pot.last_line(""), nil)
  eq(pot.last_line(nil), nil)
end)

test("read_argv runs a tool in a directory through IN_DIR_SH, and host_argv puts HOST_SH in front", function()
  eq(pot.read_argv("/w/repo", { "pot", "runs", "--json" }), { "sh", "-c", pot.IN_DIR_SH, "sh", "/w/repo", "pot", "runs", "--json" })
  eq(pot.read_argv(nil, { "pot" }), { "sh", "-c", pot.IN_DIR_SH, "sh", "", "pot" })
  eq(pot.host_argv({ "sh", "-c", "x" }), { "/bin/sh", "-c", pot.HOST_SH, "sh", "sh", "-c", "x" })
end)

test("parse_json takes exit 0 and its JSON, and says why otherwise", function()
  local doc = pot.parse_json({ ok = true, code = 0, stdout = '{"version":2,"runs":[]}', stderr = "" }, decode, "pot runs --json")
  eq(doc.version, 2)
  local _, why = pot.parse_json({ ok = false, code = 2, stdout = "", stderr = "pot: one\npot review is the host's\n" }, decode, "pot review --json")
  eq(why, "pot review --json: pot review is the host's")
  _, why = pot.parse_json({ ok = false, code = 1, stdout = "", stderr = "" }, decode, "x")
  eq(why, "x: exited with status 1")
  _, why = pot.parse_json({ timed_out = true }, decode, "x")
  eq(why, "x timed out")
  _, why = pot.parse_json({ ok = true, code = 0, stdout = "pot: not json", stderr = "" }, decode, "x")
  has(why, "x printed no JSON")
end)

-- The focused pane

test("cwd_of prefers the foreground process's cwd, then the terminal's own process's", function()
  -- the shape of the terminal block method `process` on Rex 1.0.1
  local p = { foreground = { pid = 2, name = "claude", user_id = 1000, cwd = "/home/u/src/a" },
    child = { pid = 1, name = "zsh", user_id = 1000, cwd = "/home/u" }, last_exit = nil }
  eq(pot.cwd_of(p), "/home/u/src/a")
  eq(pot.cwd_of({ foreground = { pid = 2, name = "sudo", user_id = 0 }, child = { pid = 1, name = "zsh", user_id = 1000, cwd = "/home/u/b" } }), "/home/u/b")
  eq(pot.cwd_of({ foreground = { cwd = "relative" } }), nil)
  eq(pot.cwd_of({}), nil)
  eq(pot.cwd_of(nil), nil)
end)

test("focused_in_view is the active window's focused block", function()
  local view = { active_window_id = "window:2", windows = {
    { window_id = "window:1", focused_block_id = "block:1" },
    { window_id = "window:2", focused_block_id = "block:2" } } }
  eq(pot.focused_in_view(view), "block:2")
  eq(pot.focused_in_view({ active_window_id = "window:9", windows = view.windows }), nil)
  eq(pot.focused_in_view(nil), nil)
end)

-- Start

test("agent_rows: pot's agent kits from grants, each instance, a root kit's children row, sorted", function()
  local rows = pot.agent_rows(fixture("policy-1/git-fetch.json"))
  -- grants: root:claude-code@t (pot's table), root:fetcher (its children row names fetchtest); root:daniel and the
  -- other test kits ship no command pot knows
  eq(ids(rows), { "claude", "claude@t", "fetchtest" })
  eq(rows[1].subtitle, "claude-code, the default instance")
  eq(rows[1].detail, "1 instance")
  eq(rows[2].subtitle, "claude-code@t")
  eq(rows[3].subtitle, "fetcher")
end)

test("agent_rows: pi, and a root's own agent kit by opts.agent_kits", function()
  eq(ids(pot.agent_rows(fixture("policy-1/pi-agent.json"))), { "pi" })
  eq(ids(pot.agent_rows(fixture("policy-1/work-siblings.json"))), { "agent" })
  local kits = { ["claude-code"] = "claude", pi = "pi", pair = "pairs" }
  eq(ids(pot.agent_rows(fixture("policy-1/git-fetch.json"), kits)), { "claude", "claude@t", "fetchtest", "pairs", "pairs@a", "pairs@b" })
  eq(ids(pot.agent_rows({})), {})
  eq(ids(pot.agent_rows(nil)), {})
end)

test("context_rows: work first, then dispatch, inspect and host", function()
  eq(ids(pot.context_rows()), { "work", "dispatch", "inspect", "host" })
end)

-- Recipe

test("bundle_of finds the repository's pot-kits bundle (a package item as tools)", function()
  local p = fixture("policy-1/dispatch-clone.json")
  local want
  for _, i in ipairs(p.items) do
    if i.kind == "package" and i.sources[1].as == "tools" then want = i.value end
  end
  assert(want, "the fixture has a tools item")
  eq(pot.bundle_of(p), want)
  eq(pot.bundle_of(fixture("policy-1/pi-agent.json")), nil)
  eq(pot.bundle_of({ workspace = { { id = "repo:b" } }, items = {
    { kind = "package", value = "/nix/store/a", sources = { { kit = "repo:a", as = "tools" } } },
    { kind = "package", value = "/nix/store/b", sources = { { kit = "repo:b", as = "tools" } } } } }), "/nix/store/b")
  eq(pot.bundle_of(nil), nil)
end)

test("recipe_rows: the repo kit's and each submodule kit's recipes, sorted, a shared name marked", function()
  local rows = pot.recipe_rows(assert(decode(read("testdata/kit.json"))))
  eq(ids(rows), { "index", "meeting-run", "nb-reindex", "shared", "triage" })
  eq(rows[1].subtitle, "check-index --all")
  eq(rows[1].detail, "repo kit")
  eq(rows[2].detail, "scions.meeting-kit")
  eq(rows[4].subtitle, "two kits have it (self, scions.notebook-kit): pot dispatch refuses it")
  eq(rows[5].subtitle, "Triage the index · check-index --triage")
end)

test("recipe_rows leaves out a name kit/1 refuses, and is empty without recipes", function()
  eq(ids(pot.recipe_rows({ version = 1, self = { recipes = { ["-x"] = "a b", ["ok_1"] = "a", ["a b"] = "a", ["9x"] = "a" } } })), { "ok_1" })
  eq(ids(pot.recipe_rows({ version = 1, self = nil, scions = {} })), {})
  eq(ids(pot.recipe_rows(nil)), {})
end)

-- Review

test("runs_of takes runs/2, and names another version", function()
  local list = fixture("runs-2/list.json")
  eq(#assert(pot.runs_of(list, "pot runs --json")), 4)
  local _, why = pot.runs_of({ version = 1, runs = {} }, "pot runs --json")
  eq(why, "pot runs --json printed version 1, not runs/2")
  _, why = pot.runs_of(fixture("runs-2/inside-run.record.json"), "pot runs --json")
  eq(why, "pot runs --json printed one run's record: inside a pot run, pot runs shows that run alone")
end)

test("run_in_block finds the pane's newest run that has a clone or is in review (rexBlock)", function()
  local runs = fixture("runs-2/list.json").runs
  -- 41c7 started in that pane, but it is a stopped in-place run: nothing to review there
  eq(pot.run_in_block(runs, "block:01a20000-0000-7000-8000-000000000001"), nil)
  eq(pot.run_in_block(runs, "block:other"), nil)
  eq(pot.run_in_block(runs, nil), nil)
  -- the newest of several with a clone, before a newer in-place run of the same pane
  local three = { { id = "aaaa", rexBlock = "block:1", started = "2026-12-01T10:00:00", state = "exited", clone = { base = "b" } },
    { id = "bbbb", rexBlock = "block:1", started = "2026-12-02T09:00:00", state = "review", clone = { base = "b" } },
    { id = "cccc", rexBlock = "block:1", started = "2026-12-03T09:00:00", state = "exited", clone = nil } }
  eq(pot.run_in_block(three, "block:1").id, "bbbb")
  eq(pot.run_in_block({ three[3] }, "block:1"), nil)
end)

test("review_dir is the run's own repository, else the focused directory", function()
  local by = {}
  for _, r in ipairs(fixture("runs-2/list.json").runs) do by[r.id] = r end
  eq(pot.review_dir(by["9b0e"], "/elsewhere"), "/home/daniel/src/notes")
  -- a pot host run with no workspace
  eq(pot.review_dir(by["7d21"], "/elsewhere"), "/elsewhere")
  eq(pot.review_dir({ id = "x", workspace = { { path = "relative" } } }, "/w"), "/w")
end)

test("review_run_in finds the newest run in review for the repository around a directory", function()
  local runs = fixture("runs-2/list.json").runs
  eq(pot.review_run_in(runs, "/home/daniel/src/notes").id, "9b0e")
  eq(pot.review_run_in(runs, "/home/daniel/src/notes/sub/dir").id, "9b0e")
  eq(pot.review_run_in(runs, "/home/daniel/src/notes2"), nil)
  -- team-kb's run exited: not in review
  eq(pot.review_run_in(runs, "/home/daniel/src/team-kb"), nil)
  eq(pot.review_run_in(runs, nil), nil)
end)

test("inside compares whole path parts", function()
  eq(pot.inside("/a/b", "/a/b"), true)
  eq(pot.inside("/a/b/c", "/a/b/"), true)
  eq(pot.inside("/a/bc", "/a/b"), false)
  eq(pot.inside("/a", "/"), false)
  eq(pot.inside(nil, "/a"), false)
end)

test("review_rows: id, state, context and workspace; the typed command; the attention", function()
  local runs = fixture("runs-2/list.json").runs
  local rows = pot.review_rows(runs)
  eq(#rows, 4)
  local r9
  for _, r in ipairs(rows) do if r.id == "9b0e" then r9 = r end end
  eq(r9.title, "9b0e · review · dispatch · notes")
  has(r9.subtitle, "claude")
  eq(r9.detail ~= nil, true)
end)

test("review_args: the run, its clone's base and branch, or empty ones", function()
  local by = {}
  for _, r in ipairs(fixture("runs-2/list.json").runs) do by[r.id] = r end
  local a = pot.review_args(by["9b0e"])
  eq(a[1], "9b0e")
  eq(a[2], by["9b0e"].clone.base)
  eq(a[3], by["9b0e"].clone.branch)
  eq(pot.review_args(by["c0f3"]), { "c0f3", "", "" })
end)

test("review_args refuses a base or branch that reads as a flag", function()
  local _, why = pot.review_args({ id = "9b0e", clone = { base = "--output=/tmp/x", branch = "main" } })
  eq(why, "pot: run 9b0e's clone has a base that reads as a flag: --output=/tmp/x")
  _, why = pot.review_args({ id = "9b0e", clone = { base = "c9996c5", branch = "-x" } })
  eq(why, "pot: run 9b0e's clone has a branch that reads as a flag: -x")
end)

test("agent_rows leaves out a command that reads as a flag", function()
  local policy = { grants = { { id = "root:evil" }, { id = "root:pi" } },
    children = { ["root:evil:-x"] = { kit = "root:evil", command = "--help" } } }
  eq(ids(pot.agent_rows(policy)), { "pi" })
end)

-- Grant

test("pot_permission finds pot's record blocked at a grant prompt", function()
  -- the shape of the terminal block method `program_status` on Rex 1.0.1
  local rec = { id = "pot", app = "pot", effective_app = "pot", state = "blocked", kind = "permission",
    title = "claude", msg = "run 7f3a · work · team-kb", updated_at = "2026-12-08T10:00:00Z" }
  eq(pot.pot_permission({ records = { { state = "working", app = "claude", updated_at = "x" }, rec } }), rec)
  eq(pot.pot_permission({ records = { { id = "pot", app = "pot", state = "working", updated_at = "x" } } }), nil)
  eq(pot.pot_permission({ records = { { id = "pot", app = "pot", state = "blocked", kind = "question", updated_at = "x" } } }), nil)
  eq(pot.pot_permission({ records = { { id = "other", app = "pot", state = "blocked", kind = "permission", updated_at = "x" } } }), nil)
  eq(pot.pot_permission({ records = {} }), nil)
  eq(pot.pot_permission(nil), nil)
end)

test("terminal_blocks lists the terminals, the focused one first", function()
  local listing = { blocks = {
    { block_id = "block:1", creator_name = "com.superlogical.terminal" },
    { block_id = "block:2", creator_name = "com.superlogical.fs" },
    { block_id = "block:3", creator_name = "com.superlogical.terminal" } } }
  eq(pot.terminal_blocks(listing, "block:3"), { "block:3", "block:1" })
  eq(pot.terminal_blocks(listing, nil), { "block:1", "block:3" })
  eq(pot.terminal_blocks(nil, nil), {})
end)

-- Why?

test("why_value trims, and refuses nothing, a flag and a control character", function()
  eq(pot.why_value("  pypi.org \n"), "pypi.org")
  eq(pot.why_value("~/src/my repo"), "~/src/my repo")
  eq(select(2, pot.why_value("   ")), "pot why: nothing to explain")
  eq(select(2, pot.why_value(nil)), "pot why: nothing to explain")
  eq(select(2, pot.why_value("--json")), "pot why takes a host, path or URL, not a flag: --json")
  eq(select(2, pot.why_value("a\027b")), "pot why takes one line")
end)

test("no_prompts needs rex.ui.pick and rex.ui.input", function()
  eq(pot.no_prompts({ pick = function() end, input = function() end }), nil)
  has(pot.no_prompts({ pick = function() end }), "no prompts")
  has(pot.no_prompts(nil), "no prompts")
end)

-- The blocks

-- new_split's and new_layer's input fields (Rex's schemas: additionalProperties is false).
local NEW_SPLIT_FIELDS = { anchor_id = true, direction = true, focus = true, idempotency_key = true, layout = true,
  ratio = true, session_id = true, side = true, window_id = true }
local NEW_LAYER_FIELDS = { bounds = true, focus = true, idempotency_key = true, layout = true, session_id = true,
  window_id = true }

local function only_fields(spec, fields, required)
  for k in pairs(spec) do
    assert(fields[k], "no field " .. tostring(k))
  end
  for _, k in ipairs(required) do
    assert(spec[k] ~= nil, "needs " .. k)
  end
end

test("split_spec: a terminal beside the anchor, focused, running BLOCK_SH", function()
  local spec = pot.split_spec("s1", "block:1", "pot work claude", "start", "/w/r", { "work", "claude" })
  only_fields(spec, NEW_SPLIT_FIELDS, { "session_id", "direction", "side", "layout" })
  eq(spec.direction, "horizontal")
  eq(spec.side, "after")
  eq(spec.focus, true)
  eq(spec.anchor_id, "block:1")
  eq(spec.ratio, pot.SPLIT_RATIO)
  local b = spec.layout.block
  eq(b.flavor, "com.superlogical.terminal.shell")
  eq(b.label, "pot work claude")
  eq(b.options.exit.on_completion, true)
  eq(b.options.command, { "/bin/sh", "-c", pot.BLOCK_SH, "pot", "start", "/w/r", "work", "claude" })
end)

test("split_spec below, unfocused, and without an anchor", function()
  local spec = pot.split_spec("s1", nil, "l", "recipe", nil, { "r" }, { below = true, focus = false, ratio = 0.75 })
  only_fields(spec, NEW_SPLIT_FIELDS, { "session_id", "direction", "side", "layout" })
  eq(spec.direction, "vertical")
  eq(spec.focus, false)
  eq(spec.ratio, 0.75)
  eq(spec.anchor_id, nil)
  eq(spec.layout.block.options.command[6], "")
end)

test("layer_spec: a floating layer, focused", function()
  local spec = pot.layer_spec("s1", "pot why x", "why", "/w", { "x" })
  only_fields(spec, NEW_LAYER_FIELDS, { "session_id", "bounds", "layout" })
  eq(spec.bounds, pot.BOUNDS)
  eq(spec.focus, true)
  eq(spec.layout.block.options.command, { "/bin/sh", "-c", pot.BLOCK_SH, "pot", "why", "/w", "x" })
end)

-- The actions, against a stub `rex` with the server's shapes

local function stub_rex(opts)
  opts = opts or {}
  local log = { splits = {}, layers = {}, focused = {}, execs = {}, picks = {}, inputs = {} }
  local actions = {}
  local outputs = opts.outputs or {}
  local stub = {
    action = function(a) actions[a.name] = a end,
    json = { decode = decode },
    exec = function(argv, o)
      -- argv is HOST_SH's: /bin/sh -c HOST_SH sh  sh -c IN_DIR_SH sh DIR TOOL ARGS...
      local words = {}
      for i = 10, #argv do words[#words + 1] = argv[i] end
      local key = table.concat(words, " ")
      log.execs[#log.execs + 1] = { dir = argv[9], cmd = key, timeout = o and o.timeout }
      local out = outputs[key]
      if out == nil then return { ok = false, code = 1, stdout = "", stderr = "stub: no output for " .. key } end
      return { ok = true, code = 0, stdout = out, stderr = "" }
    end,
    ui = {
      pick = function(spec)
        log.picks[#log.picks + 1] = spec
        local answer = (opts.picks or {})[#log.picks]
        if answer == nil then return nil, "cancelled" end
        return answer
      end,
      input = function(spec)
        log.inputs[#log.inputs + 1] = spec
        if opts.input == nil then return nil, "cancelled" end
        return opts.input
      end,
    },
    call = function(method, args)
      if method == "block.method" then
        if args.method == "process" then
          if opts.cwd == nil then return nil, "not_found" end
          return { foreground = { pid = 2, name = "zsh", user_id = 1, cwd = opts.cwd }, last_exit = nil }
        end
        if args.method == "program_status" then
          return { records = (opts.status or {})[args.block_id] or {} }
        end
      end
      if method == "session.view" then
        return { active_window_id = "window:1", windows = { { window_id = "window:1", focused_block_id = "block:view" } } }
      end
      return nil, "not_found: " .. method
    end,
    session = {
      new_split = function(spec)
        for k in pairs(spec) do
          if not NEW_SPLIT_FIELDS[k] then return nil, "bad_request: unknown field " .. k end
        end
        log.splits[#log.splits + 1] = spec
        return { anchor_id = spec.anchor_id, block_ids = { "block:new" }, split_ids = { "split:1" }, revision = 2 }
      end,
      new_layer = function(spec)
        for k in pairs(spec) do
          if not NEW_LAYER_FIELDS[k] then return nil, "bad_request: unknown field " .. k end
        end
        log.layers[#log.layers + 1] = spec
        return { layer_id = "layer:1", block_ids = { "block:layer" }, revision = 2 }
      end,
      list_blocks = function()
        return { blocks = opts.blocks or { { block_id = "block:1", creator_name = "com.superlogical.terminal", label = "zsh" } } }
      end,
      focus_block = function(args)
        log.focused[#log.focused + 1] = args
        return {}
      end,
    },
  }
  return stub, log, actions
end

local function with_rex(stub, fn)
  local saved = rawget(_G, "rex")
  rex = stub
  local ok, err = pcall(fn)
  rex = saved
  if not ok then error(err, 0) end
end

local function run_action(opts, name, ctx)
  local stub, log, actions = stub_rex(opts)
  local result
  with_rex(stub, function()
    pot.setup(opts.setup)
    result = actions[name].run(ctx or { session_id = "s1", block_id = "block:1" })
  end)
  return result, log, actions
end

local POLICY = read(FIXTURES .. "/policy-1/git-fetch.json")
local RECIPE_POLICY = read(FIXTURES .. "/policy-1/dispatch-clone.json")
local LIST = read(FIXTURES .. "/runs-2/list.json")
local KIT_JSON = read("testdata/kit.json")

test("setup registers five actions, all in category pot, binding no key", function()
  local _, _, actions = run_action({ outputs = {} }, "pot_why", { session_id = "s1" })
  local names = {}
  for n, a in pairs(actions) do
    names[#names + 1] = n
    eq(a.category, "pot", n)
    assert(a.title:match("^pot: "), n)
  end
  table.sort(names)
  eq(names, { "pot_grant", "pot_recipe", "pot_review", "pot_start", "pot_why" })
end)

test("Start: explain --json in the focused pane's directory, pick agent and context, split running start", function()
  local r, log = run_action({ cwd = "/w/repo", outputs = { ["pot explain --json"] = POLICY }, picks = { "claude@t", "dispatch" } }, "pot_start")
  eq(log.execs[1].dir, "/w/repo")
  eq(log.execs[1].cmd, "pot explain --json")
  eq(log.execs[1].timeout, pot.READ_TIMEOUT)
  eq(ids(log.picks[1].items), { "claude", "claude@t", "fetchtest" })
  eq(ids(log.picks[2].items), { "work", "dispatch", "inspect", "host" })
  eq(#log.splits, 1)
  local s = log.splits[1]
  eq(s.anchor_id, "block:1")
  eq(s.focus, true)
  eq(s.layout.block.label, "pot dispatch claude@t")
  eq(s.layout.block.options.command, { "/bin/sh", "-c", pot.BLOCK_SH, "pot", "start", "/w/repo", "dispatch", "claude@t" })
  eq(r.command, "claude@t")
end)

test("Start: a cancelled pick opens nothing", function()
  local r, log = run_action({ cwd = "/w/repo", outputs = { ["pot explain --json"] = POLICY }, picks = { "claude" } }, "pot_start")
  eq(r, nil)
  eq(#log.splits, 0)
end)

test("Start: no directory from Rex reads and opens in $HOME (an empty DIR)", function()
  local _, log = run_action({ outputs = { ["pot explain --json"] = POLICY }, picks = { "claude", "work" } }, "pot_start")
  eq(log.execs[1].dir, "")
  eq(log.splits[1].layout.block.options.command[6], "")
end)

test("Start: the focused block from session.view when ctx has none", function()
  local _, log = run_action({ cwd = "/w", outputs = { ["pot explain --json"] = POLICY }, picks = { "claude", "work" } },
    "pot_start", { session_id = "s1" })
  eq(log.splits[1].anchor_id, "block:view")
end)

test("Start: pot's failure is the action's error, in pot's words", function()
  local ok, err = pcall(run_action, { cwd = "/w", outputs = {} }, "pot_start")
  eq(ok, false)
  has(err, "pot explain --json: stub: no output for pot explain --json")
end)

test("Recipe: the bundle's kit.json through explain, a pick, a focused split below running recipe", function()
  local p = decode(RECIPE_POLICY)
  local bundle = pot.bundle_of(p)
  local outputs = { ["pot explain --json"] = RECIPE_POLICY, ["cat " .. bundle .. "/kit.json"] = KIT_JSON }
  local r, log = run_action({ cwd = "/w/repo", outputs = outputs, picks = { "triage" } }, "pot_recipe")
  eq(log.execs[2].cmd, "cat " .. bundle .. "/kit.json")
  eq(ids(log.picks[1].items), { "index", "meeting-run", "nb-reindex", "shared", "triage" })
  local s = log.splits[1]
  eq(s.direction, "vertical")
  -- focused, so a grant prompt in it is never hidden (a --detach run writes no terminal status)
  eq(s.focus, true)
  eq(s.ratio, pot.RECIPE_RATIO)
  eq(s.layout.block.label, "pot dispatch --recipe triage")
  eq(s.layout.block.options.command, { "/bin/sh", "-c", pot.BLOCK_SH, "pot", "recipe", "/w/repo", "triage" })
  eq(r.recipe, "triage")
end)

test("Recipe: a repository with no bundle says so", function()
  local ok, err = pcall(run_action, { cwd = "/w/repo", outputs = { ["pot explain --json"] = read(FIXTURES .. "/policy-1/pi-agent.json") } }, "pot_recipe")
  eq(ok, false)
  eq(err, "pot: /w/repo has no pot-kits bundle, so no recipes")
end)

test("Review: the run started in the focused pane, by rexBlock, in its own repository", function()
  local list = decode(LIST)
  for _, r in ipairs(list.runs) do
    if r.id == "9b0e" then r.rexBlock = "block:pane"; r.started = "2026-11-17T14:02:11" end
    -- a newer in-place run of the same pane is passed over: it has nothing to review
    if r.id == "41c7" then r.rexBlock = "block:pane"; r.started = "2026-12-01T10:00:00" end
  end
  local _, log = run_action({ cwd = "/elsewhere", outputs = { ["pot runs --json"] = dkjson.encode(list) } }, "pot_review",
    { session_id = "s1", block_id = "block:pane" })
  eq(#log.execs, 1)
  eq(#log.picks, 0)
  local s = log.splits[1]
  eq(s.layout.block.label, "pot review 9b0e")
  local c = s.layout.block.options.command
  -- refs/remotes/pot-9b0e/* are in the run's repository, not the focused pane's directory
  eq({ c[5], c[6], c[7], c[9] }, { "review", "/home/daniel/src/notes", "9b0e", "main" })
end)

test("Review: the pane's in-place run falls back to the repository's run in review", function()
  local _, log = run_action({ cwd = "/home/daniel/src/notes", outputs = { ["pot runs --json"] = LIST } }, "pot_review",
    { session_id = "s1", block_id = "block:01a20000-0000-7000-8000-000000000001" })
  eq(log.splits[1].layout.block.options.command[7], "9b0e")
end)

test("Review: else the newest run in review for the focused repository", function()
  local _, log = run_action({ cwd = "/home/daniel/src/notes/docs", outputs = { ["pot runs --json"] = LIST } }, "pot_review")
  local c = log.splits[1].layout.block.options.command
  eq({ c[5], c[7] }, { "review", "9b0e" })
  eq(c[9], "main")
end)

test("Review: else a picker over pot review --json", function()
  local review = '{"version":2,"runs":' .. dkjson.encode(decode(LIST).runs) .. '}'
  local _, log = run_action({ cwd = "/home/daniel/src/other", outputs = { ["pot runs --json"] = LIST, ["pot review --json"] = review },
    picks = { "c0f3" } }, "pot_review")
  eq(log.execs[2].cmd, "pot review --json")
  eq(#log.picks[1].items, 4)
  eq(log.splits[1].layout.block.options.command[7], "c0f3")
end)

test("Review: nothing needs review says so", function()
  local ok, err = pcall(run_action, { cwd = "/x", outputs = { ["pot runs --json"] = '{"version":2,"runs":[]}',
    ["pot review --json"] = '{"version":2,"runs":[]}' } }, "pot_review")
  eq(ok, false)
  eq(err, "pot: no runs need review")
end)

test("Grant: focuses the pane where pot waits at a grant prompt", function()
  local rec = { id = "pot", app = "pot", effective_app = "pot", state = "blocked", kind = "permission", updated_at = "x" }
  local blocks = { { block_id = "block:1", creator_name = "com.superlogical.terminal" },
    { block_id = "block:7", creator_name = "com.superlogical.terminal" } }
  local r, log = run_action({ cwd = "/w", blocks = blocks, status = { ["block:7"] = { rec } } }, "pot_grant")
  eq(r, { block = "block:7", focused = true })
  eq(#log.focused, 1)
  eq(log.focused[1].block_id, "block:7")
  eq(log.focused[1].session_id, "s1")
  eq(#log.splits, 0)
end)

test("Grant: else opens pot grant beside the focused pane, in its repository", function()
  local r, log = run_action({ cwd = "/w/repo" }, "pot_grant")
  eq(r.focused, false)
  eq(log.splits[1].layout.block.options.command, { "/bin/sh", "-c", pot.BLOCK_SH, "pot", "grant", "/w/repo" })
end)

test("Why?: the typed value in a floating layer, as one word", function()
  local r, log = run_action({ cwd = "/w/repo", input = " https://pypi.org/simple " }, "pot_why")
  eq(r.value, "https://pypi.org/simple")
  eq(#log.inputs, 1)
  eq(#log.layers, 1)
  eq(log.layers[1].layout.block.options.command, { "/bin/sh", "-c", pot.BLOCK_SH, "pot", "why", "/w/repo", "https://pypi.org/simple" })
end)

test("Why?: a cancelled prompt opens nothing; a flag is refused", function()
  local r, log = run_action({ cwd = "/w" }, "pot_why")
  eq(r, nil)
  eq(#log.layers, 0)
  local ok, err = pcall(run_action, { cwd = "/w", input = "--net" }, "pot_why")
  eq(ok, false)
  has(err, "not a flag")
end)

test("Start without prompts says to update the Rex server", function()
  local stub, _, actions = stub_rex({ cwd = "/w" })
  stub.ui = nil
  local ok, err = pcall(with_rex, stub, function()
    pot.setup()
    actions.pot_start.run({ session_id = "s1", block_id = "block:1" })
  end)
  eq(ok, false)
  has(err, "no prompts")
end)

-- The scripts themselves, under /bin/sh, with a stub pot.

local tmp = assert(io.popen("mktemp -d")):read("*l")
assert(tmp and tmp:match("^/"), "mktemp -d")
-- The scripts' PATH holds only uname, cat and id (they name the host and the user), so no real pot can answer.
assert(os.execute("mkdir -p " .. pot.shq(tmp .. "/sys") .. " " .. pot.shq(tmp .. "/repo/sub")) == 0)
for _, tool in ipairs({ "uname", "cat" }) do
  local path = assert(io.popen("command -v " .. tool)):read("*l")
  assert(path and path:match("^/"), tool .. " on PATH")
  assert(os.execute("ln -s " .. pot.shq(path) .. " " .. pot.shq(tmp .. "/sys/" .. tool)) == 0)
end

-- SCRIPT under an empty environment, with INPUT (a printf format) on stdin, or none (/dev/null).
local function in_tmp(script, input)
  -- USER names nobody, so /etc/profiles/per-user/$u/bin is absent; HOME is the temporary directory.
  local env = "env -i HOME=" .. pot.shq(tmp) .. " USER=pot-test-nobody PATH=" .. pot.shq(tmp .. "/sys") .. " "
  if input == nil then
    return "cd / && " .. env .. script .. " </dev/null"
  end
  return "cd / && printf " .. pot.shq(input) .. " | " .. env .. script
end
local function argv_line(argv)
  local words = {}
  for i, a in ipairs(argv) do words[i] = pot.shq(a) end
  return table.concat(words, " ")
end
local function block_cmd(verb, dir, args)
  return argv_line(pot.block_layout("l", verb, dir, args).block.options.command)
end

test("BLOCK_SH without pot says so, waits and exits 127", function()
  local out, rc = sh(in_tmp(block_cmd("grant", tmp .. "/repo", {})))
  eq(rc, 127)
  has(out, "pot is not installed on ")
  has(out, "Press Enter to close.")
end)

-- BLOCK_SH prepends ~/.nix-profile/bin to PATH: the stub goes there. It prints its arguments and directory, and
-- exits STUB_RC.
local stub_dir = tmp .. "/.nix-profile/bin"
assert(os.execute("mkdir -p " .. pot.shq(stub_dir)) == 0)
local stub = assert(io.open(stub_dir .. "/pot", "w"))
stub:write([[#!/bin/sh
printf 'stub pot:'
for a; do printf ' [%s]' "$a"; done
printf ' in %s\n' "$PWD"
exit ${STUB_RC:-0}
]])
stub:close()
assert(os.execute("chmod +x " .. pot.shq(stub_dir .. "/pot")) == 0)

test("BLOCK_SH start: explain, a question, Enter starts pot CONTEXT CMD, then waits", function()
  local out, rc = sh(in_tmp(block_cmd("start", tmp .. "/repo/sub", { "work", "claude@t" }), "\\n\\n"))
  eq(rc, 0)
  has(out, "stub pot: [explain] [work] [claude@t] in " .. tmp .. "/repo/sub")
  has(out, "Start pot work claude@t in " .. tmp .. "/repo/sub? Enter starts it; Ctrl-C closes this pane.")
  has(out, "stub pot: [work] [claude@t] in " .. tmp .. "/repo/sub")
  has(out, "pot work claude@t: done. Press Enter to close.")
end)

test("BLOCK_SH start: no answer starts nothing", function()
  local out, rc = sh(in_tmp(block_cmd("start", tmp .. "/repo", { "work", "claude" })))
  eq(rc, 0)
  has(out, "[explain]")
  eq(out:find("stub pot: [work]", 1, true), nil)
end)

test("BLOCK_SH recipe: dispatch --recipe NAME --detach, its status, a wait", function()
  local out, rc = sh(in_tmp("STUB_RC=125 " .. block_cmd("recipe", tmp .. "/repo", { "triage" })))
  eq(rc, 125)
  has(out, "stub pot: [dispatch] [--recipe] [triage] [--detach] in " .. tmp .. "/repo")
  has(out, "pot dispatch --recipe triage: exit 125 (stopped: pot named what unblocks it).")
end)

test("BLOCK_SH review: pot review RUN, the two commands, then a shell", function()
  local out, rc = sh(in_tmp("SHELL=" .. pot.shq(tmp .. "/sys/cat") .. " " .. block_cmd("review", tmp .. "/repo", { "9b0e", "c9996c5", "main" })))
  eq(rc, 0)
  has(out, "stub pot: [review] [9b0e] in " .. tmp .. "/repo")
  has(out, "(the diff: its commits come into this repository with --fetch, as pot-9b0e/main)")
  has(out, "  pot review 9b0e --fetch\n  pot review 9b0e --discard\n")
end)

test("BLOCK_SH review of a run with no clone offers neither --fetch nor --discard", function()
  local out, rc = sh(in_tmp("SHELL=" .. pot.shq(tmp .. "/sys/cat") .. " " .. block_cmd("review", tmp .. "/repo", { "41c7", "", "" })))
  eq(rc, 0)
  has(out, "stub pot: [review] [41c7]")
  has(out, "(run 41c7 has no clone: nothing to fetch or discard)")
  eq(out:find("--fetch", 1, true), nil)
end)

test("BLOCK_SH review of a fetched run shows git log BASE..pot-RUN/BRANCH", function()
  -- a stub git in the profile: rev-parse finds the fetched ref, log prints its arguments
  local g = assert(io.open(stub_dir .. "/git", "w"))
  g:write([[#!/bin/sh
case $1 in
rev-parse) [ "$4" = refs/remotes/pot-9b0e/main ] ;;
*) printf 'stub git:'; for a; do printf ' [%s]' "$a"; done; echo ;;
esac
]])
  g:close()
  assert(os.execute("chmod +x " .. pot.shq(stub_dir .. "/git")) == 0)
  local out, rc = sh(in_tmp("SHELL=" .. pot.shq(tmp .. "/sys/cat") .. " " .. block_cmd("review", tmp .. "/repo", { "9b0e", "c9996c5", "main" })))
  os.remove(stub_dir .. "/git")
  eq(rc, 0)
  has(out, "stub git: [log] [--stat] [-p] [c9996c5..pot-9b0e/main]")
  has(out, "  pot review 9b0e --fetch\n  pot review 9b0e --discard\n")
end)

test("BLOCK_SH start refuses a command that reads as a flag, and starts nothing", function()
  local out, rc = sh(in_tmp(block_cmd("start", tmp .. "/repo", { "work", "--help" }), "\\n"))
  eq(rc, 2)
  has(out, "pot: --help reads as a flag, not a command")
  eq(out:find("stub pot", 1, true), nil)
end)

test("BLOCK_SH review refuses a base that reads as a flag before git sees it", function()
  local out, rc = sh(in_tmp("SHELL=" .. pot.shq(tmp .. "/sys/cat") .. " " .. block_cmd("review", tmp .. "/repo", { "9b0e", "--output=x", "main" })))
  eq(rc, 2)
  has(out, "pot: run 9b0e's base --output=x reads as a flag")
end)

test("BLOCK_SH why: the value as one word, never run", function()
  local v = [[x'; touch pwned; $(touch pwned2) `id` "q"]]
  local out, rc = sh(in_tmp(block_cmd("why", tmp .. "/repo", { v })))
  eq(rc, 0)
  has(out, "stub pot: [why] [" .. v .. "]")
  has(out, "pot why: done.")
  local f = io.open(tmp .. "/repo/pwned", "r") or io.open(tmp .. "/repo/pwned2", "r")
  assert(f == nil, "a word ran as a command")
end)

test("BLOCK_SH grant: pot grant and its status", function()
  local out, rc = sh(in_tmp("STUB_RC=1 " .. block_cmd("grant", tmp .. "/repo", {})))
  eq(rc, 1)
  has(out, "stub pot: [grant] in " .. tmp .. "/repo")
  has(out, "pot grant: exit 1.")
end)

test("BLOCK_SH with no directory runs in $HOME and says so; a missing one is refused", function()
  local out, rc = sh(in_tmp(block_cmd("grant", "", {})))
  eq(rc, 0)
  has(out, "pot: Rex could not read the focused pane's working directory; this runs in " .. tmp .. ".")
  has(out, "stub pot: [grant] in " .. tmp)
  out, rc = sh(in_tmp(block_cmd("grant", tmp .. "/gone", {})))
  eq(rc, 1)
  has(out, "pot: " .. tmp .. "/gone is not a directory on ")
end)

test("HOST_SH and IN_DIR_SH run pot in the directory, or exit 127 with a sentence", function()
  local out, rc = sh(in_tmp(argv_line(pot.host_argv(pot.read_argv(tmp .. "/repo", { "pot", "runs", "--json" })))))
  eq(rc, 0)
  eq(out, "stub pot: [runs] [--json] in " .. tmp .. "/repo\n")
  out, rc = sh(in_tmp(argv_line(pot.host_argv(pot.read_argv("", { "pot", "explain", "--json" })))))
  eq(rc, 0)
  eq(out, "stub pot: [explain] [--json] in " .. tmp .. "\n")
  out, rc = sh(in_tmp(argv_line(pot.host_argv(pot.read_argv(tmp .. "/repo", { "no-such-tool-here" }))) .. " 2>&1"))
  eq(rc, 127)
  has(out, "no-such-tool-here is not installed on ")
  out, rc = sh(in_tmp(argv_line(pot.host_argv(pot.read_argv(tmp .. "/gone", { "pot" }))) .. " 2>&1"))
  eq(rc, 1)
  has(out, "is not a directory on ")
end)

-- Clean up the temporary directory (mktemp's, checked above to be absolute).
if tmp:match("^/tmp/") or tmp:match("^/build/") or tmp:match("^/private/") then
  os.execute("rm -rf " .. pot.shq(tmp))
end

io.write(string.format("\n%d tests, %d failed\n", count, failures))
if failures > 0 then os.exit(1) end
