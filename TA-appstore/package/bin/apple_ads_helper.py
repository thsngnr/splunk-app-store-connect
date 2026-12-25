import datetime as dt
import re

import import_declare_test  # noqa: F401  (sets sys.path for bundled libs)
from splunklib import modularinput as smi

import apple_ads_collectors as collectors
from apple_ads_client import AppleAdsClient
from apple_http import AppleAuthError, AppleError
from apple_input import days_setting, split_names, stream

HOST = "ads.apple.com"
SOURCETYPES = dict({k: v[0] for k, v in collectors.REPORTS.items()},
                   settings=collectors.SETTINGS_SOURCETYPE)


def validate_input(definition: smi.ValidationDefinition):
    return


def run_input(client, account_name, account, item, ckpt, emit, logger, now=None):
    """Collect every selected dataset. One failing dataset does not stop the others."""
    now = now or dt.datetime.now(dt.timezone.utc)
    backfill = days_setting(item, collectors.MAX_BACKFILL)
    wanted = set(re.findall(r"\d+", item.get("ad_account_ids") or ""))
    counts = {}
    ad_accounts = {str(a["id"]): a for a in client.ad_accounts()}
    for missing in sorted(wanted - set(ad_accounts)):
        logger.error("The key has no access to ad account %s", missing)
    for ad_id, ad_account in ad_accounts.items():
        if wanted and ad_id not in wanted:
            continue
        campaigns = None
        try:
            campaigns = {str(c["id"]): c for c in client.campaigns(ad_id)}
        except AppleAuthError:
            raise
        except AppleError as e:
            logger.error('exc_l="apple_ads_api_error" account=%s ad_account=%s dataset=campaign_list: %s',
                         account_name, ad_id, e)
        for dataset in split_names(item.get("datasets")):
            if campaigns is None and dataset != "campaigns":
                continue  # these need the campaign list; the next run reads the same days
            try:
                if dataset == "settings":
                    n = collectors.collect_settings(ad_account, campaigns, ckpt, emit, now, logger)
                elif dataset in collectors.REPORTS:
                    n = collectors.collect_report(client, dataset, ad_account, campaigns or {}, backfill,
                                                  ckpt, emit, now, logger)
                else:
                    logger.warning("Unknown dataset '%s' ignored", dataset)
                    continue
                counts[dataset] = counts.get(dataset, 0) + n
            except AppleAuthError:
                raise
            except AppleError as e:
                logger.error('exc_l="apple_ads_api_error" account=%s ad_account=%s dataset=%s: %s',
                             account_name, ad_id, dataset, e)
    return counts


def stream_events(inputs: smi.InputDefinition, event_writer: smi.EventWriter):
    stream(inputs, event_writer, HOST, "ads_account", SOURCETYPES,
           lambda a, proxy: AppleAdsClient(a.get("client_id"), a.get("team_id"), a.get("key_id"),
                                           a.get("private_key"), proxy_url=proxy),
           run_input)
