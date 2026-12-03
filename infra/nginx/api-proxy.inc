# The API proxy directives shared by every /api/ location in infra/nginx/nginx.conf (the general one
# and the transcribe upload's). A location declaring its own add_header drops the inherited ones,
# so the security headers are included here; one copy keeps the two from drifting apart.
# Rendered at container start by infra/nginx/entrypoint.sh (envsubst of BACKEND_HOST only).
#
# API responses carry contact data: never stored by a browser, the service worker or a CDN.
# The API sets the same header itself (shared/no_store.py); it is hidden and set once here so
# the response carries exactly one.

include /etc/nginx/conf.d/security-headers.inc;
proxy_hide_header Cache-Control;
add_header Cache-Control "no-store" always;

# The client address for the per-address rate limits: $api_client (top of nginx.conf).
# On bunny.net, Nginx's peer is the CDN edge, not the visitor: keying on it put every
# visitor behind an edge in one budget. X-Forwarded-For is never used: a visitor can
# write it, and the CDN passes it on. The API gets exactly one address, as both headers,
# and uvicorn (which trusts only 127.0.0.1, this Nginx) takes it.
# scripts/test-real-ip.sh checks the chain.
proxy_pass http://${BACKEND_HOST}:8000;
proxy_set_header Host $host;
proxy_set_header X-Real-IP $api_client;
proxy_set_header X-Forwarded-For $api_client;
proxy_set_header X-Forwarded-Proto $scheme;
proxy_read_timeout 60s;
proxy_send_timeout 60s;
proxy_connect_timeout 10s;
