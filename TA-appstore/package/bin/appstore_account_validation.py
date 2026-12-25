"""Check a new or edited account with Apple before it is saved."""

import logging

import import_declare_test  # noqa: F401  (sets sys.path for bundled libs)
from splunktaucclib.rest_handler.admin_external import AdminExternalHandler
from splunktaucclib.rest_handler.error import RestError

from apple_ads_client import AppleAdsClient
from apple_http import AppleAuthError, AppleError
from appstore_connect_client import AppStoreClient
from appstore_settings import get_account, get_proxy_url


def check_account(issuer_id, key_id, private_key, proxy=None, client_class=AppStoreClient):
    try:
        client_class(issuer_id, key_id, private_key, proxy_url=proxy).get("/v1/apps", {"limit": 1})
    except AppleError as e:
        if e.status == 401:
            message = "App Store Connect rejected the key. Check the Issuer ID, Key ID and .p8 file."
        elif e.status == 403:
            message = "The key is valid but may not list apps. Check its role in App Store Connect."
        else:
            message = "Could not check the account: {}".format(e)
        raise RestError(400, message) from e


def check_ads_account(client_id, team_id, key_id, private_key, proxy=None, client_class=AppleAdsClient):
    try:
        accounts = client_class(client_id, team_id, key_id, private_key, proxy_url=proxy).ad_accounts()
    except AppleAuthError as e:
        if e.status is None:  # the key file could not be read
            raise RestError(400, str(e)) from e
        raise RestError(400, "Apple Ads rejected the account. Check the Client ID, Team ID, Key ID and that "
                             "the private key belongs to the public key saved in Apple Ads.") from e
    except AppleError as e:
        raise RestError(400, "Could not check the account: {}".format(e)) from e
    if not accounts:
        raise RestError(400, "The key works but has no access to an ad account.")


class _CheckedHandler(AdminExternalHandler):
    kind = None

    def _verify(self, values, proxy):
        raise NotImplementedError

    def _check(self):
        session_key = self.getSessionKey()
        values = dict(self.payload)
        key = values.get("private_key")
        if not key or set(key) == {"*"}:  # unchanged on edit
            stored = get_account(session_key, self.callerArgs.id, self.kind)
            values = dict(stored, **{k: v for k, v in values.items() if k != "private_key"})
        self._verify(values, get_proxy_url(logging.getLogger(), session_key))

    def handleCreate(self, confInfo):
        self._check()
        AdminExternalHandler.handleCreate(self, confInfo)

    def handleEdit(self, confInfo):
        self._check()
        AdminExternalHandler.handleEdit(self, confInfo)


class AccountHandler(_CheckedHandler):
    kind = "account"

    def _verify(self, v, proxy):
        check_account(v.get("issuer_id"), v.get("key_id"), v.get("private_key"), proxy)


class AdsAccountHandler(_CheckedHandler):
    kind = "ads_account"

    def _verify(self, v, proxy):
        check_ads_account(v.get("client_id"), v.get("team_id"), v.get("key_id"), v.get("private_key"), proxy)
