#!/usr/bin/env bash
# Run on Linux x86-64 against a staged or published Run alpha.
set -euo pipefail
script_dir=$(cd "$(dirname "$0")" && pwd)
version=${1:?expected version without v}
dist=$(cd "${2:?expected release directory}" && pwd)
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+-alpha\.[0-9]+$ ]]
name="run-$version"
temp=$(mktemp -d)
trap 'rm -rf "$temp"' EXIT

(
  cd "$dist"
  printf '%s\n' "$name"-{linux,darwin}-{amd64,arm64}.tar.gz \
    "$name"-windows-{amd64,arm64}.zip "$name"-darwin-universal.dmg | sort > "$temp/expected"
  awk '{print $2}' "$name-checksums.txt" | sort | diff -u "$temp/expected" -
  sha256sum --strict --check "$name-checksums.txt"
)
python3 - "$dist/$name"-windows-*.zip <<'PYTHON'
from pathlib import Path
import sys
from zipfile import ZipFile

for filename in sys.argv[1:]:
    with ZipFile(filename) as archive:
        assert archive.testzip() is None, filename
        for member in ("bin/run.exe", "bin/runrt-link.dll", "share/run/stdlib/packages.txt"):
            assert archive.getinfo(f"{Path(filename).stem}/{member}").file_size, member
PYTHON
for archive in "$dist/$name"-*.tar.gz; do
  flags=()
  if [[ "$archive" == "$dist/$name-linux-amd64.tar.gz" ]]; then
    flags+=(--native)
  fi
  python3 "$script_dir/../run/tests/release/installation.py" "$archive" "${flags[@]}"
done
tar xzf "$dist/$name-linux-amd64.tar.gz" -C "$temp"
test "$("$temp/$name-linux-amd64/bin/run" --version)" = "run $version"
