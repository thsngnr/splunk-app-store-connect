import datetime as dt
import json
import logging
import re

import import_declare_test  # noqa: F401  (sets sys.path for bundled libs)
from solnlib import conf_manager, log
from splunklib import modularinput as smi

import appstore_collectors as collectors
from appstore_connect_client import AppStoreAuthError, AppStoreClient, AppStoreError
from appstore_settings import ADDON_NAME, SETTINGS, get_account, get_proxy_url, is_true

HOST = "appstoreconnect.apple.com"
# Sourcetype named in the add-on's own ingestion log, per dataset
LOG_SOURCETYPES = dict(
    {k: v[0] for k, v in collectors.DAILY_REPORTS.items()},
    analytics="apple:asc:analytics", reviews="apple:asc:review", inventory="apple:asc:version",
)


def logger_for_input(name) -> logging.Logger:
    return log.Logs().get_logger("{}_{}".format(ADDON_NAME.lower(), name))


def validate_input(definition: smi.ValidationDefinition):
    return


def split_names(value):
    return [n.strip() for n in re.split(r"[\r\n|]+", value or "") if n.strip()]


def run_input(client, account_name, account, item, ckpt, emit, logger, now=None):
    """Collect every selected dataset. One failing dataset does not stop the others."""
    now = now or dt.datetime.now(dt.timezone.utc)
    datasets = split_names(item.get("datasets"))
    backfill = min(max(int(float(item.get("backfill_days") or 30)), 1), 364)
    app_ids = re.findall(r"\d+", item.get("app_ids") or "")
    names = set(split_names(item.get("analytics_reports")) or collectors.DEFAULT_ANALYTICS)
    counts, apps = {}, None

    def tagged(sourcetype, payload, epoch):
        emit(sourcetype, dict(payload, account=account_name), epoch)

    for dataset in datasets:
        try:
            if dataset in collectors.DAILY_REPORTS:
                n = collectors.collect_daily(client, dataset, account.get("vendor_number"), backfill,
                                             ckpt, tagged, now, logger)
            else:
                if apps is None:
                    apps = collectors.list_apps(client, app_ids)
                if dataset == "inventory":
                    n = collectors.collect_inventory(client, apps, ckpt, tagged, now, logger)
                elif dataset == "reviews":
                    n = collectors.collect_reviews(client, apps, ckpt, tagged, now, logger)
                elif dataset == "analytics":
                    n = collectors.collect_analytics(
                        client, apps, names, is_true(item.get("create_analytics_requests")),
                        backfill, ckpt, tagged, now, logger)
                else:
                    logger.warning("Unknown dataset '%s' ignored", dataset)
                    continue
            counts[dataset] = n
        except AppStoreAuthError:
            raise
        except AppStoreError as e:
            logger.error('exc_l="appstore_api_error" account=%s dataset=%s: %s', account_name, dataset, e)
    return counts


def stream_events(inputs: smi.InputDefinition, event_writer: smi.EventWriter):
    session_key = inputs.metadata["session_key"]
    for input_name, item in inputs.inputs.items():
        name = input_name.split("/")[-1]
        logger = logger_for_input(name)
        try:
            logger.setLevel(conf_manager.get_log_level(
                logger=logger, session_key=session_key, app_name=ADDON_NAME, conf_name=SETTINGS))
            log.modular_input_start(logger, name)
            account_name = item.get("account")
            account = get_account(session_key, account_name)
            client = AppStoreClient(account.get("issuer_id"), account.get("key_id"),
                                    account.get("private_key"), proxy_url=get_proxy_url(logger, session_key))

            def emit(sourcetype, payload, epoch, item=item, source=input_name):
                event_writer.write_event(smi.Event(
                    data=json.dumps({k: v for k, v in payload.items() if v is not None},
                                    ensure_ascii=False, separators=(",", ":")),
                    time="{:.3f}".format(epoch), index=item.get("index"), host=HOST,
                    source=source, sourcetype=sourcetype))

            ckpt = collectors.Checkpoint(inputs.metadata["checkpoint_dir"], name)
            counts = run_input(client, account_name, account, item, ckpt, emit, logger)
            for dataset, n in counts.items():
                log.events_ingested(logger, input_name, LOG_SOURCETYPES[dataset], n,
                                    item.get("index"), account=account_name)
            logger.info("rate_limit=%s", client.rate_limit)
            log.modular_input_end(logger, name)
        except AppStoreAuthError as e:
            logger.error('exc_l="appstore_auth_error" App Store Connect rejected the account "%s": %s',
                         item.get("account"), e)
        except Exception as e:
            log.log_exception(logger, e, "appstore_input_error",
                              msg_before="Collecting App Store Connect data for {} failed: ".format(name))
