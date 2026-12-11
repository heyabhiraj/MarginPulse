# MarginPulse Margin Guard: local (no Docker) and Docker targets.
# Recipes are prefixed with @ and never echo environment values; secrets stay in .env / process memory.
# The Stripe CLI reads its key from STRIPE_API_KEY (never --api-key, which would show in `ps`), and every
# background log is piped through REDACT so a webhook secret or API key never reaches disk. The filter is exec'd with
# its own output on the log, so no background process keeps the caller's stdout open (`make dev | tail` returns).
SHELL := /bin/bash
PY := $(CURDIR)/.venv/bin/python
RUN := .superpowers/run
STRIPE ?= $(shell command -v stripe 2>/dev/null || echo /opt/homebrew/bin/stripe)
LOAD_ENV := set -a; [ -f .env ] && . ./.env; set +a
WEBHOOK_URL := localhost:8000/api/v1/billing/webhook
# Stripe CLI >= 1.5x requires an explicit event list for `listen --forward-to`; these are the events the API handles.
WEBHOOK_EVENTS := invoice.created,invoice.paid,invoice.payment_succeeded,invoice.payment_failed,checkout.session.completed,customer.subscription.created,customer.subscription.updated,customer.subscription.deleted,billing.alert.triggered
REDACT := sed -u -E 's/whsec_[A-Za-z0-9]+/[redacted-webhook-secret]/g; s/(sk|rk)_(test|live)_[A-Za-z0-9]+/[redacted-stripe-key]/g'

# name:command-regex pairs. A PID from a pid file is killed only while its command still matches (PIDs get reused);
# stop then waits up to 5 s for it to exit so port 8000 is free for the next `make dev`.
SERVICES := stripe-listen:stripe.listen api:uvicorn.app.main worker:python.-m.app.worker
STOP_CMD := for s in $(SERVICES); do n=$${s%%:*}; pat=$${s\#*:}; f=$(CURDIR)/$(RUN)/$$n.pid; \
	if [ -f $$f ]; then pid=$$(cat $$f); \
	if ps -p $$pid -o command= 2>/dev/null | grep -Eq -e "$$pat"; then kill $$pid 2>/dev/null || true; \
	for i in 1 2 3 4 5 6 7 8 9 10; do kill -0 $$pid 2>/dev/null || break; sleep 0.5; done; fi; \
	rm -f $$f; fi; done

# Fails (exit 1) while anything still listens on :8000 after STOP_CMD, e.g. an API started outside `make dev`.
PORT_BUSY_CHECK := busy=$$(lsof -ti tcp:8000 -sTCP:LISTEN 2>/dev/null | tr '\n' ' '); \
	if [ -n "$$busy" ]; then echo "port 8000 is already in use (pid $${busy% }); stop that process first (make stop, \
	or kill it), then run make dev again"; exit 1; fi

.PHONY: dev stop demo-reset stripe-bootstrap webhooks test rehearse rehearse-selfserve up docker-demo-reset

## Local: stripe listen + API (demo console on) + worker, in the background. Logs (redacted) and PIDs in $(RUN)/.
## Refuses to start while anything else listens on :8000 (a stale API would pass the health check).
## Waits up to 30 s for API health and the listener; on failure it stops everything and exits 1.
dev:
	@mkdir -p $(RUN)
	@$(LOAD_ENV); \
	if [ -z "$$STRIPE_SECRET_KEY" ]; then echo "STRIPE_SECRET_KEY missing in .env"; exit 1; fi; \
	if [ -z "$$MARGINPULSE_SECRET_KEY" ]; then echo "MARGINPULSE_SECRET_KEY missing in .env (see .env.example)"; exit 1; fi; \
	$(STOP_CMD); \
	$(PORT_BUSY_CHECK); \
	secret=$$(STRIPE_API_KEY="$$STRIPE_SECRET_KEY" $(STRIPE) listen --print-secret 2>/dev/null); \
	case "$$secret" in whsec_*) ;; *) echo "could not get webhook secret from Stripe CLI"; exit 1;; esac; \
	STRIPE_API_KEY="$$STRIPE_SECRET_KEY" nohup $(STRIPE) listen --events $(WEBHOOK_EVENTS) --forward-to $(WEBHOOK_URL) \
		</dev/null > >(exec $(REDACT) >$(RUN)/stripe-listen.log 2>&1) 2>&1 & echo $$! >$(RUN)/stripe-listen.pid; \
	cd backend; \
	APP_ENV=development DEMO_CONSOLE=true STRIPE_WEBHOOK_SECRET="$$secret" nohup $(PY) -m uvicorn app.main:app --port 8000 \
		</dev/null > >(exec $(REDACT) >../$(RUN)/api.log 2>&1) 2>&1 & echo $$! >../$(RUN)/api.pid; \
	APP_ENV=development DEMO_CONSOLE=true STRIPE_WEBHOOK_SECRET="$$secret" nohup $(PY) -m app.worker \
		</dev/null > >(exec $(REDACT) >../$(RUN)/worker.log 2>&1) 2>&1 & echo $$! >../$(RUN)/worker.pid; \
	unset secret; cd $(CURDIR); \
	ready=""; for i in $$(seq 1 30); do \
		if curl -sf http://localhost:8000/health >/dev/null && grep -q "Ready!" $(RUN)/stripe-listen.log 2>/dev/null; then ready=1; break; fi; \
		sleep 1; done; \
	if [ -z "$$ready" ]; then echo "dev stack not ready after 30 s (API health or stripe listen); see $(RUN)/*.log"; $(STOP_CMD); exit 1; fi; \
	echo "MarginPulse dev stack ready: API http://localhost:8000, worker, stripe listen. Logs in $(RUN)/. Stop with: make stop"

stop:
	@$(STOP_CMD); echo "stopped local services"

## Local: stops the local stack (deleting the DB under a running API gives "readonly database" errors), then a fresh
## SQLite DB, migrate, create the Stripe catalog and seed the demo world (enforce mode). Start again with `make dev`.
demo-reset:
	@$(STOP_CMD); echo "stopped local services (start them again with: make dev)"; rm -f backend/marginpulse.db
	@$(LOAD_ENV); cd backend && $(PY) -m alembic upgrade head && $(PY) -m scripts.stripe_bootstrap --seed-demo --mode enforce

stripe-bootstrap:
	@$(LOAD_ENV); cd backend && $(PY) -m scripts.stripe_bootstrap

## Foreground webhook forwarding (Docker path: set STRIPE_WEBHOOK_SECRET in .env from the printed secret).
webhooks:
	@$(LOAD_ENV); STRIPE_API_KEY="$$STRIPE_SECRET_KEY" $(STRIPE) listen --events $(WEBHOOK_EVENTS) --forward-to $(WEBHOOK_URL)

## Frontend tests need Node >= 24.15 (jsdom); Homebrew's node is preferred when present.
test:
	@cd backend && $(PY) -m pytest -q
	@node=""; for c in /opt/homebrew/bin/node "$$(command -v node)"; do \
		if [ -x "$$c" ] && "$$c" -e 'const [a,b]=process.versions.node.split(".").map(Number);process.exit(a>24||(a===24&&b>=15)?0:1)'; then node=$$c; break; fi; done; \
	if [ ! -d frontend/node_modules ]; then echo "skip frontend tests (frontend/node_modules missing)"; \
	elif [ -z "$$node" ]; then echo "skip frontend tests: they need Node >= 24.15 (e.g. brew install node)"; \
	else cd frontend && PATH="$$(dirname "$$node"):$$PATH" npm test --silent; fi
	@node --test sdk/node/marginpulse.test.mjs
	@$(PY) -m pytest sdk/python -q

rehearse:
	@$(LOAD_ENV); cd backend && $(PY) -m scripts.rehearse

## Self-serve journey against the Stripe sandbox: the key is SELF_SERVE_STRIPE_KEY, else STRIPE_SECRET_KEY (one shared sandbox).
rehearse-selfserve:
	@$(LOAD_ENV); if [ -z "$$SELF_SERVE_STRIPE_KEY" ] && [ -z "$$STRIPE_SECRET_KEY" ]; then echo "SELF_SERVE_STRIPE_KEY (or STRIPE_SECRET_KEY) missing in .env"; exit 1; fi; cd backend && $(PY) -m scripts.rehearse_selfserve

## Docker alternatives
up:
	@docker compose up --build

docker-demo-reset:
	@docker compose down -v
	@docker compose up -d --build
	@$(LOAD_ENV); docker compose exec backend python -m scripts.stripe_bootstrap --seed-demo --mode enforce
