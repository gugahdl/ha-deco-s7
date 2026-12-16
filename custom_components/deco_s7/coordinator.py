"""DataUpdateCoordinators do Deco S7.

Dois coordinators:
  * DecoDataUpdateCoordinator  - protocolo vxWorks (login RSA/AES + socket cru).
    UMA sessao so (o router aceita 1 por vez) => todas as chamadas sao
    sequenciais dentro de um unico job no executor, sem risco de sessao
    concorrente. Faz tambem a estimativa de uso mensal por cliente (amostragem
    velocidade x tempo), persistida via Store.
  * DecoUpnpCoordinator        - UPnP IGD (SOAP na 1900). Independe da sessao
    vxWorks (nao compete com o app oficial). Acumula os bytes reais da WAN de
    forma wrap-safe (modular 2^32 + deteccao de reboot por uptime) e mantem
    baldes diario/mensal persistidos.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import upnp_client
from .const import (
    DAILY_HISTORY_RETENTION,
    DOMAIN,
    STORAGE_KEY_USAGE,
    STORAGE_KEY_WAN,
    STORAGE_VERSION,
    UINT32_MAX,
)
from .deco_api import DecoAuthError, DecoSession, decode_client_name, format_mac

_LOGGER = logging.getLogger(__name__)

# amostra de uso descartada se o intervalo entre polls for absurdo (reinicio,
# relogio pulou) - protege o acumulado de saltos
_MAX_SAMPLE_ELAPSED = 300


def _format_clients(raw_clients: list) -> list[dict]:
    out = []
    for c in raw_clients:
        # velocidade instantanea por-cliente REMOVIDA da exposicao (o campo
        # down_speed/up_speed do Deco so "acorda" em trafego alto e nem la e
        # confiavel -- ver memoria do projeto). Mantemos down_speed_bytes so p/
        # a estimativa de consumo mensal (usage), que acumula ao longo do tempo.
        down_bytes = c.get("down_speed", 0) or 0
        up_bytes = c.get("up_speed", 0) or 0
        out.append(
            {
                "mac": format_mac(c.get("mac", "")),
                "ip": c.get("ip", ""),
                "name": decode_client_name(c.get("name", "")),
                "online": c.get("online", False),
                "connection_type": c.get("linked_device_info", {}).get("connection_type", []),
                "signal_level": c.get("linked_device_info", {}).get("signal_level", {}),
                "client_type": c.get("client_type", ""),
                "wire_type": c.get("wire_type", ""),
                "interface": c.get("interface", ""),
                "down_speed_bytes": down_bytes,
                "up_speed_bytes": up_bytes,
                # leitura de estado de controle (toggle exige RE de escrita)
                "enable_isolation": c.get("enable_isolation"),
                "enable_priority": c.get("enable_priority"),
                "link_priority": c.get("link_priority"),
                "owner_id": c.get("owner_id", ""),
            }
        )
    return out


def _format_devices(raw_devices: list) -> list[dict]:
    out = []
    for d in raw_devices:
        out.append(
            {
                "device_id": d.get("device_id", ""),
                "mac": format_mac(d.get("mac", "")),
                "mac_raw": d.get("mac", ""),  # formato original do router p/ o reboot
                "nickname": decode_client_name(d.get("nickname", "")),
                "custom_nickname": decode_client_name(d.get("custom_nickname", "")),
                "role": d.get("role", ""),
                "model": d.get("device_model", ""),
                "hardware_ver": d.get("hardware_ver", ""),
                "software_ver": d.get("software_ver", ""),
                "ip": d.get("device_ip", ""),
                # topologia/backhaul de mesh - vem no proprio device_list (o Mbps
                # wireless do backhaul e que so sai pela nuvem)
                "signal_level": d.get("signal_level", {}),
                "parent_device_id": d.get("parent_device_id", ""),
                "connection_type": d.get("connection_type", ""),
                "inet_status": d.get("inet_status", ""),
            }
        )
    return out


class DecoDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Poll vxWorks (nos, clientes, WAN, performance, wifi)."""

    def __init__(
        self,
        hass: HomeAssistant,
        session: DecoSession,
        speed_interval: int,
        heavy_interval: int,
        tz_offset_min: int,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_data",
            # o coordinator gira no ritmo RAPIDO (client_list -> velocidade por
            # cliente, igual ao app). Os endpoints PESADOS (nos, WAN, CPU, wifi)
            # so sao relidos a cada `heavy_interval` (cacheados entre um e outro).
            update_interval=timedelta(seconds=speed_interval),
        )
        self._session = session
        self._heavy_interval = heavy_interval
        self._last_heavy: float | None = None
        self._heavy: dict[str, Any] = {}
        self._tz_offset_min = tz_offset_min
        self._store: Store = Store(hass, STORAGE_VERSION, STORAGE_KEY_USAGE)
        self._usage: dict[str, Any] = {"current_month": "", "clients": {}, "history": {}}
        self._last_mono: float | None = None
        # pausa manual (switch): quando True, NAO toca no roteador (mantem o ultimo
        # dado). Serve p/ liberar a sessao unica quando o usuario abre o app Deco.
        self.paused = False

    # --- persistencia do uso estimado por cliente ---

    async def async_load_stored(self) -> None:
        stored = await self._store.async_load()
        if stored:
            self._usage = stored
        self._usage.setdefault("clients", {})
        self._usage.setdefault("history", {})
        if not self._usage.get("current_month"):
            self._usage["current_month"] = self._month_str()

    def _local_now(self) -> datetime:
        # baldes diario/mensal seguem o FUSO DO HA (dt_util.now, respeita DST);
        # o tz_offset_min manual das opcoes virou no-op.
        return dt_util.now()

    def _month_str(self) -> str:
        return self._local_now().strftime("%Y-%m")

    def _accumulate_usage(self, clients: list[dict]) -> None:
        """down_bytes += down_speed x elapsed (estimativa; o exato por-cliente
        exige Ghidra no handler /admin/client - ver memoria do projeto)."""
        now = time.monotonic()
        if self._last_mono is not None:
            elapsed = now - self._last_mono
            if 0 < elapsed <= _MAX_SAMPLE_ELAPSED:
                month = self._month_str()
                if self._usage["current_month"] != month:
                    self._usage["history"][self._usage["current_month"]] = self._usage["clients"]
                    self._usage["clients"] = {}
                    self._usage["current_month"] = month
                for c in clients:
                    mac = c.get("mac", "")
                    if not mac:
                        continue
                    entry = self._usage["clients"].setdefault(
                        mac, {"name": c.get("name", ""), "down_bytes": 0, "up_bytes": 0}
                    )
                    entry["name"] = c.get("name", "") or entry["name"]
                    entry["down_bytes"] += c.get("down_speed_bytes", 0) * elapsed
                    entry["up_bytes"] += c.get("up_speed_bytes", 0) * elapsed
                self._store.async_delay_save(lambda: self._usage, 10)
        self._last_mono = now

    def client_usage_mb(self, mac: str) -> float | None:
        """Uso mensal estimado (MB) do cliente, p/ atributo do device_tracker."""
        entry = self._usage.get("clients", {}).get(mac)
        if not entry:
            return None
        total = entry.get("down_bytes", 0) + entry.get("up_bytes", 0)
        return round(total / (1024 ** 2), 2)

    def _usage_summary(self) -> dict[str, Any]:
        """Resumo do uso mensal estimado por cliente (p/ o sensor agregado e cards)."""
        month = self._usage.get("current_month", "")
        rows = []
        for mac, v in self._usage.get("clients", {}).items():
            total = v.get("down_bytes", 0) + v.get("up_bytes", 0)
            rows.append(
                {
                    "mac": mac,
                    "name": v.get("name", ""),
                    "total_bytes": round(total),
                    "total_mb": round(total / (1024 ** 2), 2),
                    "total_gb": round(total / (1024 ** 3), 3),
                }
            )
        rows.sort(key=lambda r: r["total_bytes"], reverse=True)
        total_gb = round(sum(r["total_bytes"] for r in rows) / (1024 ** 3), 3)
        return {"month": month, "clients": rows, "total_gb": total_gb}

    # --- poll ---

    def _blocking_poll(self) -> dict[str, Any]:
        """Roda inteiro no executor: uma sessao, chamadas em serie.

        Todo tick le `client_list` (velocidade por cliente, ritmo rapido). Os
        endpoints PESADOS (nos, WAN, CPU, wifi) so sao relidos quando
        passou `heavy_interval`; entre um e outro reaproveitamos o ultimo valor
        (self._heavy) - nada disso muda de segundo a segundo mesmo.

        1 retry: o 1o handshake (ou a 1a chamada logo apos o login) do router as
        vezes falha transitoriamente; religar e refazer resolve na hora.
        """
        sess = self._session
        now = time.monotonic()
        do_heavy = self._last_heavy is None or (now - self._last_heavy) >= self._heavy_interval
        for attempt in range(2):
            try:
                sess.ensure_logged_in()
                clients = _format_clients(sess.get_client_list())
                if do_heavy:
                    self._heavy = {
                        "devices": _format_devices(sess.get_device_list()),
                        "wan": sess.get_wan_status(),
                        "performance": sess.get_performance(),
                        # reads best-effort - uma falha aqui nao derruba o poll
                        # cloud?form=firmware_status NAO entra: toda leitura (qualquer
                        # operation) gera "httpRequestOperationCmp ... match check
                        # Error!" no syslog do Deco; a versao ja vem do device_list.
                        "wlan": _safe(sess.get_wlan),
                        "wan_ipv4": _safe(sess.get_wan_ipv4),
                    }
                    self._last_heavy = now
                break
            except DecoAuthError:
                # sessao caiu/invalida -> derruba e, na 1a falha, refaz o ciclo
                sess.logout()
                if attempt == 0:
                    time.sleep(2)
                    continue
                raise
        return {
            "clients": clients,
            **self._heavy,
            "last_update": datetime.now(timezone.utc).isoformat(),
        }

    async def _async_update_data(self) -> dict[str, Any]:
        # pausado: nao acessa o roteador, mantem o ultimo dado conhecido
        if self.paused and self.data is not None:
            return self.data
        try:
            data = await self.hass.async_add_executor_job(self._blocking_poll)
        except DecoAuthError as exc:
            raise UpdateFailed(f"auth Deco S7 falhou: {exc}") from exc
        except Exception as exc:  # noqa: BLE001 - qualquer erro de rede/protocolo
            raise UpdateFailed(f"erro ao consultar Deco S7: {exc}") from exc
        self._accumulate_usage(data["clients"])
        data["usage"] = self._usage_summary()
        return data


class DecoUpnpCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Poll UPnP: totais reais de WAN (wrap-safe) + IP externo."""

    def __init__(
        self,
        hass: HomeAssistant,
        host: str,
        interval: int,
        tz_offset_min: int,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_upnp",
            update_interval=timedelta(seconds=interval),
        )
        self._host = host
        self._tz_offset_min = tz_offset_min
        self._store: Store = Store(hass, STORAGE_VERSION, STORAGE_KEY_WAN)
        self._totals: dict[str, Any] = _default_totals()

    async def async_load_stored(self) -> None:
        stored = await self._store.async_load()
        if stored:
            self._totals.update(stored)

    def _local_now(self) -> datetime:
        # baldes diario/mensal seguem o FUSO DO HA (dt_util.now, respeita DST);
        # o tz_offset_min manual das opcoes virou no-op.
        return dt_util.now()

    def _day_str(self) -> str:
        return self._local_now().strftime("%Y-%m-%d")

    def _month_str(self) -> str:
        return self._local_now().strftime("%Y-%m")

    def _blocking_fetch(self) -> dict[str, Any]:
        result: dict[str, Any] = {"totals": None, "ip_status": None}
        try:
            result["totals"] = upnp_client.get_wan_totals(self._host)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("UPnP totais falhou: %s", exc)
        try:
            result["ip_status"] = upnp_client.get_wan_ip_status(self._host)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("UPnP IP externo falhou: %s", exc)
        return result

    def _apply(self, fetched: dict[str, Any]) -> None:
        """Acumula os bytes de forma wrap-safe. Distingue REBOOT (uptime caiu ->
        contador zerou) de ESTOURO de 32 bits (contador ui4 deu a volta)."""
        totals = fetched.get("totals")
        ip_status = fetched.get("ip_status")
        uptime = ip_status.get("uptime_seconds") if ip_status else None

        if totals is not None:
            raw_sent = totals["bytes_sent"]
            raw_recv = totals["bytes_received"]
            last_sent = self._totals["last_raw_sent"]
            last_recv = self._totals["last_raw_received"]
            last_uptime = self._totals.get("last_uptime")

            if last_sent is not None:
                rebooted = (
                    uptime is not None and last_uptime is not None and uptime < last_uptime
                )
                if rebooted:
                    delta_sent, delta_recv = raw_sent, raw_recv
                else:
                    delta_sent = (raw_sent - last_sent) % UINT32_MAX
                    delta_recv = (raw_recv - last_recv) % UINT32_MAX
                self._totals["cumulative_sent"] += delta_sent
                self._totals["cumulative_received"] += delta_recv

            self._totals["last_raw_sent"] = raw_sent
            self._totals["last_raw_received"] = raw_recv
            self._totals["last_uptime"] = uptime
            self._totals["last_update"] = datetime.now(timezone.utc).isoformat()
            self._roll_buckets()

        if ip_status is not None:
            self._totals["external_ip"] = ip_status.get("external_ip", "")
            self._totals["connection_status"] = ip_status.get("connection_status", "")
            self._totals["uptime_seconds"] = ip_status.get("uptime_seconds", 0)
            self._totals["last_error"] = ip_status.get("last_error", "")

    def _roll_buckets(self) -> None:
        """Fecha o balde do dia/mes quando a data vira. total do periodo =
        cumulative - snapshot no inicio do periodo."""
        d, m = self._day_str(), self._month_str()
        cs = self._totals["cumulative_sent"]
        cr = self._totals["cumulative_received"]

        if self._totals["day"] != d:
            if self._totals["day"]:
                self._totals["daily_history"][self._totals["day"]] = {
                    "sent": cs - self._totals["day_start_sent"],
                    "received": cr - self._totals["day_start_received"],
                }
                if len(self._totals["daily_history"]) > DAILY_HISTORY_RETENTION:
                    for k in sorted(self._totals["daily_history"])[:-DAILY_HISTORY_RETENTION]:
                        self._totals["daily_history"].pop(k, None)
            self._totals["day"] = d
            self._totals["day_start_sent"] = cs
            self._totals["day_start_received"] = cr

        if self._totals["month"] != m:
            if self._totals["month"]:
                self._totals["monthly_history"][self._totals["month"]] = {
                    "sent": cs - self._totals["month_start_sent"],
                    "received": cr - self._totals["month_start_received"],
                }
            self._totals["month"] = m
            self._totals["month_start_sent"] = cs
            self._totals["month_start_received"] = cr

    @staticmethod
    def _gb(value: float) -> float:
        return round(value / (1024 ** 3), 3)

    def _derived(self) -> dict[str, Any]:
        """Dict que os sensores consomem (equivale a /wan_total + /wan_ip +
        /wan_history do addon). Rotulos ja corrigidos: sent=DOWNLOAD, recv=UPLOAD."""
        t = self._totals
        gb = self._gb
        sent = t["cumulative_sent"]      # = DOWNLOAD (Deco inverte o rotulo UPnP)
        recv = t["cumulative_received"]  # = UPLOAD
        today_sent = sent - t["day_start_sent"]
        today_recv = recv - t["day_start_received"]
        month_sent = sent - t["month_start_sent"]
        month_recv = recv - t["month_start_received"]

        def row(s: float, r: float) -> dict[str, float]:
            return {"gb_download": gb(s), "gb_upload": gb(r), "gb_total": gb(s + r)}

        daily = {d: row(v["sent"], v["received"]) for d, v in t["daily_history"].items()}
        if t["day"]:
            cur = row(today_sent, today_recv)
            cur["current"] = True
            daily[t["day"]] = cur
        monthly = {mm: row(v["sent"], v["received"]) for mm, v in t["monthly_history"].items()}
        if t["month"]:
            cur = row(month_sent, month_recv)
            cur["current"] = True
            monthly[t["month"]] = cur

        return {
            "gb_download": gb(sent),
            "gb_upload": gb(recv),
            "gb_total": gb(sent + recv),
            "gb_sent": gb(sent),
            "gb_received": gb(recv),
            "today": {
                "date": t["day"],
                "gb_download": gb(today_sent),
                "gb_upload": gb(today_recv),
                "gb_total": gb(today_sent + today_recv),
            },
            "month": {
                "ym": t["month"],
                "gb_download": gb(month_sent),
                "gb_upload": gb(month_recv),
                "gb_total": gb(month_sent + month_recv),
            },
            "daily": dict(sorted(daily.items())),
            "monthly": dict(sorted(monthly.items())),
            "external_ip": t.get("external_ip", ""),
            "connection_status": t.get("connection_status", ""),
            "uptime_seconds": t.get("uptime_seconds", 0),
            "last_error": t.get("last_error", ""),
            "last_update": t.get("last_update"),
        }

    async def _async_update_data(self) -> dict[str, Any]:
        fetched = await self.hass.async_add_executor_job(self._blocking_fetch)
        if fetched.get("totals") is None and fetched.get("ip_status") is None:
            raise UpdateFailed("UPnP nao respondeu (totais e IP falharam)")
        self._apply(fetched)
        self._store.async_delay_save(lambda: self._totals, 10)
        return self._derived()

    async def async_reset(self) -> None:
        """Zera o acumulado local (nao toca no router). Os baldes se rebaseiam
        sozinhos no proximo poll. Equivale ao POST /wan_reset do addon."""
        self._totals = _default_totals()
        await self._store.async_save(self._totals)
        _LOGGER.warning("Acumulado WAN do Deco S7 zerado (wan_reset)")
        await self.async_request_refresh()


def _default_totals() -> dict[str, Any]:
    return {
        "last_raw_sent": None,
        "last_raw_received": None,
        "last_uptime": None,
        "cumulative_sent": 0,
        "cumulative_received": 0,
        "day": "",
        "day_start_sent": 0,
        "day_start_received": 0,
        "month": "",
        "month_start_sent": 0,
        "month_start_received": 0,
        "daily_history": {},
        "monthly_history": {},
        "external_ip": "",
        "connection_status": "",
        "uptime_seconds": 0,
        "last_error": "",
        "last_update": None,
    }


def _safe(fn) -> dict:
    """Chama um getter best-effort; devolve {} se falhar."""
    try:
        return fn() or {}
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("read best-effort %s falhou: %s", getattr(fn, "__name__", fn), exc)
        return {}
