.DEFAULT_GOAL := help
PYTHON_BASE ?= python3.13
VENV ?= $(CURDIR)/.venv
export PYTHON := $(VENV)/bin/python

.PHONY: help venv test eval

help:
	@echo "Targets: test eval"

venv: $(VENV)/.installed

$(VENV)/.installed: app/requirements.txt tests/requirements.txt
	$(PYTHON_BASE) -m venv $(VENV)
	$(PYTHON) -m pip install --quiet --disable-pip-version-check --require-hashes -r app/requirements.txt -r tests/requirements.txt
	touch $@

test: venv
	$(PYTHON) -m pytest -q tests

eval: venv
	bash scripts/eval.sh local
