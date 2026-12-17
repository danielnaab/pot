//! The run's vsock routes (design §3): the only way out of the VM. Each is one port, guest to host only: for every
//! connection the guest makes to CID 2, PORT, msb's VMM connects to the route's host socket (msb 0.8.5's `--vsock
//! HOST_PATH:PORT`). A port the run carries out no route for is reset.
//!
//! The host sockets are the container's names, in `RUNDIR/msb/vsock/` (0700), which every msb of the run's VM sees
//! read-only at the fixed inner path [`INNER`] (`confine::VSOCK`): connecting is not a write, and the paths are short
//! whatever the run folder's length (`sun_path`'s 108 bytes). In the guest, [`crate::guest::RELAYS`] listens at each
//! route's guest end, as guest root, and relays every connection to its port.

use pot_backend::policy::Policy;
use serde::{Deserialize, Serialize};

/// Where every msb of the run's VM sees `RUNDIR/msb/vsock`.
pub const INNER: &str = "/pot-msb/vsock";

/// The host folder of the run's sockets, relative to the run folder.
pub const FOLDER: &str = "msb/vsock";

/// One port of the table: what the policy must carry for it, its host socket, its guest end.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[allow(clippy::struct_field_names)] // port: the vsock port, as msb names it
pub struct Port {
    pub port: u32,
    /// `network` (an effective network reach item), or the binding's capability.
    pub what: &'static str,
    /// The host socket in `RUNDIR/msb/vsock/` (the container's name, so the shared helpers know it).
    pub sock: &'static str,
    /// The guest's end, as [`crate::guest::RELAYS`] takes it: `tcp:PORT` (127.0.0.1:PORT) or `unix:NAME:PORT`
    /// (`/run/pot/NAME.sock`).
    pub guest: &'static str,
}

/// The table: pot's proxy on 127.0.0.1:3128, as every backend's run sees it; the broker's two sockets; the nix relay.
pub const PORTS: &[Port] = &[
    Port {
        port: 3128,
        what: "network",
        sock: "proxy.sock",
        guest: "tcp:3128",
    },
    Port {
        port: 3129,
        what: "status.relay",
        sock: "relay.sock",
        guest: "unix:relay:3129",
    },
    Port {
        port: 3130,
        what: "git.fetch",
        sock: "git.sock",
        guest: "unix:git:3130",
    },
    Port {
        port: 3131,
        what: "nix",
        sock: "nix.sock",
        guest: "unix:nix:3131",
    },
];

/// A route the run carries out: its port and host socket's name (in `RUNDIR/msb/vsock/`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Route {
    pub port: u32,
    pub sock: String,
}

impl Route {
    fn port(&self) -> Option<&'static Port> {
        PORTS.iter().find(|p| p.port == self.port && p.sock == self.sock)
    }
}

/// The routes the policy carries out, in the table's order: the proxy with any effective network reach item, each
/// binding's socket with its binding.
pub fn routes(p: &Policy) -> Vec<Route> {
    let net = p.effective("network").any(|n| n.class == "reach");
    PORTS
        .iter()
        .filter(|port| {
            if port.what == "network" {
                net
            } else {
                p.bindings.iter().any(|b| b.capability == port.what)
            }
        })
        .map(|port| Route {
            port: port.port,
            sock: port.sock.to_string(),
        })
        .collect()
}

/// msb `create`'s routes: `--vsock /pot-msb/vsock/NAME.sock:PORT` each.
#[cfg_attr(not(test), allow(dead_code))]
pub fn create_args(routes: &[Route]) -> Vec<String> {
    create_args_in(routes, INNER)
}

/// msb `create`'s routes, their sockets in DIR (Linux: [`INNER`]; macOS: the run's short link to `RUNDIR/msb/vsock`):
/// `--vsock DIR/NAME.sock:PORT` each.
pub fn create_args_in(routes: &[Route], dir: &str) -> Vec<String> {
    routes
        .iter()
        .flat_map(|r| ["--vsock".to_string(), format!("{dir}/{}:{}", r.sock, r.port)])
        .collect()
}

/// The guest's ends, [`crate::guest::RELAYS`]' last arguments. A route not in the table (a plan.json changed by hand)
/// has none.
pub fn guest_ends(routes: &[Route]) -> Vec<String> {
    routes
        .iter()
        .filter_map(Route::port)
        .map(|p| p.guest.to_string())
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The inner socket paths are short whatever the run folder's: well under `sun_path`'s 108 bytes.
    #[test]
    fn the_table_and_its_paths() {
        let ports: Vec<u32> = PORTS.iter().map(|p| p.port).collect();
        assert_eq!(ports, [3128, 3129, 3130, 3131]);
        for p in PORTS {
            let path = format!("{INNER}/{}", p.sock);
            assert!(path.len() <= 25, "{path}");
            let name = p.sock.strip_suffix(".sock").unwrap();
            if p.port == 3128 {
                assert_eq!(p.guest, "tcp:3128");
            } else {
                assert_eq!(p.guest, format!("unix:{name}:{}", p.port));
            }
        }
        let all: Vec<Route> = PORTS
            .iter()
            .map(|p| Route {
                port: p.port,
                sock: p.sock.into(),
            })
            .collect();
        assert_eq!(
            create_args(&all).join(" "),
            "--vsock /pot-msb/vsock/proxy.sock:3128 --vsock /pot-msb/vsock/relay.sock:3129 \
             --vsock /pot-msb/vsock/git.sock:3130 --vsock /pot-msb/vsock/nix.sock:3131"
        );
        assert_eq!(
            guest_ends(&all),
            ["tcp:3128", "unix:relay:3129", "unix:git:3130", "unix:nix:3131"]
        );
        // a route the table does not know has no guest end
        let odd = [Route {
            port: 22,
            sock: "proxy.sock".into(),
        }];
        assert!(guest_ends(&odd).is_empty());
    }
}
