#!/usr/bin/env bash
# Run ticked-probe in the test image, keeping config and tokens on the host (XDG dirs, file mode 0600).
#   docker/probe.sh login | lists | tasks "Tasks" | add "Tasks" "Title" --remind "2026-12-02 18:00" | raw "Tasks"
set -euo pipefail
cd "$(dirname "$0")/.."
config="${XDG_CONFIG_HOME:-$HOME/.config}/ticked"
data="${XDG_DATA_HOME:-$HOME/.local/share}/ticked"
mkdir -p "$config" "$data"
chmod 700 "$data"
tty=(); [ -t 0 ] && tty=(-it)
exec docker run --rm "${tty[@]}" \
  --user "$(id -u):$(id -g)" \
  -v "$PWD":/app:ro \
  -v "$config":/xdg/config/ticked:ro \
  -v "$data":/xdg/data/ticked \
  -e XDG_CONFIG_HOME=/xdg/config -e XDG_DATA_HOME=/xdg/data -e HOME=/tmp \
  ${TICKED_CLIENT_ID:+-e TICKED_CLIENT_ID} \
  ticked-test python -m ticked.probe "$@"
