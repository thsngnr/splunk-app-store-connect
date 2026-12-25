"""The dashboard app: generated files are current, and everything they refer to exists."""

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


def test_nothing_is_shared_with_other_apps():
    """Another app may have macros or lookups with the same names."""
    assert "export = system" not in (APP / "metadata/default.meta").read_text()


def test_countries_and_lookups_exist():
    transforms = (APP / "default/transforms.conf").read_text()
    for name in set(re.findall(r"\blookup (\w+)", MACROS + "".join(p.read_text() for p in VIEWS.glob("*.xml")))):
        assert "[%s]" % name in transforms and (APP / "lookups" / (name + ".csv")).exists(), name
    with open(APP / "lookups/appstore_countries.csv") as f:
        rows = list(csv.DictReader(f))
    codes = {r["iso2"]: r["country"] for r in rows}
    assert len(codes) == len(rows) > 200 and codes["TR"] == "Turkey" and codes["US"] == "United States"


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
