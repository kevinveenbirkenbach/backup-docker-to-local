#!/usr/bin/env bash
set -euo pipefail

base="$(git describe --tags --abbrev=0 --match 'v[0-9]*.[0-9]*.[0-9]*' HEAD^)"
echo "base=${base}" >> "${GITHUB_OUTPUT:?}"
