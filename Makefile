# MarginPulse Margin Guard: local (no Docker) and Docker targets.
# Recipes are prefixed with @ and never echo environment values; secrets stay in .env / process memory.
SHELL := /bin/bash
PY := $(CURDIR)/.venv/bin/python
RUN := .superpowers/run
STRIPE ?= $(shell command -v stripe 2>/dev/null || echo /opt/homebrew/bin/stripe)
LOAD_ENV := set -a; [ -f .env ] && . ./.env; set +a

STOP_CMD := for n in stripe-listen api worker; do if [ -f $(RUN)/$$n.pid ]; then kill $$(cat $(RUN)/$$n.pid) 2>/dev/null || true; rm -f $(RUN)/$$n.pid; fi; done

.PHONY: dev stop demo-reset stripe-bootstrap webhooks test rehearse up docker-demo-reset

## Local: stripe listen + API (demo console on) + worker, in the background. Logs and PIDs in $(RUN)/.
dev:
	@mkdir -p $(RUN)
	@$(LOAD_ENV); \
	if [ -z "$$STRIPE_SECRET_KEY" ]; then echo "STRIPE_SECRET_KEY missing in .env"; exit 1; fi; \
	$(STOP_CMD); \
	secret=$$($(STRIPE) listen --api-key "$$STRIPE_SECRET_KEY" --print-secret) || { echo "could not get webhook secret from Stripe CLI"; exit 1; }; \
	nohup $(STRIPE) listen --api-key "$$STRIPE_SECRET_KEY" --forward-to localhost:8000/api/v1/billing/webhook >$(RUN)/stripe-listen.log 2>&1 & echo $$! >$(RUN)/stripe-listen.pid; \
	cd backend; \
	APP_ENV=development DEMO_CONSOLE=true STRIPE_WEBHOOK_SECRET="$$secret" nohup $(PY) -m uvicorn app.main:app --port 8000 >../$(RUN)/api.log 2>&1 & echo $$! >../$(RUN)/api.pid; \
	APP_ENV=development DEMO_CONSOLE=true STRIPE_WEBHOOK_SECRET="$$secret" nohup $(PY) -m app.worker >../$(RUN)/worker.log 2>&1 & echo $$! >../$(RUN)/worker.pid; \
	unset secret; \
	echo "started: API http://localhost:8000, worker, stripe listen. Logs in $(RUN)/. Stop with: make stop"

stop:
	@$(STOP_CMD); echo "stopped local services"

## Local: fresh SQLite DB, migrate, create the Stripe catalog and seed the demo world (enforce mode).
demo-reset:
	@rm -f backend/marginpulse.db
	@$(LOAD_ENV); cd backend && $(PY) -m alembic upgrade head && $(PY) -m scripts.stripe_bootstrap --seed-demo --mode enforce

stripe-bootstrap:
	@$(LOAD_ENV); cd backend && $(PY) -m scripts.stripe_bootstrap

## Foreground webhook forwarding (Docker path: set STRIPE_WEBHOOK_SECRET in .env from the printed secret).
webhooks:
	@$(LOAD_ENV); $(STRIPE) listen --api-key "$$STRIPE_SECRET_KEY" --forward-to localhost:8000/api/v1/billing/webhook

test:
	@cd backend && $(PY) -m pytest -q
	@if [ -d frontend/node_modules ]; then cd frontend && npm test --silent; else echo "skip frontend tests (frontend/node_modules missing)"; fi
	@node --test sdk/node/marginpulse.test.mjs
	@$(PY) -m pytest sdk/python -q

rehearse:
	@$(LOAD_ENV); cd backend && $(PY) -m scripts.rehearse

## Docker alternatives
up:
	@docker compose up --build

docker-demo-reset:
	@docker compose down -v
	@docker compose up -d --build
	@$(LOAD_ENV); docker compose exec backend python -m scripts.stripe_bootstrap --seed-demo --mode enforce
