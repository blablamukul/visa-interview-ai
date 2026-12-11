SHELL := /bin/bash

.PHONY: setup fetch-turn-models configure-frontend-env infra-up infra-down migrate dev-backend dev-frontend test test-tools lint lint-tools verify seed bootstrap-gcp deploy-m0 latency-probe m3-acceptance-local m3-acceptance-deployed m35-closeout-local m35-closeout-deployed

setup:
	cd backend && uv sync --all-groups
	$(MAKE) fetch-turn-models
	cd frontend && npm ci

fetch-turn-models:
	cd backend && uv run python scripts/fetch_turn_taking_models.py

configure-frontend-env:
	python3 scripts/configure_frontend_env.py

infra-up:
	docker compose up -d postgres redis

infra-down:
	docker compose down

migrate:
	cd backend && uv run alembic upgrade head

dev-backend:
	cd backend && \
		LOCAL_RECORDING_DIR="$${LOCAL_RECORDING_DIR:-$$PWD/../output/session-audio}" \
		LOCAL_USER_DOCS_DIR="$${LOCAL_USER_DOCS_DIR:-$$PWD/../output/user-docs}" \
		uv run uvicorn backend.app.local_main:app --reload --port 8000

dev-frontend:
	cd frontend && npm run dev

test:
	cd backend && uv run pytest
	$(MAKE) test-tools
	cd frontend && npm run test

test-tools:
	cd backend && PYTHONPATH=.. uv run python -m unittest discover -s ../tools/tests -v

lint:
	cd backend && uv run ruff check .
	$(MAKE) lint-tools
	cd frontend && npm run lint
	cd frontend && npm run typecheck

lint-tools:
	cd backend && uv run ruff check ../tools ../scripts/configure_frontend_env.py ../scripts/regenerate_voice_test_audio.py
	cd backend && uv run ruff format --check ../tools ../scripts/configure_frontend_env.py ../scripts/regenerate_voice_test_audio.py

verify: lint test
	cd backend && uv run ruff format --check .
	cd frontend && npm run build
	bash infra/validate.sh

seed:
	cd backend && SEED_REQUIRE_EXTRACTION="$${SEED_REQUIRE_EXTRACTION:-true}" \
		uv run python -m backend.scripts.seed --environment "$${SEED_ENV:-local}"

bootstrap-gcp:
	bash infra/gcp/bootstrap.sh --apply
	bash infra/github/bootstrap.sh --apply

deploy-m0:
	@tag="$$(git rev-parse HEAD)"; \
	gcloud auth configure-docker asia-south1-docker.pkg.dev --quiet; \
	bash infra/gcp/build-images.sh --apply --push --tag "$$tag"; \
	bash infra/gcp/deploy.sh --apply --tag "$$tag"; \
	bash infra/gcp/verify.sh

latency-probe:
	bash infra/gcp/latency-probe.sh --apply

m3-acceptance-local:
	@set -u; \
	set -a; source .env; set +a; \
	mkdir -p output/m3; \
	state="$$PWD/output/m3/local-$$(date -u +%Y%m%dT%H%M%SZ)-$$$$.json"; \
	export VISAVOICE_M3_STATE_FILE="$$state"; \
	export VISAVOICE_M3_ENVIRONMENT=local; \
	export VISAVOICE_M3_BASE_URL="$${VISAVOICE_M3_BASE_URL:-http://localhost:3000}"; \
	export VISAVOICE_M3_WS_URL="$${VISAVOICE_M3_WS_URL:-ws://127.0.0.1:8000/ws/browser}"; \
	export LOCAL_RECORDING_DIR="$${LOCAL_RECORDING_DIR:-$$PWD/output/session-audio}"; \
	export LOCAL_USER_DOCS_DIR="$${LOCAL_USER_DOCS_DIR:-$$PWD/output/user-docs}"; \
	(cd backend && uv run python -m backend.scripts.m3_fixture prepare) || exit $$?; \
	run_status=0; \
	(cd frontend && npx playwright test e2e/m3-signup-to-report.spec.ts) || run_status=$$?; \
	cleanup_status=0; \
	(cd backend && uv run python -m backend.scripts.m3_fixture cleanup) || cleanup_status=$$?; \
	seed_status=0; \
	if [ "$$cleanup_status" -eq 0 ]; then \
		export GOOGLE_API_KEY="$$(gcloud secrets versions access latest --project=visavoice-gcp-project --secret=google-api-key)"; \
		export APP_ENV=local GCP_PROJECT_ID=visavoice-gcp-project GOOGLE_CLOUD_PROJECT=visavoice-gcp-project; \
		export GOOGLE_CLOUD_QUOTA_PROJECT=visavoice-gcp-project FIREBASE_PROJECT_ID=visavoice-gcp-project; \
		export SEED_REQUIRE_EXTRACTION=true USER_DOCS_LOCAL_DIR="$${USER_DOCS_LOCAL_DIR:-$$PWD/output/user-docs}"; \
		(cd backend && uv run python -m backend.scripts.seed --environment local) > "$$state.restore-seed.json" || seed_status=$$?; \
		unset GOOGLE_API_KEY; \
	fi; \
	if [ "$$run_status" -ne 0 ]; then exit "$$run_status"; fi; \
	if [ "$$cleanup_status" -ne 0 ]; then exit "$$cleanup_status"; fi; \
	exit "$$seed_status"

m3-acceptance-deployed:
	@set -u; \
	: "$${VISAVOICE_M3_BASE_URL:?VISAVOICE_M3_BASE_URL is required}"; \
	: "$${VISAVOICE_M3_WS_URL:?VISAVOICE_M3_WS_URL is required}"; \
	: "$${DATABASE_URL:?DATABASE_URL for the isolated production DB connection is required}"; \
	mkdir -p output/m3; \
	state="$$PWD/output/m3/deployed-$$(date -u +%Y%m%dT%H%M%SZ)-$$$$.json"; \
	export VISAVOICE_M3_STATE_FILE="$$state"; \
	export VISAVOICE_M3_ENVIRONMENT=deployed; \
	(cd backend && uv run python -m backend.scripts.m3_fixture prepare) || exit $$?; \
	run_status=0; \
	(cd frontend && npx playwright test e2e/m3-signup-to-report.spec.ts) || run_status=$$?; \
	cleanup_status=0; \
	(cd backend && uv run python -m backend.scripts.m3_fixture cleanup) || cleanup_status=$$?; \
	seed_status=0; \
	if [ "$$cleanup_status" -eq 0 ]; then \
		gcloud run jobs execute visavoice-seed \
			--project=visavoice-gcp-project \
			--region=asia-south1 \
			--args=seed \
			--wait >/dev/null || seed_status=$$?; \
	fi; \
	if [ "$$run_status" -ne 0 ]; then exit "$$run_status"; fi; \
	if [ "$$cleanup_status" -ne 0 ]; then exit "$$cleanup_status"; fi; \
	exit "$$seed_status"

m35-closeout-local:
	@set -u; \
	set -a; source .env; set +a; \
	mkdir -p output/m35-closeout; \
	state="$$PWD/output/m35-closeout/local-$$(date -u +%Y%m%dT%H%M%SZ)-$$$$.json"; \
	export VISAVOICE_M35_STATE_FILE="$$state"; \
	export VISAVOICE_M35_ENVIRONMENT=local; \
	export VISAVOICE_M35_BASE_URL="$${VISAVOICE_M35_BASE_URL:-http://localhost:3000}"; \
	export VISAVOICE_M35_WS_URL="$${VISAVOICE_M35_WS_URL:-ws://127.0.0.1:8000/ws/browser}"; \
	export DATABASE_URL="$${VISAVOICE_M35_DATABASE_URL:-postgresql+asyncpg://visavoice:visavoice@127.0.0.1:5432/visavoice}"; \
	export LOCAL_RECORDING_DIR="$${LOCAL_RECORDING_DIR:-$$PWD/output/session-audio}"; \
	export LOCAL_USER_DOCS_DIR="$${LOCAL_USER_DOCS_DIR:-$$PWD/output/user-docs}"; \
	(cd backend && uv run python -m backend.scripts.m35_closeout_fixture prepare) || exit $$?; \
	nonce="$$(openssl rand -hex 16)" || exit $$?; \
	export VISAVOICE_M35_EMAIL_UID="m35-closeout-$$nonce"; \
	export VISAVOICE_M35_EMAIL="m35-closeout-$$nonce@example.test"; \
	export VISAVOICE_M35_EMAIL_PASSWORD="M35!$$(openssl rand -hex 24)"; \
	export VISAVOICE_M35_EMAIL_AUTH_REQUIRED=1; \
	run_status=0; \
	(cd backend && uv run python -m backend.scripts.m35_closeout_fixture provision-email) || run_status=$$?; \
	if [ "$$run_status" -eq 0 ]; then \
		(cd frontend && npx playwright test e2e/m35-fresh-two-session.spec.ts) || run_status=$$?; \
	fi; \
	unset VISAVOICE_M35_EMAIL_UID VISAVOICE_M35_EMAIL VISAVOICE_M35_EMAIL_PASSWORD VISAVOICE_M35_EMAIL_AUTH_REQUIRED; \
	cleanup_status=0; \
	(cd backend && uv run python -m backend.scripts.m35_closeout_fixture cleanup) || cleanup_status=$$?; \
	if [ "$$run_status" -ne 0 ]; then exit "$$run_status"; fi; \
	if [ "$$cleanup_status" -ne 0 ]; then exit "$$cleanup_status"; fi; \
	exit 0

m35-closeout-deployed:
	@set -u; \
	: "$${VISAVOICE_M35_BASE_URL:?VISAVOICE_M35_BASE_URL is required}"; \
	: "$${VISAVOICE_M35_WS_URL:?VISAVOICE_M35_WS_URL is required}"; \
	: "$${DATABASE_URL:?DATABASE_URL for the isolated production DB connection is required}"; \
	mkdir -p output/m35-closeout; \
	state="$$PWD/output/m35-closeout/deployed-$$(date -u +%Y%m%dT%H%M%SZ)-$$$$.json"; \
	export VISAVOICE_M35_STATE_FILE="$$state"; \
	export VISAVOICE_M35_ENVIRONMENT=deployed; \
	(cd backend && uv run python -m backend.scripts.m35_closeout_fixture prepare) || exit $$?; \
	nonce="$$(openssl rand -hex 16)" || exit $$?; \
	export VISAVOICE_M35_EMAIL_UID="m35-closeout-$$nonce"; \
	export VISAVOICE_M35_EMAIL="m35-closeout-$$nonce@example.test"; \
	export VISAVOICE_M35_EMAIL_PASSWORD="M35!$$(openssl rand -hex 24)"; \
	export VISAVOICE_M35_EMAIL_AUTH_REQUIRED=1; \
	run_status=0; \
	(cd backend && uv run python -m backend.scripts.m35_closeout_fixture provision-email) || run_status=$$?; \
	if [ "$$run_status" -eq 0 ]; then \
		(cd frontend && npx playwright test e2e/m35-fresh-two-session.spec.ts) || run_status=$$?; \
	fi; \
	unset VISAVOICE_M35_EMAIL_UID VISAVOICE_M35_EMAIL VISAVOICE_M35_EMAIL_PASSWORD VISAVOICE_M35_EMAIL_AUTH_REQUIRED; \
	cleanup_status=0; \
	(cd backend && uv run python -m backend.scripts.m35_closeout_fixture cleanup) || cleanup_status=$$?; \
	if [ "$$run_status" -ne 0 ]; then exit "$$run_status"; fi; \
	if [ "$$cleanup_status" -ne 0 ]; then exit "$$cleanup_status"; fi; \
	exit 0
