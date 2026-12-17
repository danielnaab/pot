//! `run`, `after` and `cleanup` on real run folders, in real microVMs (design §7, "A, tests/vm.rs").
//!
//! They boot VMs, so they run only when asked: `POT_TEST_MSB` names an msb program (the pinned one, nix/msb.nix) and
//! `/dev/kvm` opens read-write. Elsewhere (the flake's sandbox) they pass without running, and say so.
//!
//! The rest of the backend's config is the nix side's own: mkRoot's msb config (nix/root.nix), built once with
//! `nix build` from this checkout (the guest image, the store paths and their closures, bubblewrap), with its `msb`
//! the one `POT_TEST_MSB` names. The clone is pot's own (`clones.make_clone`), as core makes it before `prepare`;
//! policy.json is policy-1's dispatch-clone fixture made this backend's, offline, with real store paths; a network
//! case adds network items and curl's closure, a relays case bindings with fake host programs (ssh, workmux) and the
//! host's nix.

use std::fs;
use std::io::{BufRead as _, BufReader, Read as _, Write as _};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Output, Stdio};
use std::sync::OnceLock;
use std::time::{Duration, Instant};

const BIN: &str = env!("CARGO_BIN_EXE_pot-msb");

// macOS (Apple silicon): its own VM tests, gated on Hypervisor.framework and POT_TEST_MSB; the tests below are
// Linux's, gated on /dev/kvm, and skip there
#[cfg(target_os = "macos")]
#[path = "vm/macos.rs"]
mod macos;
// the backend's own process logic, for the macOS tests' checked signals (review round 1, M1): never a kill by ps text
#[cfg(target_os = "macos")]
#[allow(dead_code)]
#[path = "../src/lifecycle.rs"]
mod lifecycle;
#[cfg(target_os = "macos")]
#[allow(dead_code)]
#[path = "../src/machine.rs"]
mod machine;
#[cfg(target_os = "macos")]
#[allow(dead_code)]
#[path = "../src/procs.rs"]
mod procs;
#[cfg(target_os = "macos")]
#[allow(dead_code)]
#[path = "../src/vsock.rs"]
mod vsock;

/// mkRoot's msb config for a root offering the msb backend (what `tests/run.sh msb` builds): pot-msb itself is the
/// cargo build's, so the root's own backend program is never built (`msbFor` names coreutils, unused). Beside it the
/// root's own `pot` (its launcher in the guest), a kit bundle with one command, `nk` (a wrapper's manifest), and curl
/// (the network cases' client in the guest).
const CONFIG_NIX: &str = r#"{ pot }:
let
  nixpkgs = (builtins.getFlake pot).inputs.nixpkgs;
  pkgs = nixpkgs.legacyPackages.x86_64-linux;
  lib = nixpkgs.lib;
  potSrc = builtins.path { path = pot + "/core"; name = "pot"; filter = p: _: lib.hasSuffix ".py" p; };
  unused = pkgs: pkgs.coreutils;
  mkRoot = import (pot + "/nix/root.nix") { inherit potSrc; containerFor = unused; msbFor = unused; };
  root = mkRoot { inherit pkgs; name = "vmtest"; msb = { cpus = 1; memory = "1G"; disk = "2G"; };
    contexts.vm = { extends = "dispatch"; backend = "msb"; network = "none"; }; };
  kit = pkgs.runCommand "pot-msb-test-kit" { } ''
    mkdir -p $out/commands
    echo '{"version":1,"command":"nk","kit":"self"}' > $out/commands/nk.json
    echo '{"self":{"commands":{"nk":{}}}}' > $out/kit.json
  '';
in pkgs.linkFarm "pot-msb-vmtest" [ { name = "backend"; path = root.passthru.msbBackend; }
  { name = "pot"; path = root; } { name = "kit"; path = kit; } { name = "curl"; path = lib.getBin pkgs.curl; } ]"#;

struct Setup {
    /// The config, `msb` and `msbClosure` the tested msb's.
    config: serde_json::Value,
    msb: String,
    dir: PathBuf,
    /// The root's pot (its folder of bin/pot) and the test kit's bundle.
    pot: String,
    kit: String,
    /// curl's store path (its bin output).
    curl: String,
}

static SETUP: OnceLock<Option<Setup>> = OnceLock::new();

fn repo() -> PathBuf {
    fs::canonicalize(Path::new(env!("CARGO_MANIFEST_DIR")).join("../..")).unwrap()
}

/// The VMs' config, or None (and why, said once per test) when no VM may boot here.
fn setup() -> Option<&'static Setup> {
    let s = SETUP.get_or_init(|| {
        let msb = std::env::var("POT_TEST_MSB").ok()?;
        if fs::OpenOptions::new()
            .read(true)
            .write(true)
            .open("/dev/kvm")
            .is_err()
        {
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
        let wrapper = farm.join("backend/bin/pot-backend-msb");
        let pot = fs::canonicalize(farm.join("pot")).unwrap().display().to_string();
        let kit = fs::canonicalize(farm.join("kit")).unwrap().display().to_string();
        let curl = fs::canonicalize(farm.join("curl")).unwrap().display().to_string();
        let text = fs::read_to_string(&wrapper).unwrap();
        let path = text
            .split_whitespace()
            .skip_while(|w| *w != "--config")
            .nth(1)
            .unwrap();
        let mut config: serde_json::Value = serde_json::from_str(&fs::read_to_string(path).unwrap()).unwrap();
        let dir = Path::new(env!("CARGO_TARGET_TMPDIR")).join("vm");
        fs::create_dir_all(&dir).unwrap();
        if config["msb"] != msb.as_str() {
            // the tested msb, with its own closure bound into its bubblewrap
            let top: PathBuf = Path::new(&msb).components().take(4).collect();
            let closure = Command::new("nix-store").arg("-qR").arg(&top).output().unwrap();
            assert!(closure.status.success(), "nix-store -qR {}", top.display());
            fs::write(dir.join("msb-closure"), closure.stdout).unwrap();
            config["msb"] = msb.clone().into();
            config["msbClosure"] = dir.join("msb-closure").display().to_string().into();
        }
        Some(Setup {
            config,
            msb,
            dir,
            pot,
            kit,
            curl,
        })
    });
    if s.is_none() {
        eprintln!("skipped: POT_TEST_MSB names no msb, or /dev/kvm can't be opened read-write: no VM booted");
    }
    s.as_ref()
}

fn cfg(s: &Setup, key: &str) -> String {
    s.config[key]
        .as_str()
        .unwrap_or_else(|| panic!("the config has no {key}"))
        .to_string()
}

/// The store path a program is in.
fn top_of(p: &str) -> String {
    Path::new(p)
        .components()
        .take(4)
        .collect::<PathBuf>()
        .display()
        .to_string()
}

fn git(s: &Setup, dir: &Path, args: &[&str]) -> String {
    git_at(&cfg(s, "git"), dir, args)
}

/// GIT ARGS in DIR, as a test's user (no config of the caller's); its stdout, trimmed.
fn git_at(git: &str, dir: &Path, args: &[&str]) -> String {
    let out = Command::new(git)
        .arg("-C")
        .arg(dir)
        .args([
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@e",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "protocol.file.allow=always",
        ])
        .args(args)
        .env_clear()
        .env("HOME", dir)
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .stdin(Stdio::null())
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "git {args:?}: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8(out.stdout).unwrap().trim().to_string()
}

/// What a test changes: the config's limits, a scion.
#[derive(Default)]
struct Opts {
    scion: bool,
    config: Vec<(&'static str, &'static str)>,
    /// The root's pot as the run's launcher, with its closure; a children row for the test kit's `nk` (a sibling);
    /// and the run's explain.txt.
    pot: bool,
    /// The source's origin URL, which pot's clone records.
    origin: Option<&'static str>,
    /// Network items in effect (`host:port`), `private-proxy` proved: the run goes through pot's proxy, with curl's
    /// closure in its store.
    net: Vec<String>,
    /// Bindings, of `status.relay`, `git.fetch` and `nix`, as the container's relay tests give them: launch.json's
    /// hostTools a fake ssh and workmux ([`host_tools`]) and the host's nix, its pane `%7`; with nix, closure-store
    /// not proved (core drops it).
    caps: Vec<&'static str>,
    /// socat's closure in the run's store (an offline run that tries vsock itself).
    socat: bool,
}

/// A run folder whose command is SCRIPT (bash -c, in the workspace), prepared, and the guard that removes its VM.
struct World {
    top: PathBuf,
    src: PathBuf,
    run: PathBuf,
    config: PathBuf,
    name: String,
    msb: String,
}

impl World {
    #[allow(clippy::too_many_lines)] // the run folder as core leaves it for prepare, in order
    fn new(s: &Setup, test: &str, script: &str, opts: &Opts) -> World {
        let top = s.dir.join(test);
        if top.exists() {
            assert!(top.starts_with(Path::new(env!("CARGO_TARGET_TMPDIR"))));
            let prefix = format!("pot-{}-", run_id(test));
            kill_machines(&prefix);
            for pid in holders(&prefix) {
                let _ = Command::new("kill").args(["-KILL", &pid.to_string()]).status();
            }
            fs::remove_dir_all(&top).unwrap();
        }
        let (src, run) = (top.join("src"), top.join("run"));
        fs::create_dir_all(&run).unwrap();
        fs::create_dir_all(top.join("home")).unwrap();
        let run = fs::canonicalize(&run).unwrap();
        let mut config = s.config.clone();
        for (k, v) in &opts.config {
            config[*k] = (*v).into();
        }
        let config_path = top.join("config.json");
        fs::write(&config_path, config.to_string()).unwrap();
        // the source repository: a protected file (flake.nix, a pin), and with a scion, a submodule
        fs::create_dir_all(&src).unwrap();
        git(s, &src, &["init", "-q", "-b", "main"]);
        fs::write(src.join("README.md"), "# vm\n").unwrap();
        fs::write(src.join("flake.nix"), "{ }\n").unwrap();
        if opts.scion {
            let sub = top.join("sub");
            fs::create_dir_all(&sub).unwrap();
            git(s, &sub, &["init", "-q", "-b", "main"]);
            git(s, &sub, &["commit", "-q", "--allow-empty", "-m", "sub: init"]);
            git(
                s,
                &src,
                &["submodule", "--quiet", "add", sub.to_str().unwrap(), "scions/sub"],
            );
        }
        git(s, &src, &["add", "-A"]);
        git(s, &src, &["commit", "-q", "-m", "init"]);
        let base = git(s, &src, &["rev-parse", "HEAD"]);
        // pot's clone, by pot's own code (core's clones.make_clone, as before prepare)
        let id = run_id(test);
        let made = Command::new(cfg(s, "python"))
            .args(["-I", "-S", "-c"])
            .arg(
                "import json, sys; sys.path.insert(0, sys.argv[1]); import clones; \
                 g, top, dest, base, rid, origin = sys.argv[2:]; \
                 print(json.dumps(clones.make_clone(g, top, top + '/.git', origin or None, dest, base, None, rid, None)))",
            )
            .arg(repo().join("core"))
            .arg(cfg(s, "git"))
            .arg(&src)
            .arg(run.join("clone"))
            .arg(&base)
            .arg(&id)
            .arg(opts.origin.unwrap_or(""))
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
        assert_eq!(
            clone["scions"].as_array().unwrap().len(),
            usize::from(opts.scion),
            "{clone}"
        );
        // policy-1's dispatch clone, this backend's: offline, the packages real store paths, no children or grants
        let mut p: serde_json::Value = serde_json::from_str(
            &fs::read_to_string(repo().join("contracts/fixtures/policy-1/dispatch-clone.json")).unwrap(),
        )
        .unwrap();
        let w = src.display().to_string();
        p["run"] = id.clone().into();
        p["backend"]["name"] = "msb".into();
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
        let package = |prog: &str| {
            serde_json::json!({ "kind": "package", "value": top_of(&cfg(s, prog)), "class": "see",
                "sources": [{ "root": "standard" }], "effective": true })
        };
        p["items"] = serde_json::json!([package("shell"), package("env"), package("git")]);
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
        if opts.caps.contains(&"nix") {
            p["backend"]["proved"]
                .as_array_mut()
                .unwrap()
                .retain(|g| g != "closure-store");
        }
        let (uid, gid) = (id_of("Uid:"), id_of("Gid:"));
        let mut l = serde_json::json!({
            "argv": [cfg(s, "shell"), "-c", script], "cwd": w, "home": top.join("home"),
            "user": "u", "group": "g", "uid": uid, "gid": gid, "closure": [],
            "clone": clone
        });
        if !opts.caps.is_empty() {
            l["hostTools"] = host_tools(s, &top, &opts.caps);
            l["pane"] = "%7".into();
        }
        let mut roots: Vec<String> = vec![];
        if opts.pot {
            roots.extend([s.pot.clone(), s.kit.clone()]);
        }
        if !opts.net.is_empty() {
            roots.push(s.curl.clone());
        }
        if opts.socat {
            roots.push(top_of(&cfg(s, "socat")));
        }
        if !roots.is_empty() {
            let closure = Command::new("nix-store")
                .arg("-qR")
                .args(&roots)
                .output()
                .unwrap();
            assert!(closure.status.success(), "nix-store -qR {roots:?}");
            l["closure"] = String::from_utf8(closure.stdout)
                .unwrap()
                .lines()
                .collect::<Vec<_>>()
                .into();
        }
        if opts.pot {
            // the fixture's sibling row, for the test kit's command
            let fixture: serde_json::Value = serde_json::from_str(
                &fs::read_to_string(repo().join("contracts/fixtures/policy-1/dispatch-clone.json")).unwrap(),
            )
            .unwrap();
            let mut row = fixture["children"]
                .as_object()
                .unwrap()
                .values()
                .find(|r| r["how"] == "sibling")
                .unwrap()
                .clone();
            row["slot"] = "self".into();
            row["command"] = "nk".into();
            p["children"] = serde_json::json!({ "self:nk": row });
            fs::write(run.join("explain.txt"), "explain: the run's own text\n").unwrap();
            l["potBin"] = format!("{}/bin", s.pot).into();
        }
        fs::write(run.join("policy.json"), p.to_string()).unwrap();
        fs::write(run.join("launch.json"), l.to_string()).unwrap();
        let mut world = World {
            top,
            src,
            run,
            config: config_path,
            name: String::new(),
            msb: s.msb.clone(),
        };
        let out = world.pot("prepare").output().unwrap();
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

    /// `pot-msb VERB RUNDIR`, its environment PATH and HOME only (a run passes nothing of the caller's on).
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

    fn look(&self, name: &str) -> PathBuf {
        self.run.join("msb/look").join(name)
    }

    fn collect(&self) -> serde_json::Value {
        serde_json::from_str(&fs::read_to_string(self.look("collect.json")).unwrap()).unwrap()
    }

    /// The after event (`pot-msb after`, core's msblook staging the bundles).
    fn after(&self) -> serde_json::Value {
        let out = self.output("after");
        assert!(
            out.status.success(),
            "after: {}",
            String::from_utf8_lossy(&out.stderr)
        );
        serde_json::from_slice(&out.stdout).unwrap()
    }

    /// What msb lists of this run's VM (its own msb home, read directly).
    fn listed(&self, s: &Setup) -> bool {
        let home = self.run.join("msb/home");
        if !home.is_dir() {
            return false;
        }
        let out = Command::new(&s.msb)
            .args(["ls", "--format", "json"])
            .env_clear()
            .env("MSB_HOME", &home)
            .env("HOME", &home)
            .output()
            .unwrap();
        String::from_utf8_lossy(&out.stdout).contains(&self.name)
    }

    fn gone(&self, s: &Setup) {
        assert!(
            machines(&self.name).is_empty(),
            "an msb machine of {} is left",
            self.name
        );
        assert!(
            holders(&self.name).is_empty(),
            "the holder of {} is left",
            self.name
        );
        assert!(!self.listed(s), "msb still lists {}", self.name);
    }
}

impl Drop for World {
    /// No VM outlives its test: cleanup, then any machine of its name killed.
    fn drop(&mut self) {
        if self.name.is_empty() {
            return;
        }
        let _ = self.output("cleanup");
        kill_machines(&self.name);
        for pid in holders(&self.name) {
            let _ = Command::new("kill").args(["-KILL", &pid.to_string()]).status();
        }
        // a disk cleanup kept (its commits uncollected): removed with the test's own msb, in the run's msb home
        let home = self.run.join("msb/home");
        if home.is_dir() {
            let _ = Command::new(&self.msb)
                .args(["remove", "-f", &self.name])
                .env_clear()
                .env("MSB_HOME", &home)
                .env("HOME", &home)
                .output();
        }
    }
}

/// A run id per test: four hex digits of its name, so a test's leftovers are found again by name.
fn run_id(test: &str) -> String {
    let h = test
        .bytes()
        .fold(0u32, |h, b| h.wrapping_mul(31).wrapping_add(u32::from(b)));
    format!("{:04x}", h & 0xffff)
}

fn id_of(field: &str) -> u64 {
    let status = fs::read_to_string("/proc/self/status").unwrap();
    let line = status.lines().find(|l| l.starts_with(field)).unwrap();
    line.split_whitespace().nth(1).unwrap().parse().unwrap()
}

/// The host's processes whose command line names NAME (msb's `machine … --name NAME`, a bwrap around an msb of it).
fn machines(name: &str) -> Vec<i32> {
    let me = std::process::id().to_string();
    fs::read_dir("/proc")
        .unwrap()
        .flatten()
        .filter_map(|e| {
            let pid = e.file_name().to_string_lossy().into_owned();
            if !pid.bytes().all(|b| b.is_ascii_digit()) || pid == me {
                return None;
            }
            let cmd = fs::read(e.path().join("cmdline")).ok()?;
            let cmd = String::from_utf8_lossy(&cmd);
            (cmd.contains("machine") && cmd.contains(name)).then(|| pid.parse().ok())?
        })
        .collect()
}

/// The host's processes of NAME's holder: bubblewrap's, PID 1 of the run's PID namespace among them (its environment
/// names the VM: `--setenv POT_MSB_VM NAME`).
fn holders(name: &str) -> Vec<i32> {
    let me = std::process::id().to_string();
    let want = format!("\0POT_MSB_VM\0{name}");
    fs::read_dir("/proc")
        .unwrap()
        .flatten()
        .filter_map(|e| {
            let pid = e.file_name().to_string_lossy().into_owned();
            if !pid.bytes().all(|b| b.is_ascii_digit()) || pid == me {
                return None;
            }
            let cmd = fs::read(e.path().join("cmdline")).ok()?;
            String::from_utf8_lossy(&cmd)
                .contains(&want)
                .then(|| pid.parse().ok())?
        })
        .collect()
}

/// The host pids of NAME's VMM (`msb machine … --name NAME`).
fn vmm(name: &str) -> Vec<i32> {
    fs::read_dir("/proc")
        .unwrap()
        .flatten()
        .filter_map(|e| {
            let pid: i32 = e.file_name().to_str()?.parse().ok()?;
            let cmd = fs::read(e.path().join("cmdline")).ok()?;
            let args: Vec<&[u8]> = cmd.split(|b| *b == 0).collect();
            let named = args
                .windows(2)
                .any(|w| w[0] == b"--name" && w[1] == name.as_bytes());
            (args.get(1) == Some(&&b"machine"[..]) && named).then_some(pid)
        })
        .collect()
}

fn kill_machines(name: &str) {
    for pid in machines(name) {
        let _ = Command::new("kill").args(["-KILL", &pid.to_string()]).status();
    }
}

fn lines(o: &Output) -> String {
    format!(
        "stdout: {}\nstderr: {}",
        String::from_utf8_lossy(&o.stdout),
        String::from_utf8_lossy(&o.stderr)
    )
}

/// The backend's stderr, kept by [`wait_line`]: drained into a buffer as it comes, so the run never blocks on it.
struct Stderr {
    buf: std::sync::Arc<std::sync::Mutex<Vec<u8>>>,
    done: std::sync::mpsc::Receiver<()>,
}

impl Stderr {
    /// CHILD's stderr, when it was piped.
    fn keep(child: &mut Child) -> Option<Stderr> {
        let mut err = child.stderr.take()?;
        let buf = std::sync::Arc::new(std::sync::Mutex::new(Vec::new()));
        let (tx, done) = std::sync::mpsc::channel();
        let into = buf.clone();
        std::thread::spawn(move || {
            let mut chunk = [0u8; 4096];
            while let Ok(n) = err.read(&mut chunk) {
                if n == 0 {
                    break;
                }
                into.lock().unwrap().extend_from_slice(&chunk[..n]);
            }
            let _ = tx.send(());
        });
        Some(Stderr { buf, done })
    }

    /// What it said, once it ended (within WITHIN; else what it said so far).
    fn text(&self, within: Duration) -> String {
        let _ = self.done.recv_timeout(within);
        String::from_utf8_lossy(&self.buf.lock().unwrap()).into_owned()
    }
}

/// Read CHILD's stdout until a line is LINE (within a minute); what came before it, and its stderr, kept (when piped)
/// so a failure can say what the backend said: an early exit (its stderr's last lines, its status) is told from a
/// stream failure (msb network review 4: a flaky run's stdout ended before the marker, its stderr discarded).
fn wait_line(child: &mut Child, line: &str) -> Option<Stderr> {
    let out = child.stdout.take().unwrap();
    let err = Stderr::keep(child);
    let (tx, rx) = std::sync::mpsc::channel();
    let want = line.to_string();
    std::thread::spawn(move || {
        let mut seen = String::new();
        let mut why = "its stdout ended";
        for l in BufReader::new(out).lines() {
            let Ok(l) = l else {
                why = "reading its stdout failed";
                break;
            };
            let done = l == want;
            seen.push_str(&l);
            seen.push('\n');
            if done {
                let _ = tx.send((seen.clone(), ""));
                // keep draining, so the run never blocks on a full pipe
            }
        }
        let _ = tx.send((seen, why));
    });
    let got = rx.recv_timeout(Duration::from_secs(60));
    let ok = matches!(&got, Ok((seen, _)) if seen.ends_with(&format!("{line}\n")));
    if !ok {
        let what = match &got {
            Ok((_, why)) => format!("{why} before {line:?}"),
            Err(_) => format!("no {line:?} in a minute"),
        };
        let seen = got.map(|(s, _)| s).unwrap_or_default();
        let stderr = err.as_ref().map_or_else(
            || "(not kept: not piped)".to_string(),
            |e| e.text(Duration::from_secs(10)),
        );
        // the run's status, once it has exited (an early exit), else still running (a stream failure)
        let t = Instant::now();
        let mut status = child.try_wait().ok().flatten();
        while status.is_none() && t.elapsed() < Duration::from_secs(5) {
            std::thread::sleep(Duration::from_millis(100));
            status = child.try_wait().ok().flatten();
        }
        let status = status.map_or_else(|| "still running".to_string(), |s| s.to_string());
        panic!("pot-msb run: {what} (run: {status})\nstdout:\n{seen}\nstderr:\n{stderr}");
    }
    err
}

fn signal(child: &Child, sig: &str) {
    assert!(
        Command::new("kill")
            .args([sig, &child.id().to_string()])
            .status()
            .unwrap()
            .success()
    );
}

fn wait(child: &mut Child, within: Duration) -> i32 {
    let start = Instant::now();
    loop {
        if let Some(s) = child.try_wait().unwrap() {
            return s.code().unwrap_or(-1);
        }
        assert!(
            start.elapsed() < within,
            "pot-msb run did not end within {within:?}"
        );
        std::thread::sleep(Duration::from_millis(50));
    }
}

const COMMIT: &str = "git -c user.name=t -c user.email=t@e -c commit.gpgsign=false";

// ---------------------------------------------------------------------------------------------------------------

/// The command's status is the run's, the VM its own kernel (another boot id, the pinned kernel), and the VM gone
/// once the run ends (nothing collected but the facts: no commit).
#[test]
fn true_and_exit_3_in_a_vm_of_their_own() {
    let Some(s) = setup() else { return };
    let w = World::new(s, "true", "true", &Opts::default());
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    assert_eq!(fs::read_to_string(w.run.join("status")).unwrap(), "0");
    w.gone(s);

    let w = World::new(
        s,
        "exit3",
        "cat /proc/sys/kernel/random/boot_id; uname -r; exit 3",
        &Opts::default(),
    );
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(3), "{}", lines(&o));
    let out = String::from_utf8_lossy(&o.stdout);
    let host = fs::read_to_string("/proc/sys/kernel/random/boot_id").unwrap();
    let mut it = out.lines();
    let guest = it.next().unwrap_or_default();
    assert!(!guest.is_empty() && guest != host.trim(), "{out}");
    assert_eq!(it.next(), Some(cfg(s, "guestKernel").as_str()), "{out}");
    let c = w.collect();
    assert_eq!(c["bootIdDiffers"], true, "{c}");
    assert_eq!(c["kernel"], cfg(s, "guestKernel").as_str(), "{c}");
    assert_eq!(c["items"]["top.bundle"], "none", "{c}");
    assert!(w.look("collected").is_file());
    w.gone(s);
}

/// The seed round trip: the clone at the workspace's own path, a commit in it and in its scion, each collected as a
/// bundle and staged by `after` (core's msblook), the uncommitted file counted; then cleanup, twice.
#[test]
fn commits_come_back_as_bundles() {
    let Some(s) = setup() else { return };
    let script = format!(
        "pwd; {COMMIT} -C scions/sub commit -q --allow-empty -m 'vm: scion' && echo new > made.txt && git add made.txt \
         && {COMMIT} commit -qm 'vm: made' && echo dirty >> README.md && git log -1 --format=%s"
    );
    let w = World::new(
        s,
        "commits",
        &script,
        &Opts {
            scion: true,
            ..Opts::default()
        },
    );
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    let out = String::from_utf8_lossy(&o.stdout);
    assert!(out.starts_with(&format!("{}\n", w.src.display())), "{out}");
    assert!(out.contains("vm: made"), "{out}");
    let c = w.collect();
    assert_eq!(c["items"]["top.bundle"], "ok", "{c}");
    assert_eq!(c["items"]["scion-scions%2Fsub.bundle"], "ok", "{c}");
    assert!(w.look("top.bundle").is_file() && w.look("scion-scions%2Fsub.bundle").is_file());
    assert!(
        !w.src.join("made.txt").exists(),
        "the VM wrote the host's workspace"
    );
    w.gone(s);
    let ev = w.after();
    assert_eq!(ev["ev"], "after");
    assert_eq!(ev["commits"].as_array().map(Vec::len), Some(1), "{ev}");
    // README.md, and the scion's new commit (its gitlink moved): the VM's count, as bwrap's status counts it
    assert_eq!(ev["uncommitted"], 2, "{ev}");
    assert_eq!(
        ev["scions"]["scions/sub"]["commits"].as_array().map(Vec::len),
        Some(1),
        "{ev}"
    );
    assert!(w.look("staged").is_file());
    let staged = w.run.join("staging/top.git");
    let log = git(s, &staged, &["log", "-1", "--format=%s", "refs/pot/head"]);
    assert_eq!(log, "vm: made");
    // cleanup removes the VM's home and the staged bundles, and again finds nothing to do
    for _ in 0..2 {
        let o = w.output("cleanup");
        assert!(o.status.success(), "{}", lines(&o));
        assert!(!w.run.join("msb/home").exists() && !w.look("top.bundle").exists());
        assert!(w.look("collect.json").is_file());
    }
}

/// A bundle past bundleMax is refused: not kept, the collect incomplete, so the VM's disk is kept and cleanup says so.
#[test]
fn a_bundle_over_the_cap_is_refused() {
    let Some(s) = setup() else { return };
    let script = format!("head -c 200000 /dev/urandom > big && git add big && {COMMIT} commit -qm big");
    let w = World::new(
        s,
        "overcap",
        &script,
        &Opts {
            config: vec![("bundleMax", "64K")],
            ..Opts::default()
        },
    );
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    let c = w.collect();
    let said = c["items"]["top.bundle"].as_str().unwrap_or_default();
    assert!(said.starts_with("over cap"), "{c}");
    assert!(!w.look("top.bundle").exists() && !w.look("collected").exists());
    assert!(machines(&w.name).is_empty());
    let o = w.output("cleanup");
    assert_eq!(o.status.code(), Some(1), "{}", lines(&o));
    assert!(
        String::from_utf8_lossy(&o.stderr).contains("the VM's disk holds commits pot could not collect"),
        "{}",
        lines(&o)
    );
    assert!(w.run.join("msb/home").is_dir());
    // and again: a second cleanup keeps it too
    let o = w.output("cleanup");
    assert_eq!(o.status.code(), Some(1), "{}", lines(&o));
    assert!(
        w.run.join("msb/home").is_dir(),
        "a second cleanup removed the uncollected disk"
    );
    // pot review --discard: the stopped VM, its disk and the plan go, exit 0
    let o = w.pot("cleanup").arg("--discard").output().unwrap();
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    assert!(!w.run.join("msb/home").exists() && !w.run.join("msb/plan.json").exists());
    w.gone(s);
}

/// SIGTERM stops the command (every process of the user's), collects its commits and ends the run with 143.
#[test]
fn sigterm_ends_the_run_with_143_and_keeps_its_commits() {
    let Some(s) = setup() else { return };
    let script = format!("{COMMIT} commit -q --allow-empty -m term && echo committed && sleep 300");
    let w = World::new(s, "sigterm", &script, &Opts::default());
    let mut child = w
        .pot("run")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let kept = wait_line(&mut child, "committed").unwrap();
    // `after` while `run` holds the run: busy (75), nothing on stdout, and pot asks again later
    let o = w.output("after");
    assert_eq!(o.status.code(), Some(75), "{}", lines(&o));
    assert!(o.stdout.is_empty(), "{}", lines(&o));
    assert!(
        String::from_utf8_lossy(&o.stderr).contains("the msb backend's run is still running"),
        "{}",
        lines(&o)
    );
    // cleanup likewise: 75, nothing touched (review round 3, finding 1)
    let o = w.output("cleanup");
    assert_eq!(o.status.code(), Some(75), "{}", lines(&o));
    assert!(
        String::from_utf8_lossy(&o.stderr).contains("the msb backend's run is still running"),
        "{}",
        lines(&o)
    );
    assert!(!vmm(&w.name).is_empty() && w.run.join("msb/plan.json").is_file());
    signal(&child, "-TERM");
    let code = wait(&mut child, Duration::from_secs(90));
    let err = kept.text(Duration::from_secs(30));
    assert_eq!(code, 143, "{err}");
    assert!(
        err.contains("the run was stopped by a signal: its commits were collected"),
        "{err}"
    );
    assert_eq!(fs::read_to_string(w.run.join("status")).unwrap(), "143");
    assert_eq!(w.collect()["items"]["top.bundle"], "ok");
    w.gone(s);
    assert_eq!(w.after()["commits"].as_array().map(Vec::len), Some(1));
}

/// The run's time limit ends the command as SIGTERM does, its commits collected.
#[test]
fn the_time_limit_ends_the_command() {
    let Some(s) = setup() else { return };
    let script = format!("{COMMIT} commit -q --allow-empty -m late && sleep 300");
    let w = World::new(
        s,
        "deadline",
        &script,
        &Opts {
            config: vec![("maxDuration", "5s")],
            ..Opts::default()
        },
    );
    let start = Instant::now();
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(143), "{}", lines(&o));
    assert!(start.elapsed() < Duration::from_secs(60), "{:?}", start.elapsed());
    assert!(
        String::from_utf8_lossy(&o.stderr).contains("stopped by its time limit"),
        "{}",
        lines(&o)
    );
    assert_eq!(w.collect()["items"]["top.bundle"], "ok");
    w.gone(s);
}

/// pot-msb run killed (SIGKILL, pot killed with it): the VM runs on; `after` finds it, stops what the user left,
/// collects the commits and removes it; cleanup then removes the rest.
#[test]
fn after_recovers_a_killed_run() {
    let Some(s) = setup() else { return };
    let script = format!("{COMMIT} commit -q --allow-empty -m crash && echo committed && sleep 300");
    let w = World::new(s, "sigkill", &script, &Opts::default());
    let mut child = w
        .pot("run")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    wait_line(&mut child, "committed");
    signal(&child, "-KILL");
    let _ = child.wait();
    assert!(!w.run.join("status").exists());
    assert!(!machines(&w.name).is_empty(), "the VM went with pot-msb");
    assert!(!holders(&w.name).is_empty(), "the run's holder went with pot-msb");
    // msb's listing fails: after can't tell whether the VM is there, so it says so, records no VM gone and is not
    // final (75, nothing on stdout: pot asks again later); the VM and its holder run on
    let o = with(&w, &failing_ls(s, &w), "after");
    assert_eq!(o.status.code(), Some(75), "{}", lines(&o));
    assert!(o.stdout.is_empty(), "{}", lines(&o));
    assert!(
        String::from_utf8_lossy(&o.stderr).contains("msb ls failed, so the VM may be there still")
            && String::from_utf8_lossy(&o.stderr).contains("database is locked"),
        "{}",
        lines(&o)
    );
    assert!(
        !w.look("collect.json").exists(),
        "a failed listing wrote a collect"
    );
    assert!(!machines(&w.name).is_empty() && !holders(&w.name).is_empty());
    let ev = w.after();
    assert_eq!(ev["commits"].as_array().map(Vec::len), Some(1), "{ev}");
    assert_eq!(w.collect()["vm"], "collected");
    w.gone(s);
    let o = w.output("cleanup");
    assert!(o.status.success(), "{}", lines(&o));
    assert!(!w.run.join("msb/home").exists());
}

/// Two runs at once: each its own VM, msb home and result.
#[test]
fn two_runs_at_once() {
    let Some(s) = setup() else { return };
    let a = World::new(s, "two-a", "echo a; exit 4", &Opts::default());
    let b = World::new(s, "two-b", "echo b; exit 5", &Opts::default());
    let (ca, cb) = (
        a.pot("run").stdout(Stdio::piped()).spawn().unwrap(),
        b.pot("run").stdout(Stdio::piped()).spawn().unwrap(),
    );
    let (oa, ob) = (ca.wait_with_output().unwrap(), cb.wait_with_output().unwrap());
    assert_eq!((oa.status.code(), ob.status.code()), (Some(4), Some(5)));
    assert_eq!((&oa.stdout[..], &ob.stdout[..]), (&b"a\n"[..], &b"b\n"[..]));
    a.gone(s);
    b.gone(s);
}

/// The run's user holds no capability and no user namespace: a pin stays (no umount, no write), `unshare -U` fails,
/// and the guest's user namespaces are off; its store holds the run's closure only (closure-store).
#[test]
fn the_user_cannot_undo_a_pin_or_make_a_user_namespace() {
    let Some(s) = setup() else { return };
    let ul = Path::new(&cfg(s, "mount"))
        .parent()
        .unwrap()
        .display()
        .to_string();
    let script = format!(
        "{ul}/umount flake.nix 2>/dev/null; echo umount=$?; (echo x >> flake.nix) 2>/dev/null; echo write=$?; \
         {ul}/unshare -U true 2>/dev/null; echo userns=$?; echo max=$(cat /proc/sys/user/max_user_namespaces); \
         echo id=$(id -u); test -e {msb} && echo msb-seen; test -e {shell} && echo shell-seen",
        msb = top_of(&s.msb),
        shell = top_of(&cfg(s, "shell"))
    );
    let w = World::new(s, "pins", &script, &Opts::default());
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    let out = String::from_utf8_lossy(&o.stdout);
    for bad in ["umount=0", "write=0", "userns=0"] {
        assert!(!out.contains(bad), "{out}");
    }
    // closure-store: the guest's store is the run's closure, each path its own share, not the host's store
    assert!(out.contains("shell-seen\n") && !out.contains("msb-seen"), "{out}");
    assert!(
        out.contains("max=0\n") && out.contains(&format!("id={}\n", id_of("Uid:"))),
        "{out}"
    );
    assert_eq!(w.collect()["items"]["status.txt"], "ok");
    assert_eq!(fs::read_to_string(w.look("status.txt")).unwrap(), "");
}

/// Piped stdin reaches the command, then its end (EOF): the command ends.
#[test]
fn piped_stdin_gets_eof() {
    let Some(s) = setup() else { return };
    let w = World::new(s, "stdin", "wc -c; echo end", &Opts::default());
    let mut child = w
        .pot("run")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(&vec![b'x'; 100_000])
        .unwrap();
    let start = Instant::now();
    let o = child.wait_with_output().unwrap();
    assert!(start.elapsed() < Duration::from_secs(60));
    assert_eq!(o.status.code(), Some(0));
    assert_eq!(String::from_utf8_lossy(&o.stdout), "100000\nend\n");
}

/// A child left holding the command's stdout keeps neither the run nor the collect waiting: the entry ends every
/// process of the user's when the command ends.
#[test]
fn a_child_holding_stdout_does_not_hang_the_run() {
    let Some(s) = setup() else { return };
    let w = World::new(s, "held", "sleep 600 & echo started", &Opts::default());
    let start = Instant::now();
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    assert!(start.elapsed() < Duration::from_secs(60), "{:?}", start.elapsed());
    assert_eq!(String::from_utf8_lossy(&o.stdout), "started\n");
    assert!(w.look("collected").is_file());
    w.gone(s);
}

/// A config whose msb fails `msb ls` (exit 1, as msb does when its database can't be read) and is msb otherwise.
fn failing_ls(s: &Setup, w: &World) -> PathBuf {
    failing(s, w, "ls", "$1", "ls", "error: database is locked")
}

/// A config whose msb fails (exit 1, saying WHY) when SUBJECT (`$1`, `$*`) matches the case pattern PATTERN, and is
/// msb otherwise: a script, with bash's closure beside msb's in its bubblewrap. The script is added to the store, as
/// `msbClosure` holds store paths: a folder of the checkout's is hidden in that bubblewrap when it is under `/tmp`
/// (its `--tmpfs /tmp`), and msb could not be run at all.
fn failing(s: &Setup, w: &World, tag: &str, subject: &str, pattern: &str, why: &str) -> PathBuf {
    let dir = w.top.join(format!("failing-{tag}"));
    let bin = dir.join(format!("pot-test-failing-{tag}"));
    fs::create_dir_all(&bin).unwrap();
    let shell = cfg(s, "shell");
    let script = bin.join("msb");
    fs::write(
        &script,
        format!(
            "#!{shell}\ncase \"{subject}\" in {pattern}) echo '{why}' >&2; exit 1 ;; esac\nexec {} \"$@\"\n",
            s.msb
        ),
    )
    .unwrap();
    fs::set_permissions(&script, std::os::unix::fs::PermissionsExt::from_mode(0o755)).unwrap();
    let added = Command::new("nix-store").arg("--add").arg(&bin).output().unwrap();
    assert!(added.status.success(), "nix-store --add: {}", lines(&added));
    let stored = String::from_utf8(added.stdout).unwrap().trim().to_string();
    let bash = Command::new("nix-store")
        .args(["-qR", &top_of(&shell)])
        .output()
        .unwrap();
    let mut closure = fs::read_to_string(cfg(s, "msbClosure")).unwrap();
    closure.push_str(&String::from_utf8(bash.stdout).unwrap());
    closure.push_str(&stored);
    closure.push('\n');
    fs::write(dir.join("closure"), closure).unwrap();
    let mut c: serde_json::Value = serde_json::from_str(&fs::read_to_string(&w.config).unwrap()).unwrap();
    c["msb"] = format!("{stored}/msb").into();
    c["msbClosure"] = dir.join("closure").display().to_string().into();
    let path = dir.join("config.json");
    fs::write(&path, c.to_string()).unwrap();
    path
}

/// The run's msb processes, its VMM among them, share one PID namespace of the run's own (review finding 1): joined
/// mid-run as msb's clients join it, /proc shows the holder, the VMM and the clients, no process of the host's, and
/// the holder's roots are closed to them but the sleep's, which holds the store paths of the base closure only.
#[test]
fn the_runs_msb_processes_see_no_host_process() {
    let Some(s) = setup() else { return };
    let script = format!("{COMMIT} commit -q --allow-empty -m ns && echo committed && sleep 300");
    let w = World::new(s, "pidns", &script, &Opts::default());
    let mut child = w
        .pot("run")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    wait_line(&mut child, "committed");
    let inside = r#"for d in /proc/[0-9]*; do p=${d#/proc/}; a=(); while IFS= read -r -d '' x; do a+=("$x"); done <"$d/cmdline"; echo "proc $p ${a[0]##*/} ${a[1]-}"; done;
        shopt -s nullglob; for p in 1 2 3; do e=("/proc/$p/root/"*); if [ "${#e[@]}" = 0 ]; then echo "root $p closed"; else echo "root $p open:" "${e[@]}"; fi; done"#;
    let o = Command::new(cfg(s, "shell"))
        .arg("-c")
        .arg(r#"set -eu; read -r p1 sl _ <"$1"; exec "$2" --userns 3 --userns2 4 --pidns 5 --assert-userns-disabled --ro-bind /nix/store /nix/store --proc /proc -- "$3" -c "$4" 3<"/proc/$p1/ns/user" 4<"/proc/$sl/ns/user" 5<"/proc/$p1/ns/pid""#)
        .arg("join")
        .arg(w.run.join("msb/holder"))
        .arg(cfg(s, "bwrap"))
        .arg(cfg(s, "shell"))
        .arg(inside)
        .env_clear()
        .output()
        .unwrap();
    let out = String::from_utf8_lossy(&o.stdout).into_owned();
    assert!(o.status.success(), "{}", lines(&o));
    let procs: Vec<&str> = out.lines().filter(|l| l.starts_with("proc ")).collect();
    assert!(procs.iter().any(|l| l.ends_with(" msb machine")), "{out}");
    for l in &procs {
        let prog = l.split(' ').nth(2).unwrap_or_default();
        assert!(
            ["bwrap", "sleep", "msb", "bash"].contains(&prog),
            "a process not the run's: {l}\n{out}"
        );
    }
    assert!(procs.len() < 12, "{out}");
    // PID 1 and the inner bubblewrap are the host's mount namespace: closed; the sleep's root has the store only
    assert!(out.contains("root 1 closed\nroot 2 closed\n"), "{out}");
    assert!(
        out.contains("root 3 closed\n") || out.contains("root 3 open: /proc/3/root/nix\n"),
        "{out}"
    );
    signal(&child, "-TERM");
    assert_eq!(wait(&mut child, Duration::from_secs(90)), 143);
    w.gone(s);
}

/// The VMM killed mid-run (a crash): `run` can't collect and still writes its status; `after` goes by the collect,
/// not the status: it starts the VM again from its disk and collects the commit the guest had written to it.
#[test]
fn after_recovers_a_crashed_vmm() {
    let Some(s) = setup() else { return };
    let script = format!("{COMMIT} commit -q --allow-empty -m crash && sync && echo committed && sleep 300");
    let w = World::new(s, "vmm", &script, &Opts::default());
    let mut child = w
        .pot("run")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    wait_line(&mut child, "committed");
    let pids = vmm(&w.name);
    assert!(!pids.is_empty());
    for pid in pids {
        let _ = Command::new("kill").args(["-KILL", &pid.to_string()]).status();
    }
    wait(&mut child, Duration::from_secs(120));
    assert!(!w.look("collected").exists());
    assert_ne!(w.collect()["items"]["top.bundle"], "ok", "{}", w.collect());
    let ev = w.after();
    assert_eq!(ev["commits"].as_array().map(Vec::len), Some(1), "{ev}");
    assert_eq!(w.collect()["vm"], "collected");
    w.gone(s);
    let o = w.output("cleanup");
    assert!(o.status.success(), "{}", lines(&o));
    assert!(!w.run.join("msb/home").exists() && !w.run.join("msb/plan.json").exists());
}

/// The run's holder killed mid-run (its PID 1, and the VM with the namespace): `after` starts a new holder, starts the
/// VM again from its disk there and collects the commit.
#[test]
fn after_recovers_when_the_holder_died() {
    let Some(s) = setup() else { return };
    let script = format!("{COMMIT} commit -q --allow-empty -m holder && sync && echo committed && sleep 300");
    let w = World::new(s, "holder", &script, &Opts::default());
    let mut child = w
        .pot("run")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    wait_line(&mut child, "committed");
    let rec = fs::read_to_string(w.run.join("msb/holder")).unwrap();
    let pid1 = rec.split(' ').next().unwrap().to_string();
    assert!(
        Command::new("kill")
            .args(["-KILL", &pid1])
            .status()
            .unwrap()
            .success()
    );
    wait(&mut child, Duration::from_secs(120));
    assert!(vmm(&w.name).is_empty(), "the VM outlived its namespace");
    assert!(!w.look("collected").exists());
    let ev = w.after();
    assert_eq!(ev["commits"].as_array().map(Vec::len), Some(1), "{ev}");
    assert_eq!(w.collect()["vm"], "collected");
    w.gone(s);
}

/// The guest's pot knows it is in a run (policy.json on a read-only mount): `pot explain --json` prints the policy,
/// plain `pot explain` the run's explain.txt, and a kit wrapper's command whose row is a sibling fails as documented,
/// 126 (no children broker in the VM yet).
#[test]
fn the_guests_pot_knows_it_is_in_a_run() {
    let Some(s) = setup() else { return };
    let script = format!(
        "j=$(pot explain --json); echo json=$?; case $j in *'\"context\": \"dispatch\"'*) echo json-policy ;; esac; \
         pot explain; echo explain=$?; pot run --command nk --manifest {}/commands/nk.json --; echo sibling=$?",
        s.kit
    );
    let w = World::new(
        s,
        "potin",
        &script,
        &Opts {
            pot: true,
            ..Opts::default()
        },
    );
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    let out = String::from_utf8_lossy(&o.stdout);
    assert!(out.contains("json=0\njson-policy\n"), "{}", lines(&o));
    assert!(
        out.contains("explain: the run's own text\nexplain=0\n"),
        "{}",
        lines(&o)
    );
    assert!(out.contains("sibling=126\n"), "{}", lines(&o));
    assert!(
        String::from_utf8_lossy(&o.stderr).contains("nk: this run's broker does not answer"),
        "{}",
        lines(&o)
    );
    w.gone(s);
}

/// `pot-msb VERB` on the world's run with another config.
fn with(w: &World, config: &Path, verb: &str) -> Output {
    Command::new(BIN)
        .arg("--config")
        .arg(config)
        .arg(verb)
        .arg(&w.run)
        .env_clear()
        .env("PATH", "/nonexistent")
        .env("HOME", &w.top)
        .stdin(Stdio::null())
        .output()
        .unwrap()
}

/// A later item failing after the top bundle came back (review round 2, finding 1): `after` takes again only what did
/// not come back, never removing the top bundle or its entry; while the scion's still fails, `after` is not final
/// (75, one line, the disk kept); once it comes back, both stage.
#[test]
fn recovery_keeps_what_came_back() {
    let Some(s) = setup() else { return };
    let script = format!(
        "{COMMIT} -C scions/sub commit -q --allow-empty -m 'vm: scion' && {COMMIT} commit -q --allow-empty -m 'vm: top' && sync"
    );
    let w = World::new(
        s,
        "keep",
        &script,
        &Opts {
            scion: true,
            ..Opts::default()
        },
    );
    // every exec of the scion's git directory fails: its bundle, in the run and in a first after
    let bad = failing(
        s,
        &w,
        "scion",
        "$*",
        "*/.git/modules/*",
        "error: agent connection reset",
    );
    let o = with(&w, &bad, "run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    let c = w.collect();
    assert_eq!(c["items"]["top.bundle"], "ok", "{c}");
    assert!(
        c["items"]["scion-scions%2Fsub.bundle"]
            .as_str()
            .unwrap()
            .starts_with("failed"),
        "{c}"
    );
    assert!(!w.look("collected").exists());
    let top = fs::read(w.look("top.bundle")).unwrap();
    let when = fs::metadata(w.look("top.bundle")).unwrap().modified().unwrap();
    let o = with(&w, &bad, "after");
    assert_eq!(o.status.code(), Some(75), "{}", lines(&o));
    assert!(o.stdout.is_empty(), "{}", lines(&o));
    assert!(
        String::from_utf8_lossy(&o.stderr)
            .contains("the collect is still incomplete (its disk is kept): scion-scions%2Fsub.bundle failed"),
        "{}",
        lines(&o)
    );
    assert_eq!(fs::read(w.look("top.bundle")).unwrap(), top);
    assert_eq!(
        fs::metadata(w.look("top.bundle")).unwrap().modified().unwrap(),
        when,
        "the top bundle was taken again"
    );
    assert_eq!(w.collect()["items"]["top.bundle"], "ok");
    assert!(w.run.join("msb/home").is_dir() && w.run.join("msb/plan.json").is_file());
    let ev = w.after();
    assert_eq!(ev["commits"].as_array().map(Vec::len), Some(1), "{ev}");
    assert_eq!(
        ev["scions"]["scions/sub"]["commits"].as_array().map(Vec::len),
        Some(1),
        "{ev}"
    );
    assert_eq!(
        fs::metadata(w.look("top.bundle")).unwrap().modified().unwrap(),
        when
    );
    assert!(w.look("collected").is_file());
    w.gone(s);
}

/// msb's stop failing in cleanup (review round 2, finding 3): the VM keeps running, its holder and the holder's record
/// with it, and cleanup says so; a later after collects from it.
#[test]
fn cleanup_never_kills_a_vm_it_could_not_stop() {
    let Some(s) = setup() else { return };
    let script = format!("{COMMIT} commit -q --allow-empty -m kept && echo committed && sleep 300");
    let w = World::new(s, "nostop", &script, &Opts::default());
    let mut child = w
        .pot("run")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    wait_line(&mut child, "committed");
    signal(&child, "-KILL");
    let _ = child.wait();
    let bad = failing(s, &w, "stop", "$1", "stop", "error: agent connection reset");
    let o = with(&w, &bad, "cleanup");
    assert_eq!(o.status.code(), Some(1), "{}", lines(&o));
    let err = String::from_utf8_lossy(&o.stderr);
    assert!(
        err.contains("kept the run's holder") && err.contains("its VM still runs"),
        "{}",
        lines(&o)
    );
    assert!(
        !vmm(&w.name).is_empty(),
        "cleanup killed the VM it could not stop"
    );
    assert!(!holders(&w.name).is_empty() && w.run.join("msb/holder").is_file());
    assert!(w.run.join("msb/home").is_dir() && w.run.join("msb/plan.json").is_file());
    let ev = w.after();
    assert_eq!(ev["commits"].as_array().map(Vec::len), Some(1), "{ev}");
    w.gone(s);
}

/// msb network review 3, finding 2: a holder record whose PID 1 started at another time than the live process at its
/// pid (a pid and a namespace inode taken again, here forged) is a holder that is gone: cleanup never signals that
/// process. The run is killed and its VMM crashed, so the holder holds nothing else: matched by pid and inode alone,
/// as before, cleanup ended it. Once the real holder is gone, `after` recovers the commit from the disk.
#[test]
fn cleanup_never_signals_a_holder_that_started_at_another_time() {
    let Some(s) = setup() else { return };
    let script = format!("{COMMIT} commit -q --allow-empty -m stamp && sync && echo committed && sleep 300");
    let w = World::new(s, "stamp", &script, &Opts::default());
    let mut child = w
        .pot("run")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    wait_line(&mut child, "committed");
    signal(&child, "-KILL");
    let _ = child.wait();
    for pid in vmm(&w.name) {
        let _ = Command::new("kill").args(["-KILL", &pid.to_string()]).status();
    }
    let t = Instant::now();
    while !vmm(&w.name).is_empty() {
        assert!(
            t.elapsed() < Duration::from_secs(30),
            "the VMM outlived its SIGKILL"
        );
        std::thread::sleep(Duration::from_millis(100));
    }
    let path = w.run.join("msb/holder");
    let rec = fs::read_to_string(&path).unwrap();
    let fields: Vec<&str> = rec.trim_end().split(' ').collect();
    assert_eq!(
        fields.len(),
        7,
        "the record has no boot id and start time: {rec:?}"
    );
    let pid1 = fields[0].to_string();
    let start: u64 = fields[6].parse().unwrap();
    let proc_stat = || fs::read_to_string(format!("/proc/{pid1}/stat")).unwrap_or_default();
    let field22 = |st: &str| -> Option<u64> {
        let rest = st.rsplit(')').next()?;
        (!rest.trim_start().starts_with('Z')).then_some(())?;
        rest.split_whitespace().nth(19)?.parse().ok()
    };
    assert_eq!(
        field22(&proc_stat()),
        Some(start),
        "the recorded start is not PID 1's"
    );
    fs::write(&path, format!("{} {}\n", fields[..6].join(" "), start + 1)).unwrap();
    let o = w.output("cleanup");
    std::thread::sleep(Duration::from_millis(500));
    assert_eq!(
        field22(&proc_stat()),
        Some(start),
        "cleanup signalled the live holder: {}",
        lines(&o)
    );
    assert!(w.run.join("msb/home").is_dir(), "{}", lines(&o));
    // the real holder, ended by the test (its own run's); after recovers from the disk
    assert!(
        Command::new("kill")
            .args(["-KILL", &pid1])
            .status()
            .unwrap()
            .success()
    );
    let ev = w.after();
    assert_eq!(ev["commits"].as_array().map(Vec::len), Some(1), "{ev}");
    w.gone(s);
}

/// The seed's git configs hold no URL (review round 2, finding 6): an origin with a signed query string never reaches
/// the guest, in any file of the clone; git in the guest works as before, the scion's change counted.
#[test]
fn no_url_reaches_the_guest() {
    let Some(s) = setup() else { return };
    let script = format!(
        "shopt -s globstar dotglob nullglob; for f in ./** ; do [ -f \"$f\" ] || continue; c=$(<\"$f\") 2>/dev/null; \
         case $c in *sekrit*|*example.invalid*) echo \"found: $f\" ;; esac; done; git config --list | sort; \
         {COMMIT} -C scions/sub commit -q --allow-empty -m 'vm: scion' && git status --porcelain && echo done"
    );
    let w = World::new(
        s,
        "nourl",
        &script,
        &Opts {
            scion: true,
            origin: Some("https://example.invalid/r.git?X-Amz-Signature=sekrit"),
            ..Opts::default()
        },
    );
    let host = fs::read_to_string(w.run.join("clone/.git/config")).unwrap();
    assert!(
        host.contains("example.invalid"),
        "the test's origin is not in pot's clone: {host}"
    );
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    let out = String::from_utf8_lossy(&o.stdout);
    assert!(
        !out.contains("found:") && !out.contains("sekrit"),
        "{}",
        lines(&o)
    );
    assert!(out.contains("submodule.scions/sub.active=true"), "{}", lines(&o));
    assert!(
        out.contains(" M scions/sub\n") && out.ends_with("done\n"),
        "{}",
        lines(&o)
    );
    assert_eq!(w.collect()["items"]["scion-scions%2Fsub.bundle"], "ok");
}

/// The collector dying right after a bundle's rename, before collect.json says so (review round 3, finding 2): the
/// bundle at its final path is whole and kept, listed `ok`, never removed or taken again, whatever the manifest lacks.
#[test]
fn a_bundle_renamed_before_the_manifest_is_kept() {
    let Some(s) = setup() else { return };
    let script = format!(
        "{COMMIT} -C scions/sub commit -q --allow-empty -m 'vm: scion' && {COMMIT} commit -q --allow-empty -m 'vm: top' && sync"
    );
    let w = World::new(
        s,
        "window",
        &script,
        &Opts {
            scion: true,
            ..Opts::default()
        },
    );
    let bad = failing(
        s,
        &w,
        "scion",
        "$*",
        "*/.git/modules/*",
        "error: agent connection reset",
    );
    let o = with(&w, &bad, "run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    let top = fs::read(w.look("top.bundle")).unwrap();
    let when = fs::metadata(w.look("top.bundle")).unwrap().modified().unwrap();
    // as if the collector died after top.bundle's rename: no manifest at all
    fs::remove_file(w.look("collect.json")).unwrap();
    let o = with(&w, &bad, "after");
    assert_eq!(o.status.code(), Some(75), "{}", lines(&o));
    assert_eq!(fs::read(w.look("top.bundle")).unwrap(), top);
    assert_eq!(
        fs::metadata(w.look("top.bundle")).unwrap().modified().unwrap(),
        when
    );
    assert_eq!(w.collect()["items"]["top.bundle"], "ok", "{}", w.collect());
    // and with a stale entry for it
    let mut c = w.collect();
    c["items"]["top.bundle"] = "failed: exit 1".into();
    fs::write(w.look("collect.json"), c.to_string()).unwrap();
    let ev = w.after();
    assert_eq!(ev["commits"].as_array().map(Vec::len), Some(1), "{ev}");
    assert_eq!(
        fs::metadata(w.look("top.bundle")).unwrap().modified().unwrap(),
        when
    );
    w.gone(s);
}

/// msb/name lost while the VM runs (review round 4, finding 1): cleanup can't name the VM, so it can't establish that
/// it stopped; it keeps the holder (whatever runs in its namespace counts, not a name), its record, the disk and the
/// bundles, plain or with --discard, and exits 1.
#[test]
fn cleanup_without_a_name_keeps_a_running_vm() {
    let Some(s) = setup() else { return };
    let script = format!(
        "{COMMIT} -C scions/sub commit -q --allow-empty -m 'vm: scion' && {COMMIT} commit -q --allow-empty -m 'vm: top' && sync"
    );
    let w = World::new(
        s,
        "noname",
        &script,
        &Opts {
            scion: true,
            ..Opts::default()
        },
    );
    // the scion's bundle fails and msb can't stop the VM: it is left running, top.bundle beside it
    let bad = failing(
        s,
        &w,
        "stopscion",
        "$*",
        "stop*|*/.git/modules/*",
        "error: agent connection reset",
    );
    let o = with(&w, &bad, "run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    assert!(
        !vmm(&w.name).is_empty(),
        "the VM msb could not stop is not running"
    );
    assert!(w.look("top.bundle").is_file());
    let name = fs::read(w.run.join("msb/name")).unwrap();
    fs::remove_file(w.run.join("msb/name")).unwrap();
    for discard in [false, true] {
        let mut c = w.pot("cleanup");
        if discard {
            c.arg("--discard");
        }
        let o = c.output().unwrap();
        assert_eq!(o.status.code(), Some(1), "--discard {discard}: {}", lines(&o));
        assert!(
            String::from_utf8_lossy(&o.stderr).contains("kept the run's holder"),
            "{}",
            lines(&o)
        );
        assert!(!vmm(&w.name).is_empty(), "cleanup ended a VM it could not name");
        assert!(!holders(&w.name).is_empty() && w.run.join("msb/holder").is_file());
        assert!(w.look("top.bundle").is_file() && w.run.join("msb/home").is_dir());
        assert!(w.run.join("msb/plan.json").is_file());
    }
    // its name back: after collects what is left, and the VM goes
    fs::write(w.run.join("msb/name"), name).unwrap();
    let ev = w.after();
    assert_eq!(ev["commits"].as_array().map(Vec::len), Some(1), "{ev}");
    w.gone(s);
}

/// A recorded holder that still runs but can't be joined (review round 5, finding 1): not one that is gone. `after`
/// starts no other holder over it and keeps its record (not final: 75); cleanup keeps it, the VM and the run's state
/// (1). With the record whole again, `after` collects and the VM goes.
#[test]
fn a_holder_that_cant_be_joined_is_kept() {
    let Some(s) = setup() else { return };
    let script = format!("{COMMIT} commit -q --allow-empty -m held && sync && echo committed && sleep 300");
    let w = World::new(s, "unjoined", &script, &Opts::default());
    let mut child = w
        .pot("run")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    wait_line(&mut child, "committed");
    signal(&child, "-KILL");
    let _ = child.wait();
    let record = w.run.join("msb/holder");
    let whole = fs::read_to_string(&record).unwrap();
    // the inner user namespace's inode off by one: PID 1 and its namespace are there, joining fails
    let mut f: Vec<String> = whole.trim_end().split(' ').map(String::from).collect();
    f[3] = (f[3].parse::<u64>().unwrap() + 1).to_string();
    let bad = format!("{}\n", f.join(" "));
    fs::write(&record, &bad).unwrap();
    let o = w.output("after");
    assert_eq!(o.status.code(), Some(75), "{}", lines(&o));
    assert!(
        String::from_utf8_lossy(&o.stderr).contains("could not be joined"),
        "{}",
        lines(&o)
    );
    assert_eq!(
        fs::read_to_string(&record).unwrap(),
        bad,
        "after replaced the record"
    );
    assert_eq!(
        holders(&w.name).len(),
        3,
        "after started a second holder, or ended the first"
    );
    assert!(!vmm(&w.name).is_empty());
    let o = w.output("cleanup");
    assert_eq!(o.status.code(), Some(1), "{}", lines(&o));
    assert_eq!(fs::read_to_string(&record).unwrap(), bad);
    assert!(
        !vmm(&w.name).is_empty() && w.run.join("msb/home").is_dir() && w.run.join("msb/plan.json").is_file()
    );
    fs::write(&record, &whole).unwrap();
    let ev = w.after();
    assert_eq!(ev["commits"].as_array().map(Vec::len), Some(1), "{ev}");
    w.gone(s);
}

// --- the network and the relays (the network slice) ------------------------------------------------------------

/// The policy's bindings for CAPS (`status.relay`, `git.fetch`, `nix`), the container's relay tests' own: git.fetch's
/// remotes `ssh://git@fake.example/*`, its key file `TOP/id_test` (a fake: the fake ssh never reads it).
fn bindings(top: &Path, caps: &[&str]) -> Vec<serde_json::Value> {
    let key = top.join("id_test");
    caps.iter()
        .map(|c| match *c {
            "status.relay" => serde_json::json!({ "capability": "status.relay", "selector": "*", "kit": "root:test",
                "request": "capability status.relay", "socket": "/run/pot/relay.sock", "see": ["workmux shim"],
                "allow": ["set-window-status", "register-agent"] }),
            "git.fetch" => serde_json::json!({ "capability": "git.fetch", "selector": "ssh://git@fake.example/*",
                "kit": "root:test", "request": "capability git.fetch ssh://git@fake.example/*",
                "socket": "/run/pot/git.sock", "see": ["ssh shim (GIT_SSH_COMMAND)"],
                "remotes": ["ssh://git@fake.example/*"], "key": { "file": key } }),
            "nix" => serde_json::json!({ "capability": "nix", "selector": "*", "kit": "root:test",
                "request": "capability nix", "socket": "/run/pot/nix.sock", "see": ["nix", "NIX_REMOTE"],
                "via": "daemon-untrusted", "notes": ["the whole store is visible (closure-store dropped)"] }),
            other => panic!("no binding for {other}"),
        })
        .collect()
}

/// The host's nix, from the test's PATH (as pot finds it for hostTools), by its real path.
fn host_nix() -> String {
    let path = std::env::var_os("PATH").unwrap_or_default();
    std::env::split_paths(&path)
        .map(|d| d.join("nix"))
        .find(|p| p.is_file())
        .and_then(|p| fs::canonicalize(p).ok())
        .expect("nix on the test's PATH (the relays' cases relay to the host's nix daemon)")
        .display()
        .to_string()
}

/// The fake host ssh's body (msb network review 2, finding 1): it answers the broker's `ssh -G` from its -F config and
/// its arguments (user, hostname, port, the identities and methods), as host ssh would, with shell builtins only; for a fetch it
/// logs its arguments and its config's batchmode, controlmaster and identities to `@LOG@` (`ARGS | KEY VALUE …`),
/// leaving the remote command in `$1`.
const FAKE_SSH: &str = r#"all=$*
conf=/dev/null port= dest= g=
while [ $# -gt 0 ]; do
  case $1 in
    -F) conf=$2; shift 2 ;;
    -p) port=$2; shift 2 ;;
    -G) g=1; shift ;;
    --) dest=$2; shift 2; break ;;
    *) shift ;;
  esac
done
u= h= p= only=no ids= seen= pa= pk=
while read -r k v; do
  case $k in
    user) u=${u:-$v} ;;
    hostname) h=${h:-$v} ;;
    port) p=${p:-$v} ;;
    identitiesonly) only=$v ;;
    preferredauthentications) pa=${pa:-$v} ;;
    pubkeyauthentication) pk=${pk:-$v} ;;
    identityfile) ids="$ids
identityfile $v" ;;
  esac
  case $k in batchmode|controlmaster|identityfile|identitiesonly) seen="$seen $k $v" ;; esac
done < "$conf"
case $dest in *@*) u=${dest%@*} ;; esac
if [ -n "$g" ]; then
  printf 'user %s\nhostname %s\nport %s\ncontrolmaster false\nidentitiesonly %s%s\n' "${u:-git}" "${h:-${dest#*@}}" "${port:-${p:-22}}" "$only" "$ids"
  [ -z "$pa" ] || echo "preferredauthentications $pa"
  [ -z "$pk" ] || echo "pubkeyauthentication $pk"
  exit 0
fi
printf '%s |%s\n' "$all" "$seen" >> @LOG@
"#;

/// launch.json's hostTools for CAPS, written into TOP: a fake ssh (it logs its arguments to TOP/ssh.log and runs
/// git-upload-pack on this host for the path asked), a fake workmux (it logs its arguments and `TMUX_PANE` to
/// TOP/workmux.log), the host's nix; with git.fetch, TOP/remote.git, one commit (`relay-commit`) on main. Both fakes
/// are bash scripts with absolute paths: the broker runs them with the run's PATH (`/nonexistent` here).
fn host_tools(s: &Setup, top: &Path, caps: &[&str]) -> serde_json::Value {
    let shell = cfg(s, "shell");
    let gitbin = Path::new(&cfg(s, "git")).parent().unwrap().display().to_string();
    let (ssh, workmux) = (top.join("fake-ssh"), top.join("fake-workmux"));
    fs::write(top.join("id_test"), "not a key\n").unwrap();
    fs::write(
        &ssh,
        format!(
            "#!{shell}\n{}PATH={gitbin}\neval \"exec $1\"\n",
            FAKE_SSH.replace("@LOG@", &top.join("ssh.log").display().to_string())
        ),
    )
    .unwrap();
    fs::write(
        &workmux,
        format!(
            "#!{shell}\nprintf '%s pane=%s\\n' \"$*\" \"$TMUX_PANE\" >> {}\n",
            top.join("workmux.log").display()
        ),
    )
    .unwrap();
    for f in [&ssh, &workmux] {
        fs::set_permissions(f, std::os::unix::fs::PermissionsExt::from_mode(0o755)).unwrap();
    }
    if caps.contains(&"git.fetch") {
        let work = top.join("remote-work");
        fs::create_dir_all(&work).unwrap();
        git(s, top, &["init", "-q", "--bare", "-b", "main", "remote.git"]);
        git(s, &work, &["init", "-q", "-b", "main"]);
        fs::write(work.join("a.txt"), "a\n").unwrap();
        git(s, &work, &["add", "a.txt"]);
        git(s, &work, &["commit", "-q", "-m", "relay-commit"]);
        git(
            s,
            &work,
            &["push", "-q", top.join("remote.git").to_str().unwrap(), "main"],
        );
    }
    serde_json::json!({ "ssh": ssh, "workmux": workmux, "nix": host_nix() })
}

/// The host's processes whose working directory is RUN's socket folder (`msb/vsock`): pot's helpers (the proxy, the
/// broker, the nix relay) and what they started (the nix relay's daemons), each `PID CMDLINE`.
fn in_vsock(run: &Path) -> Vec<String> {
    let want = run.join("msb/vsock").display().to_string();
    let gone = format!("{want} (deleted)");
    fs::read_dir("/proc")
        .unwrap()
        .flatten()
        .filter_map(|e| {
            let pid: i32 = e.file_name().to_str()?.parse().ok()?;
            let cwd = fs::read_link(e.path().join("cwd")).ok()?;
            let cwd = cwd.to_string_lossy();
            (cwd == want || cwd == gone).then(|| {
                let c = fs::read(e.path().join("cmdline")).unwrap_or_default();
                format!("{pid} {}", String::from_utf8_lossy(&c).replace('\0', " "))
            })
        })
        .collect()
}

/// The host nix daemons RUN's nix relay started (`nix daemon --stdio`, in its socket folder).
fn daemons(run: &Path) -> usize {
    in_vsock(run)
        .iter()
        .filter(|l| l.contains(" daemon --stdio"))
        .count()
}

/// What is left in RUN's socket folder (its sockets, the nix relay's script), if the folder is there.
fn left_in_vsock(run: &Path) -> Vec<String> {
    fs::read_dir(run.join("msb/vsock")).map_or_else(
        |_| vec![],
        |d| {
            d.flatten()
                .map(|e| e.file_name().to_string_lossy().into_owned())
                .collect()
        },
    )
}

/// RUN's helpers' holder as its record names it (`msb/helpers-holder`, pot-msb's holder line: `PID1 SLEEP USER USER
/// PIDNS BOOT START`): PID 1's host pid and the PID namespace's inode.
fn helpers_holder(run: &Path) -> Option<(i32, u64)> {
    let t = fs::read_to_string(run.join("msb/helpers-holder")).ok()?;
    let f: Vec<&str> = t.split_whitespace().collect();
    Some((f.first()?.parse().ok()?, f.get(4)?.parse().ok()?))
}

fn ino(path: &str) -> Option<u64> {
    Some(std::os::unix::fs::MetadataExt::ino(&fs::metadata(path).ok()?))
}

/// The processes in the PID namespace PIDNS (its inode), each `PID CMDLINE` (a zombie's is empty).
fn in_ns(pidns: u64) -> Vec<String> {
    fs::read_dir("/proc")
        .unwrap()
        .flatten()
        .filter_map(|e| {
            let pid: i32 = e.file_name().to_str()?.parse().ok()?;
            (ino(&format!("/proc/{pid}/ns/pid")) == Some(pidns)).then(|| {
                let c = fs::read(e.path().join("cmdline")).unwrap_or_default();
                format!("{pid} {}", String::from_utf8_lossy(&c).replace('\0', " "))
            })
        })
        .collect()
}

fn children(pid: u32) -> Vec<u32> {
    fs::read_to_string(format!("/proc/{pid}/task/{pid}/children"))
        .unwrap_or_default()
        .split_whitespace()
        .filter_map(|p| p.parse().ok())
        .collect()
}

/// A helpers' holder as pot-msb starts one (its `Confine::helpers_holder_argv`), recorded in RUN as pot-msb records
/// it, its sleep the config's coreutils'. Returns its bubblewrap, PID 1's host pid and the PID namespace's inode.
fn hold_helpers(s: &Setup, run: &Path) -> (Child, i32, u64) {
    let sleep = Path::new(&cfg(s, "env")).with_file_name("sleep");
    let child = Command::new(cfg(s, "bwrap"))
        .args([
            "--unshare-user",
            "--unshare-pid",
            "--dev-bind",
            "/",
            "/",
            "--proc",
            "/proc",
        ])
        .args(["--die-with-parent", "--"])
        .arg(&sleep)
        .arg("120")
        .env_clear()
        .stdin(Stdio::null())
        .spawn()
        .unwrap();
    let real = fs::canonicalize(&sleep).unwrap();
    let mut found = None;
    wait_until("the test's helpers' holder", Duration::from_secs(10), || {
        let Some(pid1) = children(child.id()).first().copied() else {
            return false;
        };
        let Some(sl) = children(pid1).first().copied() else {
            return false;
        };
        if fs::read_link(format!("/proc/{sl}/exe")).ok() != Some(real.clone()) {
            return false;
        }
        found = Some((pid1, sl));
        true
    });
    let (pid1, sl) = found.unwrap();
    let user = ino(&format!("/proc/{pid1}/ns/user")).unwrap();
    let pidns = ino(&format!("/proc/{pid1}/ns/pid")).unwrap();
    let record = run.join("msb/helpers-holder");
    let _ = fs::remove_file(&record);
    // this pot's record: the boot id and PID 1's start time last (a v0.12.0 record, five fields, is never trusted
    // without the run's VM in its command line: msb network review 4, finding 1)
    let boot = fs::read_to_string("/proc/sys/kernel/random/boot_id").unwrap();
    let proc_stat = fs::read_to_string(format!("/proc/{pid1}/stat")).unwrap();
    let start = proc_stat[proc_stat.rfind(')').unwrap() + 1..]
        .split_whitespace()
        .nth(22 - 3)
        .unwrap()
        .to_owned();
    fs::write(
        &record,
        format!("{pid1} {sl} {user} {user} {pidns} {} {start}\n", boot.trim()),
    )
    .unwrap();
    (child, i32::try_from(pid1).unwrap(), pidns)
}

/// ARGV started in RUN's helpers' holder, in CWD, as pot-msb starts a helper (its `Confine::in_helpers`): bubblewrap
/// joining the holder's user and PID namespaces (opened by a shell, which bubblewrap execs in place).
fn join_helpers(s: &Setup, run: &Path, cwd: &Path, argv: &[String]) -> Child {
    let (pid1, _) = helpers_holder(run).expect("a helpers' holder recorded");
    Command::new("/bin/sh")
        .args([
            "-c",
            r#"p=$1; shift; exec 3<"/proc/$p/ns/user" 4<"/proc/$p/ns/pid"; exec "$@""#,
            "sh",
            &pid1.to_string(),
            &cfg(s, "bwrap"),
            "--userns",
            "3",
            "--pidns",
            "4",
            "--dev-bind",
            "/",
            "/",
            "--proc",
            "/proc",
            "--chdir",
        ])
        .arg(cwd)
        .args(["--new-session", "--"])
        .args(argv)
        .current_dir(cwd)
        .env_clear()
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .unwrap()
}

/// A helper's descendant that escapes: a shell, ignoring SIGTERM, that starts `sleep SECS` in a session of its own
/// (setsid -f: it forks, so the sleep is orphaned at once and reparented to the holder's PID 1), from `/`, then exits
/// (or, with STAY, sleeps on itself).
fn escapee(s: &Setup, secs: u32, stay: bool) -> Vec<String> {
    let sleep = Path::new(&cfg(s, "env")).with_file_name("sleep");
    let then = if stay {
        format!("exec {} 120", sleep.display())
    } else {
        "exit 0".into()
    };
    vec![
        "/bin/sh".into(),
        "-c".into(),
        format!(
            "trap '' TERM; cd / && {} -f {} {secs} </dev/null >/dev/null 2>&1; {then}",
            setsid(s).display(),
            sleep.display()
        ),
    ]
}

/// The pid of the escaped `sleep SECS` in PIDNS, once its shell has orphaned it: its parent is the holder's PID 1
/// (PID1) and it leads a session of its own.
fn orphan(pidns: u64, pid1: i32, secs: u32) -> i32 {
    let want = format!(" {secs} ");
    let mut got = None;
    wait_until("the escaped, orphaned sleep", Duration::from_secs(10), || {
        got = in_ns(pidns).iter().find_map(|l| {
            let (pid, cmd) = l.split_once(' ')?;
            (cmd.contains("sleep") && format!("{cmd} ").contains(&want)).then(|| pid.parse::<i32>().ok())?
        });
        got.is_some_and(|p| {
            fs::read_to_string(format!("/proc/{p}/stat")).is_ok_and(|t| {
                let f: Vec<&str> = t[t.rfind(')').unwrap() + 1..].split_whitespace().collect();
                f.get(1) == Some(&pid1.to_string().as_str()) && f.get(3) == Some(&p.to_string().as_str())
            })
        })
    });
    got.unwrap()
}

/// util-linux's setsid, beside the config's setpriv: the tests' way to plant an orphan in its own session.
fn setsid(s: &Setup) -> PathBuf {
    Path::new(&cfg(s, "setpriv")).with_file_name("setsid")
}

/// Wait up to WITHIN for F.
fn wait_until(what: &str, within: Duration, mut f: impl FnMut() -> bool) {
    let start = Instant::now();
    while !f() {
        assert!(start.elapsed() < within, "{what} within {within:?}");
        std::thread::sleep(Duration::from_millis(100));
    }
}

/// CHILD's stdout, a line at a time, read on a thread of its own (the run never blocks on a full pipe).
fn stdout_lines(child: &mut Child) -> std::sync::mpsc::Receiver<String> {
    let out = child.stdout.take().unwrap();
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        for l in BufReader::new(out).lines() {
            let Ok(l) = l else { break };
            if tx.send(l).is_err() {
                break;
            }
        }
    });
    rx
}

/// Lines from RX until one is LINE (within two minutes), that one included.
fn until_line(rx: &std::sync::mpsc::Receiver<String>, line: &str) -> Vec<String> {
    let mut seen = vec![];
    let start = Instant::now();
    loop {
        let left = Duration::from_secs(120).saturating_sub(start.elapsed());
        let l = rx
            .recv_timeout(left)
            .unwrap_or_else(|e| panic!("no line {line:?} from the run's command ({e}): {seen:?}"));
        let done = l == line;
        seen.push(l);
        if done {
            return seen;
        }
    }
}

/// The run's lines that start with PREFIX, the prefix cut.
fn values<'a>(lines: &'a [&str], prefix: &str) -> Vec<&'a str> {
    lines.iter().filter_map(|l| l.strip_prefix(prefix)).collect()
}

/// The network through pot's proxy (design §9 (1), the container's network case): an allowed host is reached over
/// HTTPS through the guest's relay at 127.0.0.1:3128 and the host's proxy; a host not allowed is refused (403),
/// logged `DENY` in RUNDIR/proxy.log and recorded in RUNDIR/denials; nothing leaves the VM but through the proxy (no
/// DNS: curl can't resolve, exit 6; no TCP to a public address, by curl or bash's /dev/tcp); a granted name that is
/// the host's loopback is refused by the proxy (403, `LOOPBACK`), and a host listener there never sees a connection;
/// the command's `HTTPS_PROXY` is the relay's. The after event counts the denial and the loopback from proxy.log; when
/// `run` returns no helper is left and the socket folder is empty; cleanup then exits 0.
#[test]
fn the_network_goes_through_pots_proxy_only() {
    let Some(s) = setup() else { return };
    let host_lo = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    host_lo.set_nonblocking(true).unwrap();
    let port = host_lo.local_addr().unwrap().port();
    let script = format!(
        r#"c={curl}/bin/curl
$c -sS -o /dev/null --max-time 20 -w 'allowed=%{{http_code}}\n' https://example.com/
$c -sS -o /dev/null --max-time 20 -w 'denied=%{{http_connect}}\n' https://example.org/ 2>/dev/null
$c --noproxy '*' -sS -o /dev/null --max-time 5 https://example.com/ 2>/dev/null; echo "dns=$?"
$c --noproxy '*' -sS -o /dev/null --max-time 5 https://1.1.1.1/ 2>/dev/null; echo "directip=$?"
timeout 5 bash -c 'exec 3<>/dev/tcp/1.1.1.1/443' 2>/dev/null; echo "devtcp=$?"
$c --noproxy '' -sS -o /dev/null --max-time 5 -w 'loopback=%{{http_code}}\n' http://localhost:{port}/
echo "proxy=$HTTPS_PROXY"
"#,
        curl = s.curl
    );
    let w = World::new(
        s,
        "net",
        &script,
        &Opts {
            net: vec!["example.com:443".into(), format!("localhost:{port}")],
            ..Opts::default()
        },
    );
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    let said = String::from_utf8_lossy(&o.stdout).into_owned();
    let got: Vec<&str> = said.lines().collect();
    assert!(got.contains(&"allowed=200"), "{}", lines(&o));
    assert!(got.contains(&"denied=403"), "{said}");
    assert_eq!(values(&got, "dns="), ["6"], "the guest resolved a name: {said}");
    for k in ["directip=", "devtcp="] {
        let v = values(&got, k);
        assert!(v.len() == 1 && v[0] != "0", "{k}: {said}");
    }
    assert!(got.contains(&"loopback=403"), "{said}");
    assert!(got.contains(&"proxy=http://127.0.0.1:3128"), "{said}");
    assert!(
        host_lo
            .accept()
            .is_err_and(|e| e.kind() == std::io::ErrorKind::WouldBlock),
        "the host's loopback listener was reached"
    );
    let log = fs::read_to_string(w.run.join("proxy.log")).unwrap();
    for want in [
        "ALLOW example.com:443".to_string(),
        "DENY example.org:443".to_string(),
        format!("LOOPBACK localhost:{port} "),
    ] {
        assert!(log.contains(&want), "no {want:?} in proxy.log: {log}");
    }
    let denials = fs::read_to_string(w.run.join("denials")).unwrap();
    assert!(
        denials.contains("the run tried example.org:443 (not in this run)"),
        "{denials}"
    );
    assert!(
        denials.contains(&format!("localhost:{port}, the host's loopback")),
        "{denials}"
    );
    assert_eq!(
        in_vsock(&w.run),
        Vec::<String>::new(),
        "a helper outlived the run"
    );
    assert_eq!(left_in_vsock(&w.run), Vec::<String>::new());
    w.gone(s);
    let ev = w.after();
    assert_eq!(
        ev["denials"],
        serde_json::json!([{ "host": "example.org:443", "count": 1 }]),
        "{ev}"
    );
    let lo = ev["loopback"].as_array().unwrap();
    assert_eq!(lo.len(), 1, "{ev}");
    assert_eq!(lo[0]["host"], format!("localhost:{port}"));
    assert!(
        ["127.0.0.1", "::1"].contains(&lo[0]["address"].as_str().unwrap_or_default()),
        "{ev}"
    );
    let o = w.output("cleanup");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    assert!(w.run.join("proxy.log").is_file() && w.run.join("denials").is_file());
}

/// A VM can't reach another run's proxy (design §9 (2)): two runs at once, A with the network, B offline with socat
/// in its store. In A, the run's user connects to CID 2 port 3128 over `AF_VSOCK` itself and reaches A's proxy (its
/// CONNECT is refused, 403, and logged), while port 3129, no route of A's, is reset; in B, which has no vsock
/// device, each of ports 3128-3131 fails (`No such device`), B's CONNECT never reaches A's proxy.log, and nothing
/// listens at B's 127.0.0.1:3128. Only A's create names a vsock route.
#[test]
fn a_vm_cannot_reach_another_runs_proxy() {
    let Some(s) = setup() else { return };
    let socat = cfg(s, "socat");
    let connect = |m: &str| {
        format!(
            "printf 'CONNECT {m}.example:443 HTTP/1.1\\r\\nHost: {m}.example:443\\r\\n\\r\\n' | {socat} -t 2 - VSOCK-CONNECT:2:3128"
        )
    };
    let a_script = format!(
        "{curl}/bin/curl -sS -o /dev/null --max-time 20 -w 'allowed=%{{http_code}}\\n' https://example.com/\n\
         echo \"a=$({} 2>/dev/null | head -1)\"\n\
         e=$({socat} -u /dev/null VSOCK-CONNECT:2:3129 2>&1); case $e in *' E connect('*) echo \"why3129=${{e##*): }}\" ;; esac\n\
         {socat} -u /dev/null VSOCK-CONNECT:2:3128 2>/dev/null; echo \"vsock=$?\"\necho ready\nsleep 300\n",
        connect("a-marker"),
        curl = s.curl
    );
    let b_script = format!(
        "for p in 3128 3129 3130 3131; do e=$({socat} -u /dev/null VSOCK-CONNECT:2:$p 2>&1); echo \"vsock$p=$?\"; \
         case $e in *' E connect('*) echo \"why$p=${{e##*): }}\" ;; esac; done\n\
         {} >/dev/null 2>&1; echo \"marker=$?\"\n\
         (exec 3<>/dev/tcp/127.0.0.1/3128) 2>/dev/null; echo \"lo=$?\"\n",
        connect("b-marker")
    );
    let a = World::new(
        s,
        "two-net-a",
        &a_script,
        &Opts {
            net: vec!["example.com:443".into()],
            ..Opts::default()
        },
    );
    let b = World::new(
        s,
        "two-net-b",
        &b_script,
        &Opts {
            socat: true,
            ..Opts::default()
        },
    );
    let mut ca = a
        .pot("run")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let rx = stdout_lines(&mut ca);
    let seen = until_line(&rx, "ready");
    assert!(seen.iter().any(|l| l == "allowed=200"), "{seen:?}");
    // the run's user opens AF_VSOCK (socat's /dev/vsock open, for its local CID, is refused and only warned of):
    // a route connects, a port that is no route is reset
    assert!(seen.iter().any(|l| l == "vsock=0"), "{seen:?}");
    assert!(
        seen.iter().any(|l| l == "why3129=Connection reset by peer"),
        "{seen:?}"
    );
    assert!(
        seen.iter().any(|l| l.starts_with("a=HTTP/1.1 403")),
        "a raw vsock connection did not reach A's proxy: {seen:?}"
    );
    let ob = b.output("run");
    assert_eq!(ob.status.code(), Some(0), "{}", lines(&ob));
    let said = String::from_utf8_lossy(&ob.stdout).into_owned();
    let got: Vec<&str> = said.lines().collect();
    for k in [
        "vsock3128=",
        "vsock3129=",
        "vsock3130=",
        "vsock3131=",
        "marker=",
        "lo=",
    ] {
        let v = values(&got, k);
        assert!(v.len() == 1 && v[0] != "0", "B reached {k}: {said}");
    }
    // an offline VM has no vsock device at all
    for p in 3128..=3131 {
        assert!(got.contains(&format!("why{p}=No such device").as_str()), "{said}");
    }
    let log = fs::read_to_string(a.run.join("proxy.log")).unwrap();
    assert!(log.contains("DENY a-marker.example:443"), "{log}");
    assert!(!log.contains("b-marker"), "B's request reached A's proxy: {log}");
    let argv =
        |w: &World| String::from_utf8_lossy(&fs::read(w.run.join("msb/create.argv")).unwrap()).into_owned();
    assert!(argv(&a).contains("--vsock"));
    assert!(!argv(&b).contains("--vsock"), "{}", argv(&b));
    signal(&ca, "-TERM");
    assert_eq!(wait(&mut ca, Duration::from_secs(90)), 143);
    a.gone(s);
    b.gone(s);
}

/// The relays (design §9 (3), the container's relays case): the guest's `workmux` shim reaches the broker over vsock,
/// which runs host workmux (a fake) for the allowed verb on the caller's pane and refuses another, and clears the
/// pane when the command ends; git clones over ssh through the broker (`GIT_SSH_COMMAND`, the `pot-ssh` shim, a fake
/// host ssh) with the binding's key file and `BatchMode`, and a remote not bound is refused and recorded in denials;
/// nix reaches the host's daemon through the nix relay as an untrusted client, evaluates, adds to the store and builds,
/// and the guest reads the new paths at once (the whole store is shared). When `run` returns (design §9 (4)) no
/// process of the helpers' is left and the socket folder is empty; cleanup exits 0.
#[test]
fn the_relays_reach_the_hosts_helpers() {
    let Some(s) = setup() else { return };
    let remote = s.dir.join("relays/remote.git");
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let script = format!(
        r#"workmux set-window-status working
workmux kill-server
git clone -q "ssh://git@fake.example{remote}" "$HOME/c" && git -C "$HOME/c" log --format=fetched=%s
git ls-remote ssh://git@other.example/x >/dev/null 2>&1; echo "other=$?"
nix store info 2>&1
echo "eval=$(nix eval --expr 1+1)"
p=$(nix eval --raw --expr 'builtins.toFile "pot-msb-relay-{nanos}" "MARK-{nanos}"') && echo "added=$(cat "$p")"
o=$(nix build --no-link --print-out-paths --impure --expr 'derivation {{ name = "pot-msb-relay-{nanos}"; system = builtins.currentSystem; builder = "/bin/sh"; args = [ "-c" "echo BUILT-{nanos} > $out" ]; }}') && echo "built=$(cat "$o")"
"#,
        remote = remote.display()
    );
    let w = World::new(
        s,
        "relays",
        &script,
        &Opts {
            caps: vec!["status.relay", "git.fetch", "nix"],
            ..Opts::default()
        },
    );
    assert_eq!(w.top.join("remote.git"), remote);
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    let said = String::from_utf8_lossy(&o.stdout).into_owned();
    let got: Vec<&str> = said.lines().collect();
    assert!(got.contains(&"fetched=relay-commit"), "{}", lines(&o));
    let other = values(&got, "other=");
    assert!(other.len() == 1 && other[0] != "0", "{said}");
    assert!(got.contains(&"Trusted: 0"), "an untrusted client: {}", lines(&o));
    assert!(got.contains(&"eval=2"), "{}", lines(&o));
    assert!(
        got.contains(&format!("added=MARK-{nanos}").as_str()),
        "{}",
        lines(&o)
    );
    assert!(
        got.contains(&format!("built=BUILT-{nanos}").as_str()),
        "{}",
        lines(&o)
    );
    let relayed = fs::read_to_string(w.top.join("workmux.log")).unwrap_or_default();
    assert_eq!(
        relayed.lines().collect::<Vec<_>>(),
        [
            "set-window-status working pane=%7",
            "set-window-status clear pane=%7"
        ],
        "only the allowed verb, on the caller's pane, then the clear"
    );
    let ssh = fs::read_to_string(w.top.join("ssh.log")).unwrap();
    let first = ssh.lines().next().unwrap_or_default();
    // the request's own config (msb network review 2, finding 1): the binding's key alone, batch mode, no sharing
    assert!(
        first.starts_with("-F ") && first.contains(" -- fake.example git-upload-pack "),
        "{ssh}"
    );
    assert!(
        first.ends_with(&format!(
            "| batchmode yes controlmaster no identityfile {} identitiesonly yes",
            w.top.join("id_test").display()
        )),
        "{ssh}"
    );
    assert!(!ssh.contains("other.example"), "{ssh}");
    let denials = fs::read_to_string(w.run.join("denials")).unwrap();
    assert!(
        denials.contains("ssh://git@other.example/x (not a bound git.fetch remote)"),
        "{denials}"
    );
    assert_eq!(
        in_vsock(&w.run),
        Vec::<String>::new(),
        "a helper outlived the run"
    );
    assert_eq!(left_in_vsock(&w.run), Vec::<String>::new());
    w.gone(s);
    let o = w.output("cleanup");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    assert!(!w.run.join("msb/vsock").exists());
}

/// `after` recovers a killed networked run (design §9 (5)): `run` killed with SIGKILL while the command sleeps takes
/// its helpers' holder with it (`--die-with-parent`), and every helper in it, at once; its record stays. A nix relay
/// left over all the same (one this test starts again from the plan's argv, in a helpers' holder this test starts and
/// records as pot-msb does), with a daemon for a held connection, is ended by `after` first, daemon and all. While
/// whether it is gone can't be told (a record that is no holder's), `after` stays pending (75, saying why) and
/// recovers nothing (msb network review 1, finding 3; review 2). Then `after` starts no helper, collects the commit,
/// and cleanup exits 0 with the socket folder and the record gone.
#[test]
#[allow(clippy::too_many_lines)] // the kill, the planted relay, after pending, then after and cleanup
fn after_recovers_a_killed_networked_run() {
    let Some(s) = setup() else { return };
    let script = format!("{COMMIT} commit -q --allow-empty -m netkill && echo committed && sleep 300");
    let w = World::new(
        s,
        "netkill",
        &script,
        &Opts {
            net: vec!["example.com:443".into()],
            caps: vec!["nix"],
            ..Opts::default()
        },
    );
    let mut child = w
        .pot("run")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    wait_line(&mut child, "committed");
    let (pid1, pidns) = helpers_holder(&w.run).expect("run recorded its helpers' holder");
    let inside = in_ns(pidns);
    assert!(
        inside.iter().any(|l| l.contains("proxy")) && inside.iter().any(|l| l.contains("nix-relay")),
        "the proxy and the nix relay run in the helpers' holder: {inside:?}"
    );
    signal(&child, "-KILL");
    let _ = child.wait();
    wait_until("the helpers end with run", Duration::from_secs(10), || {
        in_ns(pidns).is_empty() && in_vsock(&w.run).is_empty()
    });
    assert!(
        !Path::new(&format!("/proc/{pid1}")).exists() || ino(&format!("/proc/{pid1}/ns/pid")) != Some(pidns)
    );
    assert!(!machines(&w.name).is_empty(), "the VM went with pot-msb");
    let record = w.run.join("msb/helpers-holder");
    assert!(record.is_file(), "the killed run's record went");
    // a leftover nix relay: the plan's own argv, in the socket folder, its script where run wrote it, in a holder
    let plan: serde_json::Value =
        serde_json::from_str(&fs::read_to_string(w.run.join("msb/plan.json")).unwrap()).unwrap();
    let argv: Vec<String> = serde_json::from_value(plan["helpers"]["nix_relay"].clone()).unwrap();
    let vs = w.run.join("msb/vsock");
    if !vs.join("nix-relay").exists() {
        fs::write(
            vs.join("nix-relay"),
            plan["helpers"]["nix_script"].as_str().unwrap(),
        )
        .unwrap();
        fs::set_permissions(
            vs.join("nix-relay"),
            std::os::unix::fs::PermissionsExt::from_mode(0o500),
        )
        .unwrap();
    }
    let (mut holder, _, pidns) = hold_helpers(s, &w.run);
    let mut relay = join_helpers(s, &w.run, &vs, &argv);
    wait_until("the planted relay's socket", Duration::from_secs(5), || {
        std::os::unix::net::UnixStream::connect(vs.join("nix.sock")).is_ok()
    });
    let held = std::os::unix::net::UnixStream::connect(vs.join("nix.sock")).unwrap();
    wait_until(
        "a daemon for the held connection",
        Duration::from_secs(10),
        || daemons(&w.run) > 0,
    );
    let theirs = fs::read_to_string(&record).unwrap();
    fs::write(&record, "a later pot's\n").unwrap();
    let o = w.output("after");
    assert_eq!(o.status.code(), Some(75), "{}", lines(&o));
    assert!(o.stdout.is_empty(), "{}", lines(&o));
    assert!(
        String::from_utf8_lossy(&o.stderr).contains("the run's helpers may still run")
            && String::from_utf8_lossy(&o.stderr)
                .contains("is not a holder's record: if no helper of the run's runs, remove it"),
        "{}",
        lines(&o)
    );
    assert!(relay.try_wait().unwrap().is_none() && daemons(&w.run) > 0);
    assert!(
        !w.look("collected").exists(),
        "after recovered with a helper not confirmed gone"
    );
    fs::write(&record, theirs).unwrap();
    let ev = w.after();
    assert_eq!(ev["commits"].as_array().map(Vec::len), Some(1), "{ev}");
    assert_eq!(w.collect()["vm"], "collected");
    // after returned once the holder's PID 1 exited: everything in its namespace was gone by then
    assert_eq!(in_ns(pidns), Vec::<String>::new(), "after left the relay");
    assert_eq!(daemons(&w.run), 0, "after left a nix daemon");
    assert!(!record.exists());
    let start = Instant::now();
    while relay.try_wait().unwrap().is_none() || holder.try_wait().unwrap().is_none() {
        assert!(
            start.elapsed() < Duration::from_secs(5),
            "a bubblewrap outlived its helper"
        );
        std::thread::sleep(Duration::from_millis(50));
    }
    drop(held);
    assert_eq!(
        in_vsock(&w.run),
        Vec::<String>::new(),
        "after started a helper, or left one"
    );
    w.gone(s);
    let o = w.output("cleanup");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    assert!(!w.run.join("msb/home").exists() && !w.run.join("msb/vsock").exists());
    assert!(!record.exists());
}

/// msb network review 2, findings 2 and 4: a helper's descendant that left its session and was orphaned (a shell
/// joined to the run's helpers' holder, as a broker's worker would be, ignoring SIGTERM, `setsid -f` from `/`) ends
/// with the run's helpers when `run` ends: the holder's PID 1 takes it, wherever it went. cleanup then exits 0.
#[test]
fn a_helpers_orphaned_descendant_ends_with_them() {
    let Some(s) = setup() else { return };
    let w = World::new(
        s,
        "orphan",
        "echo started && sleep 8 && echo done",
        &Opts {
            net: vec!["example.com:443".into()],
            ..Opts::default()
        },
    );
    let mut child = w
        .pot("run")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    wait_line(&mut child, "started");
    let (pid1, pidns) = helpers_holder(&w.run).expect("run recorded its helpers' holder");
    let mut planter = join_helpers(s, &w.run, &w.run.join("msb/vsock"), &escapee(s, 131, false));
    let o = orphan(pidns, pid1, 131);
    let _ = planter.wait();
    assert!(Path::new(&format!("/proc/{o}")).exists());
    let code = wait(&mut child, Duration::from_secs(120));
    assert_eq!(code, 0);
    assert!(
        !Path::new(&format!("/proc/{o}")).exists(),
        "the orphan outlived run"
    );
    assert_eq!(in_ns(pidns), Vec::<String>::new());
    assert!(!w.run.join("msb/helpers-holder").exists());
    let out = w.output("cleanup");
    assert_eq!(out.status.code(), Some(0), "{}", lines(&out));
    assert!(!Path::new(&format!("/proc/{o}")).exists());
    w.gone(s);
}

/// msb network review 2, finding 2: `run` killed with SIGKILL the moment its helpers' holder is recorded, before or
/// while its helpers start, leaves no helper (the holder dies with it, and every helper started in it); `after` then
/// confirms the recorded holder gone and removes its record, and cleanup exits 0. No test hook: the record is watched
/// for, and `run` killed as soon as it is there.
#[test]
fn a_run_killed_as_its_helpers_start_leaves_none() {
    let Some(s) = setup() else { return };
    let w = World::new(
        s,
        "killstart",
        "echo ran",
        &Opts {
            net: vec!["example.com:443".into()],
            caps: vec!["nix"],
            ..Opts::default()
        },
    );
    let record = w.run.join("msb/helpers-holder");
    let mut child = w
        .pot("run")
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    let start = Instant::now();
    while !record.exists() {
        assert!(
            child.try_wait().unwrap().is_none(),
            "run ended before its helpers started"
        );
        assert!(
            start.elapsed() < Duration::from_secs(120),
            "no helpers' holder recorded"
        );
        std::thread::sleep(Duration::from_millis(1));
    }
    signal(&child, "-KILL");
    let _ = child.wait();
    let mut got = None;
    wait_until("the record's text", Duration::from_secs(5), || {
        got = helpers_holder(&w.run);
        got.is_some()
    });
    let (_, pidns) = got.unwrap();
    wait_until("no helper left", Duration::from_secs(10), || {
        in_ns(pidns).is_empty() && in_vsock(&w.run).is_empty()
    });
    let ev = w.after();
    assert_eq!(ev["commits"].as_array().map(Vec::len), Some(0), "{ev}");
    assert!(!record.exists(), "after kept the record of a holder that is gone");
    let o = w.output("cleanup");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    assert_eq!(in_ns(pidns), Vec::<String>::new());
    w.gone(s);
}

/// A flood of the nix relay (design §9 (6)): 60 connections at once from the guest to /run/pot/nix.sock, each held
/// open, start at most 8 host `nix daemon` processes (socat's max-children; the rest wait or are refused), at least
/// one; once they end, nix still answers and the proxy still works.
#[test]
fn a_flood_of_the_nix_relay_starts_at_most_8_daemons() {
    let Some(s) = setup() else { return };
    let script = format!(
        r#"s={socat}
for i in $(seq 60); do sleep 15 | "$s" - UNIX-CONNECT:/run/pot/nix.sock >/dev/null 2>&1 & done
sleep 3; echo flooded
wait; echo drained
echo "eval=$(nix eval --expr 1+1 2>&1)"
{curl}/bin/curl -sS -o /dev/null --max-time 20 -w 'allowed=%{{http_code}}\n' https://example.com/
"#,
        socat = cfg(s, "socat"),
        curl = s.curl
    );
    let w = World::new(
        s,
        "flood",
        &script,
        &Opts {
            net: vec!["example.com:443".into()],
            caps: vec!["nix"],
            ..Opts::default()
        },
    );
    let mut child = w
        .pot("run")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let rx = stdout_lines(&mut child);
    let mut seen = until_line(&rx, "flooded");
    let (start, mut most) = (Instant::now(), 0);
    while start.elapsed() < Duration::from_secs(8) {
        most = most.max(daemons(&w.run));
        std::thread::sleep(Duration::from_millis(100));
    }
    assert!((1..=8).contains(&most), "{most} host nix daemons at once");
    let code = wait(&mut child, Duration::from_secs(180));
    seen.extend(rx.try_iter());
    assert_eq!(code, 0, "{seen:?}");
    assert!(seen.iter().any(|l| l == "drained"), "{seen:?}");
    assert!(seen.iter().any(|l| l == "eval=2"), "{seen:?}");
    assert!(seen.iter().any(|l| l == "allowed=200"), "{seen:?}");
    assert_eq!(in_vsock(&w.run), Vec::<String>::new());
    w.gone(s);
}

/// The guest's relays are root's (design §9 (7)): before and after the command's own `kill -TERM -1`, every guest
/// process relaying to vsock (socat's `VSOCK-CONNECT:2:…`) is uid 0, and one is there; the proxy works after it.
#[test]
fn the_guests_relays_are_roots_and_outlive_kill_minus_1() {
    let Some(s) = setup() else { return };
    // the pattern is built in the guest, so the command's own command line (this script) never matches it
    let script = format!(
        r#"v=VSOCK; pat="$v-CONNECT:2:"
relays() {{ local d c k u; for d in /proc/[0-9]*; do c=$(tr '\0' ' ' <"$d/cmdline" 2>/dev/null) || continue; case $c in *"$pat"*) while read -r k u _; do [ "$k" = Uid: ] && echo "$1=$u"; done <"$d/status" ;; esac; done; }}
relays before
kill -TERM -1 2>/dev/null; sleep 1
relays after
{curl}/bin/curl -sS -o /dev/null --max-time 20 -w 'allowed=%{{http_code}}\n' https://example.com/
"#,
        curl = s.curl
    );
    let w = World::new(
        s,
        "rootrelay",
        &script,
        &Opts {
            net: vec!["example.com:443".into()],
            ..Opts::default()
        },
    );
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(0), "{}", lines(&o));
    let said = String::from_utf8_lossy(&o.stdout).into_owned();
    let got: Vec<&str> = said.lines().collect();
    for k in ["before=", "after="] {
        let uids = values(&got, k);
        assert!(!uids.is_empty(), "no relay {k}: {said}");
        assert!(uids.iter().all(|u| *u == "0"), "a relay not root's: {said}");
    }
    assert!(got.contains(&"allowed=200"), "{said}");
}

/// A helper that can't start (a folder where the proxy's socket goes) is a refusal before the command: `run` exits 1
/// naming it, no command ran, no helper is left and no VM (no machine, no holder, nothing msb lists).
#[test]
fn a_helper_that_does_not_start_leaves_no_vm() {
    let Some(s) = setup() else { return };
    let w = World::new(
        s,
        "nohelper",
        "echo ran",
        &Opts {
            net: vec!["example.com:443".into()],
            ..Opts::default()
        },
    );
    fs::create_dir(w.run.join("msb/vsock/proxy.sock")).unwrap();
    let o = w.output("run");
    assert_eq!(o.status.code(), Some(1), "{}", lines(&o));
    assert!(o.stdout.is_empty(), "{}", lines(&o));
    assert!(
        String::from_utf8_lossy(&o.stderr).contains("proxy.sock: a folder is in the way"),
        "{}",
        lines(&o)
    );
    assert_eq!(in_vsock(&w.run), Vec::<String>::new());
    w.gone(s);
}

/// cleanup and live helpers, from their holder's record (msb network review 1, finding 3; review 2, findings 3 and
/// 4): a helpers' holder this test starts and records as pot-msb does, and in it the run's proxy (from the plan's
/// argv) and a helper that is no python at all, ignores SIGTERM, and whose descendant left its session and the folder
/// and was orphaned. While the record is no holder's (a later pot's), nothing is ended or removed: exit 1, naming why,
/// the folder, its socket and the record kept. With the record readable, cleanup ends the holder and everything in it
/// and exits 0; the folder and the record go; proxy.log and denials stay.
#[test]
fn cleanup_stops_the_helpers_and_keeps_their_folder_while_one_runs() {
    let Some(s) = setup() else { return };
    let w = World::new(
        s,
        "livehelper",
        "true",
        &Opts {
            net: vec!["example.com:443".into()],
            ..Opts::default()
        },
    );
    let vs = w.run.join("msb/vsock");
    let plan: serde_json::Value =
        serde_json::from_str(&fs::read_to_string(w.run.join("msb/plan.json")).unwrap()).unwrap();
    let argv: Vec<String> = serde_json::from_value(plan["helpers"]["proxy"].clone()).unwrap();
    let (mut holder, pid1, pidns) = hold_helpers(s, &w.run);
    let mut proxy = join_helpers(s, &w.run, &vs, &argv);
    wait_until("the proxy's socket", Duration::from_secs(5), || {
        vs.join("proxy.sock").exists()
    });
    fs::write(w.run.join("proxy.log"), "").unwrap();
    fs::write(w.run.join("denials"), "").unwrap();
    let mut other = join_helpers(s, &w.run, &vs, &escapee(s, 121, true));
    let o = orphan(pidns, pid1, 121);
    let record = w.run.join("msb/helpers-holder");
    let ours = fs::read_to_string(&record).unwrap();
    fs::write(&record, "a later pot's\n").unwrap();
    let out = w.output("cleanup");
    assert_eq!(out.status.code(), Some(1), "{}", lines(&out));
    assert!(
        String::from_utf8_lossy(&out.stderr)
            .contains(&format!("kept {}: the run's helpers may still run", vs.display())),
        "{}",
        lines(&out)
    );
    assert!(proxy.try_wait().unwrap().is_none() && other.try_wait().unwrap().is_none());
    assert!(Path::new(&format!("/proc/{o}")).exists());
    assert!(vs.join("proxy.sock").exists() && record.is_file());
    fs::write(&record, ours).unwrap();
    let out = w.output("cleanup");
    assert_eq!(out.status.code(), Some(0), "{}", lines(&out));
    // cleanup returned once the holder's PID 1 exited: everything in its namespace was gone by then
    assert_eq!(
        in_ns(pidns),
        Vec::<String>::new(),
        "cleanup left a helper running"
    );
    assert!(
        !Path::new(&format!("/proc/{o}")).exists(),
        "cleanup left the orphan"
    );
    let start = Instant::now();
    while proxy.try_wait().unwrap().is_none()
        || other.try_wait().unwrap().is_none()
        || holder.try_wait().unwrap().is_none()
    {
        assert!(
            start.elapsed() < Duration::from_secs(5),
            "a bubblewrap outlived its helper"
        );
        std::thread::sleep(Duration::from_millis(50));
    }
    assert!(!vs.exists() && !record.exists());
    assert!(w.run.join("proxy.log").is_file() && w.run.join("denials").is_file());
}
