"""What Prometheus reads from every API replica, and what it reads once (ARCH-17).

Every replica answers `/metrics` with the same Redis- and database-backed
figures and with its own process's. Read from two targets, the first kind would
double in every `sum()` of the alert rules; read from one, the second kind hides
a replica. So the two are split by name, and a new per-process metric that
nobody adds to the list is what this file catches.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from app.operations.metrics_service import POOL_GAUGES
from app.shared.observability import telemetry
from app.shared.observability.metrics import Counter, Gauge, Histogram

CONFIG = Path(__file__).parents[2] / "deploy" / "monitoring" / "prometheus.yml"


def _job(name: str) -> dict[str, Any]:
    jobs = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))["scrape_configs"]
    return next(job for job in jobs if job["job_name"] == name)


def _rule(name: str) -> dict[str, Any]:
    (rule,) = _job(name)["metric_relabel_configs"]
    assert rule["source_labels"] == ["__name__"]
    return dict(rule)


def _per_process() -> set[str]:
    declared = [
        metric
        for metric in vars(telemetry).values()
        if isinstance(metric, Counter | Gauge | Histogram)
    ]
    names = {name for name, _ in POOL_GAUGES}
    for metric in declared:
        if isinstance(metric, Histogram):
            names |= {f"{metric.name}_{part}" for part in ("bucket", "sum", "count")}
        else:
            names.add(metric.name)
    return names


def test_each_series_is_read_by_exactly_one_job() -> None:
    once, everywhere = _rule("wasla-api"), _rule("wasla-api-replicas")
    assert (once["action"], everywhere["action"]) == ("drop", "keep")
    assert once["regex"] == everywhere["regex"]


def test_every_per_process_metric_is_read_from_every_replica() -> None:
    pattern = re.compile(_rule("wasla-api-replicas")["regex"])
    names = _per_process()
    assert len(names) > 10
    assert {name for name in names if not pattern.fullmatch(name)} == set()


def test_shared_figures_are_not() -> None:
    pattern = re.compile(_rule("wasla-api-replicas")["regex"])
    for name in (
        "wasla_provider_requests_total",
        "wasla_billing_incidents_total",
        "wasla_inbound_events_total",
        "wasla_queue_oldest_pending_age_seconds",
        "wasla_db_connections",
        "wasla_worker_heartbeat_alive",
    ):
        assert not pattern.fullmatch(name), name


def test_the_replicas_are_found_by_name() -> None:
    (discovery,) = _job("wasla-api-replicas")["dns_sd_configs"]
    assert discovery["names"] == ["api"]
    assert discovery["type"] == "A"
    assert discovery["port"] == 8000
