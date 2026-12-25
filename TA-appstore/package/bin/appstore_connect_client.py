"""Small App Store Connect API client.

Only needs urllib3 and certifi (bundled) and cryptography (ships with Splunk).
"""

import base64
import gzip
import json
import os
import ssl
import tempfile
import time
import urllib.parse

import certifi
import urllib3

# Splunk's OpenSSL may lack the legacy provider, and cryptography then refuses to load.
# ES256 does not need it. Must be set before the import.
os.environ.setdefault("CRYPTOGRAPHY_OPENSSL_NO_LEGACY", "1")
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

BASE_URL = "https://api.appstoreconnect.apple.com"
TOKEN_LIFETIME = 15 * 60  # Apple rejects tokens that live longer than 20 minutes
MAX_RETRY_WAIT = 60


class AppStoreError(Exception):
    def __init__(self, message, status=None, code=None, detail=""):
        super().__init__(message)
        self.status = status
        self.code = code
        self.detail = detail


class AppStoreAuthError(AppStoreError):
    """The key was rejected; every other call would fail too."""


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def load_private_key(pem):
    """Load a .p8 key, also when the line breaks were lost while pasting it."""
    text = (pem or "").replace("\\n", "\n").strip()
    begin, end = "-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----"
    if begin in text and end in text:
        body = "".join(text.split(begin, 1)[1].split(end, 1)[0].split())
        lines = [body[i:i + 64] for i in range(0, len(body), 64)]
        text = "\n".join([begin] + lines + [end, ""])
    try:
        key = serialization.load_pem_private_key(text.encode("utf-8"), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise AppStoreAuthError("The private key is not a valid .p8 file") from None
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        raise AppStoreAuthError("The private key is not an App Store Connect (P-256) key")
    return key


def make_token(key, key_id, issuer_id, now=None):
    now = int(now if now is not None else time.time())
    header = {"alg": "ES256", "kid": key_id, "typ": "JWT"}
    claims = {"iss": issuer_id, "iat": now, "exp": now + TOKEN_LIFETIME, "aud": "appstoreconnect-v1"}
    signing_input = ".".join(
        _b64(json.dumps(part, separators=(",", ":")).encode("utf-8")) for part in (header, claims)
    )
    r, s = decode_dss_signature(key.sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256())))
    return signing_input + "." + _b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def make_pool(proxy_url=None, timeout=60):
    kwargs = {
        "ssl_context": ssl.create_default_context(cafile=certifi.where()),
        "timeout": urllib3.Timeout(connect=20, read=timeout),
    }
    if not proxy_url:
        return urllib3.PoolManager(**kwargs)
    if proxy_url.startswith("socks"):
        from urllib3.contrib.socks import SOCKSProxyManager

        return SOCKSProxyManager(proxy_url, **kwargs)
    parts = urllib.parse.urlsplit(proxy_url)
    if parts.username:
        auth = "{}:{}".format(
            urllib.parse.unquote(parts.username), urllib.parse.unquote(parts.password or "")
        )
        kwargs["proxy_headers"] = urllib3.make_headers(proxy_basic_auth=auth)
        proxy_url = "{}://{}".format(parts.scheme, parts.netloc.rpartition("@")[2])
    return urllib3.ProxyManager(proxy_url, **kwargs)


class AppStoreClient:
    def __init__(self, issuer_id, key_id, private_key, proxy_url=None, pool=None, sleep=time.sleep):
        self.issuer_id = issuer_id
        self.key_id = key_id
        self._key = load_private_key(private_key)
        self._pool = pool or make_pool(proxy_url)
        self._sleep = sleep
        self._token = None
        self._token_until = 0
        self.rate_limit = None

    def _bearer(self):
        if time.time() > self._token_until - 60:
            now = time.time()
            self._token = make_token(self._key, self.key_id, self.issuer_id, now)
            self._token_until = now + TOKEN_LIFETIME
        return "Bearer " + self._token

    # ------------------------------------------------------------- requests
    def _send(self, method, url, body=None, accept="application/json", auth=True, attempts=4, **kw):
        # Only idempotent calls are repeated after a server or network error.
        repeatable = method == "GET"
        for attempt in range(1, attempts + 1):
            headers = {"Accept": accept, "User-Agent": "TA-appstore"}
            if auth:
                headers["Authorization"] = self._bearer()
            if body is not None:
                headers["Content-Type"] = "application/json"
            try:
                resp = self._pool.request(
                    method, url, body=body, headers=headers, retries=False, redirect=False, **kw
                )
            except urllib3.exceptions.HTTPError as e:
                if repeatable and attempt < attempts:
                    self._sleep(2 ** attempt)
                    continue
                raise AppStoreError("Connection failed: {}".format(type(e).__name__)) from e
            self.rate_limit = resp.headers.get("X-Rate-Limit") or self.rate_limit
            retry = resp.status == 429 or (resp.status >= 500 and repeatable)
            if not retry or attempt == attempts:
                return resp
            try:
                wait = float(resp.headers.get("Retry-After", ""))
            except ValueError:
                wait = 2 ** attempt
            resp.release_conn()
            self._sleep(min(max(wait, 1), MAX_RETRY_WAIT))

    @staticmethod
    def _raise(resp):
        code = detail = ""
        try:
            err = json.loads(resp.data)["errors"][0]
            code, detail = err.get("code", ""), err.get("detail") or err.get("title", "")
        except (ValueError, KeyError, IndexError, TypeError):
            pass
        cls = AppStoreAuthError if resp.status == 401 else AppStoreError
        raise cls(
            "HTTP {} {} {}".format(resp.status, code, detail).strip(), resp.status, code, detail
        )

    def get(self, path, params=None):
        url = path if path.startswith("https://") else BASE_URL + path
        if not url.startswith(BASE_URL + "/"):
            raise AppStoreError("Refusing to send the token to another host")
        if params:
            url += "?" + urllib.parse.urlencode(params)
        resp = self._send("GET", url)
        if resp.status != 200:
            self._raise(resp)
        return json.loads(resp.data)

    def post(self, path, payload):
        resp = self._send("POST", BASE_URL + path, body=json.dumps(payload).encode("utf-8"))
        if resp.status not in (200, 201):
            self._raise(resp)
        return json.loads(resp.data)

    def pages(self, path, params=None):
        """Yield every page of a list endpoint."""
        while path:
            page = self.get(path, params)
            yield page
            path, params = (page.get("links") or {}).get("next"), None

    def items(self, path, params=None):
        for page in self.pages(path, params):
            yield from page.get("data") or []

    # -------------------------------------------------------------- reports
    def sales_report(self, vendor_number, report_type, sub_type, version, day):
        """Return the report as text. Raises AppStoreError with status 404 if there is none."""
        query = urllib.parse.urlencode({
            "filter[vendorNumber]": vendor_number,
            "filter[reportType]": report_type,
            "filter[reportSubType]": sub_type,
            "filter[frequency]": "DAILY",
            "filter[reportDate]": day,
            "filter[version]": version,
        })
        resp = self._send("GET", BASE_URL + "/v1/salesReports?" + query, accept="application/a-gzip")
        if resp.status != 200:
            self._raise(resp)
        try:
            return gzip.decompress(resp.data).decode("utf-8")
        except (OSError, EOFError) as e:
            raise AppStoreError("Damaged sales report for {}".format(day)) from e

    def download_segment(self, url):
        """Download a gzip file from Apple's pre-signed URL, without the API token."""
        if not url.startswith("https://"):
            raise AppStoreError("Report segment is not served over https")
        resp = self._send("GET", url, accept="*/*", auth=False, preload_content=False)
        try:
            if resp.status != 200:
                raise AppStoreError("Report segment download: HTTP {}".format(resp.status), resp.status)
            out = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
            for chunk in resp.stream(256 * 1024, decode_content=False):
                out.write(chunk)
        except urllib3.exceptions.HTTPError as e:
            raise AppStoreError("Report segment download failed: {}".format(type(e).__name__)) from e
        finally:
            resp.release_conn()
        # Read the file once so a damaged download is found before any event is written.
        try:
            out.seek(0)
            with gzip.GzipFile(fileobj=out, mode="rb") as z:
                while z.read(1024 * 1024):
                    pass
        except (OSError, EOFError) as e:
            raise AppStoreError("Damaged report segment") from e
        out.seek(0)
        return out
