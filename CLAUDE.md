# CLAUDE.md — instruccions per a Claude Code en aquest repositori

## Context

KronosTrading és un sistema d'avisos de swing trading (espelmes diàries, ETF/ETC i accions lentes) que fa servir Kronos per a previsions. **No executa ordres.** Llegeix primer [`docs/RESUM.md`](docs/RESUM.md); els detalls són a [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) i [`docs/TOOLS.md`](docs/TOOLS.md).

## Regles de l'usuari

- Parla amb l'usuari en **català**. Codi, comentaris i missatges de commit en **anglès**.
- Python 3.11, type hints, `ruff`, `mypy --strict`, logs estructurats (`structlog`).
- **Mai** executar ordres reals de compra o venda. **Mai** posar claus d'API al codi (van a `.env`).
- Res de look-ahead: tota previsió passa per `kronostrading.timeguard.forecast_at`.
- Si alguna cosa de Kronos no és clara o no funciona, dir-ho en lloc de suposar-la.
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

**Fase 1b en curs** (vistiplau de l'usuari el 2026-11-30). Protocol preregistrat a [`docs/PHASE1B.md`](docs/PHASE1B.md): **no canviar-lo** sense anotar-ho a la seva secció 9.

- Codi: `src/kronostrading/backtest/` (magatzem de previsions, precàlcul, estadística, avaluació) i `reports/viability_report.py`. Ordres: `make precompute`, `make viability`.
- Precàlcul al servidor dins `tmux` (sessió `phase1b`), script `~/KronosTrading/var/run_1b.sh`, log `var/logs/phase1b.log`. Es pot reprendre: si s'atura, tornar a executar l'script.
- Ordre: bootstrap (fet) → Kronos al holdout (~18 h) → informe intermedi a `reports/output/viability_holdout/` → Kronos al període `pre` (~5 dies) → informe final a `reports/output/viability/`.
- **No sincronitzar codi al servidor mentre corre el precàlcul** (el `git reset` canviaria el codi sota el procés).
- Troballa: la previsió de Kronos depèn molt del lookback (normalitza per nivells de preu de la finestra). Lookback fixat a 400 abans de veure resultats.
- En acabar: ensenyar l'informe i el veredicte (VIABLE / FILTER_ONLY / NOT_VIABLE) i esperar el vistiplau abans de la fase 2.
