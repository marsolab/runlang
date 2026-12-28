#!/bin/sh
# Run inside a disposable glibc Linux container with a read-only checkout.
# The test harness stays outside the compiler's filesystem throughout.
set -eu
umask 022
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
root="$work/root"
mkdir -p "$root/bootstrap" "$root/tmp" "$root/app"
chown 65534:65534 "$root/tmp" "$root/app"

cc -O1 -fno-inline-functions -fno-stack-protector -fstack-clash-protection \
    -pthread bootstrap/run.c -ldl -lm -o "$root/seed"
find src/compiler src/runtime src/library -type f \
    \( -name '*.run' -o -name '*.abi' -o -name packages.txt \) \
    ! -name '*_test.run' ! -path '*/tests/*' -exec cp --parents -t "$root" '{}' +
cp bootstrap/native-abi "$root/bootstrap/"
cp ../examples/hello/main.run "$root/hello.run"
cp tests/native_codegen/channels/packets.run "$root/packets.run"

# The seed may need the host compiler's unwinder. Successive generations
# receive only the platform loader, libc, libm, libdl and libpthread.
ldd "$root/seed" > "$work/needed"
libdir=$(dirname "$(awk '/libc.so.6 => / {print $3}' "$work/needed")")
awk '/=> \// {print $3} $1 ~ /^\// {print $1}' "$work/needed" |
    while read -r lib; do cp -L --parents "$lib" "$root"; done
for name in libm.so.6 libdl.so.2 libpthread.so.0; do
    cp -L --parents "$libdir/$name" "$root"
done

isolated() {
    env -i PATH= HOME=/tmp TMPDIR=/tmp RUN_MAXPROCS=1 \
        /usr/sbin/chroot --userspec=65534:65534 "$root" "$@"
}

isolated /seed install --prefix /app
# An administrator can install the sources for an unprivileged developer.
# The production build must still work with this entire tree read-only.
chown -R 0:0 "$root/app/share"
test "$(stat -c %a "$root/app/share/run/stdlib/packages.txt")" = 644
test "$(stat -c %a "$root/app/bin/run")" = 755
mv "$root/seed" "$work/generation1"
find "$root" -name libgcc_s.so.1 -exec mv '{}' "$work/" \;
isolated /app/bin/run build -o /app/bin/next src/compiler
cmp "$root/app/bin/run" "$root/app/bin/next"
sha256sum "$root/app/bin/run" "$root/app/bin/next"
mv "$root/app/bin/run" "$work/generation2"

# Publishing a complete output must respect a restrictive umask too.
(
    umask 077
    isolated /app/bin/next install --sources-only --prefix /tmp/private
    test "$(stat -c %a "$root/tmp/private/share/run/stdlib/packages.txt")" = 600
    isolated /app/bin/next build -o /app/hello /hello.run
    test "$(stat -c %a "$root/app/hello")" = 700
)
test "$(isolated /app/hello)" = 'Hi there! 👋'
isolated /app/bin/next build -o /app/packets /packets.run
sed -n 's|^// expect: ||p' tests/native_codegen/channels/packets.run > "$work/expected"
isolated /app/packets > "$work/result"
cmp "$work/expected" "$work/result"
echo 'Linux source bootstrap passed with no shell, toolchain or SDK in the root.'
