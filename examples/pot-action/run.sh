#!/bin/sh
# pot-action, step 2: run one pot command under an exported root (docs/reference/release.md#what-is-next).
#   run.sh POT_HOME ROOT ENGINE VARIABLES_FILE COMMAND_FILE
# VARIABLES_FILE: one NAME=value per line (blank lines ignored); each becomes a variable of pot's process only, never
# of a later step, and pot passes on only those a kit asks for. COMMAND_FILE: pot's arguments, one per line (blank lines ignored),
# so no word is split or expanded by a shell. Both files are removed once read.
set -eu

[ "$#" -eq 5 ] || { echo "usage: run.sh POT_HOME ROOT ENGINE VARIABLES_FILE COMMAND_FILE" >&2; exit 2; }
home=$1 root=$2 engine=$3 vars=$4 cmdfile=$5

case "$engine" in
  docker | podman) ;;
  *) echo "pot-action: engine is docker or podman (not '$engine')" >&2; exit 2;;
esac
# the engine at an absolute path, for the exported root: pot never runs one it finds on PATH, so the action resolves
# it once, here, from the runner's own PATH
enginepath=$(command -v "$engine") || { echo "pot-action: $engine is missing" >&2; exit 1; }

# the variables: names checked, values kept byte for byte (but the newline that ends each line)
while IFS= read -r line || [ -n "$line" ]; do
  [ -n "$line" ] || continue
  name=${line%%=*}
  [ "$name" != "$line" ] || { echo "pot-action: a line of variables is not NAME=value" >&2; exit 2; }
  case "$name" in
    "" | [0-9]* | *[!A-Za-z0-9_]*) echo "pot-action: '$name' is not a variable name" >&2; exit 2;;
    POT_* | PATH | HOME) echo "pot-action: variables may not set $name" >&2; exit 2;;
  esac
  export "$name=${line#*=}"
done < "$vars"
rm -f "$vars"

# pot's arguments, one per line, as positional parameters (no splitting or globbing)
set --
while IFS= read -r arg || [ -n "$arg" ]; do
  [ -n "$arg" ] || continue
  set -- "$@" "$arg"
done < "$cmdfile"
rm -f "$cmdfile"
[ "$#" -gt 0 ] || { echo "pot-action: command is empty" >&2; exit 2; }

[ -d "$root" ] || { echo "pot-action: root '$root' is not a folder (an exported root, built where Nix is)" >&2; exit 1; }
# Not built yet (plan step 7, slice 2): the release's bin/pot and an exported root. The interface assumed here:
# bin/pot --root ROOT reads ROOT/root.json, and POT_ENGINE_PROGRAM names the engine the export's config left open.
[ -x "$home/bin/pot" ] || { echo "pot-action: $home has no bin/pot: this pot release predates runs without Nix (docs/reference/release.md#what-is-next)" >&2; exit 1; }
unset POT_HOME POT_ROOT POT_ENGINE   # the action step's, not pot's
POT_ENGINE_PROGRAM=$enginepath exec "$home/bin/pot" --root "$root" "$@"
