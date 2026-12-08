.PHONY: demo test preflight drill rules eval-live install-live clean

VENV := .venv
PY := $(VENV)/bin/python
STAMP := $(shell date +%Y%m%d-%H%M)

demo: $(VENV)/.ready    ## everything, offline, one command
	$(PY) -m fieldlab demo

test: $(VENV)/.ready    ## unit and scenario tests
	$(PY) -m unittest discover -s tests -v

preflight: $(VENV)/.ready
	$(PY) -m fieldlab preflight deploy/larkfield

drill: $(VENV)/.ready
	$(PY) -m fieldlab drill

rules: $(VENV)/.ready   ## print the preflight rule table
	$(PY) -m fieldlab rules

eval-live: $(VENV)/.ready   ## real Hermes + real model; needs .live.env (kept outside the bundle)
	$(PY) -m fieldlab eval --live --env-file .live.env --json out/live-$(STAMP).json

install-live: $(VENV)/.ready   ## copy the bundle into ~/.hermes-larkfield and add the cron job
	PYTHON=$(PY) deploy/larkfield/install.sh

$(VENV)/.ready: pyproject.toml
	python3 -m venv $(VENV)
	$(PY) -m pip install -q -e .
	touch $@

clean:
	rm -rf $(VENV) out .lab-state
