---
status: draft
---
# pot-msb: refusals

What `prepare` says to each of [policy.json/1's fixtures](../../../contracts/fixtures/policy-1/), and to policies
written for this backend that ask for what it does not carry out. Every gap is named in one line, `pot
(<context>): the msb backend does not carry out yet: X; Y`, exit 1, never dropped ([the msb backend](../msb.md#refusals)).

These transcripts run in `refusals.in/`. The run folders are written by the test before the pages run
(`backends/msb/tests/transcripts.rs`): each fixture copied as its `policy.json` (pot-msb reads it only as a regular
file, never through a link), with the one `launch.json` here, a dispatch clone's.

## The fixtures as written

They were written for bubblewrap and Seatbelt, so a backend built apart refuses them (rule 1):

```console
$ pot-msb --config config.json prepare --print dispatch-clone
? 1
pot (dispatch): policy.json is for the bubblewrap backend, not msb

$ pot-msb --config config.json prepare --print git-fetch
? 1
pot (work): policy.json is for the bubblewrap backend, not msb

$ pot-msb --config config.json prepare --print inspect
? 1
pot (inspect): policy.json is for the bubblewrap backend, not msb

$ pot-msb --config config.json prepare --print nix
? 1
pot (work): policy.json is for the bubblewrap backend, not msb

$ pot-msb --config config.json prepare --print pi-agent
? 1
pot (work): policy.json is for the bubblewrap backend, not msb

$ pot-msb --config config.json prepare --print seatbelt
? 1
pot (dispatch): policy.json is for the seatbelt backend, not msb

$ pot-msb --config config.json prepare --print sibling
? 1
pot (work): policy.json is for the bubblewrap backend, not msb

$ pot-msb --config config.json prepare --print work-bindings
? 1
pot (work): policy.json is for the bubblewrap backend, not msb

$ pot-msb --config config.json prepare --print work-siblings
? 1
pot (work): policy.json is for the bubblewrap backend, not msb

```

## The fixtures as if written for msb

The same fixtures with `backend.name` msb and nothing else changed: what each would need from this backend. A
guarantee the policy proves that this backend's probe never lists is a gap (`in-place`, `protected-as-mounts`,
`root-files`, `resource-limits`; and `private-proxy` here, since `config.json` names no proxy programs), and so is
each credential or mcp binding, state mount, `read`, `write` or `socket` item, `view`, `dir` item and `file` item
but a fixed one in the home; the network and the relay bindings are gaps here for their programs
([below](#the-network-and-the-relays)). A run in place is
refused here too; pot refuses it before (exit 2, before any clone exists: [Which backend](../pot.md#which-backend)).
`msb-seatbelt`'s workspace is not where this `launch.json` starts the command:

```console
$ pot-msb --config config.json prepare --print msb-dispatch-clone
? 1
pot (dispatch): the msb backend does not carry out yet: the protected-as-mounts guarantee; the in-place guarantee; the private-proxy guarantee; the root-files guarantee; the resource-limits guarantee; the network (nothing.invalid:1, nothing.invalid:2: the config's proxy programs: no proxy, no socat, no setpriv, no netClosure)

$ pot-msb --config config.json prepare --print msb-git-fetch
? 1
pot (work): the msb backend does not carry out yet: in-place runs (it runs dispatch clones only: pot dispatch, or --clone); the protected-as-mounts guarantee; the in-place guarantee; the private-proxy guarantee; the root-files guarantee; the resource-limits guarantee; the network (nothing.invalid:1: the config's proxy programs: no proxy, no socat, no setpriv, no netClosure); a git.fetch binding (the config's broker programs: no broker, no shim, no shimClosure, no socat, no setpriv, no netClosure); git.fetch's broker needs ssh on the host's PATH

$ pot-msb --config config.json prepare --print msb-inspect
? 1
pot (inspect): the msb backend does not carry out yet: in-place runs (it runs dispatch clones only: pot dispatch, or --clone); the protected-as-mounts guarantee; the in-place guarantee; the private-proxy guarantee; the root-files guarantee; the resource-limits guarantee; inspect's view

$ pot-msb --config config.json prepare --print msb-nix
? 1
pot (work): the msb backend does not carry out yet: in-place runs (it runs dispatch clones only: pot dispatch, or --clone); the protected-as-mounts guarantee; the in-place guarantee; the private-proxy guarantee; the root-files guarantee; the resource-limits guarantee; the network (inline.example:443, nothing.invalid:1: the config's proxy programs: no proxy, no socat, no setpriv, no netClosure); a nix binding (the config's relay programs: no socat, no setpriv, no netClosure); the nix capability's relay needs nix on the host's PATH

$ pot-msb --config config.json prepare --print msb-pi-agent
? 1
pot (work): the msb backend does not carry out yet: in-place runs (it runs dispatch clones only: pot dispatch, or --clone); the protected-as-mounts guarantee; the in-place guarantee; the private-proxy guarantee; the root-files guarantee; the resource-limits guarantee; the network (api.pi-test.example:443, lan.pi-test.example:11434: the config's proxy programs: no proxy, no socat, no setpriv, no netClosure); a credential binding (credentials come later); a status.relay binding (the config's broker programs: no broker, no shim, no shimClosure, no socat, no setpriv, no netClosure); state mounts (~/.pi/agent); dir items

$ pot-msb --config config.json prepare --print msb-seatbelt
? 1
pot (dispatch): the msb backend does not carry out yet: clone mode at the clone's own path (the policy does not prove same-path-clone); the in-place guarantee; the private-proxy guarantee; the network (api.x:443: the config's proxy programs: no proxy, no socat, no setpriv, no netClosure); a working directory outside the workspace and the home (/tmp/pot-test/nc)

$ pot-msb --config config.json prepare --print msb-sibling
? 1
pot (work): the msb backend does not carry out yet: in-place runs (it runs dispatch clones only: pot dispatch, or --clone); the protected-as-mounts guarantee; the in-place guarantee; the private-proxy guarantee; the root-files guarantee; the resource-limits guarantee; the network (nothing.invalid:1: the config's proxy programs: no proxy, no socat, no setpriv, no netClosure)

$ pot-msb --config config.json prepare --print msb-work-bindings
? 1
pot (work): the msb backend does not carry out yet: in-place runs (it runs dispatch clones only: pot dispatch, or --clone); the protected-as-mounts guarantee; the in-place guarantee; the private-proxy guarantee; the root-files guarantee; the resource-limits guarantee; the network (nothing.invalid:1, mcp.example:443: the config's proxy programs: no proxy, no socat, no setpriv, no netClosure); a credential binding (credentials come later); an mcp binding (credentials come later); a status.relay binding (the config's broker programs: no broker, no shim, no shimClosure, no socat, no setpriv, no netClosure); state mounts (~/.st); the reassert file ~/.st/conf.json (only a fixed file in the home)

$ pot-msb --config config.json prepare --print msb-work-siblings
? 1
pot (work): the msb backend does not carry out yet: in-place runs (it runs dispatch clones only: pot dispatch, or --clone); the protected-as-mounts guarantee; the in-place guarantee; the private-proxy guarantee; the root-files guarantee; the resource-limits guarantee; the network (nothing.invalid:1, nothing.invalid:2, nothing.invalid:3: the config's proxy programs: no proxy, no socat, no setpriv, no netClosure)

```

## A policy for msb that asks too much

The policy `prepare.md` prints ([prepare](prepare.md)), changed in one way each: its `AGTOK` variable a secret; no
`same-path-clone` proved; its clone somewhere other than the run folder's `clone`:

```console
$ pot-msb --config config.json prepare --print secret
? 1
pot (vm): the msb backend does not carry out yet: the secret variable AGTOK (credentials come later)

$ pot-msb --config config.json prepare --print not-same-path
? 1
pot (vm): the msb backend does not carry out yet: clone mode at the clone's own path (the policy does not prove same-path-clone)

$ pot-msb --config config.json prepare --print clone-elsewhere
? 1
pot (vm): the msb backend does not carry out yet: a clone that is not the run folder's (/tmp/pot-test/nstate/runs/7446/clone, not [CWD]/clone-elsewhere/clone)

```

## The network and the relays

With `config.json`, which names none of the network's programs (`proxy`, `socat`, `setpriv`, `netClosure`, and for
the broker `broker`, `shim`, `shimClosure`), each network grant and relay binding above says what is missing:
`the network (HOSTS: the config's proxy programs: …)`, `a status.relay binding (the config's broker programs: …)`,
`a nix binding (the config's relay programs: …)`. `--print` reads only the config and its closure files; without
it, each program must also be a file, and socat a real one (no link). `config-net.json` names them all, and
`launch-net.json` the host's tmux, ssh, workmux and nix. What is still refused then: a nix binding without host
nix (`launch.json` names none), a policy that proves `closure-store` with a nix binding (core drops it: the run
shares the whole store), git.fetch without host ssh, and credentials:

```console
$ pot-msb --config config-net.json prepare --print nix-no-host-nix
? 1
pot (vm): the msb backend does not carry out yet: the nix capability's relay needs nix on the host's PATH

$ pot-msb --config config-net.json prepare --print nix-closure-store
? 1
pot (vm): the msb backend does not carry out yet: closure-store with the nix binding (it shares the whole store)

$ pot-msb --config config-net.json prepare --print git-fetch-no-ssh
? 1
pot (vm): the msb backend does not carry out yet: git.fetch's broker needs ssh on the host's PATH

$ pot-msb --config config-net.json prepare --print msb-work-bindings
? 1
pot (work): the msb backend does not carry out yet: in-place runs (it runs dispatch clones only: pot dispatch, or --clone); the protected-as-mounts guarantee; the in-place guarantee; the root-files guarantee; the resource-limits guarantee; a credential binding (credentials come later); an mcp binding (credentials come later); state mounts (~/.st); the reassert file ~/.st/conf.json (only a fixed file in the home)

```

## Invalid fixtures

Refused for the rule each breaks first, before anything of this backend's is checked:

```console
$ pot-msb --config config.json prepare --print invalid-capability-without-binding
? 1
pot (work): policy.json/1: item capability "status.relay": no binding

$ pot-msb --config config.json prepare --print invalid-clone-in-place
? 1
pot (work): policy.json/1: workspace /tmp/pot-test/sbc: a clone in mode in-place

$ pot-msb --config config.json prepare --print invalid-credential-value
? 1
pot (work): policy.json/1: bindings[1].value: unknown field `value`

$ pot-msb --config config.json prepare --print invalid-effective-unsandboxed
? 1
pot (work): policy.json/1: item unsandboxed "": an unsandboxed item in effect, which a backend never runs

$ pot-msb --config config.json prepare --print invalid-hidden-not-effective
? 1
pot (work): policy.json/1: item hidden "~/.ssh": a limits item that is not in effect

$ pot-msb --config config.json prepare --print invalid-network-without-port
? 1
pot (work): policy.json/1: item network "example.com": not host:port

$ pot-msb --config config.json prepare --print invalid-not-effective-without-why
? 1
pot (work): policy.json/1: item network "api.anthropic.com:443": not in effect, and no why

$ pot-msb --config config.json prepare --print invalid-resources-unknown-field
? 1
pot (dispatch): policy.json/1: backend.resources.until: unknown field `until`

$ pot-msb --config config.json prepare --print invalid-row-admitted-and-refused
? 1
pot (work): policy.json/1: children: row root:relay:relaytest is neither admitted nor refused, or both

$ pot-msb --config config.json prepare --print invalid-unknown-field
? 1
pot (work): policy.json/1: owner: unknown field `owner`

$ pot-msb --config config.json prepare --print invalid-version-2
? 1
pot (work): policy.json's version is not 1: this backend reads version 1 only

```

## Sources

- [backends/common/src/policy.rs](../../../backends/common/src/policy.rs): `parse`, `check_backend` (shared with
  the container backend)
- [backends/msb/src/plan.rs](../../../backends/msb/src/plan.rs): `plan` (each gap), `binding_gaps`
- [backends/msb/src/probe.rs](../../../backends/msb/src/probe.rs): `net_gaps_on`, `broker_gaps_on`, `relay_gaps_on`
- [backends/msb/src/main.rs](../../../backends/msb/src/main.rs): `load`, `make_plan`
- [backends/msb/tests/transcripts.rs](../../../backends/msb/tests/transcripts.rs): `refusal_dirs`
