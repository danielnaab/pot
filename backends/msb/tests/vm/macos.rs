//! The msb backend on Apple-silicon macOS, in real microVMs (the macOS slice, work package 4): `run`, `after` and
//! `cleanup` on real run folders, every msb under the backend's Seatbelt profile, the helpers under its supervisor.
//!
//! They boot VMs, so they run only when asked: `POT_TEST_MSB` names the pinned msb (`nix build .#msb`) and
//! `sysctl kern.hv_support` is 1. GitHub's macOS runners can't run nested VMs: these run on a Mac only. The config is
//! mkRoot's darwin msb config, built once with `nix build` from this checkout, its `msb` the one `POT_TEST_MSB`
//! names and its `shortDir` a short folder of this test run's own. Each run's guest store is built as core builds it
//! (the composition slice): the root's `guestStoreExpr` over the run's closure, the root's `guest."aarch64-linux"`
//! closure and any packages a test adds (Linux builds from the binary cache: no Linux builder). The guest scripts (`ENTRY`, `KILL`, …) run only
//! in the VMs, through `msb exec`: nothing here runs one on the host.

#![allow(clippy::many_single_char_names)] // vm.rs's names: s, w, p, l, o, the setup, world, policy, launch, output

use std::fs;
use std::os::unix::fs::MetadataExt as _;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Output, Stdio};
use std::sync::OnceLock;
use std::time::Duration;

use super::{
    BIN, COMMIT, bindings, git_at, lines, repo, run_id, signal, stdout_lines, until_line, values, wait,
    wait_until,
};

/// mkRoot's darwin msb config (nix/root.nix's `msbConfigDarwin`): pot-msb itself is the cargo build's, so the root's
/// own backend program is never built (`msbFor` names coreutils, unused). Beside it the manifest's parts core reads
/// for a run on macOS: `guestStoreExpr` and `guest."aarch64-linux"` (standard, closure); and `hello`, pkgsLinux's,
/// a package outside the standard set (cached for aarch64-linux).
const CONFIG_NIX: &str = r#"{ pot }:
let
  nixpkgs = (builtins.getFlake pot).inputs.nixpkgs;
  pkgs = nixpkgs.legacyPackages.aarch64-darwin;
  lib = nixpkgs.lib;
  potSrc = builtins.path { path = pot + "/core"; name = "pot"; filter = p: _: lib.hasSuffix ".py" p; };
  unused = pkgs: pkgs.coreutils;
  mkRoot = import (pot + "/nix/root.nix") { inherit potSrc; containerFor = unused; msbFor = unused; };
  root = mkRoot { inherit pkgs; name = "vmtest"; msb = { cpus = 1; memory = "1G"; disk = "2G"; };
    contexts.vm = { extends = "dispatch"; backend = "msb"; network = "none"; }; };
  m = root.passthru.root;
in pkgs.linkFarm "pot-msb-vmtest" [ { name = "backend"; path = root.passthru.msbBackend; }
  { name = "guest.json"; path = pkgs.writeText "pot-msb-vmtest-guest.json" (builtins.toJSON {
      inherit (m.backends.msb) guestStoreExpr system; inherit (m.guest."aarch64-linux") standard closure;
      hello = pkgs.pkgsLinux.hello; }); } ]"#;

pub struct Mac {
    config: serde_json::Value,
    /// The root manifest's guest parts (`guestStoreExpr`, `standard`, `closure`) and pkgsLinux's `hello`.
    guest: serde_json::Value,
    msb: String,
    dir: PathBuf,
    /// The test run's short folder (`/private/tmp/pot-msb-vm-UID`: short enough for msb's sockets).
    short: PathBuf,
}

static MAC: OnceLock<Option<Mac>> = OnceLock::new();

fn sysctl(name: &str) -> String {
    let out = Command::new("/usr/sbin/sysctl")
        .args(["-n", name])
        .env_clear()
        .output()
        .unwrap();
    String::from_utf8_lossy(&out.stdout).trim().to_string()
}

/// The VMs' config, or None (and why, said once per test) when no VM may boot here.
pub fn mac() -> Option<&'static Mac> {
    let s = MAC.get_or_init(|| {
        let msb = std::env::var("POT_TEST_MSB").ok()?;
        if sysctl("kern.hv_support") != "1" {
            return None;
        }
        let msb = fs::canonicalize(&msb)
            .unwrap_or_else(|e| panic!("POT_TEST_MSB={msb}: {e}"))
            .display()
            .to_string();
        let out = Command::new("nix")
            .args([
                "build",
                "--no-link",
                "--print-out-paths",
                "--impure",
                "--expr",
                CONFIG_NIX,
                "--argstr",
                "pot",
            ])
            .arg(repo())
            .stdin(Stdio::null())
            .output()
            .expect("nix (the msb config is mkRoot's, built with nix build)");
        assert!(
            out.status.success(),
            "nix build: {}",
            String::from_utf8_lossy(&out.stderr)
        );
        let farm = PathBuf::from(String::from_utf8(out.stdout).unwrap().trim());
        let text = fs::read_to_string(farm.join("backend/bin/pot-backend-msb")).unwrap();
        let path = text
            .split_whitespace()
            .skip_while(|w| *w != "--config")
            .nth(1)
            .unwrap();
        let mut config: serde_json::Value = serde_json::from_str(&fs::read_to_string(path).unwrap()).unwrap();
        let guest: serde_json::Value =
            serde_json::from_str(&fs::read_to_string(farm.join("guest.json")).unwrap()).unwrap();
        let dir = Path::new(env!("CARGO_TARGET_TMPDIR")).join("vm-macos");
        fs::create_dir_all(&dir).unwrap();
        let me = fs::metadata(&dir).unwrap().uid();
        let short = PathBuf::from(format!("/private/tmp/pot-msb-vm-{me}"));
        config["msb"] = msb.clone().into();
        config["shortDir"] = short.display().to_string().into();
        Some(Mac {
            config,
            guest,
            msb,
            dir,
            short,
        })
    });
    if s.is_none() {
        eprintln!(
            "skipped: POT_TEST_MSB names no msb, or this is no Mac with Hypervisor.framework: no VM booted"
        );
    }
    s.as_ref()
}

fn cfg(s: &Mac, key: &str) -> String {
    s.config[key]
        .as_str()
        .unwrap_or_else(|| panic!("the config has no {key}"))
        .to_string()
}

/// The standard package whose name has NAME (`-bash-interactive-`): its Linux build (the manifest's
/// `guest."aarch64-linux".standard`), which a run's policy names on macOS.
fn linux(s: &Mac, name: &str) -> String {
    s.guest["standard"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|v| v.as_str())
        .find(|k| k.contains(name))
        .unwrap_or_else(|| panic!("no standard package {name}"))
        .to_string()
}

/// The guest's every-run closure (`guest."aarch64-linux".closure`'s lines).
fn guest_closure(s: &Mac) -> Vec<String> {
    let f = s.guest["closure"].as_str().unwrap();
    fs::read_to_string(f)
        .unwrap()
        .lines()
        .filter(|l| !l.is_empty())
        .map(String::from)
        .collect()
}

/// The closure of PATHS (`nix path-info -r`), store paths.
fn closure_of(paths: &[String]) -> Vec<String> {
    if paths.is_empty() {
        return vec![];
    }
    let out = Command::new("nix")
        .args(["path-info", "-r"])
        .args(paths)
        .stdin(Stdio::null())
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "nix path-info: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8(out.stdout)
        .unwrap()
        .lines()
        .map(String::from)
        .collect()
}

/// A run's guest store as core builds it (core/pot.py's `guest_store`): the root's `guestStoreExpr` over CLOSURE (a
/// list file in TOP), GC-rooted at `TOP/msb-store`.
fn guest_store(s: &Mac, top: &Path, closure: &[String]) -> String {
    let list = top.join("msb-store.list");
    fs::write(&list, closure.join("\n") + "\n").unwrap();
    let expr = format!(
        "import {} {{ list = /. + \"{}\"; }}",
        s.guest["guestStoreExpr"].as_str().unwrap(),
        list.display()
    );
    let out = Command::new("nix")
        .args(["build", "--impure", "--print-out-paths", "--out-link"])
        .arg(top.join("msb-store"))
        .args(["--expr", &expr])
        .stdin(Stdio::null())
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "nix build (the guest store): {}",
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8(out.stdout).unwrap().trim().to_string()
}

#[derive(Default)]
struct Opts {
    /// Network items in effect (`host:port`), `private-proxy` proved.
    net: Vec<String>,
    /// Bindings (`nix`), as vm.rs's.
    caps: Vec<&'static str>,
    /// More package items, by store path (in the run's store, as `--package`'s: its closure added to launch.json's).
    packages: Vec<String>,
    /// Package items left out of the run's store (a darwin build).
    outside: Vec<String>,
    /// The config changed: KEY, VALUE.
    config: Vec<(&'static str, serde_json::Value)>,
    /// prepare is expected to refuse: its stderr kept in `World::refused`.
    refused: bool,
}

/// A run folder whose command is SCRIPT (the guest's bash -c, in the workspace), prepared, and the guard that removes
/// its VM.
struct World {
    top: PathBuf,
    /// The test run's short folder.
    short: PathBuf,
    run: PathBuf,
    config: PathBuf,
    name: String,
    msb: String,
    refused: String,
}

impl World {
    #[allow(clippy::too_many_lines)] // the run folder as core leaves it for prepare, in order
    fn new(s: &Mac, test: &str, script: &str, opts: &Opts) -> World {
        let top = s.dir.join(test);
        if top.exists() {
            assert!(top.starts_with(Path::new(env!("CARGO_TARGET_TMPDIR"))));
            // an earlier run of this test's VM, by the exact name its prepare wrote
            if let Ok(old) = fs::read_to_string(top.join("run/msb/name")) {
                end_machines(&s.msb, old.trim());
            }
            // an earlier run of this test's short links (one that panicked before its cleanup)
            unlink_into(&s.short, &top);
            fs::remove_dir_all(&top).unwrap();
        }
        let (src, run) = (top.join("src"), top.join("run"));
        fs::create_dir_all(&run).unwrap();
        fs::create_dir_all(top.join("home")).unwrap();
        let run = fs::canonicalize(&run).unwrap();
        let mut config = s.config.clone();
        for (k, v) in &opts.config {
            config[*k] = v.clone();
        }
        let config_path = top.join("config.json");
        fs::write(&config_path, config.to_string()).unwrap();
        let host_git = cfg(s, "git");
        fs::create_dir_all(&src).unwrap();
        git_at(&host_git, &src, &["init", "-q", "-b", "main"]);
        fs::write(src.join("README.md"), "# vm\n").unwrap();
        fs::write(src.join("flake.nix"), "{ }\n").unwrap();
        git_at(&host_git, &src, &["add", "-A"]);
        git_at(&host_git, &src, &["commit", "-q", "-m", "init"]);
        let base = git_at(&host_git, &src, &["rev-parse", "HEAD"]);
        let id = run_id(test);
        let made = Command::new(cfg(s, "python"))
            .args(["-I", "-S", "-c"])
            .arg(
                "import json, sys; sys.path.insert(0, sys.argv[1]); import clones; \
                 g, top, dest, base, rid = sys.argv[2:]; \
                 print(json.dumps(clones.make_clone(g, top, top + '/.git', None, dest, base, None, rid, None)))",
            )
            .arg(repo().join("core"))
            .arg(&host_git)
            .arg(&src)
            .arg(run.join("clone"))
            .arg(&base)
            .arg(&id)
            .env_clear()
            .env("HOME", &top)
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_ALLOW_PROTOCOL", "file")
            .output()
            .unwrap();
        assert!(
            made.status.success(),
            "make_clone: {}",
            String::from_utf8_lossy(&made.stderr)
        );
        let clone: serde_json::Value = serde_json::from_slice(&made.stdout).unwrap();
        let mut p: serde_json::Value = serde_json::from_str(
            &fs::read_to_string(repo().join("contracts/fixtures/policy-1/dispatch-clone.json")).unwrap(),
        )
        .unwrap();
        let w = src.display().to_string();
        p["run"] = id.clone().into();
        p["backend"]["name"] = "msb".into();
        p["system"] = "aarch64-linux".into();
        p["backend"]["proved"] = serde_json::json!([
            "separate-kernel",
            "own-netns",
            "own-pidns",
            "no-tiocsti",
            "local-listen",
            "same-path-clone",
            "closure-store"
        ]);
        p["workspace"][0]["path"] = w.clone().into();
        p["workspace"][0]["common"] = format!("{w}/.git").into();
        p["workspace"][0]["id"] = format!("repo:{w}").into();
        p["workspace"][0]["clone"] = run.join("clone").display().to_string().into();
        let package = |path: &str| {
            serde_json::json!({ "kind": "package", "value": path, "class": "see",
                "sources": [{ "root": "standard" }], "effective": true })
        };
        let mut items = vec![
            package(&linux(s, "-bash-interactive-")),
            package(&linux(s, "-coreutils-")),
            package(&linux(s, "-git-minimal-")),
            package(&linux(s, "-curl-")),
        ];
        items.extend(opts.packages.iter().chain(&opts.outside).map(|p| package(p)));
        // launch.closure as core writes it for a guest system: the guest's closure and the run's packages' closures
        let mut closure = guest_closure(s);
        closure.extend(closure_of(&opts.packages));
        closure.sort();
        closure.dedup();
        let store = guest_store(s, &top, &closure);
        p["items"] = items.into();
        p["children"] = serde_json::json!({});
        p["grants"] = serde_json::json!([]);
        for a in &opts.net {
            p["items"]
                .as_array_mut()
                .unwrap()
                .push(serde_json::json!({ "kind": "network", "value": a,
                "class": "reach", "sources": [ { "flag": "--net" } ], "effective": true,
                "request": format!("network {a}"), "requestClass": "ordinary" }));
        }
        if !opts.net.is_empty() {
            p["backend"]["proved"]
                .as_array_mut()
                .unwrap()
                .push("private-proxy".into());
        }
        p["bindings"] = bindings(&top, &opts.caps).into();
        let m = fs::metadata(&run).unwrap();
        let l = serde_json::json!({
            "argv": [cfg(s, "shell"), "-c", script], "cwd": w, "home": top.join("home"),
            "user": "u", "group": "g", "uid": m.uid(), "gid": m.gid(), "closure": closure,
            "guestStore": store,
            "clone": clone, "potBin": "/nix/store/00000000000000000000000000000000-pot/bin",
            "hostTools": { "nix": "/nix/var/nix/profiles/default/bin/nix" }
        });
        fs::write(run.join("policy.json"), p.to_string()).unwrap();
        fs::write(run.join("launch.json"), l.to_string()).unwrap();
        let mut world = World {
            top,
            short: s.short.clone(),
            run,
            config: config_path,
            name: String::new(),
            msb: s.msb.clone(),
            refused: String::new(),
        };
        let out = world.pot("prepare").output().unwrap();
        if opts.refused {
            assert_eq!(out.status.code(), Some(1), "prepare: {}", lines(&out));
            world.refused = String::from_utf8_lossy(&out.stderr).into_owned();
            return world;
        }
        assert!(
            out.status.success(),
            "prepare: {}",
            String::from_utf8_lossy(&out.stderr)
        );
        world.name = fs::read_to_string(world.run.join("msb/name"))
            .unwrap()
            .trim()
            .to_string();
        world
    }

    /// `pot-msb VERB RUNDIR`, its environment PATH and HOME only.
    fn pot(&self, verb: &str) -> Command {
        let mut c = Command::new(BIN);
        c.arg("--config")
            .arg(&self.config)
            .arg(verb)
            .arg(&self.run)
            .env_clear()
            .env("PATH", "/nonexistent")
            .env("HOME", &self.top)
            .stdin(Stdio::null());
        c
    }

    fn output(&self, verb: &str) -> Output {
        self.pot(verb).output().unwrap()
    }

    fn collect(&self) -> serde_json::Value {
        serde_json::from_str(&fs::read_to_string(self.run.join("msb/look/collect.json")).unwrap()).unwrap()
    }

    fn after(&self) -> serde_json::Value {
        let out = self.output("after");
        assert!(out.status.success(), "after: {}", lines(&out));
        serde_json::from_slice(&out.stdout).unwrap()
    }

    /// The short links of this run's VM: `SHORT/ID` and `SHORT/IDv`.
    fn links(&self, s: &Mac) -> (PathBuf, PathBuf) {
        let id = self.name.rsplit('-').next().unwrap();
        (s.short.join(id), s.short.join(format!("{id}v")))
    }

    /// No machine of the VM runs, msb lists none (its home gone or empty of it), no link of its is left.
    fn gone(&self, s: &Mac) {
        assert!(
            machines(&self.msb, &self.name).is_empty(),
            "an msb machine of {} is left",
            self.name
        );
        let (h, v) = self.links(s);
        let home = self.run.join("msb/home");
        if home.is_dir() {
            let out = Command::new(&self.msb)
                .args(["ls", "--format", "json"])
                .env_clear()
                .env("MSB_HOME", &h)
                .env("HOME", &h)
                .output()
                .unwrap();
            assert!(
                !String::from_utf8_lossy(&out.stdout).contains(&self.name),
                "msb still lists {}",
                self.name
            );
        }
        let _ = v;
    }
}

impl Drop for World {
    /// No VM outlives its test: cleanup, then any machine of its name killed (only this test's own).
    fn drop(&mut self) {
        if self.name.is_empty() {
            return;
        }
        let _ = self.output("cleanup");
        end_machines(&self.msb, &self.name);
        // the links a cleanup kept (its VM's disk kept, or a failed test's): only this test's own
        unlink_into(&self.short, &self.top);
    }
}

/// Each link in SHORT (the test run's short folder) that names a path in TOP (one test's folder) removed; nothing
/// else in it, and nothing followed.
fn unlink_into(short: &Path, top: &Path) {
    let top = fs::canonicalize(top).unwrap_or_else(|_| top.to_path_buf());
    let Ok(entries) = fs::read_dir(short) else { return };
    for e in entries.flatten() {
        let p = e.path();
        let ours = p.symlink_metadata().is_ok_and(|m| m.file_type().is_symlink())
            && fs::read_link(&p).is_ok_and(|t| t.starts_with(&top));
        if ours {
            let _ = fs::remove_file(&p);
        }
    }
}

/// The machines of VM NAME: the crate's own finder (review round 1, M1), the pinned msb's `machine --name NAME`
/// exactly.
fn machines(msb: &str, name: &str) -> Vec<i32> {
    crate::machine::find(Path::new(msb), name)
        .unwrap_or_else(|e| panic!("finding {name}'s machine: {e}"))
        .into_iter()
        .map(|p| p.pid)
        .collect()
}

/// Every machine of VM NAME (this test's own) killed (`SIGKILL`) through the crate's checked signal: only while it is still
/// that machine, its start time read before and after.
fn end_machines(msb: &str, name: &str) {
    if let Ok(found) = crate::machine::find(Path::new(msb), name) {
        for p in found {
            let _ = crate::machine::signal(Path::new(msb), name, p, rustix::process::Signal::KILL);
        }
    }
}

/// SIGKILL to PID, the supervisor of RUN's helpers this test's own `run` started: only while it is still the built
/// pot-msb running `supervise RUN/msb`, its start time the same before and after, and never a pid `Target` refuses.
fn kill_supervisor(pid: i32, run: &Path) {
    use crate::procs::{Read, Target};
    let Ok(Read::Facts(before)) = crate::procs::facts(pid) else {
        return;
    };
    let bin = fs::canonicalize(BIN).unwrap();
    if crate::procs::exe(pid).as_deref() != Some(bin.as_path()) {
        return;
    }
    let want = format!("supervise\0{}", run.join("msb").display());
    let ok = crate::procs::args(pid)
        .ok()
        .flatten()
        .is_some_and(|a| String::from_utf8_lossy(&a).contains(&want));
    let same = matches!(crate::procs::facts(pid), Ok(Read::Facts(after)) if after.start == before.start);
    if ok && same {
        let t = Target::new(pid).unwrap();
        let _ = crate::procs::kill(t, rustix::process::Signal::KILL);
    }
}

/// The caller's processes (`ps -axo pid=,args=` lines) whose arguments F accepts; never this test process. Only
/// listed, for the tests' checks: nothing found here is signalled.
fn procs_matching(f: impl Fn(&str) -> bool) -> Vec<i32> {
    let me = std::process::id();
    let out = Command::new("/bin/ps")
        .args(["-x", "-ww", "-o", "pid=,args="])
        .env_clear()
        .output()
        .unwrap();
    String::from_utf8_lossy(&out.stdout)
        .lines()
        .filter_map(|l| {
            let l = l.trim_start();
            let (pid, args) = l.split_once(' ')?;
            let pid: i32 = pid.parse().ok()?;
            (pid > 1 && u32::try_from(pid).ok()? != me && f(args)).then_some(pid)
        })
        .collect()
}

fn spawn(w: &World) -> Child {
    w.pot("run")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap()
}

// ---------------------------------------------------------------------------------------------------------------

/// The clone round trip on macOS: the seed at the workspace's path, a commit collected back as a bundle and staged by
/// core's msblook at `after`, the uncommitted file discarded; the guest's own kernel; the short links made at prepare
/// and removed by cleanup with the profile; no machine left; no guest launcher (a start note).
#[test]
fn macos_the_clone_round_trip() {
    let Some(s) = mac() else { return };
    let script = format!(
        "set -e; pwd; echo vm > made.txt; git add made.txt; {COMMIT} commit -q -m 'vm: made'; \
         echo left > uncommitted.txt; uname -r; command -v git; test ! -e /run/pot/launcher && echo no-launcher"
    );
    let w = World::new(s, "mac-round-trip", &script, &Opts::default());
    let (h, v) = w.links(s);
    assert_eq!(fs::read_link(&h).unwrap(), w.run.join("msb/home"));
    assert!(
        v.symlink_metadata().is_err(),
        "an offline run has no routes' link"
    );
    assert!(h.as_os_str().len() <= 51, "{}", h.display());
    let sb = fs::metadata(w.run.join("msb/msb.sb")).unwrap();
    assert_eq!(sb.mode() & 0o777, 0o600);
    let argv = String::from_utf8_lossy(&fs::read(w.run.join("msb/create.argv")).unwrap()).replace('\0', " ");
    let launch: serde_json::Value =
        serde_json::from_str(&fs::read_to_string(w.run.join("launch.json")).unwrap()).unwrap();
    let store = launch["guestStore"].as_str().unwrap();
    assert!(argv.contains(&format!("-v {store}:/nix/store:ro")), "{argv}");
    assert!(
        launch["notes"].to_string().contains("puts no pot in the VM"),
        "{launch}"
    );
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    let out = String::from_utf8_lossy(&o.stdout).into_owned();
    let got: Vec<&str> = out.lines().collect();
    assert_eq!(
        got.first().copied(),
        Some(w.top.join("src").to_str().unwrap()),
        "{out}"
    );
    assert!(got.contains(&"6.12.118"), "{out}");
    assert!(
        got.contains(&format!("{}/bin/git", linux(s, "-git-minimal-")).as_str()),
        "{out}"
    );
    assert!(got.contains(&"no-launcher"), "{out}");
    let c = w.collect();
    assert_eq!(c["kernel"], "6.12.118", "{c}");
    assert_eq!(c["vm"], "collected", "{c}");
    assert_eq!(c["items"]["top.bundle"], "ok", "{c}");
    w.gone(s);
    let ev = w.after();
    assert_eq!(ev["ev"], "after", "{ev}");
    assert_eq!(ev["commits"].as_array().map(Vec::len), Some(1), "{ev}");
    assert_eq!(ev["uncommitted"], 1, "{ev}");
    assert!(w.run.join("msb/look/staged").is_file());
    let log = git_at(
        &cfg(s, "git"),
        &w.run.join("staging/top.git"),
        &["log", "-1", "--format=%s", "refs/pot/head"],
    );
    assert_eq!(log, "vm: made");
    assert!(
        !w.top.join("src/made.txt").exists(),
        "the VM wrote the host's workspace"
    );
    let o = w.output("cleanup");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    assert!(h.symlink_metadata().is_err(), "cleanup left {}", h.display());
    assert!(w.run.join("msb/msb.sb").symlink_metadata().is_err());
    assert!(w.run.join("msb/home").symlink_metadata().is_err());
}

/// The network through pot's proxy only: an allowed host reached, one not allowed refused (403, in denials), no DNS
/// or direct egress from the guest, the host's loopback refused by the proxy; the helpers ended with `run` (their
/// session gone, its record removed).
#[test]
fn macos_the_network_goes_through_pots_proxy_only() {
    let Some(s) = mac() else { return };
    let host_lo = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    host_lo.set_nonblocking(true).unwrap();
    let port = host_lo.local_addr().unwrap().port();
    let script = format!(
        r#"c=curl
$c -sS -o /dev/null --max-time 20 -w 'allowed=%{{http_code}}\n' https://example.com/
$c -sS -o /dev/null --max-time 20 -w 'denied=%{{http_connect}}\n' https://example.org/ 2>/dev/null
$c --noproxy '*' -sS -o /dev/null --max-time 5 https://example.com/ 2>/dev/null; echo "dns=$?"
$c --noproxy '*' -sS -o /dev/null --max-time 5 https://1.1.1.1/ 2>/dev/null; echo "directip=$?"
$c --noproxy '' -sS -o /dev/null --max-time 5 -w 'loopback=%{{http_code}}\n' http://localhost:{port}/
echo "proxy=$HTTPS_PROXY"
"#
    );
    let w = World::new(
        s,
        "mac-net",
        &script,
        &Opts {
            net: vec!["example.com:443".into(), format!("localhost:{port}")],
            ..Opts::default()
        },
    );
    let (_, v) = w.links(s);
    assert_eq!(fs::read_link(&v).unwrap(), w.run.join("msb/vsock"));
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    let said = String::from_utf8_lossy(&o.stdout).into_owned();
    let got: Vec<&str> = said.lines().collect();
    assert!(got.contains(&"allowed=200"), "{}", lines(&o));
    assert!(got.contains(&"denied=403"), "{said}");
    assert_eq!(values(&got, "dns="), ["6"], "the guest resolved a name: {said}");
    let d = values(&got, "directip=");
    assert!(d.len() == 1 && d[0] != "0", "{said}");
    assert!(got.contains(&"loopback=403"), "{said}");
    assert!(got.contains(&"proxy=http://127.0.0.1:3128"), "{said}");
    assert!(
        host_lo
            .accept()
            .is_err_and(|e| e.kind() == std::io::ErrorKind::WouldBlock),
        "the host's loopback listener was reached"
    );
    let log = fs::read_to_string(w.run.join("proxy.log")).unwrap();
    assert!(
        log.contains("ALLOW example.com:443") && log.contains("DENY example.org:443"),
        "{log}"
    );
    assert!(
        !w.run.join("msb/helpers-session").exists(),
        "the helpers' session record outlived run"
    );
    let rd = w.run.display().to_string();
    assert_eq!(
        procs_matching(|a| a.contains(&rd)),
        Vec::<i32>::new(),
        "a helper outlived the run"
    );
    w.gone(s);
    let ev = w.after();
    assert_eq!(
        ev["denials"],
        serde_json::json!([{ "host": "example.org:443", "count": 1 }]),
        "{ev}"
    );
    let o = w.output("cleanup");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    assert!(v.symlink_metadata().is_err(), "cleanup left {}", v.display());
}

/// Another run's proxy is unreachable: A, networked, reaches its own proxy over `AF_VSOCK`; B, offline, has no vsock
/// device, and its CONNECT never reaches A's proxy.log.
#[test]
fn macos_a_vm_cannot_reach_another_runs_proxy() {
    let Some(s) = mac() else { return };
    let socat = cfg(s, "socat");
    let connect = |m: &str| {
        format!(
            "printf 'CONNECT {m}.example:443 HTTP/1.1\\r\\nHost: {m}.example:443\\r\\n\\r\\n' | {socat} -t 2 - VSOCK-CONNECT:2:3128"
        )
    };
    let a_script = format!(
        "echo \"a=$({} 2>/dev/null | head -1)\"\necho ready\nsleep 300\n",
        connect("a-marker")
    );
    let b_script = format!(
        "for p in 3128 3129 3130 3131; do e=$({socat} -u /dev/null VSOCK-CONNECT:2:$p 2>&1); echo \"vsock$p=$?\"; done\n\
         {} >/dev/null 2>&1; echo \"marker=$?\"\n",
        connect("b-marker")
    );
    let a = World::new(
        s,
        "mac-two-a",
        &a_script,
        &Opts {
            net: vec!["example.com:443".into()],
            ..Opts::default()
        },
    );
    let b = World::new(s, "mac-two-b", &b_script, &Opts::default());
    let mut ca = spawn(&a);
    let rx = stdout_lines(&mut ca);
    let seen = until_line(&rx, "ready");
    assert!(seen.iter().any(|l| l.starts_with("a=HTTP/1.1 403")), "{seen:?}");
    let ob = b.output("run");
    assert_eq!(ob.status.code(), Some(0), "{}", lines(&ob));
    let said = String::from_utf8_lossy(&ob.stdout).into_owned();
    let got: Vec<&str> = said.lines().collect();
    for k in ["vsock3128=", "vsock3129=", "vsock3130=", "vsock3131=", "marker="] {
        let v = values(&got, k);
        assert!(v.len() == 1 && v[0] != "0", "B reached {k}: {said}");
    }
    let log = fs::read_to_string(a.run.join("proxy.log")).unwrap();
    assert!(log.contains("DENY a-marker.example:443"), "{log}");
    assert!(!log.contains("b-marker"), "B's request reached A's proxy: {log}");
    signal(&ca, "-TERM");
    assert_eq!(wait(&mut ca, Duration::from_secs(90)), 143);
    a.gone(s);
    b.gone(s);
}

/// A killed `run` (SIGKILL) is recovered by `after`: its supervisor ends the helpers' session and the msb clients it
/// registered once `run` is gone, and exits (until then `after` sees 75); `after` collects the commit from the VM
/// still running, stops and removes it; cleanup then exits 0.
#[test]
fn macos_after_recovers_a_killed_run() {
    let Some(s) = mac() else { return };
    let script =
        format!("echo x > k.txt; git add k.txt; {COMMIT} commit -q -m killed; echo ready; sleep 300");
    let w = World::new(
        s,
        "mac-killed",
        &script,
        &Opts {
            net: vec!["example.com:443".into()],
            ..Opts::default()
        },
    );
    let mut c = spawn(&w);
    let rx = stdout_lines(&mut c);
    until_line(&rx, "ready");
    let rd = w.run.display().to_string();
    assert!(
        !procs_matching(|a| a.contains(&rd)).is_empty(),
        "no helper of the run's runs"
    );
    signal(&c, "-KILL");
    let _ = c.wait();
    // the supervisor tears the session down on its channel's end, and exits
    wait_until("the helpers gone", Duration::from_secs(30), || {
        procs_matching(|a| a.contains(&rd)).is_empty()
    });
    wait_until("the supervisor gone", Duration::from_secs(30), || {
        procs_matching(|a| a.contains(" supervise ") && a.contains(&rd)).is_empty()
    });
    assert!(!machines(&s.msb, &w.name).is_empty(), "the VM went with run");
    let ev = w.after();
    assert_eq!(ev["commits"].as_array().map(Vec::len), Some(1), "{ev}");
    assert_eq!(w.collect()["items"]["top.bundle"], "ok");
    w.gone(s);
    let o = w.output("cleanup");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
}

/// A supervisor killed with SIGKILL leaves its helpers in their session; `cleanup` ends that session from its record
/// (every member started after the supervisor, the same boot): the helpers are gone and the record removed, while
/// the VM's disk, whose commits no `after` collected yet, is kept (exit 1); `after` recovers it, and cleanup exits 0.
#[test]
fn macos_cleanup_ends_a_recorded_session() {
    let Some(s) = mac() else { return };
    let w = World::new(
        s,
        "mac-recorded",
        "echo ready; sleep 300",
        &Opts {
            net: vec!["example.com:443".into()],
            ..Opts::default()
        },
    );
    let mut c = spawn(&w);
    let rx = stdout_lines(&mut c);
    until_line(&rx, "ready");
    let rd = w.run.display().to_string();
    let sup = procs_matching(|a| a.contains(" supervise ") && a.contains(&rd));
    assert_eq!(sup.len(), 1, "{sup:?}");
    let record = fs::read_to_string(w.run.join("msb/helpers-session")).unwrap();
    assert!(record.starts_with(&format!("session {} ", sup[0])), "{record}");
    // this test's own: the run's supervisor, then the run
    kill_supervisor(sup[0], &w.run);
    signal(&c, "-KILL");
    let _ = c.wait();
    let helpers = procs_matching(|a| a.contains(&rd) && !a.contains(" supervise "));
    assert!(
        !helpers.is_empty(),
        "the helpers did not outlive their supervisor"
    );
    // the command's msb client outlived both (its supervisor gone, nothing registered it any more)
    let clients = |w: &World| crate::machine::clients(Path::new(&w.msb), &w.name).unwrap();
    assert!(
        !clients(&w).is_empty(),
        "no msb client of the VM outlived its run"
    );
    // cleanup ends the session first, then, once msb stopped the VM, the VM's msb clients (review round 1, M2); the
    // VM's disk, whose commits after has not collected, it keeps
    let o = w.output("cleanup");
    assert_eq!(o.status.code(), Some(1), "{}", lines(&o));
    let said = String::from_utf8_lossy(&o.stderr);
    assert!(
        said.contains("the VM's disk holds commits pot could not collect"),
        "{said}"
    );
    assert!(!said.contains("helpers"), "{said}");
    assert!(!w.run.join("msb/helpers-session").exists());
    assert_eq!(clients(&w), vec![], "cleanup left an msb client of the VM");
    assert_eq!(
        procs_matching(|a| a.contains(&rd)),
        Vec::<i32>::new(),
        "cleanup left a helper"
    );
    // after recovers the VM; cleanup then removes everything
    let ev = w.after();
    assert_eq!(ev["ev"], "after", "{ev}");
    let o = w.output("cleanup");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    w.gone(s);
}

/// Seatbelt takes IP away from msb's VMM: a VM created without `--no-net` (create.argv changed by hand) still can't
/// reach an address or resolve a name, for its VMM runs under the profile.
#[test]
fn macos_the_vmm_has_no_ip_under_seatbelt() {
    let Some(s) = mac() else { return };
    let script = "curl --noproxy '*' -sS -o /dev/null --max-time 5 https://1.1.1.1/ 2>/dev/null; echo \"ip=$?\"\n\
                  curl --noproxy '*' -sS -o /dev/null --max-time 5 https://example.com/ 2>/dev/null; echo \"name=$?\"";
    let w = World::new(s, "mac-seatbelt-ip", script, &Opts::default());
    let path = w.run.join("msb/create.argv");
    let argv = fs::read(&path).unwrap();
    let words: Vec<&[u8]> = argv.strip_suffix(&[0]).unwrap().split(|b| *b == 0).collect();
    assert!(words.contains(&&b"--no-net"[..]));
    let mut changed = Vec::new();
    for word in words.into_iter().filter(|w| *w != b"--no-net") {
        changed.extend_from_slice(word);
        changed.push(0);
    }
    fs::write(&path, changed).unwrap();
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    let said = String::from_utf8_lossy(&o.stdout).into_owned();
    let got: Vec<&str> = said.lines().collect();
    for k in ["ip=", "name="] {
        let v = values(&got, k);
        assert!(
            v.len() == 1 && v[0] != "0",
            "the guest reached the network with {k}: {said}"
        );
    }
    w.gone(s);
}

/// The short folder: too long for msb's sockets, prepare refuses with the exact text; writable by others, or a link,
/// prepare refuses before any VM.
#[test]
fn macos_the_short_folder_is_checked() {
    let Some(s) = mac() else { return };
    let long = format!("/private/tmp/{}", "l".repeat(30));
    let w = World::new(
        s,
        "mac-short-long",
        "true",
        &Opts {
            config: vec![("shortDir", long.clone().into())],
            refused: true,
            ..Opts::default()
        },
    );
    assert!(
        w.refused.contains(&format!(
            "the msb backend's short folder ({long}/00000000) is too long for macOS's socket paths (52 bytes; 51 at \
             most): set programs.pot.stateDir shorter"
        )),
        "{}",
        w.refused
    );
    // a short folder others can write to: this test's own, made here
    let open = PathBuf::from(format!("{}-open", s.short.display()));
    let _ = fs::create_dir(&open);
    let perms = std::os::unix::fs::PermissionsExt::from_mode(0o777);
    fs::set_permissions(&open, perms).unwrap();
    let w = World::new(
        s,
        "mac-short-open",
        "true",
        &Opts {
            config: vec![("shortDir", open.display().to_string().into())],
            refused: true,
            ..Opts::default()
        },
    );
    assert!(w.refused.contains("is writable by others"), "{}", w.refused);
    let _ = fs::remove_dir(&open);
}

/// Refused on macOS before any VM (lead decisions 2 and 9; composition): the nix binding, and a package not in the
/// run's Linux store (a darwin build), named with its source.
#[test]
fn macos_nix_and_a_darwin_package_are_refused() {
    let Some(s) = mac() else { return };
    let w = World::new(
        s,
        "mac-nix",
        "true",
        &Opts {
            caps: vec!["nix"],
            refused: true,
            ..Opts::default()
        },
    );
    assert!(
        w.refused
            .contains("a nix binding (the msb backend on macOS has no nix relay)"),
        "{}",
        w.refused
    );
    // msb's own darwin package: no standard package's, so no Linux build of it
    let top: PathBuf = Path::new(&s.msb).components().take(4).collect();
    let w = World::new(
        s,
        "mac-package",
        "true",
        &Opts {
            outside: vec![top.display().to_string()],
            refused: true,
            ..Opts::default()
        },
    );
    assert!(
        w.refused.contains(&format!(
            "a package built for macOS ({}, from the root's standard): not in the run's Linux store (the msb \
             backend on macOS runs packages built for aarch64-linux only)",
            top.display()
        )),
        "{}",
        w.refused
    );
}

/// Composition: a package outside the standard set (pkgsLinux's hello, as `--package hello` gives it) runs in the
/// guest from the run's own store, which holds exactly the run's closure: no regular file anywhere in it is Mach-O.
#[test]
fn macos_a_package_runs_from_the_runs_own_store() {
    let Some(s) = mac() else { return };
    let hello = s.guest["hello"].as_str().unwrap().to_string();
    let w = World::new(
        s,
        "mac-package-runs",
        "hello; command -v hello",
        &Opts {
            packages: vec![hello.clone()],
            ..Opts::default()
        },
    );
    let launch: serde_json::Value =
        serde_json::from_str(&fs::read_to_string(w.run.join("launch.json")).unwrap()).unwrap();
    let store = PathBuf::from(launch["guestStore"].as_str().unwrap());
    let top = hello.trim_start_matches("/nix/store/");
    assert!(store.join(top).is_dir(), "{top} is not in the run's store");
    // no Mach-O file anywhere in it (as tests/run.sh's no_macho), and programs at least
    let (files, programs) = no_macho(&store);
    assert!(files > 0 && programs > 0, "no program in the run's store");
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    let out = String::from_utf8_lossy(&o.stdout).into_owned();
    assert!(out.contains("Hello, world!"), "{out}");
    assert!(out.contains(&format!("{hello}/bin/hello")), "{out}");
    w.gone(s);
}

/// A test's check of a run's guest store (tests/run.sh's `no_macho`): every regular file under STORE (links skipped,
/// never followed) is read for its first 8 bytes, and none is Mach-O: 32- or 64-bit magic in either byte order
/// (feedface, feedfacf, cefaedfe, cffaedfe), or universal (cafebabe, cafebabf) then a count of architectures below 20,
/// as file(1) tells it from a Java class file's cafebabe and version (45 or more). Returns the files read and those in
/// a `bin/` folder.
fn no_macho(store: &Path) -> (usize, usize) {
    const THIN: [[u8; 4]; 4] = [
        [0xfe, 0xed, 0xfa, 0xce],
        [0xfe, 0xed, 0xfa, 0xcf],
        [0xce, 0xfa, 0xed, 0xfe],
        [0xcf, 0xfa, 0xed, 0xfe],
    ];
    const FAT: [[u8; 4]; 2] = [[0xca, 0xfe, 0xba, 0xbe], [0xca, 0xfe, 0xba, 0xbf]];
    let (mut files, mut programs) = (0, 0);
    let mut dirs = vec![store.to_path_buf()];
    while let Some(d) = dirs.pop() {
        for e in fs::read_dir(&d).unwrap().flatten() {
            let t = e.file_type().unwrap();
            if t.is_dir() {
                dirs.push(e.path());
            } else if t.is_file() {
                let mut head = Vec::with_capacity(8);
                std::io::Read::read_to_end(
                    &mut std::io::Read::take(fs::File::open(e.path()).unwrap(), 8),
                    &mut head,
                )
                .unwrap();
                let magic: Option<[u8; 4]> = head.get(..4).map(|m| m.try_into().unwrap());
                let thin = magic.is_some_and(|m| THIN.contains(&m));
                let fat = magic.is_some_and(|m| FAT.contains(&m))
                    && head.len() == 8
                    && u32::from_be_bytes(head[4..8].try_into().unwrap()) < 20;
                assert!(
                    !thin && !fat,
                    "a Mach-O file in the run's store: {}",
                    e.path().display()
                );
                files += 1;
                if d.file_name().is_some_and(|n| n == "bin") {
                    programs += 1;
                }
            }
        }
    }
    (files, programs)
}
