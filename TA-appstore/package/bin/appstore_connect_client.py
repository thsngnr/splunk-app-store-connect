"""Small App Store Connect API client."""

import gzip
import json
import tempfile
import time
import urllib.parse

import urllib3

from apple_http import AppleAuthError, AppleClient, AppleError, sign_jwt

BASE_URL = "https://api.appstoreconnect.apple.com"
TOKEN_LIFETIME = 15 * 60  # Apple rejects tokens that live longer than 20 minutes


def make_token(key, key_id, issuer_id, now=None):
    now = int(now if now is not None else time.time())
    return sign_jwt(key, key_id, {
        "iss": issuer_id, "iat": now, "exp": now + TOKEN_LIFETIME, "aud": "appstoreconnect-v1"})


class AppStoreClient(AppleClient):
    def __init__(self, issuer_id, key_id, private_key, **kwargs):
        super().__init__(private_key, **kwargs)
        self.issuer_id = issuer_id
        self.key_id = key_id
        self._token = None
        self._token_until = 0

    def _bearer(self):
        if time.time() > self._token_until - 60:
            now = time.time()
            self._token = make_token(self._key, self.key_id, self.issuer_id, now)
            self._token_until = now + TOKEN_LIFETIME
        return "Bearer " + self._token

    @staticmethod
    def _raise(resp):
        code = detail = ""
        try:
            err = json.loads(resp.data)["errors"][0]
            code, detail = err.get("code", ""), err.get("detail") or err.get("title", "")
        except (ValueError, KeyError, IndexError, TypeError):
            pass
        cls = AppleAuthError if resp.status == 401 else AppleError
        raise cls(
            "HTTP {} {} {}".format(resp.status, code, detail).strip(), resp.status, code, detail
        )

    def get(self, path, params=None):
        url = path if path.startswith("https://") else BASE_URL + path
        if not url.startswith(BASE_URL + "/"):
            raise AppleError("Refusing to send the token to another host")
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
        """Return the report as text. Raises AppleError with status 404 if there is none."""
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
            raise AppleError("Damaged sales report for {}".format(day)) from e

    def download_segment(self, url):
        """Download a gzip file from Apple's pre-signed URL, without the API token."""
        if not url.startswith("https://"):
            raise AppleError("Report segment is not served over https")
        resp = self._send("GET", url, accept="*/*", auth=False, preload_content=False)
        try:
            if resp.status != 200:
                raise AppleError("Report segment download: HTTP {}".format(resp.status), resp.status)
            out = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
            for chunk in resp.stream(256 * 1024, decode_content=False):
                out.write(chunk)
        except urllib3.exceptions.HTTPError as e:
            raise AppleError("Report segment download failed: {}".format(type(e).__name__)) from e
        finally:
            resp.release_conn()
        # Read the file once so a damaged download is found before any event is written.
        try:
            out.seek(0)
            with gzip.GzipFile(fileobj=out, mode="rb") as z:
                while z.read(1024 * 1024):
                    pass
        except (OSError, EOFError) as e:
            raise AppleError("Damaged report segment") from e
        out.seek(0)
        return out
