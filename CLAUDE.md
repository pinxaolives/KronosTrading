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

- Hetzner, Ubuntu 24.04, usuari `kronos`. Des de l'ordinador de l'usuari s'hi accedeix amb `ssh kronos`.
- Repositori al servidor: `~/KronosTrading`. Branca de desenvolupament: `claude/serene-brown-ffl49r`.
- Les execucions amb dades reals i el model Kronos es fan **al servidor** (té accés a Hugging Face i Yahoo).
- Executar ordres remotes així: `ssh kronos 'cd ~/KronosTrading && <ordre>'`.

## Estat actual i següent pas

Fase 1 (dades, wrapper de Kronos, baselines, tests anti look-ahead i recursiu) **escrita i provada sense xarxa**. Falta validar-la al servidor:

1. `git pull && git submodule update --init --recursive` (o seguir `deploy/hetzner/README.md` si no està clonat).
2. `make setup-kronos`, després `make check`.
3. `make fetch`: comprovar si Yahoo bloqueja la IP del servidor.
4. `make test-kronos`: model real i Yahoo.
5. `make forecast-demo ASOF=2026-10-15` i `make forecast-demo`. Gràfics a `reports/output/`.
6. Ensenyar resultats a l'usuari i esperar el vistiplau abans de la fase 1b.
