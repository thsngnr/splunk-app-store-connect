"""Small read-only client for the Apple Ads Platform API v1.

Every request is a query: the add-on never changes campaigns.
"""

import json
import time
import urllib.parse

from apple_http import AppleAuthError, AppleClient, AppleError, sign_jwt

BASE_URL = "https://api.ads.apple.com/v1"
AUTH_URL = "https://appleid.apple.com"
SECRET_LIFETIME = 10 * 60
PAGE_SIZE = 1000  # Apple allows up to 5000 for reports
CAMPAIGN_PAGE_SIZE = 100
MAX_PAGES = 1000


class AppleAdsClient(AppleClient):
    def __init__(self, client_id, team_id, key_id, private_key, **kwargs):
        super().__init__(private_key, **kwargs)
        self.client_id = client_id
        self.team_id = team_id
        self.key_id = key_id
        self._token = None
        self._token_until = 0

    def _bearer(self):
        if time.time() > self._token_until - 60:
            self._fetch_token()
        return "Bearer " + self._token

    def _fetch_token(self):
        now = int(time.time())
        secret = sign_jwt(self._key, self.key_id, {
            "iss": self.team_id, "sub": self.client_id, "aud": AUTH_URL,
            "iat": now, "exp": now + SECRET_LIFETIME})
        body = urllib.parse.urlencode({
            "grant_type": "client_credentials", "scope": "searchadsorg",
            "client_id": self.client_id, "client_secret": secret})
        resp = self._send("POST", AUTH_URL + "/auth/oauth2/token", body=body.encode("ascii"),
                          auth=False, repeatable=True,
                          extra_headers={"Content-Type": "application/x-www-form-urlencoded"})
        if resp.status != 200:
            code = ""
            try:
                code = json.loads(resp.data).get("error", "")
            except (ValueError, AttributeError):
                pass
            cls = AppleAuthError if 400 <= resp.status < 500 and resp.status != 429 else AppleError
            raise cls("Apple refused the sign-in: HTTP {} {}".format(resp.status, code).strip(),
                      resp.status, code)
        data = json.loads(resp.data)
        self._token = data["access_token"]
        self._token_until = now + int(data.get("expires_in") or 3600)

    @staticmethod
    def _raise(resp):
        code = message = ""
        try:
            err = json.loads(resp.data).get("error") or {}
            code, message = err.get("code") or "", err.get("message") or ""
            message += "".join(" ({})".format(d["message"]) for d in err.get("details") or []
                               if isinstance(d, dict) and d.get("message"))
        except (ValueError, AttributeError, TypeError):
            pass
        cls = AppleAuthError if resp.status == 401 else AppleError
        raise cls("HTTP {} {} {}".format(resp.status, code, message).strip(), resp.status, code, message)

    def ad_accounts(self):
        """Ad accounts this key can read: [{"id", "name", "orgId"}]"""
        resp = self._send("GET", BASE_URL + "/acls")
        if resp.status != 200:
            self._raise(resp)
        acls = (json.loads(resp.data).get("result") or {}).get("acls") or []
        return [a["adAccount"] for a in acls if a.get("adAccount")]

    def query(self, path, ad_account_id, payload):
        resp = self._send(
            "POST", BASE_URL + path, body=json.dumps(payload).encode("utf-8"), repeatable=True,
            extra_headers={"X-Ap-Context": "adAccountId={};".format(ad_account_id)})
        if resp.status != 200:
            self._raise(resp)
        return json.loads(resp.data)

    def _pages(self, path, ad_account_id, payload, rows_of, page_size):
        offset = 0
        for _ in range(MAX_PAGES):
            page = self.query(path, ad_account_id,
                              dict(payload, pagination={"offset": offset, "pageSize": page_size}))
            rows = rows_of(page.get("result")) or []
            yield from rows
            offset += len(rows)
            total = (page.get("pagination") or {}).get("totalCount")
            # The server may cap the page size, so trust the total when there is one.
            if not rows or (offset >= total if total is not None else len(rows) < page_size):
                return
        raise AppleError("{} returned more pages than expected".format(path))

    def campaigns(self, ad_account_id):
        return self._pages("/campaigns/query", ad_account_id, {}, lambda r: r, CAMPAIGN_PAGE_SIZE)

    def report(self, entity, ad_account_id, start, end, campaign_id=None):
        """Daily rows per country. Dates are in the ad account's time zone.

        Apple requires a campaign for every report except the campaign report.
        """
        payload = {
            "timeRange": {"start": start.isoformat(), "end": end.isoformat(),
                          "granularity": "DAILY", "timeZone": "ORTZ"},
            "groupBy": ["countryOrRegion"],
        }
        if campaign_id is not None:
            payload["filters"] = [{"field": "campaignId", "operator": "EQUALS", "value": [str(campaign_id)]}]
        return self._pages("/reports/apps/{}/query".format(entity), ad_account_id, payload,
                           lambda r: (r or {}).get("rows"), PAGE_SIZE)
