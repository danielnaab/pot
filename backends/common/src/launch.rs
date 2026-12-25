//! launch.json: the launcher's facts, pot's other input to a backend. Until launch.json/1 is written it is read
//! leniently (pot adds fields without a version; core/pot.py `launch_facts` and the start of `inner_run`), and
//! only the fields below are used. A missing one stops `prepare`. Shared by pot's Rust backends; each keeps its own
//! `--config`.

use serde::Deserialize;

#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Launch {
    /// The command, run in the container.
    pub argv: Vec<String>,
    /// Its working directory: where the command starts (a workspace path, usually).
    pub cwd: String,
    /// The caller's home: the run's `HOME`, an empty tmpfs but for what the policy places there.
    pub home: String,
    /// The caller's user and group names, for the run's /etc/passwd and /etc/group.
    pub user: String,
    pub group: String,
    /// The caller's ids: the run's user (`--user`), and with podman the id `--userns=keep-id` keeps.
    pub uid: u32,
    pub gid: u32,
    /// The run's closure: the store paths it sees when the backend proves closure-store.
    #[serde(default)]
    pub closure: Vec<String>,
    /// The root's pot (a store path's bin/): `/run/pot/launcher`, and on `PATH`.
    #[serde(default)]
    pub pot_bin: Option<String>,
    /// Whether the host signs commits: the `after` event's `signs`.
    #[serde(default)]
    pub host_signs: bool,
    /// The caller's tmux pane, where the proxy shows a denial (with `hostTools.tmux`).
    #[serde(default)]
    pub pane: Option<String>,
    /// The host programs the helpers run: `tmux`, for the proxy's notices.
    #[serde(default)]
    pub host_tools: HostTools,
    /// The permanent fix a denial names (Info): the proxy's `--fix`.
    #[serde(default)]
    pub net_fix: Option<String>,
    /// A sibling's caller's run id: its proxy shows no one-run fix (`--sibling`).
    #[serde(default)]
    pub sibling_of: Option<serde_json::Value>,
    /// 0.3.0, with write access in place: each workspace's pins, as pot's core resolved them at the run's start.
    #[serde(default)]
    pub pins: Option<Vec<WsPins>>,
    /// v2.20.0: the host's pot as a sibling's host entry runs it (`pot run --sibling`), the children broker's
    /// `--entry`, when a children row has `how: sibling`. `None` (no root manifest): no children broker, as bwrap's.
    #[serde(default)]
    pub host_pot: Option<Vec<String>>,
    /// The top run's folder: the siblings' slots are under pot's state, named after it.
    #[serde(default)]
    pub tree: Option<String>,
    /// A sibling's or a pre-commit hook's `GIT_INDEX_FILE` and `GIT_PREFIX`, added to the run's environment last.
    #[serde(default)]
    pub hook_env: Option<std::collections::BTreeMap<String, String>>,
    /// Clone mode: the clone's base commit and its scions, as core's `prepare_clone` recorded them (bwrap's
    /// `clone_after` reads the same). Read leniently, as the rest of launch.json.
    #[serde(default)]
    pub clone: Option<CloneFacts>,
    /// The run's own guest store (`/nix/store/HASH-pot-guest-store`): a store path holding exactly the run's closure,
    /// written only for a run whose policy names a `system` (the msb backend on macOS, which shares it as the guest's
    /// `/nix/store` and checks it). A backend that does not use it refuses a run that names it.
    #[serde(default, rename = "guestStore")]
    pub guest_store: Option<String>,
}

/// launch.json's `clone`: the commit the clone was made at, and each submodule's git directory name (below
/// `.git/modules`: `a/modules/b` for a nested one, since 0.15.1), path and the commit the clone records for it.
#[derive(Debug, Clone, Default, Deserialize)]
pub struct CloneFacts {
    #[serde(default)]
    pub base: Option<String>,
    #[serde(default)]
    pub scions: Vec<Scion>,
}

/// One scion of a clone (launch.json's `clone.scions[]`).
#[derive(Debug, Clone, Deserialize)]
pub struct Scion {
    pub name: String,
    pub path: String,
    pub commit: String,
}

/// One workspace's pins (launch.json/1 `pins`): read strictly, since a key this backend does not know could narrow
/// the run.
#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WsPins {
    pub top: String,
    pub common: String,
    /// Folders bound writable onto themselves (mount points: not renamed or removed).
    pub dirs: Vec<String>,
    /// Paths bound read-only onto themselves.
    pub ro: Vec<Pin>,
    /// What `prepare` creates before it binds (each also in `ro`).
    pub placeholders: Vec<Placeholder>,
    /// The before look's start (read by core's pins.py, not here).
    #[allow(dead_code)]
    pub dotgits: Vec<String>,
    #[allow(dead_code)]
    pub named: Vec<String>,
    /// The outermost sealed folders.
    pub sealed: Vec<String>,
    /// A pin the sandbox can't make: the run stops with `message`.
    #[serde(default)]
    pub refused: Option<PinRefusal>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, serde::Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Kind {
    File,
    Folder,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Pin {
    pub path: String,
    pub kind: Kind,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Placeholder {
    pub path: String,
    pub kind: Kind,
    #[serde(default)]
    pub text: Option<String>,
}

// why and path are Info beside the message, which is what the run stops with
#[allow(dead_code)]
#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PinRefusal {
    pub why: String,
    pub path: String,
    pub message: String,
}

/// launch.json's `hostTools`: the host programs the helpers run, never the run: `tmux` (the proxy's notices), `ssh`
/// (git.fetch's broker), `workmux` (status.relay's broker) and `nix` (the nix relay, and its bin/ on the run's `PATH`).
#[derive(Debug, Clone, Default, Deserialize)]
pub struct HostTools {
    #[serde(default)]
    pub tmux: Option<String>,
    #[serde(default)]
    pub ssh: Option<String>,
    #[serde(default)]
    pub workmux: Option<String>,
    #[serde(default)]
    pub nix: Option<String>,
}
