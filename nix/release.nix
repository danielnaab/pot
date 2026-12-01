# pot's release tarball (pot phase 2, plan step 7: CI hosts without Nix; docs/reference/release.md): what a host with
# python3 (3.11 or later), git and podman or docker needs of pot itself, built where Nix is. Linux only:
#
#   pot-VERSION-SYSTEM/
#     bin/pot-container   the container backend, statically linked (musl): no loader, no store path
#     lib/pot/*.py        pot's core, the standard library only (tests/test_release.py)
#     README.md           this layout, and what the host needs
#
# The result holds pot-VERSION-SYSTEM.tar.gz and its .sha256 (sha256sum's format). The tarball is reproducible: names
# sorted, owner 0, one mtime, gzip without a name or time.
{ potSrc, rust, version }:
pkgs:
let
  system = pkgs.stdenv.hostPlatform.system;
  name = "pot-${version}-${system}";
  # static (musl): runs on any Linux of this architecture, with no /nix/store
  container = (rust pkgs.pkgsStatic).package;
  readme = pkgs.writeText "README.md" ''
    # pot ${version} (${system})

    pot runs a command in a sandbox whose reach each repository's kits ask for and a root grants. This is pot's
    release for a host without Nix, such as a CI runner: https://github.com/danielnaab/pot (docs/reference/release.md).

    - `bin/pot-container`: the container backend, statically linked
    - `lib/pot/`: pot's core, which needs only `python3` (3.11 or later) and its standard library

    The host needs `python3`, `git`, and `podman` or `docker`. A run also needs a root and its closure image, built
    where Nix is (not in this release yet: docs/reference/release.md#what-is-next).
  '';
in
pkgs.runCommand "pot-release-${version}" { } ''
  mkdir -p ${name}/bin ${name}/lib/pot
  cp ${container}/bin/pot-container ${name}/bin/
  cp ${potSrc}/*.py ${name}/lib/pot/
  cp ${readme} ${name}/README.md
  chmod -R u+w,go-w ${name}
  mkdir $out
  tar --sort=name --mtime=@1 --owner=0 --group=0 --numeric-owner --format=gnu -cf - ${name} | gzip -9n > $out/${name}.tar.gz
  (cd $out && sha256sum ${name}.tar.gz > ${name}.tar.gz.sha256)
''
