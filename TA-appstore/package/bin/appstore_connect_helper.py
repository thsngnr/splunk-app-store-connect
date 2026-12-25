import datetime as dt
import re

import import_declare_test  # noqa: F401  (sets sys.path for bundled libs)
from splunklib import modularinput as smi

import appstore_collectors as collectors
from apple_http import AppleAuthError, AppleError
from appstore_connect_client import AppStoreClient
from apple_input import days_setting, split_names, stream
from appstore_settings import is_true

HOST = "appstoreconnect.apple.com"
# Sourcetype named in the add-on's own ingestion log, per dataset
LOG_SOURCETYPES = dict(
    {k: v[0] for k, v in collectors.DAILY_REPORTS.items()},
    analytics="apple:asc:analytics", reviews="apple:asc:review", inventory="apple:asc:version",
    access="apple:asc:user",
)


def validate_input(definition: smi.ValidationDefinition):
    return


def run_input(client, account_name, account, item, ckpt, emit, logger, now=None):
    """Collect every selected dataset. One failing dataset does not stop the others."""
    now = now or dt.datetime.now(dt.timezone.utc)
    datasets = split_names(item.get("datasets"))
    backfill = days_setting(item, 364)
    app_ids = re.findall(r"\d+", item.get("app_ids") or "")
    names = set(split_names(item.get("analytics_reports")) or collectors.DEFAULT_ANALYTICS)
    counts, apps = {}, None

    for dataset in datasets:
        try:
            if dataset in collectors.DAILY_REPORTS:
                n = collectors.collect_daily(client, dataset, account.get("vendor_number"), backfill,
                                             ckpt, emit, now, logger)
            elif dataset == "access":
                n = collectors.collect_access(client, ckpt, emit, now, logger)
            else:
                if apps is None:
                    apps = collectors.list_apps(client, app_ids)
                if dataset == "inventory":
                    n = collectors.collect_inventory(client, apps, ckpt, emit, now, logger,
                                                     all_apps=not app_ids)
                elif dataset == "reviews":
                    n = collectors.collect_reviews(client, apps, ckpt, emit, now, logger)
                elif dataset == "analytics":
                    n = collectors.collect_analytics(
                        client, apps, names, is_true(item.get("create_analytics_requests")),
                        backfill, ckpt, emit, now, logger)
                else:
                    logger.warning("Unknown dataset '%s' ignored", dataset)
                    continue
            counts[dataset] = n
        except AppleAuthError:
            raise
        except AppleError as e:
            logger.error('exc_l="appstore_api_error" account=%s dataset=%s: %s', account_name, dataset, e)
    return counts


def stream_events(inputs: smi.InputDefinition, event_writer: smi.EventWriter):
    stream(inputs, event_writer, HOST, "account", LOG_SOURCETYPES,
           lambda a, proxy: AppStoreClient(a.get("issuer_id"), a.get("key_id"), a.get("private_key"),
                                           proxy_url=proxy),
           run_input)
