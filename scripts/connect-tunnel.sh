#!/bin/bash
# Run from an interactive terminal. The runtime key is read silently into the
# child environment; it is not saved in this project or command arguments.
set -euo pipefail
PROJECT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$PROJECT_DIR"
CLIENT="${TUNNEL_CLIENT:-}"
if [[ -z "$CLIENT" ]]; then
  if command -v tunnel-client >/dev/null 2>&1; then
    CLIENT=$(command -v tunnel-client)
  elif [[ -x "$PROJECT_DIR/.tools/tunnel-client" ]]; then
    CLIENT="$PROJECT_DIR/.tools/tunnel-client"
  else
    printf '%s\n' 'Install the official tunnel-client first (see README.md).' >&2
    exit 1
  fi
fi
TUNNEL_ID="${1:-}"
if [[ ! "$TUNNEL_ID" =~ ^tunnel_[a-z0-9]{32}$ ]]; then
  printf '%s\n' 'Usage: bash scripts/connect-tunnel.sh YOUR_VERIFIED_TUNNEL_ID' >&2
  exit 1
fi
if [[ -z "${CONTROL_PLANE_API_KEY:-}" ]]; then
  if [[ ! -t 0 ]]; then
    printf '%s\n' 'Use an interactive terminal or supply CONTROL_PLANE_API_KEY via a secret manager.' >&2
    exit 1
  fi
  read -r -s -p 'Tunnel runtime API key (hidden, not saved): ' CONTROL_PLANE_API_KEY
  printf '\n' >&2
  export CONTROL_PLANE_API_KEY
fi
if [[ -z "$CONTROL_PLANE_API_KEY" ]]; then
  printf '%s\n' 'A tunnel runtime API key is required.' >&2
  exit 1
fi
mkdir -p "$PROJECT_DIR/.tunnel"
PROFILE_DIR=$(mktemp -d "$PROJECT_DIR/.tunnel/profile.XXXXXX")
"$CLIENT" init --sample sample_mcp_remote_no_auth --profile-dir "$PROFILE_DIR" --profile video-workbench \
  --tunnel-id "$TUNNEL_ID" --mcp-server-url http://127.0.0.1:8000/mcp
"$CLIENT" doctor --profile-dir "$PROFILE_DIR" --profile video-workbench --explain
exec "$CLIENT" run --profile-dir "$PROFILE_DIR" --profile video-workbench
