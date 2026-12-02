#!/bin/sh
set -eu
if [ -n "${WORKFLOW_API_TOKEN_FILE:-}" ]; then
    export WORKFLOW_API_TOKEN="$(cat "$WORKFLOW_API_TOKEN_FILE")"
fi
if [ -n "${DB_POSTGRESDB_PASSWORD_FILE:-}" ]; then
    export DB_POSTGRESDB_PASSWORD="$(cat "$DB_POSTGRESDB_PASSWORD_FILE")"
    unset DB_POSTGRESDB_PASSWORD_FILE
fi
if [ -n "${N8N_ENCRYPTION_KEY_FILE:-}" ]; then
    export N8N_ENCRYPTION_KEY="$(cat "$N8N_ENCRYPTION_KEY_FILE")"
    unset N8N_ENCRYPTION_KEY_FILE
fi
marker=/home/node/.n8n/invoice-workflows-day4-v1
credential_file=$(mktemp)
trap 'rm -f "$credential_file"' EXIT
if [ ! -f "$marker" ] || [ "${N8N_IMPORT_WORKFLOWS:-once}" = always ]; then
    node /bootstrap/import-config.cjs "$credential_file"
    n8n import:credentials --input="$credential_file"
    n8n import:workflow --input=/workflows/invoice_processing.json
    n8n import:workflow --input=/workflows/invoice_review.json
    n8n import:workflow --input=/workflows/email_intake.json
    n8n publish:workflow --id=invoiceUploadDay4
    n8n publish:workflow --id=invoiceReviewDay4
    if [ "${N8N_ENABLE_EMAIL_INTAKE:-false}" = "true" ]; then
        n8n publish:workflow --id=invoiceEmailIntake
    fi
    touch "$marker"
fi
rm -f "$credential_file"
trap - EXIT
exec n8n start
