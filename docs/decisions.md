---
status: working
---
# Decisions

Why pot is the way it is. The first two decisions were made while pot shipped inside graft (graft v2.14.0 to
v2.22.0), and moved here with it; their version numbers are graft's releases.

## Enforce the boundary in a sandbox, not in rules

Since graft v2.14.0, pot (then graft's sandbox) runs agents and other commands in a sandbox that enforces what they may read, write and
reach. Rules in `knowledge-base.yaml`, `AGENTS.md` and an agent tool's permission list are context: an agent can
misread them, and a program that the agent starts never reads them. A sandbox stops a write or a connection
whatever the agent read.

How it does so changed in graft v2.15.0: [Roots grant reach; kits only ask](#roots-grant-reach-kits-only-ask)
replaces v2.14.0's launcher. These parts of v2.14.0's decision still hold there:

- **A run never writes what decides the sandbox, or what the host runs.** `flake.nix`, the producer's files
  (each `tuteur.nix`, or graft's `graft.nix`), `.gitmodules`, `.envrc`, `justfile`, `.pre-commit-config.yaml`, the git metadata and agent configuration are
  read-only inside, at any depth.
- **The terminal stays the caller's.** A command that shares a terminal could push input into it (`TIOCSTI`).
  A seccomp filter refuses it, whatever the kernel's `dev.tty.legacy_tiocsti` says.
- **Every value names its source.** v2.14.0's `--explain` became `pot explain` and `pot why`.
- **Never fall back unsandboxed.** `pot host` and a granted `unsandboxed` request are the only ways out, and both
  are explicit.

## Roots grant reach; kits only ask

Since graft v2.15.0, `pot CMD` runs a command as a run, under a policy that it composes at each start from **kits** and
the **grants** in the person's **root** ([pot](reference/pot.md#the-model)). A repository, a provider and
an agent each ship a kit: what a run sees, its limits, and the reach it requests. A request does nothing until the
person grants it with `pot grant`, at a terminal, into a grants file that no run can see. A **context** (`work`,
`inspect`, `host`) is where a run starts from.

The design's principles:

1. **Anyone may add see and limits; only the root adds reach.** Reach enters a run through a grant that the root
   holds, or a flag that the person typed for one run. A binding carries out a granted capability; it is not a
   third source.
2. **Approval is fixed to what was approved.** A grant records a kit's request set by digest, and for powerful
   items on code that the root does not pin, its source. Any change stops that kit's runs until it is granted
   again. Asking for less needs no approval.
3. **Nothing a run writes widens a later run, or is taken by the host as fact.** A run never writes a root, its
   grants file or `pot`'s state. `pot` decides who a kit is from host facts (the root's store, a verified release
   tag, the repository's origin), never from what a repository says about itself.
4. **Output is untrusted until it crosses as data.** In place, protected paths are defence in depth: the tree
   after a run is like a stranger's pull request.
5. **Delegation only narrows,** except by an allowance that the root granted.
6. **One policy, many backends, guarantees probed, never weaker in silence.** A context may require guarantees.
   Nothing falls back to a weaker policy, backend or no sandbox unless the root or the person says so.
7. **Every value and denial names its source and its fix.**

Why:

- **A repository granted itself.** In graft v2.14.0, a consumer's `flake.nix` named the scions whose requests applied
  (`sandbox.grant`). The repository that a run works on decided its own reach, and an agent on the host could add
  a grant in a commit. Now only the person's root grants, and a repository's own needs are a kit like any other.
- **A grant by name followed every upgrade.** In v2.14.0, an upgrade pull request that moved a granted scion
  applied its new requests too, shown as one gitlink. Now a grant is fixed to a digest, and a kit that asks for
  more stops until it is granted again.
- **Reach belongs to the command, not the repository.** One `NODE_OPTIONS` or `ANTHROPIC_BASE_URL` from a kit
  would steer the agent that holds the reach. So what configures a program follows that program's command, and a
  repo kit's tools are its only see items that reach every run.
- **The agent's needs were declared in every repository.** v2.14.0's guide made each repository list Claude
  Code's paths, hosts and token, and made `~/.claude` writable, with every project's transcripts. Now the root
  defines the agent kit once, and each run gets its own agent home, with state scoped per account, workspace and
  context.
- **Agents could not see a denial.** Most clients print only `CONNECT tunnel failed, response 403`. `pot` writes
  each denial to a file that the run can read, gives it to Claude through a hook, and shows it on the person's
  tmux pane. Writing it to the run's terminal corrupts a full-screen program.
- **Diagnosis needed a host shell.** `inspect` reads the machine except secrets and changes nothing, so an agent
  can diagnose a failed switch without unrestricted access.

Costs accepted:

- **Experimental, and Linux only from v2.15.0 to v2.17.1.** On macOS, `pot` refused with a message; v2.14.0 was
  the last release with a Seatbelt sandbox until the port (a Seatbelt backend, weaker: no process or network
  isolation, a dispatch clone at its own path). v2.15.0, a minor version, broke v2.14.0's sandbox, and its
  CHANGELOG says so.
- **Wrapped kit commands start a sandbox each,** and run unwrapped, with a stderr line, where there is no root's
  pot (no launcher, or a root older than v2.18.0). A deployment with no root takes the unwrapped tools on
  purpose. A wrapped start costs 0.3–0.5 s on platform-vm (8 ms unwrapped), and a sibling started from inside a
  run about 45 ms more (a nested child took about 0.2 s until v2.19.2).
- **Siblings, not nesting (v2.20.0).** A kit command with its own, narrower policy is started by the host beside the
  run that asked, under its own grant only: a sibling holds nothing of its caller's, and its caller nothing of the
  sibling's, on Linux and macOS alike. The price is that `narrower()` is now the only containment between them:
  every dimension nesting held for free is checked and tested on its own
  ([siblings, not nesting](reference/pot-siblings.md)). No run keeps user namespaces. A sibling is
  non-interactive, never outlives its request, and has no access to its caller's `/tmp`.
- **A person needs a root:** a home-manager module, pot's default root, or one that `pot init` writes.
- **Grants are readable.** Hidden means unmounted and unwritable. A grants file is readable through the root's git
  history wherever that `.git` is readable, `inspect` included. Grants hold no secrets.
- **`pot grant` is a speed bump.** It refuses agents and reads from `/dev/tty`, but an unrestricted host agent can
  edit the grants file or script a terminal. Plain `claude` stays unrestricted by choice.
- **In place, the repository's history is not protected.** A `work` run can commit, and can delete refs. Push what
  you need to keep. New git metadata, gitlinks and changed host-run files are reported after the run, not
  prevented. **`dispatch` removes this cost** for unattended work: the run works in a clone in pot's state, which
  carries only `user.*` and the origin URLs (without their credentials), so it never reaches the repository's history, hooks or config. Its
  commits reach the host only through a sandboxed `upload-pack` with fsck, which runs no hook, config or filter of
  the clone's, and only into `refs/remotes/pot-<id>/*` when the person runs `pot review ID --fetch`. A nested
  repository planted in the clone stays there.
- **What `dispatch` does not remove:** the fetched commits are still untrusted output. The host's look after the
  run flags host-run files, unsigned commits, new gitlinks, and repo-kit and root-repository changes for review; it
  does not prevent them. Read the branch as you would a stranger's pull request before you merge it.
- **A root repository changes only through a reviewed branch.** `work` refuses there. `dispatch` returns the change
  as a branch, and `pot review` flags changes to the grants file and to `programs.pot`. Review it before the
  switch.
- **Clones take disk space** until `pot review ID --discard`, or until `keepDays` or the size cap removes them. Those
  remove only clones that were fetched, discarded or have no commits: pot never deletes unfetched commits on its
  own, and names the runs still waiting for review when the cap is reached.
- **Resource limits cover only runs without a terminal,** and only where user systemd runs: a `systemd-run --user
  --scope` with a memory and a task limit. An interactive run has none.
- **The `nix` capability depends on experimental Nix features,** and shows the run the whole store.
- **Linux needs unprivileged user namespaces.** Docker's default seccomp profile blocks them.

Reopen when unprivileged user namespaces are no longer available on the machines that run pot, or when a kit's
real needs cannot be expressed as requests that a root grants.

Not yet: agents starting agents and siblings that outlive their request (with `pot serve`); brokers for `git.push` and proxy credentials; widening delegation through a supervisor; a VM
backend for code that no one has reviewed.
## Two repositories: tuteur produces kits, pot runs them

Since 0.1.0, pot is its own repository and flake, `github:danielnaab/pot`, with its own version line, starting
again below 1.0. graft became two: tuteur, which pins other repositories as git submodules at release tags and
wires what they ship into a flake, and pot. The rule: **pot depends on nothing of tuteur's; tuteur only produces
kits for pot**, as kit/1 values. pot's flake never names tuteur or graft.

From graft v2.16.0 the two shared one repository with one-way arrows: graft called one function of pot's,
`kitsFor`, and pot found a repository's kits from git facts alone. graft's decision named the condition for the
split: `kit/1` and `pot-kits/1`, the two seams, unchanged for two releases. graft v2.18.0 and v2.19.0 were those
releases ([pot's contracts](../contracts/README.md)), so the condition is met.

How the seams fall (Daniel, 2026-11-21):

1. **The consumer declares `inputs.pot`.** tuteur's mkFlake calls `inputs.pot.lib.pot.kitsFor` when a consumer's
   flake brings pot, and writes no `pot-kits` when it does not. tuteur never depends on pot, and a consumer that
   runs nothing under pot locks nothing of pot's. `lib.pot.kitsFor` keeps the path that
   [pot-lib/1](../contracts/pot-lib-1.md) promised, and the contract is open to any producer: a flake of one's own
   can call it.
2. **A consumer's `inputs.pot` does not follow the root's pot.** The producer's pot writes the bundle, the root's
   pot reads it, and [pot-kits/1](../contracts/pot-kits-1.md) is what lets the two be pinned apart.
3. **pot-kits/1 and runs/1 keep the field `scions`** (and runs/1 `scionCommits`) until each has another reason to
   reach /2: values, not fields, change within a version. pot's prose and messages say "submodule kit", because
   a git submodule at a release tag is pot's own git fact, not a tuteur concept. (2026-12-07: runs reached /2 for the
   Rex pane and the thread, and its record says `submoduleCommits`; the log's `after` event keeps `scions`, since
   older and newer pots share a state folder.)
4. **The `Pot-Run:` trailer is a contract,** [trailer/1](../contracts/trailer-1.md), because tuteur's `ci signers`
   reads it (an `agent@` signature needs one). `ci signers` stays in tuteur for now.
5. **knowledge-base-kit is a development input only** (`dev/flake.nix`), as it was in graft. pot's own flake then
   names no tool of its docs, and there is no cycle: tuteur's tests take pot, and pot's docs check takes only the
   kit.
6. **pot warns when a repository's producer gave it nothing.** Without `inputs.pot`, a tuteur consumer has no
   bundle, and so none of the protections that tuteur has pot apply (its provider files and its submodules
   folder). pot cannot tell why, but it can see the shape: a repository with submodules and a flake but no
   `pot-kits` gets one line at each start, `pot (work): DIR's flake has no pot-kits; its own kits and protections
   are not applied`, never silenced by `POT_QUIET`. It needs no tuteur convention to say so.

Also:

- **pot's grants and state do not move.** 0.1.0 reads and writes exactly what graft v2.21.0's pot does: grants/1
  (canonical 1, frozen), runs/1, and the layout of its state folder. The golden grant test's digests are
  byte-identical, so every existing grant still applies, and a root can go back to graft's pot. Both are release
  checks ([Development](development.md)).
- **Names that were graft's go,** with two kept on purpose for 0.1.x: pot still refuses `GRAFT_SANDBOX*` in a
  kit's `env.set` (graft v2.14.0's variables), until 0.2.0; and the refusal of a flake with graft v2.15.0's
  `graft-kits` still names graft, which wrote those bundles.
- **Costs:** a consumer that runs under pot adds one input and keeps it current (tuteur's `upgrade` moves an input
  named `pot`, patches only below 1.0). A root and a consumer can hold two pots, which only pot-kits/1 joins.

Reopen when a second runner of kits appears, or when a producer needs to read a pot format.

## A grant follows a pin move to a person-signed release

Since 0.6.0, a root may name **release signers** (`programs.pot.releaseSigners`, an `allowed_signers` file). A
kit's powerful grant then holds, without asking, when its source changed only by moving pins to release tags
that one of those signers signed: a submodule kit's gitlink, or a repo kit's `flake.lock` inputs, `flake.nix`'s tag
literals and gitlinks ([Release moves](reference/pot.md#release-moves)). Its requests are still compared, so a kit
that asks for more asks.

Why:

- **The grant asked again what the tag had answered.** A grant asks "do I trust this code with these powers". When
  the code is a release of the person's own provider and the person signed that tag, the re-grant adds no
  information: its diffstat showed a `flake.lock`, nothing a release review had not seen. Each routine upgrade
  needed a `pot grant` at a terminal, which kept agents from landing upgrades alone.
- **Principle 3 holds.** Who signs is a host fact: the root names the signers, never a repository, and the tag
  objects are fetched from each input's URL into pot's state and verified there with `ssh-keygen -Y verify -n git`.
- **The grants file stays a person's.** The acceptance is computed at each start, recorded in the run's `start`
  event and shown by `pot explain`; nothing is written to the grants file, which still holds only what a person
  granted (and signed, with the root's commit).

Costs accepted:

- **Every moved node must be a signed release, or what one locks.** A transitive input is accepted only when it is
  locked exactly as a moved release's own `flake.lock` locks it. A `nix flake update` that also moves nixpkgs, a
  branch or commit pin, or an added input asks, as before.
- **`flake.nix` may change in its release tag literals.** A literal is also a value its code can read; the code
  around it is the granted code, so a literal swap cannot add code, but it can choose among what the granted code
  already does.
- **Only the moves since the grant are judged.** A tree whose other changes were accepted by the narrowed
  comparison (the kit as built unchanged) and then moves a pin asks once, since the two rules do not combine.
- **A signer's key is the whole trust.** A leaked or retired key is handled by editing `releaseSigners`; the signers
  file is read at each check, so cached tags stop verifying too. An agent-signed tag is not a release signer's, and
  falls back to `pot grant`, as it should.
- **The first start after an upgrade fetches,** once per tag; offline it asks. The fetch is the host's git, with the
  host's credentials, as `ls-remote` already was for submodule kits.

Reopen when a release flow signs tags with a key that is not a person's (a lander's `release@` key under a signed
plan), or when grants gain delegation.

## A listed repository follows a provider's branch at signed commits

Since 0.8.0, a root may also name **edge signers** (`programs.pot.edgeSigners`, an `allowed_signers` file) and
**edge**, which repositories may follow which providers' branches. A listed repository's repo kit then keeps its
grant when its source changed only by moving pins to commits on a paired branch whose commit objects an edge signer
signed ([Edge moves](reference/pot.md#edge-moves)). Its requests are still compared.

Why:

- **Where the ecosystem is developed, a release per change is ceremony.** A workspace that takes its providers' `main`
  as soon as it lands asked for a `pot grant` at each pin move, or waited for a release. A merge to a provider's
  `main` is already reviewed and signed (the lander fast-forwards signed commits); the re-grant added nothing.
- **Principle 3 holds.** The root opts a repository in, names the providers and branch it may follow, and names the
  keys; a repository can't list itself. The branch is fetched from the URL into pot's state and the signature
  verified there with `ssh-keygen -Y verify -n git`.
- **A separate signer list.** Edge signers can include keys that are not a person's (an agent host's, a routine's)
  without making those keys release signers for every consumer that follows tags.

Costs accepted:

- **Unreleased code runs with the grant.** Each start names each edge move on its startup line, so it is never
  silent. Production roots list no repository.
- **Strict shape.** `flake.nix` stays byte for byte (the switch from a tag to a branch asks once); an input with no
  `ref` asks (the provider picks its default branch); an unsigned commit, such as a forge's merge commit, asks.
- **Submodule kits stay release-only.** A submodule kit's grant is keyed to `{ commit; tag; }` and its kit is verified
  by a release tag; a gitlink on a branch leaves it unverified. Following a branch is the consumer's choice for its
  repo kit, not a new trust in a provider's own kit.
- **Once on the branch is enough.** A commit the cached branch holds is not fetched again, so a later force-push
  that drops it does not take its acceptance back; removing the key from `edgeSigners` does.

Reopen when a provider's kit itself needs to follow a branch, or when the experiment ends.

## A move keeps its grant when kits.just is what pot generated from it

Since 0.9.0, a release or edge move that also rewrites the flake directory's `kits.just` (the patterns folder's, as
the producer writes it) keeps the repo kit's grant when the new file is, byte for byte, the bundle's own `kits.just`:
the text pot's `kitsFor` generated from the moved pins ([Release moves](reference/pot.md#release-moves)). Every
submodule must be at its gitlink with a clean working tree, and the flake's pins on disk must be the tree's. Anything else in the file asks.
Decided 2026-12-05.

Why:

- **pot wrote those bytes itself.** `kits.just` is `kitsJust` in pot's `lib/kits-for.nix`; the producer only copies
  it. pot has already built the bundle, which holds `kits.just`, before it decides the grant, so it compares against
  its own generator's output and reads nothing of the producer's (AGENTS.md rule 1).
- **The file adds no code beyond the move.** Each recipe is kit/1-checked in the generator: literal words, the first a
  command of that kit, run through its wrapper under that command's own grant. A recipe only gives a `just` name to
  code the signed move already brought. An attacker who can write the file has no freedom: it must equal pot's own
  output.
- **It was the only routine grant stop left.** Every upgrade that adds a recipe (notebook-kit v3.2.0's `fix-links`)
  regenerates the file, and the move alone would have kept the grant.

Costs accepted and options refused:

- **`just` runs the file on the host, outside pot,** so a hand-edited `kits.just` (any recipe body, a backtick) still
  asks: the grant check stays the one tripwire against a host-side edit. Ignoring the file was refused for that
  reason, and so was counting it as part of the pins move with no content check (a hostile recipe would land beside a
  signed bump).
- **The bundle is built from the files on disk, the moves are checked on the tree.** A `path:` build copies each
  submodule's working tree, edits, untracked and ignored files included, and a submodule kit is verified by its
  gitlink's tag, not its files. So every submodule (recursively) must be at its gitlink with nothing of its own, and
  the pins on disk must be the tree's. That costs a grant prompt for a stray file in a pattern's checkout, or in a
  commit hook with unstaged pin changes.
- **Matched by its name,** `kits.just` in the flake directory or one folder below it, with no new pot-kits/1 field:
  wherever it is, it must equal pot's output. Added, deleted or a symbolic link, it asks.
- **Not in the run record.** `pot explain` names the file; runs/1's `accepted` stays a list of pin moves, so the
  contract does not change.

Reopen when a file pot does not generate needs the same treatment (a kit-declared generator, run sandboxed).

## The host signs a run's commits as it makes them

Since 0.17.0, a run granted `git.sign` under a root that binds it has its commits signed by the host as it makes
them, through a relay on the run's broker ([git.sign](reference/pot.md#capabilities)): the run's git calls the
`pot-sign` shim as its ssh signer, and the broker signs a buffer only when it is a commit object of this run's own
(namespace `git`, no other header, under 1 MiB, the run's committer, its `Pot-Run:` naming the run, its tree and
parents in the run's repository, under a count cap), with the key the root's binding names. Decided 2026-12-26.

Why:

- **The ids a run reports are final.** Before, a lead re-signed a run's commits by rebase after the run, which
  changed every id the worker had reported, in place and in a clone alike.
- **The relay, not signing at staging.** Signing as the host stages a clone's commits misses in-place runs, and
  still changes the ids. There is no staging fallback: a root without the binding gets unsigned commits and the
  re-signing hint, as before.
- **pot stays key-agnostic, and no repository chooses its signer.** The root's binding names the key (principle 3);
  pot never reads a private key, `ssh-keygen` does, as it already does for the check/1 notes commit. The key never
  enters the run, and its file is hidden from every run.
- **The trailer becomes evidence for a relay-signed commit.** The host reads the message's `Pot-Run:` with git's
  own parser and signs only when it names the run, so for such a commit trailer/1's claim is one the host checked.

What the signature attests, and what it does not:

- **It does:** the host's pot, at run *X*'s request, signed this exact commit object with the root's key; its
  committer is the run's configured identity, its `Pot-Run:` is *X*, its tree and parents were in the run's repository, and
  run *X*'s log lists its id (the `after` event's `signed`, the only list that credits a commit as host-signed).
- **It does not:** that anyone reviewed it, that its tests pass, or that its content is safe. Reading the diff,
  the host gate and the merge stay where they were. A lead's re-signature used to come after the gate, so an agent
  key's signature also meant "a lead gated it"; with the relay it no longer does. Nothing reads it that way:
  tuteur's `ci signers` reads an `agent@` signature as "an agent made this, it needs a `Pot-Run:`", and pot's
  `edgeSigners` count only commits on a provider's `main`, which only a person's merge puts there.

Costs accepted and options refused:

- **A compromised run can have its own work signed,** whatever it contains, on any base it has, up to the cap: the
  same exposure as a lead re-signing a branch without reading it. It cannot have a tag, another run's commit, another
  committer's, a commit over objects it lacks, or anything outside namespace `git` signed (no `file` signature, no
  ssh login).
- **A commit kept from another run is refused:** a rebase of an earlier run's branch keeps that run's `Pot-Run:`.
  Sign such commits on the host, as before.
- **Bubblewrap and Seatbelt only.** They share the shim and the broker's arguments (`core/bwrap.py`); the container
  and msb backends render theirs in Rust, so there the capability is not carried out yet, with a reason in
  `pot explain`, rather than half-wired.
- **The committer is the host user.** The relay checks that the committer is the run's configured identity, and pot
  configures the run with the host user's `user.name` and `user.email` (on Daniel's machines, Daniel). So a
  relay-signed commit can carry the host user as its committer under the agent key: the key and the trailer say an
  agent run made it, the committer field does not. A committer identity of the run's own was left for later
  (review of PR #59, finding 3).
- **The object check reads the run's object folder** through a scratch repository of the broker's own, never the
  run's repository, whose configuration the run may write (a lazy fetch there would run a command on the host).
  The run writes that folder, so it is read only as it was when the broker started (a folder of its own at the same
  real path), with no link in `pack/` or at an asked id's loose file, and with no object alternates at all: a
  repository with `objects/info/alternates`, or a link at `objects/info` or at it, is refused (review of PR #59,
  finding 2, and its re-review). A snapshot at the start would trust what an earlier run in the same workspace
  planted (pot pins `.git/info`, not `objects/info`), and no repository of Daniel's uses alternates, so a workspace
  that borrows objects can't use `git.sign`. A link swapped in and out between the before and after checks still
  races them: the pid namespace hides host git's processes, not its file activity, so the run can watch its own
  object folder (inotify) and time the swap. Each win is still at most one commit over an object whose id the run
  already knows, or one bit of existence, bounded by the 100-refusal and 1000-signature caps. The real fix is host
  git's `cat-file` in a sandbox that mounts only the run's repository; that, and pinning `objects/info`, change
  sandbox policy, so they wait for their own change.
- **No `encoding` header,** not even a UTF-8 spelling: git log re-encodes a message from it before readers parse its
  trailers, and the host checks raw bytes (review of PR #59, finding 1). git writes none for UTF-8, so nothing pot's
  runs make is lost.

Reopen when the container or msb backend carries the shim, or when a run must sign a commit another run made.

## A context withholds a capability; a binding does not choose contexts

A context may name capabilities its runs do not get, `withhold = [ "git.sign" "mcp" ]`, though a kit requests them
and its grant holds them ([withhold](reference/pot.md#withhold)). A role such as a reviewer works in a clone without
the host signing its commits or reaching MCP servers, while the same agent kit signs in other contexts. Decided
2026-12-30.

Why:

- **A context limit, not a binding selector.** Contexts already hold limits (hidden paths, access, network), and
  anyone may add a limit while only the root adds reach (principle 1). A binding carries out a granted capability;
  it is not a third source of whether. A selector keyed by context would make a binding's absence a whether
  decision, could not be written over a `"*"` binding without a "null binding", and would report `no binding`, whose
  fix is to add one (principle 7). `withhold` reports `withheld by context NAME`, with its own source.
- **Grants do not move.** A request set is the same in every context, so digests and grant status are untouched; a
  grant is an upper bound, and withholding only narrows it (principle 2).
- **Before the binding lookup.** Nothing is bound, so every backend sets nothing up for it, from the same policy, and
  a withheld binding's key file is not checked at start. Siblings and hook commands are composed in the run's own
  context, so they are covered without a rule of their own.
- **Override along `extends`, as every field.** A union would be one field's special case and protects nothing: one
  author, the root, writes both contexts, and a child can already widen access, mode or network. Repeat the list to
  extend it.
- **inspect's floor is a property of its view.** `inspect` and every context extending it withhold `mcp` (as
  before) and now `git.sign`, whatever the field says; as a default in the builtin context, a root could clear it.
- **Capability names only, the reserved ones included.** Paths, the network and sockets have their own tools; a
  context may withhold `git.push` before it ships, so a new capability does not arrive unasked in a role that lists
  it. A `host` context runs no sandbox, so it may not withhold.

Reopen when a context needs to withhold a part of a capability (one MCP server), or a network host.

## Sources

- [pot](reference/pot.md), [siblings, not nesting](reference/pot-siblings.md)
- [pot's contracts](../contracts/README.md)
- [core/pot.py](../core/pot.py): finding the flake, the bundle and the missing-bundle warning, grants, runs;
  `release_moves`, `generated_why`, `scion_accepts`, `edge_pairs`
- [core/releases.py](../core/releases.py): fetching and verifying release tags, and edge commits (`Edges`)
- [core/broker.py](../core/broker.py) and [core/sign.py](../core/sign.py): git.sign's relay and its checks
- [lib/kits-for.nix](../lib/kits-for.nix): `kitsFor`, which any producer calls, and `kitsJust`, the text of
  `kits.just`
- graft's [decisions](https://github.com/danielnaab/graft/blob/v2/docs/decisions.md): "Enforce the boundary in a
  sandbox, not in rules", "Roots grant reach; kits only ask" and "One repository, one-way arrows between graft and
  pot", which the sections above replace
- The split's plan and Daniel's decisions (2026-11-21), in the flexion-assistant notebook: "pot: what moves to its
  own repository" and "the consumer migration"
