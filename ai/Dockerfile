# =============================================================================
# ai/Dockerfile - container image of the AI agent service
# Purpose : package the agent service (agent_api, k1, core, scripts + the seed corpus and users) with every
#           provider extra, run as a non-root user. On start it creates data/ from seed/ and builds the index
#           (vectors + knowledge graph) for the configured embedding model (ingest --if-needed), then serves the API.
# Outcome : docker build -t k1-agent ai/
#           docker run -p 8110:8110 --env-file .env -e AGENT_HOST=0.0.0.0 k1-agent
# Used by : docker-compose.yml (service "agent", profile "app"); a starting point for Kubernetes / Container Apps.
# =============================================================================
# small official Python image
FROM python:3.12-slim
WORKDIR /app
# no .pyc files, unbuffered logs (visible immediately in docker logs)
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# copy the package metadata and source first, so dependency installation is cached between builds
COPY pyproject.toml ./
COPY README.md ./
COPY core core
COPY k1 k1
COPY agent_api agent_api
COPY scripts scripts
# install with every provider extra (the active one is chosen at runtime by the environment)
RUN pip install --no-cache-dir ".[ollama,openai,anthropic,mongo,sqlite]"
# seed corpus + users (data/ is created from it at start; mount a volume on /app/data to keep runtime state)
COPY seed seed
# never run as root inside the container
RUN useradd --create-home appuser && chown -R appuser /app
USER appuser
# inside a container the service must listen on all interfaces (the compose network, not the internet)
ENV AGENT_HOST=0.0.0.0 AGENT_PORT=8110
EXPOSE 8110
# create data/ from seed/, build the index if needed, then serve (python -m agent_api reads host/port/log level from the environment)
CMD ["sh", "-c", "python -m scripts.ingest_knowledge --if-needed && exec python -m agent_api"]
