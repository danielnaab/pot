# homeManagerModules.pot: a personal root in home-manager (design §13.1, D1). programs.pot's options are
# pot.lib.mkRoot's arguments; the module builds the root's pot, puts it on PATH, and points
# ~/.config/pot/launcher at it (the pointer pot's wrappers read from 1b). It asserts that
# workmux's Docker sandbox is off: pot replaces it for agent panes, never stacks with it.
{ mkRoot }:
{ config, lib, pkgs, ... }:

let
  cfg = config.programs.pot;
  t = lib.types;
  opt = type: default: description: lib.mkOption { inherit type default description; };
  defaultInstance = cfg.defaultInstance;
  # every default names a declared instance (mkRoot checks too; here the messages name what was typed)
  instancesOf = base: map (n: lib.removePrefix "${base}@" n) (lib.filter (lib.hasPrefix "${base}@") (lib.attrNames cfg.kits));
  typed = base: "programs.pot.defaultInstance.${base} = \"${cfg.defaultInstance.${base}}\"";
  badDefaults = lib.concatLists (lib.mapAttrsToList (base: inst:
    let have = instancesOf base; in
    lib.optional (!(lib.elem inst have))
      (if have == [ ] then "programs.pot.defaultInstance.${base}: programs.pot.kits has no ${base}@NAME"
       else "${typed base}: programs.pot.kits declares ${lib.concatMapStringsSep ", " (i: "${base}@${i}") have}"))
    defaultInstance);
  checked = if badDefaults == [ ] then defaultInstance else throw (lib.concatStringsSep "; " badDefaults);
  pot = mkRoot {
    inherit pkgs;
    defaultInstance = checked;
    name = "home-manager";
    inherit (cfg) grantsFile stateDir contexts defaultContext kits hidden tools bindings rootRepos agentMarkers
      repoKits inspect caBundle limits clones sealedProtect container msb defaultBackend releaseSigners
      edgeSigners edge;
  };
in
{
  # v2.15.0's defaultAccount: deprecated in v2.16.0, gone in v2.17.0
  imports = [ (lib.mkRemovedOptionModule [ "programs" "pot" "defaultAccount" ]
    "Use programs.pot.defaultInstance.<kit> = \"NAME\" (v2.17.0).") ];

  options.programs.pot = {
    enable = lib.mkEnableOption "pot, a sandbox for agents and other commands (experimental)";
    grantsFile = opt t.str "~/.config/pot/grants.json" "The grants file (hidden from every run). Track it in your root's repository.";
    stateDir = opt t.str "~/.local/state/pot" "pot's runs, logs, caches and state (hidden from every run).";
    contexts = opt (t.attrsOf (t.attrsOf t.anything)) { } "Contexts added to, or changing, host inspect work dispatch.";
    defaultContext = opt t.str "work" "The context of `pot CMD`.";
    kits = opt (t.attrsOf (t.attrsOf t.anything)) { } "Root kits, by name (NAME, or NAME@INSTANCE): pot.kits.claude-code { … }, or a kit's data.";
    defaultInstance = opt (t.attrsOf t.str) { } "Per kit, the instance a command with several gets with no @NAME, --instance or matching caller variables: { claude-code = \"personal\"; }.";
    agentMarkers = opt (t.listOf t.str) [ ] "Variables that mean an agent is the caller (pot grant refuses; no inline prompt), beyond the floor (CODEX_SANDBOX, CLAUDECODE, POT) and each kit's agent.markers.";
    hidden = opt (t.listOf t.str) [ ] "Paths hidden from every run, beyond pot's defaults.";
    sealedProtect = opt (t.listOf t.str) [ "**/.pi" ] "Protected folders that are sealed under bubblewrap (v2.19.1): each entry stays read-only, and a new entry lasts for the run alone (pi takes a lock beside its settings.json). Each must also be protected.";
    tools = opt (t.listOf t.package) [ ] "Packages on every run's PATH, after the standard set.";
    bindings = opt (t.attrsOf (t.attrsOf (t.attrsOf t.anything))) { } "bindings.<capability>.\"<selector>\": how each capability is carried out.";
    rootRepos = opt (t.listOf t.str) [ "~/.workstation" ] "This root's source repositories: pot work refuses them. The module can't see which repository holds the home-manager flake, so the default is ~/.workstation.";
    repoKits = opt (t.attrsOf (t.attrsOf t.anything)) { } "Repo kits for repositories with no pot-kits of their own, by origin pattern; for one with pot-kits, an entry adds to its own kit.";
    inspect = opt (t.attrsOf t.anything) { } "inspect.home: what pot inspect reads in ~ (replaces [ \"~/src\" ]).";
    limits = opt (t.attrsOf (t.either t.str t.int)) { } "The resource scope of runs without a terminal (a systemd user scope): { memoryMax = \"50%\"; tasksMax = 2048; } (these are the defaults).";
    clones = opt (t.attrsOf (t.either t.str t.int)) { } "Dispatch clones kept: { keepDays = 14; maxSize = \"20G\"; } (the defaults). pot discards only clones that are fetched, discarded or have no commits.";
    caBundle = opt (t.nullOr t.path) null "A CA bundle, at /etc/ssl/certs/ca-certificates.crt in every run.";
    container = opt (t.nullOr (t.attrsOf t.anything)) null "Linux: offer the container backend too: { engine = \"podman\"; } (or \"docker\"), with program (an absolute path, or a package with bin/ENGINE: podman's default is pkgs.podman, docker's must be given; pot never runs an engine it finds on PATH) and image (docker's empty image).";
    msb = opt (t.nullOr (t.attrsOf t.anything)) null "x86_64 Linux and Apple-silicon macOS: offer the msb backend too, a microVM per run under the pinned msb (KVM or Hypervisor.framework; dispatch clones only): { } or { cpus = 2; memory = \"4G\"; disk = \"16G\"; maxDuration = \"12h\"; bundleMax = \"2G\"; } (the defaults). On macOS, guestTools = pkgs: [ pkgs.ripgrep ]: the packages on a VM run's PATH in place of tools, from the guest's (aarch64-linux) package set, built when a run needs them; one with no aarch64-linux build is a gap, not an error (one definition: not merged as a list). A context names it: contexts.vm = { extends = \"dispatch\"; backend = \"msb\"; }.";
    defaultBackend = opt (t.nullOr t.str) null "The backend of a context whose backend is auto: bubblewrap (Seatbelt on macOS) unless \"container\" (with programs.pot.container); never \"msb\", which runs dispatch clones only.";
    releaseSigners = opt (t.nullOr t.path) null "An allowed_signers file (0.6.0): a kit whose source changed only by moving pins (flake.lock inputs, submodules) to release tags that one of these signers signed keeps its grant. Only the root names release signers, never a repository. null: every changed source asks, as before.";
    edgeSigners = opt (t.nullOr t.path) null "An allowed_signers file (0.8.0), with edge: a repo kit whose source changed only by moving pins (flake.lock inputs, gitlinks) to commits on a provider's branch that edge lists for it, each commit signed by one of these signers, keeps its grant. null: no edge moves.";
    edge = opt (t.attrsOf (t.listOf (t.submodule { options = { url = lib.mkOption { type = t.str; description = "The provider's git URL (compared as host[:port]/path)."; }; branch = opt t.str "main" "The branch the repository may follow."; }; }))) { } "0.8.0: which repositories may follow which providers' branches without a grant, by the repo kit's identity without repo: { \"platform-vm:2222/daniel/potting-shed\" = [ { url = \"https://github.com/danielnaab/pot\"; branch = \"main\"; } ]; }. Only the root opts a repository in; with edgeSigners.";
    package = lib.mkOption { type = t.package; readOnly = true; description = "The root's pot."; };
  };

  config = lib.mkIf cfg.enable {
    programs.pot.package = pot;
    home.packages = [ pot ];
    home.file.".config/pot/launcher".source = "${pot}/bin/pot";
    assertions = [ {
      assertion = !(lib.attrByPath [ "workmux" "sandbox" "enable" ] false config);
      message = "programs.pot.enable: set workmux.sandbox.enable = false (pot replaces workmux's Docker sandbox for agent panes; it never stacks with it)";
    } ];
  };
}
