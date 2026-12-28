#!/usr/bin/env bash
#
# create-dmg.sh — Create a macOS DMG installer for the Run language compiler.
#
# Usage:
#   ./run/scripts/create-dmg.sh \
#       --version 0.1.0 \
#       --binary-path run/zig-out/bin/run \
#       --lib-path run/zig-out/lib/librunrt.a \
#       --include-dir run/zig-out/include/run \
#       --output-dir dist/
#

set -euo pipefail

VERSION=""
BINARY_PATH=""
LIB_PATH=""
INCLUDE_DIR=""
OUTPUT_DIR="."
SIGN_IDENTITY=""

usage() {
    cat <<EOF
Usage: $0 --version VERSION --binary-path PATH --lib-path PATH --include-dir PATH [--output-dir DIR] [--sign-identity IDENTITY]

Arguments:
  --version VERSION        Release version (e.g. 0.1.0) [required]
  --binary-path PATH       Path to the 'run' binary [required]
  --lib-path PATH          Path to librunrt.a [required]
  --include-dir PATH       Path to the include/run directory containing .h files [required]
  --output-dir DIR         Directory to write the DMG (default: .)
  --sign-identity IDENTITY Developer ID to sign the binary and DMG (optional)
EOF
    exit 1
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --version)       VERSION="$2";       shift 2 ;;
        --binary-path)   BINARY_PATH="$2";   shift 2 ;;
        --lib-path)      LIB_PATH="$2";      shift 2 ;;
        --include-dir)   INCLUDE_DIR="$2";   shift 2 ;;
        --output-dir)    OUTPUT_DIR="$2";    shift 2 ;;
        --sign-identity) SIGN_IDENTITY="$2"; shift 2 ;;
        -h|--help)       usage ;;
        *)               echo "Error: unknown argument: $1" >&2; usage ;;
    esac
done

if [[ -z "$VERSION" || -z "$BINARY_PATH" || -z "$LIB_PATH" || -z "$INCLUDE_DIR" ]]; then
    echo "Error: --version, --binary-path, --lib-path, and --include-dir are required." >&2
    usage
fi

if [[ "$(uname -s)" != "Darwin" ]]; then
    echo "Error: this script only works on macOS." >&2
    exit 1
fi

DMG_NAME="Run-${VERSION}.dmg"
STAGING_DIR="$(mktemp -d)"
trap 'rm -rf "$STAGING_DIR"' EXIT

VOLUME_NAME="Run ${VERSION}"
DMG_CONTENT="${STAGING_DIR}/dmg-content"

echo "==> Creating DMG staging area..."

# Create directory structure.
mkdir -p "${DMG_CONTENT}/bin"
mkdir -p "${DMG_CONTENT}/lib"
mkdir -p "${DMG_CONTENT}/include/run"

# Copy the compiler, both archives and the architecture-independent resources.
install -m 755 "$BINARY_PATH" "${DMG_CONTENT}/bin/run"
install -m 644 "$LIB_PATH" "${DMG_CONTENT}/lib/librunrt.a"
install -m 644 "$(dirname "$LIB_PATH")/librunxev.a" "${DMG_CONTENT}/lib/librunxev.a"
if [[ -f "$(dirname "$LIB_PATH")/librunrt-link.dylib" ]]; then
    install -m 755 "$(dirname "$LIB_PATH")/librunrt-link.dylib" "${DMG_CONTENT}/lib/"
fi
cp -R "$INCLUDE_DIR/." "${DMG_CONTENT}/include/run/"
mkdir -p "${DMG_CONTENT}/share/run"
cp -R "$INCLUDE_DIR/../../share/run/." "${DMG_CONTENT}/share/run/"
test -f "${DMG_CONTENT}/share/run/stdlib/packages.txt"
test -f "${DMG_CONTENT}/share/run/runtime/system/runtime.run"
test "$(cat "${DMG_CONTENT}/share/run/source-runtime")" = 1

# Copy LICENSE if available in the repo root.
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
[[ -f "${REPO_ROOT}/LICENSE" ]] && cp "${REPO_ROOT}/LICENSE" "${DMG_CONTENT}/"

# ---------------------------------------------------------------------------
# README.txt
# ---------------------------------------------------------------------------

cat > "${DMG_CONTENT}/README.txt" <<EOF
Run Language Compiler v${VERSION}
==================================

Run is a systems programming language with Go simplicity and low-level control.

Contents:
  bin/run                       — compiler and developer tools
  lib/librunrt.a, librunxev.a   — runtime and event loop libraries
  include/run/                  — runtime headers
  share/run/                    — Run runtime sources, ABI layouts and standard library

Run \`sudo ./install.sh\` to install in /usr/local, or pass a different prefix
as the first argument to ./install.sh.

Run builds programs directly on macOS. Keep bin/ and share/run/ under the same prefix.

More information: https://runlang.dev
Source code:       https://github.com/marsolab/runlang
EOF

# ---------------------------------------------------------------------------
# install.sh (bundled installer)
# ---------------------------------------------------------------------------

install -m 755 "${SCRIPT_DIR}/install-prefix.sh" "${DMG_CONTENT}/install.sh"

# ---------------------------------------------------------------------------
# Sign the binary (if identity provided)
# ---------------------------------------------------------------------------

if [[ -n "$SIGN_IDENTITY" ]]; then
    echo "==> Signing binary with identity: ${SIGN_IDENTITY}"
    codesign --force --options runtime --timestamp --sign "$SIGN_IDENTITY" "${DMG_CONTENT}/bin/run"
    codesign --verify --verbose=2 "${DMG_CONTENT}/bin/run"
fi

# ---------------------------------------------------------------------------
# Create the DMG
# ---------------------------------------------------------------------------

echo "==> Creating DMG..."
mkdir -p "$OUTPUT_DIR"

hdiutil create \
    -volname "$VOLUME_NAME" \
    -srcfolder "$DMG_CONTENT" \
    -ov \
    -format UDZO \
    "${OUTPUT_DIR}/${DMG_NAME}"

if [[ -n "$SIGN_IDENTITY" ]]; then
    echo "==> Signing DMG..."
    codesign --force --sign "$SIGN_IDENTITY" "${OUTPUT_DIR}/${DMG_NAME}"
fi

echo "==> DMG created: ${OUTPUT_DIR}/${DMG_NAME}"
