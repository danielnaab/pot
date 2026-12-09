# The Rex module's tests (rex/test_pot.lua), with a plain Lua 5.1 as Rex 1.0 runs it and dkjson for
# rex.json.decode, against pot's contract fixtures (docs/guides/rex.md). flake.nix's checks.rex-lua.
{ pkgs }:
pkgs.runCommand "pot-rex-lua" { nativeBuildInputs = [ (pkgs.lua5_1.withPackages (ps: [ ps.dkjson ])) ]; } ''
  cd ${../rex}
  POT_FIXTURES=${../contracts/fixtures} lua test_pot.lua
  touch $out
''
