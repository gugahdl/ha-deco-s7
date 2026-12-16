"""Constantes da integracao TP-Link Deco S7."""
from __future__ import annotations

from datetime import timedelta

DOMAIN = "deco_s7"

# Plataformas que a integracao carrega
PLATFORMS = ["sensor", "device_tracker", "button", "switch"]

# Chaves de configuracao (host/password vem de homeassistant.const)
CONF_POLL_INTERVAL = "poll_interval"      # endpoints pesados (nos, WAN, CPU, wifi)
CONF_SPEED_INTERVAL = "speed_interval"    # so client_list -> velocidade por cliente
CONF_UPNP_INTERVAL = "upnp_interval"
CONF_TZ_OFFSET_MIN = "tz_offset_min"
# lista de permissao: MACs dos clientes que o usuario escolheu rastrear; os
# demais sao ignorados (nao viram entidade/device).
CONF_TRACKED_CLIENTS = "tracked_clients"

# Defaults (segundos / minutos)
DEFAULT_HOST = "192.168.0.1"
DEFAULT_POLL_INTERVAL = 30
# 3s = mesmo ritmo do app do Deco. O roteador aguenta tranquilo (CPU nao mexe),
# mas enquanto o app oficial estiver ABERTO ele briga pela unica sessao do router
# (o Deco so aceita 1 sessao); por isso deixamos configuravel.
DEFAULT_SPEED_INTERVAL = 3
DEFAULT_UPNP_INTERVAL = 60
# Offset de fuso (minutos) p/ os baldes diario/mensal do consumo de WAN.
# Default 0 = UTC; ajuste no Options flow pro seu fuso (ex.: -180 = UTC-3).
DEFAULT_TZ_OFFSET_MIN = 0

# Limites do options flow
MIN_POLL_INTERVAL = 10
MIN_SPEED_INTERVAL = 3
MIN_UPNP_INTERVAL = 30

# Opcoes do dropdown de intervalo de velocidade (segundos)
SPEED_INTERVAL_CHOICES = (3, 15, 30, 60, 120)

# Chaves do helpers.storage.Store (substituem usage.json / wan_totals.json do addon)
STORAGE_VERSION = 1
STORAGE_KEY_WAN = f"{DOMAIN}_wan_totals"
STORAGE_KEY_USAGE = f"{DOMAIN}_usage"

# Chaves internas do dict que o coordinator vxWorks devolve
DATA_DEVICES = "devices"
DATA_CLIENTS = "clients"
DATA_WAN = "wan"
DATA_PERFORMANCE = "performance"
DATA_FIRMWARE = "firmware"
DATA_WLAN = "wlan"
DATA_WAN_IPV4 = "wan_ipv4"

# Contador ui4 (32 bits) do UPnP da a volta a cada 4 GB
UINT32_MAX = 2 ** 32

# Retencao do historico diario de consumo (dias)
DAILY_HISTORY_RETENTION = 400

# Manufacturer/model p/ o device registry
MANUFACTURER = "TP-Link"
MODEL = "Deco"


def node_model(node: dict | None) -> str:
    """Modelo do no p/ o device registry: `Deco BE22`, `Deco S7`... ou `Deco`."""
    model = (node or {}).get("model") or ""
    return f"Deco {model}" if model else MODEL


def poll_delta(seconds: int) -> timedelta:
    """Helper p/ o DataUpdateCoordinator."""
    return timedelta(seconds=max(seconds, MIN_POLL_INTERVAL))


# papel do router -> rotulo amigavel no nome do device
_ROLE_LABELS = {"master": "Main", "slave": "Slave"}


def node_device_name(node: dict) -> str:
    """Nome padrao do device de um no Deco: `Deco <local> (Main/Slave)`.

    O papel e decidido pelo router (quem esta no cabo do modem = master/gateway),
    nao pela localizacao. Deixar isso no nome evita reiniciar o gateway sem querer.
    """
    nick = node.get("nickname") or node.get("mac") or node.get("device_id") or "Deco"
    role = node.get("role")
    label = _ROLE_LABELS.get(role, role.title() if role else "")
    return f"Deco {nick} ({label})" if label else f"Deco {nick}"
