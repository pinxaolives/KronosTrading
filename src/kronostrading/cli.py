"""Command-line entry point (`kt`). Phase commands are added as each phase lands."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import pandas as pd
import typer

from kronostrading import __version__
from kronostrading.config import AppConfig, Instrument, Secrets, load_config
from kronostrading.data import MarketData, SessionCalendar
from kronostrading.logs import configure_logging, get_logger
from kronostrading.models import BootstrapForecaster, Forecaster, NaiveForecaster
from kronostrading.timeguard import forecast_at

app = typer.Typer(no_args_is_help=True, help="KronosTrading — signals only, no order execution.")


@app.callback()
def _main(log_level: Annotated[str, typer.Option(help="Log level")] = "INFO") -> None:
    configure_logging(log_level)


@app.command()
def version() -> None:
    """Print the package version."""
    typer.echo(__version__)


@app.command("config-check")
def config_check(
    config: Annotated[
        Path | None, typer.Option(help="YAML config path (default: KT_CONFIG_PATH)")
    ] = None,
) -> None:
    """Validate the configuration and list warnings (e.g. unverified broker fees)."""
    log = get_logger("config")
    secrets = Secrets()
    path = config or secrets.config_path
    cfg = load_config(path)
    log.info(
        "config_ok",
        path=str(path),
        instruments=[i.id for i in cfg.enabled_instruments],
        model=cfg.kronos.model_id,
        capital=cfg.account.capital,
        risk_per_trade=cfg.risk.risk_per_trade,
    )
    for w in cfg.warnings():
        log.warning("config_warning", detail=w)
    log.info(
        "secrets_present",
        telegram=secrets.telegram_bot_token is not None,
        fred=secrets.fred_api_key is not None,
        eodhd=secrets.eodhd_api_key is not None,
    )


def _load(config: Path | None) -> AppConfig:
    return load_config(config or Secrets().config_path)


def _instrument(cfg: AppConfig, inst_id: str) -> Instrument:
    for inst in cfg.instruments:
        if inst.id == inst_id:
            return inst
    raise typer.BadParameter(f"unknown instrument '{inst_id}'")


def build_forecaster(cfg: AppConfig, model: str, calendar: SessionCalendar) -> Forecaster:
    if model == "naive":
        return NaiveForecaster(calendar)
    if model == "bootstrap":
        return BootstrapForecaster(
            calendar, lookback=250, n_paths=cfg.kronos.n_paths, seed=cfg.kronos.seed
        )
    if model == "kronos":
        from kronostrading.models.kronos_forecaster import KronosForecaster

        return KronosForecaster(cfg.kronos, calendar)
    raise typer.BadParameter(f"unknown model '{model}'")


@app.command()
def fetch(
    instrument: Annotated[str | None, typer.Option(help="Instrument id (default: all)")] = None,
    config: Annotated[Path | None, typer.Option(help="YAML config path")] = None,
) -> None:
    """Download/refresh daily bars into the Parquet cache."""
    cfg = _load(config)
    md = MarketData(cfg)
    targets = [_instrument(cfg, instrument)] if instrument else cfg.enabled_instruments
    failures = 0
    for inst in targets:
        try:
            md.update(inst)
        except Exception as exc:
            failures += 1
            get_logger("fetch").error("fetch_failed", instrument=inst.id, error=str(exc))
    if failures:
        raise typer.Exit(code=1)


@app.command()
def forecast(
    instrument: Annotated[str, typer.Option(help="Instrument id")],
    model: Annotated[str, typer.Option(help="kronos | bootstrap | naive")] = "kronos",
    asof: Annotated[
        str | None, typer.Option(help="Decision date YYYY-MM-DD (default: last bar)")
    ] = None,
    horizon: Annotated[int | None, typer.Option(help="Bars ahead (default: config)")] = None,
    out: Annotated[Path | None, typer.Option(help="PNG output path")] = None,
    config: Annotated[Path | None, typer.Option(help="YAML config path")] = None,
) -> None:
    """Forecast one instrument as of a date and plot it over the real candles."""
    from kronostrading.reports.plots import plot_forecast

    log = get_logger("forecast")
    cfg = _load(config)
    inst = _instrument(cfg, instrument)
    md = MarketData(cfg)
    bars = md.cached(inst)
    if bars is None:
        bars = md.update(inst).bars
    h = horizon or cfg.signals.horizon
    t = pd.Timestamp(asof) if asof else pd.Timestamp(bars.index[-1])
    calendar = SessionCalendar(inst.calendar)
    fc = forecast_at(build_forecaster(cfg, model, calendar), bars, t, h)

    actual = bars.loc[bars.index > fc.decision_time].iloc[:h]
    realised: float | None = None
    if len(actual) == h:
        realised = float(actual["close"].iloc[-1] / fc.last_close - 1.0)
    log.info(
        "forecast_done",
        instrument=inst.id,
        model=fc.model,
        decision_time=str(fc.decision_time.date()),
        horizon=h,
        n_paths=fc.n_paths,
        prob_up=round(fc.prob_up(), 3),
        expected_return=round(fc.expected_return(), 5),
        realised_return=None if realised is None else round(realised, 5),
        direction_hit=None if realised is None else (fc.expected_return() > 0) == (realised > 0),
    )
    name = f"{inst.id}_{model}_{fc.decision_time.date()}_h{h}.png"
    path = out or Path("reports/output") / name
    plot_forecast(
        bars.loc[: fc.decision_time], fc, path, actual=actual, title=f"{inst.name} ({inst.id})"
    )
    log.info("plot_saved", path=str(path))


@app.command()
def precompute(
    model: Annotated[str, typer.Option(help="kronos | bootstrap")] = "kronos",
    instruments: Annotated[str, typer.Option("--set", help="timing | rotation | all")] = "all",
    start: Annotated[str | None, typer.Option(help="First decision date (default: config)")] = None,
    end: Annotated[str | None, typer.Option(help="Last decision date (default: today)")] = None,
    config: Annotated[Path | None, typer.Option(help="YAML config path")] = None,
) -> None:
    """Phase 1b: precompute point-in-time forecasts on the decision grid (resumable)."""
    from kronostrading.backtest.runner import run_precompute

    cfg = _load(config)
    run_precompute(
        cfg,
        model,
        instruments,
        pd.Timestamp(start) if start else None,
        pd.Timestamp(end) if end else None,
    )


@app.command()
def viability(
    out: Annotated[Path, typer.Option(help="Output directory")] = Path("reports/output/viability"),
    config: Annotated[Path | None, typer.Option(help="YAML config path")] = None,
) -> None:
    """Phase 1b: evaluate stored forecasts against baselines and write the report."""
    from kronostrading.backtest.runner import evaluate, write_outputs

    cfg = _load(config)
    res = evaluate(cfg)
    path = write_outputs(res, out)
    get_logger("viability").info("report_written", path=str(path), verdict=res.verdict.label)


if __name__ == "__main__":
    app()
