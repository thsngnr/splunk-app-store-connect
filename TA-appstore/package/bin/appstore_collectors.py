"""Collectors: turn App Store Connect data into events.

`emit(sourcetype, payload, epoch)` writes one event. The checkpoint is saved
after every finished report, so an interrupted run continues where it stopped.
"""

import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import re

from appstore_connect_client import AppStoreAuthError, AppStoreError

DAILY_REPORTS = {
    # dataset: (sourcetype, reportType, reportSubType, version)
    "sales": ("apple:asc:sales", "SALES", "SUMMARY", "1_1"),
    "subscriptions": ("apple:asc:subscription", "SUBSCRIPTION", "SUMMARY", "1_3"),
    "subscription_events": ("apple:asc:subscription_event", "SUBSCRIPTION_EVENT", "SUMMARY", "1_3"),
}
DEFAULT_ANALYTICS = (
    "App Downloads Standard",
    "App Store Discovery and Engagement Standard",
    "App Sessions Standard",
    "App Store Installation and Deletion Standard",
    "App Store Purchases Standard",
)
LATE_DAYS = 3          # a missing report this recent may still be published
REVIEW_RECHECK = 30    # days in which edited reviews and new answers are picked up
INVENTORY_REFRESH = 86400


class Checkpoint:
    def __init__(self, directory, name):
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
        self.path = os.path.join(directory, "appstore_connect_{}.json".format(safe))
        self.data = {}
        try:
            with open(self.path, encoding="utf-8") as f:
                self.data = json.load(f)
        except FileNotFoundError:
            pass
        # A damaged checkpoint raises: starting over silently would duplicate events.

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f)
        os.replace(tmp, self.path)


def snake(name):
    return re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")


def read_tsv(handle):
    """Yield one dict per row; empty values are left out."""
    rows = csv.reader(handle, delimiter="\t", quoting=csv.QUOTE_NONE)
    header = [snake(h.lstrip("\ufeff")) for h in next(rows, [])]
    for row in rows:
        event = {k: v.strip() for k, v in zip(header, row) if k and v.strip()}
        if event:
            yield event


def day_epoch(day):
    """Noon UTC, so the event keeps its date in most time zones."""
    return dt.datetime.combine(day, dt.time(12), dt.timezone.utc).timestamp()


def iso_epoch(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def parse_day(value):
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return dt.datetime.strptime(value, fmt).date()
        except (TypeError, ValueError):
            continue
    return None


def _digest(obj):
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:20]


def collect_daily(client, dataset, vendor_number, backfill_days, ckpt, emit, now, logger):
    sourcetype, report_type, sub_type, version = DAILY_REPORTS[dataset]
    if not vendor_number:
        raise AppStoreError("The account has no vendor number, which {} needs".format(dataset))
    # Apple's report days follow Pacific time.
    yesterday = (now - dt.timedelta(hours=8)).date() - dt.timedelta(days=1)
    key = "next_day_" + dataset
    first = yesterday - dt.timedelta(days=backfill_days - 1)
    day = parse_day(ckpt.data.get(key)) or first
    day = max(day, yesterday - dt.timedelta(days=363))  # Apple keeps 365 days
    written = 0
    while day <= yesterday:
        try:
            text = client.sales_report(vendor_number, report_type, sub_type, version, day.isoformat())
        except AppStoreError as e:
            if e.status != 404:
                raise
            no_sales = "there were no sales" in e.detail.lower()
            if not no_sales and (yesterday - day).days < LATE_DAYS:
                logger.info("%s report for %s is not available yet", dataset, day)
                break
            text = ""
        for row in read_tsv(io.StringIO(text, newline="")):
            row["report_date"] = day.isoformat()
            row["vendor_number"] = vendor_number
            emit(sourcetype, row, day_epoch(day))
            written += 1
        day += dt.timedelta(days=1)
        ckpt.data[key] = day.isoformat()
        ckpt.save()
    return written


def list_apps(client, app_ids):
    params = {"limit": 200, "fields[apps]": "name,bundleId,sku,primaryLocale"}
    if app_ids:
        params["filter[id]"] = ",".join(app_ids)
    return list(client.items("/v1/apps", params))


def app_fields(app):
    a = app["attributes"]
    return {"app_id": app["id"], "app_name": a.get("name"), "bundle_id": a.get("bundleId")}


def collect_inventory(client, apps, ckpt, emit, now, logger):
    """Write apps and versions when they change, and at least once a day."""
    epoch = now.timestamp()
    old = ckpt.data.get("inventory") or {}
    new, written = {}, 0

    def put(sourcetype, key, event):
        nonlocal written
        digest = _digest(event)
        last = old.get(key)
        if last and last[0] == digest and epoch - last[1] < INVENTORY_REFRESH:
            new[key] = last
            return
        emit(sourcetype, event, epoch)
        new[key] = [digest, epoch]
        written += 1

    for app in apps:
        a = app["attributes"]
        put("apple:asc:app", "app:" + app["id"],
            dict(app_fields(app), sku=a.get("sku"), primary_locale=a.get("primaryLocale")))
        fields = "platform,versionString,appVersionState,releaseType,earliestReleaseDate,createdDate"
        for v in client.items("/v1/apps/{}/appStoreVersions".format(app["id"]),
                              {"limit": 200, "fields[appStoreVersions]": fields}):
            va = v["attributes"]
            put("apple:asc:version", "version:" + v["id"], dict(
                app_fields(app), version_id=v["id"], version=va.get("versionString"),
                platform=va.get("platform"), state=va.get("appVersionState"),
                release_type=va.get("releaseType"), earliest_release_date=va.get("earliestReleaseDate"),
                created_date=va.get("createdDate")))
    # Keep apps that were not part of this run (the App IDs filter may have changed).
    ckpt.data["inventory"] = dict(old, **new)
    ckpt.save()
    return written


def collect_reviews(client, apps, ckpt, emit, now, logger):
    written = 0
    state = ckpt.data.setdefault("reviews", {})
    cutoff = now.timestamp() - REVIEW_RECHECK * 86400
    for app in apps:
        first_run = app["id"] not in state
        seen = state.get(app["id"]) or {}
        current = {}
        params = {"limit": 200, "sort": "-createdDate", "include": "response"}
        done = False
        for page in client.pages("/v1/apps/{}/customerReviews".format(app["id"]), params):
            answers = {i["id"]: i.get("attributes") or {} for i in page.get("included") or []
                       if i.get("type") == "customerReviewResponses"}
            for r in page.get("data") or []:
                a = r["attributes"]
                created = iso_epoch(a["createdDate"])
                if created < cutoff and not first_run:
                    done = True
                    break
                event = dict(
                    app_fields(app), review_id=r["id"], rating=a.get("rating"), title=a.get("title"),
                    body=a.get("body"), reviewer=a.get("reviewerNickname"), territory=a.get("territory"),
                    created_date=a["createdDate"])
                link = ((r.get("relationships") or {}).get("response") or {}).get("data") or {}
                answer = answers.get(link.get("id"))
                if answer:
                    event.update(response=answer.get("responseBody"), response_state=answer.get("state"),
                                 response_date=answer.get("lastModifiedDate"))
                digest = _digest(event)
                if created >= cutoff:
                    current[r["id"]] = digest
                if seen.get(r["id"]) != digest:
                    emit("apple:asc:review", event, created)
                    written += 1
            if done:
                break
        state[app["id"]] = current
        ckpt.save()
    return written


def _ongoing_request(client, app, may_create, logger):
    path = "/v1/apps/{}/analyticsReportRequests".format(app["id"])
    for r in client.items(path, {"filter[accessType]": "ONGOING", "limit": 200}):
        if not (r.get("attributes") or {}).get("stoppedDueToInactivity"):
            return r["id"]
    name = app["attributes"].get("name")
    if not may_create:
        logger.warning('No analytics reports are requested for "%s" (%s). Select "Request analytics '
                       'reports" on the input, with an Admin key, to request them.', name, app["id"])
        return None
    try:
        client.post("/v1/analyticsReportRequests", {"data": {
            "type": "analyticsReportRequests",
            "attributes": {"accessType": "ONGOING"},
            "relationships": {"app": {"data": {"type": "apps", "id": app["id"]}}},
        }})
        logger.info('Requested analytics reports for "%s" (%s). The first ones arrive in 1-2 days.',
                    name, app["id"])
    except AppStoreAuthError:
        raise
    except AppStoreError as e:
        logger.error('Could not request analytics reports for "%s" (%s), the key needs the Admin role: %s',
                     name, app["id"], e)
    return None


def collect_analytics(client, apps, names, may_create, backfill_days, ckpt, emit, now, logger):
    written = 0
    state = ckpt.data.setdefault("analytics", {})
    oldest = (now.date() - dt.timedelta(days=backfill_days)).isoformat()
    recent = (now.date() - dt.timedelta(days=LATE_DAYS)).isoformat()
    for app in apps:
        request_id = _ongoing_request(client, app, may_create, logger)
        if not request_id:
            continue
        for report in client.items("/v1/analyticsReportRequests/{}/reports".format(request_id), {"limit": 200}):
            name = report["attributes"]["name"]
            if name not in names:
                continue
            known = state.get(report["id"])
            done = set(known or [])
            instances = list(client.items("/v1/analyticsReports/{}/instances".format(report["id"]),
                                          {"filter[granularity]": "DAILY", "limit": 200}))
            instances.sort(key=lambda i: i["attributes"]["processingDate"])
            # Forget instances that Apple no longer lists.
            done &= {i["id"] for i in instances}
            for inst in instances:
                processed = inst["attributes"]["processingDate"]
                if inst["id"] in done:
                    continue
                if known is None and processed < oldest:
                    done.add(inst["id"])
                    continue
                segments = list(client.items(
                    "/v1/analyticsReportInstances/{}/segments".format(inst["id"]), {"limit": 200}))
                if not segments and processed >= recent:
                    continue  # still being written by Apple
                files = [client.download_segment(s["attributes"]["url"]) for s in segments]
                for f in files:
                    with f, gzip.GzipFile(fileobj=f, mode="rb") as z:
                        for row in read_tsv(io.TextIOWrapper(z, encoding="utf-8", newline="")):
                            day = parse_day(row.get("date")) or parse_day(processed)
                            row.update(app_fields(app), report_name=name, processing_date=processed,
                                       instance_id=inst["id"])
                            emit("apple:asc:analytics", row, day_epoch(day))
                            written += 1
                done.add(inst["id"])
                state[report["id"]] = sorted(done)
                ckpt.save()
            state[report["id"]] = sorted(done)
            ckpt.save()
    return written
