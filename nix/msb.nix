# msb, microsandbox's CLI, pinned for the msb backend (pot-msb): one exact upstream release, never the msb on PATH or
# one msb installs itself (~/.microsandbox). x86_64 Linux only for now; other systems throw.
#
# Why the release tarball and not a source build: msb links its own fork of libkrun (superradcompany/libkrun, crates
# msb_krun 0.1.47 at 39d0e41d, from libkrun 1.17.3) and loads libkrunfw, a guest kernel built as a shared library
# (superradcompany/libkrunfw at f0493b6f: 5.6.1, Linux 6.12.118). Neither is nixpkgs' libkrun or libkrunfw, and
# building the kernel is slow, so this takes the pair upstream ships together and checks it by hash.
#
# The artifact (checked 2026-12-14): v0.8.5, microsandbox-linux-x86_64.tar.gz, its sha256 as listed in the release's
# checksums.sha256 and in GitHub's release attestation (`gh release verify-asset v0.8.5 ...` succeeds: an immutable
# release, tag v0.8.5 at 27974efd). There is no SLSA build provenance. The tarball holds two files: msb and
# libkrunfw.so.5.6.1.
#
# msb is dynamically linked against glibc (/lib64/ld-linux-x86-64.so.2, libgcc_s), so autoPatchelfHook points it at
# nixpkgs' (which drops upstream's RUNPATH $ORIGIN/../lib; msb doesn't need it). msb looks for libkrunfw itself, by
# file name beside its own binary, bin/../lib/libkrunfw.so.5.6.1 (`msb doctor` shows the path it found), so the
# library keeps upstream's name and place; MSB_LIBKRUNFW_PATH would override it. msb starts each sandbox's VM as its
# own child (`msb machine`), from this same binary.
#
# Advisories (GitHub, as of 2026-12-14): none open against 0.8.5; GHSA-x9gp (guest xattrs on host mounts) and
# GHSA-p3pm (umask 0 in the VM process) were fixed in 0.7.16, GHSA-cvr8 in 0.7.12, GHSA-8pc9 in 0.7.16.
{ pkgs }:
let
  version = "0.8.5";
  system = pkgs.stdenv.hostPlatform.system;
in
if system != "x86_64-linux" then
  throw "nix/msb.nix: msb ${version} is pinned for x86_64-linux only, not ${system}"
else
  pkgs.stdenv.mkDerivation {
    pname = "msb";
    inherit version;
    src = pkgs.fetchurl {
      url = "https://github.com/superradcompany/microsandbox/releases/download/v${version}/microsandbox-linux-x86_64.tar.gz";
      sha256 = "2c1148cdc22d158a12e825fa597dda43234cce50d86134ed1f6d6ab23f630a2b";
    };
    sourceRoot = ".";
    nativeBuildInputs = [ pkgs.autoPatchelfHook ];
    buildInputs = [ pkgs.stdenv.cc.cc.lib ]; # libgcc_s
    dontConfigure = true;
    dontBuild = true;
    dontStrip = true; # upstream's binaries, already stripped; the hash covers them as shipped
    installPhase = ''
      runHook preInstall
      install -Dm755 msb $out/bin/msb
      install -Dm644 libkrunfw.so.5.6.1 $out/lib/libkrunfw.so.5.6.1
      ln -s libkrunfw.so.5.6.1 $out/lib/libkrunfw.so.5
      runHook postInstall
    '';
    # the version msb reports must be the one pinned (it prints "msb 0.8.5")
    doInstallCheck = true;
    installCheckPhase = ''
      $out/bin/msb --version | grep -qF ${version}
    '';
    # the guest kernel libkrunfw 5.6.1 carries: pot-msb checks the guest's osrelease against it (nix/root.nix)
    passthru.guestKernel = "6.12.118";
    meta = {
      description = "microsandbox's msb CLI and its libkrunfw, pinned for pot's msb backend";
      homepage = "https://github.com/superradcompany/microsandbox";
      license = pkgs.lib.licenses.asl20;
      platforms = [ "x86_64-linux" ];
      mainProgram = "msb";
      sourceProvenance = [ pkgs.lib.sourceTypes.binaryNativeCode ];
    };
  }
