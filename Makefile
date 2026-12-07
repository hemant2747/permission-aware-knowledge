# =============================================================================
# Makefile - task shortcuts for bash / WSL / macOS / Linux (tasks.ps1 has the same targets for PowerShell)
#
# Purpose : one short command per common job across the three services (ai/, backend/, frontend/).
# Usage   : make start | stop | status | logs | smoke        run the whole stack (start-all.sh / stop-all.sh)
#           make recreate                                    delete logs/ + data folders while running; check they return
#           make env PROFILE=ollama-json                     switch .env to a profile from env/ (keeps secrets)
#           make setup                                       create ai/.venv, backend/.venv, frontend/node_modules
#           make test                                        all tests: agent, backend, log runner, frontend
#           make ingest | doctor | demo | eval | chunking | corpus   agent-service tools (run inside ai/)
#           make mongo-up | mongo-down | docker-up | docker-down
# Note    : recipe lines must start with a TAB character.
# Used by : you (make <target>) in bash / WSL / macOS / Linux.
# Outcome : runs that target's commands; the exit code is the last command's (non-zero stops make).
# =============================================================================
# system Python used to create the virtual environments and run env/apply.py
PY ?= python3
# default profile for "make env"
PROFILE ?= offline
# each service's own interpreter
AI_PY := ai/.venv/bin/python
# backend venv's Python
BE_PY := backend/.venv/bin/python

# targets that are commands, not files
.PHONY: help start stop status logs smoke recreate env setup test test-ai test-backend test-tools test-frontend ingest doctor demo eval chunking corpus mongo-up mongo-down docker-up docker-down

# list the targets
help:
# print the usage block at the top of this file
	@sed -n '4,12p' Makefile

# start agent, backend and frontend (logs appended to logs/*.log)
start:
# start the three services in the background
	./start-all.sh

# stop all three
stop:
# stop them
	./stop-all.sh

# what is running
status:
# which services run
	./start-all.sh --status

# follow the three logs
logs:
# follow the three logs
	tail -n 20 -F logs/agent.log logs/backend.log logs/frontend.log

# end-to-end check of the running stack (stdlib only)
smoke:
# end-to-end checks against the running stack
	$(PY) e2e/smoke.py

# delete logs/, ai/data/ and backend/data/ while the stack runs, then check they come back (destructive: --yes)
recreate:
# delete the generated folders while running and check they come back
	$(PY) e2e/recreate.py --yes

# .env = .env.example + env/$(PROFILE).env, keeping AGENT_SERVICE_TOKEN, JWT_SECRET and API keys
env:
# copy a profile into .env (make env PROFILE=ollama-json)
	$(PY) env/apply.py $(PROFILE)

# create the virtual environments and install everything (start-all.sh does this on first run too)
setup:
# first run: start from the offline defaults
	[ -f .env ] || cp .env.example .env
# the agent's venv
	[ -x $(AI_PY) ] || $(PY) -m venv ai/.venv
# with every provider's extras
	$(AI_PY) -m pip install -e "ai[all]"
# the backend's venv
	[ -x $(BE_PY) ] || $(PY) -m venv backend/.venv
# with its test tools
	$(BE_PY) -m pip install -e "backend[dev]"
# the frontend's packages (exact versions from package-lock.json)
	cd frontend && npm ci

# every test of every service
test: test-ai test-backend test-tools test-frontend

# agent service: offline tests (fake LLM, hash embeddings, JSON vectors, mongomock)
test-ai:
# agent tests
	cd ai && .venv/bin/python -m pytest -q

# backend: auth, scope from the token, roles, rate limits, forwarding, SSE relay (fake agent in-process)
test-backend:
# backend tests
	cd backend && .venv/bin/python -m pytest -q

# the log runner used by start-all (tools/run_logged.py); any Python with pytest will do
test-tools:
# log runner tests
	$(BE_PY) -m pytest -q tools/tests

# frontend: lint, type check, production build
test-frontend:
# lint, type check and production build of the frontend
	cd frontend && npm run lint && npm run typecheck && npm run build

# rebuild the index (vectors + knowledge graph) with the current embedding settings
ingest:
# rebuild the index from scratch
	cd ai && .venv/bin/python -m scripts.ingest_knowledge --force

# check LLM, embeddings, vector store, graph, the ACL filter and one question end to end
doctor:
# check models, store and permissions
	cd ai && .venv/bin/python -m scripts.doctor

# the K1 story in the terminal: three users, a poisoned page, PII, the audit chain (no HTTP)
demo:
# run the scripted demo
	cd ai && .venv/bin/python -m scripts.demo

# evaluation report (ai/data/eval/k1_report.json); fails when a safety gate fails
eval:
# run the evaluation suites
	cd ai && .venv/bin/python -m k1.evaluate

# compare the six chunking strategies (retrieval only, strict budget)
chunking:
# compare chunking strategies
	cd ai && .venv/bin/python -m scripts.chunking_experiment --k 1

# regenerate the sample corpus and users (ai/seed/corpus, ai/seed/users.json, backend/seed/users.json)
corpus:
# regenerate the sample corpus and users
	cd ai && .venv/bin/python -m scripts.make_corpus

# MongoDB with vector search (for VECTOR_BACKEND=mongo)
mongo-up:
# MongoDB only (for the ollama-mongo profile)
	docker compose up -d mongo

# stop MongoDB
mongo-down:
# docker compose down
	docker compose down

# the whole stack in containers (agent, backend, frontend)
docker-up:
# all services in containers
	docker compose --profile app up -d --build

# stop the containers
docker-down:
# docker compose --profile app down
	docker compose --profile app down
