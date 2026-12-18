"""Environment configuration for the SCMS Historian subscriber."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class HistorianConfig:
    database_url: str
    mqtt_host: str = "hivemq"
    mqtt_port: int = 1883
    mqtt_client_id: str = "scms-historian"
    topics: tuple[str, ...] = ("scms/v2/#", "spBv1.0/#")
    health_port: int = 8000
    require_timescaledb: bool = False

    @classmethod
    def from_env(cls) -> "HistorianConfig":
        database_url = os.environ.get("HISTORIAN_DATABASE_URL", "").strip()
        if not database_url:
            raise ValueError("HISTORIAN_DATABASE_URL must be set.")
        raw_topics = os.environ.get("HISTORIAN_TOPICS", "scms/v2/#,spBv1.0/#")
        topics = tuple(t.strip() for t in raw_topics.split(",") if t.strip())
        if not topics:
            raise ValueError("HISTORIAN_TOPICS must contain at least one topic filter.")
        return cls(
            database_url=database_url,
            mqtt_host=os.environ.get("MQTT_HOST", "hivemq").strip() or "hivemq",
            mqtt_port=int(os.environ.get("MQTT_PORT", "1883")),
            mqtt_client_id=os.environ.get("HISTORIAN_MQTT_CLIENT_ID", "scms-historian").strip() or "scms-historian",
            topics=topics,
            health_port=int(os.environ.get("HISTORIAN_HEALTH_PORT", "8000")),
            require_timescaledb=os.environ.get("HISTORIAN_REQUIRE_TIMESCALEDB", "false").lower() in ("1", "true", "yes"),
        )
