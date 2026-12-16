"""
Cliente Python para o TP-Link Deco (S7 e modelos com LuCI, como o BE22).

`DecoSession` detecta o protocolo no primeiro login:
  - LuCI (BE22, XE75, X50...): /cgi-bin/luci/;stok=/login?form=keys|auth|login
    com RSA+AES e corpo `application/json` (ver `_LuciSession`).
  - vxWorks legado (S7), descrito abaixo (ver `_LegacySession`).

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
import urllib.parse

import requests
import urllib3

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


class _LegacySession:
    """Gerencia UMA sessao autenticada com o router Deco S7 (vxWorks)."""

    protocol = "legacy"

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
            log.info("Login OK no Deco (vxWorks, %s)", self.host)

    def ensure_logged_in(self) -> None:
        if not self._logged_in:
            self.login()

    def logout(self) -> None:
        self._logged_in = False

_LUCI_PREFIX = "/cgi-bin/luci/;stok="
_LUCI_LOG_LEVEL_ALL = 8  # "sem filtro" no log_export do LuCI


class _LuciSession:
    """Sessao LuCI (Deco com Linux: BE22, XE75, X50...).

    Validado ao vivo no BE22 V1 fw 1.3.5 (15/12/2026):
      1. POST login?form=keys  {"operation":"read"} -> result.password = [n, e]
      2. POST login?form=auth  {"operation":"read"} -> result.key = [n, e], seq
      3. POST login?form=login sign+data({"params":{"password":RSA(pwd)},
         "operation":"login"}) -> result.stok + cookie sysauth
      4. API: POST /cgi-bin/luci/;stok=<stok>/admin/<ep>?form=<f>, mesmo sign+data.
    sign = RSA_auth("k=<aes>&i=<iv>&h=md5(admin+senha)&s=<seq+len(data)>").
    O corpo PRECISA ir com Content-Type application/json; como formulario o
    router responde "no such callback". Uma sessao de dono por vez.
    """

    protocol = "luci"

    def __init__(self, host: str, password: str, timeout: int = 10):
        self.host = host
        self.password = password
        self.timeout = timeout
        self._lock = threading.Lock()
        self._base = f"http://{host}"
        self._http = requests.Session()
        self._http.verify = False  # https do Deco usa certificado autoassinado
        self._aes_key = ""
        self._aes_iv = ""
        self._sign_key = None
        self._seq = 0
        self._hash = hashlib.md5(f"admin{password}".encode()).hexdigest()
        self._stok = ""
        self._logged_in = False

    # --- cripto ---

    @staticmethod
    def _rsa(n: int, e: int, text: bytes) -> str:
        key = RSA.construct((n, e))
        cipher = PKCS1_v1_5.new(key)
        block = key.n.bit_length() // 8 - 11
        return "".join(
            cipher.encrypt(text[i:i + block]).hex() for i in range(0, len(text), block)
        )

    def _aes_encrypt(self, plaintext: str) -> str:
        ct = AES.new(self._aes_key.encode(), AES.MODE_CBC, self._aes_iv.encode()).encrypt(
            pad(plaintext.encode(), 16)
        )
        return base64.b64encode(ct).decode("ascii")

    def _aes_decrypt(self, data_b64: str) -> str:
        pt = AES.new(self._aes_key.encode(), AES.MODE_CBC, self._aes_iv.encode()).decrypt(
            base64.b64decode(data_b64)
        )
        return unpad(pt, 16).decode("utf-8")

    def _body(self, payload: dict) -> str:
        data = self._aes_encrypt(json.dumps(payload, separators=(",", ":")))
        sign_text = (
            f"k={self._aes_key}&i={self._aes_iv}&h={self._hash}&s={self._seq + len(data)}"
        )
        sign = self._rsa(*self._sign_key, sign_text.encode())
        return f"sign={sign}&data={urllib.parse.quote_plus(data)}"

    # --- transporte ---

    def _post(self, path: str, body: str) -> requests.Response:
        with warnings_off():
            return self._http.post(
                f"{self._base}{path}",
                data=body,
                headers={"Content-Type": "application/json"},
                timeout=self.timeout,
            )

    def _post_plain(self, path: str) -> dict:
        resp = self._post(path, json.dumps({"operation": "read"}))
        try:
            return resp.json()
        except ValueError as exc:
            raise DecoAuthError(f"{path}: resposta nao-JSON (HTTP {resp.status_code})") from exc

    def _decrypt_response(self, resp: requests.Response, what: str) -> dict:
        try:
            outer = resp.json()
        except ValueError as exc:
            raise DecoAuthError(f"{what}: resposta nao-JSON (HTTP {resp.status_code})") from exc
        data = outer.get("data") if isinstance(outer, dict) else None
        if not data:
            # sessao expirada costuma vir como {"data":""} ou errorcode "timeout"
            raise DecoAuthError(f"{what}: resposta sem dados: {str(outer)[:120]}")
        return json.loads(self._aes_decrypt(data))

    # --- login ---

    def login(self) -> None:
        with self._lock:
            self._logged_in = False
            self._stok = ""
            self._http.cookies.clear()
            keys = self._post_plain(f"{_LUCI_PREFIX}/login?form=keys")
            pn, pe = (int(x, 16) for x in keys["result"]["password"])
            auth = self._post_plain(f"{_LUCI_PREFIX}/login?form=auth")
            self._sign_key = tuple(int(x, 16) for x in auth["result"]["key"])
            self._seq = int(auth["result"]["seq"])
            self._aes_key = "".join(str(random.randint(1, 9)) for _ in range(16))
            self._aes_iv = "".join(str(random.randint(1, 9)) for _ in range(16))
            body = self._body(
                {
                    "params": {"password": self._rsa(pn, pe, self.password.encode())},
                    "operation": "login",
                }
            )
            resp = self._post(f"{_LUCI_PREFIX}/login?form=login", body)
            if resp.status_code == 403:
                raise DecoAuthError("login recusado (HTTP 403): outra sessao de dono aberta?")
            result = self._decrypt_response(resp, "login")
            code = result.get("error_code")
            if code == -5002:
                attempts = (result.get("result") or {}).get("attemptsAllowed", "?")
                raise DecoAuthError(f"senha rejeitada (tentativas restantes: {attempts})")
            if code != 0 or not (result.get("result") or {}).get("stok"):
                raise DecoAuthError(f"login falhou: {str(result)[:200]}")
            if "sysauth" not in self._http.cookies:
                raise DecoAuthError("login sem cookie sysauth")
            self._stok = result["result"]["stok"]
            self._logged_in = True
            log.info("Login OK no Deco (LuCI, %s)", self.host)

    def ensure_logged_in(self) -> None:
        if not self._logged_in:
            self.login()

    def logout(self) -> None:
        """Encerra a sessao no router (best-effort) para liberar o login de dono."""
        if self._logged_in:
            try:
                self._api("system?form=logout", {"operation": "logout"})
            except Exception:  # noqa: BLE001
                pass
        self._logged_in = False
        self._stok = ""

    # --- API ---

    def _api(self, endpoint: str, payload: dict) -> dict:
        if not self._stok:
            raise DecoAuthError(f"sem sessao para {endpoint}")
        resp = self._post(f"{_LUCI_PREFIX}{self._stok}/admin/{endpoint}", self._body(payload))
        if resp.status_code in (401, 403):
            self._logged_in = False
            raise DecoAuthError(f"{endpoint}: HTTP {resp.status_code}")
        result = self._decrypt_response(resp, endpoint)
        code = result.get("error_code", result.get("errorcode", 0))
        if code in (-5002, "timeout", -5001):
            self._logged_in = False
            raise DecoAuthError(f"sessao expirada em {endpoint} ({code})")
        if code not in (0, "", None) and endpoint not in _WARNED_ENDPOINTS:
            _WARNED_ENDPOINTS.add(endpoint)
            log.warning(
                "deco_s7: %s respondeu error_code=%s para operation=%s; resposta=%s",
                endpoint, code, payload.get("operation"), str(result)[:300],
            )
        return result

    def get_syslog(self) -> str:
        """Log do no pelo 'Salvar log' do painel: build (cifrado) + save_log (texto)."""
        self.ensure_logged_in()
        self._api("log_export?form=feedback_log",
                  {"operation": "build", "params": {"level": _LUCI_LOG_LEVEL_ALL}})
        with warnings_off():
            resp = self._http.post(
                f"{self._base}{_LUCI_PREFIX}{self._stok}/admin/log_export",
                params={"form": "save_log"},
                files={"operation": (None, "save")},
                timeout=max(self.timeout, 30),
            )
        body = resp.content
        if body[:2] == b"\x1f\x8b":
            import gzip
            body = gzip.decompress(body)
        if body[:1] == b"{":
            raise DecoAuthError(f"save_log: {body[:120]!r}")
        if len(body) > 262 and body[257:262] == b"ustar":
            import io
            import tarfile
            with tarfile.open(fileobj=io.BytesIO(body)) as tar:
                body = b"\n".join(
                    tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()
                )
        return body.decode("utf-8", errors="replace")


class warnings_off:
    """Silencia o aviso de certificado autoassinado so durante a chamada."""

    def __enter__(self):
        import warnings
        self._ctx = warnings.catch_warnings()
        self._ctx.__enter__()
        warnings.simplefilter("ignore", urllib3.exceptions.InsecureRequestWarning)

    def __exit__(self, *exc):
        return self._ctx.__exit__(*exc)


def detect_protocol(host: str, timeout: int = 10) -> str:
    """'luci' se o host responde ao login LuCI (form=keys), senao 'legacy' (S7)."""
    try:
        with warnings_off():
            resp = requests.post(
                f"http://{host}{_LUCI_PREFIX}/login?form=keys",
                data=json.dumps({"operation": "read"}),
                headers={"Content-Type": "application/json"},
                timeout=timeout,
                verify=False,
            )
        if resp.status_code == 200 and resp.json().get("result", {}).get("password"):
            return "luci"
    except (requests.RequestException, ValueError, AttributeError):
        pass
    return "legacy"


class DecoSession:
    """Sessao com o Deco principal; escolhe LuCI ou vxWorks no primeiro login.

    Mantem a interface antiga (login/ensure_logged_in/logout/get_*), entao o
    resto da integracao nao precisa saber qual protocolo esta em uso.
    """

    def __init__(self, host: str, password: str, timeout: int = 10):
        self.host = host
        self.password = password
        self.timeout = timeout
        self._impl: _LuciSession | _LegacySession | None = None

    @property
    def protocol(self) -> str | None:
        return self._impl.protocol if self._impl else None

    def _ensure_impl(self):
        if self._impl is None:
            proto = detect_protocol(self.host, self.timeout)
            cls = _LuciSession if proto == "luci" else _LegacySession
            self._impl = cls(self.host, self.password, self.timeout)
            log.debug("Deco %s: protocolo %s", self.host, proto)
        return self._impl

    def login(self) -> None:
        self._ensure_impl().login()

    def ensure_logged_in(self) -> None:
        self._ensure_impl().ensure_logged_in()

    def logout(self) -> None:
        if self._impl is not None:
            self._impl.logout()

    def _api(self, endpoint: str, payload: dict) -> dict:
        return self._ensure_impl()._api(endpoint, payload)

    def get_syslog(self) -> str:
        return self._ensure_impl().get_syslog()

    # --- API publica (igual nos dois protocolos) ---

    def get_device_list(self) -> list:
        resp = self._api("device?form=device_list", {"operation": "read"})
        if resp.get("error_code", -1) != 0:
            raise DecoAuthError(f"device_list: {resp}")
        return resp.get("result", {}).get("device_list", [])

    def get_client_list(self, device_mac: str = "default") -> list:
        # device_mac="default" retorna TODOS os clientes (com down/up_speed) numa
        # chamada so; um MAC de no retorna so os clientes daquele no.
        resp = self._api(
            "client?form=client_list",
            {"operation": "read", "params": {"device_mac": device_mac}},
        )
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
        return self._api("network?form=internet", {"operation": "read"}).get("result", {})

    def get_performance(self) -> dict:
        try:
            return self._api("network?form=performance", {"operation": "read"}).get("result", {})
        except DecoAuthError:
            raise
        except Exception:  # noqa: BLE001
            return {}

    def get_firmware_status(self) -> dict:
        """cloud?form=firmware_status. NAO usar no poll no S7 (suja o syslog)."""
        return self._api("cloud?form=firmware_status", {"operation": "read"}).get("result", {})

    def get_wlan(self) -> dict:
        """wireless?form=wlan - SSID/banda/canal/on-off (leitura). Traz senhas!"""
        return self._api("wireless?form=wlan", {"operation": "read"}).get("result", {})

    def get_wan_ipv4(self) -> dict:
        """network?form=wan_ipv4 - WAN IPv4 nativa (IP externo sem depender do UPnP)."""
        return self._api("network?form=wan_ipv4", {"operation": "read"}).get("result", {})

    def get_mode(self) -> dict:
        """device?form=mode - sysmode (Router/AP) e regiao. So LuCI."""
        return self._api("device?form=mode", {"operation": "read"}).get("result", {})


# --- helpers exportados ---

def decode_client_name(name_b64: str) -> str:
    try:
        return base64.b64decode(name_b64).decode("utf-8")
    except Exception:
        return name_b64


def format_mac(mac: str) -> str:
    return mac.upper().replace(":", "-")
