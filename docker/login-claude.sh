#!/bin/bash
set -euo pipefail
exec docker run --rm -it --pull=never --log-driver=none \
    --cap-drop=ALL --security-opt=no-new-privileges \
    --env CLAUDE_CODE_FULL_SIGN_IN_LINK=1 \
    --mount type=volume,src=ai-factory-claude-home,dst=/home/node \
    ai-factory-providers:local claude auth login --claudeai
