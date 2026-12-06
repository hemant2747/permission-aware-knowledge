# =============================================================================
# backend/Dockerfile - container image of the backend (public API gateway)
# Purpose : package the backend (package "app" + the seed test users) - small image, no AI libraries.
#           data/ is created from seed/ when the app starts (app/bootstrap.py).
# Outcome : docker build -t k1-backend backend/
#           docker run -p 8010:8010 --env-file .env -e BACKEND_HOST=0.0.0.0 -e AGENT_URL=http://agent:8110 k1-backend
# Used by : docker-compose.yml (service "backend", profile "app").
# =============================================================================
FROM python:3.12-slim
WORKDIR /app
# no .pyc files, unbuffered logs
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# dependencies first (cached between builds)
COPY pyproject.toml ./
COPY app app
RUN pip install --no-cache-dir .
# seed test users for AUTH_MODE=dev (ENV=local only); copied to data/ at start
COPY seed seed
# never run as root
RUN useradd --create-home appuser && chown -R appuser /app
USER appuser
# listen on all interfaces inside the container
ENV BACKEND_HOST=0.0.0.0 BACKEND_PORT=8010
EXPOSE 8010
CMD ["python", "-m", "app"]
