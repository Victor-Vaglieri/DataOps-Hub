.PHONY: up up-obs down migrate seed lint typecheck test evals e2e build-web

PYTHON ?= backend/.venv/bin/python
RUFF ?= backend/.venv/bin/ruff
MYPY ?= backend/.venv/bin/mypy
PYTEST ?= backend/.venv/bin/pytest
ALEMBIC ?= backend/.venv/bin/alembic

up:
	docker compose up -d --build

up-obs:
	docker compose --profile observability up -d --build

down:
	docker compose --profile observability down

migrate:
	cd backend && $(ALEMBIC) upgrade head

seed:
	cd backend && $(PYTHON) -m app.services.seed_service

lint:
	cd backend && $(RUFF) check app tests alembic/versions && $(RUFF) format --check app tests alembic/versions
	cd frontend && npm run lint

typecheck:
	cd backend && $(MYPY) app
	cd frontend && npx tsc --noEmit

test:
	cd backend && AI_PROVIDER=mock $(PYTEST) -v

evals:
	cd backend && AI_PROVIDER=mock $(PYTEST) tests/evals -v

e2e:
	cd frontend && npx playwright test

build-web:
	cd frontend && npm run build
