.PHONY: install lint format typecheck complexity changelog-check clean-transient \
	warehouses-up warehouses-down

# The locked dev environment CI installs; --locked fails on a stale uv.lock.
install:
	uv sync --group dev --locked

# The same checks as CI's lint job, except mypy (see typecheck).
lint:
	uv run ruff check .
	uv run ruff format --check .

# Applies every available fix, then formats; `make lint` reports what is left.
format:
	uv run ruff check --fix --exit-zero .
	uv run ruff format .

typecheck:
	uv run mypy semantic_rails

# Report-only; never fails. Ruff's McCabe complexity, branch and statement
# counts at their default thresholds, then every function over 150 lines.
complexity:
	uv run ruff check semantic_rails --select C901,PLR0912,PLR0915 --statistics --exit-zero
	uv run python scripts/dev/function_lengths.py semantic_rails

changelog-check:
	uv run python scripts/changelog_fragments.py check

clean-transient:
	rm -rf build dist .pytest_cache .mypy_cache .ruff_cache
	find . -type d -name "__pycache__" -prune -exec rm -rf {} +
	find . -type d -name "*.egg-info" -prune -exec rm -rf {} +

# Local Postgres and ClickHouse warehouses in Docker. Cloud warehouses need creds — see .env.example.
warehouses-up:
	docker compose -f docker-compose.warehouses.yml up -d --wait

warehouses-down:
	docker compose -f docker-compose.warehouses.yml down -v
