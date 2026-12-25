"""What both modular inputs share: settings, logging, checkpoint and event writing."""

import json
import re

from solnlib import conf_manager, log
from splunklib import modularinput as smi

from appstore_collectors import Checkpoint
from appstore_settings import ADDON_NAME, SETTINGS, get_account, get_proxy_url
from apple_http import AppleAuthError


def logger_for_input(name):
    return log.Logs().get_logger("{}_{}".format(ADDON_NAME.lower(), name))


def split_names(value):
    return [n.strip() for n in re.split(r"[\r\n|]+", value or "") if n.strip()]


def days_setting(item, maximum):
    return min(max(int(float(item.get("backfill_days") or 30)), 1), maximum)


def stream(inputs, event_writer, host, account_kind, sourcetypes, make_client, run_input):
    session_key = inputs.metadata["session_key"]
    for input_name, item in inputs.inputs.items():
        name = input_name.split("/")[-1]
        logger = logger_for_input(name)
        try:
            logger.setLevel(conf_manager.get_log_level(
                logger=logger, session_key=session_key, app_name=ADDON_NAME, conf_name=SETTINGS))
            log.modular_input_start(logger, name)
            account_name = item.get("account")
            account = get_account(session_key, account_name, account_kind)
            client = make_client(account, get_proxy_url(logger, session_key))

            def emit(sourcetype, payload, epoch, item=item, source=input_name, account=account_name):
                event = {k: v for k, v in payload.items() if v is not None}
                event["account"] = account
                event_writer.write_event(smi.Event(
                    data=json.dumps(event, ensure_ascii=False, separators=(",", ":")),
                    time="{:.3f}".format(epoch), index=item.get("index"), host=host,
                    source=source, sourcetype=sourcetype))

            # The input kind is part of the name: both kinds may have an input called "test".
            scheme = input_name.split("://")[0]
            ckpt = Checkpoint(inputs.metadata["checkpoint_dir"], name, scheme)
            counts = run_input(client, account_name, account, item, ckpt, emit, logger)
            for dataset, n in counts.items():
                log.events_ingested(logger, input_name, sourcetypes[dataset], n,
                                    item.get("index"), account=account_name)
            logger.info("rate_limit=%s", client.rate_limit)
            log.modular_input_end(logger, name)
        except AppleAuthError as e:
            logger.error('exc_l="apple_auth_error" Apple rejected the account "%s": %s',
                         item.get("account"), e)
        except Exception as e:
            log.log_exception(logger, e, "apple_input_error",
                              msg_before="Collecting data for {} failed: ".format(name))
