#!/bin/sh
# Writes runtime config for the SPA from container environment (runs before nginx starts).
cat > /usr/share/nginx/html/config.js <<EOF
window.__DOCUMIND__ = { API_URL: "${API_URL}", API_KEY: "${API_KEY}" }
EOF
