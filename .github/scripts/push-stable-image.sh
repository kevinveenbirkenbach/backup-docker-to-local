#!/usr/bin/env bash
set -euo pipefail

target="${REGISTRY:?}/${IMAGE_REPO:?}:stable"
docker tag "${IMAGE_NAME:?}:local" "${target}"
docker push "${target}"
