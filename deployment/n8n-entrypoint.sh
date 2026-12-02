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
    workflow_dir=/workflows
    if [ -n "${FASTAPI_INTERNAL_URL:-}" ] || [ -n "${INVOICE_MAIL_FROM:-}" ]; then
        workflow_dir=$(mktemp -d)
        for wf in /workflows/*.json; do
            node -e "const fs=require('fs'),p=process.argv[1],u=process.argv[2];fs.writeFileSync(process.argv[3],fs.readFileSync(p,'utf8').split('http://fastapi:8000').join(u).split('invoice-intake@example.invalid').join(process.env.INVOICE_MAIL_FROM || 'invoice-intake@example.invalid'));" "$wf" "${FASTAPI_INTERNAL_URL:-http://fastapi:8000}" "$workflow_dir/$(basename "$wf")"
        done
    fi
    n8n import:workflow --input="$workflow_dir/invoice_processing.json"
    n8n import:workflow --input="$workflow_dir/invoice_review.json"
    n8n import:workflow --input="$workflow_dir/email_intake.json"
    if [ "$workflow_dir" != "/workflows" ]; then
        rm -rf "$workflow_dir"
    fi
    n8n publish:workflow --id=invoiceUploadDay4
    n8n publish:workflow --id=invoiceReviewDay4
    if [ "${N8N_ENABLE_EMAIL_INTAKE:-false}" = "true" ]; then
        : "${INVOICE_MAIL_FROM:?Set the verified SMTP sender address before enabling email intake}"
        n8n publish:workflow --id=invoiceEmailIntake
    fi
    touch "$marker"
fi
rm -f "$credential_file"
trap - EXIT
export N8N_LISTEN_ADDRESS="${N8N_LISTEN_ADDRESS:-::}"
exec n8n start
