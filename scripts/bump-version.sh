#!/usr/bin/env bash
# Set the version shown next to the title. Usage: scripts/bump-version.sh 1.2.0   (or: major | minor | patch)
set -euo pipefail
FILE="$(cd "$(dirname "$0")/.." && pwd)/exatk/__init__.py"
current="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$FILE")"
IFS=. read -r MA MI PA <<<"$current"
case "${1:-}" in
  major) new="$((MA + 1)).0.0" ;;
  minor) new="$MA.$((MI + 1)).0" ;;
  patch) new="$MA.$MI.$((PA + 1))" ;;
  *) [[ "${1:-}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "usage: $0 X.Y.Z | major | minor | patch   (current: $current)" >&2; exit 2; }; new="$1" ;;
esac
sed -i.bak "s/^__version__ = \".*\"/__version__ = \"$new\"/" "$FILE" && rm "$FILE.bak"      # works with GNU and BSD sed
echo "version $current -> $new"
