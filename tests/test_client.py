import base64
import gzip
import json

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

import apple_http as h
import appstore_connect_client as c


def pem(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()


KEY = ec.generate_private_key(ec.SECP256R1())


class Resp:
    def __init__(self, status=200, body=b"", headers=None):
        self.status, self.headers = status, headers or {}
        self.data = body if isinstance(body, bytes) else json.dumps(body).encode()

    def stream(self, n, decode_content):
        yield self.data

    def release_conn(self):
        pass


class Pool:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def client(*responses):
    waits = []
    cl = c.AppStoreClient("iss", "KID", pem(KEY), pool=Pool(*responses), sleep=waits.append)
    cl.waits = waits
    return cl


def unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def test_token_is_valid_es256():
    head, body, sig = c.make_token(KEY, "KID", "iss", 1000).split(".")
    assert json.loads(unb64(head)) == {"alg": "ES256", "kid": "KID", "typ": "JWT"}
    claims = json.loads(unb64(body))
    assert claims["aud"] == "appstoreconnect-v1" and claims["exp"] - claims["iat"] <= 1200
    raw = unb64(sig)
    assert len(raw) == 64
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    KEY.public_key().verify(der, (head + "." + body).encode(), ec.ECDSA(hashes.SHA256()))
    with pytest.raises(InvalidSignature):
        KEY.public_key().verify(der, b"other", ec.ECDSA(hashes.SHA256()))


def test_key_without_line_breaks_loads():
    assert h.load_private_key(pem(KEY).replace("\n", " "))


@pytest.mark.parametrize("bad", ["", "hello", None, pem(rsa.generate_private_key(65537, 2048)),
                                 pem(ec.generate_private_key(ec.SECP384R1()))])
def test_wrong_keys_are_rejected(bad):
    with pytest.raises(h.AppleAuthError):
        h.load_private_key(bad)


def test_retries_429_and_respects_retry_after():
    cl = client(Resp(429, headers={"Retry-After": "7"}), Resp(503), Resp(200, {"data": []}))
    assert cl.get("/v1/apps") == {"data": []}
    assert cl.waits == [7, 4]


def test_post_is_not_repeated_after_server_error():
    cl = client(Resp(500))
    with pytest.raises(h.AppleError):
        cl.post("/v1/x", {})
    assert len(cl._pool.calls) == 1


def test_error_detail_and_auth_error():
    err = {"errors": [{"code": "NOT_AUTHORIZED", "detail": "bad token", "status": "401", "title": "x"}]}
    with pytest.raises(h.AppleAuthError, match="bad token"):
        client(Resp(401, err)).get("/v1/apps")


def test_paging_follows_next_and_never_leaves_apple():
    nxt = c.BASE_URL + "/v1/apps?cursor=2"
    cl = client(Resp(200, {"data": [1], "links": {"next": nxt}}), Resp(200, {"data": [2], "links": {}}))
    assert list(cl.items("/v1/apps", {"limit": 1})) == [1, 2]
    assert cl._pool.calls[1][1] == nxt
    for url in ("https://evil.example/x", c.BASE_URL + ".evil.example/x"):
        with pytest.raises(h.AppleError):
            client(Resp(200, {})).get(url)


def test_segment_download_sends_no_token_and_checks_gzip():
    cl = client(Resp(200, gzip.compress(b"a\tb\n")))
    assert gzip.decompress(cl.download_segment("https://s3.example/x").read()) == b"a\tb\n"
    assert "Authorization" not in cl._pool.calls[0][2]["headers"]
    with pytest.raises(h.AppleError, match="Damaged"):
        client(Resp(200, gzip.compress(b"abcdef" * 50)[:-6])).download_segment("https://s3.example/x")


def test_proxy_credentials_move_to_header():
    p = h.make_pool("http://us%40er:p%3Aw@proxy.lan:3128")
    assert p.proxy.host == "proxy.lan" and p.proxy.port == 3128
    expected = "Basic " + base64.b64encode(b"us@er:p:w").decode()
    assert p.proxy_headers["proxy-authorization"] == expected
    assert type(h.make_pool("socks5h://proxy.lan:1080")).__name__ == "SOCKSProxyManager"
