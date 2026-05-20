.PHONY: install test lint compile clean

install:
	pip install -e .[dev]

test:
	pytest -q

lint:
	ruff check .

compile:
	python -m compileall sec_agent

clean:
	rm -rf .pytest_cache .ruff_cache build dist *.egg-info
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
