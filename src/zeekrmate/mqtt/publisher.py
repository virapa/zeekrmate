"""Resilient async MQTT publisher with differential updates and HA discovery."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

import aiomqtt
import structlog

from zeekrmate.config import AppConfig
from zeekrmate.db.models import Car, CarSettings
from zeekrmate.zeekr.types import ChargingSnapshot, TelemetrySnapshot

from .discovery import build_ha_discovery_messages
from .topics import build_car_topic_values

logger = structlog.get_logger(__name__)


class MqttPublisher:
    """Publishes ZeekrMate car states to MQTT and Home Assistant discovery."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._client: aiomqtt.Client | None = None
        self._connected = False
        self._running = False
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._last_published: dict[str, str] = {}
        self._discovered_vins: set[str] = set()
        self._publish_lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self._connected

    async def start(self) -> None:
        """Start background MQTT connection supervisor if enabled."""
        if not self.config.mqtt_enabled:
            return
        self._running = True
        self._stop_event.clear()
        self._task = asyncio.create_task(self._connection_loop(), name="zeekrmate-mqtt")

    async def stop(self) -> None:
        """Publish offline status and disconnect cleanly."""
        self._running = False
        self._stop_event.set()
        if self._client is not None and self._connected:
            try:
                async with asyncio.timeout(5.0):
                    async with self._publish_lock:
                        await self._client.publish(
                            f"{self.config.mqtt_namespace}/status",
                            payload="offline",
                            retain=True,
                            qos=1,
                        )
            except Exception:
                pass
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        self._connected = False
        self._client = None

    async def _connection_loop(self) -> None:
        backoff = 2
        while self._running:
            will = aiomqtt.Will(
                topic=f"{self.config.mqtt_namespace}/status",
                payload="offline",
                qos=1,
                retain=True,
            )
            try:
                async with aiomqtt.Client(
                    hostname=self.config.mqtt_host,
                    port=self.config.mqtt_port,
                    username=self.config.mqtt_username or None,
                    password=self.config.mqtt_password or None,
                    will=will,
                ) as client:
                    self._client = client
                    self._connected = True
                    backoff = 2
                    self._last_published.clear()
                    self._discovered_vins.clear()
                    await client.publish(
                        f"{self.config.mqtt_namespace}/status",
                        payload="online",
                        retain=True,
                        qos=1,
                    )
                    logger.info(
                        "mqtt_connected",
                        host=self.config.mqtt_host,
                        port=self.config.mqtt_port,
                    )
                    await self._stop_event.wait()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._connected = False
                self._client = None
                logger.warning("mqtt_connection_lost", err=str(exc), retry_s=backoff)
                await asyncio.sleep(backoff)
                backoff = min(60, backoff * 2)

    async def _publish_retained(self, topic: str, payload: str, *, force: bool = False) -> None:
        if self._client is None or not self._connected:
            return
        if not force and self._last_published.get(topic) == payload:
            return
        await self._client.publish(topic, payload=payload, retain=True, qos=0)
        self._last_published[topic] = payload

    async def publish_discovery(self, car: Car) -> None:
        """Publish Home Assistant MQTT Discovery definitions for a vehicle."""
        if not self.config.ha_discovery_enabled or not self._connected:
            return
        if car.vin in self._discovered_vins:
            return
        for topic, payload in build_ha_discovery_messages(
            car,
            namespace=self.config.mqtt_namespace,
            discovery_prefix=self.config.ha_discovery_prefix,
        ):
            await self._publish_retained(topic, payload, force=True)
        self._discovered_vins.add(car.vin)

    async def publish_car_update(
        self,
        *,
        car: Car,
        car_settings: CarSettings | None = None,
        snapshot: TelemetrySnapshot,
        charging: ChargingSnapshot | None,
        state_name: str,
        geofence_name: str | None,
        charge_energy_added: float | None,
        healthy: bool,
        state_since: datetime | None,
    ) -> None:
        """Publish changed car metrics and ensure HA discovery is registered."""
        if not self.config.mqtt_enabled or not self._connected:
            return

        async with self._publish_lock:
            try:
                await self.publish_discovery(car)
                values = build_car_topic_values(
                    car=car,
                    car_settings=car_settings,
                    snapshot=snapshot,
                    charging=charging,
                    state_name=state_name,
                    geofence_name=geofence_name,
                    charge_energy_added=charge_energy_added,
                    healthy=healthy,
                    state_since=state_since,
                )
                prefix = f"{self.config.mqtt_namespace}/cars/{car.id}"
                for subtopic, payload in values.items():
                    await self._publish_retained(f"{prefix}/{subtopic}", payload)
            except Exception as exc:
                logger.warning("mqtt_publish_failed", car_id=car.id, err=str(exc))
                self._connected = False

    def snapshot_stats(self) -> dict[str, Any]:
        """Return diagnostic status for Settings / Health UI."""
        return {
            "enabled": self.config.mqtt_enabled,
            "connected": self._connected,
            "host": self.config.mqtt_host,
            "port": self.config.mqtt_port,
            "ha_discovery": self.config.ha_discovery_enabled,
            "published_topics": len(self._last_published),
        }
