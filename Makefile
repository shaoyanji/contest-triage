.PHONY: all test lint demo install install-parse install-all clean

all: test

test:
	python3 -m pytest

lint:
	@command -v ruff >/dev/null 2>&1 && ruff check src tests || echo "ruff not installed, skipping"

demo:
	PYTHONPATH=src python3 -m contest_triage.cli demo

install:
	pip install -e .

install-parse:
	pip install -e ".[parse]"

install-all:
	pip install -e ".[all]"

clean:
	rm -rf .pytest_cache src/*.egg-info build dist pocs
	find . -name __pycache__ -type d -exec rm -rf {} +
