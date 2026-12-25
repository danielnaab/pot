{
  description = "pot: run commands and agents in a sandbox whose reach each repository's kits ask for and a root grants";

  # pot is other flakes' input (a root's, and a producer's of pot-kits), so this flake.nix declares no
  # inputs.self.submodules (github: and path: inputs reject it). Its development-only inputs (the docs check's
  # knowledge-base-kit) are in dev/flake.nix, so no root or producer locks them.
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
  # crane builds pot's Rust code (backends/container, the container backend); it has no inputs of its own
  inputs.crane.url = "github:ipetkov/crane";

  outputs = { self, nixpkgs, crane, ... }:
    let
      lib = nixpkgs.lib;
      systems = [ "x86_64-linux" "aarch64-linux" "x86_64-darwin" "aarch64-darwin" ];
      forAll = f: lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
      # pot's programs (python, core/), alone in the store: a change elsewhere changes no root
      potSrc = builtins.path { path = ./core; name = "pot"; filter = p: _: lib.hasSuffix ".py" p; };
      # kitsFor (lib/kits-for.nix, contract pot-lib/1): a producer's kits as the bundle pot reads (pot-kits/1)
      kitsFor = import ./lib/kits-for.nix { inherit potSrc; potVersion = version; };
      mkRoot = import ./nix/root.nix { inherit potSrc; containerFor = pkgs: (rust pkgs).package;
        msbFor = pkgs: (rust pkgs).msbPackage; };
      # pot's Rust code (grove's dev kit): the container backend, pot-container, and its checks. The source is the
      # Cargo workspace plus what the tests read: the transcripts (docs/reference/container/) and policy-1 fixtures
      rust = import ./nix/rust.nix { inherit crane; };
      release = import ./nix/release.nix { inherit potSrc rust version; };
      # pot's release, VERSION in core/pot.py (alone: AGENTS.md rule 4)
      version = builtins.head (builtins.match "VERSION = \"([^\"]+)\"" (lib.findFirst (lib.hasPrefix "VERSION = ")
        (throw "core/pot.py: no VERSION line") (lib.splitString "\n" (builtins.readFile ./core/pot.py))));
      # pot's unit tests under a given python (tests/test_*.py beside core's modules); on macOS with ps, which
      # the tests that watch processes ask there (no /proc)
      unitTests = pkgs: python: pkgs.runCommand "pot-unit-${python.version}" { nativeBuildInputs = [ python pkgs.git pkgs.openssh ] ++ lib.optional pkgs.stdenv.isDarwin pkgs.ps; } ''
        cp -r ${potSrc} pot && chmod -R u+w pot && cp ${./tests}/test_*.py pot/ && cp -r ${./tests/output} pot/output
        cd pot && python3 -I -m unittest discover -s . -p 'test_*.py' -v
        touch $out
      '';
      # pot's default root: for someone without one (pot init writes a minimal one to edit). It runs
      # the host's claude as claude-code@personal, with its token file (claude setup-token) and nix
      defaultRoot = pkgs: mkRoot {
        inherit pkgs;
        kits."claude-code@personal" = import ./kits/claude-code.nix { inherit pkgs; binary = "host"; };
        defaultInstance.claude-code = "personal";
        bindings = {
          "status.relay"."*" = { workmux = true; };
          credential."api.anthropic.com kit=claude-code@personal" = { via = "file"; from.file = "~/.config/pot/claude-token-personal"; refresh = "claude setup-token"; };
          # no trustDaemon = true: a run with nix is refused until a root of your own trusts the host's nix daemon with
          # the runs' builds (docs/reference/pot.md: the nix capability)
          nix."*" = { via = "daemon-untrusted"; };
        };
      };
    in
    {
      # a root: pot.lib.mkRoot { pkgs; kits; bindings; … } (nix/root.nix)
      lib.mkRoot = mkRoot;
      # pot's library for a producer of kits (contract pot-lib/1): pot.lib.pot.kitsFor { pkgs; self; scions; tools; files; recipes; }
      lib.pot.kitsFor = kitsFor;
      # agent kits, for a root to call: pot.kits.claude-code { pkgs; configDir; api; … } and pot.kits.pi (kits/)
      kits.claude-code = import ./kits/claude-code.nix;
      # pot.kits.pi { pkgs; providers; settings; files; endpoints; … }
      kits.pi = import ./kits/pi.nix;
      # the APIs an agent kit can use: pot.apis.anthropic, pot.apis.bedrock { region; }, pot.apis.gateway { url; } (kits/apis.nix)
      apis = import ./kits/apis.nix;
      # a personal root in home-manager: programs.pot (nix/hm.nix)
      homeManagerModules.pot = import ./nix/hm.nix { inherit mkRoot; };
      homeManagerModules.default = self.homeManagerModules.pot;

      # pot with its default root, for someone without one: nix run github:danielnaab/pot -- CMD
      packages = forAll (pkgs: rec {
        default = defaultRoot pkgs;
        pot = default;
        # the container backend (pot phase 2; draft): pot-container probe|prepare|run|after|cleanup RUNDIR
        pot-container = (rust pkgs).package;
        # the msb backend (a microVM per run; draft): pot-msb probe|prepare|run|after|cleanup RUNDIR
        pot-msb = (rust pkgs).msbPackage;
      } // lib.optionalAttrs (lib.elem pkgs.stdenv.hostPlatform.system [ "x86_64-linux" "aarch64-darwin" ]) {
        # msb, pinned for the msb backend (nix/msb.nix): x86_64 Linux and Apple-silicon macOS in this release
        msb = import ./nix/msb.nix { inherit pkgs; };
      } // lib.optionalAttrs pkgs.stdenv.isLinux {
        # pot for a host without Nix (a CI runner): a tarball of a static pot-container and the core
        # (docs/reference/release.md)
        pot-release = release pkgs;
      });
      apps = forAll (pkgs: rec {
        default = { type = "app"; program = lib.getExe self.packages.${pkgs.stdenv.hostPlatform.system}.default; meta.description = "pot with its default root"; };
        pot = default;
      });

      # socat, curl and strace: the container backend's network tests (the run's socat, a client in the run) and its
      # check that no exec is handed a secret
      devShells = forAll (pkgs: { default = pkgs.mkShell { packages = [ pkgs.shellcheck pkgs.jq pkgs.python3 ]
        ++ (with pkgs; [ cargo rustc clippy rustfmt cargo-deny socat curl ]) ++ lib.optional pkgs.stdenv.isLinux pkgs.strace; }; });

      checks = forAll (pkgs: (rust pkgs).checks // {
        # bash -n first: bash's own parser, so a script bash can't run fails even where shellcheck's
        # parser would differ
        shellcheck = pkgs.runCommand "pot-shellcheck" { nativeBuildInputs = [ pkgs.shellcheck ]; } ''
          bash -n ${./tests/run.sh}
          shellcheck -x ${./tests/run.sh}
          shellcheck ${./tests/consumer-eval.sh}
          # the draft GitHub action's scripts (examples/pot-action), POSIX sh
          shellcheck -s sh ${./examples/pot-action/install.sh} ${./examples/pot-action/run.sh}
          touch $out
        '';
        # pot's unit tests: composition, identity, normalisation, digests, merge rules, grants
        pot-unit = unitTests pkgs pkgs.python3;
        # the same under Python 3.11, the floor of the release (packages.pot-release), which runs on a CI host's python3
        pot-unit-python311 = unitTests pkgs pkgs.python311;
        # the Rex module's tests (rex/test_pot.lua) under Lua 5.1, as Rex 1.0 runs it (docs/guides/rex.md)
        rex-lua = import ./nix/rex-lua.nix { inherit pkgs; };
        # the golden grant test: the canonical grant items and digests of the default root's
        # claude-code@personal, and of tests/golden.nix's root (a real root's instances, its
        # standing kit and a repo kit), equal tests/golden.json byte for byte
        pot-golden = let
          kitsOf = r: { inherit (r.passthru.root) kits repoKits; };
          kitsJson = builtins.unsafeDiscardStringContext (builtins.toJSON {
            default = kitsOf (defaultRoot pkgs);
            golden = kitsOf (import ./tests/golden.nix { inherit pkgs mkRoot; claudeCode = self.kits.claude-code; inherit (self) apis; });
          });
        in pkgs.runCommand "pot-golden" { nativeBuildInputs = [ pkgs.python3 ]; inherit kitsJson; passAsFile = [ "kitsJson" ];
          passthru = { inherit kitsJson; }; } ''
          python3 -I ${./tests/golden.py} ${potSrc} "$kitsJsonPath" ${./tests/golden.json}
          touch $out
        '';
        # pot phase 2, step 7: the release tarball (docs/reference/release.md) holds exactly core's modules and a
        # pot-container that runs with no loader, names no store path (a hash's) in any file, checks against its .sha256, and
        # its core compiles under Python 3.11 and imports with nothing but the tarball on sys.path
        pot-release = if pkgs.stdenv.isLinux then let
          rel = self.packages.${pkgs.stdenv.hostPlatform.system}.pot-release;
          name = "pot-${version}-${pkgs.stdenv.hostPlatform.system}";
        in pkgs.runCommand "pot-release-check" { nativeBuildInputs = [ pkgs.python311 pkgs.binutils ]; } ''
          # each test stops the build when it fails: no `!` or `&&` list, which set -e does not stop on
          (cd ${rel}; sha256sum -c ${name}.tar.gz.sha256)
          tar -xzf ${rel}/${name}.tar.gz
          cd ${name}
          (cd ${potSrc} && ls *.py | sed 's|^|lib/pot/|'; echo README.md; echo bin/pot; echo bin/pot-container) | sort > ../want
          find . -type f | sed 's|^\./||' | sort | diff ../want -
          if readelf -l bin/pot-container | grep 'program interpreter'; then exit 1; fi
          if grep -r -a -l -E '/nix/store/[0-9a-df-np-sv-z]{32}-' .; then exit 1; fi
          bin/pot-container --help > ../help
          grep -q probe ../help
          # bin/pot runs the release's core with the host's python3 and asks for an exported root
          status=0; PATH=${pkgs.python311}/bin:${pkgs.coreutils}/bin bin/pot 2> ../usage || status=$?
          test "$status" = 2
          grep -q 'usage: bin/pot --root ROOT' ../usage
          test "$(python3 -I -c 'import os, sys; sys.path.insert(0, "lib/pot")
          import pot, compose, pins, bwrap
          here = os.path.realpath("lib/pot") + "/"
          assert all(os.path.realpath(m.__file__).startswith(here) for m in (pot, compose, pins, bwrap))
          print(pot.VERSION)')" = ${version}
          # the scripts (proxy, broker, shim, …) run when imported: compiled, not imported
          python3 -I -m compileall -q lib/pot >/dev/null
          touch $out
        '' else pkgs.runCommand "pot-release-check" { } "touch $out";
        # pot phase 2, step 7: a root's closure image (passthru.closureImage) has no configuration, nothing outside
        # /nix/store but /pot/store-paths, every listed store path in a layer, and the ID and layers its pin names
        pot-closure-image = if pkgs.stdenv.isLinux then let
          img = (mkRoot { inherit pkgs; name = "check-image"; }).passthru.closureImage;
        in pkgs.runCommand "pot-closure-image" { nativeBuildInputs = [ pkgs.python3 ]; } ''
          ${img} | python3 -I ${./nix/image.py} check ${img.passthru.pin} ${img.passthru.paths}
          grep -q '"name": "pot-root-check-image"' ${img.passthru.pin}
          grep -q '"ref": "pot-root-check-image:' ${img.passthru.pin}
          touch $out
        '' else pkgs.runCommand "pot-closure-image" { } "touch $out";
        # the same root's export (passthru.export): its files, a backend config in image mode naming the pinned image,
        # copies of the store files a run binds, and a manifest the release's bin/pot reads as an exported root
        pot-export = if pkgs.stdenv.isLinux then let
          ex = (mkRoot { inherit pkgs; name = "check-image"; }).passthru.export;
        in pkgs.runCommand "pot-export" { nativeBuildInputs = [ pkgs.python3 ]; } ''
          cd ${ex}
          for f in root.json container.json image.json image-paths image-bins kits.json; do test -s $f; done
          test ! -e grants.json
          python3 -I -c 'import json, os
          r = json.load(open("root.json")); c = json.load(open("container.json")); p = json.load(open("image.json"))
          assert r["export"]["version"] == 1 and r["machine"] == "ci" and r["defaultBackend"] == "container", r
          assert c["store"] == "image" and c["imageId"] == p["id"] and c["imageLayers"] == p["layers"] and c["image"] == p["ref"]
          assert c["runPython"].endswith("/bin/python3") and "python" not in c and "git" not in c
          paths = set(open("image-paths").read().split())
          assert c["runGit"].endswith("/bin/git") and "gitClosure" not in c
          for k in ("sh", "shell", "env", "socat", "runPython", "shim", "runGit"):
              assert "/".join(c[k].split("/")[:4]) in paths, k
          for k in ("sh", "env", "cacert"):
              assert os.path.isfile("store/" + c[k][len("/nix/store/"):]), k
          assert os.path.isfile("store/" + r["closure"][len("/nix/store/"):])'
          touch $out
        '' else pkgs.runCommand "pot-export" { } "touch $out";
        # pot phase 2: a root offering the container backend, as its default, builds (its config: tests/run.sh sibling)
        pot-root-container = if pkgs.stdenv.isLinux then mkRoot { inherit pkgs; name = "check-container";
          container.engine = "podman"; defaultBackend = "container"; } else pkgs.runCommand "pot-root-container" { } "touch $out";
        # the msb backend: a root offering it, named by a clone context, builds on x86_64 Linux (its manifest entry, its
        # config: tests/run.sh msb) and on aarch64-darwin (below); elsewhere, and as the default backend, or for a
        # context that is not a clone, it is refused when the root evaluates or builds
        pot-root-msb = if pkgs.stdenv.hostPlatform.system == "x86_64-linux" then let
          root = mkRoot { inherit pkgs; name = "check-msb"; msb = { };
            contexts.vm = { extends = "dispatch"; backend = "msb"; network = "none"; }; };
          m = root.passthru.root;
        in assert m.backends.msb.kind == "msb";
          assert lib.hasSuffix "/bin/pot-backend-msb" m.backends.msb.program;
          assert m.defaultBackend == "bubblewrap";
          # a Linux guest runs the host's own packages: no guest system, store expression or guest table
          assert !(m ? guest) && !(m.backends.msb ? system) && !(m.backends.msb ? guestStoreExpr);
          pkgs.runCommand "pot-root-msb" { nativeBuildInputs = [ pkgs.jq ]; } ''
            test -x ${root}/bin/pot
            cfg=$(grep -o -- '--config [^ ]*' ${root.passthru.msbBackend}/bin/pot-backend-msb | cut -d' ' -f2)
            jq -e '.msbVersion == "0.8.5" and .guestKernel == "6.12.118" and .cpus == 2 and .memory == "4G"
              and .disk == "16G" and .maxDuration == "12h" and .bundleMax == "2G"
              and (.imageRef | startswith("localhost/pot-msb-check-msb:"))' "$cfg"
            for k in msb bwrap image sh shell env git tar mount python pins msblook; do test -e "$(jq -r ".$k" "$cfg")"; done
            for k in msbClosure guestClosure baseClosure; do test -s "$(jq -r ".$k" "$cfg")"; done
            # the image is an uncompressed tar (msb loads no gzip)
            tar -tf "$(jq -r .image "$cfg")" > /dev/null
            touch $out
          '' else if pkgs.stdenv.hostPlatform.system == "aarch64-darwin" then let
          # on macOS: the guest's programs are aarch64-linux builds from the cache, and the config names each path by
          # its side (host darwin, guest Linux), with no Linux-only key. The manifest's msb entry names the guest's
          # system and the guest store's expression; its guest table the standard set's Linux builds, the guest's
          # closure list, and msb.guestTools' entries: realised at run time (the root keeps their .drv files and never builds them),
          # an unavailable package a gap, never an evaluation error
          pkgsLinux = pkgs.pkgsLinux;
          unfree = p: p.overrideAttrs (o: { pname = "${o.pname}-unfree"; meta = o.meta // { license = lib.licenses.unfree; }; });
          root = mkRoot { inherit pkgs; name = "check-msb";
            msb.guestTools = p: [ p.cowsay p.curl (p.hello.overrideAttrs (o: { pname = "hello-mac"; meta = o.meta // { platforms = lib.platforms.darwin; }; }))
              (unfree p.hello) (throw "no such tool") (p.hello.overrideAttrs (o: { pname = "hello-uncached"; })) ];
            contexts.vm = { extends = "dispatch"; backend = "msb"; network = "none"; }; };
          m = root.passthru.root;
          g = m.guest."aarch64-linux";
          tool = n: lib.findFirst (t: t.name == n) null g.tools;
        in assert m.backends.msb.kind == "msb";
          assert lib.hasSuffix "/bin/pot-backend-msb" m.backends.msb.program;
          assert m.backends ? seatbelt && m.defaultBackend == "seatbelt";
          assert m.backends.msb.system == "aarch64-linux" && m.system == "aarch64-darwin";
          assert lib.hasSuffix "-pot-guest-store.nix" m.backends.msb.guestStoreExpr;
          assert builtins.attrNames m.guest == [ "aarch64-linux" ];
          assert g.standard == map (n: "${pkgsLinux.${n}}") [ "bashInteractive" "coreutils" "findutils" "gnugrep" "gnused"
            "gawk" "diffutils" "less" "gitMinimal" "which" "file" "tree" "ripgrep" "fd" "jq" "curl" "gnutar" "gzip" "unzip"
            "xz" "gnupatch" "python3" "just" "gh" ];
          assert lib.hasSuffix "-pot-guest-root-closure" g.closure;
          assert map (t: t.name) g.tools == [ "cowsay" "curl" "hello-mac" "hello-unfree" "msb.guestTools item 5" "hello-uncached" ];
          assert tool "cowsay" == { name = "cowsay"; drv = builtins.unsafeDiscardStringContext pkgsLinux.cowsay.drvPath;
            out = builtins.unsafeDiscardStringContext "${pkgsLinux.cowsay}"; };
          # a multi-output package: its default output (as tools'), named when it is not out
          assert (tool "curl").output == "bin" && lib.hasSuffix "-bin" (tool "curl").out
            && (tool "curl").out == builtins.unsafeDiscardStringContext "${pkgsLinux.curl}";
          assert (tool "hello-mac").gap == "not available for aarch64-linux (meta.platforms)";
          assert (tool "hello-unfree").gap == "not available for aarch64-linux (meta.license: unfree)";
          assert (tool "msb.guestTools item 5").gap == "does not evaluate for aarch64-linux";
          # the host's root never builds a guest tool (hello-uncached is in no binary cache: built for it, this check
          # would need a Linux builder): out carries no context, drv only its .drv file's own, so the root's closure keeps
          # the .drv files from a GC (review round 1, M1)
          assert lib.all (t: !(builtins.hasContext (t.out or ""))
            && (!(t ? drv) || builtins.getContext t.drv == { ${builtins.unsafeDiscardStringContext t.drv} = { path = true; }; })) g.tools;
          pkgs.runCommand "pot-root-msb" { nativeBuildInputs = [ pkgs.jq pkgs.file ]; } ''
            test -x ${root}/bin/pot
            r=${root.passthru.rootJson}
            cfg=$(grep -o -- '--config [^ ]*' ${root.passthru.msbBackend}/bin/pot-backend-msb | cut -d' ' -f2)
            jq -e '.msbVersion == "0.8.5" and .guestKernel == "6.12.118" and .cpus == 2 and .memory == "4G"
              and .msbSigningId == "msb-55554944e6c7309cd30536eaadec7def3171b8a4"
              and .sandboxExec == "/usr/bin/sandbox-exec" and .shortDir == "~/.local/state/pot/m"
              and (.imageRef | startswith("localhost/pot-msb-check-msb:"))
              and ([has("bwrap", "kvm", "setpriv", "msbClosure")] | any | not)' "$cfg"
            for k in msb image git tar python pins msblook proxy broker; do test -e "$(jq -r ".$k" "$cfg")"; done
            for k in baseClosure guestClosure netClosure shimClosure; do test -s "$(jq -r ".$k" "$cfg")"; done
            # the guest's closure list holds the standard set's Linux builds and the config's guest closures; the guest
            # store's expression is in the store
            closure=$(jq -r '.guest."aarch64-linux".closure' "$r")
            test -s "$closure" && test -s "$(jq -r .backends.msb.guestStoreExpr "$r")"
            # each guest tool's .drv is an input of the root's manifest (its closure keeps it), no output of one
            for d in $(jq -r '.guest."aarch64-linux".tools[] | .drv // empty' "$r"); do test -f "$d"; done
            test "$(jq '.guest."aarch64-linux".standard | length' "$r")" = 24
            jq -r '.guest."aarch64-linux".standard[]' "$r" | while read -r p; do grep -qx "$p" "$closure"; done
            cat $(jq -r '.baseClosure, .guestClosure, .netClosure, .shimClosure' "$cfg") | sort -u > want
            sort "$closure" > have; comm -23 want have > missing; test ! -s missing
            # the host's programs are darwin's, the guest's aarch64-linux's, and each guest path is in the guest closure
            for k in msb git tar python; do file -L "$(jq -r ".$k" "$cfg")"; done > host
            ! grep -v Mach-O host
            file -L "$(jq -r '.guest."aarch64-linux".standard[0]' "$r")/bin/bash" | grep -q 'ELF 64-bit LSB.*ARM aarch64'
            for k in sh shell env mount socat guestGit guestTar guestPython; do
              p=$(jq -r ".$k" "$cfg"); file -L "$p" > kind; grep -q 'ELF 64-bit LSB.*ARM aarch64' kind
              grep -qx "$(echo "$p" | cut -d/ -f1-4)" "$closure"
            done
            for k in cacert terminfo tzdir shim; do grep -qx "$(jq -r ".$k" "$cfg" | cut -d/ -f1-4)" "$closure"; done
            tar -tf "$(jq -r .image "$cfg")" > /dev/null
            touch $out
          '' else pkgs.runCommand "pot-root-msb" { } "touch $out";
        # macOS: the guest store's expression (mkRoot's backends.msb.guestStoreExpr, nix/guest-store.nix) over a list of
        # cached Linux paths builds on the Mac with no Linux builder, and its output holds exactly their closure
        pot-guest-store = if pkgs.stdenv.hostPlatform.system == "aarch64-darwin" then let
          roots = [ pkgs.pkgsLinux.hello pkgs.pkgsLinux.jq ];
          store = import ./nix/guest-store.nix { inherit (pkgs) bash coreutils; } roots;
        in assert store.system == "aarch64-darwin" && store.allowSubstitutes == false && store.preferLocalBuild;
          pkgs.runCommand "pot-guest-store" { } ''
            ls -A ${store} | sort > have
            sed 's|^/nix/store/||' ${pkgs.closureInfo { rootPaths = roots; }}/store-paths | sort > want
            cmp want have
            test -x ${store}/${baseNameOf "${pkgs.pkgsLinux.hello}"}/bin/hello
            touch $out
          '' else pkgs.runCommand "pot-guest-store" { } "touch $out";
        pot-msb-refused = let
          fails = x: !(builtins.tryEval (builtins.deepSeq x true)).success;
          root = system: args: (mkRoot ({ pkgs = nixpkgs.legacyPackages.${system}; } // args)).drvPath;
          vm = { extends = "dispatch"; backend = "msb"; };
        in assert fails (root "x86_64-darwin" { msb = { }; });
          assert fails (root "aarch64-linux" { msb = { }; });
          assert fails (root "aarch64-darwin" { msb = { }; defaultBackend = "msb"; });
          assert fails (root "aarch64-darwin" { msb = { cpus = 0; }; });
          assert fails (root "aarch64-darwin" { contexts.vm = vm; });
          assert !fails (root "aarch64-darwin" { msb = { }; contexts.vm = vm; });
          assert fails (root "x86_64-linux" { msb = { }; defaultBackend = "msb"; });
          assert fails (root "x86_64-linux" { msb = { gpus = 1; }; });
          assert fails (root "x86_64-linux" { msb = { memory = 4; }; });
          assert fails (root "x86_64-linux" { msb = { maxDuration = "1d"; }; });
          assert fails (root "x86_64-linux" { msb = { cpus = 0; }; });
          assert fails (root "x86_64-linux" { contexts.vm = vm; });
          assert !fails (root "x86_64-linux" { msb = { cpus = 4; memory = "8G"; }; contexts.vm = vm; });
          # msb.guestTools: macOS's (a function of the guest's package set); a Linux guest runs the host's tools
          assert fails (root "x86_64-linux" { msb = { guestTools = p: [ p.hello ]; }; contexts.vm = vm; });
          assert fails (root "aarch64-darwin" { msb = { guestTools = [ ]; }; contexts.vm = vm; });
          assert fails (root "aarch64-darwin" { msb = { guestTools = p: p.hello; }; contexts.vm = vm; });
          assert fails (root "aarch64-darwin" { msb = { guestTools = p: [ "${p.hello}" ]; }; contexts.vm = vm; });
          assert !fails (root "aarch64-darwin" { msb = { guestTools = p: [ p.hello ]; }; contexts.vm = vm; });
          assert !((mkRoot { pkgs = nixpkgs.legacyPackages.x86_64-linux; msb = { }; contexts.vm = vm; }).passthru.root ? guest);
          pkgs.runCommand "pot-msb-refused" { } "touch $out";
        # 0.6.0: a root naming release signers carries the file and ssh-keygen; one that names none, neither
        pot-root-release = let
          r = (mkRoot { inherit pkgs; name = "check-release";
            releaseSigners = pkgs.writeText "release_signers" "daniel@person namespaces=\"git\" ssh-ed25519 AAAA\n"; }).passthru.root;
          d = (defaultRoot pkgs).passthru.root;
        in assert lib.hasSuffix "-release_signers" r.releaseSigners;
          assert lib.hasSuffix "/bin/ssh-keygen" r.sshKeygen;
          assert d.releaseSigners == null && d.sshKeygen == null;
          pkgs.runCommand "pot-root-release" { } "touch $out";
        # the default root builds (on Darwin: a pot that refuses, D21)
        pot-root = defaultRoot pkgs;
        # a root with the claude-code kit (three instances, MCP, Bedrock, a gateway) builds: its manifests validate
        pot-root-claude = mkRoot {
          inherit pkgs;
          name = "check";
          kits."claude-code@personal" = self.kits.claude-code { inherit pkgs; mcp = [ "metamcp" ]; };
          kits."claude-code@work" = self.kits.claude-code { inherit pkgs; configDir = ".claude-accounts/work";
            api = self.apis.bedrock { region = "us-east-1"; }; binary = pkgs.hello; };
          kits."claude-code@gateway" = self.kits.claude-code { inherit pkgs; configDir = ".claude-accounts/work";
            api = self.apis.gateway { url = "https://llm.example.test"; }; };
          defaultInstance.claude-code = "personal";
          bindings.mcp.metamcp = { url = "https://mcp.example/mcp"; via = "env"; env = "METAMCP_API_KEY"; from.file = "~/.config/x/key.env"; };
        };
        # v2.17.1: the claude-code kit pointed at a gateway (pot.apis.gateway): its host on 443 and no claude.ai,
        # its base URL and model discovery (nonessential traffic left on; telemetry, error reports and /bug off),
        # the credential as ANTHROPIC_AUTH_TOKEN, and the base URL in agent.select.env; a url that is not https on
        # 443 fails evaluation (tests/run.sh kits checks the message)
        pot-gateway = let
          fails = x: !(builtins.tryEval (builtins.deepSeq x true)).success;
          gw = url: self.kits.claude-code { inherit pkgs; configDir = ".claude-accounts/flexion"; api = self.apis.gateway { inherit url; }; };
          k = gw "https://llm.example.test/";
          rq = k.commands.claude.requests;
          base = "https://llm.example.test/anthropic";
        in assert rq.network == [ "llm.example.test" ];
          assert rq.env == [ ];
          assert k.env.set.ANTHROPIC_BASE_URL == base;
          assert k.env.set.CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY == "1";
          assert !(k.env.set ? CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC);
          assert lib.all (v: k.env.set.${v} == "1") [ "DISABLE_AUTOUPDATER" "DISABLE_TELEMETRY" "DISABLE_ERROR_REPORTING" "DISABLE_BUG_COMMAND" ];
          assert lib.elem { name = "credential"; host = "llm.example.test"; env = "ANTHROPIC_AUTH_TOKEN"; } rq.capabilities;
          assert k.agent.select.env == { CLAUDE_CONFIG_DIR = "~/.claude-accounts/flexion"; ANTHROPIC_BASE_URL = base; };
          assert (gw "https://llm.example.test:443/v1/").env.set.ANTHROPIC_BASE_URL == "https://llm.example.test/v1/anthropic";
          assert (gw "https://LLM.Example.test").commands.claude.requests.network == [ "llm.example.test" ];
          assert fails (self.apis.gateway { url = "http://llm.example.test"; });
          assert fails (self.apis.gateway { url = "https://llm.example.test:8443"; });
          assert fails (self.apis.gateway { url = "llm.example.test"; });
          assert fails (self.apis.gateway { url = "https://user@llm.example.test"; });
          assert fails (self.apis.gateway { url = "https://llm.example.test/?x=1"; });
          pkgs.runCommand "pot-gateway" { } "touch $out";
        # v2.19.0: the pi kit. Its reach is computed from the providers: each baseUrl (provider and model) and
        # endpoint is a network request (https HOST on 443, http HOST:PORT), each "$NAME"/"${NAME}" key a credential
        # for its host, and nothing else; pi's configuration is fixed (settings.json, models.json, auth.json and
        # the rest); its folders are read-only; a loopback url, a provider with no baseUrl and a command key fail
        pot-pi = let
          fails = x: !(builtins.tryEval (builtins.deepSeq x true)).success;
          pi = args: self.kits.pi ({ inherit pkgs; } // args);
          agents = pkgs.writeText "agents" "x";
          k = pi {
            files.a = { target = ".pi/agent/AGENTS.md"; source = agents; };
            files.b = { target = ".pi/agent/extensions/x.ts"; source = agents; };
            files.c = { target = ".claude/CLAUDE.md"; source = agents; };
            settings.defaultProvider = "local";
            providers = {
              local = { baseUrl = "http://192.168.1.52:11434/v1"; apiKey = "llama-cpp"; models = [ { id = "q"; } ]; };
              openrouter = { baseUrl = "https://openrouter.ai/api/v1"; apiKey = "\${OPENROUTER_API_KEY}"; };
              gw = { baseUrl = "https://LLM.example.test/openai"; apiKey = "$GW_KEY";
                     models = [ { id = "c"; baseUrl = "https://llm.example.test:443/anthropic"; } { id = "o"; baseUrl = "https://other.example.test:8443/v1"; } ]; };
            };
            endpoints = [ { url = "https://ext.example.test"; key = "EXT_KEY"; } { url = "https://nokey.example.test"; } ];
          };
          rq = k.commands.pi.requests;
          f = k.files;
          fixed = lib.all (v: v.mode == "fixed") (lib.attrValues f);
          src = n: f."~/.pi/agent/${n}".source;
          one = p: pi { providers.p = p; };
        in assert lib.sort lib.lessThan rq.network == lib.sort lib.lessThan [ "192.168.1.52:11434" "openrouter.ai" "llm.example.test"
            "other.example.test:8443" "ext.example.test" "nokey.example.test" ];
          assert lib.sort (a: b: a.host < b.host) (lib.filter (c: c.name == "credential") rq.capabilities) == [
            { name = "credential"; host = "ext.example.test"; env = "EXT_KEY"; }
            { name = "credential"; host = "llm.example.test"; env = "GW_KEY"; }
            { name = "credential"; host = "openrouter.ai"; env = "OPENROUTER_API_KEY"; }
            { name = "credential"; host = "other.example.test"; env = "GW_KEY"; } ];
          assert lib.elem { name = "status.relay"; } rq.capabilities;
          assert rq.read == [ "~/.pi/agent/bin" "~/.pi/agent/install" ];
          assert rq.state == [ { name = "pi"; at = "~/.pi/agent"; } ];
          assert !(rq ? env) && !(rq ? write) && !(rq ? socket) && !(rq ? unsandboxed);
          assert k.commands.pi.program == { host = "~/.pi/agent/bin/pi"; };
          assert k.env.set == { PI_CODING_AGENT_DIR = "~/.pi/agent"; PI_OFFLINE = "1"; PI_SKIP_VERSION_CHECK = "1"; PI_TELEMETRY = "0"; };
          assert fixed;
          assert lib.attrNames f == map (n: "~/.pi/agent/${n}") [ "AGENTS.md" "AGENTS.override.md" "APPEND_SYSTEM.md" "SYSTEM.md"
            "auth.json" "keybindings.json" "mcp-auth.json" "mcp.json" "models.json" "settings.json" ];
          assert src "AGENTS.md" == agents && src "AGENTS.override.md" == agents;
          assert lib.all (d: k.commands.pi.dirs."~/.pi/agent/${d}".from == "~/.pi/agent/${d}") [ "extensions" "skills" "prompts" "themes" "npm" "git" ];
          assert k.commands.pi.dirs."~/.pi/agent/npm".real == true && k.commands.pi.dirs."~/.pi/agent/extensions".real == [ ];
          assert k.agent.markers == [ "PI_CODING_AGENT" ] && !(k.agent ? select);
          assert k.agent.resume.args == [ "--continue" ];
          # a provider at the host's loopback (host-loopback is a later release), with no baseUrl, or a command key
          assert fails (one { baseUrl = "http://localhost:8000/api/v1"; }).commands.pi.requests;
          assert fails (one { baseUrl = "http://127.0.0.1:8000/v1"; }).commands.pi.requests;
          assert fails (one { baseUrl = "http://[::1]:8000/v1"; }).commands.pi.requests;
          assert fails (one { baseUrl = "https://ok.example.test"; models = [ { id = "m"; baseUrl = "http://localhost:1/v1"; } ]; }).commands.pi.requests;
          assert fails (one { models = [ ]; }).commands.pi.requests;
          assert fails (one { baseUrl = "ftp://x.example.test"; }).commands.pi.requests;
          assert fails (one { baseUrl = "https://x.example.test"; apiKey = "!pass show key"; }).commands.pi.requests;
          assert fails (one { baseUrl = "https://x.example.test"; apiKey = "Bearer $X"; }).commands.pi.requests;
          assert fails (pi { endpoints = [ { url = "https://x.example.test"; header = "h"; } ]; }).commands.pi.requests;
          # F1 (fix round 1): a trailing dot names the same host (localhost. is loopback; Example.test. is example.test)
          assert fails (one { baseUrl = "http://localhost.:8000/v1"; }).commands.pi.requests;
          assert fails (one { baseUrl = "http://LOCALHOST..:8000/v1"; }).commands.pi.requests;
          assert (one { baseUrl = "https://Example.test./v1"; }).commands.pi.requests.network == [ "example.test" ];
          # F2: a key named by a variable travels only over https; a literal key on http stays allowed
          assert fails (one { baseUrl = "http://x.example.test/v1"; apiKey = "\${K}"; }).commands.pi.requests;
          assert fails (one { baseUrl = "https://x.example.test/v1"; apiKey = "$K"; models = [ { id = "m"; baseUrl = "http://y.example.test:8080/v1"; } ]; }).commands.pi.requests;
          assert fails (pi { endpoints = [ { url = "http://x.example.test"; key = "K"; } ]; }).commands.pi.requests;
          assert (one { baseUrl = "http://x.example.test:8080/v1"; apiKey = "literal"; }).commands.pi.requests.network == [ "x.example.test:8080" ];
          # F3: every header value follows apiKey's rules: no command; "''${NAME}" is a credential for the provider's hosts
          assert fails (one { baseUrl = "https://x.example.test"; headers.Authorization = "!pass key"; }).commands.pi.requests;
          assert fails (one { baseUrl = "https://x.example.test"; models = [ { id = "m"; headers.X = "!cmd"; } ]; }).commands.pi.requests;
          assert fails (one { baseUrl = "https://x.example.test"; modelOverrides.m.headers.X = "!cmd"; }).commands.pi.requests;
          assert fails (one { baseUrl = "https://x.example.test"; headers.X = "Bearer $X"; }).commands.pi.requests;
          assert fails (one { baseUrl = "https://x.example.test"; headers.X = 1; }).commands.pi.requests;
          assert fails (one { baseUrl = "http://x.example.test"; headers.X = "\${H}"; }).commands.pi.requests;
          assert lib.filter (c: c.name == "credential") (one { baseUrl = "https://h.example.test"; apiKey = "\${A_KEY}";
              headers = { X-Key = "\${H_KEY}"; X-Lit = "plain"; }; modelOverrides.m.headers.X-O = "$O_KEY";
              models = [ { id = "n"; headers.X-M = "\${A_KEY}"; } ]; }).commands.pi.requests.capabilities
            == [ { name = "credential"; host = "h.example.test"; env = [ "A_KEY" "H_KEY" "O_KEY" ]; } ];
          # I3: ports 1 to 65535 with no leading zero, and no IPv6 literal (pot's network requests name hosts)
          assert fails (one { baseUrl = "https://x.example.test:0/v1"; }).commands.pi.requests;
          assert fails (one { baseUrl = "https://x.example.test:99999/v1"; }).commands.pi.requests;
          assert fails (one { baseUrl = "https://x.example.test:0443/v1"; }).commands.pi.requests;
          assert fails (one { baseUrl = "https://[2001:db8::1]/v1"; }).commands.pi.requests;
          assert fails (pi { endpoints = [ { url = "https://x.example.test"; key = "not a name"; } ]; }).commands.pi.requests;
          assert fails (pi { binary = "host"; }).version;
          assert (pi { binary = pkgs.hello; }).commands.pi.program == "${pkgs.hello}/bin/pi";
          assert (pi { binary = pkgs.hello; }).commands.pi.requests.read == [ ];
          # the files' contents, read at build (no import from derivation)
          pkgs.runCommand "pot-pi" { nativeBuildInputs = [ pkgs.jq ]; } ''
            test "$(jq -c . ${src "auth.json"})" = '{}' && test "$(jq -c . ${src "mcp-auth.json"})" = '{}'
            test "$(jq -c . ${src "mcp.json"})" = '{"mcpServers":{}}' && test "$(jq -c . ${src "keybindings.json"})" = '{}'
            test ! -s ${src "SYSTEM.md"} && test ! -s ${src "APPEND_SYSTEM.md"}
            test "$(jq -r .providers.local.apiKey ${src "models.json"})" = llama-cpp
            test "$(jq -r .providers.openrouter.apiKey ${src "models.json"})" = '${"$"}{OPENROUTER_API_KEY}'
            test "$(jq -c . ${src "settings.json"})" = '{"defaultProvider":"local"}'
            touch $out
          '';
        # a root with the pi kit builds: its manifest validates (kit 1.1, no new field)
        pot-root-pi = mkRoot {
          inherit pkgs;
          name = "check-pi";
          kits.pi = self.kits.pi { inherit pkgs;
            providers.gw = { baseUrl = "https://llm.example.test/v1"; apiKey = "\${GW_KEY}"; models = [ { id = "m"; } ]; }; };
          bindings.credential."llm.example.test kit=pi" = { via = "file"; from.file = "~/.config/x/key"; };
        };
        # v2.16.0's deprecated forms are gone in v2.17.0: each fails evaluation (tests/run.sh kits checks the
        # message, which names its replacement); defaultInstance is checked at build (F4)
        pot-removed = let
          fails = x: !(builtins.tryEval (builtins.deepSeq x true)).success;
          cc = args: self.kits.claude-code ({ inherit pkgs; } // args);
          root = args: (mkRoot ({ inherit pkgs; kits."claude-code@w" = cc { }; } // args)).drvPath;
        in assert fails (cc { provider = "bedrock"; region = "us-east-1"; }).version;
          assert fails (cc { account = "w"; }).version;
          assert fails (root { defaultAccount = "w"; });
          assert fails (mkRoot { inherit pkgs; kits.x.packages = [ pkgs.hello ]; }).drvPath;
          assert fails (kitsFor { inherit pkgs; self = { kit.packages = [ pkgs.hello ]; file = "f"; }; }).drvPath;
          assert !fails (root { defaultInstance.claude-code = "w"; });
          assert fails (root { defaultInstance.claude-code = "nope"; });
          assert fails (root { defaultInstance.claud-code = "w"; });
          pkgs.runCommand "pot-removed" { } "touch $out";
        # composition (review M1, its answer 4): kits.just is the same text whatever system a bundle is built for, so
        # a producer's copy, and pot's reading of it, hold for the msb guest's aarch64-linux bundle on a Mac too:
        # kitsJust evaluated for three systems, nix eval only (nothing built)
        pot-kits-just = let
          just = system: let p = nixpkgs.legacyPackages.${system}; in (kitsFor { pkgs = p;
            self = { file = "f"; kit = { tools = [ p.hello ]; commands.greet.program = "${p.hello}/bin/hello";
              recipes.hi = { run = "greet --all"; description = "say hi"; }; }; };
            recipes.chk = "hello -v"; }).passthru.kitsJust;
        in assert just "aarch64-darwin" == just "aarch64-linux";
          assert just "x86_64-linux" == just "aarch64-linux";
          assert lib.hasInfix "\nhi *args:\n" (just "aarch64-linux") && lib.hasInfix "\nchk *args:\n" (just "aarch64-darwin");
          pkgs.runCommand "pot-kits-just" { } "touch $out";
        # the agent-marker floor is root data (C3): a root with no agent kit still knows CLAUDECODE and CODEX_SANDBOX
        pot-markers = let r = (mkRoot { inherit pkgs; }).passthru.root; in
          assert lib.all (m: lib.elem m r.baseAgentMarkers) [ "CODEX_SANDBOX" "CLAUDECODE" ];
          assert r.agentMarkers == [ ];
          pkgs.runCommand "pot-markers" { } "touch $out";
        # homeManagerModules.pot evaluates (with home-manager's few options stubbed), and asserts
        # workmux's sandbox off
        pot-hm = let
          ev = workmux: lib.evalModules { modules = [ self.homeManagerModules.pot ({ lib, ... }: {
            options.home.packages = lib.mkOption { type = lib.types.listOf lib.types.package; default = [ ]; };
            options.home.file = lib.mkOption { type = lib.types.attrsOf lib.types.attrs; default = { }; };
            options.assertions = lib.mkOption { type = lib.types.listOf lib.types.attrs; default = [ ]; };
            options.workmux.sandbox.enable = lib.mkOption { type = lib.types.bool; default = false; };
            config = { _module.args.pkgs = pkgs; programs.pot.enable = true; workmux.sandbox.enable = workmux; };
          }) ]; };
          ok = ev false; bad = ev true;
        in assert lib.all (a: a.assertion) ok.config.assertions;
          assert !(lib.all (a: a.assertion) bad.config.assertions);
          pkgs.runCommand "pot-hm" { } "test -x ${ok.config.programs.pot.package}/bin/pot && touch $out";
      });
    };
}
