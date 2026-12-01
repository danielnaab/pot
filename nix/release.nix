# pot's release tarball (pot phase 2, plan step 7: CI hosts without Nix; docs/reference/release.md): what a host with
# python3 (3.11 or later), git and podman or docker needs of pot itself, built where Nix is. Linux only:
#
#   pot-VERSION-SYSTEM/
#     bin/pot             pot for an exported root: bin/pot --root ROOT ARGS (core/release.py)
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
  # the host's python3 (3.11 or later; POT_PYTHON names another) runs pot's core, from this release's lib/pot
  launcher = pkgs.writeText "pot" ''
    #!/bin/sh
    # pot for a host without Nix: bin/pot --root ROOT ARGS, ROOT an exported root (docs/reference/release.md)
    here=$(cd "$(dirname "$0")/.." && pwd -P) || exit 1
    exec "''${POT_PYTHON:-python3}" -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import release; release.main(sys.argv[2:])' "$here/lib/pot" "$@"
  '';
  readme = pkgs.writeText "README.md" ''
    # pot ${version} (${system})

    pot runs a command in a sandbox whose reach each repository's kits ask for and a root grants. This is pot's
    release for a host without Nix, such as a CI runner: https://github.com/danielnaab/pot (docs/reference/release.md).

    - `bin/pot --root ROOT ARGS`: pot, with an exported root (a root's `passthru.export`, built where Nix is)
    - `bin/pot-container`: the container backend, statically linked
    - `lib/pot/`: pot's core, which needs only `python3` (3.11 or later) and its standard library

    The host needs `python3`, `git`, and `podman` or `docker`. A run also needs an exported root and its closure
    image, built where Nix is, the image loaded into the engine (`docker load -i IMAGE.tar`). bin/pot takes the host's
    programs by absolute path, never from `PATH`: `POT_ENGINE_PROGRAM` and `POT_GIT_PROGRAM` (and
    `POT_SSH_KEYGEN_PROGRAM`, `POT_IMAGE_STORE` for podman: docs/reference/release.md).
  '';
in
pkgs.runCommand "pot-release-${version}" { } ''
  mkdir -p ${name}/bin ${name}/lib/pot
  cp ${container}/bin/pot-container ${name}/bin/
  cp ${launcher} ${name}/bin/pot
  chmod 555 ${name}/bin/pot
  cp ${potSrc}/*.py ${name}/lib/pot/
  cp ${readme} ${name}/README.md
  chmod -R u+w,go-w ${name}
  mkdir $out
  tar --sort=name --mtime=@1 --owner=0 --group=0 --numeric-owner --format=gnu -cf - ${name} | gzip -9n > $out/${name}.tar.gz
  (cd $out && sha256sum ${name}.tar.gz > ${name}.tar.gz.sha256)
''
