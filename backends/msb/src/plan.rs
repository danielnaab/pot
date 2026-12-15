//! The run's plan: a pure function of the policy, the launcher's facts, the config's store paths and the run folder's
//! path. Everything this slice can't carry out is a gap, all of them said in one refusal (the container's form). The
//! plan is what `prepare` writes as `msb/plan.json` (with the clone's pins, mapped onto the workspace's path) and what
//! `run` carries out.

use std::collections::{BTreeMap, BTreeSet};

use pot_backend::launch::Launch;
use pot_backend::policy::Policy;
use serde::{Deserialize, Serialize};

use crate::config::Limits;
use crate::confine::store_top;
use crate::guest::Pin;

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

pub struct Inputs<'a> {
    pub policy: &'a Policy,
    pub launch: &'a Launch,
    pub paths: &'a Paths,
    /// `baseClosure`'s and `guestClosure`'s lines.
    pub base_closure: &'a [String],
    pub guest_closure: &'a [String],
    /// The run folder's real path.
    pub rundir: &'a str,
    pub limits: Limits,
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
    /// The scripts' PATH: the store folders of env (coreutils), mount, git and tar.
    pub tools_path: String,
    /// The fixed files in the home (each bound read-only); the clone's pins, added by `prepare` (pins.py clone).
    pub pins: Vec<Pin>,
    pub limits: PlanLimits,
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

/// What the gaps' list says of each binding's capability.
fn binding_gap(cap: &str) -> String {
    match cap {
        "credential" => "a credential binding (credentials come later)".into(),
        "mcp" => "an mcp binding (credentials come later)".into(),
        other => format!("a {other} binding"),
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
    for g in p
        .backend
        .proved
        .iter()
        .filter(|g| !crate::probe::GUARANTEES.contains(&g.as_str()))
    {
        gaps.push(format!("the {g} guarantee"));
    }
    let net: Vec<&str> = p
        .effective("network")
        .filter(|n| n.class == "reach")
        .map(|n| n.value.as_str())
        .collect();
    if !net.is_empty() {
        gaps.push(format!("the network ({}: this slice is offline)", net.join(", ")));
    }
    let caps: BTreeSet<&str> = p.bindings.iter().map(|b| b.capability.as_str()).collect();
    gaps.extend(caps.iter().map(|c| binding_gap(c)));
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
    if !gaps.is_empty() {
        return Err(gaps);
    }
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
    let dir = |f: &str| f.rsplit_once('/').map_or(String::new(), |(d, _)| d.to_string());
    let mut tools: Vec<String> = vec![];
    for t in [&i.paths.env, &i.paths.mount, &i.paths.git, &i.paths.tar] {
        let d = dir(t);
        if !tools.contains(&d) {
            tools.push(d);
        }
    }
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
        pot_bin: l.pot_bin.as_ref().map(|b| b.trim_end_matches('/').to_string()),
        store: store.into_iter().collect(),
        tools_path: tools.join(":"),
        pins,
        limits: PlanLimits {
            cpus: i.limits.cpus,
            memory: i.limits.memory,
            disk: i.limits.disk,
            bundle_max: i.limits.bundle_max,
            max_duration: i.limits.max_duration,
        },
    })
}

/// The run's environment (the container's `environment`, bwrap's `run_env`, less the bindings and the network): pot's
/// values, then the names passed from the host (TERM and COLORTERM, and the env items), each with pot's value as its
/// default; a sibling's or a hook's variables last.
#[allow(clippy::type_complexity)] // the set values, the names passed, their defaults
fn environment(i: &Inputs) -> (Vec<(String, String)>, Vec<String>, BTreeMap<String, String>) {
    let (p, l) = (i.policy, i.launch);
    let home = l.home.trim_end_matches('/');
    let mut path: Vec<String> = vec![];
    let mut tools = None;
    for pk in p.effective("package") {
        let b = format!("{}/bin", pk.value);
        if pk.tools == Some(true) {
            tools = Some(b.clone());
        }
        if !path.contains(&b) {
            path.push(b);
        }
    }
    if let Some(pb) = &l.pot_bin {
        path.push(pb.trim_end_matches('/').to_string());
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

    fn try_plan(v: &serde_json::Value, l: &Launch) -> Result<Plan, Vec<String>> {
        let p = policy::parse(&v.to_string()).unwrap();
        plan(&Inputs {
            policy: &p,
            launch: l,
            paths: &paths(),
            base_closure: &["/nix/store/c-coreutils".into()],
            guest_closure: &["/nix/store/g-git".into()],
            rundir: "/r",
            limits: crate::config::Config::default().limits().unwrap(),
        })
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

    /// The fixture's only gap is its network: this slice is offline.
    #[test]
    fn the_dispatch_clone_is_refused_for_its_network_only() {
        let e = try_plan(&fixture(), &launch()).unwrap_err();
        assert_eq!(
            e,
            ["the network (nothing.invalid:1, nothing.invalid:2: this slice is offline)"]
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
