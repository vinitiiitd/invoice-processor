#!/bin/sh
# Use the isolated local validation profile without changing the default context.
set -eu
project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
socket=${INVOICE_DOCKER_SOCKET:-$HOME/.colima/invoice/docker.sock}
if [ ! -S "$socket" ]; then
    echo 'Start the invoice Colima profile first; see n8n/README.md.' >&2
    exit 1
fi
client_config="$project_dir/tmp/docker-client"
mkdir -p "$client_config"
if [ ! -f "$client_config/config.json" ]; then
    printf '%s\n' '{"cliPluginsExtraDirs":["/opt/homebrew/lib/docker/cli-plugins","/usr/local/lib/docker/cli-plugins"]}' > "$client_config/config.json"
fi
export DOCKER_HOST="unix://$socket"
export DOCKER_CONFIG="$client_config"
cd "$project_dir"
exec docker-compose "$@"
