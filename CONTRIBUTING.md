# Contributing

Create and activate a Python 3.12 virtual environment and run the same checks as CI.

```bash
python -m pip install -r requirements-dev.txt -e .
python -m ruff check src tests
python -m ruff format --check src tests
python -m mypy --strict src tests
python -m pytest
docker build -t llm-gateway .
```

Keep pull requests focused. Describe behavior changes and how you verified them. Use mocked upstreams and construct credential-shaped test inputs from fragments at runtime.
