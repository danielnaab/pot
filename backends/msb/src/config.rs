//! The backend's `--config` (JSON, written by pot's root: mkRoot's `msb`): the pinned msb and what wraps it, the guest
//! image, the store paths every run sees, the programs of the clone's round trip and the VM's limits. Unknown keys are
//! refused; `./NAME` is the config file's folder's.

use std::path::Path;

use serde::Deserialize;

#[derive(Debug, Default, Clone, Deserialize)]
#[serde(deny_unknown_fields, rename_all = "camelCase")]
pub struct Config {
    /// The pinned msb (`bin/msb`), an absolute path: never one found on `PATH`.
    pub msb: Option<String>,
    /// The version it must report (`msb --version`), "0.8.5".
    pub msb_version: Option<String>,
    /// A file of store paths: msb's closure, bound read-only into the bubblewrap that wraps every msb process.
    pub msb_closure: Option<String>,
    /// The guest kernel's release (libkrunfw's), which every run checks in the guest before its command starts.
    pub guest_kernel: Option<String>,
    /// KVM's device (default `/dev/kvm`).
    pub kvm: Option<String>,
    /// bubblewrap, which wraps every msb process.
    pub bwrap: Option<String>,
    /// The guest's image (an uncompressed image archive) and the reference it is loaded as.
    pub image: Option<String>,
    pub image_ref: Option<String>,
    /// Store paths every run sees, as bwrap's config names them.
    pub sh: Option<String>,
    pub shell: Option<String>,
    pub env: Option<String>,
    pub cacert: Option<String>,
    pub terminfo: Option<String>,
    pub tzdir: Option<String>,
    /// A file of store paths, one a line: the closure of the above.
    pub base_closure: Option<String>,
    /// The clone's round trip: git and tar run on the host (tar of pot's clone; git in pot's staging) and in the guest
    /// (the seed's check, the collect), util-linux's mount in the guest (the pins); `guestClosure` their closure, shared
    /// into the guest beside the run's.
    pub git: Option<String>,
    pub tar: Option<String>,
    pub mount: Option<String>,
    pub guest_closure: Option<String>,
    /// The host's look: `python -I -S PINS clone|before GIT RUNDIR` at prepare, `python -I -S MSBLOOK GIT RUNDIR` after.
    pub python: Option<String>,
    pub pins: Option<String>,
    pub msblook: Option<String>,
    /// The network and the relays (bwrap's names): pot's proxy and broker (`python -I -S PROXY|BROKER …`, on the host),
    /// the shims' `shim.py` (in the guest, with python, both under `shimClosure`), socat (the guest's relays, a real
    /// file under a path of `netClosure`; and the host's nix relay) and util-linux's setpriv (the nix relay's
    /// `--pdeathsig`; `setsid` beside it starts the guest's relays). `netClosure` joins the guest's store with any
    /// route, `shimClosure` with status.relay or git.fetch.
    pub proxy: Option<String>,
    pub broker: Option<String>,
    pub shim: Option<String>,
    pub socat: Option<String>,
    pub setpriv: Option<String>,
    pub net_closure: Option<String>,
    pub shim_closure: Option<String>,
    /// The VM's limits: vCPUs, memory, disk (`4G`, `512M`), the command's time (`12h`, `30m`, `90s`) and the bundles'
    /// total size.
    pub cpus: Option<u32>,
    pub memory: Option<String>,
    pub disk: Option<String>,
    pub max_duration: Option<String>,
    pub bundle_max: Option<String>,
}

/// Why msb is never looked up on PATH (QA B2, as the container's engine): a repository's `bin`, or a run, could put
/// one there.
pub const NOT_FROM_PATH: &str = "(pot-msb never runs an msb it finds on PATH)";

/// The same for bubblewrap, which confines every msb process.
pub const BWRAP_NOT_FROM_PATH: &str = "(pot-msb never runs a bubblewrap it finds on PATH)";

/// The limits, parsed, with the defaults.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Limits {
    pub cpus: u32,
    /// Bytes.
    pub memory: u64,
    pub disk: u64,
    pub bundle_max: u64,
    /// Seconds.
    pub max_duration: u64,
}

/// msb's own deadline is the command's and this much more: a backstop that ends a VM whose pot-msb is gone (its disk
/// is kept for the recovering `after`).
pub const BACKSTOP_SECS: u64 = 30 * 60;

/// A size: digits and an optional K, M, G or T (powers of 1024).
pub fn size(s: &str) -> Option<u64> {
    let s = s.trim();
    let (num, mult) = match s.chars().last()? {
        'K' | 'k' => (&s[..s.len() - 1], 1u64 << 10),
        'M' | 'm' => (&s[..s.len() - 1], 1 << 20),
        'G' | 'g' => (&s[..s.len() - 1], 1 << 30),
        'T' | 't' => (&s[..s.len() - 1], 1 << 40),
        _ => (s, 1),
    };
    if num.is_empty() || !num.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    num.parse::<u64>().ok()?.checked_mul(mult).filter(|n| *n > 0)
}

/// A duration: digits and s, m or h.
pub fn duration(s: &str) -> Option<u64> {
    let s = s.trim();
    let mult = match s.chars().last()? {
        's' => 1,
        'm' => 60,
        'h' => 3600,
        _ => return None,
    };
    let num = &s[..s.len() - 1];
    if num.is_empty() || !num.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    num.parse::<u64>().ok()?.checked_mul(mult).filter(|n| *n > 0)
}

/// A size as msb reads it (`-m`, `--root-disk`): whole MiB.
pub fn mib(bytes: u64) -> String {
    format!("{}M", bytes.div_ceil(1 << 20))
}

/// A size as people read it: `9.1 GB` (decimal, one digit), as pot's messages say sizes.
#[allow(clippy::cast_precision_loss)] // shown to one digit
pub fn human(bytes: u64) -> String {
    let b = bytes as f64;
    if b >= 1e9 {
        format!("{:.1} GB", b / 1e9)
    } else if b >= 1e6 {
        format!("{:.1} MB", b / 1e6)
    } else {
        format!("{bytes} bytes")
    }
}

impl Config {
    pub fn limits(&self) -> Result<Limits, String> {
        let get = |v: &Option<String>, key: &str, default: &str, parse: fn(&str) -> Option<u64>| {
            let s = v.as_deref().unwrap_or(default);
            parse(s).ok_or_else(|| format!("the backend's --config has {key} = {s:?}: not a {}", what(key)))
        };
        let cpus = self.cpus.unwrap_or(2);
        if cpus == 0 {
            return Err("the backend's --config has cpus = 0".into());
        }
        Ok(Limits {
            cpus,
            memory: get(&self.memory, "memory", "4G", size)?,
            disk: get(&self.disk, "disk", "16G", size)?,
            bundle_max: get(&self.bundle_max, "bundleMax", "2G", size)?,
            max_duration: get(&self.max_duration, "maxDuration", "12h", duration)?,
        })
    }

    /// msb's program: the config's, an absolute path that is a file.
    pub fn msb(&self) -> Result<&str, String> {
        program(self.msb.as_deref(), "msb")
    }

    /// bubblewrap's program: the config's, an absolute path that is a file.
    pub fn bwrap(&self) -> Result<&str, String> {
        program(self.bwrap.as_deref(), "bwrap")
    }

    pub fn kvm(&self) -> &str {
        self.kvm.as_deref().unwrap_or("/dev/kvm")
    }
}

fn what(key: &str) -> &'static str {
    if key == "maxDuration" {
        "duration (12h, 30m, 90s)"
    } else {
        "size (4G, 512M)"
    }
}

fn not_from_path(name: &str) -> &'static str {
    if name == "bwrap" {
        BWRAP_NOT_FROM_PATH
    } else {
        NOT_FROM_PATH
    }
}

fn program<'a>(p: Option<&'a str>, name: &str) -> Result<&'a str, String> {
    match p {
        None => Err(format!(
            "the backend's --config names no {name} program: give its absolute path {}",
            not_from_path(name)
        )),
        Some(p) if !p.starts_with('/') => Err(format!(
            "the backend's --config names {name} {p:?}: give its absolute path {}",
            not_from_path(name)
        )),
        Some(p) if !Path::new(p).is_file() => Err(format!("{name}: can't run {p}: not found")),
        Some(p) => Ok(p),
    }
}

/// A closure file's store paths, one a line.
pub fn closure_lines(file: &str, what: &str) -> Result<Vec<String>, String> {
    Ok(std::fs::read_to_string(file)
        .map_err(|e| format!("can't read the {what} closure {file}: {e}"))?
        .lines()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(String::from)
        .collect())
}

/// Read the config at PATH (none: the empty config, which proves nothing). `./NAME` and `../NAME` are the config's
/// folder's, never the caller's working directory.
pub fn read(path: Option<&Path>) -> Result<Config, String> {
    let Some(path) = path else {
        return Ok(Config::default());
    };
    let text = std::fs::read_to_string(path)
        .map_err(|e| format!("can't read the backend's --config {}: {e}", path.display()))?;
    let mut cfg: Config = serde_json::from_str(&text)
        .map_err(|e| e.to_string())
        .and_then(pot_backend::policy::decode)
        .map_err(|e| format!("the backend's --config {}: {e}", path.display()))?;
    let dir = std::path::absolute(path)
        .map_err(|e| format!("the backend's --config {}: {e}", path.display()))?
        .parent()
        .map(Path::to_path_buf)
        .unwrap_or_default();
    for p in [
        &mut cfg.msb,
        &mut cfg.bwrap,
        &mut cfg.msb_closure,
        &mut cfg.image,
        &mut cfg.kvm,
        &mut cfg.base_closure,
        &mut cfg.guest_closure,
        &mut cfg.python,
        &mut cfg.pins,
        &mut cfg.msblook,
        &mut cfg.git,
        &mut cfg.tar,
        &mut cfg.mount,
        &mut cfg.proxy,
        &mut cfg.broker,
        &mut cfg.shim,
        &mut cfg.socat,
        &mut cfg.setpriv,
        &mut cfg.net_closure,
        &mut cfg.shim_closure,
    ]
    .into_iter()
    .flatten()
    {
        if let Some(rest) = p.strip_prefix("./") {
            *p = dir.join(rest).to_string_lossy().into_owned();
        } else if p.starts_with("../") {
            *p = dir.join(&*p).to_string_lossy().into_owned();
        }
    }
    Ok(cfg)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sizes_and_durations() {
        assert_eq!(size("4G"), Some(4 << 30));
        assert_eq!(size("512M"), Some(512 << 20));
        assert_eq!(size("1024"), Some(1024));
        assert_eq!(size("2k"), Some(2048));
        for bad in ["", "G", "4GB", "-1G", "1.5G", "0", "0G", "99999999999999T"] {
            assert_eq!(size(bad), None, "{bad}");
        }
        assert_eq!(duration("12h"), Some(43_200));
        assert_eq!(duration("30m"), Some(1800));
        assert_eq!(duration("90s"), Some(90));
        for bad in ["", "12", "h", "1d", "0s", "1.5h"] {
            assert_eq!(duration(bad), None, "{bad}");
        }
        assert_eq!(mib(4 << 30), "4096M");
        assert_eq!(mib(1), "1M");
        assert_eq!(human(9_100_000_000), "9.1 GB");
    }

    #[test]
    fn the_limits_default_and_refuse_what_they_cant_read() {
        let l = Config::default().limits().unwrap();
        assert_eq!(
            l,
            Limits {
                cpus: 2,
                memory: 4 << 30,
                disk: 16 << 30,
                bundle_max: 2 << 30,
                max_duration: 43_200
            }
        );
        let c = Config {
            memory: Some("lots".into()),
            ..Config::default()
        };
        assert_eq!(
            c.limits().unwrap_err(),
            "the backend's --config has memory = \"lots\": not a size (4G, 512M)"
        );
        let c = Config {
            max_duration: Some("1d".into()),
            ..Config::default()
        };
        assert!(c.limits().unwrap_err().contains("not a duration"));
    }

    #[test]
    fn an_unknown_key_is_refused_and_dot_paths_are_the_configs() {
        let d = std::env::temp_dir().join(format!("pot-msb-config-{}", std::process::id()));
        let _ = pot_backend::files::remove_tree(&d);
        std::fs::create_dir(&d).unwrap();
        std::fs::write(d.join("c.json"), r#"{"msb": "./bin/msb", "other": 1}"#).unwrap();
        let e = read(Some(&d.join("c.json"))).unwrap_err();
        assert!(e.ends_with("unknown field `other`"), "{e}");
        std::fs::write(
            d.join("c.json"),
            r#"{"msb": "./bin/msb", "cpus": 4, "proxy": "./proxy.py", "broker": "./broker.py", "shim": "./shim.py",
                "socat": "./socat", "setpriv": "./setpriv", "netClosure": "./net.txt", "shimClosure": "./shim.txt"}"#,
        )
        .unwrap();
        let c = read(Some(&d.join("c.json"))).unwrap();
        assert_eq!(c.msb.unwrap(), d.join("bin/msb").to_string_lossy());
        // the network's and the relays' keys, bwrap's names
        for (got, want) in [
            (&c.proxy, "proxy.py"),
            (&c.broker, "broker.py"),
            (&c.shim, "shim.py"),
            (&c.socat, "socat"),
            (&c.setpriv, "setpriv"),
            (&c.net_closure, "net.txt"),
            (&c.shim_closure, "shim.txt"),
        ] {
            assert_eq!(got.as_deref().unwrap(), d.join(want).to_string_lossy(), "{want}");
        }
        pot_backend::files::remove_tree(&d).unwrap();
    }

    /// QA B2: msb is never one on PATH: a bare name, or none, is refused.
    #[test]
    fn msb_is_never_taken_from_path() {
        let c = Config {
            msb: Some("msb".into()),
            ..Config::default()
        };
        assert_eq!(
            c.msb().unwrap_err(),
            "the backend's --config names msb \"msb\": give its absolute path (pot-msb never runs an msb it finds on PATH)"
        );
        assert!(
            Config::default()
                .msb()
                .unwrap_err()
                .contains("names no msb program")
        );
        let b = Config {
            bwrap: Some("bwrap".into()),
            ..Config::default()
        };
        assert_eq!(
            b.bwrap().unwrap_err(),
            "the backend's --config names bwrap \"bwrap\": give its absolute path (pot-msb never runs a bubblewrap it finds on PATH)"
        );
    }
}
