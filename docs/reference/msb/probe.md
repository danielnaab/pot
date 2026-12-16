---
status: draft
---
# pot-msb probe

`pot-msb [--config CONFIG] probe RUNDIR` prints the guarantees this host proves for the msb backend, as pot's
backends do ([policy.json/1, For backend authors](../../../contracts/policy-1.md#for-backend-authors)): `{ "guarantees":
[ … ] }`, or none beside an `error`. It always exits 0; pot refuses the run when the list is empty, and probes this
backend for every run, never from a cache. It boots no VM. See [the msb backend](../msb.md#probe) for the checks and
their order.

These transcripts run in `probe.in/`. `fake-msb` stands in for msb 0.8.5 and answers only `--version`; `fake-bwrap`
is never reached. KVM is always a regular file or a missing path here, so every transcript ends at or before the
KVM check: a host whose `/dev/kvm` opens, with the pinned msb and bubblewrap, is tested by `tests/vm.rs` and
`tests/run.sh msb` instead. They run on Linux only: built for another OS, probe answers every config with
`the msb backend runs on Linux only in this release` (`tests/transcripts.rs` checks that there).

msb is always the config's, an absolute path to a file: pot's root names the pinned build (`nix/msb.nix`). The
backend never runs an msb it finds on `PATH`, where a repository's `bin`, or a run, could put a program of its own:

```console
$ pot-msb --config empty.json probe .
{"error":"the backend's --config names no msb program: give its absolute path (pot-msb never runs an msb it finds on PATH)","guarantees":[]}

$ pot-msb --config relative.json probe .
{"error":"the backend's --config names msb [..]

$ pot-msb --config missing.json probe .
{"error":"msb: can't run [CWD]/no-such-msb: not found","guarantees":[]}

$ pot-msb --config no-bwrap.json probe .
{"error":"the backend's --config names no bwrap program: give its absolute path (pot-msb never runs a bubblewrap it finds on PATH)","guarantees":[]}

```

The config names the version msb must report, and msb must report it. `msb --version` runs with the caller's
environment cleared but for `HOME` and `MSB_HOME`, both a private folder of its own, removed after (`fake-msb` fails
if the runner's `MSB_HOME`, or any other variable of the caller's, reaches it):

```console
$ pot-msb --config no-version.json probe .
{"error":"the backend's --config names no msbVersion (the pinned msb's)","guarantees":[]}

$ pot-msb --config old.json probe .
{"error":"msb 0.8.4 is not the pinned 0.8.5","guarantees":[]}

```

KVM's device (the config's `kvm`, default `/dev/kvm`) must be a character device, misc 10:232, that opens
read-write:

```console
$ pot-msb --config not-kvm.json probe .
{"error":"[CWD]/not-kvm is not KVM's device (10:232): the msb backend needs KVM (the kvm group)","guarantees":[]}

$ pot-msb --config no-kvm.json probe .
{"error":"[CWD]/no-kvm: No such file or directory: the msb backend needs KVM (the kvm group)","guarantees":[]}

```

A config key the backend does not know is refused, as an unknown field of policy.json is:

```console
$ pot-msb --config unknown-key.json probe .
{"error":"the backend's --config unknown-key.json: network: unknown field `network`","guarantees":[]}

```

Past its last check (never reached here: KVM is not usable), probe lists `private-proxy` too when the config's
network programs are there: `python` and `proxy` files, `socat` a real file (no link) under a path of `netClosure`,
and `setpriv` a file (`net_gaps`, which `prepare` shares).

The limits (`cpus`, `memory`, `disk`, `maxDuration`, `bundleMax`) are read by `prepare`, not here
([prepare](prepare.md)).

`[..]` in an expected line matches the rest of it (the transcripts' runner reads a backslash as a path separator,
so a line with one is cut there).

## Sources

- [backends/msb/src/probe.rs](../../../backends/msb/src/probe.rs): `probe`, `version_gap`, `kvm_gap`, `clone_tools`,
  `GUARANTEES`, `KNOWN`, `net_gaps`, `guarantees`
- [backends/msb/src/config.rs](../../../backends/msb/src/config.rs): `read` (unknown keys, `./NAME`), `program`,
  `NOT_FROM_PATH`
- [backends/msb/tests/transcripts.rs](../../../backends/msb/tests/transcripts.rs): the runner, and the caller's
  variables it sets
