//! The reference in `docs/reference/msb/` is the spec: each page's `console` blocks run against the binary, in the
//! page's `.in` folder (its run directories). `TRYCMD=overwrite cargo test -p pot-msb --test transcripts` rewrites
//! the expected output; review that diff like code. Nothing here boots a VM, and no guest script runs: `prepare
//! --print` only prints them.
//!
//! Some run directories are written here, before the pages run, and are not committed (each `.in` folder's
//! `.gitignore`): pot-msb reads a run's `policy.json` only as a regular file of the run folder's (never through a
//! link, so not policy-1's fixtures linked in place), and a clone's `workspace[].clone` must be the run folder's own
//! real path, which differs on every machine.

use std::fs;
use std::path::{Path, PathBuf};

use serde_json::{Value, json};

fn docs() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../docs/reference/msb")
}

fn fixtures() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../contracts/fixtures/policy-1")
}

/// What the msb backend's probe proves (probe.rs's `GUARANTEES`): the `proved` of a policy written for it.
const PROVED: &[&str] = &[
    "separate-kernel",
    "own-netns",
    "own-pidns",
    "no-tiocsti",
    "local-listen",
    "same-path-clone",
    "closure-store",
];

fn read_json(p: &Path) -> Value {
    serde_json::from_str(&fs::read_to_string(p).unwrap_or_else(|e| panic!("{}: {e}", p.display())))
        .unwrap_or_else(|e| panic!("{}: {e}", p.display()))
}

/// A run directory DIR: its policy.json (POLICY, with `workspace[].clone` made DIR's own `clone` when CLONE) and a
/// copy of LAUNCH. Rewritten every time, never through a link.
fn run_dir(dir: &Path, mut policy: Value, launch: &Path, clone: bool) {
    if dir.symlink_metadata().is_ok_and(|m| !m.is_dir()) {
        fs::remove_file(dir).unwrap();
    }
    fs::create_dir_all(dir).unwrap();
    if clone {
        let real = fs::canonicalize(dir).unwrap().join("clone");
        for w in policy["workspace"].as_array_mut().into_iter().flatten() {
            if w.get("clone").is_some_and(|c| !c.is_null()) {
                w["clone"] = Value::from(real.to_string_lossy().into_owned());
            }
        }
    }
    for (name, bytes) in [
        ("policy.json", format!("{policy:#}\n").into_bytes()),
        ("launch.json", fs::read(launch).unwrap()),
    ] {
        let p = dir.join(name);
        let _ = fs::remove_file(&p);
        fs::write(&p, bytes).unwrap();
    }
}

/// policy-1's dispatch-clone fixture as a root offering the msb backend composes it for `contexts.vm` (`extends =
/// "dispatch"; network = "none"`): `backend.name` msb, its probe's guarantees proved, no resource scope, the network
/// items not in effect.
fn msb_clone_policy() -> Value {
    let mut p = read_json(&fixtures().join("dispatch-clone.json"));
    p["context"] = json!("vm");
    p["backend"]["name"] = json!("msb");
    p["backend"]["proved"] = json!(PROVED);
    p["backend"].as_object_mut().unwrap().remove("resources");
    for it in p["items"].as_array_mut().unwrap() {
        if it["kind"] == "network" && it["effective"] == true {
            it["effective"] = json!(false);
            it["why"] = json!("network = \"none\"");
        }
    }
    for c in p["children"].as_object_mut().unwrap().values_mut() {
        if c.get("context").is_some() {
            c["context"] = json!("vm");
        }
    }
    p
}

/// POLICY with the policy-1 fixtures' bindings of CAPS added, and their effective capability items; with nix,
/// `closure-store` not proved (core drops it for a nix run).
fn with_bindings(mut p: Value, caps: &[&str]) -> Value {
    for (fixture, cap) in [
        ("nix", "nix"),
        ("git-fetch", "git.fetch"),
        ("work-bindings", "status.relay"),
    ] {
        if !caps.contains(&cap) {
            continue;
        }
        let f = read_json(&fixtures().join(format!("{fixture}.json")));
        for b in f["bindings"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|b| b["capability"] == cap)
        {
            p["bindings"].as_array_mut().unwrap().push(b.clone());
        }
        for it in f["items"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|i| i["kind"] == "capability" && i["value"] == cap && i["effective"] == true)
        {
            p["items"].as_array_mut().unwrap().push(it.clone());
        }
    }
    if caps.contains(&"nix") {
        p["backend"]["proved"] = json!(
            PROVED
                .iter()
                .filter(|g| **g != "closure-store")
                .collect::<Vec<_>>()
        );
    }
    p
}

/// The msb clone policy with its network in effect (policy-1's fixture as written: `nothing.invalid:1` and `:2`).
fn msb_net_policy() -> Value {
    let mut p = msb_clone_policy();
    for it in p["items"].as_array_mut().unwrap() {
        if it["kind"] == "network" && it["why"] == "network = \"none\"" {
            it["effective"] = json!(true);
            it.as_object_mut().unwrap().remove("why");
        }
    }
    // the probe lists private-proxy where the config's proxy programs are there
    p["backend"]["proved"]
        .as_array_mut()
        .unwrap()
        .push(json!("private-proxy"));
    p
}

fn prepare_dirs() {
    let d = docs().join("prepare.in");
    let launch = d.join("launch.json");
    run_dir(&d.join("clone"), msb_clone_policy(), &launch, true);
    let net = d.join("launch-net.json");
    run_dir(
        &d.join("net"),
        with_bindings(msb_net_policy(), &["status.relay", "git.fetch"]),
        &net,
        true,
    );
    run_dir(
        &d.join("nix"),
        with_bindings(msb_clone_policy(), &["nix"]),
        &net,
        true,
    );
}

fn refusal_dirs() {
    let d = docs().join("refusals.in");
    let launch = d.join("launch.json");
    for e in fs::read_dir(fixtures()).unwrap().flatten() {
        let path = e.path();
        let name = path.file_stem().unwrap().to_string_lossy().into_owned();
        if path.extension().is_some_and(|x| x == "json") {
            // as written (for bubblewrap or Seatbelt), then as if written for msb
            let p = read_json(&path);
            run_dir(&d.join(&name), p.clone(), &launch, false);
            let mut m = p;
            m["backend"]["name"] = json!("msb");
            run_dir(&d.join(format!("msb-{name}")), m, &launch, true);
        } else if name == "invalid" {
            for f in fs::read_dir(&path).unwrap().flatten() {
                let n = f.path().file_stem().unwrap().to_string_lossy().into_owned();
                run_dir(
                    &d.join(format!("invalid-{n}")),
                    read_json(&f.path()),
                    &launch,
                    false,
                );
            }
        }
    }
    // what this slice refuses of a policy that is otherwise its own
    let mut secret = msb_clone_policy();
    for it in secret["items"].as_array_mut().unwrap() {
        if it["kind"] == "env" && it["value"] == "AGTOK" {
            it["secret"] = json!(true);
        }
    }
    run_dir(&d.join("secret"), secret, &launch, true);
    let mut not_same = msb_clone_policy();
    not_same["backend"]["requires"] = json!([]);
    not_same["backend"]["proved"] = json!(
        PROVED
            .iter()
            .filter(|g| **g != "same-path-clone")
            .collect::<Vec<_>>()
    );
    run_dir(&d.join("not-same-path"), not_same, &launch, true);
    let mut elsewhere = msb_clone_policy();
    elsewhere["workspace"][0]["clone"] = json!("/tmp/pot-test/nstate/runs/7446/clone");
    run_dir(&d.join("clone-elsewhere"), elsewhere, &launch, false);
    // the relays' gaps, with a config that names the network's programs (config-net.json)
    let net = d.join("launch-net.json");
    run_dir(
        &d.join("nix-no-host-nix"),
        with_bindings(msb_clone_policy(), &["nix"]),
        &launch,
        true,
    );
    let mut store = with_bindings(msb_clone_policy(), &["nix"]);
    store["backend"]["proved"] = json!(PROVED);
    run_dir(&d.join("nix-closure-store"), store, &net, true);
    run_dir(
        &d.join("git-fetch-no-ssh"),
        with_bindings(msb_clone_policy(), &["git.fetch"]),
        &launch,
        true,
    );
}

/// The guest store a macOS launch.json names: a store path (core's per-run one), never read by `prepare --print`.
const GUEST_STORE: &str = "/nix/store/0123456789abcdfghijklmnpqrsvwxyz-pot-guest-store";

/// macOS's run folders (`macos.in/`): the clone policy made macOS's (`system` aarch64-linux, each package a Linux
/// build, closure-store proved) and a launch.json whose closure holds the packages and names the run's guest store;
/// then a package not in that store (a kit's darwin build), the nix binding, a policy naming no system, a launch
/// naming no guest store or one that is not a store path.
fn macos_dirs() {
    let d = docs().join("macos.in");
    let launch = docs().join("refusals.in/launch.json");
    let mac = |mut p: Value| {
        p["system"] = json!("aarch64-linux");
        for it in p["items"].as_array_mut().unwrap() {
            if it["kind"] == "package" {
                let v = it["value"].as_str().unwrap();
                let (_, rest) = v["/nix/store/".len()..].split_at(32);
                it["value"] = json!(format!("/nix/store/{}{rest}", "m".repeat(32)));
            }
        }
        p
    };
    // launch.json for POLICY: its packages in the closure, GUEST_STORE (or STORE) named
    let mac_launch = |dir: &Path, policy: &Value, store: Option<&str>| {
        let mut l = read_json(&launch);
        let closure: Vec<Value> = policy["items"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|i| i["kind"] == "package" && i["value"].as_str().unwrap().contains("mmmmmmmm"))
            .map(|i| i["value"].clone())
            .collect();
        l["closure"] = json!(closure);
        match store {
            Some(s) => l["guestStore"] = json!(s),
            None => {
                l.as_object_mut().unwrap().remove("guestStore");
            }
        }
        let p = dir.join("launch.json");
        let _ = fs::remove_file(&p);
        fs::write(&p, format!("{l:#}\n")).unwrap();
    };
    let case = |name: &str, policy: Value, store: Option<&str>| {
        run_dir(&d.join(name), policy.clone(), &launch, true);
        mac_launch(&d.join(name), &policy, store);
    };
    case("clone", mac(msb_clone_policy()), Some(GUEST_STORE));
    let mut pkg = mac(msb_clone_policy());
    pkg["items"]
        .as_array_mut()
        .unwrap()
        .push(json!({ "kind": "package",
        "value": "/nix/store/k0k0k0k0k0k0k0k0k0k0k0k0k0k0k0k0-kit-tool", "class": "see", "effective": true,
        "sources": [{ "kit": "repo:/tmp/pot-test/nc", "file": "kit.json", "as": "see" }] }));
    case("darwin-package", pkg, Some(GUEST_STORE));
    case(
        "nix",
        mac(with_bindings(msb_clone_policy(), &["nix"])),
        Some(GUEST_STORE),
    );
    let mut none = mac(msb_clone_policy());
    none.as_object_mut().unwrap().remove("system");
    case("no-system", none, Some(GUEST_STORE));
    case("no-store", mac(msb_clone_policy()), None);
    case(
        "not-a-store",
        mac(msb_clone_policy()),
        Some("/tmp/pot-test/guest-store"),
    );
}

#[test]
fn transcripts() {
    prepare_dirs();
    refusal_dirs();
    macos_dirs();
    let cases = trycmd::TestCases::new();
    // the caller's msb state never reaches msb: probe runs it with a private MSB_HOME and HOME (probe.in's stand-in
    // checks), and nothing else of the caller's environment
    cases.env("MSB_HOME", "/nonexistent/caller-msb-home");
    cases.env("POT_MSB_TRANSCRIPT_CALLER", "1");
    cases.register_bin("pot-msb", Path::new(env!("CARGO_BIN_EXE_pot-msb")));
    // a run directory's absolute path shows as [CWD]/NAME (each page runs in its .in folder)
    cases.case(docs().join("*.md"));
    // each OS's pages: probe, prepare and refusals are Linux's (their configs are Linux's, which macOS refuses);
    // macos.md is macOS's (its config is macOS's, which Linux refuses)
    #[cfg(not(target_os = "linux"))]
    for page in ["probe.md", "prepare.md", "refusals.md"] {
        cases.skip(docs().join(page));
    }
    #[cfg(not(target_os = "macos"))]
    cases.skip(docs().join("macos.md"));
}

/// Built for neither Linux nor macOS, probe proves nothing, whatever the config says.
#[cfg(not(any(target_os = "linux", target_os = "macos")))]
#[test]
fn probe_refuses_off_linux() {
    let out = std::process::Command::new(env!("CARGO_BIN_EXE_pot-msb"))
        .arg("--config")
        .arg(docs().join("probe.in/empty.json"))
        .args(["probe", "."])
        .env_clear()
        .output()
        .unwrap();
    assert!(out.status.success());
    assert_eq!(
        String::from_utf8_lossy(&out.stdout),
        "{\"error\":\"the msb backend runs on Linux only in this release\",\"guarantees\":[]}\n"
    );
}
