"""End to end through the built package: modular input XML out, account check on save.

Run ./build.sh first; skipped when there is no build.
"""
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).parents[1] / "build/TA-appstore"
pytestmark = pytest.mark.skipif(not ROOT.exists(), reason="run ./build.sh first")

INPUT = r'''
import io, sys
sys.path.insert(0, "bin")
import import_declare_test
import appstore_connect_helper as h
from splunklib import modularinput as smi
import tempfile

class Client:
    rate_limit = None
    def __init__(self, *a, **k): pass
    def items(self, path, params=None):
        return iter([{"id": "11", "attributes": {"name": "D\u00e9mo", "bundleId": "x"}}] if path == "/v1/apps" else [])
    def pages(self, path, params=None):
        yield {"data": []}
    def sales_report(self, *a):
        return "Title\tUnits\nA & <b>\t2\n"

class L:
    def __getattr__(self, n): return lambda *a, **k: sys.stderr.write(repr((n, a, k)) + "\n")
h.AppStoreClient = Client
h.logger_for_input = lambda n: L()
h.get_account = lambda s, n: {"vendor_number": "1"}
h.get_proxy_url = lambda l, s: None
h.conf_manager.get_log_level = lambda **k: "INFO"
d = smi.InputDefinition()
d.metadata = {"session_key": "x", "checkpoint_dir": tempfile.mkdtemp()}
d.inputs = {"appstore_connect://one": {"account": "acc", "datasets": "sales|inventory|reviews", "index": "i", "backfill_days": "2"}}
h.stream_events(d, smi.EventWriter(sys.stdout, sys.stderr))
'''

ACCOUNT = r'''
import sys, types
try:
    import splunk
except ImportError:  # outside Splunk: stub the two modules the REST handler imports
    sp, ad, rest = types.ModuleType("splunk"), types.ModuleType("splunk.admin"), types.ModuleType("splunk.rest")
    ad.MConfigHandler, ad.CONTEXT_APP_ONLY = object, 1
    sp.admin, sp.rest = ad, rest
    sys.modules.update({"splunk": sp, "splunk.admin": ad, "splunk.rest": rest})
sys.path.insert(0, "bin")
import import_declare_test
import appstore_account_validation as v
from appstore_connect_client import AppStoreAuthError
from splunktaucclib.rest_handler.error import RestError
class Bad:
    def __init__(self, *a, **k): pass
    def get(self, *a): raise AppStoreAuthError("x", 401)
try:
    v.check_account("i", "k", "p", client_class=Bad)
except RestError as e:
    print("REFUSED", e)
'''


def run(code):
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)


def test_events_are_written_as_xml():
    p = run(INPUT)
    assert "log_exception" not in p.stderr and "Traceback" not in p.stderr, p.stderr
    assert p.stdout.count("<event") == 3, p.stdout + p.stderr
    assert "<sourcetype>apple:asc:sales</sourcetype>" in p.stdout
    assert '"account":"acc"' in p.stdout and "A &amp; &lt;b&gt;" in p.stdout


def test_bad_account_is_refused():
    p = run(ACCOUNT)
    assert "REFUSED" in p.stdout and "rejected the key" in p.stdout, p.stdout + p.stderr
