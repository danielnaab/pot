//! The run's plan: a pure function of the policy, the launcher's facts, the config's store paths and programs (and
//! what probe.rs found of them) and the run folder's path. Everything this backend can't carry out is a gap, all of
//! them said in one refusal (the container's form). The plan is what `prepare` writes as `msb/plan.json` (with the
//! clone's pins, mapped onto the workspace's path) and what `run` carries out: with the network or a relay binding,
//! its vsock routes, the host helpers' argv and the guest relays' arguments too.

use std::collections::{BTreeMap, BTreeSet};

use pot_backend::launch::Launch;
use pot_backend::policy::Policy;
use serde::{Deserialize, Serialize};

use crate::config::Limits;
use crate::confine::{Store, store_top};
use crate::guest::Pin;
use crate::vsock::Route;

/// The store paths and programs the plan names (the config's).
#[derive(Debug, Clone)]
pub struct Paths {
    pub sh: String,
    pub shell: String,
    pub env: String,
    pub cacert: String,
    pub terminfo: String,
    pub tzdir: String,
    pub git: String,
    pub tar: String,
    pub mount: String,
}

/// The network's and the relays' programs (the config's, `None` when it names none), their closures' lines, and what
/// probe.rs found missing of them ([`crate::probe::net_tools`]).
#[derive(Debug, Clone, Default)]
pub struct NetTools {
    /// The host's python (the proxy, the broker).
    pub python: Option<String>,
    /// The guest's python for the shims, when it is not the host's (macOS: `guestPython`).
    pub guest_python: Option<String>,
    pub proxy: Option<String>,
    pub broker: Option<String>,
    pub shim: Option<String>,
    pub socat: Option<String>,
    pub setpriv: Option<String>,
    pub net_closure: Vec<String>,
    pub shim_closure: Vec<String>,
    /// [`crate::probe::net_gaps`]: empty, the network is carried out (and probe lists private-proxy).
    pub net_gaps: Vec<String>,
    /// [`crate::probe::broker_gaps`]: empty, status.relay and git.fetch are.
    pub broker_gaps: Vec<String>,
    /// [`crate::probe::relay_gaps`]: what every route needs (nix's relay).
    pub relay_gaps: Vec<String>,
}

/// What a macOS config adds (the macOS slice): the guest is aarch64-linux, its store one share of the root's guest
/// closures, so a darwin store path the policy names is carried out only through its Linux build.
#[derive(Debug, Clone, Copy)]
pub struct Guest<'a> {
    /// `guestPackages`: each standard package's darwin store path, mapped to its Linux build (lead decision 2).
    pub packages: &'a BTreeMap<String, String>,
    /// `guestStore`: the host folder shared as the guest's `/nix/store`.
    pub store: &'a str,
    /// The names in it (`HASH-NAME`): a fixed file's source must be one of them (review M5).
    pub names: &'a BTreeSet<String>,
}

pub struct Inputs<'a> {
    /// macOS's guest (None: Linux, where the host's and the guest's store paths are the same).
    pub guest: Option<Guest<'a>>,
    pub policy: &'a Policy,
    pub launch: &'a Launch,
    pub paths: &'a Paths,
    /// `baseClosure`'s and `guestClosure`'s lines.
    pub base_closure: &'a [String],
    pub guest_closure: &'a [String],
    /// The run folder's real path.
    pub rundir: &'a str,
    pub limits: Limits,
    pub net: &'a NetTools,
}

/// One scion of the clone: its git directory's name under `.git/modules`, its path, the commit the clone records.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Scion {
    pub name: String,
    pub path: String,
    pub commit: String,
    /// Its key ([`scion_key`]): its bundle is `msb/look/KEY.bundle`, its staging `staging/KEY.git` (core's
    /// `pins.scion_key`).
    pub key: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Plan {
    pub context: String,
    pub run: String,
    /// The workspace's path (where the clone is in the guest) and the host clone (pot's, `RUNDIR/clone`).
    pub workspace: String,
    pub clone: String,
    pub base: String,
    pub scions: Vec<Scion>,
    pub uid: u32,
    pub gid: u32,
    pub user: String,
    pub group: String,
    pub home: String,
    pub shell: String,
    pub cwd: String,
    pub argv: Vec<String>,
    /// The run's variables, in the records' order: pot's values (set), then those passed from the host by name, each
    /// with pot's value as its default when the host has none.
    pub set: Vec<(String, String)>,
    pub pass: Vec<String>,
    pub defaults: BTreeMap<String, String>,
    /// What `~/.pot-hidden` lists.
    pub hidden: String,
    pub pot_bin: Option<String>,
    /// The guest's `/nix/store`: each store path shared, read-only.
    pub store: Vec<String>,
    /// macOS: the host folder shared as the guest's whole `/nix/store` (`guestStore`, the root's guest closures), in
    /// place of [`Plan::store`]'s paths. None on Linux, whose plan.json never has it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub guest_store: Option<String>,
    /// The scripts' PATH: the store folders of env (coreutils), mount, git and tar.
    pub tools_path: String,
    /// The fixed files in the home (each bound read-only); the clone's pins, added by `prepare` (pins.py clone).
    pub pins: Vec<Pin>,
    pub limits: PlanLimits,
    /// With a nix binding: the guest's `/nix/store` is the host's whole store, read-only (`Store::Whole`), so the
    /// host daemon's new outputs appear in it. Each of the fields below defaults, so a plan.json written before them
    /// loads for recovery as an offline run's.
    #[serde(default)]
    pub whole_store: bool,
    /// The vsock routes (`RUNDIR/msb/vsock/SOCK` at PORT), in the table's order ([`crate::vsock::PORTS`]).
    #[serde(default)]
    pub routes: Vec<Route>,
    /// The host helpers `run` starts before the VM boots, in `RUNDIR/msb/vsock`.
    #[serde(default)]
    pub helpers: Helpers,
    /// [`crate::guest::RELAYS`]' arguments (`PATH UID GID SOCAT PYTHON SHIM ROUTE…`): empty with no route.
    #[serde(default)]
    pub relay_args: Vec<String>,
    /// With a git.fetch binding the seed keeps the clone's `remote.*.url` and `submodule.*.url` (lead decision 1):
    /// [`Plan::seed_url_keys`].
    #[serde(default)]
    pub keep_urls: bool,
}

/// The host helpers' argv, each run in `RUNDIR/msb/vsock` (its sockets relative there): pot's proxy (`proxy.sock`),
/// its broker (`relay.sock`, `git.sock`), the nix relay (`nix.sock`, running `nix-relay`, `nix_script`, which `run`
/// writes there first) and, with status.relay, workmux and a pane, what clears the pane when the command ends.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct Helpers {
    pub proxy: Option<Vec<String>>,
    pub broker: Option<Vec<String>>,
    pub nix_relay: Option<Vec<String>>,
    pub nix_script: Option<String>,
    pub clear: Option<Vec<String>>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct PlanLimits {
    pub cpus: u32,
    pub memory: u64,
    pub disk: u64,
    pub bundle_max: u64,
    pub max_duration: u64,
}

/// A scion's key, one per path and never the top-level repository's (`top`): `scion-` and its path with `%` as `%25`
/// and `/` as `%2F` (`a/b` is `scion-a%2Fb`, `a-b` `scion-a-b`, `top` `scion-top`), core's `pins.scion_key`.
pub fn scion_key(path: &str) -> String {
    format!("scion-{}", path.replace('%', "%25").replace('/', "%2F"))
}

/// bwrap's `in_home`: a leading `~` is the home.
fn in_home(home: &str, v: &str) -> String {
    match v.strip_prefix('~') {
        Some(rest) if rest.is_empty() || rest.starts_with('/') => format!("{home}{rest}"),
        _ => v.to_string(),
    }
}

/// A sibling's or a pre-commit hook's variables, set last (bwrap's `run`).
const HOOK_ENV: &[&str] = &["GIT_INDEX_FILE", "GIT_PREFIX"];

/// The proxy's URL in the guest: socat relays 127.0.0.1:3128 to the host's proxy over vsock.
pub const PROXY_URL: &str = "http://127.0.0.1:3128";

/// The variables bwrap's `run_env` sets to the proxy's URL in a run with the network.
const PROXY_VARS: &[&str] = &[
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
    "ALL_PROXY",
    "all_proxy",
];

fn is_proxy_var(n: &str) -> bool {
    PROXY_VARS.contains(&n) || n == "NO_PROXY" || n == "no_proxy"
}

/// The git config keys the seed removes with a git.fetch binding (lead decision 1): `remote.*.pushurl` and the
/// mirrors (`url.*.insteadOf`, `pushInsteadOf`), never `remote.*.url` or `submodule.*.url` (pot's clone holds them
/// with no credential, query or fragment: the origin's since 0.12.0, `submodule.*.url` since msb network review 1;
/// the seed drops one that still has, main.rs's `url_carries_credential`). Without git.fetch, `lifecycle::URL_KEYS`:
/// every URL.
pub const FETCH_URL_KEYS: &str = r"^(remote\..*\.pushurl|url\..*\.(insteadof|pushinsteadof))$";

/// What the gaps' list says of each binding's capability, given what probe.rs found of the programs (NET) and
/// launch.json's host tools.
fn binding_gaps(cap: &str, p: &Policy, l: &Launch, net: &NetTools, mac: bool) -> Vec<String> {
    let programs = |what: &str, g: &[String]| {
        format!("a {cap} binding (the config's {what} programs: {})", g.join(", "))
    };
    let mut out = vec![];
    match cap {
        "credential" => out.push("a credential binding (credentials come later)".into()),
        "mcp" => out.push("an mcp binding (credentials come later)".into()),
        "status.relay" | "git.fetch" => {
            if !net.broker_gaps.is_empty() {
                out.push(programs("broker", &net.broker_gaps));
            }
            if cap == "git.fetch" && l.host_tools.ssh.is_none() {
                out.push("git.fetch's broker needs ssh on the host's PATH".into());
            }
        }
        "nix" if mac => out.push("a nix binding (the msb backend on macOS has no nix relay)".into()),
        "nix" => {
            if !net.relay_gaps.is_empty() {
                out.push(programs("relay", &net.relay_gaps));
            }
            if l.host_tools.nix.is_none() {
                out.push("the nix capability's relay needs nix on the host's PATH".into());
            }
            // core drops closure-store for a nix run: only a hand-made policy has both
            if p.proves("closure-store") {
                out.push("closure-store with the nix binding (it shares the whole store)".into());
            }
        }
        other => out.push(format!("a {other} binding")),
    }
    out
}

/// Where an item came from, for a message: its sources (Info; read here only to name them), `the root's standard`,
/// `kit K`, `--package`, `the context`.
fn sources_of(it: &pot_backend::policy::Item) -> String {
    let named: Vec<String> = it
        .sources
        .iter()
        .map(|s| {
            let get = |k: &str| s.get(k).and_then(|v| v.as_str());
            if let Some(r) = get("root") {
                format!("the root's {r}")
            } else if let Some(k) = get("kit") {
                format!("kit {k}")
            } else if let Some(f) = get("flag") {
                f.to_string()
            } else if s.get("context").is_some() {
                "the context".into()
            } else {
                "an unnamed source".into()
            }
        })
        .collect();
    if named.is_empty() {
        "no source".into()
    } else {
        named.join(", ")
    }
}

/// The path is absolute and plain: no `.` or `..` part, no empty part, no trailing slash.
fn plain_path(p: &str) -> bool {
    p.starts_with('/') && (p == "/" || p[1..].split('/').all(|c| !c.is_empty() && c != "." && c != ".."))
}

/// PATH is P or under it.
pub fn under(path: &str, p: &str) -> bool {
    path == p || path.strip_prefix(p).is_some_and(|r| r.starts_with('/'))
}

/// The plan, or every gap.
#[allow(clippy::too_many_lines, clippy::many_single_char_names)] // one gap per policy rule, in the design's order; p, l, i: bwrap's names
pub fn plan(i: &Inputs) -> Result<Plan, Vec<String>> {
    let (p, l) = (i.policy, i.launch);
    let mut gaps: Vec<String> = vec![];
    if p.mode != "clone" {
        gaps.push("in-place runs (it runs dispatch clones only: pot dispatch, or --clone)".into());
    }
    if p.mode == "clone" && !p.proves("same-path-clone") {
        gaps.push("clone mode at the clone's own path (the policy does not prove same-path-clone)".into());
    }
    if p.mode == "clone" && p.access != "write" {
        gaps.push(format!("a clone with access {} (a clone is written)", p.access));
    }
    // private-proxy only where the config's proxy programs are there (probe lists it then)
    let known = crate::probe::known(i.guest.is_some());
    for g in p
        .backend
        .proved
        .iter()
        .filter(|g| !known.contains(&g.as_str()) || (*g == "private-proxy" && !i.net.net_gaps.is_empty()))
    {
        gaps.push(format!("the {g} guarantee"));
    }
    let net: Vec<&str> = p
        .effective("network")
        .filter(|n| n.class == "reach")
        .map(|n| n.value.as_str())
        .collect();
    if !net.is_empty() && !i.net.net_gaps.is_empty() {
        gaps.push(format!(
            "the network ({}: the config's proxy programs: {})",
            net.join(", "),
            i.net.net_gaps.join(", ")
        ));
    }
    let caps: BTreeSet<&str> = p.bindings.iter().map(|b| b.capability.as_str()).collect();
    let mac = i.guest.is_some();
    for c in &caps {
        gaps.extend(binding_gaps(c, p, l, i.net, mac));
    }
    let state: Vec<&str> = p
        .effective("state")
        .filter_map(|s| s.at.as_deref())
        .chain(p.mounts.state.iter().map(|s| s.at.as_str()))
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    if !state.is_empty() {
        gaps.push(format!("state mounts ({})", state.join(", ")));
    }
    for kind in ["read", "write", "socket"] {
        for it in p.effective(kind) {
            gaps.push(format!(
                "{kind} access to {}",
                it.path.as_deref().unwrap_or(&it.value)
            ));
        }
    }
    if p.effective("view").next().is_some() {
        gaps.push("inspect's view".into());
    }
    if p.effective("dir").next().is_some() {
        gaps.push("dir items".into());
    }
    let home = l.home.trim_end_matches('/').to_string();
    let mut pins = vec![];
    for f in p.effective("file") {
        let fixed_home = f.mode.as_deref() == Some("fixed") && f.value.starts_with("~/");
        if let (true, Some(g)) = (fixed_home, i.guest) {
            // macOS: the guest sees the guest store only, so a source elsewhere (a darwin build) is not there
            let source = f.source.as_deref().unwrap_or_default();
            let named = store_top(source).and_then(|t| t.strip_prefix("/nix/store/"));
            if !named.is_some_and(|n| g.names.contains(n)) {
                gaps.push(format!(
                    "the fixed file {} (its source {source} is not in the guest's store: on macOS the guest shares \
                     the root's guest store only)",
                    f.value
                ));
                continue;
            }
        }
        if fixed_home {
            let source = f.source.clone().unwrap_or_default();
            pins.push(Pin::File {
                target: in_home(&home, &f.value),
                source,
            });
        } else if f.value.starts_with("~/") {
            gaps.push(format!(
                "the {} file {} (only a fixed file in the home)",
                f.mode.as_deref().unwrap_or("unfixed"),
                f.value
            ));
        } else {
            gaps.push(format!("a file at {} (root-files)", f.value));
        }
    }
    for e in p.effective("env").filter(|e| e.secret == Some(true)) {
        gaps.push(format!(
            "the secret variable {} (credentials come later)",
            e.value
        ));
    }
    if l.argv.first().is_some_and(|a| a.contains('=')) {
        gaps.push(format!("a command whose name holds = ({})", l.argv[0]));
    }
    if l.argv.is_empty() {
        gaps.push("no command".into());
    }
    if l.uid == 0 {
        gaps.push("a run as root (the run's user is the caller, never root)".into());
    }
    if !plain_path(&home) {
        gaps.push(format!("a home that is not a plain absolute path ({home})"));
    }
    let clones: Vec<_> = p.workspace.iter().filter(|w| w.clone.is_some()).collect();
    let want_clone = format!("{}/clone", i.rundir.trim_end_matches('/'));
    let (workspace, clone) = match clones.as_slice() {
        [w] => {
            let c = w.clone.clone().unwrap_or_default();
            if c != want_clone {
                gaps.push(format!(
                    "a clone that is not the run folder's ({c}, not {want_clone})"
                ));
            }
            if !plain_path(&w.path) || w.path == "/" {
                gaps.push(format!("a workspace path that is not plain ({})", w.path));
            }
            (w.path.clone(), c)
        }
        [] => {
            if p.mode == "clone" {
                gaps.push("a clone run with no clone".into());
            }
            (String::new(), String::new())
        }
        _ => {
            gaps.push("more than one workspace's clone in one run".into());
            (String::new(), String::new())
        }
    };
    if p.workspace.len() > clones.len() && p.mode == "clone" {
        gaps.push("a workspace without its clone".into());
    }
    let cwd = l.cwd.trim_end_matches('/').to_string();
    if !workspace.is_empty() && !under(&cwd, &workspace) && cwd != home {
        gaps.push(format!(
            "a working directory outside the workspace and the home ({cwd})"
        ));
    }
    let clone_facts = l.clone.clone().unwrap_or_default();
    let base = clone_facts.base.clone().unwrap_or_default();
    if p.mode == "clone" && !(base.len() == 40 && base.bytes().all(|b| b.is_ascii_hexdigit())) {
        gaps.push("launch.json names no clone base (clone.base)".into());
    }
    let mut scions = vec![];
    for s in &clone_facts.scions {
        let ok = !s.name.is_empty()
            && !s.name.split('/').any(|c| c.is_empty() || c == "." || c == "..")
            && s.commit.len() == 40
            && s.commit.bytes().all(|b| b.is_ascii_hexdigit());
        if !ok {
            gaps.push(format!("a scion launch.json names oddly ({})", s.path));
            continue;
        }
        scions.push(Scion {
            name: s.name.clone(),
            path: s.path.clone(),
            commit: s.commit.clone(),
            key: scion_key(&s.path),
        });
    }
    if let Some(g) = i.guest {
        for pk in p.effective("package") {
            if !g.packages.contains_key(&pk.value) {
                gaps.push(format!(
                    "a package built for macOS ({}, from {}): the msb backend on macOS runs the root's standard set \
                     only, as its Linux builds",
                    pk.value,
                    sources_of(pk)
                ));
            }
        }
    }
    if !gaps.is_empty() {
        return Err(gaps);
    }
    let routes = crate::vsock::routes(p);
    let has = |c: &str| caps.contains(c);
    let shims = has("status.relay") || has("git.fetch");
    let (set, pass, defaults) = environment(i);
    let hidden: String = p
        .effective("hidden")
        .flat_map(|h| [h.value.as_str(), "\n"])
        .collect();
    // the guest's store: the run's closure, the base's and the guest tools', and every store path the plan names
    let mut store: BTreeSet<String> = BTreeSet::new();
    let named = l
        .closure
        .iter()
        .chain(i.base_closure)
        .chain(i.guest_closure)
        .map(String::as_str)
        .chain(p.effective("package").map(|x| x.value.as_str()))
        .chain(p.effective("file").filter_map(|x| x.source.as_deref()))
        .chain(l.pot_bin.as_deref())
        // the guest's relays (socat) with any route; the shims (python, shim.py) with status.relay or git.fetch
        .chain(
            i.net
                .net_closure
                .iter()
                .filter(|_| !routes.is_empty())
                .map(String::as_str),
        )
        .chain(i.net.shim_closure.iter().filter(|_| shims).map(String::as_str))
        .chain(
            [
                &i.paths.sh,
                &i.paths.shell,
                &i.paths.env,
                &i.paths.cacert,
                &i.paths.terminfo,
                &i.paths.tzdir,
            ]
            .map(String::as_str),
        );
    for s in named {
        if let Some(t) = store_top(s) {
            store.insert(t.to_string());
        }
    }
    // macOS: the guest's store is the guest store, whole (the root's guest closures); no paths of the run's own
    if i.guest.is_some() {
        store.clear();
    }
    let dir = |f: &str| f.rsplit_once('/').map_or(String::new(), |(d, _)| d.to_string());
    let mut tools: Vec<String> = vec![];
    for t in [&i.paths.env, &i.paths.mount, &i.paths.git, &i.paths.tar] {
        let d = dir(t);
        if !tools.contains(&d) {
            tools.push(d);
        }
    }
    let tools_path = tools.join(":");
    let relay_args = if routes.is_empty() {
        vec![]
    } else {
        let mut v = vec![
            tools_path.clone(),
            l.uid.to_string(),
            l.gid.to_string(),
            i.net.socat.clone().unwrap_or_default(),
            i.net
                .guest_python
                .clone()
                .or_else(|| i.net.python.clone())
                .unwrap_or_default(),
            i.net.shim.clone().unwrap_or_default(),
        ];
        v.extend(crate::vsock::guest_ends(&routes));
        v
    };
    let helpers = helpers(i, !net.is_empty(), &net);
    Ok(Plan {
        context: p.context.clone(),
        run: p.run.clone(),
        workspace,
        clone,
        base,
        scions,
        uid: l.uid,
        gid: l.gid,
        user: l.user.clone(),
        group: l.group.clone(),
        home,
        shell: i.paths.shell.clone(),
        cwd,
        argv: l.argv.clone(),
        set,
        pass,
        defaults,
        hidden,
        // macOS: no guest launcher (pot's Linux build needs a Linux builder): prepare says so in a start note
        pot_bin: l
            .pot_bin
            .as_ref()
            .filter(|_| i.guest.is_none())
            .map(|b| b.trim_end_matches('/').to_string()),
        store: store.into_iter().collect(),
        guest_store: i.guest.map(|g| g.store.to_string()),
        tools_path,
        pins,
        limits: PlanLimits {
            cpus: i.limits.cpus,
            memory: i.limits.memory,
            disk: i.limits.disk,
            bundle_max: i.limits.bundle_max,
            max_duration: i.limits.max_duration,
        },
        whole_store: has("nix"),
        routes,
        helpers,
        relay_args,
        keep_urls: has("git.fetch"),
    })
}

/// The host helpers' argv (design §5), by the shared builders (`pot_backend::helpers`, the container's): the broker
/// with the opt-in limits (lead decision 2: `--max-status 4`, `--max-fetches 8`); the nix relay under setpriv's
/// `--pdeathsig` with at most 8 connections at once.
#[allow(clippy::many_single_char_names)] // p, l, t, w: the container's names
fn helpers(i: &Inputs, net: bool, allow: &[&str]) -> Helpers {
    use pot_backend::helpers as h;
    let (p, l, t) = (i.policy, i.launch, i.net);
    let has = |c: &str| p.bindings.iter().any(|b| b.capability == c);
    let denials = format!("{}/denials", i.rundir.trim_end_matches('/'));
    let python = t.python.clone().unwrap_or_default();
    let allow: Vec<String> = allow.iter().map(|a| (*a).to_string()).collect();
    let proxy = net.then(|| {
        h::proxy_argv(
            &python,
            t.proxy.as_deref().unwrap_or_default(),
            &p.context,
            l,
            &denials,
            &allow,
        )
    });
    let broker = (has("status.relay") || has("git.fetch")).then(|| {
        let mut b = h::broker_argv(
            &python,
            t.broker.as_deref().unwrap_or_default(),
            p,
            l,
            &denials,
            h::BrokerLimits {
                max_fetches: Some(8),
                max_status: Some(4),
            },
        );
        // macOS: each worker's group in the broker's session, which the helpers' supervisor ends whole
        if i.guest.is_some() {
            b.push("--worker-groups".into());
        }
        b
    });
    let nix = has("nix");
    Helpers {
        proxy,
        broker,
        nix_relay: nix.then(|| {
            let mut v: Vec<String> = [
                t.setpriv.as_deref().unwrap_or_default(),
                "--pdeathsig",
                "TERM",
                "--",
            ]
            .map(String::from)
            .to_vec();
            v.extend(h::nix_relay_argv(t.socat.as_deref().unwrap_or_default(), Some(8)));
            v
        }),
        nix_script: l
            .host_tools
            .nix
            .as_ref()
            .filter(|_| nix)
            .map(|n| h::nix_script(n)),
        clear: match (&l.host_tools.workmux, &l.pane) {
            (Some(w), Some(pane)) if has("status.relay") => Some(
                [w.as_str(), "set-window-status", "clear", pane.as_str()]
                    .map(String::from)
                    .to_vec(),
            ),
            _ => None,
        },
    }
}

/// The run's environment (the container's `environment`, bwrap's `run_env`, in its order): pot's values (with the
/// shims' folder first on `PATH` and host nix's folder after pot's, with their bindings), `env.set`, git.fetch's and
/// nix's variables, then the names passed from the host (TERM and COLORTERM, and the env items), each with pot's
/// value as its default; the proxy's variables, which beat `env.set` and an item of the same name; a sibling's or a
/// hook's variables last.
#[allow(clippy::type_complexity, clippy::too_many_lines)] // the set values, the names passed, their defaults
fn environment(i: &Inputs) -> (Vec<(String, String)>, Vec<String>, BTreeMap<String, String>) {
    let (p, l) = (i.policy, i.launch);
    let home = l.home.trim_end_matches('/');
    let mut path: Vec<String> = vec![];
    let mut tools = None;
    for pk in p.effective("package") {
        // macOS: the Linux build of the darwin path (the plan refused any other)
        let value = i
            .guest
            .and_then(|g| g.packages.get(&pk.value))
            .unwrap_or(&pk.value);
        let b = format!("{value}/bin");
        if pk.tools == Some(true) {
            tools = Some(b.clone());
        }
        if !path.contains(&b) {
            path.push(b);
        }
    }
    if let Some(pb) = l.pot_bin.as_ref().filter(|_| i.guest.is_none()) {
        path.push(pb.trim_end_matches('/').to_string());
    }
    let has = |c: &str| p.bindings.iter().any(|b| b.capability == c);
    let nix = has("nix");
    if let Some(n) = l.host_tools.nix.as_deref().filter(|_| nix) {
        path.push(n.rsplit_once('/').map_or("", |(d, _)| d).to_string());
    }
    if has("status.relay") || has("git.fetch") {
        path.insert(0, format!("{}/bin", p.mounts.run));
    }
    let ca = "/etc/ssl/certs/ca-certificates.crt";
    let mut env: BTreeMap<String, String> = [
        ("HOME", home.to_string()),
        ("USER", l.user.clone()),
        ("LOGNAME", l.user.clone()),
        ("SHELL", i.paths.shell.clone()),
        ("PATH", path.join(":")),
        ("LANG", "C.UTF-8".into()),
        ("TERMINFO_DIRS", i.paths.terminfo.clone()),
        ("SSL_CERT_FILE", ca.into()),
        ("NIX_SSL_CERT_FILE", ca.into()),
        ("TZDIR", i.paths.tzdir.clone()),
        ("POT", p.context.clone()),
        ("POT_POLICY", format!("{}/policy.json", p.mounts.run)),
        ("POT_RUN", p.run.clone()),
        ("PS1", format!("(pot:{}) \\w \\$ ", p.context)),
    ]
    .into_iter()
    .map(|(k, v)| (k.to_string(), v))
    .collect();
    if let Some(t) = tools {
        env.insert("POT_TOOLS".into(), t);
    }
    if p.mode == "clone" {
        env.insert("POT_CLONE".into(), "1".into());
    }
    for e in p.effective("env.set") {
        if let Some((n, v)) = e.value.split_once('=') {
            env.insert(n.to_string(), in_home(home, v));
        }
    }
    // bwrap's run_env, after env.set and before the items: git.fetch's ssh shim, nix's daemon socket
    if has("git.fetch") {
        env.insert("GIT_SSH_COMMAND".into(), format!("{}/bin/pot-ssh", p.mounts.run));
        env.insert("GIT_SSH_VARIANT".into(), "ssh".into());
    }
    if nix {
        env.insert("NIX_REMOTE".into(), format!("unix://{}/nix.sock", p.mounts.run));
        env.insert(
            "NIX_CONFIG".into(),
            "experimental-features = nix-command flakes".into(),
        );
    }
    let items: Vec<String> = p.effective("env").map(|e| e.value.clone()).collect();
    let mut pass: Vec<String> = ["TERM", "COLORTERM"]
        .iter()
        .filter(|t| !env.contains_key(**t) || items.iter().any(|i| i == *t))
        .map(|t| (*t).to_string())
        .collect();
    for n in items {
        if !pass.contains(&n) {
            pass.push(n);
        }
    }
    // the network last, as bwrap's run_env: the proxy's variables beat env.set and the items (an item of the same
    // name is not passed)
    if p.effective("network").any(|n| n.class == "reach") {
        for v in PROXY_VARS {
            env.insert((*v).to_string(), PROXY_URL.into());
        }
        for v in ["NO_PROXY", "no_proxy"] {
            env.insert(v.to_string(), "localhost,127.0.0.1,::1".into());
        }
        pass.retain(|n| !is_proxy_var(n));
    }
    for (n, v) in l
        .hook_env
        .iter()
        .flatten()
        .filter(|(n, _)| HOOK_ENV.contains(&n.as_str()))
    {
        pass.retain(|x| x != n);
        env.insert(n.clone(), v.clone());
    }
    let defaults: BTreeMap<String, String> = pass
        .iter()
        .filter_map(|n| env.remove(n).map(|v| (n.clone(), v)))
        .collect();
    (env.into_iter().collect(), pass, defaults)
}

impl Plan {
    /// What the guest's `/nix/store` shares ([`Plan::whole_store`]).
    pub fn store_shape(&self) -> Store {
        if self.whole_store {
            Store::Whole
        } else {
            Store::Paths(self.store.clone())
        }
    }

    /// The git config keys the seed removes from its copies of the clone's configs ([`FETCH_URL_KEYS`] with a
    /// git.fetch binding, else every URL).
    pub fn seed_url_keys(&self) -> &'static str {
        if self.keep_urls {
            FETCH_URL_KEYS
        } else {
            crate::lifecycle::URL_KEYS
        }
    }

    /// The records' names, in order: [`ENTRY`](crate::guest::ENTRY)'s NAMES.
    pub fn names(&self) -> Vec<String> {
        self.set
            .iter()
            .map(|(n, _)| n.clone())
            .chain(self.pass.iter().cloned())
            .collect()
    }

    /// The records: pot's values, then each passed name's host value (GET), else its default, else unset.
    pub fn records(
        &self,
        get: impl Fn(&str) -> Option<std::ffi::OsString>,
    ) -> Vec<(String, Option<std::ffi::OsString>)> {
        let mut out: Vec<(String, Option<std::ffi::OsString>)> = self
            .set
            .iter()
            .map(|(n, v)| (n.clone(), Some(v.into())))
            .collect();
        for n in &self.pass {
            let v = get(n).or_else(|| self.defaults.get(n).map(Into::into));
            out.push((n.clone(), v));
        }
        out
    }

    /// The command's last hop, after the entry's records: `ENV CWD ARGV`, which the entry runs as `ENV -i -C CWD --
    /// RECORDS… ARGV` (the command's environment is the records, exactly).
    pub fn last_hop(&self, env: &str) -> Vec<String> {
        let mut v = vec![env.to_string(), self.cwd.clone()];
        v.extend(self.argv.iter().cloned());
        v
    }

    /// The host clone's path P, as the guest sees it (under the workspace's path), when P is the clone or under it.
    pub fn in_guest(&self, p: &str) -> Option<String> {
        if !under(p, &self.clone) {
            return None;
        }
        Some(format!("{}{}", self.workspace, &p[self.clone.len()..]))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use pot_backend::policy;

    fn read(rel: &str) -> String {
        std::fs::read_to_string(
            std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../..")
                .join(rel),
        )
        .unwrap_or_else(|e| panic!("{rel}: {e}"))
    }

    fn paths() -> Paths {
        let s = |x: &str| format!("/nix/store/{x}");
        Paths {
            sh: s("b-bash/bin/sh"),
            shell: s("b-bash/bin/bash"),
            env: s("c-coreutils/bin/env"),
            cacert: s("d-ca/etc/ssl/certs/ca-bundle.crt"),
            terminfo: s("e-terminfo/share/terminfo"),
            tzdir: s("f-tzdata/share/zoneinfo"),
            git: s("g-git/bin/git"),
            tar: s("h-tar/bin/tar"),
            mount: s("i-util-linux/bin/mount"),
        }
    }

    /// policy-1's dispatch-clone fixture, for this backend: msb's proved guarantees, the network and the secret-less
    /// env item as they are, the clone in the run folder `/r`.
    fn fixture() -> serde_json::Value {
        let mut v: serde_json::Value =
            serde_json::from_str(&read("contracts/fixtures/policy-1/dispatch-clone.json")).unwrap();
        v["backend"]["name"] = "msb".into();
        v["backend"]["proved"] = serde_json::json!(crate::probe::GUARANTEES);
        v["workspace"][0]["clone"] = "/r/clone".into();
        v
    }

    fn launch() -> Launch {
        serde_json::from_value(serde_json::json!({
            "argv": ["/nix/store/b-bash/bin/bash", "-c", "true"], "cwd": "/tmp/pot-test/nc/sub", "home": "/home/u",
            "user": "u", "group": "users", "uid": 1000, "gid": 100, "closure": ["/nix/store/k-kits"],
            "potBin": "/nix/store/p-pot/bin",
            "clone": { "base": "a".repeat(40), "objects": "/x/objects",
                       "scions": [{ "name": "nkp", "path": "scions/nkp", "commit": "b".repeat(40), "objects": "/y" }] }
        }))
        .unwrap()
    }

    /// A config that names none of the network's programs.
    fn try_plan(v: &serde_json::Value, l: &Launch) -> Result<Plan, Vec<String>> {
        try_plan_with(
            v,
            l,
            &crate::probe::net_tools_on(&crate::config::Config::default(), false, false),
        )
    }

    fn try_plan_with(v: &serde_json::Value, l: &Launch, net: &NetTools) -> Result<Plan, Vec<String>> {
        let p = policy::parse(&v.to_string()).unwrap();
        plan(&Inputs {
            guest: None,
            policy: &p,
            launch: l,
            paths: &paths(),
            base_closure: &["/nix/store/c-coreutils".into()],
            guest_closure: &["/nix/store/g-git".into()],
            rundir: "/r",
            limits: crate::config::Config::default().limits().unwrap(),
            net,
        })
    }

    /// The network's and the relays' programs, all there (probe found no gap).
    fn tools() -> NetTools {
        let s = |x: &str| Some(format!("/nix/store/{x}"));
        NetTools {
            python: s("y-python/bin/python3"),
            proxy: s("q-pot/proxy.py"),
            broker: s("q-pot/broker.py"),
            shim: s("q-pot/shim.py"),
            socat: s("n-socat/bin/socat1"),
            setpriv: s("u-util-linux-bin/bin/setpriv"),
            net_closure: vec!["/nix/store/n-socat".into(), "/nix/store/w-netwrap".into()],
            shim_closure: vec!["/nix/store/y-python".into(), "/nix/store/q-pot".into()],
            ..NetTools::default()
        }
    }

    /// FIXTURE's bindings of CAPS (with their effective capability items) added to the msb clone policy V.
    fn with_bindings(mut v: serde_json::Value, caps: &[&str]) -> serde_json::Value {
        for (fixture, cap) in [
            ("nix", "nix"),
            ("git-fetch", "git.fetch"),
            ("work-bindings", "status.relay"),
            ("work-bindings", "credential"),
        ] {
            if !caps.contains(&cap) {
                continue;
            }
            let f: serde_json::Value =
                serde_json::from_str(&read(&format!("contracts/fixtures/policy-1/{fixture}.json"))).unwrap();
            for b in f["bindings"]
                .as_array()
                .unwrap()
                .iter()
                .filter(|b| b["capability"] == cap)
            {
                v["bindings"].as_array_mut().unwrap().push(b.clone());
            }
            for it in f["items"]
                .as_array()
                .unwrap()
                .iter()
                .filter(|i| i["kind"] == "capability" && i["value"] == cap && i["effective"] == true)
            {
                v["items"].as_array_mut().unwrap().push(it.clone());
            }
        }
        if caps.contains(&"nix") {
            // core drops closure-store for a nix run
            v["backend"]["proved"] = serde_json::json!(
                crate::probe::GUARANTEES
                    .iter()
                    .filter(|g| **g != "closure-store")
                    .collect::<Vec<_>>()
            );
        }
        v
    }

    /// The fixture's package items' store paths and sources.
    fn packages(v: &serde_json::Value) -> Vec<(String, serde_json::Value)> {
        v["items"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|i| i["kind"] == "package")
            .map(|i| (i["value"].as_str().unwrap().to_string(), i["sources"].clone()))
            .collect()
    }

    fn mac_plan(
        v: &serde_json::Value,
        l: &Launch,
        net: &NetTools,
        twins: &BTreeMap<String, String>,
        names: &BTreeSet<String>,
    ) -> Result<Plan, Vec<String>> {
        let p = policy::parse(&v.to_string()).unwrap();
        plan(&Inputs {
            guest: Some(Guest {
                packages: twins,
                store: "/g/store",
                names,
            }),
            policy: &p,
            launch: l,
            paths: &paths(),
            base_closure: &["/nix/store/c-coreutils".into()],
            guest_closure: &["/nix/store/g-git".into()],
            rundir: "/r",
            limits: crate::config::Config::default().limits().unwrap(),
            net,
        })
    }

    /// The macOS slice, lead decisions 2, 3 and 9 and review M5: each package only as its Linux build, named on PATH;
    /// any other a gap naming it and its source; no guest launcher; the guest store whole; a fixed file's source in
    /// it; closure-store and nix refused; the shims' python the guest's.
    #[test]
    #[allow(clippy::too_many_lines, clippy::many_single_char_names)] // every macOS gap, then the plan
    fn the_macos_gaps() {
        let mut v = offline(fixture());
        v["backend"]["proved"] = serde_json::json!(crate::probe::MACOS_GUARANTEES);
        let all = packages(&v);
        let twin = |d: &str| d.replace("/nix/store/", "/nix/store/linux-");
        let twins: BTreeMap<String, String> = all.iter().map(|(d, _)| (d.clone(), twin(d))).collect();
        let names: BTreeSet<String> = ["s-cfg".to_string()].into();
        let mut net = tools();
        net.guest_python = Some("/nix/store/z-linux-python/bin/python3".into());
        let p = mac_plan(&v, &launch(), &net, &twins, &names).unwrap();
        assert_eq!(p.pot_bin, None);
        assert!(p.store.is_empty());
        assert_eq!(p.guest_store.as_deref(), Some("/g/store"));
        let set: BTreeMap<_, _> = p.set.iter().cloned().collect();
        let path: Vec<&str> = set["PATH"].split(':').collect();
        let want: Vec<String> = all.iter().map(|(d, _)| format!("{}/bin", twin(d))).collect();
        assert_eq!(path, want.iter().map(String::as_str).collect::<Vec<_>>());
        assert!(!set["PATH"].contains("p-pot") && set["POT_TOOLS"].contains("/nix/store/linux-"));
        // a package with no Linux build: its path and its source
        let mut short = twins.clone();
        let (gone, _) = all.last().unwrap().clone();
        short.remove(&gone);
        let e = mac_plan(&v, &launch(), &net, &short, &names).unwrap_err();
        assert_eq!(e.len(), 1, "{e:?}");
        assert!(
            e[0].starts_with(&format!("a package built for macOS ({gone}, from ")),
            "{e:?}"
        );
        assert!(
            e[0].ends_with(
                "): the msb backend on macOS runs the root's standard set only, as its Linux builds"
            ),
            "{e:?}"
        );
        let mut k = v.clone();
        k["items"]
            .as_array_mut()
            .unwrap()
            .push(serde_json::json!({ "kind": "package",
            "value": "/nix/store/k-kit-tool", "class": "see", "effective": true,
            "sources": [{ "kit": "repo:x", "file": "kit.json", "as": "see" }, { "flag": "--package" }] }));
        assert_eq!(
            mac_plan(&k, &launch(), &net, &twins, &names).unwrap_err(),
            [
                "a package built for macOS (/nix/store/k-kit-tool, from kit repo:x, --package): the msb backend on \
              macOS runs the root's standard set only, as its Linux builds"
            ]
        );
        // closure-store is not proved on macOS; nix is refused
        let mut cs = v.clone();
        cs["backend"]["proved"]
            .as_array_mut()
            .unwrap()
            .push("closure-store".into());
        assert_eq!(
            mac_plan(&cs, &launch(), &net, &twins, &names).unwrap_err(),
            ["the closure-store guarantee"]
        );
        let mut l = launch();
        l.host_tools.nix = Some("/nix/store/x-nix/bin/nix".into());
        let mut nix = with_bindings(v.clone(), &["nix"]);
        nix["backend"]["proved"] = serde_json::json!(crate::probe::MACOS_GUARANTEES);
        assert_eq!(
            mac_plan(&nix, &l, &net, &twins, &names).unwrap_err(),
            ["a nix binding (the msb backend on macOS has no nix relay)"]
        );
        // a fixed file in the home: its source in the guest store, else a gap
        let file = |src: &str| {
            serde_json::json!({ "kind": "file", "value": "~/.cfg", "class": "see", "effective": true,
                "sources": [{ "root": "default" }], "source": src, "mode": "fixed" })
        };
        let mut f = v.clone();
        f["items"]
            .as_array_mut()
            .unwrap()
            .push(file("/nix/store/s-cfg/c.json"));
        let fp = mac_plan(&f, &launch(), &net, &twins, &names).unwrap();
        assert!(
            fp.pins
                .iter()
                .any(|p| matches!(p, Pin::File { source, .. } if source == "/nix/store/s-cfg/c.json"))
        );
        let mut f = v.clone();
        f["items"]
            .as_array_mut()
            .unwrap()
            .push(file("/nix/store/d-darwin-cfg/c.json"));
        assert_eq!(
            mac_plan(&f, &launch(), &net, &twins, &names).unwrap_err(),
            [
                "the fixed file ~/.cfg (its source /nix/store/d-darwin-cfg/c.json is not in the guest's store: on macOS \
              the guest shares the root's guest store only)"
            ]
        );
        // the network: the shims' python in the guest is guestPython, the proxy's on the host the host's
        let mut nb = with_bindings(fixture(), &["status.relay"]);
        nb["backend"]["proved"] = serde_json::json!(crate::probe::MACOS_GUARANTEES);
        let n = mac_plan(&nb, &launch(), &net, &twins, &names);
        let n = n.unwrap_or_else(|e| panic!("{e:?}"));
        assert_eq!(n.relay_args[4], "/nix/store/z-linux-python/bin/python3");
        assert!(n.helpers.proxy.as_ref().unwrap()[0].ends_with("y-python/bin/python3"));
        assert_eq!(
            n.helpers.broker.as_ref().unwrap().last().unwrap(),
            "--worker-groups"
        );
        // a Linux plan.json has no guest_store
        let linux = try_plan(&offline(fixture()), &launch()).unwrap();
        assert!(!serde_json::to_string(&linux).unwrap().contains("guest_store"));
    }

    /// Design §2: the network passes with the proxy's programs there; else its gap names what is missing.
    #[test]
    fn the_network_needs_the_proxy_programs() {
        let e = try_plan(&fixture(), &launch()).unwrap_err();
        assert_eq!(
            e,
            [
                "the network (nothing.invalid:1, nothing.invalid:2: the config's proxy programs: no python, no proxy, \
              no socat, no setpriv, no netClosure)"
            ]
        );
        let p = try_plan_with(&fixture(), &launch(), &tools()).unwrap();
        assert_eq!(
            p.routes,
            [Route {
                port: 3128,
                sock: "proxy.sock".into()
            }]
        );
        assert!(!p.whole_store && !p.keep_urls);
        // socat's closure joins the guest's store; the shims' does not
        assert!(p.store.iter().any(|x| x == "/nix/store/w-netwrap"));
        assert!(!p.store.iter().any(|x| x == "/nix/store/q-pot"));
        assert_eq!(
            p.relay_args[3..],
            [
                "/nix/store/n-socat/bin/socat1",
                "/nix/store/y-python/bin/python3",
                "/nix/store/q-pot/shim.py",
                "tcp:3128"
            ]
        );
        assert_eq!(p.relay_args[0], p.tools_path);
        assert_eq!(p.relay_args[1..3], ["1000", "100"]);
        assert_eq!(
            p.helpers.proxy.as_ref().unwrap().join(" "),
            "/nix/store/y-python/bin/python3 -I -S /nix/store/q-pot/proxy.py proxy.sock --denials /r/denials \
             --context dispatch --fix the repo kit's requests.network nothing.invalid:1 nothing.invalid:2"
        );
        assert_eq!(p.helpers.broker, None);
        assert_eq!(p.helpers.nix_relay, None);
        // the proxy's variables last: they beat env.set and an item of the same name
        let set: BTreeMap<_, _> = p.set.iter().cloned().collect();
        for v in PROXY_VARS {
            assert_eq!(set[*v], "http://127.0.0.1:3128", "{v}");
        }
        assert_eq!(set["NO_PROXY"], "localhost,127.0.0.1,::1");
        assert_eq!(set["no_proxy"], "localhost,127.0.0.1,::1");
        assert!(!p.pass.iter().any(|n| is_proxy_var(n)));
        // an offline run has none of it
        let o = try_plan_with(&offline(fixture()), &launch(), &tools()).unwrap();
        assert!(o.routes.is_empty() && o.relay_args.is_empty() && o.helpers == Helpers::default());
        assert!(!o.store.iter().any(|x| x == "/nix/store/w-netwrap"));
        // private-proxy proved: known, but only with the proxy's programs
        let mut v = offline(fixture());
        v["backend"]["proved"]
            .as_array_mut()
            .unwrap()
            .push("private-proxy".into());
        try_plan_with(&v, &launch(), &tools()).unwrap();
        assert_eq!(
            try_plan(&v, &launch()).unwrap_err(),
            ["the private-proxy guarantee"]
        );
    }

    /// Design §2, lead decision 4: the relay bindings, each with its route, without the network too; nix shares the
    /// whole store; credential and mcp are still refused.
    #[test]
    #[allow(clippy::too_many_lines, clippy::many_single_char_names)] // one run with every relay binding, then each gap
    fn the_relay_bindings() {
        let mut l = launch();
        l.host_tools.ssh = Some("/nix/store/s-ssh/bin/ssh".into());
        l.host_tools.nix = Some("/nix/store/x-nix/bin/nix".into());
        l.host_tools.workmux = Some("/nix/store/m-workmux/bin/workmux".into());
        l.pane = Some("%7".into());
        let v = with_bindings(offline(fixture()), &["nix", "git.fetch", "status.relay"]);
        let p = try_plan_with(&v, &l, &tools()).unwrap();
        let ports: Vec<u32> = p.routes.iter().map(|r| r.port).collect();
        assert_eq!(ports, [3129, 3130, 3131]);
        assert!(p.whole_store && p.keep_urls);
        assert_eq!(p.store_shape(), Store::Whole);
        assert_eq!(p.seed_url_keys(), FETCH_URL_KEYS);
        assert_eq!(
            p.relay_args[6..],
            ["unix:relay:3129", "unix:git:3130", "unix:nix:3131"]
        );
        for s in ["/nix/store/q-pot", "/nix/store/y-python", "/nix/store/n-socat"] {
            assert!(p.store.iter().any(|x| x == s), "{s}");
        }
        assert_eq!(
            p.helpers.broker.as_ref().unwrap().join(" "),
            "/nix/store/y-python/bin/python3 -I -S /nix/store/q-pot/broker.py --context dispatch --denials /r/denials \
             --status relay.sock --workmux /nix/store/m-workmux/bin/workmux --pane %7 --max-status 4 \
             --git git.sock --ssh /nix/store/s-ssh/bin/ssh --binding --remote ssh://git@fake.example/* \
             --max-fetches 8"
        );
        assert_eq!(
            p.helpers.nix_relay.as_ref().unwrap().join(" "),
            "/nix/store/u-util-linux-bin/bin/setpriv --pdeathsig TERM -- /nix/store/n-socat/bin/socat1 -lf /dev/null \
             UNIX-LISTEN:nix.sock,fork,unlink-early,mode=600,max-children=8 EXEC:./nix-relay"
        );
        assert!(
            p.helpers
                .nix_script
                .as_ref()
                .unwrap()
                .starts_with("#!/bin/sh\nexec /nix/store/x-nix/bin/nix daemon --stdio --force-untrusted")
        );
        assert_eq!(
            p.helpers.clear.as_ref().unwrap().join(" "),
            "/nix/store/m-workmux/bin/workmux set-window-status clear %7"
        );
        assert_eq!(p.helpers.proxy, None);
        // bwrap's run_env: the shims first on PATH, host nix's folder after pot's; git.fetch's and nix's variables
        let set: BTreeMap<_, _> = p.set.iter().cloned().collect();
        assert!(set["PATH"].starts_with("/run/pot/bin:"), "{}", set["PATH"]);
        assert!(
            set["PATH"].ends_with(":/nix/store/p-pot/bin:/nix/store/x-nix/bin"),
            "{}",
            set["PATH"]
        );
        assert_eq!(set["GIT_SSH_COMMAND"], "/run/pot/bin/pot-ssh");
        assert_eq!(set["GIT_SSH_VARIANT"], "ssh");
        assert_eq!(set["NIX_REMOTE"], "unix:///run/pot/nix.sock");
        assert_eq!(set["NIX_CONFIG"], "experimental-features = nix-command flakes");
        assert!(!set.contains_key("HTTPS_PROXY"));
        // status.relay alone, offline (lead decision 4): its route and shims, not the whole store
        let r = try_plan_with(
            &with_bindings(offline(fixture()), &["status.relay"]),
            &l,
            &tools(),
        )
        .unwrap();
        assert_eq!(r.routes.iter().map(|r| r.port).collect::<Vec<_>>(), [3129]);
        assert!(!r.whole_store && !r.keep_urls);
        assert!(r.store.iter().any(|x| x == "/nix/store/q-pot"));
        assert_eq!(r.seed_url_keys(), crate::lifecycle::URL_KEYS);
        // the gaps: no host ssh or nix, no programs, closure-store proved with nix, a credential
        let mut bare = launch();
        bare.host_tools.workmux = None;
        let e = try_plan(&v, &bare).unwrap_err();
        assert_eq!(
            e,
            [
                "a git.fetch binding (the config's broker programs: no python, no broker, no shim, no shimClosure, \
                 no socat, no setpriv, no netClosure)",
                "git.fetch's broker needs ssh on the host's PATH",
                "a nix binding (the config's relay programs: no socat, no setpriv, no netClosure)",
                "the nix capability's relay needs nix on the host's PATH",
                "a status.relay binding (the config's broker programs: no python, no broker, no shim, no shimClosure, \
                 no socat, no setpriv, no netClosure)",
            ]
        );
        let mut cs = with_bindings(offline(fixture()), &["nix"]);
        cs["backend"]["proved"]
            .as_array_mut()
            .unwrap()
            .push("closure-store".into());
        assert_eq!(
            try_plan_with(&cs, &l, &tools()).unwrap_err(),
            ["closure-store with the nix binding (it shares the whole store)"]
        );
        let c = with_bindings(offline(fixture()), &["credential"]);
        assert_eq!(
            try_plan_with(&c, &l, &tools()).unwrap_err(),
            ["a credential binding (credentials come later)"]
        );
    }

    /// An old plan.json, written before the network's fields, loads for recovery as an offline run's.
    #[test]
    fn an_old_plan_loads() {
        let p = try_plan(&offline(fixture()), &launch()).unwrap();
        let mut v = serde_json::to_value(&p).unwrap();
        for k in ["whole_store", "routes", "helpers", "relay_args", "keep_urls"] {
            v.as_object_mut().unwrap().remove(k).unwrap();
        }
        let old: Plan = serde_json::from_value(v).unwrap();
        assert_eq!(old, p);
        assert_eq!(old.store_shape(), Store::Paths(p.store.clone()));
    }

    fn offline(mut v: serde_json::Value) -> serde_json::Value {
        let items: Vec<serde_json::Value> = v["items"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|i| !(i["kind"] == "network" && i["class"] == "reach" && i["effective"] == true))
            .cloned()
            .collect();
        v["items"] = items.into();
        v
    }

    /// The fixture's only gap, with a config that names no proxy programs, is its network.
    #[test]
    fn the_dispatch_clone_is_refused_for_its_network_only() {
        let e = try_plan(&fixture(), &launch()).unwrap_err();
        assert_eq!(e.len(), 1);
        assert!(
            e[0].starts_with("the network (nothing.invalid:1, nothing.invalid:2: "),
            "{e:?}"
        );
        try_plan(&offline(fixture()), &launch()).unwrap();
    }

    /// Each gap the design lists, said once each, in one list.
    #[test]
    #[allow(clippy::many_single_char_names)] // v, e, f, h, l: the policy, the gaps, two file items, the launch
    fn each_gap_is_named() {
        let mut v = offline(fixture());
        v["mode"] = "in-place".into();
        v["workspace"][0]["clone"] = serde_json::Value::Null;
        v["workspace"][0]["proposal"] = serde_json::json!([]);
        v["workspace"][0]["protected"] = serde_json::json!([]);
        let e = try_plan(&v, &launch()).unwrap_err();
        assert!(
            e[0].starts_with("in-place runs (it runs dispatch clones only"),
            "{e:?}"
        );
        let mut v = offline(fixture());
        v["backend"]["proved"] = serde_json::json!(["separate-kernel", "protected-as-mounts"]);
        v["backend"]["requires"] = serde_json::json!([]);
        let e = try_plan(&v, &launch()).unwrap_err();
        assert_eq!(
            e,
            [
                "clone mode at the clone's own path (the policy does not prove same-path-clone)",
                "the protected-as-mounts guarantee"
            ]
        );
        let mut v = offline(fixture());
        let item = |kind: &str, value: &str, extra: serde_json::Value| {
            let mut i = serde_json::json!({ "kind": kind, "value": value, "class": "reach",
                "sources": [{ "root": "t" }], "effective": true });
            for (k, x) in extra.as_object().unwrap() {
                i[k] = x.clone();
            }
            i
        };
        let items = v["items"].as_array_mut().unwrap();
        items.push(item("read", "/x", serde_json::json!({ "path": "/x" })));
        items.push(item(
            "state",
            "claude",
            serde_json::json!({ "at": "~/.claude", "shared": false }),
        ));
        items.push(item("env", "AGTOK2", serde_json::json!({ "secret": true })));
        let mut f = item(
            "file",
            "/etc/x",
            serde_json::json!({ "source": "/nix/store/s-x", "mode": "fixed" }),
        );
        f["class"] = "see".into();
        items.push(f);
        let mut h = item(
            "file",
            "~/.st/conf.json",
            serde_json::json!({ "source": "/nix/store/s-c", "mode": "reassert" }),
        );
        h["class"] = "see".into();
        items.push(h);
        let e = try_plan(&v, &launch()).unwrap_err();
        assert_eq!(
            e,
            [
                "state mounts (~/.claude)",
                "read access to /x",
                "a file at /etc/x (root-files)",
                "the reassert file ~/.st/conf.json (only a fixed file in the home)",
                "the secret variable AGTOK2 (credentials come later)"
            ]
        );
        let mut l = launch();
        l.argv = vec!["A=B".into()];
        l.cwd = "/elsewhere".into();
        let e = try_plan(&offline(fixture()), &l).unwrap_err();
        assert_eq!(
            e,
            [
                "a command whose name holds = (A=B)",
                "a working directory outside the workspace and the home (/elsewhere)"
            ]
        );
        let mut v = offline(fixture());
        v["workspace"][0]["clone"] = "/other/clone".into();
        let e = try_plan(&v, &launch()).unwrap_err();
        assert_eq!(
            e,
            ["a clone that is not the run folder's (/other/clone, not /r/clone)"]
        );
    }

    /// An in-place run that reads is refused as in-place only: it is no clone, so its access is not one.
    #[test]
    fn an_in_place_read_run_is_refused_once() {
        let mut v = offline(fixture());
        v["mode"] = "in-place".into();
        v["access"] = "read".into();
        v["workspace"][0].as_object_mut().unwrap().remove("clone");
        v["workspace"][0]["proposal"] = serde_json::json!([]);
        v["workspace"][0]["protected"] = serde_json::json!([]);
        v["backend"]["requires"] = serde_json::json!([]);
        let e = try_plan(&v, &launch()).unwrap_err();
        assert!(!e.iter().any(|g| g.contains("access")), "{e:?}");
        assert!(e.iter().any(|g| g.starts_with("in-place runs")), "{e:?}");
        let mut v = offline(fixture());
        v["access"] = "read".into();
        v["workspace"][0]["protected"] = serde_json::json!([]);
        assert_eq!(
            try_plan(&v, &launch()).unwrap_err(),
            ["a clone with access read (a clone is written)"]
        );
    }

    /// The environment is the container's for the same inputs, less the bindings and the network: pot's values, then
    /// TERM, COLORTERM and the env items by name (pot's value their default).
    #[test]
    fn the_environment() {
        let p = try_plan(&offline(fixture()), &launch()).unwrap();
        let set: BTreeMap<_, _> = p.set.iter().cloned().collect();
        assert_eq!(set["HOME"], "/home/u");
        assert_eq!(set["POT"], "dispatch");
        assert_eq!(set["POT_CLONE"], "1");
        assert_eq!(set["POT_POLICY"], "/run/pot/policy.json");
        assert_eq!(set["TZ"], "America/Chicago");
        assert_eq!(set["SSL_CERT_FILE"], "/etc/ssl/certs/ca-certificates.crt");
        assert!(
            set["PATH"]
                .ends_with(":/nix/store/scikhwasnkiqmjsi9iczrrx59bwbn379-pot-kits/bin:/nix/store/p-pot/bin")
        );
        assert_eq!(
            set["POT_TOOLS"],
            "/nix/store/scikhwasnkiqmjsi9iczrrx59bwbn379-pot-kits/bin"
        );
        assert!(!set.keys().any(|k| k.contains("PROXY") || k.contains("proxy")));
        assert_eq!(p.pass, ["TERM", "COLORTERM", "AGTOK"]);
        // the host's value of a passed name, else pot's, else unset; never in argv
        let recs = p.records(|n| (n == "AGTOK").then(|| "host-value".into()));
        let agtok = recs.iter().find(|(n, _)| n == "AGTOK").unwrap();
        assert_eq!(agtok.1.as_deref(), Some(std::ffi::OsStr::new("host-value")));
        assert!(recs.iter().find(|(n, _)| n == "TERM").unwrap().1.is_none());
        assert_eq!(p.names().len(), recs.len());
        let hop = p.last_hop("/nix/store/c-coreutils/bin/env").join(" ");
        assert_eq!(
            hop,
            "/nix/store/c-coreutils/bin/env /tmp/pot-test/nc/sub /nix/store/b-bash/bin/bash -c true"
        );
        assert!(!hop.contains("host-value"));
    }

    /// Scion keys never collide: `a/b` and `a-b` differ, a scion named `top` is not the top-level repository's, and
    /// `%` is escaped first, so `a%2Fb` (a name) is not `a/b` (a path).
    #[test]
    fn scion_keys_never_collide() {
        let paths = ["a/b", "a-b", "top", "a%2Fb", "a%b", "a/b/c", "a/b-c"];
        let keys: BTreeSet<String> = paths.iter().map(|p| scion_key(p)).collect();
        assert_eq!(keys.len(), paths.len(), "{keys:?}");
        assert!(!keys.contains("top"));
        assert_eq!(scion_key("a/b"), "scion-a%2Fb");
        assert_eq!(scion_key("a-b"), "scion-a-b");
        assert_eq!(scion_key("top"), "scion-top");
        assert_eq!(scion_key("a%2Fb"), "scion-a%252Fb");
        // and the plan uses them, two scions whose old keys were one
        let mut l = launch();
        let s = |name: &str, path: &str| serde_json::json!({ "name": name, "path": path, "commit": "b".repeat(40), "objects": "/y" });
        l.clone = Some(
            serde_json::from_value(
                serde_json::json!({ "base": "a".repeat(40), "objects": "/x/objects",
                "scions": [s("ab", "a/b"), s("a-b", "a-b")] }),
            )
            .unwrap(),
        );
        let p = try_plan(&offline(fixture()), &l).unwrap();
        let keys: Vec<&str> = p.scions.iter().map(|s| s.key.as_str()).collect();
        assert_eq!(keys, ["scion-a%2Fb", "scion-a-b"]);
    }

    #[test]
    fn the_store_scions_and_paths() {
        let p = try_plan(&offline(fixture()), &launch()).unwrap();
        for s in [
            "/nix/store/k-kits",
            "/nix/store/c-coreutils",
            "/nix/store/g-git",
            "/nix/store/p-pot",
            "/nix/store/d-ca",
            "/nix/store/scikhwasnkiqmjsi9iczrrx59bwbn379-pot-kits",
        ] {
            assert!(p.store.iter().any(|x| x == s), "{s}");
        }
        assert_eq!(
            p.tools_path,
            "/nix/store/c-coreutils/bin:/nix/store/i-util-linux/bin:/nix/store/g-git/bin:/nix/store/h-tar/bin"
        );
        assert_eq!(p.scions[0].key, "scion-scions%2Fnkp");
        assert_eq!(p.workspace, "/tmp/pot-test/nc");
        assert_eq!(
            p.in_guest("/r/clone/.git/hooks").unwrap(),
            "/tmp/pot-test/nc/.git/hooks"
        );
        assert_eq!(p.in_guest("/r/clone").unwrap(), "/tmp/pot-test/nc");
        assert_eq!(p.in_guest("/r/clone2/x"), None);
        assert!(p.hidden.contains("~/.ssh\n"));
    }
}
