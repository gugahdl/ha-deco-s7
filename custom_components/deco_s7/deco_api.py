"""
Cliente Python para o TP-Link Deco S7.

Protocolo vxWorks descoberto via engenharia reversa do JS:
  1. POST /?code=7&asyn=0          (vazio)  -> challenge (e[3], e[4])
  2. id = su_encrypt(e[3], MD5(pwd), e[4])
  3. POST /?code=16&asyn=0         body="enable"
  4. POST /?code=16&asyn=0         body="get"  -> RSA key (ee, nn, seq)
  5. POST /?code=7&asyn=0&id=<id>  body=RSA_encrypt(pwd)     -> 00000
  6. POST /?code=16&asyn=0&id=<id> body="set "+RSA_encrypt("k=<key>&i=<iv>")
  7. API: POST /admin/<ep>?form=<f>&id=<id>
         body = "sign=<RSA(k&i&s<len>)>&data=<AES(json)>"
         resp = AES-decrypted JSON

Restricoes do router:
  - Apenas UMA sessao ativa por vez
  - Bloqueia 30 s apos senha errada
  - O id NAO pode ser URL-encoded nem validado na URL (usa socket puro, nem
    requests nem http.client - o session_id as vezes tem char de controle)
"""

import base64
import hashlib
import json
import logging
import random
import socket
import threading

from Crypto.Cipher import AES, PKCS1_v1_5
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import pad, unpad

log = logging.getLogger(__name__)

# Endpoints que já geraram aviso de error_code (avisa uma vez só por endpoint).
_WARNED_ENDPOINTS: set[str] = set()

_SU_ALPHABET = (
    "yLwVl0zKqws7LgKPRQ84Mdt708T1qQ3Ha7xv3H7NyU84p21BriUWBU43odz3iP4rBL3cD02"
    "KZciXTysVXiV8ngg6vL48rPJyAUw0HurW20xqxv9aYb4M9wK1Ae0wlro510qXeU07kV57fQ"
    "Mc8L6aLgMLwygtc0F10a0Dg70TOoouyFhdysuRMO51yY5ZlOZZLEal1h0t9YQW0Ko7oBwmC"
    "AHoic4HYbUyVeU3sfQ1xtXcPcf1aT303wAQhv66qzW"
)
_SU_DEFAULT_KEY = "RDpbLfCPsJZ7fiv"

_HTTP_HEADERS = {
    "Content-Type": "text/plain;charset=UTF-8",
    "Accept": "text/plain, */*; q=0.01",
    "X-Requested-With": "XMLHttpRequest",
}


class DecoAuthError(Exception):
    pass


def _su_encrypt(data: str, key: str = _SU_DEFAULT_KEY, salt: str = None) -> str:
    """XOR cipher de encrypt.js – calcula o session id."""
    alphabet = salt if salt else _SU_ALPHABET
    h, a, u = len(data), len(key), len(alphabet)
    result = []
    for c in range(max(h, a)):
        s = n = 187
        if c >= h:
            n = ord(key[c])
        elif c >= a:
            s = ord(data[c])
        else:
            s, n = ord(data[c]), ord(key[c])
        result.append(alphabet[(s ^ n) % u])
    return "".join(result)


class DecoSession:
    """Gerencia UMA sessao autenticada com o router Deco S7."""

    def __init__(self, host: str, password: str, timeout: int = 10):
        self.host = host
        self.password = password
        self.timeout = timeout
        self._lock = threading.Lock()
        self._aes_key = ""
        self._aes_iv = ""
        self._rsa_key = None
        self._nn_len = 0
        self._seq = "0"
        self._session_id = ""
        self._logged_in = False

    # --- transporte HTTP (sem URL-encoding, sem validacao de path) ---

    def _post(self, path: str, body: str) -> str:
        """POST via socket puro — bypassa a validacao de URL do http.client
        (Python 3.13 rejeita caracteres de controle no path, mas o router nao
        se importa; o session_id as vezes contem esses caracteres)."""
        body_bytes = body.encode("utf-8") if body else b""
        hdrs = dict(_HTTP_HEADERS)
        hdrs["Host"] = self.host
        hdrs["Referer"] = f"http://{self.host}/"
        hdrs["Content-Length"] = str(len(body_bytes))
        hdrs["Connection"] = "close"

        header_lines = "".join(f"{k}: {v}\r\n" for k, v in hdrs.items())
        # path vai cru (latin-1) no request line - sem qualquer sanitizacao
        request = f"POST {path} HTTP/1.1\r\n{header_lines}\r\n".encode("latin-1") + body_bytes

        sock = socket.create_connection((self.host, 80), timeout=self.timeout)
        try:
            sock.sendall(request)
            raw = b""
            sock.settimeout(self.timeout)
            try:
                while True:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    raw += chunk
            except socket.timeout:
                pass
        finally:
            sock.close()

        if b"\r\n\r\n" not in raw:
            raise DecoAuthError(f"resposta HTTP incompleta de {path.split('?')[0]}")
        header_part, _, body_part = raw.partition(b"\r\n\r\n")
        status_line = header_part.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
        log.debug("POST %s -> %s (%d bytes)", path.split("?")[0], status_line, len(body_part))

        # resposta pode vir chunked (Transfer-Encoding: chunked)
        if b"transfer-encoding: chunked" in header_part.lower():
            body_part = self._dechunk(body_part)

        return body_part.decode("utf-8", errors="replace")

    @staticmethod
    def _dechunk(data: bytes) -> bytes:
        out = b""
        while data:
            line_end = data.find(b"\r\n")
            if line_end < 0:
                break
            size_str = data[:line_end].split(b";")[0].strip()
            try:
                size = int(size_str, 16)
            except ValueError:
                break
            if size == 0:
                break
            chunk_start = line_end + 2
            out += data[chunk_start:chunk_start + size]
            data = data[chunk_start + size + 2:]
        return out

    def _post_id(self, path: str, body: str) -> str:
        """POST com &id=<session_id> (sem encoding)."""
        return self._post(f"{path}&id={self._session_id}", body)

    def _get(self, path: str) -> str:
        """GET cru (mesmo transporte do _post, sem body) — p/ /syslog.txt."""
        hdrs = dict(_HTTP_HEADERS)
        hdrs["Host"] = self.host
        hdrs["Referer"] = f"http://{self.host}/"
        hdrs["Connection"] = "close"
        header_lines = "".join(f"{k}: {v}\r\n" for k, v in hdrs.items())
        request = f"GET {path} HTTP/1.1\r\n{header_lines}\r\n".encode("latin-1")

        sock = socket.create_connection((self.host, 80), timeout=self.timeout)
        try:
            sock.sendall(request)
            raw = b""
            sock.settimeout(self.timeout)
            try:
                while True:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    raw += chunk
            except socket.timeout:
                pass
        finally:
            sock.close()

        if b"\r\n\r\n" not in raw:
            raise DecoAuthError("resposta HTTP incompleta em GET")
        header_part, _, body_part = raw.partition(b"\r\n\r\n")
        if b"transfer-encoding: chunked" in header_part.lower():
            body_part = self._dechunk(body_part)
        return body_part.decode("utf-8", errors="replace")

    def get_syslog(self) -> str:
        """Baixa o syslog LOCAL do no (texto puro). Reusa a sessao logada — no
        master, chamar com a sessao da integracao (login novo tomaria bloqueio de
        30s). Nos slaves, logar direto no IP do no."""
        self.ensure_logged_in()
        path = f"/syslog.txt?code=0&asyn=0&disposition=1&id={self._session_id}"
        return self._get(path)

    # --- RSA ---

    def _rsa_encrypt(self, text: str) -> str:
        """RSA-PKCS1v15 em chunks de 53 chars, saida hex zero-padded."""
        cipher = PKCS1_v1_5.new(self._rsa_key)
        parts = []
        for i in range(0, len(text), 53):
            chunk = text[i:i + 53]
            ct = cipher.encrypt(chunk.encode("ascii")).hex().zfill(self._nn_len)
            parts.append(ct)
        return "".join(parts)

    # --- AES ---

    @staticmethod
    def _gen_key() -> str:
        return "".join(str(random.randint(0, 9)) for _ in range(16))

    def _aes_encrypt(self, plaintext: str) -> str:
        k = self._aes_key.encode()
        iv = self._aes_iv.encode()
        ct = AES.new(k, AES.MODE_CBC, iv).encrypt(pad(plaintext.encode(), 16))
        return base64.b64encode(ct).decode("ascii")

    def _aes_decrypt(self, data_b64: str) -> str:
        k = self._aes_key.encode()
        iv = self._aes_iv.encode()
        ct = base64.b64decode(data_b64)
        pt = AES.new(k, AES.MODE_CBC, iv).decrypt(ct)
        return unpad(pt, 16).decode("utf-8")

    # --- corpo das API calls ---

    def _build_body(self, payload_json: str) -> str:
        data_enc = self._aes_encrypt(payload_json)
        # JS: this.seq = parseInt(seq)  => integer; n = t.length (base64 AES len)
        # this.seq + n => INTEGER ADDITION, not string concat!
        seq_n = int(self._seq) + len(data_enc)
        sign = self._rsa_encrypt(f"k={self._aes_key}&i={self._aes_iv}&s={seq_n}")
        return f"sign={sign}&data={data_enc}"

    def _api(self, endpoint: str, payload: dict) -> dict:
        body = self._build_body(json.dumps(payload, separators=(",", ":")))
        raw = self._post_id(f"/admin/{endpoint}", body)
        if not raw:
            raise DecoAuthError(f"resposta vazia de {endpoint}")
        if raw[:5].isdigit():
            raise DecoAuthError(f"sessao invalida em {endpoint}: {raw[:40]}")
        resp = json.loads(self._aes_decrypt(raw))
        if (
            isinstance(resp, dict)
            and resp.get("error_code", 0) != 0
            and endpoint not in _WARNED_ENDPOINTS
        ):
            _WARNED_ENDPOINTS.add(endpoint)
            log.warning(
                "deco_s7: %s respondeu error_code=%s para operation=%s; resposta=%s",
                endpoint,
                resp.get("error_code"),
                payload.get("operation"),
                str(resp)[:300],
            )
        return resp

    # --- login ---

    def login(self) -> None:
        """Protocolo completo de autenticacao vxWorks."""
        with self._lock:
            self._logged_in = False

            # 1) Challenge
            raw = self._post("/?code=7&asyn=0", "")
            lines = [l for l in raw.replace("\r\n", "\n").split("\n") if l]
            if len(lines) < 5:
                raise DecoAuthError(f"challenge invalido ({len(lines)} linhas): {raw!r}")
            e3, e4 = lines[3], lines[4]
            md5_pwd = hashlib.md5(self.password.encode()).hexdigest()
            self._session_id = _su_encrypt(e3, md5_pwd, e4)
            log.debug("session_id=%s", self._session_id)

            # 2) enableGDPR
            raw = self._post("/?code=16&asyn=0", "enable")
            if not raw.startswith("00000"):
                raise DecoAuthError(f"enableGDPR falhou: {raw!r}")

            # 3) getGDPRKey -> RSA key
            raw = self._post("/?code=16&asyn=0", "get")
            parts = [p for p in raw.replace("\r\n", "\n").split("\n") if p]
            if not parts or parts[0] != "00000" or len(parts) < 4:
                raise DecoAuthError(f"getGDPRKey falhou: {raw!r}")
            ee_hex, nn_hex, self._seq = parts[1], parts[2], parts[3]
            self._nn_len = len(nn_hex)
            self._rsa_key = RSA.construct((int(nn_hex, 16), int(ee_hex, 16)))
            log.debug("RSA n=%d bits seq=%s", self._rsa_key.n.bit_length(), self._seq)

            self._aes_key = self._gen_key()
            self._aes_iv = self._gen_key()

            # 4) Login com senha RSA-encriptada
            enc_pwd = (
                PKCS1_v1_5.new(self._rsa_key)
                .encrypt(self.password.encode("ascii"))
                .hex()
                .zfill(self._nn_len)
            )
            raw = self._post_id("/?code=7&asyn=0", enc_pwd)
            if not raw.startswith("00000"):
                raise DecoAuthError(f"senha rejeitada (bloqueado 30s?): {raw!r}")

            # 5) Registra AES key no router
            aes_blob = self._rsa_encrypt(f"k={self._aes_key}&i={self._aes_iv}")
            raw = self._post_id("/?code=16&asyn=0", f"set {aes_blob}")
            if not raw.startswith("00000"):
                raise DecoAuthError(f"setGDPRKey falhou: {raw!r}")

            self._logged_in = True
            log.info("Login OK no Deco S7 (%s)", self.host)

    def ensure_logged_in(self) -> None:
        if not self._logged_in:
            self.login()

    def logout(self) -> None:
        self._logged_in = False

    # --- API publica ---

    def get_device_list(self) -> list:
        resp = self._api("device?form=device_list", {"operation": "read"})
        if resp.get("error_code", -1) != 0:
            raise DecoAuthError(f"device_list: {resp}")
        return resp.get("result", {}).get("device_list", [])

    def get_client_list(self) -> list:
        # device_mac="default" (descoberto no proprio JS do app: mapClients/models.js)
        # retorna TODOS os clientes conhecidos (nao so os associados a um no) COM down_speed/up_speed,
        # numa unica chamada - mais leve que consultar no a no
        resp = self._api("client?form=client_list", {"operation": "read", "params": {"device_mac": "default"}})
        if resp.get("error_code", -1) != 0:
            raise DecoAuthError(f"client_list: {resp}")
        return resp.get("result", {}).get("client_list", [])

    def reboot(self, device_macs: list) -> None:
        """Reinicia um ou mais nos Deco. ATENCAO: derruba a internet da casa por 1-2 min."""
        resp = self._api("device?form=system", {
            "operation": "reboot",
            "params": {"mac_list": [{"mac": mac} for mac in device_macs]},
        })
        if resp.get("error_code", -1) != 0:
            raise DecoAuthError(f"reboot: {resp}")

    def get_wan_status(self) -> dict:
        resp = self._api("network?form=internet", {"operation": "read"})
        return resp.get("result", {})

    def get_performance(self) -> dict:
        try:
            resp = self._api("network?form=performance", {"operation": "read"})
            return resp.get("result", {})
        except Exception:
            return {}

    # --- reads adicionais (confirmados ao vivo no 1.6.3, ainda nao no addon) ---

    def get_firmware_status(self) -> dict:
        """cloud?form=firmware_status - versao atual + update disponivel.

        NAO usar no poll: o Deco responde error_code=0, mas toda chamada (read,
        read+params) grava "httpRequestOperationCmp params->valuestring match
        check Error!" no syslog; load/get derrubam a conexao. Testado 04/12/2026.
        """
        resp = self._api("cloud?form=firmware_status", {"operation": "read"})
        return resp.get("result", {})

    def get_wlan(self) -> dict:
        """wireless?form=wlan - SSID/banda/canal/on-off (leitura)."""
        resp = self._api("wireless?form=wlan", {"operation": "read"})
        return resp.get("result", {})

    def get_wan_ipv4(self) -> dict:
        """network?form=wan_ipv4 - WAN IPv4 nativa (IP externo sem depender do UPnP)."""
        resp = self._api("network?form=wan_ipv4", {"operation": "read"})
        return resp.get("result", {})


# --- helpers exportados ---

def decode_client_name(name_b64: str) -> str:
    try:
        return base64.b64decode(name_b64).decode("utf-8")
    except Exception:
        return name_b64


def format_mac(mac: str) -> str:
    return mac.upper().replace(":", "-")
