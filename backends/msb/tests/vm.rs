//! `run`, `after` and `cleanup` on real run folders, in real microVMs (design §7, "A, tests/vm.rs").
//!
//! They boot VMs, so they run only when asked: `POT_TEST_MSB` names an msb program (the pinned one, nix/msb.nix) and
//! `/dev/kvm` opens read-write. Elsewhere (the flake's sandbox) they pass without running, and say so.
//!
//! The rest of the backend's config is the nix side's own: mkRoot's msb config (nix/root.nix), built once with
//! `nix build` from this checkout (the guest image, the store paths and their closures, bubblewrap), with its `msb`
//! the one `POT_TEST_MSB` names. The clone is pot's own (`clones.make_clone`), as core makes it before `prepare`;
//! policy.json is policy-1's dispatch-clone fixture made this backend's, offline, with real store paths.

use std::fs;
use std::io::{BufRead as _, BufReader, Read as _, Write as _};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Output, Stdio};
use std::sync::OnceLock;
use std::time::{Duration, Instant};

const BIN: &str = env!("CARGO_BIN_EXE_pot-msb");

/// mkRoot's msb config for a root offering the msb backend (what `tests/run.sh msb` builds): pot-msb itself is the
/// cargo build's, so the root's own backend program is never built (`msbFor` names coreutils, unused). Beside it the
/// root's own `pot` (its launcher in the guest) and a kit bundle with one command, `nk` (a wrapper's manifest).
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
  { name = "pot"; path = root; } { name = "kit"; path = kit; } ]"#;

struct Setup {
    /// The config, `msb` and `msbClosure` the tested msb's.
    config: serde_json::Value,
    msb: String,
    dir: PathBuf,
    /// The root's pot (its folder of bin/pot) and the test kit's bundle.
    pot: String,
    kit: String,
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
    let out = Command::new(cfg(s, "git"))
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
        let (uid, gid) = (id_of("Uid:"), id_of("Gid:"));
        let mut l = serde_json::json!({
            "argv": [cfg(s, "shell"), "-c", script], "cwd": w, "home": top.join("home"),
            "user": "u", "group": "g", "uid": uid, "gid": gid, "closure": [],
            "clone": clone
        });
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
            let closure = Command::new("nix-store")
                .args(["-qR", &s.pot, &s.kit])
                .output()
                .unwrap();
            assert!(closure.status.success());
            l["potBin"] = format!("{}/bin", s.pot).into();
            l["closure"] = String::from_utf8(closure.stdout)
                .unwrap()
                .lines()
                .collect::<Vec<_>>()
                .into();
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

/// Read CHILD's stdout until a line is LINE (within a minute); what came before it.
fn wait_line(child: &mut Child, line: &str) -> String {
    let out = child.stdout.take().unwrap();
    let (tx, rx) = std::sync::mpsc::channel();
    let want = line.to_string();
    std::thread::spawn(move || {
        let mut seen = String::new();
        for l in BufReader::new(out).lines() {
            let Ok(l) = l else { break };
            let done = l == want;
            seen.push_str(&l);
            seen.push('\n');
            if done {
                let _ = tx.send(seen.clone());
                // keep draining, so the run never blocks on a full pipe
            }
        }
        let _ = tx.send(seen);
    });
    let seen = rx
        .recv_timeout(Duration::from_secs(60))
        .expect("the run's command said nothing in a minute");
    assert!(seen.ends_with(&format!("{line}\n")), "{seen}");
    seen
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
    wait_line(&mut child, "committed");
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
    let mut err = String::new();
    child.stderr.take().unwrap().read_to_string(&mut err).unwrap();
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
        .stderr(Stdio::null())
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
        String::from_utf8_lossy(&o.stderr).contains("msb ls failed, so the VM may be there still"),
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
/// msb otherwise: a script, with bash's closure beside msb's in its bubblewrap.
fn failing(s: &Setup, w: &World, tag: &str, subject: &str, pattern: &str, why: &str) -> PathBuf {
    let dir = w.top.join(format!("failing-{tag}"));
    fs::create_dir_all(&dir).unwrap();
    let shell = cfg(s, "shell");
    let script = dir.join("msb");
    fs::write(
        &script,
        format!(
            "#!{shell}\ncase \"{subject}\" in {pattern}) echo '{why}' >&2; exit 1 ;; esac\nexec {} \"$@\"\n",
            s.msb
        ),
    )
    .unwrap();
    fs::set_permissions(&script, std::os::unix::fs::PermissionsExt::from_mode(0o755)).unwrap();
    let bash = Command::new("nix-store")
        .args(["-qR", &top_of(&shell)])
        .output()
        .unwrap();
    let mut closure = fs::read_to_string(cfg(s, "msbClosure")).unwrap();
    closure.push_str(&String::from_utf8(bash.stdout).unwrap());
    closure.push_str(&dir.display().to_string());
    closure.push('\n');
    fs::write(dir.join("closure"), closure).unwrap();
    let mut c: serde_json::Value = serde_json::from_str(&fs::read_to_string(&w.config).unwrap()).unwrap();
    c["msb"] = script.display().to_string().into();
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
        .stderr(Stdio::null())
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
        .stderr(Stdio::null())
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
