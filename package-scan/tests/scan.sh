#!/usr/bin/env bash
# The scan of the published packages against made-up packages and a made-up
# GitHub. Needs python3, dpkg-deb, rpmbuild and zstd, and a user that is not root.
set -euo pipefail

exec python3 -B "$(dirname "$0")/test_scan.py" "$@"
