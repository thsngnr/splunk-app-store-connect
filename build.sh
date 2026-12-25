#!/usr/bin/env bash
# Build dist/TA-appstore-<ver>.tar.gz
# Needs ucc-gen on PATH (pip install splunk-add-on-ucc-framework).
set -euo pipefail
VER="${1:-0.2.0}"
cd "$(dirname "$0")"
export COPYFILE_DISABLE=1   # macOS: no AppleDouble (._*) files, Splunkbase rejects them
rm -rf build && mkdir -p dist
(cd TA-appstore && ucc-gen build --source package --ta-version "$VER" -o ../build --python-binary-name python3)
rm -f build/TA-appstore/VERSION
find build \( -name '._*' -o -name __pycache__ \) -prune -exec rm -rf {} +
xattr -rc build 2>/dev/null || true
tar --no-xattrs -C build -czf "dist/TA-appstore-$VER.tar.gz" TA-appstore
ls -l dist
