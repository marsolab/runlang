#!/bin/sh
# Offline installer included at the root of every release archive and disk image.
set -eu
dest=${1:-/usr/local}
src=${2:-$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)}

for path in bin/run bin/run-tools lib/librunrt.a lib/librunxev.a include/run/run_owner.h share/run/stdlib/packages.txt; do
    if [ ! -f "$src/$path" ]; then
        printf 'Incomplete Run distribution: missing %s\n' "$path" >&2
        exit 1
    fi
done

install -d "$dest/bin" "$dest/lib" "$dest/include/run" "$dest/share/run"
install -m 755 "$src/bin/run" "$src/bin/run-tools" "$dest/bin/"
install -m 644 "$src/lib/librunrt.a" "$src/lib/librunxev.a" "$dest/lib/"
for shared in librunrt-link.dylib librunrt-link.so; do
    if [ -f "$src/lib/$shared" ]; then
        install -m 755 "$src/lib/$shared" "$dest/lib/"
    fi
done
cp -R "$src/include/run/." "$dest/include/run/"
cp -R "$src/share/run/." "$dest/share/run/"
