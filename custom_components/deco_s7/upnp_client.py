"""
Cliente UPnP IGD do Deco S7.

Protocolo padrao (SOAP sobre HTTP, porta 1900) - NAO usa a sessao/criptografia
do painel vxWorks, entao nao compete com o app oficial nem com o resto do
addon pela sessao unica do router.

Servicos:
  WANCommonInterfaceConfig (/ifc) - totais de bytes da WAN (ui4, zera no reboot)
  WANIPConnection (/ipc)          - IP externo, status da conexao, mapeamentos de porta
"""
import http.client

_UPNP_PORT = 1900
_IFC_SERVICE = "urn:schemas-upnp-org:service:WANCommonInterfaceConfig:1"
_IFC_PATH = "/ifc"
_IPC_SERVICE = "urn:schemas-upnp-org:service:WANIPConnection:1"
_IPC_PATH = "/ipc"


def _soap_call(host: str, service_type: str, path: str, action: str, args: dict = None, timeout: int = 5) -> str:
    args_xml = ""
    if args:
        for k, v in args.items():
            args_xml += f"<{k}>{v}</{k}>"
    body = (
        '<?xml version="1.0"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        "<s:Body>"
        f'<u:{action} xmlns:u="{service_type}">{args_xml}</u:{action}>'
        "</s:Body></s:Envelope>"
    )
    headers = {
        "Content-Type": 'text/xml; charset="utf-8"',
        "SOAPAction": f'"{service_type}#{action}"',
    }
    conn = http.client.HTTPConnection(host, _UPNP_PORT, timeout=timeout)
    try:
        conn.request("POST", path, body=body.encode("utf-8"), headers=headers)
        resp = conn.getresponse()
        return resp.read().decode("utf-8", errors="replace")
    finally:
        conn.close()


def _extract_tag(xml_text: str, tag: str) -> str:
    start = xml_text.find(f"<{tag}>")
    end = xml_text.find(f"</{tag}>")
    if start < 0 or end < 0:
        raise ValueError(f"tag {tag} nao encontrada na resposta UPnP: {xml_text[:200]!r}")
    return xml_text[start + len(tag) + 2:end]


def get_wan_totals(host: str) -> dict:
    """Bytes enviados/recebidos acumulados pelo router desde o ultimo boot dele."""
    sent_xml = _soap_call(host, _IFC_SERVICE, _IFC_PATH, "GetTotalBytesSent")
    recv_xml = _soap_call(host, _IFC_SERVICE, _IFC_PATH, "GetTotalBytesReceived")
    return {
        "bytes_sent": int(_extract_tag(sent_xml, "NewTotalBytesSent")),
        "bytes_received": int(_extract_tag(recv_xml, "NewTotalBytesReceived")),
    }


def get_wan_ip_status(host: str) -> dict:
    """IP externo real e status da conexao WAN (via WANIPConnection)."""
    ip_xml = _soap_call(host, _IPC_SERVICE, _IPC_PATH, "GetExternalIPAddress")
    status_xml = _soap_call(host, _IPC_SERVICE, _IPC_PATH, "GetStatusInfo")
    return {
        "external_ip": _extract_tag(ip_xml, "NewExternalIPAddress"),
        "connection_status": _extract_tag(status_xml, "NewConnectionStatus"),
        "uptime_seconds": int(_extract_tag(status_xml, "NewUptime").rstrip("l")),
        "last_error": _extract_tag(status_xml, "NewLastConnectionError"),
    }
