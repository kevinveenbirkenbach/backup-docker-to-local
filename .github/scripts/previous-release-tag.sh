#!/usr/bin/env bash
set -euo pipefail

base="$(
  git tag --merged HEAD --list 'v*' --sort=-version:refname |
    awk -v current="${GITHUB_REF_NAME:?}" '
      !found && $0 ~ /^v[0-9]+\.[0-9]+\.[0-9]+$/ && $0 != current { print; found = 1 }
    '
)"

if [[ -z "${base}" ]]; then
  echo "no release tag before ${GITHUB_REF_NAME} in the history of HEAD" >&2
  exit 1
fi

echo "base=${base}" >> "${GITHUB_OUTPUT:?}"
