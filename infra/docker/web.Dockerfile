# Stage 1: build the Angular app
FROM node:24-alpine AS build

WORKDIR /app/apps/web

RUN corepack enable && corepack prepare pnpm@12.16.1 --activate

# Install exactly as CI does: apps/web has its own lockfile and is not part of the root
# workspace here, so --ignore-workspace. The strict build-script check is relaxed instead of the
# root allowBuilds list (esbuild, lmdb and the others only fetch prebuilt binaries).
COPY apps/web/package.json apps/web/pnpm-lock.yaml ./
RUN pnpm install --ignore-workspace --frozen-lockfile --config.strict-dep-builds=false

# packages/ sits next to apps/web/: tsconfig paths reach ../../packages/domain-types and
# ../../packages/i18n (the catalogues are bundled into the app from there).
COPY packages/ /app/packages/
# The voice-capture widget is imported from its TypeScript source (tsconfig path
# @assistant-gateway/voice-capture), which sits two levels up from apps/web/ as well.
COPY apps/assistant-gateway/web/src/ /app/apps/assistant-gateway/web/src/
COPY apps/web/ ./
RUN pnpm exec ng build

# Stage 2: serve with Nginx
FROM nginx:1.27-alpine

ARG BUILD_SHA=dev

COPY --from=build /app/apps/web/dist/web/browser /usr/share/nginx/html
COPY infra/nginx/nginx.conf /etc/nginx/templates/default.conf.template
COPY infra/nginx/security-headers.inc /etc/nginx/templates/security-headers.inc.template
COPY infra/nginx/api-proxy.inc /etc/nginx/templates/api-proxy.inc.template
COPY infra/nginx/entrypoint.sh /usr/local/bin/web-entrypoint.sh

# The committed runtime-config.json is a local-development placeholder; the entrypoint writes
# the real one from the environment at every start.
RUN rm -f /usr/share/nginx/html/runtime-config.json && \
    printf '%s\n' "$BUILD_SHA" > /usr/share/nginx/html/version.txt

# The api container of the same bunny.net app (shared network namespace). An IP, not
# `localhost`, which may resolve to ::1 where uvicorn does not listen. docker-compose.yml sets `api`.
ENV BACKEND_HOST=127.0.0.1

EXPOSE 80

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD wget -qO- http://127.0.0.1/ >/dev/null || exit 1

ENTRYPOINT ["/usr/local/bin/web-entrypoint.sh"]
