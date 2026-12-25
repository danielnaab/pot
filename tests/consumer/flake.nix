# A consumer of pot, as a producer's flake uses it: kitsFor with a kit 1.3 gate recipe, and pot's default root.
# tests/consumer-eval.sh evaluates it read-only (`nix flake check --no-build`, as `tuteur ci check` does) against a
# copy of this checkout whose pot.py differs, so nothing pot builds is in the store yet: an evaluation that reads
# through a store path fails here as it does on a fresh CI runner ("path ... is not valid"; pot 0.15.2).
{
  inputs.pot.url = "github:danielnaab/pot"; # tests/consumer-eval.sh overrides it with the checkout's copy

  outputs = { pot, ... }:
    let
      system = "x86_64-linux";
      pkgs = pot.inputs.nixpkgs.legacyPackages.${system};
      kits = pot.lib.pot.kitsFor {
        inherit pkgs;
        self = {
          file = "flake.nix";
          kit = {
            version = "1.3";
            commands.check.program = "${pkgs.hello}/bin/hello";
            recipes.gate = { run = "check"; description = "The repository's gate"; produces = "check/1"; };
          };
        };
      };
    in
    {
      packages.${system}.pot-kits = kits;
      checks.${system} = {
        # what a producer reads at evaluation: exportsFacts and kitsJust are strings, forced here
        exports-facts = pkgs.writeText "exports.facts.json" kits.exportsFacts;
        kits-just = pkgs.writeText "kits.just" kits.kitsJust;
        wrappers = kits.passthru.wrappers;
        root = pot.packages.${system}.default;
      };
    };
}
