"""The dashboard app: generated files are current, and everything they refer to exists."""

import configparser
import csv
import importlib.util
import json
import pathlib
import re
import xml.etree.ElementTree as ET

APP = pathlib.Path(__file__).parents[1] / "appstore_insights"
VIEWS = APP / "default/data/ui/views"
spec = importlib.util.spec_from_file_location("bd", APP / "tools/build_dashboards.py")
bd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bd)
MACROS = (APP / "default/macros.conf").read_text()


def definition(path):
    return json.loads(ET.parse(path).getroot().find("definition").text)


def test_views_are_generated_and_in_the_menu():
    names = {make().name for make in bd.ALL}
    assert names == {p.stem for p in VIEWS.glob("*.xml")}
    for make in bd.ALL:
        assert (VIEWS / (make().name + ".xml")).read_text() == make().xml()
    nav = {v.get("name") for v in ET.parse(APP / "default/data/ui/nav/default.xml").getroot().iter("view")}
    assert names | {"search"} == nav


def test_macros_tokens_and_links_exist():
    known = set(re.findall(r"^\[(\w+)", MACROS, re.M))
    assert set(re.findall(r"`(\w+)", MACROS)) <= known
    for path in VIEWS.glob("*.xml"):
        d = definition(path)
        tokens = {i["options"]["token"] for i in d["inputs"].values()}
        for ds in d["dataSources"].values():
            q = ds["options"]["query"]
            assert set(re.findall(r"`(\w+)", q)) <= known
            if ds["type"] == "ds.chain":
                assert ds["options"]["extend"] in d["dataSources"] and q.startswith("|")
            assert set(re.findall(r"\$(\w+)\$", q)) <= tokens, (path.name, q)
            assert q.count("[") == q.count("]") and q.count('"') % 2 == 0, q
        for v in d["visualizations"].values():
            assert v["dataSources"]["primary"] in d["dataSources"]
            for h in v["eventHandlers"]:
                if h["type"] == "drilldown.linkToDashboard":
                    assert (VIEWS / (h["options"]["dashboard"] + ".xml")).exists()


def test_panels_fill_the_grid_without_overlap():
    for path in VIEWS.glob("*.xml"):
        rows = {}
        for s in definition(path)["layout"]["structure"]:
            rows.setdefault(s["position"]["y"], []).append(s["position"])
        for y, panels in rows.items():
            assert sum(p["w"] for p in panels) == bd.W
            assert len({p["h"] for p in panels}) == 1


def test_rates():
    with open(APP / "lookups/appstore_currency_rates.csv") as f:
        rates = {r["currency"]: float(r["usd_rate"]) for r in csv.DictReader(f)}
    assert rates["USD"] == 1 and 0.5 < rates["EUR"] < 2 and 0 < rates["JPY"] < 0.05


def test_event_time_comes_from_the_add_on():
    """CURRENT would replace the report date with the time of collection."""
    props = (APP.parent / "TA-appstore/package/default/props.conf").read_text()
    assert props.count("DATETIME_CONFIG = NONE") == len(re.findall(r"^\[", props, re.M))


def test_only_detections_and_their_macro_are_shared():
    """Another app may have macros or lookups with the same names."""
    meta = (APP / "metadata/default.meta").read_text()
    shared = [part.split("]")[0] for part in meta.split("[")[1:] if "export = system" in part]
    assert shared == ["savedsearches", "macros/appstore_index"]
    used = set(re.findall(r"`(\w+)", (APP / "default/savedsearches.conf").read_text()))
    assert used == {"appstore_index"}


def test_countries_and_lookups_exist():
    transforms = (APP / "default/transforms.conf").read_text()
    for name in set(re.findall(r"\blookup (\w+)", MACROS + "".join(p.read_text() for p in VIEWS.glob("*.xml")))):
        assert "[%s]" % name in transforms and (APP / "lookups" / (name + ".csv")).exists(), name
    with open(APP / "lookups/appstore_countries.csv") as f:
        rows = list(csv.DictReader(f))
    codes = {r["iso2"]: r["country"] for r in rows}
    assert len(codes) == len(rows) > 200 and codes["TR"] == "Turkey" and codes["US"] == "United States"


def test_amounts_get_their_rate_from_the_automatic_lookups():
    """The macros use usd_rate and price_rate without a lookup command, so props.conf must add them."""
    props = (APP / "default/props.conf").read_text()
    ta = (APP.parent / "TA-appstore/package/default/props.conf").read_text()
    parts = dict(p.split("]", 1) for p in props.split("[")[1:])
    assert all("[%s]" % name in ta and "_" not in name for name in parts)
    for name in ("apple:asc:sales", "apple:asc:subscription", "apple:ads:campaign", "apple:ads:keyword", "apple:ads:searchterm"):
        assert "OUTPUT usd_rate\n" in parts[name], name
    assert "OUTPUT usd_rate AS price_rate" in parts["apple:asc:sales"]
    assert set(re.findall(r"= (appstore_\w+) ", props)) == set(re.findall(r"^\[(\w+)\]", (APP / "default/transforms.conf").read_text(), re.M))


def test_every_dataset_of_the_ads_macro_is_a_source_type():
    ta = (APP.parent / "TA-appstore/package/default/props.conf").read_text()
    for path in VIEWS.glob("*.xml"):
        for name in re.findall(r"`appstore_ads\((\w+)\)`", path.read_text()):
            assert "[apple:ads:%s]" % name in ta, (path.name, name)


def test_subscription_days_are_never_added_up():
    """Every report day holds all active subscriptions."""
    d = bd.subscriptions()
    for v in d.viz.values():
        q = d.ds[v["dataSources"]["primary"]]["options"]["query"]
        if q.startswith("|"):
            assert "report_date=last_day" in q or "timechart span=1d" in q, v["title"]


def test_no_commission_rate_is_assumed_and_income_tax_is_off_by_default():
    macros = (APP / "default/macros.conf").read_text()
    assert "[appstore_income_tax_percent]\ndefinition = 0\n" in macros
    sales = macros.split("[appstore_sales]")[1].split("\n[")[0]
    assert "abs(developer_proceeds)" in sales and not re.search(r"0\.(15|3|7|85)\b", sales)
    revenue = (APP / "default/data/ui/views/appstore_revenue.xml").read_text()
    assert "`appstore_income_tax_percent`" in revenue


def test_detections_are_off_and_complete():
    conf = configparser.RawConfigParser(strict=True, delimiters=("=",), interpolation=None)
    conf.optionxform = str
    conf.read(APP / "default/savedsearches.conf")
    known = set(re.findall(r"^\[(\w+)", MACROS, re.M))
    assert len(conf.sections()) == 5
    for name in conf.sections():
        s = conf[name]
        assert s["disabled"] == "1" and name.endswith(" - Rule")
        assert set(re.findall(r"`(\w+)", s["search"])) <= known
        for key in ("action.correlationsearch.annotations", "action.notable.param._entities",
                    "action.notable.param.drilldown_searches"):
            json.loads(s[key])
        # Every field that a finding shows or groups by comes out of the search
        used = set(re.findall(r"\$(\w+)\$", s["action.notable.param.rule_title"] + s["action.notable.param.rule_description"]))
        used |= {e["risk_object_field"] for e in json.loads(s["action.notable.param._entities"])}
        used |= set(re.split(r"[,\s]+", s["alert.suppress.fields"] + "," + s["action.notable.param.nes_fields"]))
        last = s["search"].split("|")[-1]
        assert used <= set(re.findall(r"\w+", last)), (name, used)


def test_addon_tags_point_to_eventtypes():
    default = APP.parent / "TA-appstore/package/default"
    types = set(re.findall(r"^\[(\w+)\]", (default / "eventtypes.conf").read_text(), re.M))
    assert set(re.findall(r"^\[eventtype=(\w+)\]", (default / "tags.conf").read_text(), re.M)) == types
    bin_dir = default.parent / "bin"
    written = set(re.findall(r'"(apple:[\w:]+)"', "".join(p.read_text() for p in bin_dir.glob("*.py"))))
    assert written == set(re.findall(r"^\[(apple:[\w:]+)\]", (default / "props.conf").read_text(), re.M))


def test_key_detection_matches_the_log_line():
    code = (APP.parent / "TA-appstore/package/bin/apple_input.py").read_text()
    assert 'exc_l="apple_auth_error" Apple rejected the account "%s"' in code
    assert r'rejected the account \"(?<account>[^\"]+)\"' in (APP / "default/savedsearches.conf").read_text()


def test_analytics_days_count_only_once():
    """Apple sends a day up to three times, each time with full totals."""
    macro = MACROS.split("[appstore_discovery]")[1].split("iseval")[0]
    assert "eventstats max(processing_date) as latest by app_id report_name date | where processing_date=latest" in macro
    for path in VIEWS.glob("*.xml"):
        for ds in definition(path)["dataSources"].values():
            assert "apple:asc:analytics" not in ds["options"]["query"], path.name  # always through the macro
