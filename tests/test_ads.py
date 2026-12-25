import base64
import datetime as dt
import json
import logging
import urllib.parse

import pytest
from cryptography.hazmat.primitives import serialization

import apple_ads_client as a
import apple_ads_collectors as col
import apple_http as h
from appstore_collectors import Checkpoint
from test_client import KEY, Pool, Resp, pem, unb64

NOW = dt.datetime(2026, 12, 25, 20, 0, tzinfo=dt.timezone.utc)
LOG = logging.getLogger("t")
TOKEN = Resp(200, {"access_token": "tok", "expires_in": 3600})


def client(*responses):
    return a.AppleAdsClient("SEARCHADS.c", "SEARCHADS.t", "kid", pem(KEY),
                            pool=Pool(*responses), sleep=lambda s: None)


def test_openssl_sec1_key_loads():
    sec1 = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                             serialization.NoEncryption()).decode()
    assert "EC PRIVATE KEY" in sec1
    params = "-----BEGIN EC PARAMETERS-----\nBggqhkjOPQMBBw==\n-----END EC PARAMETERS-----\n"
    assert h.load_private_key(params + sec1.replace("\n", " "))


def test_sign_in_and_account_list():
    cl = client(TOKEN, Resp(200, {"result": {"acls": [{"adAccount": {"id": 5, "name": "A"}, "roles": ["x"]}]}}),
                Resp(200, {"result": []}))
    assert cl.ad_accounts() == [{"id": 5, "name": "A"}]
    list(cl.campaigns(5))
    token_call, acl_call, query = cl._pool.calls  # the token is fetched once
    assert token_call[1] == "https://appleid.apple.com/auth/oauth2/token"
    assert token_call[2]["headers"]["Content-Type"] == "application/x-www-form-urlencoded"
    form = dict(urllib.parse.parse_qsl(token_call[2]["body"].decode()))
    assert form["scope"] == "searchadsorg" and form["grant_type"] == "client_credentials"
    claims = json.loads(unb64(form["client_secret"].split(".")[1]))
    assert (claims["iss"], claims["sub"], claims["aud"]) == ("SEARCHADS.t", "SEARCHADS.c", "https://appleid.apple.com")
    assert acl_call[2]["headers"]["Authorization"] == "Bearer tok"
    assert query[2]["headers"]["X-Ap-Context"] == "adAccountId=5;"


def test_refused_sign_in_hides_secret():
    with pytest.raises(h.AppleAuthError, match="invalid_client") as e:
        client(Resp(400, {"error": "invalid_client"})).ad_accounts()
    assert "eyJ" not in str(e.value)


def test_api_error_message():
    err = {"error": {"code": "INVALID", "message": "bad range", "details": [{"message": "start"}]}}
    with pytest.raises(h.AppleError, match=r"HTTP 400 INVALID bad range \(start\)"):
        client(TOKEN, Resp(400, err)).query("/x", 1, {})


def test_report_paging_trusts_total_and_retries():
    def page(n, total):
        return Resp(200, {"result": {"rows": [{"n": i} for i in range(n)]}, "pagination": {"totalCount": total}})
    cl = client(TOKEN, page(2, 3), Resp(503), page(1, 3))
    day = dt.date(2026, 12, 1)
    assert len(list(cl.report("keywords", 1, day, day))) == 3
    bodies = [json.loads(c[2]["body"]) for c in cl._pool.calls[1:]]
    assert [b["pagination"]["offset"] for b in bodies] == [0, 2, 2]
    assert bodies[0]["timeRange"] == {"start": "2026-12-01", "end": "2026-12-01",
                                      "granularity": "DAILY", "timeZone": "ORTZ"}


def metrics(day, spend, taps=1):
    return {"date": day, "localSpend": {"amount": spend, "currency": "USD"}, "taps": taps,
            "tapInstallCPI": {"amount": "0.5", "currency": "USD"}, "ttr": 0.1}


class Fake:
    def __init__(self, rows):
        self.rows, self.asked = rows, []

    def report(self, path, ad_id, start, end, campaign_id=None):
        self.asked.append((path, start.isoformat(), end.isoformat(), campaign_id))
        yield from self.rows


class Sink(list):
    def __call__(self, st, payload, epoch):
        self.append((st, payload, epoch))


AD = {"id": 5, "name": "A"}
CAMPAIGNS = {"7": {"id": 7, "name": "Camp", "promotedObjectId": "99", "status": "ENABLED",
                   "dailyBudget": {"value": {"amount": "5", "currency": "USD"}}}}


def run(fake, ck, out, dataset="search_terms", now=NOW, backfill=30):
    return col.collect_report(fake, dataset, AD, CAMPAIGNS, backfill, ck, out, now, LOG)


def term(text, *days):
    meta = {"campaignId": 7, "adGroupId": 8, "adGroup": {"name": "G"}, "countryOrRegion": "DE",
            "searchTermText": text, "searchTermSource": "AUTO",
            "keyword": {"id": 9, "text": "kw", "matchType": "BROAD", "bid": {"amount": "1", "currency": "USD"}}}
    return {"metadata": meta, "granularMetrics": list(days)}


def test_rows_are_written_once_and_again_when_corrected(tmp_path):
    ck, out = Checkpoint(str(tmp_path), "i", "apple_ads"), Sink()
    first = [term("a", metrics("2026-12-01", "2"), metrics("2026-12-24", "1")),
             term("a", metrics("2026-12-23", "0", 0) | {"tapInstallCPI": None, "ttr": 0}),
             term(None, metrics("2026-12-24", "3"))]
    fake = Fake(first)
    assert run(fake, ck, out) == 3
    assert fake.asked == [("searchterms", "2026-11-26", "2026-12-25", "7")]
    st, row, _ = out[1]
    assert st == "apple:ads:search_term"
    assert row["local_spend"] == "1" and row["currency"] == "USD" and row["tap_install_cpi"] == "0.5"
    assert row["campaign_name"] == "Camp" and row["app_id"] == "99" and row["keyword"] == "kw"
    assert row["country"] == "DE" and row["search_term"] == "a" and row["bid"] == "1"

    ck = Checkpoint(str(tmp_path), "i", "apple_ads")
    fake = Fake([term("a", metrics("2026-12-24", "1.5")), term(None, metrics("2026-12-24", "3"))])
    assert run(fake, ck, out, now=NOW + dt.timedelta(days=1)) == 1
    assert fake.asked == [("searchterms", "2026-11-26", "2026-12-26", "7")]
    assert out[-1][1]["local_spend"] == "1.5" and out[-1][1]["row_id"] == row["row_id"]


def test_long_outage_does_not_duplicate_or_leave_a_gap(tmp_path):
    ck, out = Checkpoint(str(tmp_path), "i", "apple_ads"), Sink()
    run(Fake([term("a", metrics("2026-12-20", "1"))]), ck, out)
    fake = Fake([term("a", metrics("2026-12-20", "1"), metrics("2027-01-05", "1"))])
    assert run(fake, ck, out, now=NOW + dt.timedelta(days=20)) == 1
    assert fake.asked[0][1] == "2026-11-26"


def test_failed_page_writes_nothing(tmp_path):
    class Broken(Fake):
        def report(self, *args):
            yield self.rows[0]
            raise h.AppleError("page 2")
    ck, out = Checkpoint(str(tmp_path), "i", "apple_ads"), Sink()
    with pytest.raises(h.AppleError):
        run(Broken([term("a", metrics("2026-12-24", "1"))]), ck, out)
    assert out == [] and "rows" not in ck.data["ads"]["5:search_terms"]


def test_backfill_never_passes_apples_limit(tmp_path):
    fake = Fake([])
    run(fake, Checkpoint(str(tmp_path), "i"), Sink(), backfill=500)
    assert (dt.date(2026, 12, 25) - dt.date.fromisoformat(fake.asked[0][1])).days == 88


def test_campaign_and_ad_group_dimensions():
    c = col._dimensions("campaigns", {"id": 7, "name": "Camp", "promotedObjectId": "99",
                                      "promotedObject": {"name": "App"}, "countryOrRegion": "US"}, {})
    assert (c["campaign_id"], c["campaign_name"], c["app_id"], c["app_name"]) == (7, "Camp", "99", "App")
    g = col._dimensions("ad_groups", {"id": 8, "name": "G", "campaignId": 7}, CAMPAIGNS)
    assert (g["ad_group_id"], g["ad_group_name"], g["campaign_name"]) == (8, "G", "Camp")
    k = col._dimensions("keywords", {"id": 9, "text": "kw", "campaignId": 7, "adGroupId": 8}, CAMPAIGNS)
    assert (k["keyword_id"], k["keyword"], k["ad_group_id"]) == (9, "kw", 8)


def test_settings_on_change_or_daily(tmp_path):
    ck, out = Checkpoint(str(tmp_path), "i"), Sink()

    def go(hours, campaigns=CAMPAIGNS):
        return col.collect_settings(AD, campaigns, ck, out, NOW + dt.timedelta(hours=hours), LOG)
    assert [go(0), go(1), go(25)] == [1, 0, 1]
    assert out[0][1]["daily_budget"] == "5"
    paused = dict(CAMPAIGNS["7"], status="PAUSED", dailyBudget={"amount": "12", "currency": "USD"})
    assert go(26, {"7": paused, "8": {"id": 8, "name": "New", "status": "ENABLED"}}) == 4
    changes = [e for st, e, _ in out if st == "apple:ads:change"]
    assert [(c["action"], c["object"]) for c in changes] == [("modified", "Camp"), ("created", "New")]
    assert changes[0]["object_attrs"] == "daily_budget: 5 -> 12; status: ENABLED -> PAUSED"
    assert (changes[0]["old_daily_budget"], changes[0]["new_daily_budget"]) == ("5", "12")
    # The delivery status changes by itself every day, that is not somebody's change
    out.clear()
    assert go(27, {"7": dict(paused, displayStatus="ON_HOLD")}) == 2
    assert [(st, e.get("action")) for st, e, _ in out] == [
        ("apple:ads:campaign_settings", None), ("apple:ads:change", "deleted")]


def test_only_the_campaign_report_runs_without_a_campaign(tmp_path):
    two = {"7": {"id": 7}, "8": {"id": 8}}
    asked = {}
    for dataset in col.REPORTS:
        fake = Fake([])
        col.collect_report(fake, dataset, AD, two, 30, Checkpoint(str(tmp_path), dataset), Sink(), NOW, LOG)
        asked[dataset] = [a[3] for a in fake.asked]
    assert asked == {"campaigns": [None], "ad_groups": ["7", "8"], "keywords": ["7", "8"],
                     "search_terms": ["7", "8"]}


def test_campaign_filter_in_request():
    cl = client(TOKEN, Resp(200, {"result": {"rows": []}}))
    day = dt.date(2026, 12, 1)
    list(cl.report("keywords", 1, day, day, "7"))
    assert json.loads(cl._pool.calls[1][2]["body"])["filters"] == [
        {"field": "campaignId", "operator": "EQUALS", "value": ["7"]}]
