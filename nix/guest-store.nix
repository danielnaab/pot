# The msb backend's guest store on macOS: one folder holding exactly the closure of the given aarch64-linux store
# paths, which a run's VM sees as its /nix/store through one read-only share. Built on the Mac (a darwin derivation,
# no Linux builder): each path of the closure is cloned into $out with `cp -a --reflink=auto` (APFS clones: no data
# copied), so a new set costs ~10 s and ~5 MB, a set seen before nothing (Nix's cache).
#
# No nixpkgs: the root's expression (mkRoot's backends.msb.guestStoreExpr) applies this file to its darwin bash and
# coreutils by their store paths, so core builds a run's store with
#   nix build --impure --out-link L --expr 'import EXPR { list = FILE; }'
# without evaluating nixpkgs (FILE: one store path per line). The closure comes from exportReferencesGraph; nothing
# but the closure's store paths is written to $out.
{ bash, coreutils }:
paths:
derivation {
  name = "pot-guest-store";
  system = "aarch64-darwin";
  builder = "${bash}/bin/bash";
  args = [ "-c" ''
    set -euo pipefail
    export PATH=${coreutils}/bin
    # each graph file: a path, its deriver, its count of references, then the references; every path of the closure
    # has its own entry
    for g in $graphs; do
      while read -r p; do
        read -r _; read -r n
        echo "$p"
        for ((i = 0; i < n; i++)); do read -r _; done
      done < "$g"
    done | sort -u > paths
    mkdir "$out"
    while read -r p; do cp -a --reflink=auto "$p" "$out/"; done < paths
  '' ];
  exportReferencesGraph = builtins.concatLists (builtins.genList (i: [ "graph${toString i}" (builtins.elemAt paths i) ])
    (builtins.length paths));
  graphs = builtins.genList (i: "graph${toString i}") (builtins.length paths);
  # the clones are made here, never fetched (Determinate Nix's always-allow-substitutes still asks the caches first)
  allowSubstitutes = false;
  preferLocalBuild = true;
}
