#!/usr/bin/env bash
# Build dist/TA-appstore-<ver>.tar.gz and dist/appstore_insights-<ver>.tar.gz
# Needs ucc-gen on PATH (pip install splunk-add-on-ucc-framework).
set -euo pipefail
VER=0.3.1
APP_VER=0.4.1
cd "$(dirname "$0")"
export COPYFILE_DISABLE=1   # macOS: no AppleDouble (._*) files, Splunkbase rejects them
rm -rf build && mkdir -p dist
(cd TA-appstore && ucc-gen build --source package --ta-version "$VER" -o ../build --python-binary-name python3)
rm -f build/TA-appstore/VERSION
find build \( -name '._*' -o -name __pycache__ \) -prune -exec rm -rf {} +
xattr -rc build 2>/dev/null || true
tar --no-xattrs -C build -czf "dist/TA-appstore-$VER.tar.gz" TA-appstore
python3 appstore_insights/tools/build_dashboards.py
tar --no-xattrs --exclude tools --exclude '._*' --exclude .DS_Store --exclude local --exclude local.meta \
  -czf "dist/appstore_insights-$APP_VER.tar.gz" appstore_insights
ls -l dist
