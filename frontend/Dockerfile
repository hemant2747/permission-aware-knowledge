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
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1 NEXT_OUTPUT=standalone
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

# ---- run stage: only the standalone server, static files and public assets
FROM node:22-slim
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3010
COPY --from=build /app/.next/standalone ./
COPY --from=build /app/.next/static ./.next/static
USER node
EXPOSE 3010
# BACKEND_URL (where the /api proxy forwards) comes from the environment at runtime
CMD ["node", "server.js"]
