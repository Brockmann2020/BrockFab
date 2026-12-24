#!/bin/bash
set -euo pipefail
exec docker run --rm -it --pull=never --log-driver=none \
    --cap-drop=ALL --security-opt=no-new-privileges \
    --mount type=volume,src=ai-factory-codex-home,dst=/home/node \
    ai-factory-providers:local codex login --device-auth
