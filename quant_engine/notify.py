# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
"""User notifications. Phase 1: log + alerts file. Optional webhook (Slack/Discord/Teams style)."""
from __future__ import annotations

import json
import logging
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("qe.notify")


class Notifier:
    def __init__(self, alerts_file: str | Path | None = None, webhook_url: str | None = None):
        self.alerts_file = Path(alerts_file) if alerts_file else None
        self.webhook_url = webhook_url
        self.sent: list[tuple[str, str]] = []  # kept for tests / UI

    def notify(self, level: str, message: str) -> None:
        self.sent.append((level, message))
        log.log(logging.ERROR if level == "error" else logging.WARNING if level == "warning" else logging.INFO,
                "ALERT: %s", message)
        if self.alerts_file:
            self.alerts_file.parent.mkdir(parents=True, exist_ok=True)
            with self.alerts_file.open("a") as f:
                f.write(f"{datetime.now(timezone.utc).isoformat()} [{level.upper()}] {message}\n")
        if self.webhook_url:
            try:
                req = urllib.request.Request(self.webhook_url, data=json.dumps({"text": f"[{level}] {message}"}).encode(),
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=5).close()
            except Exception as exc:  # never let alerting crash trading
                log.warning("webhook notification failed: %s", exc)
