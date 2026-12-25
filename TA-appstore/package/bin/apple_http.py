"""HTTP, signing and error handling shared by the App Store Connect and Apple Ads clients.

Only needs urllib3 and certifi (bundled) and cryptography (ships with Splunk).
"""

import base64
import json
import os
import re
import ssl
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

MAX_RETRY_WAIT = 60


class AppleError(Exception):
    def __init__(self, message, status=None, code=None, detail=""):
        super().__init__(message)
        self.status = status
        self.code = code
        self.detail = detail


class AppleAuthError(AppleError):
    """The key was rejected; every other call would fail too."""


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def load_private_key(pem):
    """Load a P-256 key (PKCS#8 or SEC1), also when its line breaks were lost while pasting."""
    text = (pem or "").replace("\\n", "\n")
    match = re.search(r"-----BEGIN ((?:EC )?PRIVATE KEY)-----(.+?)-----END \1-----", text, re.S)
    try:
        if not match:
            raise ValueError
        body = "".join(match.group(2).split())
        lines = [body[i:i + 64] for i in range(0, len(body), 64)]
        text = "\n".join(["-----BEGIN {}-----".format(match.group(1))] + lines
                         + ["-----END {}-----".format(match.group(1)), ""])
        key = serialization.load_pem_private_key(text.encode("utf-8"), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise AppleAuthError("The private key file is not valid") from None
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        raise AppleAuthError("The private key is not a P-256 key")
    return key


def sign_jwt(key, key_id, claims):
    header = {"alg": "ES256", "kid": key_id, "typ": "JWT"}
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


class AppleClient:
    """Shared request handling. Subclasses provide _bearer()."""

    def __init__(self, private_key, proxy_url=None, pool=None, sleep=time.sleep):
        self._key = load_private_key(private_key)
        self._pool = pool or make_pool(proxy_url)
        self._sleep = sleep
        self.rate_limit = None

    def _bearer(self):
        raise NotImplementedError

    # ------------------------------------------------------------- requests
    def _send(self, method, url, body=None, accept="application/json", auth=True, attempts=4,
              repeatable=None, extra_headers=None, **kw):
        # Calls that change something are not repeated after a server or network error.
        if repeatable is None:
            repeatable = method == "GET"
        for attempt in range(1, attempts + 1):
            headers = {"Accept": accept, "User-Agent": "TA-appstore"}
            if auth:
                headers["Authorization"] = self._bearer()
            if body is not None:
                headers["Content-Type"] = "application/json"
            headers.update(extra_headers or {})
            try:
                resp = self._pool.request(
                    method, url, body=body, headers=headers, retries=False, redirect=False, **kw
                )
            except urllib3.exceptions.HTTPError as e:
                if repeatable and attempt < attempts:
                    self._sleep(2 ** attempt)
                    continue
                raise AppleError("Connection failed: {}".format(type(e).__name__)) from e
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
