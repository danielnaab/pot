# pot's Rust code, built with crane as grove's dev kit does: one package per backend (pot-container, pot-msb), each
# built from the one workspace with cargo's -p, and workspace-wide checks for the build, the tests (unit tests and the
# trycmd transcripts), clippy (pedantic, warnings denied), rustfmt and cargo-deny.
{ crane }:
pkgs:
let
  inherit (pkgs) lib;
  craneLib = crane.mkLib pkgs;
  root = ./..;
  # The Cargo workspace, and what its tests read: the transcripts and their run folders (the container's, msb's),
  # policy-1's fixtures and schema; and the seccomp profile the container backend embeds
  src = lib.fileset.toSource {
    inherit root;
    fileset = lib.fileset.unions [
      (craneLib.fileset.commonCargoSources root)
      ../deny.toml
      ../docs/reference/container
      ../docs/reference/msb
      ../backends/container/seccomp
      ../contracts/fixtures/policy-1
      ../contracts/policy-1.schema.json
    ];
  };
  # pname and version from the member's Cargo.toml (the workspace's root manifest has neither)
  crate = craneLib.crateNameFromCargoToml { cargoToml = ../backends/container/Cargo.toml; };
  commonArgs = {
    inherit src;
    inherit (crate) pname version;
    strictDeps = true;
  } // lib.optionalAttrs pkgs.stdenv.hostPlatform.isDarwin {
    # pot-msb's libproc (macOS only) runs bindgen on the SDK's libproc.h in its build script: libclang for it
    nativeBuildInputs = [ pkgs.rustPlatform.bindgenHook ];
  };
  cargoArtifacts = craneLib.buildDepsOnly commonArgs;
  # one member's binary (cargo -p), its pname and version its own Cargo.toml's; the tests run once, workspace-wide,
  # in checks.pot-container-test
  member = dir: bin: let c = craneLib.crateNameFromCargoToml { cargoToml = dir + "/Cargo.toml"; }; in
    craneLib.buildPackage (commonArgs // {
      inherit cargoArtifacts;
      inherit (c) pname version;
      cargoExtraArgs = "--locked -p ${bin}";
      doCheck = false;
      meta.mainProgram = bin;
    });
  package = member ../backends/container "pot-container";
  # the msb backend (a microVM per run): pot-msb
  msbPackage = member ../backends/msb "pot-msb";
in
{
  inherit package msbPackage;
  checks = {
    pot-container = package;
    pot-msb = msbPackage;
    pot-container-test = craneLib.cargoTest (commonArgs // {
      inherit cargoArtifacts;
      # unshare: the guest's scripts are tested in a PID namespace of their own (backends/msb/src/guest.rs);
      # bubblewrap: the helpers' holder is started for real (backends/msb/src/holder.rs), util-linux's setsid in it
      nativeBuildInputs = (commonArgs.nativeBuildInputs or [ ])
        ++ lib.optionals pkgs.stdenv.hostPlatform.isLinux [ pkgs.util-linux pkgs.bubblewrap ];
      POT_TEST_BWRAP = lib.optionalString pkgs.stdenv.hostPlatform.isLinux "${pkgs.bubblewrap}/bin/bwrap";
    });
    pot-container-clippy = craneLib.cargoClippy (commonArgs // {
      inherit cargoArtifacts;
      cargoClippyExtraArgs = "--all-targets -- --deny warnings";
    });
    pot-container-fmt = craneLib.cargoFmt { inherit src; inherit (crate) pname version; };
    # Advisories need the network, which the build sandbox does not have: run `cargo deny check advisories`
    # in `nix develop`.
    pot-container-deny = craneLib.cargoDeny {
      inherit src;
      inherit (crate) pname version;
      cargoDenyChecks = "bans licenses sources";
    };
  };
}
