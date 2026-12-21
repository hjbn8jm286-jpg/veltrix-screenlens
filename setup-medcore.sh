#!/usr/bin/env bash
# Fetch only the sources needed by SwiftPM. Never replace a developer checkout.
set -euo pipefail
cd "$(dirname "$0")"
revision=12866302214d76f91249ce8ea6621d0ee63a0199
dest=.deps/MedCore

if [[ -f ../MedCore/Package.swift ]]; then
  echo "Using ../MedCore"
  exit 0
fi
if [[ -e "$dest" ]]; then
  if [[ -f "$dest/Package.swift" && -d "$dest/Sources/MedCoreCore" ]] &&
    [[ "$(git -C "$dest" rev-parse HEAD)" == "$revision" ]]; then
    echo "Using cached MedCore $revision"
    exit 0
  fi
  echo "Move the incomplete or different checkout at $dest aside before retrying." >&2
  exit 1
fi

mkdir -p .deps
temp="$(mktemp -d .deps/install.XXXXXXXX)"
trap 'rm -rf "$temp"' EXIT
git init -q "$temp/MedCore"
(
  cd "$temp/MedCore"
  git remote add origin https://github.com/hjbn8jm286-jpg/medcore.git
  git sparse-checkout init --cone
  git sparse-checkout set Sources
  git fetch --quiet --no-tags --depth=1 --filter=blob:none origin "$revision"
  git checkout --quiet --detach "$revision"
  test -f Package.swift && test -d Sources/MedCoreCore
)
mv "$temp/MedCore" "$dest"
echo "MedCore $revision is ready."
