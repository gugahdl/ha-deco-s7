"""
Cliente UPnP IGD do Deco (S7 e BE22).

O S7 usa caminhos fixos (/ifc, /ipc). O BE22 (miniupnpd) sorteia um prefixo a
cada boot (ex.: /yxann/ctl/CmnIfCfg -> /zxkvd/ctl/CmnIfCfg), entao os
controlURL sao descobertos por SSDP unicast + rootDesc.xml, com cache e
redescoberta quando o caminho deixa de valer.

Protocolo padrao (SOAP sobre HTTP, porta 1900) - NAO usa a sessao/criptografia
do painel vxWorks, entao nao compete com o app oficial nem com o resto do
addon pela sessao unica do router.

Servicos:
  WANCommonInterfaceConfig (/ifc) - totais de bytes da WAN (ui4, zera no reboot)
  WANIPConnection (/ipc)          - IP externo, status da conexao, mapeamentos de porta
"""
import http.client
import re
import socket
import threading
import urllib.parse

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


_IGD_ST = "urn:schemas-upnp-org:device:InternetGatewayDevice:1"
_paths: dict[str, dict[str, str]] = {}
# hosts cujo IGD e o miniupnpd (BE22): rotulos UPnP NORMAIS (received = download).
# O S7 inverte (sent = download). Medido ao vivo: BE22 15/12/2026 (80 MB baixados
# -> received +86 MB, sent +1,8 MB); S7 07/09/2026 (o contrario).
_miniupnpd: set[str] = set()
_paths_lock = threading.Lock()


def _discover_paths(host: str, timeout: float = 3.0) -> dict[str, str]:
    """{service_type: controlURL} via M-SEARCH unicast no host + rootDesc.xml."""
    msg = (
        "M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
        'MAN: "ssdp:discover"\r\nMX: 1\r\n'
        f"ST: {_IGD_ST}\r\n\r\n"
    ).encode()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(msg, (host, _UPNP_PORT))
        data, _ = sock.recvfrom(4096)
    finally:
        sock.close()
    if re.search(rb"(?im)^server:.*miniupnpd", data):
        _miniupnpd.add(host)
    match = re.search(rb"(?im)^location:\s*(\S+)", data)
    if not match:
        raise ValueError("resposta SSDP sem LOCATION")
    url = urllib.parse.urlparse(match.group(1).decode())
    conn = http.client.HTTPConnection(url.hostname or host, url.port or _UPNP_PORT, timeout=timeout)
    try:
        conn.request("GET", url.path or "/")
        xml = conn.getresponse().read().decode("utf-8", errors="replace")
    finally:
        conn.close()
    paths = {}
    for svc in re.findall(r"<service>(.*?)</service>", xml, re.S):
        st = re.search(r"<serviceType>([^<]+)</serviceType>", svc)
        cu = re.search(r"<controlURL>([^<]+)</controlURL>", svc)
        if st and cu:
            paths[st.group(1).strip()] = cu.group(1).strip()
    return paths


def _path_for(host: str, service_type: str, default: str, refresh: bool = False) -> str:
    with _paths_lock:
        if refresh or host not in _paths:
            try:
                _paths[host] = _discover_paths(host)
            except (OSError, ValueError):
                _paths[host] = {}  # sem SSDP: usa o caminho fixo do S7
        return _paths[host].get(service_type, default)


def _call(host: str, service_type: str, default_path: str, action: str) -> str:
    """SOAP com o controlURL descoberto; se falhar, redescobre uma vez (reboot)."""
    path = _path_for(host, service_type, default_path)
    try:
        xml = _soap_call(host, service_type, path, action)
        if "<s:Fault>" not in xml and "404" not in xml[:200]:
            return xml
    except OSError:
        pass
    path = _path_for(host, service_type, default_path, refresh=True)
    return _soap_call(host, service_type, path, action)


def _extract_tag(xml_text: str, tag: str) -> str:
    start = xml_text.find(f"<{tag}>")
    end = xml_text.find(f"</{tag}>")
    if start < 0 or end < 0:
        raise ValueError(f"tag {tag} nao encontrada na resposta UPnP: {xml_text[:200]!r}")
    return xml_text[start + len(tag) + 2:end]


def get_wan_totals(host: str) -> dict:
    """Bytes da WAN desde o ultimo boot do router, na convencao da integracao:
    `bytes_sent` = DOWNLOAD e `bytes_received` = UPLOAD (rotulo do S7, que inverte).
    No miniupnpd (BE22) os rotulos sao normais, entao aqui eles sao trocados."""
    sent_xml = _call(host, _IFC_SERVICE, _IFC_PATH, "GetTotalBytesSent")
    recv_xml = _call(host, _IFC_SERVICE, _IFC_PATH, "GetTotalBytesReceived")
    sent = int(_extract_tag(sent_xml, "NewTotalBytesSent"))
    recv = int(_extract_tag(recv_xml, "NewTotalBytesReceived"))
    if host in _miniupnpd:
        sent, recv = recv, sent
    return {"bytes_sent": sent, "bytes_received": recv}


def get_wan_ip_status(host: str) -> dict:
    """IP externo real e status da conexao WAN (via WANIPConnection)."""
    ip_xml = _call(host, _IPC_SERVICE, _IPC_PATH, "GetExternalIPAddress")
    status_xml = _call(host, _IPC_SERVICE, _IPC_PATH, "GetStatusInfo")
    return {
        "external_ip": _extract_tag(ip_xml, "NewExternalIPAddress"),
        "connection_status": _extract_tag(status_xml, "NewConnectionStatus"),
        "uptime_seconds": int(_extract_tag(status_xml, "NewUptime").rstrip("l")),
        "last_error": _extract_tag(status_xml, "NewLastConnectionError"),
    }
