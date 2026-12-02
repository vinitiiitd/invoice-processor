FROM docker.n8n.io/n8nio/n8n:2.49.7
USER root
COPY --chown=node:node deployment/n8n-entrypoint.sh deployment/import-config.cjs /bootstrap/
COPY --chown=node:node n8n/workflows/ /workflows/
USER node
ENTRYPOINT ["/bin/sh", "/bootstrap/n8n-entrypoint.sh"]
