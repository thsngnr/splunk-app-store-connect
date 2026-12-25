"""Read the add-on's settings from splunkd."""

import urllib.parse

from solnlib import conf_manager

ADDON_NAME = "TA-appstore"
CONF_PREFIX = "ta_appstore"
SETTINGS = CONF_PREFIX + "_settings"


def get_account(session_key, name, kind="account"):
    """kind is the Configuration tab: "account" (App Store Connect) or "ads_account"."""
    conf = "{}_{}".format(CONF_PREFIX, kind)
    cfm = conf_manager.ConfManager(
        session_key, ADDON_NAME,
        realm="__REST_CREDENTIAL__#{}#configs/conf-{}".format(ADDON_NAME, conf))
    return cfm.get_conf(conf).get(name)


def is_true(value):
    return str(value).strip().lower() in ("1", "true", "yes", "t", "y")


def proxy_url(settings):
    """Build a proxy URL from the Proxy tab, or None if it is switched off."""
    if not is_true(settings.get("proxy_enabled")) or not settings.get("proxy_url"):
        return None
    scheme = settings.get("proxy_type") or "http"
    if scheme == "socks5" and is_true(settings.get("proxy_rdns")):
        scheme = "socks5h"
    auth = ""
    if settings.get("proxy_username"):
        auth = "{}:{}@".format(
            urllib.parse.quote(settings["proxy_username"], safe=""),
            urllib.parse.quote(settings.get("proxy_password") or "", safe=""))
    port = ":{}".format(settings["proxy_port"]) if settings.get("proxy_port") else ""
    return "{}://{}{}{}".format(scheme, auth, settings["proxy_url"], port)


def get_proxy_url(logger, session_key):
    return proxy_url(conf_manager.get_proxy_dict(logger, session_key, ADDON_NAME, SETTINGS) or {})
