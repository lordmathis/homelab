# Homelab services - parent justfile

default:
    @just --list --unsorted

# Audio service (STT + TTS)
audio *ARGS:
    just -f audio/justfile {{ ARGS }}

# Llamactl service
llamactl *ARGS:
    just -f llamactl/justfile {{ ARGS }}

# Nginx proxy config generator
nginx *ARGS:
    just -f nginx/justfile {{ ARGS }}

# Logview log viewer (ttyd + tmux + lnav)
logview *ARGS:
    just -f logview/justfile {{ ARGS }}

# Homebrew commands and services
brew *ARGS:
    just -f homebrew/justfile {{ ARGS }}

# Glances system monitor
glances *ARGS:
    just -f glances/justfile {{ ARGS }}

# Mikoshi service
mikoshi *ARGS:
    just -f mikoshi/justfile {{ ARGS }}

# Qdrant vector database
qdrant *ARGS:
    just -f qdrant/justfile {{ ARGS }}

# Code-server (VS Code in the browser)
code-server *ARGS:
    just -f code-server/justfile {{ ARGS }}

# SearXNG meta search engine
searxng *ARGS:
    just -f searxng/justfile {{ ARGS }}

# Phoenix
phoenix *ARGS:
    just -f phoenix/justfile {{ ARGS }}

# Warden gitops daemon
warden *ARGS:
    just -f warden/justfile {{ ARGS }}

# dmarc-watch DMARC report triage (playground)
dmarc-watch *ARGS:
    just -f playground/dmarc/justfile {{ ARGS }}