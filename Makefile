.PHONY: web test test-fast test-postgres lint

# Build the web UI to static files served by the daemon (no Node at run time).
web:
	cd web && npm ci --no-audit --no-fund && NEXT_TELEMETRY_DISABLED=1 npx next build
	rm -rf src/factory/static && cp -r web/out src/factory/static

test:
	uv run pytest

test-fast:
	uv run pytest tests/unit tests/contract tests/test_architecture.py

lint:
	uv run ruff check src tests
	uv run lint-imports
	cd web && npx tsc --noEmit
