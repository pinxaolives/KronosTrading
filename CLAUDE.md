# CLAUDE.md — instruccions per a Claude Code en aquest repositori

## Context

KronosTrading és un sistema d'avisos de trading (espelmes diàries, ETF/ETC) basat en regles mesurades amb rigor. Va néixer al voltant de Kronos, però la fase 1b el va descartar; el nom del repositori es manté. **No executa ordres.** Llegeix primer [`docs/RESUM.md`](docs/RESUM.md); els detalls són a [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) i [`docs/TOOLS.md`](docs/TOOLS.md).

## Regles de l'usuari

- Parla amb l'usuari en **català**. Codi, comentaris i missatges de commit en **anglès**.
- Python 3.11, type hints, `ruff`, `mypy --strict`, logs estructurats (`structlog`).
- **Mai** executar ordres reals de compra o venda. **Mai** posar claus d'API al codi (van a `.env`).
- Res de look-ahead: tota previsió passa per `kronostrading.timeguard.forecast_at`.
- Si alguna cosa de Kronos no és clara o no funciona, dir-ho en lloc de suposar-la.
- **El repositori és públic.** Res de la cartera personal (fons, imports, política, informes) no va a git: viu a `private/` i als fitxers `*.local.yaml`, exclosos per `.gitignore`. Abans de cada commit, comprovar que no s'hi cola cap dada personal.
- **Al final de cada fase: aturar-se, ensenyar resultats i esperar el vistiplau.**
- Resultats honestos: si no se supera el baseline després de costos, dir-ho clarament.

## Servidor

- Hetzner (Helsinki), **Ubuntu 26.04, 2 vCPU, 3,7 GB RAM + 4 GB swap** (més petit que els 4 vCPU / 8 GB previstos). Usuari `kronos` (sudo); entrada com a root i amb contrasenya desactivades, ufw (només 22) i fail2ban actius. Des de l'ordinador de l'usuari s'hi accedeix amb `ssh kronos`.
- A Windows cal fer servir l'OpenSSH de Windows (`C:\Windows\System32\OpenSSH\ssh.exe`, també `scp.exe`): l'`ssh` de Git Bash no veu la clau de l'agent.
- Repositori al servidor: `~/KronosTrading`. Branca de desenvolupament: `claude/serene-brown-ffl49r`.
- Les execucions amb dades reals i el model Kronos es fan **al servidor** (té accés a Hugging Face i Yahoo).
- Executar ordres remotes així: `ssh kronos 'cd ~/KronosTrading && <ordre>'`.

## Estat actual i següent pas

Fase 1 **validada al servidor el 2026-11-29**: `make check` (39 tests), `make fetch` (Yahoo no bloqueja la IP; 4GLD, SXR8, EUNL des del 2010), `make test-kronos` (3/3) i `make forecast-demo` (amb i sense `ASOF`). Gràfics a `reports/output/`.

- Cost de Kronos-small en CPU: ~2,4 s per camí (lookback 400): ~48 s per previsió de 20 camins.

**Fase 1b tancada el 2026-12-01: NOT_VIABLE.** Kronos perd contra tots els baselines al holdout, per una reversió forta a la mitjana de la finestra. Detalls a la secció 10 de [`docs/PHASE1B.md`](docs/PHASE1B.md). Kronos queda fora del sistema.

- El codi de la fase 1b (`src/kronostrading/backtest/`, `reports/viability_report.py`) es reaprofita: estadística, estratègies, costos i informes.
- Previsions desades al servidor a `var/forecasts/` (holdout complet, `pre` parcial). No cal tornar-les a calcular.
- El servidor ja no té cap procés llarg en marxa i el seu arbre coincideix amb el commit publicat.

**Fase 2 replantejada:** validació quantitativa de la política d'inversió de l'usuari amb dades reals. Mètode públic a [`docs/PHASE2.md`](docs/PHASE2.md); el protocol concret és a `private/PHASE2_IPS.md` (fora de git). **Pendent del vistiplau de l'usuari abans de calcular cap resultat.**

- Validació feta el 2026-12-01: informe privat a `private/reports/ips_validation/` (`RESUM.md`, `REPORT.md`), generat amb `private/run_validation.py` sobre la llibreria pública `src/kronostrading/policy/`. Propostes posades com a suggeriments al document de l'IPS (no acceptades encara).
- **Tauler local** (`make dashboard`, http://localhost:8501): `src/kronostrading/dashboard/` (lògica a `portfolio.py`, amb tests; interfície Streamlit a `app.py`; colors, plantilla dels gràfics i estils a `ui.py`, tema a `.streamlit/config.toml`). Llegeix `private/portfolio/config.local.yaml` (regles de l'IPS, fons, supòsits d'estrès) i `private/portfolio/snapshots/*.json` (una per revisió, format de la skill `revisio-cartera`). Pantalles: Avui, Evolució, Risc, Laboratori, Fons, Senyals, Previsions i diari, Experts. Les previsions i el diari de decisions viuen a `private/portfolio/journal.local.yaml` (s'editen des del tauler); les alternatives de fons i la referència de l'IPS, al `config.local.yaml`. Per afegir una revisió: desar-ne el snapshot a `private/portfolio/snapshots/AAAA-MM-DD.json`. La lògica reprodueix exactament `cartera.py` (comprovat amb el snapshot del 26/11/2026).
- **Opinions d'experts** (pantalla *Experts* del tauler; mètode a [`docs/EXPERTS.md`](docs/EXPERTS.md)): `src/kronostrading/experts/`. Experts a `private/experts/experts.local.yaml`, afirmacions a `private/experts/claims.local.yaml`, transcripcions a `private/experts/transcripts/`. L'usuari tria quins vídeos s'avaluen des del tauler (els nous es baixen; els descartats porten `skipped: true`). L'extracció la fa el botó *Processa* del tauler (`experts/extract.py`: `claude -p` amb la sessió de l'usuari, sense eines, resposta JSON validada; registre a `private/experts/process.log`). Si la demana en sessió: `make experts-pending` (no `experts-fetch`, que baixaria també els que no ha triat), llegir cada transcripció pendent, afegir-ne les afirmacions seguint `docs/EXPERTS.md` i marcar el vídeo com a processat.
- Entorn local: `uv` (`%APPDATA%\Python\Python313\Scripts\uv.exe`), Python 3.12 a `.venv`. `ruff`, `mypy` i `pytest` funcionen en local; ja no cal l'script de sincronització.
- Fonts verificades el 2026-12-01: índexs MSCI en EUR (API pública, mensual, des del 2000-12), fons per ISIN a Yahoo (sovint des del 2018) i FRED. **FRED només respon des del servidor**, no des d'aquest PC.
