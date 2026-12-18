# pot.lib.mkRoot: a root as data (design §1, §13.1), and its `pot`.
#
#   pot.lib.mkRoot {
#     pkgs;                         # the root's nixpkgs (--package builds from it alone)
#     grantsFile ? "~/.config/pot/grants.json";   # host-only, hidden from every run (D7)
#     stateDir ? "~/.local/state/pot";             # runs, logs, caches, state: hidden
#     contexts ? { };               # added to, or changing, host inspect work dispatch (§5)
#     defaultContext ? "work";
#     kits ? { };                   # root kits, by name ("claude-code@personal", "daniel")
#     defaultInstance ? { };        # per kit, the instance chosen with no @NAME, --instance or caller match
#                                   # ({ claude-code = "personal"; })
#     agentMarkers ? [ ];           # variables that mean an agent is the caller, beyond the floor
#                                   # (CODEX_SANDBOX, CLAUDECODE) and the kits' own agent.markers
#     hidden ? [ ];                 # beyond pot's defaults (Appendix B)
#     sealedProtect ? [ "**/.pi" ]; # protected folders that are sealed under bubblewrap (v2.19.1): their entries
#                                   # read-only, and a new entry the run's alone (pi's settings lock)
#     tools ? [ ];                  # packages on every run's PATH, after the standard set
#     bindings ? { };               # bindings.<capability>."<selector>" (§7.2; carried out from milestone 2)
#     rootRepos ? [ ];              # the root's source repositories: work refuses them (D13, D23)
#     repoKits ? { };               # repo kits for repositories with no pot-kits of their own, by origin pattern
#     inspect ? { };                # inspect.home: what inspect reads in ~ (replaces [ "~/src" ])
#     caBundle ? null;              # a CA bundle (a path), at /etc/ssl/certs/ca-certificates.crt in runs
#     limits ? { };                 # the resource scope of runs without a terminal: { memoryMax = "50%"; tasksMax = 2048; }
#     clones ? { };                 # dispatch clones kept: { keepDays = 14; maxSize = "20G"; } (never unfetched commits)
#     container ? null;             # Linux: the container backend too (pot phase 2): { engine = "podman" | "docker";
#                                   # program (an absolute path, or a package with bin/ENGINE; podman's default
#                                   # pkgs.podman, docker's required: never the engine on PATH);
#                                   # image ? docker's empty image (localhost/pot-empty:1) }
#     msb ? null;                   # x86_64 Linux and aarch64-darwin: the msb backend too (a microVM per run, KVM or
#                                   # Hypervisor.framework; dispatch clones only): { cpus ? 2; memory ? "4G"; disk ? "16G";
#                                   # maxDuration ? "12h"; bundleMax ? "2G"; guestTools ? null; }, named by a context's
#                                   # backend = "msb". guestTools (macOS only): pkgs: [ … ], called with the guest's package
#                                   # set (pkgs.pkgsLinux): the packages on a VM run's PATH in place of tools, each built
#                                   # when a run needs it, never with the root; one with no aarch64-linux build is a gap
#     defaultBackend ? null;        # the backend of a context whose backend is "auto": bubblewrap (Seatbelt on
#                                   # Darwin) unless "container" (never "msb", which runs dispatch clones only)
#     releaseSigners ? null;        # 0.6.0: an allowed_signers file (a path): a changed source that only moves pins
#                                   # to release tags these signers signed keeps its grant (never the repository's)
#     edgeSigners ? null;           # 0.8.0: an allowed_signers file (a path): with edge, a changed source that only
#                                   # moves pins to commits on a paired branch that these signers signed keeps its grant
#     edge ? { };                   # 0.8.0: which repo kit may follow which provider's branch, by the repo kit's
#                                   # identity without repo: ({ "host/o/consumer" = [ { url; branch = "main"; } ]; })
#   }
#
# The result is the root's `pot` (passthru.root: the manifest; passthru.backend: the bubblewrap
# backend: bubblewrap on Linux, Seatbelt on Darwin; passthru.containerBackend: the container backend, or null;
# passthru.msbBackend: the msb backend, or null).
# Kit manifests are checked when it builds (compose.py validate).
{ potSrc, containerFor, msbFor }:
let potSrc0 = potSrc; in

{ pkgs
, name ? "default"
, grantsFile ? "~/.config/pot/grants.json"
, stateDir ? "~/.local/state/pot"
, contexts ? { }
, defaultContext ? "work"
, kits ? { }
, defaultInstance ? { }
, defaultAccount ? null
, agentMarkers ? [ ]
, hidden ? [ ]
, sealedProtect ? [ "**/.pi" ]
, tools ? [ ]
, bindings ? { }
, rootRepos ? [ ]
, repoKits ? { }
, inspect ? { }
, caBundle ? null
, limits ? { }
, clones ? { }
, container ? null
, msb ? null
, defaultBackend ? null
, releaseSigners ? null
, edgeSigners ? null
, edge ? { }
}:

let
  lib = pkgs.lib;
  # pot's programs, byte-compiled for this root's python (v2.18.0): each start (pot, its backend steps, a wrapped
  # command's) skips compiling them again; unchecked-hash, as a store path's mtime says nothing
  potSrc = pkgs.runCommand "pot-compiled" { } ''
    cp -r ${potSrc0} $out && chmod -R u+w $out
    ${pkgs.python3}/bin/python3 -m compileall -q --invalidation-mode unchecked-hash $out
  '';
  kitLib = import ../lib/kit.nix { inherit lib; };
  darwin = pkgs.stdenv.hostPlatform.isDarwin;
  python = pkgs.python3;
  # defaultAccount (v2.15.0's): deprecated in v2.16.0, gone in v2.17.0; the argument stays only to say so
  defaultInstance' = if defaultAccount == null then defaultInstance
    else throw "pot.lib.mkRoot: defaultAccount is gone (v2.17.0): defaultInstance.<kit> = \"NAME\"";
  # the floor every run gets, which a root's hidden adds to and cannot remove: agents' folders and
  # credential stores, and their configuration in a workspace
  baseHidden = [ "~/.claude" "~/.claude.json" "~/.pi/agent/auth.json" "~/.pi/agent/mcp-auth.json" "~/.codex/auth.json" "~/.local/share/opencode/auth.json" ];
  baseProtect = [ "**/.claude" "**/.pi" "**/.codex" ];
  # pot grant refuses under an agent whatever kits the root has: the floor of agent markers
  baseAgentMarkers = [ "CODEX_SANDBOX" "CLAUDECODE" ];
  # every defaultInstance.<kit> names a kit the root applies under instances, and one of them
  instancesOf = base: map (n: lib.removePrefix "${base}@" n) (lib.filter (lib.hasPrefix "${base}@") (lib.attrNames kits));
  badDefaults = lib.concatLists (lib.mapAttrsToList (base: inst:
    let have = instancesOf base; in
    lib.optional (!(lib.elem inst have))
      (if have == [ ] then "defaultInstance.${base}: the root has no kit ${base}@NAME (kits: ${lib.concatStringsSep ", " (lib.attrNames kits)})"
       else "defaultInstance.${base} = \"${inst}\": the root declares ${lib.concatMapStringsSep ", " (i: "${base}@${i}") have}"))
    defaultInstance');
  limits' = { memoryMax = "50%"; tasksMax = 2048; } // limits;
  clones' = { keepDays = 14; maxSize = "20G"; } // clones;
  badLimits = lib.attrNames (removeAttrs limits [ "memoryMax" "tasksMax" ]) ++ lib.attrNames (removeAttrs clones [ "keepDays" "maxSize" ]);
  reservedContexts = [ "explain" "why" "grant" "review" "init" "run" "serve" "runs" "doctor" ];
  badContexts = lib.filter (n: lib.elem n reservedContexts) (lib.attrNames contexts);

  # §8: the standard set, first on every run's PATH (a root adds any other command to `tools`;
  # in a repository with a pot-kits bundle, its bin/ carries the producer's own tools)
  # (by attribute name: the msb backend's guest on macOS gets the same attributes' aarch64-linux builds)
  standardAttrs = [ "bashInteractive" "coreutils" "findutils" "gnugrep" "gnused" "gawk" "diffutils" "less" "gitMinimal"
    "which" "file" "tree" "ripgrep" "fd" "jq" "curl" "gnutar" "gzip" "unzip" "xz" "gnupatch" "python3" "just" "gh" ];
  standard = map (n: pkgs.${n}) standardAttrs;
  inspectTools = with pkgs; lib.optionals (!darwin) [ procps iproute2 lsof systemdMinimal ];


  netwrap = pkgs.writeShellScript "pot-net" ''
    # inside a run with network: the proxy's socket as 127.0.0.1:3128, listening before the command
    # starts (0100007F:0C38 0A is 127.0.0.1:3128, LISTEN, in /proc/net/tcp)
    ${pkgs.socat}/bin/socat -lf /dev/null TCP-LISTEN:3128,bind=127.0.0.1,fork,reuseaddr UNIX-CONNECT:/run/pot/proxy.sock &
    listening() {
      local _ local state
      while read -r _ local _ state _; do [ "$local $state" != "0100007F:0C38 0A" ] || return 0; done </proc/net/tcp
      return 1
    }
    for _ in {1..300}; do
      ! listening || exec "$@"
      ${pkgs.coreutils}/bin/sleep 0.01
    done
    echo "pot: the network relay (socat) did not start" >&2
    exit 1
  '';
  bpf = pkgs.runCommand "pot-tiocsti.bpf" { nativeBuildInputs = [ (pkgs.python3.withPackages (p: [ p.seccomp ])) ]; } ''
    python3 ${potSrc}/tiocsti.py $out
  '';
  closureOf = n: roots: pkgs.runCommand n { } "cp ${pkgs.closureInfo { rootPaths = roots; }}/store-paths $out";
  # what the Linux backends share, by bwrap's config names (the container backend's config takes the same names)
  linuxConfig = {
    python = "${python}/bin/python3";
    proxy = "${potSrc}/proxy.py";
    broker = "${potSrc}/broker.py";
    shim = "${potSrc}/shim.py";
    socat = "${pkgs.socat}/bin/socat";
    sh = "${pkgs.bashInteractive}/bin/sh";
    shell = "${pkgs.bashInteractive}/bin/bash";
    env = "${pkgs.coreutils}/bin/env";
    cacert = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
    terminfo = "${pkgs.ncurses}/share/terminfo";
    tzdir = "${pkgs.tzdata}/share/zoneinfo";
    git = "${pkgs.gitMinimal}/bin/git";
    baseClosure = closureOf "pot-base-closure" [ pkgs.bashInteractive pkgs.coreutils pkgs.cacert pkgs.ncurses pkgs.tzdata ];
    netClosure = closureOf "pot-net-closure" [ netwrap ];
    # fetch-back's upload-pack, sandboxed: git's closure only
    gitClosure = closureOf "pot-git-closure" [ pkgs.gitMinimal ];
  };
  backendConfig = pkgs.writeText "pot-bwrap.json" (builtins.toJSON (linuxConfig // {
    bwrap = "${pkgs.bubblewrap}/bin/bwrap";
    inherit bpf netwrap;
    fd = "${pkgs.fd}/bin/fd";
    find = "${pkgs.findutils}/bin/find";
  }));
  backend = pkgs.writeShellScriptBin "pot-backend-bwrap" ''exec ${python}/bin/python3 -I -c 'import sys; sys.path.insert(0, "${potSrc}"); import bwrap; sys.exit(bwrap.main(sys.argv[1:]))' --config ${backendConfig} "$@"'';

  # pot phase 2: the container backend (backends/container, pot-container), when the root offers it. Its config is
  # bwrap's shared names (above) plus the engine, core's pins.py (the host's look at a write run) and the shims'
  # closure (python's and pot's, for the status.relay and git.fetch bindings); see docs/reference/container.md#inputs.
  # socat is named by its real file (bin/socat is a link to socat1, and the entry runs the file under netClosure)
  engines = [ "podman" "docker" ];
  containerKeys = [ "engine" "program" "image" ];
  badContainer = if container == null then null
    else if !(builtins.isAttrs container) then "pot.lib.mkRoot: container is { engine; program; image; }"
    else if removeAttrs container containerKeys != { } then
      "pot.lib.mkRoot: container is { engine; program; image; } (not ${lib.concatStringsSep ", " (lib.attrNames (removeAttrs container containerKeys))})"
    else if !(lib.elem (container.engine or null) engines) then
      "pot.lib.mkRoot: container.engine is \"podman\" or \"docker\" (not ${builtins.toJSON (container.engine or null)})"
    else if darwin then
      "pot.lib.mkRoot: container: the container backend binds the host's /nix/store, so it is Linux's (this root is ${pkgs.stdenv.hostPlatform.system}'s)"
    # QA B2: the root pins the engine; pot never runs one it finds on PATH (where a repository's bin, or a run, can
    # put a program of its own). podman's default is this nixpkgs' podman; docker's program is given
    else if container.engine == "docker" && (container.program or null) == null then
      "pot.lib.mkRoot: container.program: give docker's program (pkgs.docker-client, or an absolute path such as \"/run/current-system/sw/bin/docker\"): pot never runs an engine it finds on PATH"
    else if (container.program or null) != null && !(lib.isDerivation container.program)
      && !(lib.hasPrefix "/" (toString container.program)) then
      "pot.lib.mkRoot: container.program = ${builtins.toJSON (toString container.program)}: give an absolute path or a package (pot never runs an engine it finds on PATH)"
    else null;
  engineProgram = p: if lib.isDerivation p then "${p}/bin/${container.engine}" else toString p;
  enginePath = engineProgram (if (container.program or null) != null then container.program else pkgs.podman);
  containerConfig = pkgs.runCommand "pot-container.json" {
    nativeBuildInputs = [ python ];
    config = builtins.toJSON (linuxConfig // {
      inherit (container) engine;
      pins = "${potSrc}/pins.py";
      shimClosure = closureOf "pot-shim-closure" [ python potSrc ];
      ${container.engine} = enginePath;
    } // lib.optionalAttrs ((container.image or null) != null) { image = container.image; });
    passAsFile = [ "config" ];
  } ''
    python3 -I -c 'import json, os, sys
    c = json.load(open(sys.argv[1])); c["socat"] = os.path.realpath(c["socat"])
    json.dump(c, open(sys.argv[2], "w"), indent=1, sort_keys=True)' "$configPath" $out
  '';
  containerBackend = pkgs.writeShellScriptBin "pot-backend-container"
    ''exec ${containerFor pkgs}/bin/pot-container --config ${containerConfig} "$@"'';
  # the msb backend (backends/msb, pot-msb): a microVM per run under the pinned msb (nix/msb.nix), when the root offers
  # it. Every msb process runs in bubblewrap; the guest boots a tiny image (below) and sees the store through a
  # read-only share; the clone travels in over exec's stdin and its commits come back as bundles, which core's
  # msblook.py stages (docs/reference/msb.md). x86_64 Linux, and Apple-silicon macOS (below), in this release (msb.nix
  # pins those builds).
  msbKeys = [ "cpus" "memory" "disk" "maxDuration" "bundleMax" "guestTools" ];
  system = pkgs.stdenv.hostPlatform.system;
  msbSystems = [ "x86_64-linux" "aarch64-darwin" ];
  size = v: builtins.isString v && builtins.match "[1-9][0-9]*[KMGT]?" v != null;
  badMsb = if msb == null then null
    else if !(builtins.isAttrs msb) then "pot.lib.mkRoot: msb is { cpus; memory; disk; maxDuration; bundleMax; guestTools; }"
    else if removeAttrs msb msbKeys != { } then
      "pot.lib.mkRoot: msb is { cpus; memory; disk; maxDuration; bundleMax; guestTools; } (not ${lib.concatStringsSep ", " (lib.attrNames (removeAttrs msb msbKeys))})"
    else if !(lib.elem system msbSystems) then
      "pot.lib.mkRoot: msb: the msb backend's msb is pinned for x86_64-linux and aarch64-darwin only in this release (this root is ${system}'s)"
    else if !(builtins.isInt (msb.cpus or 2) && (msb.cpus or 2) >= 1) then
      "pot.lib.mkRoot: msb.cpus is a whole number of vCPUs, 1 or more (not ${builtins.toJSON msb.cpus})"
    else if !(lib.all (k: size (msb.${k} or "1G")) [ "memory" "disk" "bundleMax" ]) then
      "pot.lib.mkRoot: msb.memory, msb.disk and msb.bundleMax are sizes such as \"4G\" (a number, then K, M, G or T)"
    else if !(builtins.isString (msb.maxDuration or "12h") && builtins.match "[1-9][0-9]*[smh]" (msb.maxDuration or "12h") != null) then
      "pot.lib.mkRoot: msb.maxDuration is a duration such as \"12h\" (a number, then s, m or h)"
    else if (msb.guestTools or null) != null && !darwin then
      "pot.lib.mkRoot: msb.guestTools is macOS's (its guest is aarch64-linux): a Linux root's VM runs the host's own packages, so give them in tools"
    else if (msb.guestTools or null) != null && !(builtins.isFunction msb.guestTools) then
      "pot.lib.mkRoot: msb.guestTools is a function of the guest's package set: pkgs: [ pkgs.ripgrep … ]"
    else if !(builtins.isList guestToolsGiven) then
      "pot.lib.mkRoot: msb.guestTools returns a list of packages: pkgs: [ pkgs.ripgrep … ]"
    else if badGuestTools != [ ] then
      "pot.lib.mkRoot: msb.guestTools gives packages, not ${lib.concatStringsSep ", " badGuestTools}"
    else null;
  msb' = { cpus = 2; memory = "4G"; disk = "16G"; maxDuration = "12h"; bundleMax = "2G"; }
    // (if msb == null then { } else removeAttrs msb [ "guestTools" ]);
  msbPkg = import ./msb.nix { inherit pkgs; };
  # the guest's image: nothing of its own but the files a boot and a user need (fakeNss's /etc passwd, group and
  # nsswitch.conf, as real files: the run's setup appends the caller to them, and a link into the store would name
  # the read-only share) and empty folders; no store path, as the store comes from the share. Uncompressed: msb
  # loads no gzip archive
  msbImage = pkgs.dockerTools.buildImage ({
    name = "pot-msb-${name}";
    extraCommands = ''
      mkdir -p etc root tmp run home nix/store var/empty
      chmod 755 . && chmod 1777 tmp && chmod 700 root
      printf 'root:x:0:0:root:/root:/bin/sh\nnobody:x:65534:65534:nobody:/var/empty:/bin/false\n' > etc/passwd
      printf 'root:x:0:\nnogroup:x:65534:\n' > etc/group
      printf 'passwd: files\ngroup: files\nhosts: files dns\n' > etc/nsswitch.conf
      chmod 644 etc/passwd etc/group etc/nsswitch.conf
    '';
    compressor = "none";
  # on macOS the guest is aarch64-linux (dockerTools would name darwin's own architecture otherwise)
  } // lib.optionalAttrs darwin { architecture = "arm64"; });
  # with the network and the relays (bwrap's names, as the container's): pot's proxy and broker run on the host, the
  # shims (python, shim.py: shimClosure) and socat (netClosure) in the guest; socat by its real file, as the
  # container's; setpriv for the host's nix relay (util-linux's bin/, where setsid is too)
  msbConfig = if darwin then msbConfigDarwin else pkgs.runCommand "pot-msb.json" {
    nativeBuildInputs = [ python ];
    config = builtins.toJSON {
      inherit (linuxConfig) python sh shell env cacert terminfo tzdir baseClosure git proxy broker shim socat netClosure;
      msb = "${msbPkg}/bin/msb";
      msbVersion = msbPkg.version;
      msbClosure = closureOf "pot-msb-closure" [ msbPkg ];
      inherit (msbPkg) guestKernel;
      bwrap = "${pkgs.bubblewrap}/bin/bwrap";
      image = "${msbImage}";
      imageRef = "localhost/pot-msb-${name}:${msbImage.imageTag}";
      # git runs on the host (staging) and in the guest (the seed's check, collect); tar on both; mount in the guest
      tar = "${pkgs.gnutar}/bin/tar";
      mount = "${pkgs.util-linux}/bin/mount";
      guestClosure = closureOf "pot-msb-guest-closure" [ pkgs.gitMinimal pkgs.gnutar pkgs.util-linux ];
      pins = "${potSrc}/pins.py";
      msblook = "${potSrc}/msblook.py";
      shimClosure = closureOf "pot-shim-closure" [ python potSrc ];
      setpriv = "${pkgs.util-linux}/bin/setpriv";
      inherit (msb') cpus memory disk maxDuration bundleMax;
    };
    passAsFile = [ "config" ];
  } ''
    python3 -I -c 'import json, os, sys
    c = json.load(open(sys.argv[1])); c["socat"] = os.path.realpath(c["socat"])
    json.dump(c, open(sys.argv[2], "w"), indent=1, sort_keys=True)' "$configPath" $out
  '';
  # On Apple-silicon macOS (lead decisions 1-3 of the macOS slice; the composition slice's): the guest is
  # aarch64-linux, and every program it runs is this nixpkgs' aarch64-linux build (pkgs.pkgsLinux), fetched from the
  # binary cache: no Linux builder. What pot makes for the guest is built on the Mac: the image (above) and the closure
  # lists; a run's guest store, one folder holding exactly the run's closure, which its VM sees as its /nix/store
  # through one read-only share, is built by core at run time with guestStoreExpr (./guest-store.nix). The config
  # names each program by its side: msb, python (pins, msblook, the proxy, the broker), git (staging) and tar (the
  # seed, GNU tar) are the host's darwin builds; sh, shell, env, cacert, terminfo, tzdir, mount, socat, shim and the
  # guest* keys are the guest's Linux paths. The run's own Seatbelt profile around msb is pot-msb's (sandboxExec,
  # msbSigningId); its short links (msb's 104-byte socket paths) are under shortDir, which keeps the root's ~.
  pkgsLinux = pkgs.pkgsLinux;
  guestSystem = pkgsLinux.stdenv.hostPlatform.system;
  guestBase = with pkgsLinux; [ bashInteractive coreutils cacert ncurses tzdata ];
  guestUtils = with pkgsLinux; [ gitMinimal gnutar util-linux ];
  guestNet = [ pkgsLinux.socat ];
  guestShim = [ pkgsLinux.python3 potSrc ];
  guestStandard = map (n: pkgsLinux.${n}) standardAttrs;
  # every run's part of the guest's store: the standard set and the backend's own closures (the config's base, guest,
  # net and shim closures are in it)
  guestClosure = closureOf "pot-guest-root-closure" (guestStandard ++ guestBase ++ guestUtils ++ guestNet ++ guestShim);
  # the guest store's expression: ./guest-store.nix applied to this root's darwin bash and coreutils, by their store
  # paths (no nixpkgs is evaluated when core builds a run's store); `import EXPR { list = FILE; }`
  guestStoreExpr = pkgs.writeText "pot-guest-store.nix" ''
    # pot's guest store for the msb backend on macOS (mkRoot): import THIS { list = FILE; }, FILE one store path per line
    { list }:
    import ${./guest-store.nix} {
      bash = builtins.storePath "${pkgs.bash}";
      coreutils = builtins.storePath "${pkgs.coreutils}";
    } (map builtins.storePath (builtins.filter (l: builtins.isString l && l != "") (builtins.split "\n" (builtins.readFile list))))
  '';
  # msb.guestTools, called with the guest's package set: each entry is realised by core when a run needs it, so the
  # root never builds one (drv and out carry no context); one with no aarch64-linux build, or that does not evaluate
  # for it, is a gap entry and never fails the root
  guestToolsGiven = if darwin && builtins.isFunction (msb.guestTools or null) then msb.guestTools pkgsLinux else [ ];
  badGuestTools = lib.concatLists (lib.imap1 (i: p: let r = builtins.tryEval (lib.isDerivation p); in
    lib.optional (r.success && !r.value) "item ${toString i} (${builtins.typeOf p})") guestToolsGiven);
  unavailable = p: let m = p.meta or { }; in
    if !(lib.meta.availableOn pkgsLinux.stdenv.hostPlatform p) then "meta.platforms"
    else if m.broken or false then "meta.broken"
    else if m.unfree or false then "meta.license: unfree"
    else if m.insecure or false || (m.knownVulnerabilities or [ ]) != [ ] then "meta.knownVulnerabilities"
    else null;
  guestToolEntry = i: p: let
    name = (builtins.tryEval (lib.getName p)).value or null;
    available = builtins.tryEval (p.meta.available or true);
    why = builtins.tryEval (unavailable p);
    drv = builtins.tryEval (builtins.unsafeDiscardStringContext p.drvPath);
    out = builtins.tryEval (builtins.unsafeDiscardStringContext "${p}");
    label = if name == null || name == false then "msb.guestTools item ${toString i}" else name;
    # an unavailable package's drvPath throws: its reason comes first
  in if !available.success then { name = label; gap = "does not evaluate for ${guestSystem}"; }
    else if !available.value then { name = label;
      gap = "not available for ${guestSystem}${lib.optionalString (why.success && why.value != null) " (${why.value})"}"; }
    else if !(drv.success && out.success) then { name = label; gap = "does not evaluate for ${guestSystem}"; }
    # out is the default output's path (as tools'), output its name when it is not "out" (curl's is "bin")
    else { name = label; drv = drv.value; out = out.value; }
      // lib.optionalAttrs ((p.outputName or "out") != "out") { output = p.outputName; };
  guestToolEntries = lib.imap1 guestToolEntry guestToolsGiven;
  msbConfigDarwin = pkgs.runCommand "pot-msb.json" {
    nativeBuildInputs = [ python ];
    config = builtins.toJSON {
      msb = "${msbPkg}/bin/msb";
      msbVersion = msbPkg.version;
      msbSigningId = msbPkg.signingId;
      inherit (msbPkg) guestKernel;
      image = "${msbImage}";
      imageRef = "localhost/pot-msb-${name}:${msbImage.imageTag}";
      # the host's
      python = "${python}/bin/python3";
      proxy = "${potSrc}/proxy.py";
      broker = "${potSrc}/broker.py";
      pins = "${potSrc}/pins.py";
      msblook = "${potSrc}/msblook.py";
      git = "${pkgs.gitMinimal}/bin/git";
      tar = "${pkgs.gnutar}/bin/tar";
      sandboxExec = "/usr/bin/sandbox-exec";
      shortDir = "${toString stateDir}/m";
      # the guest's
      sh = "${pkgsLinux.bashInteractive}/bin/sh";
      shell = "${pkgsLinux.bashInteractive}/bin/bash";
      env = "${pkgsLinux.coreutils}/bin/env";
      cacert = "${pkgsLinux.cacert}/etc/ssl/certs/ca-bundle.crt";
      terminfo = "${pkgsLinux.ncurses}/share/terminfo";
      tzdir = "${pkgsLinux.tzdata}/share/zoneinfo";
      mount = "${pkgsLinux.util-linux}/bin/mount";
      socat = "${pkgsLinux.socat}/bin/socat";
      shim = "${potSrc}/shim.py";
      guestGit = "${pkgsLinux.gitMinimal}/bin/git";
      guestTar = "${pkgsLinux.gnutar}/bin/tar";
      guestPython = "${pkgsLinux.python3}/bin/python3";
      # removed with WP3 (the backend on this branch still reads them): the root-wide guest store and the standard
      # set's darwin-to-Linux map; a run's store is core's (guestStoreExpr)
      guestPackages = lib.listToAttrs (lib.zipListsWith (h: l: { name = builtins.unsafeDiscardStringContext "${h}"; value = "${l}"; })
        standard guestStandard);
      guestStore = "${pkgs.runCommand "pot-msb-guest-store-${name}" { } ''
        mkdir $out
        while read -r p; do cp -a --reflink=auto "$p" "$out/"; done < ${guestClosure}
      ''}";
      baseClosure = closureOf "pot-msb-base-closure" guestBase;
      guestClosure = closureOf "pot-msb-guest-closure" guestUtils;
      netClosure = closureOf "pot-msb-net-closure" guestNet;
      shimClosure = closureOf "pot-msb-shim-closure" guestShim;
      inherit (msb') cpus memory disk maxDuration bundleMax;
    };
    passAsFile = [ "config" ];
  } ''
    python3 -I -c 'import json, os, sys
    c = json.load(open(sys.argv[1])); c["socat"] = os.path.realpath(c["socat"])
    json.dump(c, open(sys.argv[2], "w"), indent=1, sort_keys=True)' "$configPath" $out
  '';
  msbBackend = pkgs.writeShellScriptBin "pot-backend-msb" ''exec ${msbFor pkgs}/bin/pot-msb --config ${msbConfig} "$@"'';
  offered = (if darwin then [ "seatbelt" ] else [ "bubblewrap" ] ++ lib.optional (container != null) "container")
    ++ lib.optional (msb != null) "msb";
  hint = lib.optionalString (container == null && !darwin) " (container = { engine = \"podman\"; } offers the container backend)";
  msbHint = lib.optionalString (msb == null && (!darwin || lib.elem system msbSystems)) " (msb = { } offers the msb backend)";
  badBackend = lib.optional (defaultBackend == "msb")
      "pot.lib.mkRoot: defaultBackend = \"msb\": the msb backend runs dispatch clones only, and the default backend runs every context: name it in a context (contexts.vm = { extends = \"dispatch\"; backend = \"msb\"; })"
    ++ lib.optional (defaultBackend != null && defaultBackend != "msb" && !(lib.elem defaultBackend offered))
      "pot.lib.mkRoot: defaultBackend = ${builtins.toJSON defaultBackend}: the root offers ${lib.concatStringsSep ", " offered}${hint}"
    ++ lib.concatLists (lib.mapAttrsToList (n: c: let b = c.backend or "auto"; in
      lib.optional (builtins.isAttrs c && b != "auto" && !(lib.elem b offered))
        "pot.lib.mkRoot: contexts.${n}: backend = ${builtins.toJSON b}: the root offers ${lib.concatStringsSep ", " offered}${if b == "msb" then msbHint else hint}") contexts);

  # pot inside a run: explain and why from /run/pot/policy.json, and (v2.18.0) the wrappers' entry, which (v2.20.0)
  # asks the run's broker for a sibling; the backend stays named, as before
  inner = pkgs.writeText "pot-inner.json" (builtins.toJSON ({ inner = true; }
    // lib.optionalAttrs (!darwin) { backend = "${backend}/bin/pot-backend-bwrap"; }));
  # v2.20.0: a directory as stdin (python refuses to start with one) is /dev/null: it carries no data, and a sibling
  # never gets the caller's directory (it would reach what the sibling's own view hides)
  potInner = pkgs.writeShellScriptBin "pot" ''
    [ ! -d /dev/stdin ] || exec </dev/null
    exec ${python}/bin/python3 -I -c 'import sys; sys.path.insert(0, "${potSrc}"); import pot; pot.entry(sys.argv[1:])' ${inner} "$@"
  '';

  # macOS: the Seatbelt backend (seatbelt.py, /usr/bin/sandbox-exec). Its profile is written at start, from
  # policy.json; what a run reads of the store is the closure, as with bubblewrap. No netwrap (the run's
  # network is the proxy's port on the loopback) and no seccomp filter (the profile denies TIOCSTI).
  seatbeltConfig = pkgs.writeText "pot-seatbelt.json" (builtins.toJSON {
    python = "${python}/bin/python3";
    proxy = "${potSrc}/proxy.py";
    broker = "${potSrc}/broker.py";
    shim = "${potSrc}/shim.py";
    socat = "${pkgs.socat}/bin/socat";
    sh = "${pkgs.bashInteractive}/bin/sh";
    shell = "${pkgs.bashInteractive}/bin/bash";
    env = "${pkgs.coreutils}/bin/env";
    cacert = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
    terminfo = "${pkgs.ncurses}/share/terminfo";
    tzdir = "${pkgs.tzdata}/share/zoneinfo";
    fd = "${pkgs.fd}/bin/fd";
    find = "${pkgs.findutils}/bin/find";
    git = "${pkgs.gitMinimal}/bin/git";
    # the shims run pot's python, so the base closure holds it
    baseClosure = closureOf "pot-base-closure" [ pkgs.bashInteractive pkgs.coreutils pkgs.cacert pkgs.ncurses pkgs.tzdata python ];
    gitClosure = closureOf "pot-git-closure" [ pkgs.gitMinimal pkgs.coreutils ];
  });
  seatbelt = pkgs.writeShellScriptBin "pot-backend-seatbelt" ''exec ${python}/bin/python3 -I -c 'import sys; sys.path.insert(0, "${potSrc}"); import seatbelt; sys.exit(seatbelt.main(sys.argv[1:]))' --config ${seatbeltConfig} "$@"'';

  # kit.packages, tools' old name: gone at the source in v2.17.0
  noPackages = file: k: if builtins.isAttrs k && k ? packages
    then throw "pot: ${file}: packages is tools' old name, gone in v2.17.0: give tools" else k;
  kitManifests = lib.mapAttrs (n: k: let file = "the root (programs.pot.kits.${n})"; in
    kitLib.manifest { kit = noPackages file k; inherit file; }) kits;
  repoKitManifests = lib.mapAttrs (n: k: let file = "the root (programs.pot.repoKits.\"${n}\")"; in
    kitLib.manifest { kit = noPackages file k; inherit file; }) repoKits;
  kitRoots = lib.concatLists (lib.mapAttrsToList (_: k: kitLib.roots k) kits);
  closure = closureOf "pot-root-closure" (standard ++ tools ++ inspectTools ++ kitRoots ++ [ potInner ]
    ++ lib.optional (caBundle != null) caBundle);

  manifest = {
    version = 1;
    inherit name grantsFile stateDir defaultContext rootRepos bindings darwin agentMarkers baseHidden baseProtect baseAgentMarkers
      sealedProtect;
    defaultInstance = defaultInstance';
    limits = { memoryMax = toString limits'.memoryMax; tasksMax = toString limits'.tasksMax; };
    clones = { keepDays = clones'.keepDays; maxSize = toString clones'.maxSize; };
    contexts = contexts;
    kits = kitManifests;
    repoKits = repoKitManifests;
    hidden = hidden;
    inspect = inspect;
    standard = map toString standard;
    standardNames = lib.unique (map (p: p.meta.mainProgram or (lib.getName p)) standard);
    tools = map toString tools;
    inspectTools = map toString inspectTools;
    caBundle = if caBundle == null then null else "${caBundle}";
    releaseSigners = if releaseSigners == null then null else "${releaseSigners}";
    edgeSigners = if edgeSigners == null then null else "${edgeSigners}";
    inherit edge;
    sshKeygen = if releaseSigners == null && edgeSigners == null then null else "${pkgs.openssh}/bin/ssh-keygen";
    system = pkgs.stdenv.hostPlatform.system;
    git = "${pkgs.gitMinimal}/bin/git";
    nixpkgs = builtins.unsafeDiscardStringContext (toString pkgs.path);
    closure = "${closure}";
    potBin = "${potInner}/bin";
    shell = "bash";
    backends = (if darwin then { seatbelt = { kind = "seatbelt"; program = "${seatbelt}/bin/pot-backend-seatbelt"; }; }
      else { bubblewrap = { kind = "bwrap"; program = "${backend}/bin/pot-backend-bwrap"; }; }
        // lib.optionalAttrs (container != null) { container = { kind = "container"; program = "${containerBackend}/bin/pot-backend-container";
          inherit (container) engine; inherit enginePath; }; })
        // lib.optionalAttrs (msb != null) { msb = { kind = "msb"; program = "${msbBackend}/bin/pot-backend-msb"; }
          # on macOS a run's packages are the guest's system's, its store built per run from this expression
          // lib.optionalAttrs darwin { system = guestSystem; guestStoreExpr = "${guestStoreExpr}"; }; };
    defaultBackend = if defaultBackend != null then defaultBackend else if darwin then "seatbelt" else "bubblewrap";
  } // lib.optionalAttrs (darwin && msb != null) {
    # the guest's sources for a run whose system is the guest's: the standard set's Linux builds (in order), every
    # run's closure list, and msb.guestTools' entries ({ name; drv; out; output?; }, or { name; gap; })
    guest.${guestSystem} = {
      standard = map toString guestStandard;
      closure = "${guestClosure}";
      tools = guestToolEntries;
    };
  } // lib.optionalAttrs darwin {
    # the startup line names what a Seatbelt run lacks that a Linux one has (design §12.2); explain lists every lack
    usualGuarantees = [ "own-netns" "own-pidns" ];
  };
  rootJson = pkgs.runCommand "pot-root-${name}.json" {
    nativeBuildInputs = [ python ];
    manifest = builtins.toJSON manifest;
    passAsFile = [ "manifest" ];
  } ''
    python3 -I ${potSrc}/compose.py validate-root "$manifestPath"
    cp "$manifestPath" $out
  '';

  # pot phase 2, step 7 (docs/reference/release.md): the closure image, for a host without Nix. It holds every
  # store path a run of the root can bind (the root's closure; the base, network, shims' and git's closures) and
  # EXTRA's (a repository's resolved kits), and nothing outside /nix/store but /pot/store-paths, the list of them; it
  # has no configuration. Its pin (passthru.pin): its ID (the config's digest), its layers (their uncompressed
  # digests) and its name, from streaming it once; passthru.paths, the list.
  imageRoots = standard ++ tools ++ inspectTools ++ kitRoots ++ [ potInner python potSrc netwrap pkgs.socat
    pkgs.gitMinimal pkgs.bashInteractive pkgs.coreutils pkgs.cacert pkgs.ncurses pkgs.tzdata ]
    ++ lib.optional (caBundle != null) caBundle;
  imageFor = extra: let
    paths = closureOf "pot-image-store-paths" (imageRoots ++ extra);
    top = pkgs.runCommand "pot-image-top" { } "mkdir -p $out/pot && cp ${paths} $out/pot/store-paths";
    pin = pkgs.runCommand "pot-image-${name}.json" { nativeBuildInputs = [ python ]; }
      "${stream} | python3 -I ${./image.py} pin pot-root-${name} > $out";
    stream = pkgs.dockerTools.streamLayeredImage {
      name = "pot-root-${name}";
      contents = [ top ];
      config = { };
      passthru = { inherit paths pin; };
    };
  in stream;

  # the exported root (passthru.export, or passthru.exportWith { repoKits; grants; machine; }): a folder the workflow
  # carries to a host without Nix, which the release's `bin/pot --root ROOT` runs. repoKits: each { tree; kits; },
  # the git tree id of the repository's flake directory at the commit its pot-kits (kits, or null for none) was built
  # from (`git rev-parse HEAD:DIR`); grants: a grants file made with `pot grant` against this export, as MACHINE
  # (default "ci"), the machine every host that runs it is. passthru.image: its closure image, with the kits' paths.
  exportFor = { repoKits ? [ ], grants ? null, machine ? "ci" }: let
    kitOuts = lib.filter (k: k != null) (map (k: k.kits) repoKits);
    img = imageFor kitOuts;
    exported = manifest // {
      inherit machine;
      grantsFile = if grants == null then grantsFile else "./grants.json";
      backends = { };
      defaultBackend = "container";
      sshKeygen = null;
      export = { version = 1; image = "./image.json"; imagePaths = "./image-paths"; imageBins = "./image-bins";
        hostStore = "./store"; kits = "./kits.json"; config = "./container.json"; };
    };
    # the backend's config: what a run binds and runs, in the image (runGit: the git clone mode's look runs there);
    # the host's programs (python, proxy, broker, pins, git, the engine) are the host's and the release's, which
    # bin/pot names
    config = builtins.toJSON {
      inherit (linuxConfig) sh shell env cacert terminfo tzdir socat;
      shim = "${potSrc}/shim.py";
      runPython = linuxConfig.python;
      # clone mode's look runs the image's git in a container of its own (the host's git runs only in pot's staging)
      runGit = linuxConfig.git;
      store = "image";
      imagePaths = "./image-paths";
      hostStore = "./store";
    };
  in pkgs.runCommand "pot-export-${name}" {
    nativeBuildInputs = [ python ];
    kitsJson = builtins.toJSON (map (k: { inherit (k) tree; out = if k.kits == null then null else "${k.kits}"; }) repoKits);
    inherit config;
    root = builtins.toJSON exported;
    passAsFile = [ "kitsJson" "config" "root" ];
    passthru = { image = img; };
  } ''
    mkdir -p $out
    cp "$rootPath" $out/root.json
    cp "$kitsJsonPath" $out/kits.json
    cp ${img.passthru.paths} $out/image-paths
    cp ${img.passthru.pin} $out/image.json
    python3 -I ${./image.py} bins $out/image-paths > $out/image-bins
    python3 -I -c 'import json, os, sys
    c = json.load(open(sys.argv[1])); pin = json.load(open(sys.argv[2]))
    c["socat"] = os.path.realpath(c["socat"])
    c.update(imageId=pin["id"], imageLayers=pin["layers"], image=pin["ref"])
    json.dump(c, open(sys.argv[3], "w"), indent=1, sort_keys=True)' "$configPath" ${img.passthru.pin} $out/container.json
    ${lib.optionalString (grants != null) "cp ${grants} $out/grants.json"}
    python3 -I ${./image.py} mirror $out/root.json $out/store ${lib.escapeShellArgs ([ "${closure}" linuxConfig.sh
      linuxConfig.env linuxConfig.cacert "${potInner}/bin/pot" ]
      ++ lib.concatMap (k: [ "${k}/kit.json" "${k}/closure" "${k}/bin" ]) kitOuts)}
  '';
in
if badContexts != [ ] then throw "pot: mkRoot: a context may not be named like a pot verb: ${lib.concatStringsSep ", " badContexts}"
else if badLimits != [ ] then throw "pot.lib.mkRoot: limits is { memoryMax; tasksMax; } and clones { keepDays; maxSize; } (not ${lib.concatStringsSep ", " badLimits})"
else if badDefaults != [ ] then throw "pot.lib.mkRoot: ${lib.concatStringsSep "; " badDefaults}"
else if badContainer != null then throw badContainer
else if badMsb != null then throw badMsb
else if badBackend != [ ] then throw (lib.concatStringsSep "; " badBackend)
# share/pot/run-1 (v2.18.0): this pot takes `pot run`, the wrappers' entry; a wrapper looks for it beside the
# launcher's bin/pot, and runs its command unwrapped (with one line) under an older root's pot
else pkgs.runCommand "pot" {
  passthru = { root = manifest; inherit rootJson; backend = if darwin then seatbelt else backend;
    containerBackend = if container != null then containerBackend else null;
    msbBackend = if msb != null then msbBackend else null; }
    // lib.optionalAttrs (!darwin) { closureImage = imageFor [ ]; export = exportFor { }; exportWith = exportFor; };
  meta = { description = "pot: run a command under the root's policy (${name})"; mainProgram = "pot"; };
} ''
  mkdir -p $out/bin $out/share/pot
  cat > $out/bin/pot <<'EOF'
  #!${pkgs.runtimeShell}
  exec ${python}/bin/python3 -I -c 'import sys; sys.path.insert(0, "${potSrc}"); import pot; pot.entry(sys.argv[1:])' ${rootJson} "$@"
  EOF
  chmod +x $out/bin/pot
  echo "pot run --command NAME --manifest PATH -- ARGS" > $out/share/pot/run-1
  # pot's Rex module (docs/guides/rex.md), for a Rex config to require
  install -Dm644 ${../rex/pot.lua} $out/share/rex/pot.lua

''
