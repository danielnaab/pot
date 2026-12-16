//! The pure parts of `run`, `after` and `cleanup`: the VM's name, the after event, what the collect wrote, and what
//! cleanup may remove. main.rs starts the processes.

use std::collections::BTreeMap;

use pot_backend::launch::Launch;
use serde::{Deserialize, Serialize};

/// The VM's name: `pot-<run>-<8 hex>`, the hex random, so no two runs' VMs share one even across pot states.
pub fn vm_name(run: &str, random: [u8; 4]) -> String {
    use std::fmt::Write as _;
    random.iter().fold(format!("pot-{run}-"), |mut s, b| {
        let _ = write!(s, "{b:02x}");
        s
    })
}

/// The run a name [`vm_name`] made is of (its `pot-run` label's value).
pub fn run_of(name: &str) -> Option<&str> {
    is_vm_name(name).then(|| name.strip_prefix("pot-")?.rsplit_once('-').map(|(r, _)| r))?
}

/// A name [`vm_name`] made (what `cleanup` reads back from `msb/name` before it hands it to msb).
pub fn is_vm_name(s: &str) -> bool {
    let Some(rest) = s.strip_prefix("pot-") else {
        return false;
    };
    let Some((run, hex)) = rest.rsplit_once('-') else {
        return false;
    };
    let hexes = |x: &str| {
        x.bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    };
    (run == "explain" || (run.len() == 4 && hexes(run))) && hex.len() == 8 && hexes(hex)
}

/// `msb/look/collect.json`: what the collect found (core's msblook reads it).
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Collect {
    /// The guest's kernel release, as the run saw it.
    pub kernel: Option<String>,
    /// The guest's boot id was not the host's: the command ran under another kernel.
    pub boot_id_differs: Option<bool>,
    /// Each file of `msb/look/` by name (`status.txt`, `gits.z`, `top.bundle`, `KEY.bundle`): `ok`, `none` (no
    /// commits past the base: no bundle), `over cap (N bytes)`, `failed: …`, or the VM's word when nothing came back.
    pub items: BTreeMap<String, String>,
    /// How the VM was: `collected` (the collect ran), `gone: …` (msb has no such VM), `unreachable: …` (it is there
    /// but could not be started again: its disk is kept, and a later `after` tries again), `not started`.
    pub vm: String,
}

impl Collect {
    /// Every item collected (ok or none): `msb/look/collected`, and the VM's disk may go.
    pub fn complete(&self) -> bool {
        self.vm == "collected" && self.items.values().all(|v| v == "ok" || v == "none")
    }

    /// The VM could not be reached (VM, `gone: …` or `unreachable: …`): what an earlier collect took (PREV's items
    /// [`kept`], their files still there: HAVE) stays as it was, and each other item the collect takes (FILES) is that
    /// word, so the look says why for each bundle rather than that it is missing.
    pub fn lost(vm: &str, files: &[String], prev: Option<&Collect>, have: impl Fn(&str) -> bool) -> Collect {
        Collect {
            vm: vm.to_string(),
            items: files
                .iter()
                .map(|f| (f.clone(), kept(prev, f, &have).unwrap_or_else(|| vm.to_string())))
                .collect(),
            kernel: prev.and_then(|p| p.kernel.clone()),
            boot_id_differs: prev.and_then(|p| p.boot_id_differs),
        }
    }
}

/// What an earlier collect already took of FILE, which a later one keeps and never takes again, removes or lists
/// otherwise: `ok` whenever FILE is at its final path (HAVE), whatever the manifest (PREV) says or lacks (a file gets
/// there only by the rename of a whole `.part`, after its exec succeeded, so it is a success even when the collector
/// died before collect.json said so: review round 3, finding 2); else PREV's `none`. Anything else (failed, over the
/// cap, gone, unreachable, not listed) is taken again.
pub fn kept(prev: Option<&Collect>, file: &str, have: impl Fn(&str) -> bool) -> Option<String> {
    if have(file) {
        return Some("ok".into());
    }
    (prev?.items.get(file)?.as_str() == "none").then(|| "none".into())
}

/// Whether `after` starts the VM again and collects (finding 4): the command started, its VM's disk is still there
/// and not every item came back, and the last collect did not settle it. A collect settles it when it reached the VM
/// and each item is ok, none or over the cap (collecting again would find the same), or when msb confirmed it has no
/// such VM. No collect, one that failed an item, or a VM that could not be reached: collected again. `run`'s status
/// has nothing to do with it.
pub fn needs_recovery(started: bool, disk: bool, collected: bool, last: Option<&Collect>) -> bool {
    if !started || !disk || collected {
        return false;
    }
    match last {
        None => true,
        Some(c) if c.vm.starts_with("gone:") => false,
        Some(c) if c.vm != "collected" => true,
        Some(c) => c
            .items
            .values()
            .any(|v| !(v == "ok" || v == "none" || v.starts_with("over cap"))),
    }
}

/// What `cleanup` may remove of the VM. Its disk holds commits only a collect can take out, so the VM goes only once
/// every item was collected, or when the command never started (nothing of the run's is in it).
pub fn may_remove_vm(collected: bool, started: bool) -> bool {
    collected || !started
}

/// The bundles go only once core's msblook staged them all (`msb/look/staged`): until then they are the commits.
pub fn may_remove_bundles(staged: bool) -> bool {
    staged
}

/// The `after` event for a clone: bwrap's, with the host's look (core's msblook.py) giving the clone's fields, and
/// what pot's proxy refused (`denials`, `loopback`) from its log, `proxy_log` (`RUNDIR/proxy.log`; empty when the run
/// had no network or no log); nothing sealed in a clone.
pub fn after_event(
    l: &Launch,
    looked: serde_json::Value,
    proxy_log: &str,
) -> Result<serde_json::Value, String> {
    let (denials, loopback) = pot_backend::helpers::proxy_refusals(proxy_log);
    let mut ev = serde_json::json!({ "ev": "after", "by": "host", "commits": [], "unsigned": 0, "touches_host_run": [],
        "repo_kit_change": [], "root_repo_change": false, "new_git_metadata": [], "denials": denials,
        "loopback": loopback, "agent_config": [], "signs": l.host_signs, "sealed_left": [] });
    let serde_json::Value::Object(m) = looked else {
        return Err("the host's look printed no event".into());
    };
    for (k, v) in m.into_iter().filter(|(k, _)| CLONE_LOOKED.contains(&k.as_str())) {
        ev[k] = v;
    }
    Ok(ev)
}

/// What the host's look at a clone reports (bwrap's `clone_after`'s keys): the container's list.
const CLONE_LOOKED: &[&str] = &[
    "commits",
    "unsigned",
    "base",
    "refs",
    "refCommits",
    "scions",
    "gitlinks",
    "root_attention",
    "touches_host_run",
    "agent_config",
    "repo_kit_change",
    "root_repo_change",
    "new_git_metadata",
    "uncommitted",
    "size",
    "fetch_failed",
];

/// The git config keys the seed leaves out (`git config --get-regexp`'s, names as git prints them, lower case but the
/// subsection): every URL, a remote's, a submodule's, a mirror's.
pub const URL_KEYS: &str =
    r"^(remote\..*\.(url|pushurl)|submodule\..*\.url|url\..*\.(insteadof|pushinsteadof))$";

/// The submodule a `submodule.NAME.url` key names.
pub fn submodule_of_url(key: &str) -> Option<&str> {
    key.strip_prefix("submodule.")?
        .strip_suffix(".url")
        .filter(|n| !n.is_empty())
}

/// What the host helpers leave in `RUNDIR/msb/vsock` ([`crate::vsock::FOLDER`]): their sockets and the nix relay's
/// script. `cleanup` removes each (never through a link), whatever the VM's state.
pub const HELPER_FILES: &[&str] = &[
    "proxy.sock",
    "relay.sock",
    "git.sock",
    "nix.sock",
    pot_backend::helpers::NIX_SCRIPT,
];

/// The record of the host helpers `run` started (`msb/helpers.json`, [`pot_backend::sessions`]): written before the
/// first starts, again as each is spawned; removed only once a teardown confirmed every one of them, and every process
/// of its session, gone.
pub const HELPERS_RECORD: &str = "helpers.json";

/// ARGV started as the leader of a session of its own: util-linux's `setsid`, beside the config's SETPRIV (nix/root.nix
/// takes both from util-linux's `bin/`), which execs ARGV in place, so the pid `run` spawned is the leader's.
pub fn in_session(setpriv: &str, argv: &[String]) -> Vec<String> {
    let setsid = std::path::Path::new(setpriv).with_file_name("setsid");
    std::iter::once(setsid.to_string_lossy().into_owned())
        .chain(argv.iter().cloned())
        .collect()
}

/// `after`'s line when the helpers' teardown is not confirmed (T): it stays pending (75), and no recovery runs, so no
/// recovered VM reaches a helper that survived. None: confirmed gone.
pub fn helpers_left(t: &pot_backend::sessions::Teardown) -> Option<String> {
    use pot_backend::sessions::Teardown;
    match t {
        Teardown::Done => None,
        Teardown::Left(p) => Some(format!(
            "a helper of the run's still runs (pid {}): recovery waits until it is gone",
            pids(p)
        )),
        Teardown::Unknown(e) => Some(format!(
            "whether the run's helpers are gone can't be told ({e}): recovery waits until it can"
        )),
    }
}

/// `cleanup`'s line when the helpers' teardown is not confirmed (T): the sockets' folder VS is kept, and cleanup
/// exits 1. None: confirmed gone.
pub fn helpers_kept(t: &pot_backend::sessions::Teardown, vs: &std::path::Path) -> Option<String> {
    use pot_backend::sessions::Teardown;
    match t {
        Teardown::Done => None,
        Teardown::Left(p) => Some(format!(
            "kept {}: a helper of the run's still runs (pid {})",
            vs.display(),
            pids(p)
        )),
        Teardown::Unknown(e) => Some(format!(
            "kept {}: whether the run's helpers are gone can't be told ({e})",
            vs.display()
        )),
    }
}

fn pids(p: &[i32]) -> String {
    p.iter().map(ToString::to_string).collect::<Vec<_>>().join(" ")
}

/// What `cleanup` removes of `msb/` beside the VM's disk and the bundles, in order: `create.argv` always; the holder's
/// record once the holder ended (`holder_ended`); the plan, the marks, the name and the sockets' folder only once the VM
/// is gone for certain (`vm_gone`) and no helper of the run's is left (`helpers_gone`): `after` recovers from the plan, and
/// a recovered VM's routes still name the folder. `proxy.log`, `bindings.log` and `denials` (in the run folder) stay.
pub fn cleanup_removals(holder_ended: bool, vm_gone: bool, helpers_gone: bool) -> Vec<&'static str> {
    let mut v = vec!["create.argv"];
    if holder_ended {
        v.push("holder");
    }
    if vm_gone {
        v.extend(["plan.json", "started", "created", "name"]);
        if helpers_gone {
            v.push("vsock");
        }
    }
    v
}

/// `msb` says this, exit 1, of a name it does not have: a stop or a removal of it is done.
pub fn not_found(stderr: &str) -> bool {
    stderr.contains("sandbox not found")
}

/// A process of this run's VM: its program is msb's own file and its arguments are `machine … --name NAME …`.
pub fn is_machine(cmdline: &[u8], name: &str) -> bool {
    let args: Vec<&[u8]> = cmdline.split(|b| *b == 0).collect();
    args.get(1) == Some(&&b"machine"[..])
        && args
            .windows(2)
            .any(|w| w[0] == b"--name" && w[1] == name.as_bytes())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_are_random_and_read_back_strictly() {
        let n = vm_name("7446", [0xde, 0xad, 0x00, 0x1f]);
        assert_eq!(n, "pot-7446-dead001f");
        assert!(is_vm_name(&n));
        for bad in [
            "pot-7446-dead001",
            "pot-7446-DEAD001f",
            "x-7446-dead001f",
            "pot-74467-dead001f",
            "pot-7446-dead001f\n",
            "pot--dead001f",
            "--name",
        ] {
            assert!(!is_vm_name(bad), "{bad}");
        }
    }

    /// The cleanup's table: the VM goes once collected, or when nothing started; the bundles once staged.
    #[test]
    fn what_cleanup_may_remove() {
        assert!(may_remove_vm(true, true));
        assert!(may_remove_vm(false, false));
        assert!(!may_remove_vm(false, true));
        assert!(may_remove_vm(true, false));
        assert!(may_remove_bundles(true));
        assert!(!may_remove_bundles(false));
    }

    #[test]
    fn complete_only_when_every_item_came_back() {
        let mut c = Collect {
            vm: "collected".into(),
            ..Collect::default()
        };
        c.items.insert("top.bundle".into(), "ok".into());
        c.items.insert("scion-a.bundle".into(), "none".into());
        assert!(c.complete());
        c.items.insert("status.txt".into(), "over cap (5 bytes)".into());
        assert!(!c.complete());
        c.items.remove("status.txt");
        c.vm = "gone: crashed".into();
        assert!(!c.complete());
        let j = serde_json::to_value(&c).unwrap();
        assert_eq!(j["bootIdDiffers"], serde_json::Value::Null);
        assert_eq!(j["items"]["top.bundle"], "ok");
    }

    /// Recovery follows the collect's state, never the status: a failed item, an unreachable VM or no collect at all
    /// is collected again; a collect that settled it (ok, none, over the cap) or a VM msb confirmed gone is not.
    #[test]
    fn when_after_collects_again() {
        let with = |vm: &str, item: &str| {
            let mut c = Collect {
                vm: vm.into(),
                ..Collect::default()
            };
            c.items.insert("top.bundle".into(), item.into());
            c.items.insert("status.txt".into(), "ok".into());
            c
        };
        assert!(needs_recovery(true, true, false, None));
        assert!(needs_recovery(
            true,
            true,
            false,
            Some(&with("collected", "failed: exit 1"))
        ));
        assert!(needs_recovery(
            true,
            true,
            false,
            Some(&with("unreachable: msb start: x", "unreachable: msb start: x"))
        ));
        assert!(!needs_recovery(
            true,
            true,
            false,
            Some(&with("collected", "over cap (9 bytes)"))
        ));
        assert!(!needs_recovery(
            true,
            true,
            false,
            Some(&with("gone: msb has no such VM", "gone: msb has no such VM"))
        ));
        assert!(!needs_recovery(true, true, true, None));
        assert!(!needs_recovery(false, true, false, None));
        assert!(!needs_recovery(true, false, false, None));
        let l = Collect::lost(
            "gone: x",
            &["top.bundle".into(), "scion-a%2Fb.bundle".into()],
            None,
            |_| false,
        );
        assert_eq!(l.items["scion-a%2Fb.bundle"], "gone: x");
        assert!(!l.complete());
    }

    /// A later collect keeps what an earlier one took (an ok item whose file is there, a none) and takes the rest
    /// again; a VM unreachable later never replaces those entries (review round 2, finding 1).
    #[test]
    fn a_later_collect_keeps_what_came_back() {
        let mut prev = Collect {
            vm: "collected".into(),
            kernel: Some("6.12.118".into()),
            ..Collect::default()
        };
        for (f, v) in [
            ("top.bundle", "ok"),
            ("status.txt", "ok"),
            ("gits.z", "none"),
            ("scion-a.bundle", "failed: exit 1"),
            ("scion-b.bundle", "over cap (9 bytes)"),
        ] {
            prev.items.insert(f.into(), v.into());
        }
        let have = |f: &str| f == "top.bundle";
        assert_eq!(kept(Some(&prev), "top.bundle", have).as_deref(), Some("ok"));
        assert_eq!(
            kept(Some(&prev), "status.txt", have),
            None,
            "its file is gone: taken again"
        );
        assert_eq!(kept(Some(&prev), "gits.z", have).as_deref(), Some("none"));
        assert_eq!(kept(Some(&prev), "scion-a.bundle", have), None);
        assert_eq!(kept(Some(&prev), "scion-b.bundle", have), None);
        // a file at its final path is a success the manifest never recorded (the collector died after the rename):
        // kept with no manifest, with a stale entry, or none for it
        assert_eq!(kept(None, "top.bundle", have).as_deref(), Some("ok"));
        let mut stale = prev.clone();
        stale.items.insert("top.bundle".into(), "failed: exit 1".into());
        assert_eq!(kept(Some(&stale), "top.bundle", have).as_deref(), Some("ok"));
        stale.items.remove("top.bundle");
        assert_eq!(kept(Some(&stale), "top.bundle", have).as_deref(), Some("ok"));
        let gone = Collect::lost("gone: msb has no such VM", &["top.bundle".into()], None, have);
        assert_eq!(
            gone.items["top.bundle"], "ok",
            "a VM gone never leaves a whole bundle unlisted"
        );
        let files: Vec<String> = prev.items.keys().cloned().collect();
        let l = Collect::lost("unreachable: msb start: x", &files, Some(&prev), have);
        assert_eq!(l.items["top.bundle"], "ok");
        assert_eq!(l.items["gits.z"], "none");
        assert_eq!(l.items["scion-a.bundle"], "unreachable: msb start: x");
        assert_eq!(l.items["status.txt"], "unreachable: msb start: x");
        assert_eq!(l.kernel.as_deref(), Some("6.12.118"));
        assert!(!l.complete());
    }

    /// Only the clone fields of the look reach the event, over bwrap's defaults; the denials and loopback are the
    /// proxy log's (a forged `denials` in the look never reaches it).
    #[test]
    fn the_after_event_takes_only_the_clones_fields() {
        let l: Launch = serde_json::from_value(serde_json::json!({ "argv": ["x"], "cwd": "/", "home": "/h",
            "user": "u", "group": "g", "uid": 1, "gid": 1, "hostSigns": true }))
        .unwrap();
        let looked =
            serde_json::json!({ "commits": ["abc"], "uncommitted": 2, "ev": "forged", "denials": ["x"] });
        let ev = after_event(&l, looked.clone(), "").unwrap();
        assert_eq!(ev["ev"], "after");
        assert_eq!(ev["commits"], serde_json::json!(["abc"]));
        assert_eq!(ev["uncommitted"], 2);
        assert_eq!(ev["denials"], serde_json::json!([]));
        assert_eq!(ev["loopback"], serde_json::json!([]));
        assert_eq!(ev["signs"], true);
        assert!(after_event(&l, serde_json::json!([]), "").is_err());
        let log = "ALLOW example.com:443\nDENY evil.example:443\nDENY evil.example:443\nDENY (malformed)\n\
                   LOOPBACK localhost:8080 127.0.0.1\nLOOPBACK odd\n";
        let ev = after_event(&l, looked, log).unwrap();
        assert_eq!(
            ev["denials"],
            serde_json::json!([{ "host": "(malformed)", "count": 1 }, { "host": "evil.example:443", "count": 2 }])
        );
        assert_eq!(
            ev["loopback"],
            serde_json::json!([{ "host": "localhost:8080", "address": "127.0.0.1", "count": 1 }])
        );
    }

    /// What cleanup removes of msb/: the plan and the sockets' folder only with the VM gone, the folder only with no
    /// helper left; the helpers' logs and denials are never in it.
    #[test]
    fn cleanups_removals() {
        assert_eq!(cleanup_removals(false, false, true), ["create.argv"]);
        assert_eq!(cleanup_removals(true, false, true), ["create.argv", "holder"]);
        assert_eq!(
            cleanup_removals(true, true, true),
            [
                "create.argv",
                "holder",
                "plan.json",
                "started",
                "created",
                "name",
                "vsock"
            ]
        );
        assert_eq!(
            cleanup_removals(false, true, false),
            ["create.argv", "plan.json", "started", "created", "name"]
        );
        for v in [cleanup_removals(true, true, true), HELPER_FILES.to_vec()] {
            for kept in ["proxy.log", "bindings.log", "denials", "home", "look"] {
                assert!(!v.contains(&kept), "{kept}");
            }
        }
        // every socket the routes name, and the nix relay's script
        for p in crate::vsock::PORTS {
            assert!(HELPER_FILES.contains(&p.sock), "{}", p.sock);
        }
        assert!(HELPER_FILES.contains(&"nix-relay"));
    }

    /// msb network review 1, finding 3: the helpers' teardown as `after` and `cleanup` take it. Confirmed gone: on.
    /// Still running, or not told: `after` stays pending (its line says why, no recovery runs) and `cleanup` keeps
    /// the folder, naming the pids or why it can't tell.
    #[test]
    fn a_helper_not_confirmed_gone_keeps_after_pending_and_cleanup_nonzero() {
        use pot_backend::sessions::Teardown;
        let vs = std::path::Path::new("/r/msb/vsock");
        assert_eq!(helpers_left(&Teardown::Done), None);
        assert_eq!(helpers_kept(&Teardown::Done, vs), None);
        assert_eq!(
            helpers_left(&Teardown::Left(vec![12, 13])).as_deref(),
            Some("a helper of the run's still runs (pid 12 13): recovery waits until it is gone")
        );
        assert_eq!(
            helpers_kept(&Teardown::Left(vec![12, 13]), vs).as_deref(),
            Some("kept /r/msb/vsock: a helper of the run's still runs (pid 12 13)")
        );
        let unknown = Teardown::Unknown("/proc/7/stat: Permission denied".into());
        assert_eq!(
            helpers_left(&unknown).as_deref(),
            Some(
                "whether the run's helpers are gone can't be told (/proc/7/stat: Permission denied): recovery waits \
                 until it can"
            )
        );
        assert_eq!(
            helpers_kept(&unknown, vs).as_deref(),
            Some(
                "kept /r/msb/vsock: whether the run's helpers are gone can't be told (/proc/7/stat: Permission denied)"
            )
        );
        // the record is never what cleanup's removals take: only a confirmed teardown removes it
        assert!(!cleanup_removals(true, true, true).contains(&HELPERS_RECORD));
        assert!(!HELPER_FILES.contains(&HELPERS_RECORD));
    }

    /// Each helper starts as the leader of a session of its own: util-linux's setsid (beside the config's setpriv)
    /// before its argv.
    #[test]
    fn each_helper_starts_in_a_session_of_its_own() {
        let argv: Vec<String> = ["/py", "-I", "proxy.py"].map(String::from).to_vec();
        assert_eq!(
            in_session("/nix/store/u-util-linux-bin/bin/setpriv", &argv),
            ["/nix/store/u-util-linux-bin/bin/setsid", "/py", "-I", "proxy.py"]
        );
    }

    #[test]
    fn a_names_run() {
        assert_eq!(run_of("pot-7446-dead001f"), Some("7446"));
        assert_eq!(run_of("pot-7446"), None);
        assert_eq!(run_of("other-7446-dead001f"), None);
    }

    /// The seed's configs lose every URL key and no other: a submodule's name is read back from its URL key.
    #[test]
    fn the_seeds_url_keys() {
        assert_eq!(submodule_of_url("submodule.scions/sub.url"), Some("scions/sub"));
        assert_eq!(submodule_of_url("submodule.a.b.url"), Some("a.b"));
        assert_eq!(submodule_of_url("remote.origin.url"), None);
        assert_eq!(submodule_of_url("submodule..url"), None);
        assert!(URL_KEYS.contains(r"remote\..*\.(url|pushurl)") && URL_KEYS.contains(r"url\..*\.(insteadof"));
    }

    #[test]
    fn machines_by_name() {
        assert!(is_machine(
            b"/s/bin/msb\0machine\0--name\0pot-7446-dead001f\0--sandbox-id\x001\0",
            "pot-7446-dead001f"
        ));
        assert!(!is_machine(
            b"/s/bin/msb\0machine\0--name\0pot-7446-dead001e\0",
            "pot-7446-dead001f"
        ));
        assert!(!is_machine(
            b"/s/bin/msb\0exec\0--name\0pot-7446-dead001f\0",
            "pot-7446-dead001f"
        ));
        assert!(not_found("error: sandbox not found: pot-7446-dead001f\n"));
    }
}
