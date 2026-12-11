#!/usr/bin/env bash
# Install only the upstream skill, without global configuration, hooks, or runtime dependencies.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
revision=04977e15f3dfd6ee4b74c887dac3eb52665d6c92
dest="$root/.agents/skills/hallmark"
if [[ -e "$dest" || -L "$dest" ]]; then
  if [[ -f "$dest/SKILL.md" && "$(cat "$dest/.revision" 2>/dev/null)" == "$revision" ]]; then
    printf 'Hallmark is already installed at %s\n' "$dest"
    exit 0
  fi
  printf 'Refusing to replace an existing skill at %s\n' "$dest" >&2
  exit 1
fi
mkdir -p "$(dirname "$dest")"
tmp=$(mktemp -d "$(dirname "$dest")/.hallmark-install.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
git -C "$tmp" init -q
git -C "$tmp" fetch -q --depth 1 --filter=blob:none https://github.com/nutlope/hallmark.git "$revision"
mkdir "$tmp/skill"
git -C "$tmp" archive "$revision:skills/hallmark" | tar -xf - -C "$tmp/skill"
test -s "$tmp/skill/SKILL.md"
test -s "$tmp/skill/LICENSE"
printf '%s\n' "$revision" > "$tmp/skill/.revision"
mv "$tmp/skill" "$dest"
printf 'Installed Hallmark at %s\n' "$dest"
