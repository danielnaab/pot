# pot.lib.kitsFor (contract pot-lib/1): a repository's kits as the bundle pot reads at run start,
# packages.<system>.pot-kits (contract pot-kits/1). The one Nix edge between pot and a producer: any flake may
# call it once per system (tuteur's mkFlake does, through its consumer's inputs.pot) and need know nothing of a
# kit's fields.
#
#   kitsFor {
#     pkgs;              # the system's nixpkgs
#     self ? null;       # the repo kit: { kit; file; } (file: where it is written, for pot's messages)
#     scions ? { };      # scions.<name> = { kit; file; }: each submodule kit (a git submodule at a release tag)
#     tools ? [ ];       # packages for bin/ (the repo kit's own `tools` are added here)
#     files ? [ ];       # what the producer has pot protect in every run: paths relative to the flake
#                        # directory, or "**/NAME" anywhere in the repository
#     recipes ? { };     # the producer's own recipes (tuteur's outdated, upgrade, check), in kit/1's
#                        # recipe form, for kits.just (shape fixed in v2.17.0; generated from v2.18.0)
#   }
#
# The result's passthru.wrappers: the declared commands' wrappers, one package (v2.18.0); passthru.kitsJust: the
# kits.just text (a string, so a producer can compare it with nix eval, without a build); passthru.exportsFacts: the
# exports.facts.json text (contract exports/1, the kits' recipes only), "" when the kits declare no recipe (and then
# the bundle has no exports.facts.json).
#
# The bundle: kit.json { version = 1; self; scions.<name>; protect; } (each kit a manifest that keeps its
# `file`), bin/ (the tools) and closure (the store paths a run needs). compose.py validates it as it
# builds, so a kit with an unknown field fails the producer's build, naming its file.
{ potSrc }:

{ pkgs, self ? null, scions ? { }, tools ? [ ], files ? [ ], recipes ? { } }:

let
  lib = pkgs.lib;
  kitLib = import ./kit.nix { inherit lib; };
  unit = where: u:
    if !(builtins.isAttrs u && u ? kit && u ? file && builtins.isString u.file)
    then throw "pot: kitsFor: ${where} is { kit; file; } (file: a string naming where the kit is written)"
    else u;
  # kit.packages, tools' old name: gone at the source in graft v2.17.0 (pot still reads it in a bundle graft
  # v2.16.x built)
  noPackages = u: if builtins.isAttrs u.kit && u.kit ? packages
    then throw "pot: ${u.file}: packages is tools' old name, gone in v2.17.0: give tools" else u;
  selfU = if self == null then null else noPackages (unit "self" self);
  scionUs = lib.mapAttrs (n: s: noPackages (unit "scions.${n}" s)) scions;
  units = lib.optional (selfU != null) selfU ++ lib.attrValues scionUs;
  manifest = u: kitLib.manifest { inherit (u) kit file; };
  recipeOk = r: builtins.isString r || (builtins.isAttrs r && r ? run && builtins.isString r.run
    && builtins.attrNames (removeAttrs r [ "run" "description" ]) == [ ]);
  badRecipes = lib.filter (n: !(recipeOk recipes.${n})) (lib.attrNames recipes);
  # ---- D4 (v2.18.0): a wrapper for every declared command of every kit here, and kits.just from the recipes
  okName = n: builtins.match "[A-Za-z0-9][A-Za-z0-9._-]*" n != null;
  progOf = c: let p = c.program or null; in
    if p != null && (builtins.isString p || lib.isDerivation p || builtins.isPath p) then "${p}" else "";
  cmdsOf = slot: u: lib.mapAttrsToList (n: c: { inherit slot n; prog = progOf c; }) (u.kit.commands or { });
  allCmds = lib.optionals (selfU != null) (cmdsOf "self" selfU)
    ++ lib.concatLists (lib.mapAttrsToList (n: u: cmdsOf "scions.${n}" u) scionUs);
  cmdSlots = lib.foldl' (acc: c: acc // { ${c.n} = (acc.${c.n} or [ ]) ++ [ c.slot ]; }) { } allCmds;
  twice = lib.filterAttrs (_: v: lib.length v > 1) cmdSlots;
  badCmd = lib.filter (c: !(okName c.n)) allCmds;
  sh = "${pkgs.bash}/bin/sh";
  cu = "${pkgs.coreutils}/bin";
  wrapperText = c: ''
    #!${sh}
    # pot (pot-kits/1): ${c.n}, a command of ${c.slot}, run by pot under its own policy
    m=@out@/commands/${c.n}.json
    prog=${lib.escapeShellArg c.prog}
    u=$(${cu}/id -un)
    case $u in *[!A-Za-z0-9._-]*|"") h= ;; *) eval "h=~$u" ;; esac
    l=$h/.config/pot/launcher
    # inside a run: /run/pot/policy.json (bubblewrap), or POT_POLICY's (Seatbelt: the run's folder is its /run/pot)
    pol=/run/pot/policy.json
    [ -r "$pol" ] || pol=''${POT_POLICY:-/nonexistent}
    if [ -r "$pol" ]; then
      # a run a v2.18.0+ pot started names its launcher (beside its policy.json, read-only): only that pot, or 126
      if ${pkgs.gnugrep}/bin/grep -q '"launcher"' "$pol"; then
        [ ! -x "''${pol%/*}/launcher" ] || exec "''${pol%/*}/launcher" run --command ${c.n} --manifest "$m" -- "$@"
        echo "pot: ${c.n}: this run's launcher (''${pol%/*}/launcher) is missing, so its children table can't be reached: run ${c.n} on the host" >&2
        exit 126
      fi
      # a run an older pot started: the program, under that run's policy
      [ -n "$prog" ] || { echo "pot: ${c.n}: its program is on the host: run it there" >&2; exit 126; }
      exec "$prog" "$@"
    fi
    why=
    if [ -x "$l" ]; then
      r=$(${cu}/realpath "$l")
      [ ! -e "''${r%/bin/pot}/share/pot/run-1" ] || exec "$l" run --command ${c.n} --manifest "$m" -- "$@"
      why="your root's pot predates wrapped commands: take pot 0.1.0 or later in your root (home-manager switch)"
    fi
    [ -n "$prog" ] || { echo "pot: ${c.n} needs pot (''${why:-no root here: ~/.config/pot/launcher is missing})" >&2; exit 126; }
    echo "pot: ${c.n} runs without pot (''${why:-no root here: ~/.config/pot/launcher is missing})" >&2
    exec "$prog" "$@"
  '';
  bundleFiles = lib.listToAttrs (lib.concatMap (c: [
    { name = "wrappers/bin/${c.n}"; value = wrapperText c; }
    { name = "commands/${c.n}.json"; value = builtins.toJSON { version = 1; command = c.n; kit = c.slot; }; }
  ]) allCmds);
  # kits.just: pot's fixed header, then one recipe per kit recipe and producer recipe
  recipeUnits = lib.optional (selfU != null) (selfU // { slot = "self"; })
    ++ lib.mapAttrsToList (n: u: u // { slot = "scions.${n}"; }) scionUs;
  # F1 (v2.18.0): every recipe is checked here, inside the text the producer writes (nix eval reads kitsJust without a
  # build, so the build's own check would come too late): a name, then words of a safe set, one space apart, the first
  # one of the kit's own commands (a tool, for the producer's). compose.py checks the same at build and at run start.
  # kit 1.3 (exports/1): a recipe may be { run; description; params; produces; }; its params are checked here too, as
  # compose.py checks them (all but compiling a pattern, and matching a default against it, which only Python can do)
  # an ASCII control character (C0 and DEL; [:cntrl:] is byte-wise, so a C1 character is text), as compose.py's _one_line
  ctl = s: builtins.match "[^[:cntrl:]]*" s == null;
  paramFields = [ "type" "description" "required" "default" "pattern" "options" "flag" "position" ];
  paramTypes = [ "string" "bool" "int" "date" "path" "enum" "set" ];
  # a date, YYYY-MM-DD, that is a real one (year 1 to 9999)
  dateOk = s: let
    m = builtins.match "([0-9]{4})-([0-9]{2})-([0-9]{2})" s;
    y = lib.toIntBase10 (lib.elemAt m 0); mo = lib.toIntBase10 (lib.elemAt m 1); d = lib.toIntBase10 (lib.elemAt m 2);
    leap = lib.mod y 4 == 0 && (lib.mod y 100 != 0 || lib.mod y 400 == 0);
    days = lib.elemAt [ 31 (if leap then 29 else 28) 31 30 31 30 31 31 30 31 30 31 ] (mo - 1);
  in m != null && y >= 1 && mo >= 1 && mo <= 12 && d >= 1 && d <= days;
  # a value of param p: null when it is one, else the reason (design: param_value's reasons)
  distinct = l: lib.length (lib.unique l) == lib.length l;
  # a string or path flag's value with no pattern may not start with - (a program may read it as an option); with a
  # pattern, the pattern alone decides, which only Python can match
  dashWhy = p: v: if p.pattern == null && p.flag != null && lib.hasPrefix "-" v
    then "a value that starts with - (give a pattern that allows it)" else null;
  valueWhy = p: v: let opts = lib.concatStringsSep ", " p.options; in
    if p.type == "string" then (if builtins.isString v then dashWhy p v else "a string")
    else if p.type == "path" then (if builtins.isString v then dashWhy p v else "a path (a string)")
    else if p.type == "bool" then (if builtins.isBool v then null else "true or false")
    else if p.type == "int" then (if builtins.isInt v then null else "an int")
    else if p.type == "date" then (if builtins.isString v && dateOk v then null else "a date (YYYY-MM-DD)")
    else if p.type == "enum" then (if builtins.isString v && lib.elem v p.options then null else "one of ${opts}")
    else (if builtins.isList v && lib.all (x: builtins.isString x && lib.elem x p.options) v && distinct v then null
      else "a list of distinct values among ${opts}");
  # one param, checked in design.md's order; its exports/1 form (every field)
  paramOf = where: pn: q: let
    w = "${where}.params.${pn}";
    f = k: if builtins.isAttrs q then q.${k} or null else null;
    p = { name = pn; type = f "type"; description = f "description"; required = q.required or false; default = f "default";
      pattern = f "pattern"; options = f "options"; flag = f "flag"; position = f "position"; };
    strOk = x: builtins.isString x && !(ctl x);
  in
    if builtins.match "[a-z][a-z0-9_]*" pn == null
    then throw "${w}: a param's name is lowercase letters, digits and _ (starting with a letter)"
    else if !builtins.isAttrs q || builtins.attrNames (removeAttrs q paramFields) != [ ]
    then throw "${w}: { type; description; required; default; pattern; options; flag | position; }"
    else if !(lib.elem p.type paramTypes) then throw "${w}.type: one of ${lib.concatStringsSep ", " paramTypes}"
    else if !(p.description == null || strOk p.description) then throw "${w}.description: one line of text"
    else if !builtins.isBool p.required then throw "${w}.required: true or false"
    else if (p.flag == null) == (p.position == null) then throw "${w}: exactly one of flag and position"
    else if p.flag != null && !(builtins.isString p.flag && builtins.match "--?[A-Za-z0-9][A-Za-z0-9-]*" p.flag != null)
    then throw "${w}.flag: -X or --NAME (letters, digits and -)"
    else if p.position != null && !(builtins.isInt p.position && p.position >= 1) then throw "${w}.position: an integer from 1"
    else if p.position != null && p.type == "bool" then throw "${w}: a bool is a flag (position is for values)"
    else if p.pattern != null && !(lib.elem p.type [ "string" "path" ]) then throw "${w}.pattern: for string and path"
    else if p.pattern != null && !(strOk p.pattern) then throw "${w}.pattern: a regular expression, matched against the whole value"
    else if p.options != null && !(lib.elem p.type [ "enum" "set" ]) then throw "${w}.options: for enum and set"
    else if lib.elem p.type [ "enum" "set" ] && !(builtins.isList p.options && p.options != [ ]
      && lib.all strOk p.options && distinct p.options)
    then throw "${w}.options: a list of distinct strings, at least one"
    else if p.required && p.default != null then throw "${w}: required, or a default: not both"
    else if p.default != null && valueWhy p p.default != null then throw "${w}.default: ${valueWhy p p.default}"
    else p;
  # a recipe's params (by name), then the checks across them
  paramsOf = where: ps: let
    all = lib.mapAttrsToList (paramOf where) ps;
    pos = lib.filter (p: p.position != null) all;
    k = lib.length pos;
    lateSet = lib.filter (p: p.position < k && p.type == "set") pos;
    lateOpt = lib.filter (p: p.position < k && !p.required && p.default == null) pos;
    flags = lib.foldl' (acc: p: if p.flag == null then acc else acc // { ${p.flag} = (acc.${p.flag} or [ ]) ++ [ p.name ]; }) { } all;
    dup = lib.filterAttrs (_: v: lib.length v > 1) flags;
    dupF = lib.head (lib.attrNames dup);
  in
    if !builtins.isAttrs ps then throw "${where}.params: { NAME = { type; … }; }"
    else builtins.seq (lib.foldl' (a: p: builtins.seq p a) null all) (
      if lib.sort lib.lessThan (map (p: p.position) pos) != lib.range 1 k
      then throw "${where}.params: positions are 1 to ${toString k}, each once"
      else if lateSet != [ ] then throw "${where}.params.${(lib.head lateSet).name}: a set positional comes last"
      else if lateOpt != [ ] then throw "${where}.params.${(lib.head lateOpt).name}: an optional positional with no default comes last"
      else if dup != { } then throw "${where}.params: two params give the flag ${dupF} (${lib.concatStringsSep " and " (lib.take 2 (lib.sort lib.lessThan dup.${dupF}))})"
      else all);
  recipeOf = { from, cmds, ver, slot }: n: r: let
    v13 = ver == "1.3";
    fields = [ "run" "description" ] ++ lib.optionals v13 [ "params" "produces" ];
    isA = builtins.isAttrs r;
    run = if builtins.isString r then r else if isA && r ? run && builtins.isString r.run then r.run else "";
    desc = if isA && builtins.isString (r.description or "") then r.description or "" else "";
    words = lib.splitString " " run;
    where = "pot: ${from}: recipes.${n}";
    shape = if v13 then "{ run; description; params; produces; } (kit 1.3), or one line" else "{ run; description; } (kit 1.2), or one line";
    newer = lib.findFirst (k: isA && r ? ${k}) null [ "params" "produces" ];
    cmd = lib.head words;
    produces = if isA then r.produces or null else null;
    params = if isA && r ? params && r.params != null then paramsOf where r.params else [ ];
  in
    if builtins.match "[A-Za-z][A-Za-z0-9_-]*" n == null then throw "${where}: a recipe's name is letters, digits, _ and - (starting with a letter)"
    else if from == "kitsFor" && newer != null
    then throw "pot: kitsFor: recipes.${n}.${newer}: only a kit's recipe takes params and produces (a producer's own recipe is not an export)"
    else if ver == "1.2" && newer != null && builtins.attrNames (removeAttrs r [ "run" "description" "params" "produces" ]) == [ ]
    then throw "${where}.${newer} is kit 1.3's (version = \"1.3\")"
    else if isA && builtins.attrNames (removeAttrs r fields) != [ ] then throw "${where}: ${shape}"
    else if v13 && isA && !builtins.isString (r.description or "") then throw "${where}: ${shape}"
    else if run == "" || builtins.match ".*\n.*" desc != null then throw "${where}: ${shape}"
    else if !(lib.all (w: builtins.match "[A-Za-z0-9._/=:,@+%-]+" w != null) words)
    then throw "${where}: literal words only (letters, digits and . _ / = : , @ + % -, one space apart)"
    else if cmds != null && !(lib.elem cmd cmds)
    then throw "${where}: runs ${cmd}, which is not one of this kit's commands (${lib.concatStringsSep ", " cmds})"
    else if produces != null && produces != "check/1"
    then throw "${where}.produces: \"check/1\", the one contract pot writes (or leave it out)"
    else if builtins.seq params (params != [ ] && lib.elem "--" words)
    then throw "${where}: a recipe with params has no -- in its run (pot inserts it before the positionals)"
    else builtins.seq params {
      inherit n from desc cmd; args = lib.drop 1 words;
      # its exports/1 entry (a kit's recipe only)
      export = {
        name = n; kit = slot; command = cmd; inherit produces;
        description = if isA && r ? description then r.description else null;
        inherit params;
      };
    };
  kitRecipes = lib.concatMap (u: lib.mapAttrsToList (recipeOf { from = u.file; cmds = lib.attrNames (u.kit.commands or { });
      ver = u.kit.version or "1.0"; inherit (u) slot; }) (u.kit.recipes or { })) recipeUnits;
  ownRecipes = lib.mapAttrsToList (recipeOf { from = "kitsFor"; cmds = null; ver = "1.2"; slot = null; }) recipes;
  allRecipes = kitRecipes ++ ownRecipes;
  recipeNames = lib.foldl' (acc: r: acc // { ${r.n} = (acc.${r.n} or [ ]) ++ [ r.from ]; }) { } allRecipes;
  recipeTwice = lib.filterAttrs (_: v: lib.length v > 1) recipeNames;
  recipeText = r: "\n" + lib.optionalString (r.desc != "") "# ${lib.replaceStrings [ "\n" ] [ " " ] r.desc}\n"
    + "[positional-arguments]\n${r.n} *args:\n    exec \"{{tools}}/bin/${r.cmd}\"${lib.concatMapStrings (a: " '" + a + "'") r.args} \"$@\"\n";
  kitsJust = if recipeTwice != { }
    then throw "pot: kitsFor: two recipes are named ${lib.head (lib.attrNames recipeTwice)} (${lib.concatStringsSep " and " recipeTwice.${lib.head (lib.attrNames recipeTwice)}})"
    else "# Generated from the kits' recipes (pot-kits/1) by the bundle's producer, which writes and compares it:\n"
    + "# do not edit. The importing justfile defines `tools`, the tools package (its root, not its bin/).\n"
    + lib.concatMapStrings recipeText (lib.sort (a: b: a.n < b.n) allRecipes);
  # exports/1: the kits' recipes (never the producer's own), as exports.facts.json and passthru.exportsFacts; its bytes
  # are Python's json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False) + "\n" (attrNames are sorted already)
  pretty = ind: v: let i = ind + "  "; in
    if builtins.isAttrs v then
      (if builtins.attrNames v == [ ] then "{}"
       else "{\n" + lib.concatMapStringsSep ",\n" (k: i + builtins.toJSON k + ": " + pretty i v.${k}) (builtins.attrNames v) + "\n" + ind + "}")
    else if builtins.isList v then
      (if v == [ ] then "[]" else "[\n" + lib.concatMapStringsSep ",\n" (x: i + pretty i x) v + "\n" + ind + "]")
    else builtins.toJSON v;
  # pot's release: VERSION in pot.py (AGENTS.md rule 4), read as flake.nix reads it
  potVersion = builtins.head (builtins.match "VERSION = \"([^\"]+)\"" (lib.findFirst (lib.hasPrefix "VERSION = ")
    (throw "pot.py: no VERSION line") (lib.splitString "\n" (builtins.readFile "${potSrc}/pot.py"))));
  exportsFacts = if kitRecipes == [ ] then ""
    else builtins.seq kitsJust (pretty "" {
      contract = "exports/1";
      producer = { tool = "pot"; version = potVersion; };
      exports = map (r: r.export) (lib.sort (a: b: a.n < b.n) kitRecipes);
    } + "\n");
  env = pkgs.buildEnv {
    name = "pot-kits-tools";
    paths = tools ++ (if selfU == null then [ ] else selfU.kit.tools or [ ]);
  };
  potKits = pkgs.runCommand "pot-kits" ({
  passthru = {
    # the wrappers alone, for the producer's tools (mkFlake puts them over the tools of the same name)
    wrappers = pkgs.runCommand "pot-kits-wrappers" { } ''
      mkdir -p $out/bin
      for f in ${potKits}/wrappers/bin/*; do [ ! -e "$f" ] || ln -s "$f" $out/bin/; done
    '';
    inherit kitsJust exportsFacts;
  };
  nativeBuildInputs = [ pkgs.python3 ];
  filesJson = builtins.toJSON bundleFiles;
  inherit kitsJust;
  kitJson = builtins.toJSON {
    version = 1;
    self = if selfU == null then null else manifest selfU;
    scions = lib.mapAttrs (_: manifest) scionUs;
    protect = files;
  };
  passAsFile = [ "kitJson" "filesJson" "kitsJust" ] ++ lib.optional (exportsFacts != "") "exportsFacts";
} // lib.optionalAttrs (exportsFacts != "") { inherit exportsFacts; }) ''
  mkdir -p $out/bin
  cp "$kitJsonPath" $out/kit.json
  python3 -I ${potSrc}/compose.py validate $out/kit.json
  cp "$kitsJustPath" $out/kits.just
  [ -z "''${exportsFactsPath:-}" ] || cp "$exportsFactsPath" $out/exports.facts.json
  python3 -I - "$filesJsonPath" "$out" <<'PY'
  import json, os, sys
  out = sys.argv[2]
  for rel, text in json.load(open(sys.argv[1])).items():
      p = os.path.join(out, rel)
      os.makedirs(os.path.dirname(p), exist_ok=True)
      with open(p, "w") as f:
          f.write(text.replace("@out@", out))
      if rel.startswith("wrappers/"):
          os.chmod(p, 0o555)
  PY
  # bin/: the tools, each declared command's wrapper in place of the program of that name (v2.18.0)
  for f in ${env}/bin/*; do [ ! -e "$f" ] || ln -s "$f" $out/bin/; done
  if [ -d $out/wrappers/bin ]; then for w in $out/wrappers/bin/*; do ln -sfn "$w" $out/bin/; done; fi
  cp ${pkgs.closureInfo { rootPaths = [ env ] ++ lib.concatMap (u: kitLib.roots u.kit) units; }}/store-paths $out/closure
'';
in
if !builtins.isAttrs recipes || badRecipes != [ ]
then throw (let b = lib.head (badRecipes ++ [ "?" ]); r = recipes.${b} or null;
    newer = if builtins.isAttrs r then lib.findFirst (k: r ? ${k}) null [ "params" "produces" ] else null; in
  if newer != null then "pot: kitsFor: recipes.${b}.${newer}: only a kit's recipe takes params and produces (a producer's own recipe is not an export)"
  else "pot: kitsFor: recipes.${b} is \"<command> <args>\" or { run; description; }")
else if twice != { }
then throw "pot: kitsFor: two kits ship a command named ${lib.head (lib.attrNames twice)} (${lib.concatStringsSep " and " twice.${lib.head (lib.attrNames twice)}}): a wrapper has one name"
else if recipeTwice != { }
then throw "pot: kitsFor: two recipes are named ${lib.head (lib.attrNames recipeTwice)} (${lib.concatStringsSep " and " recipeTwice.${lib.head (lib.attrNames recipeTwice)}})"
else if badCmd != [ ]
then throw "pot: kitsFor: a command name is letters, digits, . _ and - (${(lib.head badCmd).n})"
else potKits
