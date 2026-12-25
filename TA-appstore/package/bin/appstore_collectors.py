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

from apple_http import AppleAuthError, AppleError

DAILY_REPORTS = {
    # dataset: (sourcetype, reportType, reportSubType, version)
    "sales": ("apple:asc:sales", "SALES", "SUMMARY", "1_1"),
    "subscriptions": ("apple:asc:subscription", "SUBSCRIPTION", "SUMMARY", "1_4"),
    "subscription_events": ("apple:asc:subscription_event", "SUBSCRIPTION_EVENT", "SUMMARY", "1_4"),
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
    def __init__(self, directory, name, prefix="appstore_connect"):
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
        self.path = os.path.join(directory, "{}_{}.json".format(prefix, safe))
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
        raise AppleError("The account has no vendor number, which {} needs".format(dataset))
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
        except AppleError as e:
            if e.status != 404:
                raise
            no_sales = "there were no sales" in e.detail.lower()
            if not no_sales and (yesterday - day).days < LATE_DAYS:
                logger.info("%s report for %s is not available yet", dataset, day)
                break
            if not no_sales:
                logger.warning("Apple has no %s report for %s, the day is skipped: %s", dataset, day, e)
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


class Snapshots:
    """Write the state of things when it changes, and at least once a day, plus one event per change.

    The change events use the field names of Splunk's Change data model. Apple does not say who made a change.
    Nothing is written before save(), so a failed run cannot write the same change twice.
    """

    def __init__(self, ckpt, slot, now, emit, change_sourcetype, vendor_product, dest):
        self.ckpt, self.slot, self.epoch, self.emit = ckpt, slot, now.timestamp(), emit
        self.change_sourcetype, self.fixed = change_sourcetype, {"vendor_product": vendor_product, "dest": dest}
        self.state = dict(ckpt.data.get(slot) or {})
        # Groups that were read completely before. Only there a new thing is a change and not just the first look.
        self.known = set(ckpt.data.get(slot + "_known") or [])
        self.seen, self.events = {}, []

    def put(self, group, key, sourcetype, event, about, watch):
        """about: object, object_id, object_category and more fields for change events; watch: fields that matter."""
        self.seen.setdefault(group, set()).add(key)
        digest, watched = _digest(event), {k: event.get(k) for k in watch}
        last = self.state.get(key)
        before = last[2] if last and len(last) > 2 else None  # older versions did not keep the fields
        if before:
            changed = {k: (before["watched"].get(k), v) for k, v in watched.items() if before["watched"].get(k) != v}
            if changed:
                self._change("modified", about, changed)
        elif not last and group in self.known:
            self._change("created", about, {k: (None, v) for k, v in watched.items() if v is not None})
        since = self.epoch
        if last and last[0] == digest and self.epoch - last[1] < INVENTORY_REFRESH:
            since = last[1]
        else:
            self.events.append((sourcetype, event))
        self.state[key] = [digest, since, {"group": group, "about": about, "watched": watched}]

    def complete(self, group):
        """Everything of this group was read: what is missing now was deleted."""
        for key, last in list(self.state.items()):
            if len(last) > 2 and last[2]["group"] == group and key not in self.seen.get(group, ()):
                self._change("deleted", last[2]["about"], {k: (v, None) for k, v in last[2]["watched"].items()
                                                           if v is not None})
                del self.state[key]
        self.known.add(group)

    def _change(self, action, about, changed):
        event = dict(about, action=action, status="success", **self.fixed)
        event.setdefault("change_type", "application")
        event["object_attrs"] = "; ".join(
            "{}: {} -> {}".format(k, "-" if old is None else old, "-" if new is None else new)
            for k, (old, new) in sorted(changed.items()))
        for k, (old, new) in changed.items():
            event["old_" + k], event["new_" + k] = old, new
        self.events.append((self.change_sourcetype, event))

    def save(self):
        for sourcetype, event in self.events:
            self.emit(sourcetype, event, self.epoch)
        self.ckpt.data[self.slot] = self.state
        self.ckpt.data[self.slot + "_known"] = sorted(self.known)
        self.ckpt.save()
        return len(self.events)


def _connect_snapshots(ckpt, slot, now, emit):
    return Snapshots(ckpt, slot, now, emit, "apple:asc:change", "Apple App Store Connect", "appstoreconnect.apple.com")


def collect_inventory(client, apps, ckpt, emit, now, logger, all_apps=False):
    """Apps and versions. all_apps: the list was not limited to some App IDs."""
    snap = _connect_snapshots(ckpt, "inventory", now, emit)
    for app in apps:
        a, base = app["attributes"], app_fields(app)
        snap.put("apps", "app:" + app["id"], "apple:asc:app",
                 dict(base, sku=a.get("sku"), primary_locale=a.get("primaryLocale")),
                 dict(base, object=a.get("name"), object_id=app["id"], object_category="app"),
                 ("app_name", "bundle_id", "sku", "primary_locale"))
        group = "versions:" + app["id"]
        fields = "platform,versionString,appVersionState,releaseType,earliestReleaseDate,createdDate"
        for v in client.items("/v1/apps/{}/appStoreVersions".format(app["id"]),
                              {"limit": 200, "fields[appStoreVersions]": fields}):
            va = v["attributes"]
            event = dict(
                base, version_id=v["id"], version=va.get("versionString"),
                platform=va.get("platform"), state=va.get("appVersionState"),
                release_type=va.get("releaseType"), earliest_release_date=va.get("earliestReleaseDate"),
                created_date=va.get("createdDate"))
            snap.put(group, "version:" + v["id"], "apple:asc:version", event,
                     dict(base, version=event["version"], platform=event["platform"], object_id=v["id"],
                          object="{} {} ({})".format(a.get("name"), event["version"], event["platform"]),
                          object_category="app_version"),
                     ("version", "state", "release_type", "earliest_release_date"))
        snap.complete(group)
    if all_apps:
        snap.complete("apps")
    return snap.save()


def _user_event(item, kind):
    a = item["attributes"]
    return {
        "user": a.get("username") or a.get("email"), "kind": kind, "user_id": item["id"],
        "user_name": " ".join(filter(None, (a.get("firstName"), a.get("lastName")))) or None,
        "roles": ", ".join(sorted(a.get("roles") or [])), "all_apps_visible": a.get("allAppsVisible"),
        "provisioning_allowed": a.get("provisioningAllowed"), "expiration_date": a.get("expirationDate")}


def _certificate_event(item, kind):
    a = item["attributes"]
    return {
        "certificate_id": item["id"], "certificate_name": a.get("displayName") or a.get("name"),
        "certificate_type": a.get("certificateType"), "platform": a.get("platform"),
        "serial_number": a.get("serialNumber"), "expiration_date": a.get("expirationDate"),
        "activated": a.get("activated")}


ACCESS_LISTS = (
    # path, kind, sourcetype, event builder, watched fields, parameters
    ("/v1/users", "user", "apple:asc:user", _user_event,
     ("roles", "all_apps_visible", "provisioning_allowed"), {}),
    ("/v1/userInvitations", "user_invitation", "apple:asc:user", _user_event,
     ("roles", "all_apps_visible", "provisioning_allowed"), {}),
    ("/v1/certificates", "certificate", "apple:asc:certificate", _certificate_event,
     ("certificate_type", "expiration_date", "activated"),
     # Without the certificate itself
     {"fields[certificates]": "name,displayName,certificateType,platform,serialNumber,expirationDate,activated"}),
)


def collect_access(client, ckpt, emit, now, logger):
    """Who may use the App Store Connect account, and the signing certificates."""
    snap = _connect_snapshots(ckpt, "access", now, emit)
    for path, kind, sourcetype, build, watch, params in ACCESS_LISTS:
        try:
            items = list(client.items(path, dict(params, limit=200)))
        except AppleAuthError:
            raise
        except AppleError as e:
            if e.status != 403:
                raise
            logger.warning("The role of this key may not read %s, so it was left out: %s", path, e)
            continue
        for item in items:
            event = build(item, kind)
            about = {"object_id": item["id"], "object_category": kind,
                     "object": event.get("user") or event.get("certificate_name")}
            if sourcetype == "apple:asc:user":
                about.update(user=event["user"], change_type="AAA")
            else:
                about.update(certificate_type=event["certificate_type"], serial_number=event["serial_number"])
            snap.put(kind, "{}:{}".format(kind, item["id"]), sourcetype, event, about, watch)
        snap.complete(kind)
    return snap.save()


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
    except AppleAuthError:
        raise
    except AppleError as e:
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
