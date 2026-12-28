#!/usr/bin/env bash
#
# create-release-tarball.sh
#
# Packages the output of zig build distribution into a release tarball for the
# Run language compiler.
#
# Usage:
#   ./run/scripts/create-release-tarball.sh \
#       --version 0.1.0 \
#       --os linux \
#       --arch amd64 \
#       [--output-dir .]

set -euo pipefail

VERSION=""
OS=""
ARCH=""
OUTPUT_DIR="."
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
PREFIX="$SCRIPT_DIR/../zig-out"

usage() {
    cat <<EOF
Usage: $0 --version VERSION --os OS --arch ARCH [--output-dir DIR]

Arguments:
  --version VERSION   Release version (e.g. 0.1.0) [required]
  --os OS             Target OS: linux or darwin [required]
  --arch ARCH         Target arch: amd64 or arm64 [required]
  --output-dir DIR    Directory to write the tarball (default: .)
  --prefix DIR        Distribution built by Run (default: run/zig-out)
EOF
    exit 1
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --version)
            VERSION="$2"
            shift 2
            ;;
        --os)
            OS="$2"
            shift 2
            ;;
        --arch)
            ARCH="$2"
            shift 2
            ;;
        --prefix)
            PREFIX="$2"
            shift 2
            ;;
        --output-dir)
            OUTPUT_DIR="$2"
            shift 2
            ;;
        -h|--help)
            usage
            ;;
        *)
            echo "Error: unknown argument: $1" >&2
            usage
            ;;
    esac
done

if [[ -z "$VERSION" || -z "$OS" || -z "$ARCH" ]]; then
    echo "Error: --version, --os, and --arch are required." >&2
    usage
fi

DIRNAME="run-${VERSION}-${OS}-${ARCH}"
TARBALL="${DIRNAME}.tar.gz"

# Stage only the files used by installed compilers, even when zig-out also
# contains test binaries or intermediate bootstrap generations.
STAGING=$(mktemp -d)
trap 'rm -rf "$STAGING"' EXIT
DEST="$STAGING/$DIRNAME"
"$SCRIPT_DIR/install-prefix.sh" "$DEST" "$PREFIX"
install -m 755 "$SCRIPT_DIR/install-prefix.sh" "$DEST/install.sh"
cp "$SCRIPT_DIR/../../LICENSE" "$SCRIPT_DIR/../../README.md" "$DEST/"

mkdir -p "$OUTPUT_DIR"
COPYFILE_DISABLE=1 tar --no-xattrs -czf "$OUTPUT_DIR/$TARBALL" -C "$STAGING" "$DIRNAME"
echo "$OUTPUT_DIR/$TARBALL"
