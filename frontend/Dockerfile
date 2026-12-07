# =============================================================================
# frontend/Dockerfile - container image of the Next.js frontend
# Purpose : build the app once (next build with output "standalone") and run the small self-contained
#           server it produces, as a non-root user. Fonts are bundled (self-hosted), so the image needs no
#           internet access at runtime.
# Outcome : docker build -t k1-frontend frontend/
#           docker run -p 3010:3010 -e BACKEND_URL=http://backend:8010 k1-frontend
# Used by : docker-compose.yml (service "frontend", profile "app").
# =============================================================================
# ---- build stage: install dependencies and build
FROM node:22-slim AS build
# build stage: everything below happens in /app
WORKDIR /app
# no telemetry; standalone output (a self-contained server)
ENV NEXT_TELEMETRY_DISABLED=1 NEXT_OUTPUT=standalone
# only the dependency lists first (better layer caching)
COPY package.json package-lock.json ./
# exact versions from package-lock.json
RUN npm ci --no-audit --no-fund
# the source
COPY . .
# next build
RUN npm run build

# ---- run stage: only the standalone server, static files and public assets
FROM node:22-slim
# run stage: /app again
WORKDIR /app
# production mode, listen on every interface, port 3010
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3010
# the standalone server
COPY --from=build /app/.next/standalone ./
# the static assets
COPY --from=build /app/.next/static ./.next/static
# run as the unprivileged node user
USER node
# the frontend's port
EXPOSE 3010
# BACKEND_URL (where the /api proxy forwards) comes from the environment at runtime
CMD ["node", "server.js"]
