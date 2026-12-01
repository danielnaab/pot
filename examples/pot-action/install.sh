#!/bin/sh
# pot-action, step 1: install pot's release tarball (docs/reference/release.md) on a host without Nix.
#   install.sh VERSION SHA256 URL DEST
# URL is the tarball's (https://…, or a local path for a test). Its sha256 must equal SHA256: the caller pins it,
# never the release's own .sha256 file. Unpacks into DEST and prints DEST/pot-VERSION-SYSTEM on stdout. Checks what
# the host must have: python3 3.11 or later and git.
set -eu

[ "$#" -eq 4 ] || { echo "usage: install.sh VERSION SHA256 URL DEST" >&2; exit 2; }
version=$1 sha=$2 url=$3 dest=$4

case "$version" in *[!0-9.]* | "") echo "pot-action: version '$version' is not X.Y.Z" >&2; exit 2;; esac
case "$sha" in *[!0-9a-f]*) echo "pot-action: pot-sha256 is not a lowercase hex sha256" >&2; exit 2;; esac
[ "${#sha}" -eq 64 ] || { echo "pot-action: pot-sha256 is not a sha256 (64 hex digits)" >&2; exit 2; }

case "$(uname -m)" in
  x86_64) system=x86_64-linux;;
  aarch64 | arm64) system=aarch64-linux;;
  *) echo "pot-action: no pot release for $(uname -m)" >&2; exit 1;;
esac
[ "$(uname -s)" = Linux ] || { echo "pot-action: pot's release is Linux's" >&2; exit 1; }

command -v python3 >/dev/null || { echo "pot-action: python3 is missing (pot's core needs 3.11 or later)" >&2; exit 1; }
python3 -I -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
  || { echo "pot-action: python3 is $(python3 -I -c 'import sys; print(sys.version.split()[0])'); pot's core needs 3.11 or later" >&2; exit 1; }
command -v git >/dev/null || { echo "pot-action: git is missing" >&2; exit 1; }

name="pot-$version-$system"
mkdir -p "$dest"
tarball="$dest/$name.tar.gz"
case "$url" in
  https://*) curl --fail --silent --show-error --location --proto '=https' --output "$tarball" "$url";;
  /*) cp "$url" "$tarball";;
  *) echo "pot-action: pot-url is https://… or a local path" >&2; exit 2;;
esac
got=$(sha256sum "$tarball" | cut -d' ' -f1)
[ "$got" = "$sha" ] || { rm -f "$tarball"; echo "pot-action: $name.tar.gz is sha256 $got, not pot-sha256" >&2; exit 1; }
tar -xzf "$tarball" -C "$dest"
rm -f "$tarball"
[ -x "$dest/$name/bin/pot-container" ] || { echo "pot-action: $name has no bin/pot-container" >&2; exit 1; }
echo "$dest/$name"
