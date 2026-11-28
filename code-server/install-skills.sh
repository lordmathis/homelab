#!/bin/sh

export PATH="$HOME/.local/bin:$PATH"
curl -fsSL "https://git.nmsny.dev/Mathis/skills/raw/branch/main/install.py" | uv run - opencode
