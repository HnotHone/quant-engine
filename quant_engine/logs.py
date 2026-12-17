# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""Logging setup: console + engine log, and one log file per trade bot per hour.

Timestamps come from the engine's Clock, so simulated runs log simulated (market) time.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

from quant_engine.clock import Clock, RealClock

FMT = "%(asctime)s %(levelname)-7s %(name)s | %(message)s"


class ClockFormatter(logging.Formatter):
    def __init__(self, clock: Clock):
        super().__init__(FMT)
        self.clock = clock

    def formatTime(self, record, datefmt=None):  # noqa: N802 (logging API name)
        return self.clock.now().strftime("%Y-%m-%d %H:%M:%S UTC")


_formatter: logging.Formatter = ClockFormatter(RealClock())


def setup_logging(log_dir: str | Path, level: str = "INFO", console: bool = True, clock: Clock | None = None) -> None:
    global _formatter
    _formatter = ClockFormatter(clock or RealClock())
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("qe")
    root.setLevel(level)
    for h in list(root.handlers):
        h.close()
        root.removeHandler(h)
    fh = logging.FileHandler(Path(log_dir) / "engine.log")
    fh.setFormatter(_formatter)
    root.addHandler(fh)
    if console:
        ch = logging.StreamHandler(sys.stdout)
        ch.setFormatter(_formatter)
        root.addHandler(ch)


def bot_logger(log_dir: str | Path, asset_slug: str, stamp: str) -> logging.Logger:
    """Logger writing to <log_dir>/tradebot_<asset>_<stamp>.log (also propagates to the engine log)."""
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    name = f"qe.bot.{asset_slug}.{stamp}"
    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    if not logger.handlers:
        fh = logging.FileHandler(Path(log_dir) / f"tradebot_{asset_slug}_{stamp}.log")
        fh.setFormatter(_formatter)
        logger.addHandler(fh)
    return logger


def close_logger(logger: logging.Logger) -> None:
    for h in list(logger.handlers):
        h.close()
        logger.removeHandler(h)
    logging.Logger.manager.loggerDict.pop(logger.name, None)
