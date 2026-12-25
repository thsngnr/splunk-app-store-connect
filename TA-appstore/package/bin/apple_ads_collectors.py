"""Collectors for Apple Ads: daily reports and campaign settings."""

import datetime as dt
import re

from appstore_collectors import Snapshots, _digest, day_epoch, parse_day

REPORTS = {
    # dataset: (sourcetype, path of the report)
    "campaigns": ("apple:ads:campaign", "campaigns"),
    "ad_groups": ("apple:ads:ad_group", "adgroups"),
    "keywords": ("apple:ads:keyword", "keywords"),
    "search_terms": ("apple:ads:search_term", "searchterms"),
}
SETTINGS_SOURCETYPE = "apple:ads:campaign_settings"
MAX_BACKFILL = 89  # Apple serves daily numbers for the last 90 days
RECHECK_DAYS = 30  # Apple counts installs up to 30 days after the tap, so these days are read again


def snake(name):
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name).lower()


def _money(value):
    """Money comes as {amount, currency}, in some places wrapped in {value: ...}."""
    if isinstance(value, dict) and isinstance(value.get("value"), dict):
        value = value["value"]
    return value if isinstance(value, dict) and "amount" in value else None


def flat_metrics(metrics):
    out = {}
    for key, value in metrics.items():
        money = _money(value)
        if money:
            out[snake(key)] = money["amount"]
            if money.get("currency"):
                out["currency"] = money["currency"]
        elif key != "date" and not isinstance(value, (dict, list)):
            out[snake(key)] = value
    return out


def _is_zero(metrics):
    for key, value in metrics.items():
        if key != "currency" and value not in (None, ""):
            if float(value) != 0:
                return False
    return True


def _dimensions(dataset, meta, campaigns):
    """Names and ids that describe a report row."""
    def name(part):
        return (meta.get(part) or {}).get("name")

    out = {
        "country": meta.get("countryOrRegion"),
        "campaign_id": meta.get("id") if dataset == "campaigns" else meta.get("campaignId"),
        "status": meta.get("status"), "display_status": meta.get("displayStatus"),
    }
    if dataset == "campaigns":
        out.update(campaign_name=meta.get("name"), app_id=meta.get("promotedObjectId"),
                   app_name=name("promotedObject"))
    elif dataset == "ad_groups":
        out.update(ad_group_id=meta.get("id"), ad_group_name=meta.get("name"), campaign_name=name("campaign"))
    else:
        keyword = meta if dataset == "keywords" else meta.get("keyword") or {}
        out.update(ad_group_id=meta.get("adGroupId"), ad_group_name=name("adGroup"),
                   keyword_id=keyword.get("id"), keyword=keyword.get("text"),
                   match_type=keyword.get("matchType"))
        bid = _money(keyword.get("bid"))
        if bid:
            out["bid"] = bid["amount"]
        if dataset == "search_terms":
            out.update(search_term=meta.get("searchTermText"),
                       search_term_source=meta.get("searchTermSource"))
    known = campaigns.get(str(out["campaign_id"])) or {}
    if not out.get("campaign_name"):
        out["campaign_name"] = known.get("name")
    if not out.get("app_id"):
        out["app_id"] = known.get("promotedObjectId")
    return {k: v for k, v in out.items() if v is not None}


ROW_KEYS = ("campaign_id", "ad_group_id", "keyword_id", "search_term", "search_term_source", "country")


def _rows(client, dataset, ad_account_id, campaigns, start, end):
    path = REPORTS[dataset][1]
    if dataset == "campaigns":
        yield from client.report(path, ad_account_id, start, end)
        return
    for campaign_id in campaigns:
        yield from client.report(path, ad_account_id, start, end, campaign_id)


def collect_report(client, dataset, ad_account, campaigns, backfill_days, ckpt, emit, now, logger):
    """Write a row when it is new or when Apple corrected its numbers since the last run."""
    sourcetype = REPORTS[dataset][0]
    # A day that has started in every time zone, whatever zone the ad account uses.
    end = (now - dt.timedelta(hours=12)).date()
    slot = ckpt.data.setdefault("ads", {}).setdefault("{}:{}".format(ad_account["id"], dataset), {})
    last_end = parse_day(slot.get("last_day"))
    if last_end:
        start = min(last_end, end) - dt.timedelta(days=RECHECK_DAYS - 1)
    else:
        start = end - dt.timedelta(days=backfill_days - 1)
    start = max(start, end - dt.timedelta(days=MAX_BACKFILL - 1))
    old, new, events = slot.get("rows") or {}, {}, []

    for row in _rows(client, dataset, ad_account["id"], campaigns, start, end):
        dims = _dimensions(dataset, row.get("metadata") or {}, campaigns)
        for granular in row.get("granularMetrics") or []:
            day = parse_day(granular.get("date"))
            if not day:
                continue
            metrics = flat_metrics(granular)
            row_id = _digest([day.isoformat()] + [str(dims.get(k)) for k in ROW_KEYS])
            if _is_zero(metrics) and row_id not in old:
                continue
            digest = _digest(metrics)
            new[row_id] = [day.isoformat(), digest]
            if (old.get(row_id) or [None, None])[1] == digest:
                continue
            events.append((day, dict(
                dims, **metrics, report_date=day.isoformat(), row_id=row_id,
                ad_account_id=ad_account["id"], ad_account_name=ad_account.get("name"),
                collected_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"))))
    # Written only after every page arrived, so a failed page cannot cause duplicates.
    for day, event in events:
        emit(sourcetype, event, day_epoch(day))
    keep_from = (end - dt.timedelta(days=RECHECK_DAYS - 1)).isoformat()
    slot["rows"] = {k: v for k, v in dict(old, **new).items() if v[0] >= keep_from}
    slot["last_day"] = end.isoformat()
    ckpt.save()
    return len(events)


def collect_settings(ad_account, campaigns, ckpt, emit, now, logger):
    """Write campaign settings when they change, and at least once a day."""
    snap = Snapshots(ckpt, "ads_settings", now, emit, "apple:ads:change", "Apple Ads", "ads.apple.com")
    group = "campaigns:{}".format(ad_account["id"])
    for c in campaigns.values():
        event = {
            "campaign_id": c["id"], "campaign_name": c.get("name"), "app_id": c.get("promotedObjectId"),
            "status": c.get("status"), "display_status": c.get("displayStatus"),
            "system_status": c.get("systemStatus"), "system_status_reasons": c.get("systemStatusReasons"),
            "start_time": c.get("startTime"), "end_time": c.get("endTime"),
            "ad_account_id": ad_account["id"], "ad_account_name": ad_account.get("name"),
        }
        budget = _money(c.get("dailyBudget"))
        if budget:
            event.update(daily_budget=budget["amount"], currency=budget.get("currency"))
        about = {k: event.get(k) for k in ("campaign_id", "campaign_name", "app_id", "ad_account_id",
                                           "ad_account_name", "currency")}
        about.update(object=c.get("name"), object_id=c["id"], object_category="ad_campaign")
        # The system status is left out: it also changes by itself, for example when the budget is used up.
        snap.put(group, "{}:{}".format(ad_account["id"], c["id"]), SETTINGS_SOURCETYPE, event, about,
                 ("campaign_name", "status", "daily_budget", "currency", "start_time", "end_time"))
    snap.complete(group)
    return snap.save()
