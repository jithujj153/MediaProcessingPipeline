.PHONY: up down logs test test-unit test-integration test-chaos lint fmt bench migrate dashboard-dev

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f api worker housekeeper

test:
	pytest -q

test-unit:
	pytest -q -m "not integration and not chaos"

test-integration:
	pytest -q -m integration

test-chaos:
	pytest -q -m chaos -s

lint:
	ruff check src tests

fmt:
	ruff check --fix src tests
	ruff format src tests

migrate:
	alembic -c src/mediaq/db/alembic.ini upgrade head

bench:
	python -m bench.load

dashboard-dev:
	cd dashboard && npm run dev
