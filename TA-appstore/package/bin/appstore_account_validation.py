"""Check a new or edited account against App Store Connect before it is saved."""

import logging

import import_declare_test  # noqa: F401  (sets sys.path for bundled libs)
from splunktaucclib.rest_handler.admin_external import AdminExternalHandler
from splunktaucclib.rest_handler.error import RestError

from appstore_connect_client import AppStoreClient, AppStoreError
from appstore_settings import get_account, get_proxy_url


def check_account(issuer_id, key_id, private_key, proxy=None, client_class=AppStoreClient):
    try:
        client_class(issuer_id, key_id, private_key, proxy_url=proxy).get("/v1/apps", {"limit": 1})
    except AppStoreError as e:
        if e.status == 401:
            message = "App Store Connect rejected the key. Check the Issuer ID, Key ID and .p8 file."
        elif e.status == 403:
            message = "The key is valid but may not list apps. Check its role in App Store Connect."
        else:
            message = "Could not check the account: {}".format(e)
        raise RestError(400, message) from e


class AccountHandler(AdminExternalHandler):
    def _check(self):
        session_key = self.getSessionKey()
        values = dict(self.payload)
        key = values.get("private_key")
        if not key or set(key) == {"*"}:  # unchanged on edit
            stored = get_account(session_key, self.callerArgs.id)
            values = dict(stored, **{k: v for k, v in values.items() if k != "private_key"})
        check_account(values.get("issuer_id"), values.get("key_id"), values.get("private_key"),
                      get_proxy_url(logging.getLogger(), session_key))

    def handleCreate(self, confInfo):
        self._check()
        AdminExternalHandler.handleCreate(self, confInfo)

    def handleEdit(self, confInfo):
        self._check()
        AdminExternalHandler.handleEdit(self, confInfo)
