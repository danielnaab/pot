# Changelog

pot's releases, from 0.1.0. Below 1.0, each `0.y` series is its own major: a `0.(y+1)` may change a contract,
and a patch never does. Until 0.1.0 pot shipped inside graft; its history up to graft v2.21.x is in
[graft's CHANGELOG](https://github.com/danielnaab/graft/blob/v2/CHANGELOG.md) (the entries that name pot, from
v2.14.0's `sandbox` on).

## Unreleased

### Fixed

- **A context with no network gets no MCP key.** `network = "none"` dropped the MCP server's host but still bound the
  `mcp` capability, so a run that could not reach the server was given its key. The request is now not in effect
  (`why`: `context NAME has no network`), never bound, its key file not checked at start, and its variable not
  carried (`pot why VAR`); the startup line says `mcp: no network (context NAME)` when the run would otherwise have
  had it (granted and bound). Withheld comes first. Digests and grant status do not move.
- **`pot why VAR` answers from the run's context for a variable it keeps out.** A variable that a withheld capability
  (inspect's view included, so `inspect` and a context extending it) or an MCP binding in a context with no network
  would carry was answered as an unknown variable, `MK is not in this run.` with a `--env MK` fix that would hand
  the run the key the context keeps out. It now says why, as `pot why CAPABILITY` does: `pot (researcher): MK would
  be carried by cc's mcp (bindings.mcp."m"), withheld by context researcher (the inspect view)` (or `… not
  delivered: context NAME has no network`), with no fix.
- **The run's README describes a clone as `pot explain` does.** It said only `access read` of a read clone, which
  reads as a read-only workspace. In clone mode its first line now says `access read (scratch clone)` (or `write`),
  and a line says the clone is writable whatever the access, the checkout is not in the run, its commits come back
  for review and no branch of the checkout moves until they are fetched; with read access, also that siblings run
  read and a clone that left nothing is discarded at the end (bubblewrap's README and Seatbelt's).

## v0.18.0 - 2026-12-31

### Added

- **`withhold`: a context keeps named capabilities out of its runs.** `programs.pot.contexts.reviewer = { extends =
  "dispatch"; access = "read"; withhold = [ "git.sign" "mcp" ]; };` gives a reviewer no host-signed commits and no MCP
  server, though its agent kit requests them and their grants hold them. Each name is a capability's, reserved ones
  included (an unknown one is refused: `pot: context NAME: withhold: X is not a capability (…)`); a context of mode
  `none` with a non-empty `withhold` is refused, inspect's floor included (a root can't make `inspect`, or a context
  extending it, a host context). It overrides along `extends`, as every field does (repeat the list
  to extend it). A withheld request is not in effect (`why`: `withheld by context NAME`, ahead of `not granted` and
  `no binding`) and is never bound, so no backend sets it up, its key file is not checked at start, siblings and hook
  commands (composed in the run's context) do not get it, and `pot why VAR` does not call its variable carried.
  Digests and grant status do not move. `pot explain`'s context row says `; withholds git.sign mcp`; the startup line
  says `git.sign withheld (context reviewer)` when it removed one the run would otherwise have had; `pot why
  git.sign` (any capability's name) answers from the run's items: in effect with its binding, withheld and where,
  not granted, or no binding; for `nix`, that answer comes before the program's (or, where a folder `nix` is here, the
  path's) when the capability is not carried out. policy.json/1 is unchanged (a new `why` value).

### Changed

- **inspect withholds `git.sign` too.** inspect's view, in `inspect` and any context extending it, already had no
  MCP; it now withholds `git.sign` as well, so an inspect run's commits are not signed by the host. Both are a
  property of the view: `withhold` can't give them back. Its MCP item's `why` is now `withheld by context inspect`
  (was `inspect has no MCP`).
- **A clone context with read access is described as it is.** `pot explain` said `clone, access read` and a
  `(read)` workspace, though the clone is writable. Its context row now says `clone (scratch)`, its workspace row
  `scratch clone, writable; your checkout is not in the run` (with read access, also `siblings run read, and the clone
  is discarded at the end if it left nothing`), and its limits row `access read in a scratch clone: the clone is
  writable, nothing in it protected; siblings run read`; a flag-narrowed access on the startup line says `access read
  (scratch clone)`.

## v0.17.0 - 2026-12-26

### Added

- **`git.sign`: the host signs a run's commits as it makes them.** A run granted `git.sign` under a root with
  `bindings."git.sign"."*" = { key.file = "~/.ssh/agent_signing"; }` (or `key.agent = true` with `key.public`)
  commits signed, in place and in a clone, so the ids it reports are final: no re-signing rebase. The run's
  `~/.gitconfig` signs commits through a `pot-sign` shim (`gpg.ssh.program`, `user.signingkey = key::<public key>`);
  the run's broker signs, with host `ssh-keygen` (or your `gpg.ssh.program`), only a commit object in namespace
  `git`, under 1 MiB, with no signature, `encoding` or other extra header, whose committer is the run's identity (the
  host user's `user.name` and `user.email`, so the host user is the committer of a relay-signed commit), whose first
  `Pot-Run:` trailer (git's parser, on the host) is the run's id, whose tree and parents are in the run's repository
  as its object folder was when the run started (no link) and with no object alternates at all, and at most 1000 a
  run; after 100 refusals, and past 4 connections at once, it answers busy, and a connection idle for 30 seconds is
  closed. Each refusal fails the commit with its reason and goes
  to the run's denials. A race remains: the run can watch its own object folder (inotify) and so time a link
  swapped in and out between the broker's checks; each win is at most one commit over an object whose id it already
  knows, or one bit of existence, bounded by the 100-refusal and 1000-signature caps, until host git's `cat-file`
  runs in a sandbox that mounts only the run's repository.
  pot never reads the private key, and it never enters the run. The run's `after` event gains `signed`, the ids the
  host signed (runs/2: a key a log's event may gain), and so does the runs/2 record, `pot runs ID --json` (read live
  from the run's log while it runs, so a lead can check a live worker's branch; absent without the binding; `pot runs
  ID` counts them); a commit counts as unsigned unless its id is there, so the
  exit line's re-signing hint and `pot review --fetch`'s `sign:` line drop for commits the host signed. For such a
  commit, trailer/1's `Pot-Run:` is one the host checked. policy.json/1 gains the values `git.sign` and
  `/run/pot/sign.sock`. Bubblewrap and Seatbelt; under the container and msb backends the capability is not
  carried out yet (`git.sign is bound under bubblewrap and Seatbelt only in this release`). Without a binding,
  nothing changes. `pot doctor` lists the binding, marked when its public key is missing.

## v0.16.0 - 2026-12-25

### Changed

- **A read-only clone run that leaves nothing has its clone discarded at its end.** A `pot dispatch` or `pot
  --clone` run whose command had read access (a kit command or recipe with `access = "read"`, or `--access read`)
  and left nothing kept a clone with nothing to review for `clones.keepDays` (a post-commit gate dispatching a
  read-only check after every commit held gigabytes of them). When the host's look finds no commits on any ref or
  in a submodule, a count of 0 uncommitted files (a look that could not count them keeps the clone), no new ref, no
  fetch failure and no ATTENTION item, pot discards the clone by `pot review ID --discard`'s steps, whatever the exit
  status: the backend's cleanup first, its plain `cleanup` (never msb's `cleanup --discard`, which may remove a VM's
  uncollected commits), and the clone kept whole if that fails. The log stays; the exit line says `pot: run 1ac1 · no commits; read-only, its clone discarded: pot runs
  1ac1`, and runs/2's `discard` event has a new `why`, `clean`. Write-access runs are unchanged.

### Fixed

- **A cleanup that left a live run alone no longer reads as done.** When another pot still held a run's
  placeholders' list, the backend's cleanup was skipped and reported as exit 0, so `pot review ID --discard` and
  pruning went on as if the run were cleaned. It now reads as `it is still running`, and nothing of the run is
  removed.

## v0.15.2 - 2026-12-25

### Fixed

- **`exportsFacts` evaluates read-only.** kitsFor read pot's version from `potSrc` (a store path) at evaluation, so
  `nix flake check --no-build`, which copies nothing into the store, failed on a machine that had never built that
  path: `path '/nix/store/…-pot' is not valid`. `tuteur ci check` runs exactly that on a fresh CI runner, for any
  repository whose kits declare a recipe. kitsFor now takes the version flake.nix reads from `core/pot.py`
  (pot-lib/1's arguments are unchanged).

## v0.15.1 - 2026-12-25

### Fixed

- **A `pot dispatch` clone checks out nested submodules** (a submodule's own, at any depth), so a gate run with
  `pot dispatch --recipe NAME` in a repository with nested submodules writes its [check/1](contracts/check-1.md) line
  (0.15.0 refused it, `no_fact: "submodules missing"`). Each nested one is cloned from its parent's module folder in
  your repository (`.git/modules/a/modules/b`) by the first level's rules: its gitlink's commit alone, on a detached `HEAD`, its
  URLs without credentials, no hooks; its commits come back with `pot review ID --fetch`, into its own
  `refs/remotes/pot-<id>/*`. One your repository never initialised (or only in a linked worktree), or whose gitlink
  commit its module folder lacks, is still left out and still refuses the line, as is one whose `.gitmodules` name
  equals, contains or lies inside another submodule's module folder. A clone whose submodules' git directories can't
  be moved into its `.git/modules`, or whose git directory lands under another name than its own (two `.gitmodules`
  sections for one path), is refused as a whole (`the clone failed: …`). runs/2's `clone.nested` and the
  `its own submodules are not cloned` note now name only the submodules with such a submodule left out.
- **`pot review ID --fetch` works when a submodule's folder is gone from your working tree** (or a nested one's
  parent folder): it takes each submodule from the clone's record and fetches with the module folder as git directory
  and work tree, where it ran git inside the folder and failed.
- **A submodule's clone holds its gitlink's commit and that commit's history, and nothing else of your module
  folder**, at every depth. It was
  a clone of the module folder: your other branches there came along as `refs/remotes/origin/*`, with their tags
  and objects, so a run could read a branch you never pushed. It is now a fresh repository, in the module folder's object format (SHA-1 or
  SHA-256), that fetches the gitlink's commit alone (no ref, no tag), checked out on a detached `HEAD`; its `origin` is the `.gitmodules` URL
  without credentials, and a submodule with no URL there has none (it was your module folder's path). A known
  limit: a blobless submodule (`--filter=blob:none`) can't give its commit alone, so it is left out (no check/1
  line), where 0.15.0 cloned it.
- **A commit a run makes in a shallow repository (the top one or a submodule) is a staging failure, said**, where it
  was left out silently: git rejects it ("shallow roots are not allowed to be updated") and still exits 0, so the
  run looked as if it had made no commit there (a shallow top repository's clone is shallow too, the same way). The
  ref is now checked after each staging fetch, at every level; the commit stays in the clone, the run stays in
  review with `fetch failed: …`, and a gate's run then writes no check/1 line. Any
  staging failure now refuses the line (`write failed`: `the run's staging failed (…), so what it left is not
  known`), a failed host look too; before, one with the top's `HEAD` staged still got a line. A shallow submodule itself is
  cloned shallow, with its shallow roots, so git can read it.
- **A SHA-256 repository's run stages its commits.** Each staging repository (bubblewrap, Seatbelt, the container
  backend and msb) was made SHA-1, so every SHA-256 run's staging failed, the top's included. It now takes the
  object format of the repository it stages from.

## v0.15.0 - 2026-12-24

### Added

- **Kit 1.3: a recipe's typed `params` and `produces`** ([kit/1: Params](contracts/kit-1.md#params)). pot reads 1.3
  at run start, and its kitsFor when it writes a bundle. A recipe in 1.3 is `{ run; description; params; produces;
  }`: each param has a `type` (`string`, `bool`, `int`, `date`, `path`, `enum`, `set`, no free JSON), exactly one
  of `flag` and `position`, and optionally `required`, `default`, `description`, `pattern` (for `string` and `path`,
  matched against the whole value, never searched) and `options` (for `enum` and `set`). `produces` is absent or
  `"check/1"`. A malformed param is refused where recipes are checked, naming the field
  (`pot: FILE: recipes.N.params.P.type: one of string, bool, int, date, path, enum, set`); `params` or `produces` in
  a 1.2 kit: `pot: FILE: recipes.N.params is kit 1.3's (version = "1.3")`. Values never add reach: a `path` is a word
  in the argv, and params change no grant item or digest. A flag's `string` or `path` value (or default) that starts
  with `-` needs a `pattern` that allows it (`a value that starts with - (give a pattern that allows it)`), so no string or
  path value is read as an option; a recipe with params has no `--` in its `run` (`pot: FILE: recipes.N: a recipe
  with params has no -- in its run (pot inserts it before the positionals)`); a `set` positional comes last (`pot: FILE: recipes.N.params.P: a set positional comes last`),
  as does an optional positional with no default; a description, option or pattern holds no ASCII control character
  (C0 or DEL), the same in kitsFor's evaluation and at build. A producer's own recipe (kitsFor's `recipes`) takes
  neither: `pot: kitsFor: recipes.N.params: only a kit's recipe takes params and produces (a producer's own recipe is
  not an export)`.
- **`pot dispatch --recipe NAME --params JSON`** ([dispatch](docs/reference/pot.md#dispatch)). One JSON object of the
  recipe's params, checked against the kit in the bundle at the base, defaults filled in, appended to the recipe's
  words as a list (flag params by name, then `--` and the positionals by position). Without it the recipe gets `{}`.
  A value that is not a JSON object, an unknown key, a missing required param or a bad value is refused with exit 2
  and nothing starts (`pot (dispatch): recipe N needs param K`, `pot (dispatch): param K of recipe N: an int`);
  `--params` without `--recipe`: `pot: --params JSON goes with --recipe NAME`.
- **`pot exports --json` and `pot exports --argv NAME [--params JSON]`** ([pot exports](docs/reference/pot.md#pot-exports)).
  `--json` prints [exports/1](contracts/exports-1.md) (a new contract, with a schema and fixtures) for the working
  tree's bundle, as `pot grant` reads it: the repo kit's and submodule kits' recipes, never a producer's own, with
  their params and what each produces, computed from `kit.json` (so an older bundle works too), `"exports": []` with
  none. `--argv` prints the argv a dispatch of the recipe would run, after the same checks, and starts nothing.
  Usage: `pot exports --json, or pot exports --argv NAME [--params JSON]` (exit 2); outside a repository: `pot
  (exports): DIR is not inside a git repository` (exit 2); inside a run: `pot exports runs on the host: it builds the
  repository's kits`.
- **check/1's writer: a gate's result as a git note** ([The check/1 note](docs/reference/pot.md#the-check1-note),
  [check/1](contracts/check-1.md), a new contract, with a schema and fixtures). When a `pot dispatch --recipe` run of
  a recipe that produces `check/1` ends, pot's host side appends one line (pass or fail, the export, its kit, the
  params digest, the host, the run, its UTC times) to the note on the base commit's tree in
  `refs/notes/facts/check-1` of the repository dispatch ran from, never the clone: after the `exit` is logged,
  append only, signed when `commit.gpgsign` is true, never pushed (grove pushes). No line when in doubt: under
  msb, which cannot report the clone's `HEAD`; when the backend never ran the sandbox, or the command could not
  run (126, 127); when the run was interrupted (a hang-up or `SIGTERM` pot passed on, a ^C, or the command ended of
  one: 129, 130, 131, 137, 143); when a submodule of the base's tree is not checked out in the clone; when the run's `HEAD` moved (the staged `refs/pot/head` is not the base; under bubblewrap,
  Seatbelt and the container none is a moved `HEAD` too); or when the write failed (each reason ends the run with one stderr line, `pot: run RID: no check/1 note: REASON`; a failed write's: `pot: run RID: no check/1 note: WHY`: git's first
  error line, `the run's staging failed, so the HEAD it left is not known`, or `its after event is pending (pot runs
  RID completes it)`). Git's calls get no stdin and end after 120 seconds, so a key that waits for a passphrase
  never holds the run's end. `just NAME` in place writes no note.
- **`exports.facts.json` in the bundle, and kitsFor's `passthru.exportsFacts`** ([pot-kits/1](contracts/pot-kits-1.md),
  [pot-lib/1](contracts/pot-lib-1.md)). The bundle holds exports/1's canonical bytes beside `kits.just`, and
  `passthru.exportsFacts` gives them as a string from `nix eval` alone, for a producer to write and compare as it
  does `kits.just`; `""` and no file when the kits declare no recipe. pot-kits stays version 1: a new file in the
  bundle, which every earlier pot ignores.
- **runs/2: `export`, `params_digest`, `produces` and `subject` on a recipe run's `start` event, and `no_fact` on its
  `after` event** ([runs/2](contracts/runs-2.md)). A `pot dispatch --recipe` run's `start` names the recipe and the
  digest of its params after defaults, and for a gate the contract it produces and the base's full commit and tree;
  the `after` event, logged after pot's attempt at the note, says why there is none: `interrupted` (a hang-up,
  `SIGTERM` or ^C, or exit 129, 130, 131, 137 or 143), `not started` (the backend failed before the sandbox, the container engine exited 125, or exit 126
  or 127), `submodules missing` (a gitlink of the base's tree, nested ones included, with no checkout in
  the clone), `head unknown`
  (msb, whose bundle cannot say where `HEAD` is: no line there), `head moved` or `write failed` (also when `pot runs` completes the `after` event later: pot writes a note only at the run's own
  end). A recipe run stopped for a grant (125) names its export too. These are keys added within runs/2, which stays
  version 2: the record is unchanged.
- **`exports` is a verb,** so mkRoot refuses a context of that name: `pot: mkRoot: a context may not be named like a
  pot verb: exports`.

### Changed

- **The kit version refusals list 1.3:** `pot: FILE: kit version 1.4 is newer than this pot reads (1.0, 1.1, 1.2,
  1.3): take a newer pot`, and `pot: FILE: kit version 'X': this pot reads kit 1.0, 1.1, 1.2 and 1.3`.

### Fixed

- **A kit 1.0's malformed `memory` is a manifest error**, at start and in `pot grant`: `pot: FILE (KIT):
  commands.NAME.memory: { at = "~/run/path"; host = "~/host/dir"; }` (or `…: at must be in the run's HOME`), where a
  `memory` without `at` or `host`, or not an attribute set, stopped pot with a traceback.
- **A `null` in a merged repo kit's part is a field not given**
  ([Merge rules](docs/reference/pot.md#merge-rules)): a `repoKits` entry's `protect = null` erased the `protect`
  merged from the repository's own kit, and a `null` nested in `requests` or a command conflicted with, or broke
  on, another part's value. A single kit always read `null` so.
- **The docs no longer call the container backend unreleased.** It, `defaultBackend`, its siblings and
  `~/.config/containers` in the default hidden list shipped in 0.3.0; the reference now says so.

## v0.14.1 - 2026-12-23

### Fixed

- **A closed terminal pane no longer leaves a `pot host` or bubblewrap run `lost`.** pot had no handler for `SIGHUP`
  or `SIGTERM`, so a run whose pane closed (the shell hangs up its jobs) died before it logged `exit` and the after
  look, and a command in its own process group outlived it when only pot was signalled. pot now passes each on once:
  `pot host` to the command (its group at a terminal, its pid off one); a bubblewrap run to its backend, which holds
  them from its start and passes them to bwrap (whose sandbox ends at once, so the command gets no grace) and still
  stops its helpers and writes `status`. pot waits, logs the exit with that status and the after event, then exits
  with it. A message to a terminal that is gone (EIO, EPIPE) is dropped, so the log is still written. Under Seatbelt,
  msb and the container, and for a sibling, pot's signals are as before: pot ends at once, the backend supervises and
  cleans up, and the run reads `lost` (their backends don't pass the signal on yet). `kill -9`, a reboot or an OOM
  kill still leave a run `lost` ([pot host](docs/reference/pot.md), [runs/2](contracts/runs-2.md)).
- **A repo kit 1.2 merged with a matching `repoKits` entry is read as 1.2.** The merge of a repository's own kit
  (its flake's `perSystem` `kit`) with the root's matching `programs.pot.repoKits` entries dropped `version`, so the
  merged kit was read as 1.0, and a repository whose kit uses a 1.2 field was refused at run start:
  `flake.nix (perSystem) + programs.pot.repoKits."github.com/OWNER/notebook-kit" (repo:github.com/OWNER/notebook-kit): commands.nb-pre-commit.hook is not a command field`.
  `pot grant` refused it the same way. A 1.0 repo kit that uses `fixedDirs` or `memory` was refused at run start
  too, alone or with a matching entry (they are read as `dirs`, then checked as 1.0). The merged kit is now read at
  the newest version among the kits it merges, and a 1.0 kit's dir fields count as 1.1. One conflict stays an
  error, naming both kits: a 1.0 kit that gives `fixedDirs` or `memory` merged with a 1.1 or 1.2 kit (write
  `dirs`). A 1.0 kit that gives `skillDirs` or `realDirs` alone (no `fixedDirs`), merged with a 1.1 or 1.2 kit, is
  now refused (it was accepted before): alone they give no dirs, and the message says to remove them. `pot grant`
  now checks each kit as written before the merge, as a run does, so the two refuse the same repo kits.
  A recipe given as a line in one kit and as `{ run; }` in another is `recipes.NAME has two values` (it was a crash
  in one order). Digests and grants do not change ([Merge rules](docs/reference/pot.md#merge-rules),
  [kit/1](contracts/kit-1.md#compatibility)).

## v0.14.0 - 2026-12-18

### Added

- **Composition for the msb backend on macOS: a run's packages are built for the guest.** A run under the msb
  backend on Apple-silicon macOS resolves every package for the VM's system, aarch64-linux, named by the root
  (`backends.msb.system`): the standard set's Linux builds, `--package NAME` from `legacyPackages.aarch64-linux`,
  each repository's `packages.aarch64-linux.pot-kits`, and the root's **`msb.guestTools = pkgs: [ … ]`** (new: a
  function of the guest's package set, in place of `tools` in a VM run; a tool with no aarch64-linux build, unfree or
  broken is a named gap, never an evaluation error of the root; the root package's runtime closure (root.json's, not
  the Seatbelt-readable `closure`) keeps each one's `.drv`, adding the tools' build graph, about 1.5 MB for hello, to
  the generation, and a tool whose `.drv` is gone is fetched by its output path). The policy names the system
  (policy-1's optional `system`, which bubblewrap, Seatbelt and the container backend refuse); launch.json's closure
  is Linux builds alone, and core builds the run's own guest store from it
  (launch-1's optional `guestStore`: one folder holding exactly that closure, cloned on APFS; about 9 to 12 s for a
  package set not seen before, about 1 s after), which pot-msb checks exactly and shares as the VM's `/nix/store`.
  Anything the binary cache lacks, every kits bundle among it, needs a Linux builder: without one the run is refused
  naming [the new guide](docs/guides/linux-builder.md), and `pot doctor` shows a `builder` row; pot never configures
  one. Known gaps: root kits' darwin packages and files (a package whose `bin/` holds a Mach-O program is refused
  before the run's store is built, wherever it came from), kit commands in the VM (no launcher there: exit 126), nix,
  and darwin's case-hack file names in the guest store. [Composition on
  macOS](docs/reference/msb.md#composition-on-macos).
- **The msb backend runs on Apple-silicon macOS** (dispatch clones, offline or with the network, `status.relay` and
  `git.fetch` over vsock). pot-msb reads the darwin root's config (and refuses the other OS's keys, each way); probe
  checks msb's signature and hypervisor entitlement, Hypervisor.framework and msb under Seatbelt, and lists
  `closure-store` there too (each run's own guest store); every msb runs under a deny-by-default Seatbelt profile
  pot-msb writes at `prepare` (no IP;
  no other process's arguments or environment, though its name, uid and parent can be read; no reads of the caller's
  files beyond the run's own and the names in each folder above it: a guest that escapes into msb's VMM can list `~`
  and the other runs' folders); msb's sockets reach the run folder through short links in `STATEDIR/m`; the helpers
  and the run's msb clients run under the helpers' supervisor, and the VM's machine is found by its command line.
  Refused there: a package, fixed file or guest program outside the run's Linux store (a root kit's darwin tools
  and files), a policy not for aarch64-linux, a guest store that does not hold exactly the run's closure, the nix
  binding; the run's pot is not placed in the VM, so a kit's command exits 126 there. pot doctor's msb row
  there says `Hypervisor.framework and msb work`. At `after`, the host look (`msblook.py`) hands git its own copy of
  each bundle: on macOS `/dev/fd/N` shares pot's file offset, and git opens a bundle more than once. Linux is
  unchanged. [macOS](docs/reference/msb.md#macos).
- **A root on Apple-silicon macOS offers the msb backend's inputs.** mkRoot's `msb = { }` evaluates and builds on
  aarch64-darwin (x86_64-darwin and aarch64-linux are still refused, now with `pinned for x86_64-linux and
  aarch64-darwin only`). `nix/msb.nix` pins msb 0.8.5's darwin tarball by the release's sha256, installed as shipped
  so its ad-hoc signature holds; the build checks the files against the tarball's, the hypervisor entitlement and
  the signing identifier (`passthru.signingId`). The guest is aarch64-linux: its programs are the root's nixpkgs'
  Linux builds from the binary cache (no Linux builder), and the Mac builds the image and the closure lists. The
  config names host paths (darwin) and guest paths (Linux) apart, and has no bubblewrap, KVM or setpriv; the root's
  manifest names the guest's system, its packages (`guest."aarch64-linux"`) and the expression a run's guest store
  is built from (composition, above). Seatbelt stays the default backend, and msb is never one. Nothing changes on
  Linux (every Linux check's derivation is the same). [msb's inputs](docs/reference/msb.md#inputs).
- **The msb backend's helpers' supervisor and machine finder for macOS** (`run`, `after` and `cleanup` use them
  there). `pot-msb supervise` leads the host helpers' session, records it and each helper's pid and start time in
  `msb/helpers-session` and ends everything in it, also from its record once the supervisor was killed, but only
  while the session can be told to be the run's (a recorded helper still in it, nothing in it another user's or older
  than the supervisor, the session's id not held by another process, such as a terminal's root `login`); another
  user's process in the session is never signalled, and each group is read again just before its signal (an emptied
  group is skipped, from a record too: its id may have been taken again). The run's msb clients are registered from
  their spawn, as the root's `sandboxExec`, and ended with the session; the VM's `msb machine` is found by its
  executable and command line, and signalled only while it is still that process. A process of the caller's that
  libproc can't read (one that exec'd a setuid program such as `/bin/ps` since it was listed) is never taken for the
  machine or a client, nor for gone. No signal ever goes to pid 0, 1, a negative id or the caller's own pid, group or
  session. pot-msb takes libproc on macOS only, to read processes without unsafe code. [The helpers' supervisor
  (macOS)](docs/reference/msb.md#the-helpers-supervisor-macos).
- **The broker's `--worker-groups`.** With it, each worker (host ssh, its `-G`, host workmux) leads a process group of
  its own in the broker's session, not a new session, so a supervisor that ends the broker's session ends them too;
  the request's end still kills the worker's whole group. Without it, nothing changes.
  [Capabilities](docs/reference/pot.md#capabilities).

### Fixed

- **Security: a Seatbelt run could read the arguments and environment of any process of the same user.** pot's
  macOS profile denies by default and allowed process info only for the run's own processes, but `(deny default)`
  does not cover `process-info*`, so a run could call `sysctl` `KERN_PROCARGS2` (and `KERN_PROCARGS`) on any process
  of the user's outside it and read its arguments and environment, API keys among them (and `proc_pidinfo`,
  `proc_pidpath` and `proc_listpids` answered too). Every release from v0.1.0 to v0.13.0 (and graft's Seatbelt
  backend before them; the reference called it a residual). The profile now denies `process-info*` before allowing
  the run's own processes: those reads of another process are refused (EPERM), and `proc_listpids` and
  `proc_listchildpids` are refused even for the run's own. Signals were already confined to the run. The host's
  look at a clone shares the fix, and a `git.sb` an earlier pot left in a run's folder is rewritten before
  `pot review` runs git under it. Still open: `kern.proc.pid.N` and `kern.proc.pgrp.N` give any process's name,
  owner, parent, process group, terminal and start time, not its arguments or environment. Tested by a real
  sandboxed process in `tests/test_seatbelt.py` (on a Mac, run directly with a nix python; nix's check sandbox
  skips it) and through a run in `tests/run.sh`'s `pot_seatbelt`.
- **The msb backend under a stateDir reached through a link** (`/tmp` on macOS, a linked home): `prepare` refused
  every run, `a clone that is not the run folder's`, comparing pot's path of the clone with the run folder's resolved
  one. It now takes the run folder as the policy names it when that is the same folder.
- **pot's Rust backends build on macOS.** `nix flake check` failed on aarch64-darwin: `pot-msb` and `pot-container`
  used calls only Linux has (pidfds, `mkfifoat`, its device numbers). Both build there now, and their tests pass. At
  run time the container backend stays Linux's: mkRoot offers it on Linux only, and off Linux it can't make its named
  pipe. pot-msb runs on aarch64-darwin as well (Added: **The msb backend runs on Apple-silicon macOS**). The tests
  that need Linux (`/proc`, pidfds, the holders' PID namespaces, the container's run folders, the msb `probe`
  transcripts) are compiled there only, and so is every test that runs a guest's script: those end with
  `kill -KILL -1`, and off Linux no PID namespace holds them. Nothing changes on Linux.
  [Test](docs/development.md#test).
- **The broker sees a run's end gone on macOS.** The git.fetch broker polled the run's socket asking for no events,
  expecting `POLLHUP` once the run had closed it. macOS reports it only for the events asked for (and, with `POLLIN`,
  for a half-close too), so a run gone before ssh's first output left ssh running until the broker stopped. It asks
  for `POLLOUT` now, which on both systems gives `POLLHUP` once the run's end is closed and never for the shim's
  half-close.
- **The broker refuses a Python with no `os.waitid`.** It sees a worker's exit without reaping it (`waitid` with
  `WNOWAIT`), which macOS's Python has only from 3.13. Under an older one the broker waited for its workers forever,
  its fetches unanswered and SIGTERM unheeded. It now exits 1 at start with one line saying so, and so does the msb
  look (`msblook.py`), new on macOS. A root's python is newer; Linux's Python always has `waitid`.
- **The unit tests pass on macOS.** `pot-unit` and `pot-unit-python311` failed on aarch64-darwin. The tests that read
  `/proc` to see whether a process runs ask `ps` there; until now several passed there without checking anything.
  The one for `PR_SET_PDEATHSIG` (a SIGKILLed broker takes its workers with it) is Linux's and skipped elsewhere.
  Nothing changes on Linux. [Test](docs/development.md#test).
- **A repository with a flake, under nix's lazy trees.** pot found the repo kit's store copy of the flake directory
  in `nix flake metadata --json`'s `path`, which lazy trees (Determinate Nix's default) leave out, so a run whose
  repo kit pot builds from a flake (one at or above a submodule that `.gitmodules` at `HEAD` names) refused
  (`could not be copied into the store`) unless the kits cache already held a valid entry for it. pot now asks
  `nix flake prefetch --json` for the copy (`storePath`), the same store path, with lazy trees on or off; the
  refusal names `nix flake prefetch`. `tests/run.sh` compares nix's stdout
  alone where it compares a value, so a warning nix prints on stderr no longer fails it.
- **The msb backend's VM tests from a checkout under `/tmp`.** The tests' failing msb (`failing` in
  `backends/msb/tests/vm.rs`) was a script in the checkout, named in `msbClosure`, which holds store paths; the
  bubblewrap around every msb process mounts a tmpfs on `/tmp` after binding that closure, so from a checkout under
  `/tmp` the script was hidden and bubblewrap could not run it (`execvp …/failing-*/msb: No such file or directory`).
  `recovery_keeps_what_came_back`, `a_bundle_renamed_before_the_manifest_is_kept` and
  `cleanup_without_a_name_keeps_a_running_vm` failed, and the tests that expect msb to fail passed without running
  it. The script is now added to the store (`nix-store --add`), and `after_recovers_a_killed_run` checks that the
  failing msb's own message reached its output. pot itself is unchanged.
- **The msb backend's `after` no longer keeps a holder that is exiting.** A holder whose PID 1 was killed (the run
  killed with it) and that `after` caught while the kernel still ended its namespace, or before bubblewrap reaped
  PID 1, matched its record, but its sleep was gone, so it could not be joined: `after` kept it (`the run's holder
  (pid N) could not be joined, so it is kept: /proc/M/ns/user: No such file or directory`) and stayed pending, though
  the run was gone. A holder that can't be joined now waits up to 10 s on PID 1's pidfd: once it reports the exit, the
  holder is confirmed gone and replaced; a PID 1 that still runs is kept as before.
  [After](docs/reference/msb.md#after).

## v0.13.0 - 2026-12-16

### Added

- **The msb backend's network and relays.** A run under the msb backend now reaches the network through pot's proxy
  on the host, as a bubblewrap run does: only the hosts it was granted, its denials on the exit line, in `pot runs`
  and in the after event (from `RUNDIR/proxy.log`), the host's loopback refused, and `private-proxy` proved where the
  root's network programs are there. The `status.relay`, `git.fetch` and `nix` bindings are carried out too. Each is
  a vsock route (ports 3128-3131) from the VM to a host helper that `run` starts before the VM boots and stops before
  the collect, in `RUNDIR/msb/vsock`: the proxy, the broker (`--max-fetches 8 --max-status 4`) and a nix relay that
  starts at most 8 daemons at once. In the guest, root's socat relays listen at `127.0.0.1:3128` and
  `/run/pot/*.sock`, and the run's command can't end them. A nix run's VM shares the host's whole store read-only.
  With `git.fetch`, the seed keeps the clone's `remote.*.url` and `submodule.*.url` (without one, it holds no URL, as
  before). mkRoot's msb config gains `proxy`, `broker`, `shim`, `socat`, `setpriv`, `netClosure` and `shimClosure`.
  The helpers run in a holder of their own: a user and PID namespace that keeps the host's network and filesystem,
  recorded in `msb/helpers-holder` before any helper starts and ended with `run` (`--die-with-parent`). Ending its
  PID 1 ends every helper and whatever they started, a broker's ssh or a relay's daemons, in whatever session,
  orphans included, and its exit, awaited on a pidfd, confirms them all gone without a look at `/proc`. Until then
  `after` stays pending (75) and recovers nothing, and `cleanup` exits 1 keeping the folder; a recorded holder whose
  pid exited, runs in another namespace or is another user's is confirmed gone (msb network review 1, finding 3;
  review 2, findings 2 to 5). Its record is written whole (a `.new` file, synced and renamed), and an empty one an
  interrupted write could leave is no holder, removed (review 3, finding 4). The helpers' holder ends before the
  caller's pane is cleared, and that clear is killed after 2 s and never waited for (a thread reaps it), so a workmux
  that stalls, even in uninterruptible I/O, never keeps `run` holding the lock or `after` at 75 (review 3, finding 7;
  review 4, finding 6). A recorded pid whose `/proc` entry is missing is gone only once its pidfd reports the exit: a
  `/proc` that hides a live process keeps the holder (review 4, finding 5). Credentials, MCP, secret variables and siblings
  are still refused, and the guest has no `/run/pot/denials` yet.
  [The network and the relays](docs/reference/msb.md#the-network-and-the-relays).
- **The broker's opt-in limits:** `broker.py --max-fetches N` and `--max-status N` answer a request read and allowed
  while N of its kind run `ERR busy: N fetches at once` (`… status updates at once`) and close it, before ssh or
  workmux starts. pot-msb will pass them; bubblewrap and the container don't, and are unchanged.

### Fixed

- **A helper's socket is there only once it listens** (every backend). The broker's and the proxy's sockets were
  bound at their paths before they listened, and the launchers wait for the path alone, so a run's first connect
  could be refused. Each is now bound and listening under a name of its own, then renamed into place.
- **A nix under a folder with spaces runs as its relay.** The relay script (`nix-relay`, bubblewrap's and the
  shared one the container and msb write) put the nix path into shell source unquoted, so a nix the gate passed
  failed when the relay started; it is now one quoted word.
- **The nix binding needs a sandboxed daemon** (every Linux backend: bubblewrap, the container and msb, whose relays
  all hand the run's builds to the host's nix daemon). `--force-untrusted` governs the daemon protocol, not the
  build: a daemon with `sandbox` off or `relaxed`, or `sandbox-fallback = true`, let a build the run asked for read
  host files the build user can. pot now reads `sandbox` and `sandbox-fallback` once per start, as the daemon reads
  them and as the caller's nix configuration sets them, and refuses the run before any backend's `prepare` unless
  both say `true` and `false`; a setting it can't read refuses too. `pot explain` and `pot why nix` say why (msb
  network review 3, finding 3). A sandbox that binds host paths into the build refuses too: `sandbox-paths` (with
  `extra-sandbox-paths`) holding anything but store paths (nix's default `/bin/sh` passes), or any `pre-build-hook`,
  which can bind more per build (review 4, finding 2). The gate reads nix's configuration files, not the running
  daemon; the refusal and the reference say to restart the daemon after changing `nix.conf`. A store-shaped
  `sandbox-paths` source is judged where nix's bind lands, not by its spelling: nix follows links in its parent
  folders, so `/nix/store/HASH-a/link/passwd` with `link` pointing at `/etc` bound the host's file; pot resolves the
  parents as the kernel does and refuses a source that leads out of the store (`…, which leads to /etc/passwd`) or
  that it can't follow (missing, unreadable, a loop) (review 5, finding 1). A non-empty `allowed-impure-host-deps`
  refuses too, whatever the root's trust: nix binds a build's own `__impureHostDeps` under its prefixes, on Linux
  too, so the run's builds would choose host paths (`… lets a build bind host paths into its sandbox:
  allowed-impure-host-deps = /usr/lib`).
  [The nix capability](docs/reference/pot.md#capabilities).
- **The nix relay needs the root to trust the host's daemon: `trustDaemon = true` on the nix binding** (every
  backend, macOS's too; review 5, finding 2). A sandbox keeps a build from the host's files, not from the daemon's
  authority: a run's builds run with the daemon's environment and settings. A fixed-output build can read the
  daemon's own environment values it names in `impureEnvVars` (a proxy with credentials, say) and `impure-env`'s;
  remote `builders` build it elsewhere; a `post-build-hook` runs as root on its outputs and a `diff-hook` outside the
  sandbox. pot can't read the daemon's environment, so a nix binding without `trustDaemon = true` is refused before
  any backend's `prepare`: `the nix binding is refused (bindings.nix."*" does not mark the host's nix daemon trusted
  (trustDaemon = true)): the run's builds run with that daemon's authority and environment: …`. With it, those four
  settings are the daemon's to set; the sandbox's checks hold either way. pot's default root and `pot init`'s root
  leave it out, and `pot doctor` marks a nix binding without it. The opt-in is checked whether or not nix is on the
  `PATH`, and the nix the gate reads is the one the relay runs: found once per start, so a profile switch between
  the gate and the launch can't start a relay that was never gated (review 6). **Upgrading:** a root whose runs use nix adds
  `trustDaemon = true` to its nix binding, for a daemon it trusts with that.
  [The nix capability](docs/reference/pot.md#capabilities).
- **git.fetch allows what host ssh reaches, with its own binding's key and only that** (every backend: bubblewrap,
  the container and msb, which start the same broker). The broker matched a fetch by its folded identity key, which
  drops the ssh user and folds a path's case and `.git`, then ran ssh with the user and path the run gave: a grant for
  `alice@host:/srv/x` let the run fetch `bob@host:/srv/x` with your credentials. And ssh's own config still chose:
  `-i KEY -o IdentitiesOnly=yes` still offered the config's `IdentityFile`s, a shared connection (`ControlMaster`)
  could carry another key's session, and a port the run left out was taken as 22 where ssh took the config's. Now the
  broker asks host ssh what it would reach, `ssh -F ~/.ssh/config -G` (your config given explicitly, `/dev/null`
  without one; `/etc/ssh/ssh_config` is no longer read), and the user, port and host name it resolves are what a
  remote must allow: the user the remote names (a remote with none allows the user ssh resolves for its host alone,
  or `git` on github.com, gitlab.com, codeberg.org and bitbucket.org), the port it names (none: the one ssh resolves
  for its host alone), the host as the run wrote it (a glob must match the host name it leads to as well, so an
  alias never leads a glob elsewhere), and the path git sends exactly but for a trailing `/` (scp paths stay
  relative, no `.` or `..` part); only on those four forges are a leading `/`, `.git` and case ignored. Then ssh runs
  with a config of the fetch's own (`-F`, private, removed with the fetch, and read back by `ssh -G` first): what -G
  resolved, with the binding's key file as its one identity (`key.agent`: the config's identities), `BatchMode`, no
  connection sharing, no forwarding, terminal, remote or local command, and a `ProxyJump` as the `ProxyCommand` ssh
  would make of it. A key file is also the one method: `PreferredAuthentications publickey`, with GSSAPI, password,
  keyboard-interactive and host-based login off and no `KRB5CCNAME` for its ssh, so host Kerberos never stands in for
  the key; with `key.agent`, GSSAPI login stays as your config has it, and nothing is delegated on either
  (`GSSAPIDelegateCredentials no`, `ForwardAgent no`). Only the options `-G` prints faithfully are carried (a listed
  set, each read back as resolved); a known hosts path with a space, which `-G` prints unquoted, refuses the fetch
  (`… your ssh config's userknownhostsfile can't be carried …`) rather than becoming two paths, and each value is
  judged as `-G` printed it: one with a space at its start or end (a known hosts file `"kh "` was carried as `kh`,
  and read back as passing) refuses the fetch, as does a key file so named, and the read back wants the key file
  itself. A `ProxyJump`'s hosts, each one, the hops before the last and a jump host's own `ProxyJump` included, are
  reached through a config of the jump's own, your config after pins that forward and delegate nothing
  (`GSSAPIDelegateCredentials no`, `ForwardAgent no`) and allow no prompt, each hop read back by `-G`: a jump host
  your config gave Kerberos delegation no longer gets your credentials. Each `-G` is given the fetch's own command,
  as git gives it. The launchers passed every git.fetch binding's remotes and key files as one list, and the broker
  used the last key for all: now each binding is a group (`--binding --remote … [--key-file F]`), a fetch runs with
  the key of the binding that allows it, and one that bindings with different keys allow is refused (`… matches N
  git.fetch bindings with different keys …`). A remote of `*` (a git.fetch request that names no remote) still allows
  any remote, and `host:path` is still the userless scp form. A remote that relied on a userless pattern for `git@`
  URLs off those forges, on case or `.git` folding there, or on `:22` for a host your config moves, is now refused:
  write the remote as ssh reaches it. `pot why` decides git URLs with the broker's own code, conflicting keys
  included (`… matches N git.fetch bindings with different keys, so a fetch from it is refused …`), and says when it
  can't tell (`KEY: can't tell: ssh -G exited 255 …`, no ssh here) or the config can't be carried or read back
  pinned (it writes and reads back the broker's own files the same way), never reached.
  [git.fetch](docs/reference/pot.md#capabilities).
- **The broker's workers end with their request and with the broker** (every backend). Host ssh (a fetch) and host
  workmux (a status update) each run in a process group of their own; when the request ends, the run's end of it is
  gone mid-fetch or mid-handshake, or anything fails, the broker kills the group and reaps the worker before its place
  is free, so `--max-fetches` and `--max-status` bound live processes. On SIGTERM, or when its parent is gone, the
  broker kills and reaps every worker first, and on Linux a worker dies with the broker even when the broker is killed
  (`PR_SET_PDEATHSIG`). A guest's EOF while ssh is still sending still ends nothing early. A worker's whole group is
  killed even once the worker has exited (it is reaped only after, so its group's id can't be reused meanwhile), so
  an ssh `ProxyCommand` left in it goes too; ssh still alive 3 seconds after its output ended is stopped. The broker
  sets `SIGCHLD` to its default before its first worker, so an inherited ignored `SIGCHLD` no longer has the kernel
  reap ssh unseen and strand its place; a worker reaped by another all the same is never signalled again.
- **The proxy and the broker log an error as one line** (every backend). A request with no request line (the proxy),
  a malformed status request (the broker) or an error in the event loop wrote a traceback past the 4 MiB log caps;
  now each is caught where its request starts (or by the loop's handler) and logged as one capped line, its type
  only (`ERROR TYPE` in `proxy.log`, `KIND: error: TYPE` in `bindings.log`).
- **A run that refuses without end no longer grows the host's memory, disk or processes.** The proxy remembers 256
  refused destinations (then one line in the denials file says the rest are not listed), shows at most 3 pane
  messages in 10 seconds (the rest in one message when they end), treats a host name over 253 characters as
  malformed, and stops its log at 4 MiB (`LOGFULL`). The broker writes each refusal to the denials once, at most 256,
  and stops its log at 4 MiB. Every `after` (bubblewrap's, the container's, msb's) reads the first 8 MiB of
  `proxy.log` and lists 256 destinations of each kind, counting the rest in the denial `(more)`; a full log adds
  `(log full)`. The exit line says both.
  [Bounds](docs/reference/container.md#the-network).
- **A clone's `submodule.*.url` carries no credential.** `git submodule init` copied each `.gitmodules` URL into the
  clone's `.git/config` as it was, a userinfo, query or fragment included; pot now strips them as it strips the
  origin's, for every backend. With `git.fetch`, the msb seed also drops a kept URL that still carries one. The
  tracked `.gitmodules` itself is the run's content and is not changed.
  [The clone round trip](docs/reference/msb.md#the-clone-round-trip).
- **The msb backend's holder is no longer kept for ever by other users' processes.** `cleanup` read every
  process's `/proc` status to tell what runs in the run's PID namespace, so on a host mounting `/proc` with
  `hidepid=1` another user's unreadable status kept the holder until its sleep ended. Another user's process is now
  told by its `/proc/PID` owner (and a signal 0, which sends nothing) before anything of it is read; a recorded holder
  whose pid another user's process took is confirmed gone. A signal 0 refused where SELinux or AppArmor may have
  refused it is another user's only when the process's status says so, or `/proc` itself hid that status (`EPERM`
  under `hidepid`, not a policy's `EACCES`) and its `/proc/PID` names a uid neither yours nor root's; a root-owned one
  only when its pidfd puts it in your own PID namespace. Else what runs in the namespace can't be told, and the
  holder stays (msb network review 3; review 4, finding 5).
  [Cleanup](docs/reference/msb.md#cleanup).
- **The msb backend never ends a namespace that only looks like a run's holder.** `msb/holder` named the holder by
  its PID 1's pid and its namespace's inode, both of which Linux reuses: after a reboot, or once pids wrapped, a new
  namespace of yours could match a record a killed run left, and `cleanup` or `after` joined it or killed its init.
  The record now also holds the boot id and PID 1's start time, and a holder of another boot, or whose PID 1 started
  at another time, is gone, with no signal. A v0.12.0 record (without them) still reads, but its time is no evidence
  (setting the wall clock moves the boot time it was checked against): its holder is the live process at its pid only
  when that process's command line is a holder's naming the run's VM and its namespaces are the recorded ones; else
  `after` stays pending and `cleanup` keeps it, saying how to remove the record by hand (review 4, finding 1). An
  older pot reads a new record as no holder's
  and keeps it, signalling nothing (msb network review 3, finding 2).
  [Confinement](docs/reference/msb.md#confinement).

## v0.12.0 - 2026-12-15

### Added

- **The msb backend (draft): a microVM per run.** A root offers it with mkRoot's `msb = { }` (`programs.pot.msb`; x86_64
  Linux, with KVM), and a context names it: `contexts.vm = { extends = "dispatch"; backend = "msb"; }`. Each run boots
  its own kernel under a pinned msb (microsandbox 0.8.5, `nix/msb.nix`; `packages.msb`), every msb process in
  bubblewrap, and proves `separate-kernel`, which no other backend does. In this first slice it runs dispatch
  clones only, offline, with no bindings: the clone goes into the VM, and its commits come back as git bundles, which
  the host validates (branches only, prerequisites present, every object fscked) and stages as it stages a bubblewrap
  clone's, so `pot review`, `--fetch` and the exit line are unchanged (`core/msblook.py`). What the run left
  uncommitted is discarded with the VM, and said so: `N uncommitted (discarded with the VM)`. An in-place run under
  it is refused (exit 2: `pot (work): the msb backend runs dispatch clones only: pot dispatch CMD, or pot --clone
  CMD`), as is a context under it that is not a clone, when the root builds, and `defaultBackend = "msb"`, when it
  evaluates. Its probe is never cached; `pot doctor` has its row. [Which backend](docs/reference/pot.md#which-backend),
  [the msb backend](docs/reference/msb.md). policy.json/1's `backend.name` gains the value `msb`.

### Fixed

- **`pot review --fetch` of a run whose top commit records a scion's new commit.** git's fetch went on into the
  scion and asked its upstream for a commit only the run had, so the fetch failed (`upload-pack: not our ref`). The
  top-level fetch no longer recurses into submodules; the scions' commits come from their own staging, as before.
- **A clone's origin URL carries no credentials.** The clone copied the source's resolved origin, so a token in it
  (`https://user:token@host/x`) reached the run, and with the msb backend the VM, whose seed is the clone and its
  `.git/config`. The clone's origin, and each submodule's, now has its user and password, its query and its fragment
  dropped (an ssh URL keeps a bare user); a signed query string (`?X-Amz-Signature=…`) no longer reaches it either.
  A run that fetched over https with a token in the URL no longer can.
- **`pot review --fetch` fetches each repository on its own and checks each.** A scion's failed fetch was ignored and
  the run marked fetched, so its staging could be pruned with the commits still in it: a scion whose `HEAD` stayed at
  its gitlink had no `refs/pot/head` to fetch (the msb backend's bundles). And a run whose top-level staging failed
  never fetched its scions'. Now each repository is fetched with only the refs its staging holds; when any fails, or
  the run's staging had failed, `--fetch` names each failure, exits 1, and the run stays in `review`. Branch names come
  over as they are: a branch named `detached` is that branch (it was taken for the detached `HEAD`, and dropped), and
  a detached `HEAD` that would land where a branch named `detached` does is refused, not fetched over it. A
  submodule's after event now records its staged tips (runs/2 `scions.<path>.tips`), and `--fetch` checks the
  staging still holds each; for an older event, that the fetched refs hold every commit it recorded.
- **Scion staging names no longer collide.** A scion's staging was its path with `/` as `-`, so `a/b` and `a-b`
  shared one, and a scion at `top` shared the top-level repository's. It is now `scion-` and its path with `%` as
  `%25` and `/` as `%2F` (`staging/scion-a%2Fb.git`); the msb backend's bundles are named the same way
  (`msb/look/scion-a%2Fb.bundle`). New staging is marked (`staging/layout`), and `--fetch` reads an unmarked run, an
  earlier pot's, by the old names, refusing a name two of its scions shared. An older pot's interrupted staging
  (unmarked, its after never logged) is never reused: it is set aside whole as `staging.legacy/`, and the new staging
  is built marked (`staging.new/`, then renamed), so a second interruption is finished next time, never refused.
- **A recovery that can be retried is no longer recorded as final.** With the msb backend, killing pot alone left its
  backend's run going; a `pot runs` that came first got a failed look after 15 seconds and recorded it as the run's
  `after` event, so the run's commits were never collected. The same happened when a recovery failed for a reason
  that passes (msb unreachable, a collection still incomplete with the VM's disk kept). A backend's `after` may now
  exit 75, not final ([policy.json/1](contracts/policy-1.md#for-backend-authors)): pot records nothing, shows the
  run as `recovering` with the backend's line (`note       recovering: msb ls failed …; pot runs ID again`, and
  `pot: run ID: recovery pending: …` on stderr), and a later reader tries again. `pot review ID --discard` stays the
  way out: it runs the backend's cleanup first, and waits while the backend's own run still holds the run.
- **Nothing of a run is deleted unless its backend cleaned up.** `pot review --discard` and the `keepDays` and
  `maxSize` pruning removed a run's clone, staging and `msb/` whatever the backend's cleanup said, so a VM msb
  could not stop lost its disk under it. Both now run the backend's `cleanup` first and delete nothing of the run
  unless it exited 0 ([policy.json/1](contracts/policy-1.md#for-backend-authors)): `pot: run ID: kept: its
  backend's cleanup failed (exit 1); pot review ID --discard again`, the run still listed. A cleanup exiting 75 (the
  backend's own run still holds the run) is busy: the run is kept, to try later. Pruning's plain `cleanup` keeps a
  run's uncollected commits, so it never deletes them; `--discard` passes the msb backend `cleanup --discard`, which
  may remove them with the stopped VM.
- **The msb backend's staging has one budget.** msblook read each bundle's whole ref list before counting it, and gave
  each ref its own fetch and 600-second timeout. It now reads each header itself (at most 1 MiB), allows 1,000 refs
  and `bundleMax` bytes across all the run's bundles, gives every git call one 600-second deadline and keeps at most
  64 KiB of its output, and fetches each bundle once, fsck first, installing no ref of a bundle that fails. Each git
  call runs in its own process group, killed whole at the deadline and once it ends (its leader reaped only after,
  so the group's id is never another's; SIGCHLD set to its default first, and no signal once the leader is not
  pot's to wait for), with CPU-time and file-size limits; the host's
  look after the staging (the same as bubblewrap's) runs under the same deadline, and bubblewrap's look reads every
  commit's header in one call, not one call per commit.

## v0.11.1 - 2026-12-09

### Fixed

- **A staged gitlink move keeps its grant in the commit's hook.** A release or edge move of a submodule in the flake
  directory ([Release moves](docs/reference/pot.md#release-moves)) was compared with the gitlink at `HEAD`, while the
  repo kit's source is the tree being committed (in a commit hook, the index's). So before its commit every staged
  move asked, and a pre-commit hook run through pot failed with exit 125 (`not a signed release move:
  .patterns/knowledge-base-kit: the gitlink is not the committed submodule`), which blocked committing a
  `tuteur upgrade` that moved patterns. The moved gitlink is now the tree's, its URL still `.gitmodules`' at
  `HEAD`, and the move must still be to a signed release tag or a signed edge commit.
- **A gitlink move binds the submodule's files as built, not its HEAD.** The bundle is a `path:` build of what is on
  disk, but a move was accepted for a submodule whose `HEAD` named the signed commit, whatever its files held: a
  modified or added file, a `HEAD` written by hand with the commit's objects absent, or a replace ref that made
  another commit's checkout look clean even to `git submodule status`. pot now copies the flake directory into the
  store once, builds the bundle from that copy, and judges the copy, so nothing written to disk during or after the
  build is what runs. The submodule's files there must be exactly the moved commit's tree (bytes, executable bits,
  links; ignored and untracked files count; a missing folder asks; nested submodules at their own gitlinks or not
  checked out), read from objects each checked against its id, with replace refs off; a symbolic link for the
  submodule's folder, or a file pot can't read, asks too. Otherwise it asks: `the submodule's files are not its
  gitlink's commit (evil.nix is not in the commit)`. With a move accepted, the flake directory's other tracked files
  as built must also be the judged tree's, so a commit's hook with unstaged changes there asks, and every other
  submodule checked out there must hold its own gitlink's tree. A copy collected since the build makes a move ask,
  never judge the disk; each repository's latest copy and bundle are kept by indirect roots in
  `cache/kits/roots/`. A flake whose inputs climb out of its directory (`path:../x`) no longer builds as a repo
  kit, since the copy holds only that directory. This holds in a
  commit's hook, after the commit, and in a dispatch clone. A checkout git writes other than the commit's bytes
  (line-ending conversion, filters, ignored build output in the submodule) asks; [Release
  moves](docs/reference/pot.md#release-moves) lists the cases and how to clean them. A submodule not checked out
  now asks where it was accepted after the commit. The check reads each file of a moved submodule once (about
  0.07 s for a 2 MB kit). The first start after upgrading builds each repo kit's bundle again.
- **A cached bundle follows a submodule's files.** The repo kit's bundle cache key held each submodule's status line,
  which says only "modified" for any change inside it, so a bundle built from one set of edits was reused for
  another. The key now covers each submodule file's inode, mode, size and change times, and a file pot can't read
  makes it a key no other start gets.

## v0.11.0 - 2026-12-09

### Added

- **pot's Rex module** ([Use pot from Rex](docs/guides/rex.md)): `rex/pot.lua`, installed with pot's package as
  `share/rex/pot.lua`, adds five actions to Rex's palette under **pot**, for the repository or run in the focused
  pane. **Start…** picks an agent (the root's agent kits in `pot explain --json`) and a context, and opens a split
  that shows `pot explain CONTEXT CMD` and starts it on Enter; **Recipe…** picks a recipe of the repository's kits
  (the pot-kits bundle's `kit.json`) and runs `pot dispatch --recipe NAME --detach` in a focused split, where a grant prompt is answered;
  **Review this run** finds the pane's run by runs/2's `rexBlock` (else the repository's newest in review, else a
  picker) and opens `pot review RUN`, the two commands, and a shell; **Grant** focuses the pane whose terminal status
  is `blocked`, kind `permission`, or opens `pot grant`; **Why?** asks for a host, path or URL and shows `pot why`
  in a floating pane. Grants, starts, `--fetch` and `--discard` stay in the terminal. The module reads only pot's
  JSON and binds no keys; its tests run under Lua 5.1.

### Fixed

- **Nix opens a repository while a run in one of its worktrees lives.** The `commondir` placeholder pot puts in
  a git directory for a run ([Protected paths](docs/reference/pot.md#protected-paths)) held `.`; Nix's libgit2 then
  failed on that repository, its main checkout and its worktrees ("could not find repository", libgit2 error code
  6) until the last run out removed it, or until the next pot start after a run was killed. It now holds `./`, the
  same directory, which host git and libgit2 both read. A placeholder an earlier pot placed is still taken on and
  removed by what it holds.

## v0.10.0 - 2026-12-07

### Added

- **Terminal status: a run's state on its pane, as OSC 7501** ([Terminal status](docs/reference/pot.md#terminal-status)).
  pot writes one Program Status record (id and app `pot`) to the run's terminal: `working` when the command starts,
  `blocked` (kind `permission`) while a grant prompt waits, then `done` (with `commits to review` for a clone that has
  commits), `idle` after ^C, or `error` with the exit status, or with the fix when a grant stops the run. `pot host`
  reports too; siblings, wrapped and hook commands and `--detach` runs don't, nor a pot in the terminal's background.
  It is on in Rex outside tmux, and `POT_STATUS` (`auto`, `on`, `off`) changes that.
- **A run's log names the Rex pane it was started from** ([pot runs](docs/reference/pot.md#pot-runs)). The `start`
  event gains `rexBlock`, pot's `REX_BLOCK` (`null` outside Rex and under tmux, whose server may hold another pane's),
  for `pot host` too, and `pot runs ID` shows it as `pane       rex BLOCK`. The
  record (`--json`) has it as `rexBlock` ([runs/2](contracts/runs-2.md)).
- **A run can name its thread: `POT_THREAD`** ([Threads](docs/reference/pot.md#threads)). Set it to a task record's
  path, or to free text, and the run's log gains a `thread` event, marked as the run's claim (`by: run`), with
  `AXEL_THREAD` kept beside it as `external.axel`; `pot runs ID` shows it. The record
  (`--json`) has it as `thread`, `{ by, name, external }` ([runs/2](contracts/runs-2.md)).

### Changed

- **`pot runs --json` and `pot review --json` print [runs/2](contracts/runs-2.md)** (`"version": 2`). A record gains
  `rexBlock` and `thread`, and `clone.scionCommits` is now `clone.submoduleCommits`
  ([From runs/1](contracts/runs-2.md#from-runs1)). **Update readers first:** grove up to 0.7.2 refuses version 2, and
  a script that reads `scionCommits // 0` would count a run with only submodule commits as one with none. Run logs
  are unchanged, so an older pot still reads this one's state, and the reverse.
- **serde_json 1.0.157** in the container backend, for two security advisories (one is RUSTSEC-2026-0650: crafted JSON
  could overflow the stack).
- **`pot host`'s after look tells fetched commits apart from the run's own** ([host](docs/reference/pot.md#host)).
  A forge's merge commits that a `git pull` put on `HEAD` no longer count as the run's: by the remote-tracking
  reflogs since the start, a commit is fetched when a tip a fetch or pull wrote reaches it, and no start tip and no
  tip the run pushed does (so a commit the run pushed stays its own once the forge merges it and the run pulls).
  Fetched commits stay in the `after` event's `commits` and `signatures`, are named in its new `fetched` (and
  `fetched_more`), and are counted apart on the first line (`3 commits on HEAD · 64 fetched`) and in `pot runs ID`'s
  new `commits` row; they leave the unsigned count, the signer rows and ATTENTION. When a remote branch moved with no
  reflog (`core.logAllRefUpdates` off), nothing is told apart, as before, and pot says so (`no_reflog`).
- **An unknown signer is one finding per key, and a bad signature is a finding** ([host](docs/reference/pot.md#host),
  [pot review](docs/reference/pot.md#pot-review)). A good signature by a key the signers file doesn't list (`%G?`
  `U`) is grouped into one row and one ATTENTION item per key (`unknown signer SHA256:…`), which
  listing the key clears; the per-commit lines leave those commits out. A bad signature (`B`, or `R`) was silent and
  is now counted on the first line and in ATTENTION (`N bad signatures`). Unsigned (`N`) is unchanged. The `after`
  event gains `unknown_signers` and `bad`: keys that a log's event may gain in any version of [runs](contracts/runs-2.md).

## v0.9.0 - 2026-12-05

### Added

- **pot's core is checked to run on a plain `python3`, 3.11 or later** (pot phase 2, plan step 7: CI hosts without
  Nix). `tests/test_release.py` fails when a module of `core/` imports anything but the standard library and core's
  own modules (`tiocsti.py`, which only a root's build runs, may import libseccomp's bindings) or names a store path,
  and the new `checks.pot-unit-python311` runs the unit tests under Python 3.11.
- **`packages.pot-release`: pot for a host without Nix** ([pot without Nix](docs/reference/release.md), draft;
  Linux). A reproducible `pot-VERSION-SYSTEM.tar.gz` and its `.sha256`: `bin/pot-container`, statically linked
  (musl), and the core in `lib/pot/`. `checks.pot-release` checks its files, that the backend has no loader, that no
  file names a store path, and that the core imports under Python 3.11 from the tarball alone. It holds `bin/pot`:
  `bin/pot --root ROOT ARGS` runs pot with an exported root, the host's programs given by absolute path
  (`POT_ENGINE_PROGRAM`, `POT_GIT_PROGRAM`), never from `PATH`.
- **A root's closure image and its export, for a host without Nix** (pot phase 2, plan step 7; [pot without
  Nix](docs/reference/release.md)). `passthru.closureImage`: every store path a run can bind, as a layered image with
  no configuration and nothing outside `/nix/store` but its list, pinned by ID and layers (`checks.pot-closure-image`).
  `passthru.export` / `exportWith { repoKits; grants; machine; }`: a folder with the manifest, the backend's config,
  the image's pin and lists, copies of the store files the host reads or binds, the repository's resolved kits and a
  grants file. Under it pot builds no kit: a repository's kits are the export's, used only for the tree they were
  built from, else refused; its machine name (default `ci`) is every runner's, so the export's grants apply there.
- **The container backend's image mode** (`store = "image"`, [The closure image](docs/reference/container.md#the-closure-image)):
  a run starts from the root's image (podman by ID from the store it was loaded into, docker by name, `--pull
  never`), refused unless its layers, empty configuration and (podman) ID are the pinned ones; no store path is
  bound. It never claims `closure-store` (the run sees the root's whole closure), and an exported root's startup line
  says `container lacks closure-store`. The `nix` binding is refused under it. `runPython`, the
  shims' python, is apart from `python`, which runs the proxy, broker and look on the host.
- **Clone mode (`pot dispatch`) under the closure image** ([Clone mode under the image](docs/reference/release.md#clone-mode-under-the-image)):
  the host's look runs the clone's git in a container started from the same pinned image (checked as a run's is,
  no store path bound), running the export's new `runGit`, the image's git, where it bound `gitClosure`. A dispatch
  through the release's `bin/pot` with no `nix` on `PATH` commits, is staged and fetched under docker and podman.
- **A draft GitHub action, `examples/pot-action/`** (plan step 8): installs the release tarball against a pinned
  sha256, loads the root's closure image from a file and runs one pot command through `bin/pot --root ROOT` with the
  caller's variables, which reach pot's process only. Never run on GitHub.

### Changed

- **A release or edge move that regenerates `kits.just` keeps the repo kit's grant**
  ([Release moves](docs/reference/pot.md#release-moves); [decision](docs/decisions.md#a-move-keeps-its-grant-when-kitsjust-is-what-pot-generated-from-it)).
  A changed `kits.just` in the flake directory or one folder of it (the patterns folder's) was counted as a source
  change (`not a signed release or edge move: .patterns/kits.just changed`), so every upgrade that added a recipe
  asked for a `pot grant`. It is now accepted beside an accepted pin move when its bytes are the bundle's own
  `kits.just` (pot's `kitsFor` output from the moved pins, one final newline as the producer writes it), every
  submodule is at its gitlink with a clean working tree (no modified, untracked or ignored file, recursively: the
  bundle is built from the files on disk) and `flake.nix` and `flake.lock` on disk are the tree's. A byte of difference, the file
  alone with no pin moved, or an added, deleted or linked file still asks (`… differs from what the moved pins
  generate`). `pot explain` prints `accepted   .patterns/kits.just regenerated from the moved pins (KIT)`; the run
  record's `accepted` lists the moves alone, and no contract changes (`tests/test_kits_just.py`).

### Fixed

- **`pot doctor` is ok in a shell without an ssh agent.** A `git.fetch` binding whose key is the ssh agent reads
  `SSH_AUTH_SOCK`, a variable of the shell doctor runs in, not of the host, so an agent's shell (which often has
  none) reported `ok: false` and exited 1. Unset, its row is now a note naming the binding (`… ssh agent
  (SSH_AUTH_SOCK unset in this shell: …)`), not a mark. doctor/1's shape is unchanged: the row's `marked` is `false`,
  and `on.json` gains such a row (`tests/test_doctor.py`; the pot review's finding 16).

- **A repo kit's source no longer misses a same-size change made in the second the index was written.** pot computes
  the source from a copy of the repository's index; the copy was dated when it was made, so git took an entry that
  was racily clean in the real index (as new as the index file) as unchanged, and `add -u` skipped it. A `flake.lock`
  rewritten with the same size that quickly gave the granted tree as the source, so the change was not compared with
  the grant. The copy now keeps the index's own time (`tests/test_v040.py`; found as two flaky `test_edge` errors in
  pot#12's CI).

## v0.8.0 - 2026-11-30

### Added

- **Edge moves: a listed repository follows a provider's branch at signed commits** ([Edge moves](docs/reference/pot.md#edge-moves)).
  Two new root options, `edgeSigners` (an `allowed_signers` file) and `edge` (per repo kit identity, the
  `{ url; branch; }` providers it may follow), fail closed when absent. A repo kit the root lists keeps its grant
  when its source changed only by moving pins (`flake.lock` inputs whose `original.ref` is the paired branch,
  gitlinks at a paired URL) to commits reachable from the provider's branch, fetched into `cache/edges/`, whose
  commit objects an edge signer signed; transitive inputs only as that commit's own `flake.lock` locks them, and
  `flake.nix` byte for byte. A change may mix release and edge moves; the requests are still compared. `pot
  explain`, every startup line and the run record's `start` event (`accepted`, with `branch` in place of `tag`:
  [runs/1](contracts/runs-1.md)) name each edge move: `edge move to pot main@0123456789ab, signed by agent@host`.
  Submodule kits stay verified by release tags alone ([decision](docs/decisions.md#a-listed-repository-follows-a-providers-branch-at-signed-commits)).

## v0.7.1 - 2026-11-29

### Fixed

- **The startup line no longer reports a submodule kit's variable as unset when it is set.** pot asked the host
  which variables were set only for the root's kits and the repo kit, so a variable that a submodule kit's command
  requests (meeting-kit's `MEETING_KIT_DRY_RUN`, say) showed as `env NAME unset` even when exported. Only the note
  was wrong: the value reached the run under every backend (bubblewrap, and the container backend under podman and
  docker), as `tests/run.sh sibling` now checks. Root repo kits' variables are counted too.

## v0.7.0 - 2026-11-28

### Added

- **`pot doctor --json`: what `pot doctor` checks, as one JSON document** ([doctor/1](contracts/doctor-1.md), a new
  contract, with a schema and fixtures; [pot doctor](docs/reference/pot.md#pot-doctor)). The same facts as the text:
  pot's version, the root's name and manifest, whether pot is on for this host (`active`: its launcher names this
  pot), each backend with what it proves and lacks and which one `pot CMD` runs under, the resource scope, the
  grants file, the bindings by path, presence and mode (never a file's contents), the instances, this workspace,
  pot's state and the launcher; each row with its `text` and whether it is `marked`. The same exit as the text: 1
  when a row is marked (`ok: false`), else 0. grove's host report reads it.
- **`pot dispatch --recipe NAME`: a dispatch runs a kit recipe's fixed words** ([dispatch](docs/reference/pot.md#dispatch)).
  A workflow or schedule names the recipe, never its argv. pot expands `recipes.NAME` (its `run`, in kit 1.2's attrs
  form) from the repo kit's and submodule kits' recipes in the bundle built from the clone at the base, as the run's
  kits are, never from the working tree. A command or arguments after it, a name no kit has (the message lists those
  there) or two kits have, a run not in clone mode (`pot --clone --recipe NAME` works) and a verb are refused, with
  exit 2, and leave no clone or run folder. The record shows the command the recipe ran. No contract changes: the
  recipes are kit/1's and pot-kits/1's, and runs/1's `command.typed` holds the expanded words.

## v0.6.0 - 2026-11-28

### Added

- **`programs.pot.releaseSigners`: a grant follows a pin move to a signed release** ([Release
  moves](docs/reference/pot.md#release-moves), [decision](docs/decisions.md#a-grant-follows-a-pin-move-to-a-person-signed-release)).
  The root may name an `allowed_signers` file (`pot.lib.mkRoot`'s `releaseSigners`, a path). A kit whose source
  changed only by moving pins to release tags that one of its signers signed keeps its grant, with no `pot grant`:
  a submodule kit whose gitlink moved to such a tag, or a repo kit whose flake directory changed only in
  `flake.lock` inputs moved to such tags (and transitive inputs locked as those releases' own `flake.lock` locks
  them), `flake.nix`'s release tag literals, and gitlinks moved to such tags. The tags are fetched from each URL
  into `cache/releases/` in pot's state and verified with `ssh-keygen -Y verify -n git`; a fetch that fails, an
  unsigned tag, another signer, a branch or commit pin (nixpkgs' `nixos-25.05`, `main`), an added input or any
  other change asks as before. Requests are still compared. Nothing is written to the grants file
  ([grants/1](contracts/grants-1.md#compatibility): the reader's comparison, unchanged shape).
- **`pot explain` shows each accepted move,** `accepted   release move to tuteur v0.3.0, signed by daniel@person
  (KIT)`, and the run record's `start` event gives it as the kit's `accepted` ([runs/1](contracts/runs-1.md)).
  When `releaseSigners` is set and a repo kit's changed source still asks, its diffstat ends with why:
  `not a signed release move: …`.

### Changed

- **pot's own flake takes nixpkgs from `nixos-26.05`** (was `nixos-25.05`, which is past its support), so evaluating
  pot's packages, checks and default root no longer prints crane's warning (`crane requires at least nixpkgs-26.05`,
  QA I2). A root built by `pot.lib.mkRoot` or `programs.pot` still uses the caller's `pkgs`: a caller on a nixpkgs
  older than 26.05 still sees the warning, and its container backend still builds. `dev/flake.nix`'s docs check pins
  the same revision. The container backend's code takes the newer clippy's three suggestions; it behaves the same.

### Fixed

- **The container backend runs at a terminal when the caller's `TMPDIR` is long** ([container
  backend](docs/reference/container.md#the-engines-configuration)). With stdin a terminal (`--tty`), podman's conmon
  makes its console socket in `TMPDIR`, and a unix socket's path holds 107 bytes: a `TMPDIR` over 88 bytes failed
  the run (`crun: open console socket: ... No such file or directory`, exit 127). The engine now gets `/tmp` as its
  `TMPDIR` then.
- **A container run or clone look killed with SIGKILL during podman's create is cleaned up** ([container
  backend](docs/reference/container.md#run-and-cleanup)). podman killed before it recorded the container left conmon and `crun
  create` waiting for it forever; no `rm` could name the container, so `cleanup` and the next look kept the engine's
  state after waiting 30 s, and `pot review` kept the run (failing closed). A conmon still there 3 s after a
  successful `rm` is now stopped with SIGKILL, its runtime first. crun's own state for that container stays in
  `$XDG_RUNTIME_DIR/crun` (a tmpfs).

### Upgrading

Nothing to migrate: without `releaseSigners` every changed source asks, as in 0.5.0. To use it, set
`programs.pot.releaseSigners` to an `allowed_signers` file naming the person key that signs release tags (such as
`pkgs.writeText "release_signers" ''daniel@person namespaces="git" sk-ssh-ed25519@openssh.com AAAA…''`), and sign
release tags with that key.

## v0.5.0 - 2026-11-28

### Changed

- **Breaking: `pot grant --pending` is removed; plain `pot grant` groups instead** ([pot
  grant](docs/reference/pot.md#pot-grant)). With no `KIT`, `pot grant` keeps its scope (this workspace, each
  `--repo` or each `--workspace PATH`, now repeatable, the root kits, and the kits a stopped run waits for; never
  every repository), but shows the updated kits first and together: every kit whose source changed and whose
  requests are the grant's or fewer (what `--pending` selected), each with its diffstat, powerful items and dropped
  requests, granted on one answer (`grant N updated kits? [y/N]`). Then the kits that ask for more, and never-granted
  kits a stopped run waits for, are prompted one by one as before. One write of the grants file for the whole run;
  with `--commit`, one commit. `--pending` is now an unknown option (exit 2).
- **A refusal names the command with the workspace** ([Messages](docs/reference/pot.md#messages)): a run, wrapped
  tool or commit hook stopped (exit 125) by a kit whose source changed since its grant, or that asks for more, ends
  `  grant it: cd ~/src/REPO && pot grant` (the kit's own repository for a repo kit, else the run's workspace; `~`
  for the home folder, the path shell-quoted when it needs it), in place of `  grant it: pot grant NAME`. A
  never-granted kit's still ends `  grant it: pot grant NAME`.

### Upgrading

1. **Replace `pot grant --pending` with `pot grant`** in scripts, notes and habits (with `--workspace PATH`,
   repeated, and `--commit` as before). It grants the same kits on one answer, then asks about the kits that ask for
   more, which `--pending` skipped: answer `n` to leave them.
2. **A tool that matches the 125 text** (`grant it: pot grant NAME`) for a changed source or a kit that asks for
   more now sees `grant it: cd PATH && pot grant`. The grants file, its contracts and the run records are unchanged;
   nothing to migrate.

## v0.4.0 - 2026-11-27

### Added

- **`pot grant --pending [--workspace PATH]... [--commit]`** ([pot grant](docs/reference/pot.md#pot-grant)): every
  kit whose source changed since its grant (`--diff`'s `changed source`), in this workspace or each `--workspace`,
  shown with its diffstat and powerful items and granted with one answer (`grant N changed sources? [y/N]`), in one
  write of the grants file (and, with `--commit`, one commit). Only kits whose requests are the grant's or fewer: one
  that asks for more is skipped and named with the command to run (`skipped NAME: asks for more (N more): pot
  grant NAME`). Refused, as `pot grant` is, under an agent marker, without a terminal and inside a run.

### Changed

- **A repo kit's source is the tree the next commit holds** ([The grants file](docs/reference/pot.md#the-grants-file),
  [grants/1](contracts/grants-1.md#compatibility)): the index with the flake directory's changed and deleted tracked
  files added, as `git commit -a` adds them (in a copy, its objects in pot's state), and in a commit's hook the index
  git gives the hook, untouched. Before, it was the index alone, while the commit's hook (`git commit -a`, `git commit
  PATH`) checked the index git gave it: a grant made before committing an unstaged change (a moved pin in
  `flake.lock`) recorded HEAD's tree, and the commit's hook still refused (`changed source since its grant`). Now a
  grant made before the commit holds in its hook and after it, staged or not. A run with a change to `flake.nix` or
  `flake.lock` not yet staged now sees it as a changed source (the kit it builds, from the working tree, already had
  it). The file's shape is unchanged.

### Upgrading

1. **Nothing to migrate.** A repository whose flake directory has unstaged changes to `flake.nix` or `flake.lock`
   asks once for its repo kit's grant (`pot grant NAME`, or `pot grant --pending`); a clean or fully staged one asks
   nothing. Machines sharing a grants file on 0.3.0 and 0.4.0 agree whenever those changes are committed or staged.

## v0.3.0 - 2026-11-27

### Added

- **A root offers the container backend, and pot chooses the backend from the root** ([Which
  backend](docs/reference/pot.md#which-backend)). `pot.lib.mkRoot` (and `programs.pot`) take `container = { engine;
  program; image; }`, Linux only, and build the backend's config themselves (bubblewrap's programs and closures,
  `pins`, the shims' closure, socat's real file), and `defaultBackend` (`"container"`). A run's backend is
  `--backend`, else the context's `backend`, else the root's `defaultBackend`; a sibling's is its caller's. A name pot
  has no backend for, or one the root does not offer, is refused (exit 2) naming what the root offers; mkRoot refuses
  a `defaultBackend` or context `backend` it does not offer, an unknown engine or field, and the container backend on
  Darwin. A container backend whose probe proves nothing (its engine missing) stops the run naming the engine's error
  and the way out. `pot explain` says why (`chosen by …`); `pot doctor` probes every offered backend and names the
  one `pot CMD` runs under; a broken one marks it (exit 1) only when the root selects it (its default or a context's),
  else it is a note (QA I1). Known: evaluating such a root prints crane's warning that it wants nixpkgs 26.05 (pot's flake
  pins 25.05; the backend builds and its tests pass). The root manifest's `backends.container` carries `engine` and `enginePath`. `pot-container` refuses a config that names no engine program, or one
  that is not an absolute path (`./NAME` is the config file's folder's), and never looks one up on `PATH` (QA B2).
  The root
  always names the engine's program (podman's default `pkgs.podman`; docker's must be given): pot never runs an engine
  it finds on `PATH` (QA B2). pot probes the container backend for every run, never from its cache ([container.md](docs/reference/container.md#probe)).
- **The container backend runs dispatch clones** ([container.md](docs/reference/container.md#clone-mode)) and proves
  `same-path-clone` when its config names `python`, `pins`, `git` and `gitClosure`: the clone bound at the original
  path with bwrap's pins over it (`pins.py clone`), and `after` runs bwrap's own `clone_after` (new `core/clonelook.py`)
  with each git command of the look in a container of its own (`pot-container git`, the clone read-only, no network).
  An `after` whose `run` never finished (a recovered look) removes the run's container first, which outlives a killed
  pot, so the look sees what the run left.
- **The container backend starts siblings** ([container.md](docs/reference/container.md#siblings)): with a sibling row
  and `hostPot`, `run` starts pot's children broker (`siblings.py`) on the host, bound at `/run/pot/children.sock` and
  checked by the entry; the broker stops each sibling at the run's end (12 s), and `cleanup` stops a broker left and
  removes the top run's tree of slots. launch.json's `hookEnv` is set last, as bwrap's. A sibling runs under its
  caller's backend.
- **The container backend, a first slice** (draft, [docs/reference/container.md](docs/reference/container.md)):
  `pot-container`, pot's first Rust code (`packages.pot-container`). It reads policy.json/1 strictly, probes podman
  or docker, and renders a run as one `podman run` / `docker run`, refusing what it does not carry out yet; no
  root offers it. policy.json/1's schema gains the `backend.name` value `container`.
- **The container backend runs a command** (in place, read access or none): `run` executes the prepared command
  (`--tty` when stdin is a terminal, the engine's init as PID 1), exits with its status, and returns only once the
  container is removed and the engine's processes for the run have ended (no `--rm`; audit N7). SIGTERM stops the
  container. podman's store, runroot and temporary files are the run folder's. docker runs from an empty imported
  image, `localhost/pot-empty:1`. `after` prints bwrap's empty event. `cleanup` removes a killed run's container and
  store through the engine (`podman unshare` for subuid-owned files), never follows a link in the run folder, and
  names every removal it could not make instead of ignoring it (audit N6).
- **The container backend's run slice, after its conformance audit (R1-R6):** a secret variable never reaches
  the engine. Under podman it goes over a pipe to fd 3 (`--preserve-fd`), read by the run's bash before the
  command, and is in no file. docker refuses a secret variable. docker's container has the run's name, so an early
  SIGTERM leaves none, and a stop is retried until the container exists. `run` refuses engine paths that are not as
  `prepare` left them (links). `cleanup` never hands the engine a linked path and keeps the store when the container
  could not be removed. docker's image must have no configuration (`--entrypoint ""`, `rm --volumes`). The wait is
  for this run's podman and conmon processes only. `podman unshare` removes whatever the user can't.
- **The container backend's re-audit (S1-S7):**
  - The secrets' pipe is read at its own fd, whatever fds the caller holds, and is closed before the command.
  - The stream ends with a sentinel, and an incomplete one runs nothing.
  - With a secret, the command starts from `env -i`, with exactly pot's planned environment.
  - Without one, `env -u HOSTNAME`.
  - `run` checks every file it binds, and an unexpected `status`, before the engine starts.
  - `cleanup` keeps the engine's state while a process of the run lives or the store is not a real folder.
  - `prepare` refuses, with a secret, a shell the run can't see.
  - A SIGTERM before the engine starts records status 143.
  - The engine processes are matched by the configured program's names.
- **The container backend's third audit (T1, T2):** no secret's value is ever in a process's arguments. The run's
  bash, in an environment `env -i` cleared, declares each record, then execs `env -u _ -u SHLVL -u PWD -u OLDPWD -C
  CWD -- POT'S VALUES… ARGV`. `prepare` refuses an `env` item bash can't hand over faithfully (`UID`, `SHELLOPTS`,
  `SHLVL`, `PWD`, `_`, `PS1`, `BASH_*` and the like). A test that moves the run's store puts it back and cleans up,
  even when it fails.
- **The container backend's final audit (U1, U2):** `PIPESTATUS`, which bash resets after every command, is refused
  as a run's variable. An env item named like one of pot's values (`TZ` from env.set, `LANG`) takes the host's
  value when the host has it set and pot's value when not, as under bubblewrap.
- **The container backend: secrets over a named pipe, and the network.** The run's variables (a secret's among them)
  go over a named pipe in the run folder (`secrets.fifo`, mode 0600, bound read-only at `/run/pot/secrets.fifo`)
  under podman and docker alike, so docker now carries a secret variable; `--preserve-fd` is gone, and no fd of the
  caller's reaches the container. `run` writes the pipe without blocking and never hangs on a container that did not
  read it; the pipe is removed when the command ends and at `cleanup`. An effective network reach item is carried
  out instead of refused: `run` starts pot's `proxy.py` on the host on the run folder's `proxy.sock` (bound at
  `/run/pot/proxy.sock`), the container keeps `--network none`, socat in the run serves it as 127.0.0.1:3128, the
  proxy's variables are bwrap's, `after` reports `denials` and `loopback`, and `cleanup` stops a proxy still running.
  `probe` proves `private-proxy` when the backend's config names `python`, `proxy` and `socat` (new config keys,
  with `netClosure`; no contract change). The dev shell gains socat, curl and strace for the backend's tests. After
  its QA (V1-V3): the entry holds the pipe's stream to the planned names, given as its arguments (one record per name,
  in order, then the sentinel), so records a same-user process wrote first never widen the run; probe and prepare
  share one test of the network's programs (socat a real file under `netClosure`); the pipe is unlinked from the run
  folder once the records are delivered.
- **The container backend carries out the `credential` and `mcp` bindings**, both `via` modes, under podman and
  docker, as bubblewrap does. `run` reads each value on the host when it starts, from the binding's `from` (a key
  file, a host variable, or the host's variable of the same name), and hands it over the named pipe, which every run
  with a binding now uses; a binding's variable beats every other value of the same name, as under bubblewrap.
  `via: file` writes the value to the run folder's `secrets/NAME` (0400, the caller's, created exclusively without
  following a link), bound read-only at `/run/pot/secrets`, and removes it when the command ends; `prepare` and
  `cleanup` remove it too (after a `run` killed with SIGKILL). `/run/pot/mcp.json` is bubblewrap's, bound read-only
  for every run, and holds no value; `run` refuses a via-file mcp key with a quote, a backslash or a control
  character. The other bindings (`status.relay`, `git.fetch`, `nix`) are still refused.
- **The container backend carries out write access in place**, under podman and docker, from launch.json's `pins`
  (pot's core resolves them; no port of bwrap's `Pins`). The workspace (and a worktree's common directory) is bound
  writable, each git directory and each folder above a pin writable onto itself, and each pin read-only onto itself
  over it, so a pin can't be written, renamed, removed or replaced, nor moved with its folder, and `git config`
  fails while a commit works. `prepare` creates the placeholders (`cleanup` removes them), seals the sealed folders
  as bwrap does, stops on a link or hard-link refusal with bwrap's message, and records each pin's inode; `run`
  refuses a pin that changed since, before the engine starts. `after` reports bwrap's in-place write facts (commits,
  host-run changes, new git metadata, hidden paths committed empty, sealed leftovers) by running core's `pins.py`.
  New config keys `pins` and `git` (with `python`); `probe` proves `protected-as-mounts` when they are named. Clone
  mode, `git.fetch`, `nix`, `status.relay` and siblings are still refused.
- **The container backend's write access, after its audit (X1-X6):** the run's entry checks, inside the container and
  before the command, that every pin is a mount point of the inode `prepare` recorded, so a pin's folder swapped
  for a link while the engine starts is never used (exit 125, naming the pin; the engines can't bind from an open
  descriptor). `run`'s check also compares a file's size and status-change time. bubblewrap's `prepare` checks each
  resolved pin again (a link, a hard link or another kind since pot resolved it stops the run, as before 0.3.0).
  `pins.py` runs in an environment of its own (no caller variable but its list, no `GIT_*`). A path with a control
  character, or a sealed entry whose name is not UTF-8, is refused at `prepare`. `after` takes a missing
  `before.json` as an empty look, as bwrap does.
- **The container backend's check covers every bind under a bound folder (its re-audit, Y1-Y6):** with read access as
  with write access, the entry checks each mask (a hidden path's, a socket's), socket, `read` or `write` item, state
  folder and seal under a bound host folder, as it checks the pins (`/run/pot/binds.txt`), so a mask swapped away
  while the engine starts never shows the hidden path. The 125 message names the mount found there (its source and
  root). A path ending with a space is checked as it is. bubblewrap's re-check names a link above a pin as core does.
- **The container backend carries out the `status.relay`, `git.fetch` and `nix` bindings**, under podman and docker,
  as bubblewrap does. `run` starts pot's broker (status.relay, git.fetch) and the nix relay (socat running `nix daemon
  --stdio --force-untrusted`) on the host in the run folder before the engine; each socket (`relay.sock`, `git.sock`,
  `nix.sock`) is bound read-only at the binding's `/run/pot/` path, and the container keeps `--network none`. The run
  gets bwrap's shims (`workmux`, `pot-ssh`) in `/run/pot/bin`, first on `PATH`, bwrap's `GIT_SSH_COMMAND`,
  `GIT_SSH_VARIANT`, `NIX_REMOTE` and `NIX_CONFIG`, nix's `bin/` on `PATH`, and with nix the whole store read-only.
  The helpers get environments of their own (the broker also `SSH_AUTH_SOCK`), never the run's or the engine's; links
  planted at their sockets, script or log are removed, never followed. When the command ends `run` clears the
  caller's workmux pane and stops the helpers; `cleanup` stops what a `run` killed with SIGKILL left (the relay and
  its daemons never stop by themselves) and removes the sockets, the script and `bin/`. New config keys `broker`,
  `shim` and `shimClosure` (bwrap's names, with `python`; nix needs `socat`); a missing `hostTools.ssh` or `.nix`
  stops `prepare` with bwrap's message; `closure-store` with nix is refused. Siblings and clone mode are still
  refused.
- **The container backend's relays, after their conformance review (A1-A5):** the run-folder files the relays bind
  are checked as the pins are: `prepare` records `bin/` and each shim (one link), `run` refuses one changed since
  and records each socket it checks, and the entry's in-container check stops the command (125) when the engine bound
  another file there (a socket swapped for a link while the engine starts, which the review won 11 of 15 times under
  podman and 10 of 10 under docker, never reaches the run now). git.fetch's key file's `~` is the caller's `HOME`, as
  under bubblewrap. `cleanup` stops a helper only when its program is the config's python or socat or `hostTools.nix`,
  so a decoy with the same words is left alone. The broker keeps `KRB5CCNAME`, the nix relay `NIX_DAEMON_SOCKET_PATH`,
  `NIX_STATE_DIR` and `NIX_STORE_DIR`. `prepare --print` stops as `prepare` does when a binding's host program is
  missing.

### Changed

- **`~/.config/containers` is in pot's default hidden list**, next to `~/.docker/config.json`. podman reads
  `containers.conf`, `mounts.conf` and `storage.conf` there. A run that could read or change them could widen a
  later container run. policy.json/1's fixtures hold the new item.
- **pot's core resolves the workspace's pins, once, and passes them to the backend** (a contract change: 0.3.0).
  For a run with write access in place, `core/pins.py` (bwrap.py's `Pins`, moved) lists what to bind writable and
  read-only onto itself, the placeholders, the sealed folders, and a link or hard link that stops the run, and pot
  writes it as launch.json/1's new optional `pins` (prose, schema and fixtures). bubblewrap binds that list instead
  of resolving its own, with the same result; Seatbelt resolves its own with the same code. Every check now comes
  before any placeholder, so a refused run leaves none. `pins` is the one field added within launch.json/1: no reader
  runs wider for not knowing it (bubblewrap and Seatbelt are built with pot; an older container backend refuses
  write access and ignores the field). `pins.py before|after` is the host's look (bwrap's before.json and the
  in-place part of its after event) for a backend built apart.
- **pot claims `resource-limits` only where the backend upholds it** (C1, decided 2026-11-23; a contract change:
  0.3.0). Before, pot added it for every run in its user systemd scope, whatever the backend; docker's daemon starts
  each container in a cgroup of its own, so the container backend under docker refused every run without a terminal.
  A backend's probe now lists `resource-limits` when what it starts stays in its caller's scope (bubblewrap; the
  container backend under podman, never under docker), and pot keeps it for a run in the scope only then
  (`compose.run_resources`). A run without limits says so: policy.json/1's new optional, Info
  `backend.resources` (`{ limits }` or `{ limits: null, why }`; prose, schema, fixtures, an invalid fixture, and the
  container backend reads it), the runs/1 `start` event's `resources` (a value added), the startup line (`no resource
  limits (the container backend can't keep its run in pot's scope here: pot doctor)`), `pot explain`'s `resources`
  row, `pot doctor` (unmarked: a fact of the engine), and a `requires` refusal's hint. `tests/run.sh sibling` runs its
  docker leg through pot (its killed dispatch now waits for the run's own commits, not the base's nine, which docker's
  slower start exposed).
- **No container run creates a user namespace, under podman too** (L1, decided 2026-11-23): every container a run
  starts (a sibling's and the look's git containers too) gets docker's default seccomp profile (moby v27.5.1,
  unchanged, built into `pot-container`) from the run folder, `--security-opt seccomp=RUNDIR/seccomp.json`, under both
  engines. podman's own default allowed `unshare -U`; under `--cap-drop all` docker's refuses `unshare` and `setns`,
  allows `clone` only with no `CLONE_NEW*` flag, and makes `clone3` ENOSYS, so libc falls back to `clone`. The
  profile is on the engine's command line, so no containers.conf or daemon default replaces it. bubblewrap's
  `--disable-userns` was already the rule ([container.md](docs/reference/container.md#user-namespaces)). The engine
  tests' docker leftover checks look at their own containers only (others run meanwhile).

### Fixed

- **Two runs starting at once in worktrees of one repository no longer collide** on its git directory's S1
  placeholders (`commondir`, `config.worktree`, `gitdir`). One stopped with "… appeared after pot resolved the
  workspace's pins: run again", or the first to end removed a placeholder the other still ran with. pot now places and
  removes them under the git directory's lock (in pot's state); a run takes on a placeholder another placed, and the
  last run out removes it (a start that found one the last run out removed meanwhile places it again). Each run lists
  what it relies on in `pins-used.json`, held while its pot lives, so a run killed outright counts for nothing: the
  next start takes its placeholders on, or removes them. A placeholder a run pot v0.2.0 started placed (listed in its
  `placeholders.json` alone) is taken on too, so its cleanup leaves it while a run relies on it. On every backend
  (Seatbelt untested here).
- **`pot --backend NAME`'s cleanup is that backend's** (and a context's `backend`), not the root's default.
- **`pot host CMD` at a terminal gives `CMD` the terminal** ([host](docs/reference/pot.md#host)): `CMD` is its own
  process group and the terminal's foreground, so tmux names the window after `CMD` (`claude`), not pot's `python3`;
  `^Z` stops the job and `fg` resumes it, as Seatbelt's runs do. Off a terminal, `CMD` runs in pot's group, as before.
  A bubblewrap run does the same: bwrap is its own process group in the terminal's foreground, and its `argv[0]` is
  the command's name, as bwrap stays the group leader (`ps` on the host shows `claude --args 3 …` for it).

### Upgrading

1. **End every run pot v0.2.0 started before switching** (`pot runs` lists them; let each end, or stop it). A v0.2.0
   pot that ends after the switch removes its S1 placeholders as v0.2.0 did, without asking whether a newer run in a
   worktree of the same repository took one on. That run has it bound read-only. Removed on the host, its bind is
   gone too (Linux detaches a mount whose file is removed in another namespace), so the run could create
   `config.worktree` or `commondir` there and point host git at a config it wrote. A v0.2.0 run that is lost (its pot
   killed) is safe: the newer pot's cleanup of it leaves what a live run relies on.
2. **Upgrade pot and its container backend together.** A `pot-container` built apart from this pot (an older one)
   reads policy.json strictly and rejects unknown fields, so it refuses every run once pot writes `backend.resources`
   (C1), as launch.json's `pins` needs this backend too. A root built by `pot.lib.mkRoot` builds both from one pot.

## v0.2.0 - 2026-11-21

### Added

- **policy.json/1, a contract** ([contracts/policy-1.md](contracts/policy-1.md)): a run's `policy.json` as prose, a
  JSON Schema (2020-12) and fixtures, for a backend built apart from pot. It says which fields a backend must
  enforce and which are for explanations, the backend's verbs, and what a backend must refuse rather than run
  weaker. pot writes exactly what 0.1.0 wrote: `tests/run.sh` validates every `policy.json` its runs write, and
  `pot explain --json`.
- **launch.json/1, a contract** ([contracts/launch-1.md](contracts/launch-1.md)): the launcher's facts beside
  policy.json, as prose, a JSON Schema (2020-12) and fixtures: which fields a backend must use, which are pot's own,
  and the keys a backend's `prepare` adds. pot writes exactly what 0.1.0 wrote: `tests/run.sh` validates every
  `launch.json` its runs write.

### Changed

- **run-env/1 no longer lets a release add a key to a policy item** within version 1: a new field, an item's key
  included, is a new version (policy.json/1). pot 0.1.0 added none.

### Fixed

- **`access = "none"` is no workspace at all**, in both backends: neither the repository nor its git directory is
  in the run, even under a folder a read request binds (masked, or denied under Seatbelt), and the command starts
  in the run's home. 0.1.0 treated `none` as `read`, so a context with `access = "none"` saw its workspace
  read-only. A clone context with `access = "none"` is refused, and `pot explain` and `pot why` say there is no
  workspace. Siblings: a run with `none` covers no read inside the workspace.
- **A `credential` or `mcp` binding with `via = "file"` is honoured.** The value goes to `/run/pot/secrets/NAME`,
  a file of the run's own (mode 400, read-only to the run, removed when it ends and at cleanup), and the variable
  holds that path; an `mcp` server's header comes from a `headersHelper` that reads the file. 0.1.0 passed the
  value as the variable whatever `via` said. **Breaking for a binding that says `via = "file"` for a program that
  reads the key from its variable** (Claude's `CLAUDE_CODE_OAUTH_TOKEN`, pi's keys, a gateway key, as earlier
  examples did): set `via = "env"` (or drop `via`), keeping `from.file`. The examples now do.

## v0.1.0 - 2026-11-21

pot in its own repository, extracted from graft v2.22.0 with its history. It reads and writes exactly what graft
v2.21.0's pot does: the same kit/1, pot-lib/1, pot-kits/1, grants/1 (the same canonical items and digests, so every
grant still applies), run-env/1 and runs/1, and the same state folder. A root can move to it and back
([Release checks](docs/development.md#release-checks)).

### Upgrading from graft's pot

In a root (`~/.workstation`, or a flake built with `graft.lib.mkRoot`):

1. Take pot as an input in place of graft:
   `inputs.pot.url = "git+https://github.com/danielnaab/pot?ref=refs/tags/v0.1.0&exportIgnore=1";` (or
   `github:danielnaab/pot/v0.1.0`), and `nixpkgs.follows = "pot/nixpkgs"` where you followed `graft/nixpkgs`.
2. Rename what you take from it: `graft.lib.mkRoot` → `pot.lib.mkRoot`, `graft.kits.claude-code` →
   `pot.kits.claude-code`, `graft.kits.pi` → `pot.kits.pi`, `graft.apis.*` → `pot.apis.*`, and
   `inputs.graft.homeManagerModules.pot` → `inputs.pot.homeManagerModules.pot` (or `.default`). The options under
   `programs.pot` are unchanged.
3. Build and switch (`home-manager switch`). `pot doctor` prints `pot 0.1.0`. No grant is asked again.

To go back, revert the input and switch again: graft v2.21.0's pot reads everything 0.1.0 wrote.

A repository's own `pot-kits` keeps working as it is: a bundle that graft's mkFlake built is read the same way. A
repository moves to tuteur on its own schedule, and then declares `inputs.pot` for its bundle
([pot-lib/1](contracts/pot-lib-1.md)).

### Changed

- **pot's own flake.** `lib.mkRoot`, `lib.pot.kitsFor` (the path pot-lib/1 promised), `kits.claude-code`,
  `kits.pi`, `apis`, `homeManagerModules.pot` and `homeManagerModules.default`. `packages.default` and
  `apps.default` are pot with its default root (`nix run github:danielnaab/pot -- CMD`), also named `pot`.
- **Messages name pot.** `pot.lib.mkRoot: …`, `pot.kits.claude-code: …`, `pot.kits.pi: …`, `pot.apis.gateway: …`;
  the in-run README says "pot"; a darwin root built before Seatbelt's return is rebuilt "with this pot"; a wrapper
  under a root too old for wrapped commands says `take pot 0.1.0 or later in your root (home-manager switch)`.
  The refusal of a `graft-kits`-only flake still names graft, which wrote those bundles.
- **"submodule kit"** in messages and prose for what graft called a scion kit: `pot explain`'s list is
  `submodules:`, `pot doctor` says `no submodule kits`, and `pot review --fetch` names "that submodule's refs".
  Field names stay in the v1 contracts (`scions` in pot-kits/1's `kit.json`, runs/1's `after.scions` and
  `clone.scionCommits`).
- **`pot init`** writes a root on `inputs.pot` (`pot.lib.mkRoot`, `pot.kits.claude-code`,
  `nixpkgs.follows = "pot/nixpkgs"`), pinned to this release (`github:danielnaab/pot/v0.1.0`, from pot's version,
  so it can't fall behind as v2.21.0's `graft/v2.20.0` had). `POT_INIT_URL` replaces `POT_INIT_GRAFT`.
- **pot's version is its own**, set once in `core/pot.py` (`VERSION`); `pot doctor` prints it.
- **`kits.just`'s header** (pot-kits/1) names no producer:
  `# Generated from the kits' recipes (pot-kits/1) by the bundle's producer, which writes and compares it:`. A
  producer that compares the file's bytes (tuteur's check) writes it again with its sync. The wrappers' first
  comment says `pot (pot-kits/1)`.

### Added

- **A repository with submodules and a flake but no `pot-kits`** gets one line at start, on stderr, whatever
  `POT_QUIET` says: `pot (CONTEXT): DIR's flake has no pot-kits; its own kits and protections are not applied`.
- **[trailer/1](contracts/trailer-1.md)**, the `Pot-Run:` trailer that `pot trailer` has written since graft
  v2.21.0, as a contract: prose, a schema and fixtures, which tuteur's `ci signers` reads.
- **[pot-lib/1](contracts/pot-lib-1.md) is open to any producer**, with a producer of your own as its example.
- **Release checks**: the golden grant test against graft v2.21.0's `golden.json`, byte for byte, and
  `tests/run.sh rollback` ([Development](docs/development.md#release-checks)).

### Kept for 0.1.x

- `GRAFT_SANDBOX*` stays refused in kits' `env.set` and `--env` (graft v2.14.0's names); 0.2.0 drops the check.
