import datetime as dt
import gzip
import io
import logging

import pytest

import appstore_collectors as col
from apple_http import AppleAuthError, AppleError

NOW = dt.datetime(2026, 12, 25, 20, 0, tzinfo=dt.timezone.utc)
LOG = logging.getLogger("t")
APP = {"id": "11", "attributes": {"name": "Demo", "bundleId": "x.demo", "sku": "D"}}


class Fake:
    """lists: {path: [items]}; sales: {day: text or AppleError}"""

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
        v = self.sales.get(day, AppleError("x", 404, "NOT_FOUND", "There were no sales for the date specified."))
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


NOT_READY = AppleError("x", 404, "NOT_FOUND", "Report is not available yet.")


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
    with pytest.raises(AppleError):
        daily(Fake(sales={"2026-12-23": AppleError("x", 403)}), ck, out)
    assert ck.data["next_day_sales"] == "2026-12-23"


def test_daily_uses_pacific_day(ck):
    fake = Fake()
    daily(fake, ck, Sink(), 1, dt.datetime(2026, 12, 25, 3, tzinfo=dt.timezone.utc))
    assert fake.asked == ["2026-12-23"]


def test_daily_needs_vendor_number(ck):
    with pytest.raises(AppleError, match="vendor number"):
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
    assert run(2) == 2 and out[-1][1]["state"] == "READY_FOR_DISTRIBUTION"
    st, change, _ = out[-2]
    assert st == "apple:asc:change" and change["object"] == "Demo 1.0 (IOS)"
    assert (change["action"], change["old_state"], change["new_state"]) == ("modified", "IN_REVIEW", "READY_FOR_DISTRIBUTION")
    assert run(27) == 2


def test_new_and_deleted_versions_and_apps(ck):
    path = "/v1/apps/11/appStoreVersions"
    v = lambda i: {"id": i, "attributes": {"platform": "IOS", "versionString": i, "appVersionState": "IN_REVIEW"}}
    out = Sink()

    def run(apps, versions, **kw):
        out.clear()
        col.collect_inventory(Fake({path: versions}), apps, ck, out, NOW, LOG, **kw)
        return [(e["object_category"], e["action"], e["object_id"]) for st, e, _ in out if st == "apple:asc:change"]
    assert run([APP], [v("1")], all_apps=True) == []  # the first look is not a change
    other = dict(APP, id="12")
    assert run([APP, other], [v("2")], all_apps=True) == [
        ("app_version", "created", "2"), ("app_version", "deleted", "1"), ("app", "created", "12")]
    assert run([APP], [v("2")]) == []  # limited to some App IDs: 12 is not gone, only not asked for
    assert run([APP], [v("2")], all_apps=True) == [("app", "deleted", "12")]


def test_state_of_older_versions_is_no_change(ck):
    ck.data["inventory"] = {"app:11": ["old digest", 1.0], "version:v1": ["old digest", 1.0]}
    v = {"id": "v1", "attributes": {"platform": "IOS", "versionString": "1", "appVersionState": "IN_REVIEW"}}
    out = Sink()
    col.collect_inventory(Fake({"/v1/apps/11/appStoreVersions": [v]}), [APP], ck, out, NOW, LOG, all_apps=True)
    assert [st for st, _, _ in out] == ["apple:asc:app", "apple:asc:version"]


def user(i, name, *roles):
    return {"id": i, "attributes": {"username": name, "firstName": "A", "lastName": None, "roles": list(roles),
                                    "allAppsVisible": True, "provisioningAllowed": False}}


def test_access_reports_who_got_or_lost_access(ck):
    cert = {"id": "c1", "attributes": {"displayName": "Demo", "certificateType": "DISTRIBUTION",
                                       "serialNumber": "AB", "expirationDate": "2027-01-01T00:00:00.000+00:00"}}
    lists, out = {"/v1/users": [user("1", "a@x.y", "ADMIN")]}, Sink()

    def run():
        out.clear()
        col.collect_access(Fake(lists), ck, out, NOW, LOG)
        return [e for st, e, _ in out if st == "apple:asc:change"]
    assert run() == [] and out[0][0] == "apple:asc:user" and out[0][1]["roles"] == "ADMIN"
    lists.update({"/v1/users": [user("1", "a@x.y", "SALES", "ADMIN"), user("2", "b@x.y", "ADMIN")],
                  "/v1/certificates": [cert]})
    grown, added, certificate = run()
    assert (grown["user"], grown["change_type"], grown["old_roles"], grown["new_roles"]) == (
        "a@x.y", "AAA", "ADMIN", "ADMIN, SALES")
    assert (added["action"], added["user"], added["object_category"]) == ("created", "b@x.y", "user")
    assert (certificate["action"], certificate["object_category"], certificate["serial_number"]) == (
        "created", "certificate", "AB")
    lists["/v1/users"] = [user("1", "a@x.y", "SALES", "ADMIN")]
    gone, = run()
    assert (gone["action"], gone["user"], gone["old_roles"]) == ("deleted", "b@x.y", "ADMIN")


def test_access_without_the_role_is_left_out_and_deletes_nothing(ck):
    fake, out = Fake({"/v1/users": [user("1", "a@x.y", "ADMIN")]}), Sink()
    col.collect_access(fake, ck, out, NOW, LOG)
    items = fake.items

    def refused(path, params=None):
        if path == "/v1/users":
            raise AppleError("x", 403, "FORBIDDEN_ERROR", "no")
        return items(path, params)
    fake.items = refused
    out.clear()
    assert col.collect_access(fake, ck, out, NOW, LOG) == 0 and out == []


def test_failed_run_writes_no_change(ck):
    class Broken(Fake):
        def items(self, path, params=None):
            if path == "/v1/userInvitations":
                raise AppleError("x", 500)
            yield from super().items(path, params)
    out = Sink()
    with pytest.raises(AppleError):
        col.collect_access(Broken({"/v1/users": [user("1", "a@x.y", "ADMIN")]}), ck, out, NOW, LOG)
    assert out == [] and "access" not in ck.data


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
    files = {"u1": "Date\tCounts\n2026-12-22\t5\n", "u2": AppleError("broken")}
    out = Sink()
    with pytest.raises(AppleError):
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
    analytics(Fake(post_error=AppleError("no", 403)), ck, Sink(), create=True)  # logged, not raised
    with pytest.raises(AppleAuthError):
        analytics(Fake(post_error=AppleAuthError("no", 401)), ck, Sink(), create=True)


def test_damaged_checkpoint_is_not_ignored(ck, tmp_path):
    open(ck.path, "w").write("{broken")
    with pytest.raises(ValueError):
        col.Checkpoint(str(tmp_path), "i")
