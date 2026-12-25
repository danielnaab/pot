#!/usr/bin/env bash
# tests/consumer-eval.sh: evaluate a pot consumer (tests/consumer) read-only, the way `tuteur ci check` runs
# `nix flake check --no-build` on a fresh CI runner, against a copy of this checkout whose core/pot.py carries a
# probe line, so no store path pot builds exists yet. Exit 0 when it evaluates.
set -euo pipefail
src=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap '[ -n "${KEEP:-}" ] || rm -rf "$work"' EXIT
mkdir -p "$work/pot"
(cd "$src" && tar --exclude=./.git --exclude=./result -cf - .) | tar -C "$work/pot" -xf -
printf '# consumer-eval probe %s\n' "$$-$RANDOM-$(date +%s%N)" >> "$work/pot/core/pot.py"
nix --extra-experimental-features 'nix-command flakes' flake check --no-build --no-write-lock-file \
  --override-input pot "path:$work/pot" "path:$work/pot/tests/consumer"
echo "consumer-eval: the consumer evaluates read-only with a pot no store holds"
