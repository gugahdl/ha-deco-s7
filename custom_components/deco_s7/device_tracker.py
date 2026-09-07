"""device_tracker por cliente conectado ao Deco S7.

Cada MAC vira um ScannerEntity (presenca home/not_home) com IP, tipo de
conexao, sinal, velocidade e uso mensal estimado nos atributos. Isso substitui
a lista-em-atributos do addon (que estourava o limite de 16 KB) e transforma
cada cliente num "device" de 1a classe - pronto p/ ganhar um switch de bloqueio
quando a RE do client_black_list_block sair.
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.device_tracker import ScannerEntity, SourceType
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceInfo,
    format_mac,
)
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DecoConfigEntry
from .const import CONF_TRACKED_CLIENTS
from .coordinator import DecoDataUpdateCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DecoConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Cria trackers e passa a criar novos conforme aparecem clientes novos."""
    coordinator = entry.runtime_data.data
    allowed = set(entry.options.get(CONF_TRACKED_CLIENTS, []))
    tracked: set[str] = set()

    @callback
    def _add_new_clients() -> None:
        if not coordinator.data:
            return
        new: list[DecoClientTracker] = []
        for client in coordinator.data.get("clients", []):
            mac = client.get("mac")
            # so cria os clientes na LISTA DE PERMISSAO (opcoes da integracao);
            # o resto e ignorado. Depois de criado, fica no registro e mostra
            # not_home quando sair.
            if mac and mac in allowed and mac not in tracked:
                tracked.add(mac)
                new.append(DecoClientTracker(coordinator, entry, mac))
        if new:
            async_add_entities(new)

    _add_new_clients()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_clients))


class DecoClientTracker(CoordinatorEntity[DecoDataUpdateCoordinator], ScannerEntity):
    """Presenca de um cliente especifico."""

    def __init__(
        self,
        coordinator: DecoDataUpdateCoordinator,
        entry: DecoConfigEntry,
        mac: str,
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._mac = mac
        self._attr_unique_id = f"{entry.entry_id}_{mac}"

    def _client(self) -> dict[str, Any] | None:
        if not self.coordinator.data:
            return None
        for client in self.coordinator.data.get("clients", []):
            if client.get("mac") == self._mac:
                return client
        return None

    @property
    def source_type(self) -> SourceType:
        return SourceType.ROUTER

    @property
    def is_connected(self) -> bool:
        client = self._client()
        return bool(client and client.get("online"))

    @property
    def ip_address(self) -> str | None:
        client = self._client()
        return client.get("ip") if client else None

    @property
    def mac_address(self) -> str:
        return self._mac

    def _reported_name(self) -> str:
        """Nome que o roteador reporta pro cliente (mesmo que aparece no seletor
        de opcoes). Cai pro MAC se o cliente nao tiver nome."""
        client = self._client()
        return (client.get("name") if client else None) or self._mac

    @property
    def device_info(self) -> DeviceInfo:
        """Agrega por MAC (1 MAC = 1 cliente; funde com mobile_app/esphome/etc.
        que exponham o MAC). Nome do device = nome reportado pelo roteador (igual
        ao seletor de opcoes); se o usuario renomear, o name_by_user prevalece."""
        return DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, format_mac(self._mac))},
            name=self._reported_name(),
        )

    @property
    def hostname(self) -> str | None:
        client = self._client()
        return client.get("name") if client else None

    @property
    def name(self) -> str:
        # nome da entidade/device = nome reportado pelo roteador (o MAC continua
        # no atributo `mac`). Assim o usuario nao precisa renomear tudo na mao.
        return self._reported_name()

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        client = self._client()
        if not client:
            return None
        return {
            "mac": self._mac,
            "client_name": client.get("name"),
            "connection_type": client.get("connection_type"),
            "signal_level": client.get("signal_level"),
            "client_type": client.get("client_type"),
            "wire_type": client.get("wire_type"),
            "interface": client.get("interface"),
            "down_kbps": client.get("down_kbps"),
            "up_kbps": client.get("up_kbps"),
            "down_mbps": client.get("down_mbps"),
            "up_mbps": client.get("up_mbps"),
            "usage_month_mb": self.coordinator.client_usage_mb(self._mac),
            "enable_isolation": client.get("enable_isolation"),
            "enable_priority": client.get("enable_priority"),
            "link_priority": client.get("link_priority"),
        }
