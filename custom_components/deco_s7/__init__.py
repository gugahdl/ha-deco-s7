"""Integracao TP-Link Deco S7 (protocolo local vxWorks + UPnP)."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass

import voluptuous as vol
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, format_mac
from homeassistant.helpers.storage import Store

from .const import (
    CONF_POLL_INTERVAL,
    CONF_SPEED_INTERVAL,
    CONF_TRACKED_CLIENTS,
    CONF_TZ_OFFSET_MIN,
    CONF_UPNP_INTERVAL,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_SPEED_INTERVAL,
    DEFAULT_TZ_OFFSET_MIN,
    DEFAULT_UPNP_INTERVAL,
    DOMAIN,
    PLATFORMS,
)
from .coordinator import DecoDataUpdateCoordinator, DecoUpnpCoordinator
from .deco_api import DecoAuthError, DecoSession

_LOGGER = logging.getLogger(__name__)

SERVICE_REBOOT = "reboot"
SERVICE_FETCH_SYSLOG = "fetch_syslog"
ATTR_MAC = "mac"

_REBOOT_SCHEMA = vol.Schema({vol.Optional(ATTR_MAC): cv.string})


def _fetch_node_syslog(ip: str, password: str) -> str:
    """Loga direto num no (slave) e baixa o syslog dele. Roda no executor."""
    sess = DecoSession(ip, password)
    try:
        sess.login()
        return sess.get_syslog()
    finally:
        sess.logout()


def _write_text(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)  # cria deco_logs se faltar
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


@dataclass
class DecoRuntimeData:
    """O que fica pendurado em entry.runtime_data."""

    session: DecoSession
    data: DecoDataUpdateCoordinator
    upnp: DecoUpnpCoordinator


type DecoConfigEntry = ConfigEntry[DecoRuntimeData]


async def async_setup_entry(hass: HomeAssistant, entry: DecoConfigEntry) -> bool:
    """Configura uma instancia do Deco S7 a partir de um config entry."""
    host = entry.data[CONF_HOST]
    password = entry.data[CONF_PASSWORD]
    poll = entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
    speed = int(entry.options.get(CONF_SPEED_INTERVAL, DEFAULT_SPEED_INTERVAL))
    upnp_interval = entry.options.get(CONF_UPNP_INTERVAL, DEFAULT_UPNP_INTERVAL)
    tz_offset = entry.options.get(CONF_TZ_OFFSET_MIN, DEFAULT_TZ_OFFSET_MIN)

    session = DecoSession(host, password)
    data_coord = DecoDataUpdateCoordinator(hass, session, speed, poll, tz_offset)
    upnp_coord = DecoUpnpCoordinator(hass, host, upnp_interval, tz_offset)

    await data_coord.async_load_stored()
    await upnp_coord.async_load_stored()

    # vxWorks e o canal primario: se falhar, ConfigEntryNotReady -> HA re-tenta
    await data_coord.async_config_entry_first_refresh()
    # UPnP e secundario: best-effort, nao bloqueia o setup se estiver fora do ar
    await upnp_coord.async_refresh()

    entry.runtime_data = DecoRuntimeData(session=session, data=data_coord, upnp=upnp_coord)

    # Garante o device "hub" ANTES das plataformas, p/ os nos poderem referencia-lo
    # por `via_device_id` (a tupla `via_device` no DeviceInfo foi depreciada no HA
    # e quebra em 2027.8). Idempotente: as entidades agregadas depois so atualizam
    # modelo/configuration_url do mesmo device (mesmos identifiers).
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name="Deco S7",
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _cleanup_stale_registry(hass, entry)
    await _async_run_migrations(hass, entry)
    entry.async_on_unload(entry.add_update_listener(_async_reload_on_options))

    _async_register_services(hass)
    return True


def _cleanup_stale_registry(hass: HomeAssistant, entry: DecoConfigEntry) -> None:
    """Remove itens de versoes antigas que nao existem mais (migracao):
    sensor 'clients_online', botao de reboot do master e o device separado do
    master (agora fundido no hub 'Deco S7')."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)

    eid = ent_reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_clients_online")
    if eid:
        ent_reg.async_remove(eid)

    coord = entry.runtime_data.data
    master_id = next(
        (
            d.get("device_id")
            for d in (coord.data or {}).get("devices", [])
            if d.get("role") == "master"
        ),
        None,
    )
    if master_id:
        eid = ent_reg.async_get_entity_id(
            "button", DOMAIN, f"{entry.entry_id}_node_{master_id}_reboot"
        )
        if eid:
            ent_reg.async_remove(eid)
        dev = dev_reg.async_get_device(identifiers={(DOMAIN, master_id)})
        if dev:
            dev_reg.async_remove_device(dev.id)

    # LISTA DE PERMISSAO: remove trackers (+ sensores de velocidade) de clientes
    # que NAO estao na lista escolhida pelo usuario. So os marcados ficam.
    allowed = set(entry.options.get(CONF_TRACKED_CLIENTS, []))
    for e in list(ent_reg.entities.values()):
        if e.platform == DOMAIN and e.entity_id.startswith("device_tracker."):
            mac = e.unique_id or ""  # ScannerEntity usa o MAC como unique_id
            if mac and mac not in allowed:
                ent_reg.async_remove(e.entity_id)
                for suff in ("_down_speed", "_up_speed"):
                    sid = ent_reg.async_get_entity_id(
                        "sensor", DOMAIN, f"{entry.entry_id}_{mac}{suff}"
                    )
                    if sid:
                        ent_reg.async_remove(sid)

    # 1) SINCRONIZA o nome dos devices de cliente com o nome reportado pelo
    #    roteador (o mesmo que aparece no seletor de opcoes) -> o usuario nao
    #    precisa renomear tudo na mao. So mexe em quem NAO tem name_by_user.
    # 2) REMOVE devices VAZIOS (0 entidades) deste entry: trackers tirados pela
    #    lista de permissao, ou fantasmas tipo "00-11-22-33-44-55" sem entidade.
    # Chaveia por conexao MAC no formato do HA (lowercase-colon).
    by_conn = {
        format_mac(c["mac"]): c
        for c in (coord.data or {}).get("clients", [])
        if c.get("mac")
    }
    for dev in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
        empty = not er.async_entries_for_device(
            ent_reg, dev.id, include_disabled_entities=True
        )
        if empty:
            # device VAZIO (0 entidades) vinculado a este entry = cliente tirado
            # da lista de permissao (ou fantasma). Remove SEMPRE - inclusive se o
            # usuario tinha renomeado -> some da lista de dispositivos junto com o
            # tracker. (Re-adicionar o cliente na lista recria o device; o nome
            # custom precisa ser refeito.)
            dev_reg.async_remove_device(dev.id)
            continue
        # device com entidades: sincroniza o nome com o reportado pelo roteador
        # (o mesmo do seletor de opcoes), a menos que o usuario tenha renomeado.
        if dev.name_by_user:
            continue
        for ctype, cid in dev.connections:
            if ctype == CONNECTION_NETWORK_MAC and cid in by_conn:
                cname = by_conn[cid].get("name")
                if cname and dev.name != cname:
                    dev_reg.async_update_device(dev.id, name=cname)
                break

    # FANTASMAS ORFAOS: devices que o HA nomeou com o TITULO do entry (foram
    # connection-only criados por nos) e que ficaram SEM entidade nem vinculo de
    # entry - ex.: o equipamento da ISP (OUI da operadora) (CGNAT/WAN) que entra as
    # vezes. Nao aparecem no loop por-entry acima; varremos todos e removemos
    # mesmo com name_by_user (o titulo do entry so cai em orfaos nossos).
    for dev in list(dev_reg.devices.values()):
        if dev.name == entry.title and not er.async_entries_for_device(
            ent_reg, dev.id, include_disabled_entities=True
        ):
            dev_reg.async_remove_device(dev.id)


async def async_unload_entry(hass: HomeAssistant, entry: DecoConfigEntry) -> bool:
    """Descarrega o entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        remaining = [
            e
            for e in hass.config_entries.async_entries(DOMAIN)
            if e.entry_id != entry.entry_id
        ]
        if not remaining:
            hass.services.async_remove(DOMAIN, SERVICE_REBOOT)
            hass.services.async_remove(DOMAIN, SERVICE_FETCH_SYSLOG)
    return unloaded


async def _async_reload_on_options(hass: HomeAssistant, entry: DecoConfigEntry) -> None:
    """Recarrega quando o usuario muda intervalos nas opcoes."""
    await hass.config_entries.async_reload(entry.entry_id)


async def _async_run_migrations(hass: HomeAssistant, entry: DecoConfigEntry) -> None:
    """Migracoes unicas (flags no Store), p/ NAO brigar com o usuario depois."""
    store: Store = Store(hass, 1, f"{DOMAIN}.migrations.{entry.entry_id}")
    data = await store.async_load() or {}
    ent_reg = er.async_get(hass)
    changed = False

    # v1: desabilita 'firmware' e 'reset WAN counter' que ja existiam habilitados
    # (instalacoes novas ja nascem desabilitados).
    if not data.get("hide_diagnostics_v1"):
        for domain_, uid in (
            ("sensor", f"{entry.entry_id}_firmware"),
            ("button", f"{entry.entry_id}_wan_reset"),
        ):
            eid = ent_reg.async_get_entity_id(domain_, DOMAIN, uid)
            if eid:
                rec = ent_reg.async_get(eid)
                if rec and rec.disabled_by is None:
                    ent_reg.async_update_entity(
                        eid, disabled_by=er.RegistryEntryDisabler.INTEGRATION
                    )
        data["hide_diagnostics_v1"] = True
        changed = True

    # v2: remove trackers + sensores de velocidade de clientes OFFLINE (a versao
    # antiga criava device p/ todos os ~60 conhecidos; agora so entram online).
    # remove trackers + sensores de velocidade de clientes OFFLINE (a versao
    # antiga criava device p/ todos os ~60 conhecidos; agora so entram online).
    # OBS: o ScannerEntity do HA usa o MAC como unique_id do tracker.
    if not data.get("prune_offline_clients_final"):
        coord = entry.runtime_data.data
        online = {
            c.get("mac")
            for c in (coord.data or {}).get("clients", [])
            if c.get("online")
        }
        removed = 0
        for e in list(ent_reg.entities.values()):
            if e.platform != DOMAIN or not e.entity_id.startswith("device_tracker."):
                continue
            mac = e.unique_id or ""  # unique_id do ScannerEntity == MAC
            if mac and mac not in online:
                ent_reg.async_remove(e.entity_id)
                removed += 1
                for suff in ("_down_speed", "_up_speed"):
                    sid = ent_reg.async_get_entity_id(
                        "sensor", DOMAIN, f"{entry.entry_id}_{mac}{suff}"
                    )
                    if sid:
                        ent_reg.async_remove(sid)
        if removed:
            _LOGGER.info(
                "deco_s7: %d trackers de clientes offline removidos (migração)", removed
            )
        data["prune_offline_clients_final"] = True
        changed = True

    if changed:
        await store.async_save(data)


def _async_register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_REBOOT) and hass.services.has_service(
        DOMAIN, SERVICE_FETCH_SYSLOG
    ):
        return

    async def _handle_fetch_syslog(call: ServiceCall) -> None:
        """Baixa o syslog de cada no Deco (master via sessao da integracao;
        slaves por login proprio), salva em /config e mostra as ultimas linhas
        numa notificacao."""
        entries = hass.config_entries.async_entries(DOMAIN)
        if not entries:
            raise HomeAssistantError("Nenhuma instancia do Deco S7 configurada")
        for entry in entries:
            runtime: DecoRuntimeData = entry.runtime_data
            host = entry.data[CONF_HOST]
            password = entry.data[CONF_PASSWORD]
            nodes = (runtime.data.data or {}).get("devices", [])
            sections: list[str] = []
            for node in nodes:
                role = node.get("role") or "no"
                ip = node.get("ip") or (host if role == "master" else "")
                label = node.get("nickname") or f"{role} {ip}"
                if not ip:
                    continue
                try:
                    if role == "master":
                        # reusa a sessao da integracao (login novo -> bloqueio 30s)
                        text = await hass.async_add_executor_job(
                            runtime.session.get_syslog
                        )
                    else:
                        text = await hass.async_add_executor_job(
                            _fetch_node_syslog, ip, password
                        )
                except Exception as exc:  # noqa: BLE001
                    text = f"ERRO ao baixar syslog: {exc}"
                fpath = hass.config.path(
                    "deco_logs", f"deco_s7_syslog_{role}_{ip.replace('.', '_')}.txt"
                )
                try:
                    await hass.async_add_executor_job(_write_text, fpath, text)
                except Exception as exc:  # noqa: BLE001
                    _LOGGER.warning("deco_s7: nao salvou %s: %s", fpath, exc)
                lines = [l for l in text.replace("\r\n", "\n").split("\n") if l.strip()]
                tail = "\n".join(lines[-40:])
                sections.append(
                    f"### {label} ({ip}) — {len(lines)} linhas\n"
                    f"Arquivo: `{fpath}`\n```\n{tail}\n```"
                )
            persistent_notification.async_create(
                hass,
                "\n\n".join(sections) or "Nenhum nó encontrado.",
                title="Deco S7 — Syslog",
                notification_id=f"deco_s7_syslog_{entry.entry_id}",
            )

    async def _handle_reboot(call: ServiceCall) -> None:
        mac = call.data.get(ATTR_MAC)
        entries = hass.config_entries.async_entries(DOMAIN)
        if not entries:
            raise HomeAssistantError("Nenhuma instancia do Deco S7 configurada")
        for entry in entries:
            runtime: DecoRuntimeData = entry.runtime_data
            if mac:
                macs = [mac]
            else:
                macs = [
                    d.get("mac_raw") or d["mac"]
                    for d in runtime.data.data.get("devices", [])
                ]
            if not macs:
                continue
            try:
                await hass.async_add_executor_job(runtime.session.reboot, macs)
            except DecoAuthError as exc:
                raise HomeAssistantError(f"Reboot falhou: {exc}") from exc
            _LOGGER.warning("Reboot Deco S7 disparado: %s", macs)

    if not hass.services.has_service(DOMAIN, SERVICE_REBOOT):
        hass.services.async_register(
            DOMAIN, SERVICE_REBOOT, _handle_reboot, schema=_REBOOT_SCHEMA
        )
    if not hass.services.has_service(DOMAIN, SERVICE_FETCH_SYSLOG):
        hass.services.async_register(
            DOMAIN, SERVICE_FETCH_SYSLOG, _handle_fetch_syslog
        )
