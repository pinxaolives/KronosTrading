.PHONY: help setup setup-kronos lint format typecheck test test-kronos check config-check fetch forecast-demo precompute viability dashboard fred-refresh experts-fetch experts-pending backtest paper report

UV ?= uv
RUN = $(UV) run

help:
	@echo "setup         install core + dev dependencies (no torch)"
	@echo "setup-kronos  also install torch (CPU) + Kronos deps"
	@echo "lint/format   ruff"
	@echo "typecheck     mypy (strict)"
	@echo "test          pytest (offline tests only)"
	@echo "check         lint + typecheck + test"
	@echo "config-check  validate config/default.yaml"
	@echo "fetch         refresh daily bars for enabled instruments"
	@echo "forecast-demo Kronos + bootstrap forecast plots for gold_eur (ASOF=YYYY-MM-DD optional)"
	@echo "test-kronos   tests that load the real Kronos model (needs network + torch)"
	@echo "precompute    phase 1b: forecasts on the decision grid (MODEL=kronos|bootstrap SET=all START= END=)"
	@echo "viability     phase 1b: evaluate stored forecasts and write reports/output/viability/REPORT.md"
	@echo "dashboard     local portfolio dashboard (reads private/, opens on http://localhost:8501)"
	@echo "fred-refresh  download FRED series on the server and copy them to var/cache/fred"
	@echo "experts-fetch   download transcripts of new videos from private/experts/experts.local.yaml"
	@echo "experts-pending list downloaded videos whose claims are not extracted yet"
	@echo "backtest | paper | report   (phases 2-3, not implemented yet)"

setup:
	git submodule update --init --recursive
	$(UV) sync --python 3.11 --extra dev

setup-kronos:
	git submodule update --init --recursive
	$(UV) sync --python 3.11 --extra dev --extra kronos

lint:
	$(RUN) ruff check src tests
	$(RUN) ruff format --check src tests

format:
	$(RUN) ruff format src tests
	$(RUN) ruff check --fix src tests

typecheck:
	$(RUN) mypy

test:
	$(RUN) pytest -m "not network and not kronos"

test-kronos:
	$(RUN) pytest -m "network or kronos"

check: lint typecheck test

config-check:
	$(RUN) kt config-check

fetch:
	$(RUN) kt fetch

INSTRUMENT ?= gold_eur
ASOF ?=
forecast-demo:
	$(RUN) kt forecast --instrument $(INSTRUMENT) --model bootstrap $(if $(ASOF),--asof $(ASOF))
	$(RUN) kt forecast --instrument $(INSTRUMENT) --model kronos $(if $(ASOF),--asof $(ASOF))

MODEL ?= kronos
SET ?= all
START ?=
END ?=
precompute:
	$(RUN) kt precompute --model $(MODEL) --set $(SET) $(if $(START),--start $(START)) $(if $(END),--end $(END))

viability:
	$(RUN) kt viability

backtest paper report:
	@echo "'$@' arrives in a later phase." && exit 1

dashboard:
	$(UV) sync --extra dev --extra dashboard
	$(RUN) streamlit run src/kronostrading/dashboard/app.py --server.port 8501 --server.address localhost --browser.gatherUsageStats false --client.toolbarMode minimal

# FRED does not answer from every network: fetch it on the server and copy the files back.
FRED_SERIES = ICSA BAA10Y BAMLC0A0CM CFNAI CFNAIMA3 DGS10 DCOILBRENTEU DEXUSEU IR3TIB01EZM156N IRLTLT01DEM156N ECBDFR TB3MS ESPCPIALLMINMEI USREC
SSH ?= ssh
SCP ?= scp
fred-refresh:
	$(SSH) kronos 'mkdir -p /tmp/fred && cd /tmp/fred && for s in $(FRED_SERIES); do curl -s -m 90 -o $$s.csv "https://fred.stlouisfed.org/graph/fredgraph.csv?id=$$s"; done'
	mkdir -p var/cache/fred
	$(SCP) "kronos:/tmp/fred/*.csv" var/cache/fred/
	$(RUN) python -c "from pathlib import Path; from kronostrading.policy.series import parse_fred_csv, _write_cache; [_write_cache(p, parse_fred_csv(p.read_text())) for p in Path('var/cache/fred').glob('*.csv')]"

experts-fetch:
	$(UV) sync --extra dev --extra dashboard --extra experts
	$(RUN) python -m kronostrading.experts fetch $(if $(DAYS),--days $(DAYS))

experts-pending:
	$(RUN) python -m kronostrading.experts pending
