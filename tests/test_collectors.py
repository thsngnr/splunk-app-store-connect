import datetime as dt
import gzip
import io
import logging

import pytest

import appstore_collectors as col
from appstore_connect_client import AppStoreAuthError, AppStoreError

NOW = dt.datetime(2026, 12, 25, 20, 0, tzinfo=dt.timezone.utc)
LOG = logging.getLogger("t")
APP = {"id": "11", "attributes": {"name": "Demo", "bundleId": "x.demo", "sku": "D"}}


class Fake:
    """lists: {path: [items]}; sales: {day: text or AppStoreError}"""

    def __init__(self, lists=None, sales=None, files=None, post_error=None):
        self.lists, self.sales, self.files = lists or {}, sales or {}, files or {}
        self.post_error, self.posts, self.asked = post_error, [], []

    def pages(self, path, params=None):
        v = self.lists.get(path, [])
        yield v if isinstance(v, dict) else {"data": v}

    def items(self, path, params=None):
        for p in self.pages(path, params):
            yield from p["data"]

    def post(self, path, payload):
        self.posts.append(payload)
        if self.post_error:
            raise self.post_error

    def sales_report(self, vendor, rtype, sub, version, day):
        self.asked.append(day)
        v = self.sales.get(day, AppStoreError("x", 404, "NOT_FOUND", "There were no sales for the date specified."))
        if isinstance(v, Exception):
            raise v
        return v

    def download_segment(self, url):
        v = self.files[url]
        if isinstance(v, Exception):
            raise v
        return io.BytesIO(gzip.compress(v.encode()))


class Sink(list):
    def __call__(self, st, payload, epoch):
        self.append((st, payload, epoch))


@pytest.fixture
def ck(tmp_path):
    return col.Checkpoint(str(tmp_path), "i")


def daily(fake, ck, out, days=5, now=NOW):
    return col.collect_daily(fake, "sales", "123", days, ck, out, now, LOG)


NOT_READY = AppStoreError("x", 404, "NOT_FOUND", "Report is not available yet.")


def test_daily_reads_backfill_once_and_waits_for_late_report(ck, tmp_path):
    text = 'Provider\tTitle\tUnits\tPromo Code\nAPPLE\tMy "App\t3\t \n'
    fake = Fake(sales={"2026-12-22": text, "2026-12-24": NOT_READY})
    out = Sink()
    assert daily(fake, ck, out) == 1
    assert fake.asked == ["2026-12-20", "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"]
    st, row, epoch = out[0]
    assert st == "apple:asc:sales"
    assert row == {"provider": "APPLE", "title": 'My "App', "units": "3",
                   "report_date": "2026-12-22", "vendor_number": "123"}
    assert dt.datetime.fromtimestamp(epoch, dt.timezone.utc).isoformat() == "2026-12-22T12:00:00+00:00"
    # next run only asks for the missing day, from the saved file
    again = Fake(sales={"2026-12-24": text})
    assert daily(again, col.Checkpoint(str(tmp_path), "i"), out) == 1
    assert again.asked == ["2026-12-24"]


def test_daily_skips_old_missing_report_but_not_other_errors(ck):
    out = Sink()
    daily(Fake(sales={"2026-12-20": NOT_READY}), ck, out)
    assert ck.data["next_day_sales"] == "2026-12-25"
    ck.data["next_day_sales"] = "2026-12-23"
    with pytest.raises(AppStoreError):
        daily(Fake(sales={"2026-12-23": AppStoreError("x", 403)}), ck, out)
    assert ck.data["next_day_sales"] == "2026-12-23"


def test_daily_uses_pacific_day(ck):
    fake = Fake()
    daily(fake, ck, Sink(), 1, dt.datetime(2026, 12, 25, 3, tzinfo=dt.timezone.utc))
    assert fake.asked == ["2026-12-23"]


def test_daily_needs_vendor_number(ck):
    with pytest.raises(AppStoreError, match="vendor number"):
        col.collect_daily(Fake(), "sales", "", 5, ck, Sink(), NOW, LOG)


def review(i, created, body="ok", answer=None):
    r = {"id": i, "attributes": {"rating": 5, "title": "t", "body": body, "createdDate": created}}
    if answer:
        r["relationships"] = {"response": {"data": {"type": "customerReviewResponses", "id": answer}}}
    return r


def test_reviews_new_edited_and_answered(ck):
    path, out = "/v1/apps/11/customerReviews", Sink()
    old = review("o", "2025-01-01T00:00:00-08:00")
    run = lambda page: col.collect_reviews(Fake({path: page}), [APP], ck, out, NOW, LOG)
    assert run([review("a", "2026-12-20T10:00:00-08:00"), old]) == 2
    assert run([review("a", "2026-12-20T10:00:00-08:00"), old]) == 0
    assert run([review("a", "2026-12-20T10:00:00-08:00", "edited"), old]) == 1
    page = {"data": [review("a", "2026-12-20T10:00:00-08:00", "edited", "z")],
            "included": [{"type": "customerReviewResponses", "id": "z", "attributes": {"responseBody": "thanks"}}]}
    assert run(page) == 1
    assert out[-1][1]["response"] == "thanks"


def test_inventory_only_on_change_or_daily(ck):
    v = {"id": "v1", "attributes": {"platform": "IOS", "versionString": "1.0", "appVersionState": "IN_REVIEW"}}
    fake, out = Fake({"/v1/apps/11/appStoreVersions": [v]}), Sink()
    run = lambda h: col.collect_inventory(fake, [APP], ck, out, NOW + dt.timedelta(hours=h), LOG)
    assert run(0) == 2
    assert run(1) == 0
    v["attributes"]["appVersionState"] = "READY_FOR_DISTRIBUTION"
    assert run(2) == 1 and out[-1][1]["state"] == "READY_FOR_DISTRIBUTION"
    assert run(27) == 2


def analytics(fake, ck, out, create=False):
    return col.collect_analytics(fake, [APP], {"App Downloads Standard"}, create, 30, ck, out, NOW, LOG)


REQ = "/v1/apps/11/analyticsReportRequests"


def inst(i, day):
    return {"id": i, "attributes": {"granularity": "DAILY", "processingDate": day}}


def test_analytics_flow(ck):
    lists = {
        REQ: [{"id": "dead", "attributes": {"stoppedDueToInactivity": True}},
              {"id": "q", "attributes": {"stoppedDueToInactivity": False}}],
        "/v1/analyticsReportRequests/q/reports": [
            {"id": "r", "attributes": {"name": "App Downloads Standard"}},
            {"id": "other", "attributes": {"name": "Something Else"}}],
        "/v1/analyticsReports/r/instances": [
            inst("new", "2026-12-24"), inst("old", "2026-01-01"), inst("empty", "2026-12-25"),
            inst("mid", "2026-12-20")],
        "/v1/analyticsReportInstances/new/segments": [{"id": "s", "attributes": {"url": "u1"}}],
        "/v1/analyticsReportInstances/mid/segments": [{"id": "s", "attributes": {"url": "u2"}}],
    }
    files = {"u1": "Date\tCounts\n2026-12-22\t5\n", "u2": AppStoreError("broken")}
    out = Sink()
    with pytest.raises(AppStoreError):
        analytics(Fake(lists, files=files), ck, out)
    assert out == []
    files["u2"] = "Date\tCounts\n2026-12-18\t7\n"
    fake = Fake(lists, files=files)
    assert analytics(fake, ck, out) == 2
    assert [e[1]["counts"] for e in out] == ["7", "5"]
    assert out[1][1]["processing_date"] == "2026-12-24" and out[1][1]["instance_id"] == "new"
    assert ck.data["analytics"]["r"] == ["mid", "new", "old"]  # "empty" is tried again
    assert analytics(fake, ck, out) == 0
    assert fake.posts == []


def test_analytics_request_only_when_allowed(ck):
    fake = Fake()
    analytics(fake, ck, Sink())
    assert fake.posts == []
    analytics(fake, ck, Sink(), create=True)
    assert fake.posts[0]["data"]["relationships"]["app"]["data"]["id"] == "11"
    analytics(Fake(post_error=AppStoreError("no", 403)), ck, Sink(), create=True)  # logged, not raised
    with pytest.raises(AppStoreAuthError):
        analytics(Fake(post_error=AppStoreAuthError("no", 401)), ck, Sink(), create=True)


def test_damaged_checkpoint_is_not_ignored(ck, tmp_path):
    open(ck.path, "w").write("{broken")
    with pytest.raises(ValueError):
        col.Checkpoint(str(tmp_path), "i")
