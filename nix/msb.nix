# msb, microsandbox's CLI, pinned for the msb backend (pot-msb): one exact upstream release, never the msb on PATH or
# one msb installs itself (~/.microsandbox). x86_64 Linux and Apple-silicon macOS (aarch64-darwin); other systems
# throw.
#
# Why the release tarball and not a source build: msb links its own fork of libkrun (superradcompany/libkrun, crates
# msb_krun 0.1.47 at 39d0e41d, from libkrun 1.17.3) and loads libkrunfw, a guest kernel built as a shared library
# (superradcompany/libkrunfw at f0493b6f: 5.6.1, Linux 6.12.118). Neither is nixpkgs' libkrun or libkrunfw, and
# building the kernel is slow, so this takes the pair upstream ships together and checks it by hash.
#
# The artifacts: v0.8.5 (an immutable release, tag v0.8.5 at 27974efd), each sha256 as listed in the release's
# checksums.sha256 and in GitHub's release attestation (`gh release verify-asset v0.8.5 FILE -R
# superradcompany/microsandbox` succeeds for both). There is no SLSA build provenance.
#
# x86_64-linux (checked 2026-12-14): microsandbox-linux-x86_64.tar.gz holds two files, msb and libkrunfw.so.5.6.1.
# msb is dynamically linked against glibc (/lib64/ld-linux-x86-64.so.2, libgcc_s), so autoPatchelfHook points it at
# nixpkgs' (which drops upstream's RUNPATH $ORIGIN/../lib; msb doesn't need it).
#
# aarch64-darwin (checked 2026-12-16): microsandbox-darwin-aarch64.tar.gz holds msb (Mach-O arm64) and
# libkrunfw.5.dylib. Both are ad-hoc signed (no team ID); msb carries the entitlements com.apple.security.hypervisor
# (Hypervisor.framework refuses a VM without it) and com.apple.security.cs.disable-library-validation. It links only
# system frameworks and libSystem, so nothing is patched and nothing stripped: the store copy is byte-identical to the
# tarball's and keeps its signature (re-signing would change the identifier pot's Seatbelt profile scopes to,
# passthru.signingId). The install check compares the files with the tarball's and reads the signature with
# nixpkgs' rcodesign.
#
# msb looks for libkrunfw itself, by file name beside its own binary, bin/../lib/ (`msb doctor` shows the path it
# found), so the library keeps upstream's name and place; MSB_LIBKRUNFW_PATH would override it. msb starts each
# sandbox's VM as its own child (`msb machine`), from this same binary.
#
# Advisories (GitHub, as of 2026-12-14): none open against 0.8.5; GHSA-x9gp (guest xattrs on host mounts) and
# GHSA-p3pm (umask 0 in the VM process) were fixed in 0.7.16, GHSA-cvr8 in 0.7.12, GHSA-8pc9 in 0.7.16.
{ pkgs }:
let
  version = "0.8.5";
  system = pkgs.stdenv.hostPlatform.system;
  meta = {
    description = "microsandbox's msb CLI and its libkrunfw, pinned for pot's msb backend";
    homepage = "https://github.com/superradcompany/microsandbox";
    license = pkgs.lib.licenses.asl20;
    platforms = [ "x86_64-linux" "aarch64-darwin" ];
    mainProgram = "msb";
    sourceProvenance = [ pkgs.lib.sourceTypes.binaryNativeCode ];
  };
  src = file: sha256: pkgs.fetchurl {
    url = "https://github.com/superradcompany/microsandbox/releases/download/v${version}/${file}";
    inherit sha256;
  };
  # the guest kernel libkrunfw 5.6.1 carries: pot-msb checks the guest's osrelease against it (nix/root.nix)
  guestKernel = "6.12.118";
in
if system == "x86_64-linux" then
  pkgs.stdenv.mkDerivation {
    pname = "msb";
    inherit version;
    meta = meta // { platforms = [ "x86_64-linux" ]; };
    src = src "microsandbox-linux-x86_64.tar.gz" "2c1148cdc22d158a12e825fa597dda43234cce50d86134ed1f6d6ab23f630a2b";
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
    passthru.guestKernel = guestKernel;
  }
else if system == "aarch64-darwin" then
  let
    # msb's ad-hoc signing identifier (`codesign -dv`): pot-msb's Seatbelt profile scopes msb's process rules to it,
    # and its probe checks it again at run time
    signingId = "msb-55554944e6c7309cd30536eaadec7def3171b8a4";
  in
  pkgs.stdenv.mkDerivation {
    pname = "msb";
    inherit version;
    meta = meta // { platforms = [ "aarch64-darwin" ]; };
    src = src "microsandbox-darwin-aarch64.tar.gz" "5dc0644162ea8793f9e6e37c5162315d7b727f0adbf4019147f7734d191fdbe9";
    sourceRoot = ".";
    dontConfigure = true;
    dontBuild = true;
    dontStrip = true; # upstream's signed binaries, as shipped: stripping would break the signature
    installPhase = ''
      runHook preInstall
      install -Dm755 msb $out/bin/msb
      install -Dm644 libkrunfw.5.dylib $out/lib/libkrunfw.5.dylib
      runHook postInstall
    '';
    # the version msb reports must be the one pinned; its signature as upstream made it (the files byte for byte the
    # tarball's, after fixup), with the hypervisor entitlement and the identifier pot's Seatbelt profile names.
    # rcodesign reads the signature without the system's /usr/bin/codesign, which a Nix build may not reach (its
    # __impureHostDeps is refused unless allowed-impure-host-deps lists it); pot-msb's probe checks the identifier
    # with /usr/bin/codesign again at run time
    nativeInstallCheckInputs = [ pkgs.rcodesign ];
    doInstallCheck = true;
    installCheckPhase = ''
      runHook preInstallCheck
      cmp msb $out/bin/msb
      cmp libkrunfw.5.dylib $out/lib/libkrunfw.5.dylib
      $out/bin/msb --version | grep -qF ${version}
      rcodesign print-signature-info $out/bin/msb > signature.txt
      grep -qE '^ *identifier: ${signingId}$' signature.txt
      grep -qF '<key>com.apple.security.hypervisor</key>' signature.txt
      runHook postInstallCheck
    '';
    passthru = { inherit guestKernel signingId; };
  }
else
  throw "nix/msb.nix: msb ${version} is pinned for x86_64-linux and aarch64-darwin only, not ${system}"
