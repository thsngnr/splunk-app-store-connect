#!/usr/bin/env python3
"""Generate the Dashboard Studio views: python3 tools/build_dashboards.py"""

import json
import os
from xml.sax.saxutils import escape

APP = "appstore_insights"
VIEWS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "default", "data", "ui", "views")
W = 1440

SV, LINE, COL, BAR, TABLE = ("splunk." + t for t in ("singlevalue", "line", "column", "bar", "table"))
PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
COLORS = {"First downloads": "#257de0", "Redownloads": "#00b894", "Proceeds": "#6a4ce2", "Ad spend": "#f47230"}
NUM = {"numberPrecision": 0}
USD = {"numberPrecision": 2, "unit": "$", "unitPosition": "before"}
PCT = {"numberPrecision": 1, "unit": "%"}
PLAIN = {"xAxisTitleVisibility": "hide", "yAxisTitleVisibility": "hide"}
ONE = dict(PLAIN, legendDisplay="off", seriesColors=PALETTE)
MANY = dict(PLAIN, legendDisplay="bottom", seriesColors=PALETTE)
STACK = dict(MANY, stackMode="stacked")
NAMED = dict(PLAIN, legendDisplay="bottom", seriesColorsByField=COLORS)

BY_APP = ' | search app="$app$"'
SALES = "`appstore_sales`" + BY_APP
ESTIMATE = "Estimate from stored exchange rates"


def ads(dataset):
    return "`appstore_ads(%s)`" % dataset + BY_APP + ' campaign_name="$campaign$"'


def total(field, where=""):
    # The count gives a row, and so a zero, when there is no data at all.
    return "| %sstats sum(%s) as n count as rows | eval n=coalesce(n, 0) | fields n" % ("search %s | " % where if where else "", field)


SPLIT = (' eval first=if(kind="First download", units, 0), again=if(kind="Redownload", units, 0),'
         ' updates=if(kind="Update", units, 0), purchases=if(kind="Purchase", units, 0) |')
PER_DAY = " | bin _time span=1d | stats "


class Dash:
    def __init__(self, name, title, description, by_app=True):
        self.name, self.title, self.description = name, title, description
        self.viz, self.ds, self.inputs, self.structure = {}, {}, {}, []
        self.y = self.n = 0
        self.inputs["input_time"] = {
            "type": "input.timerange", "title": "Time range",
            "options": {"token": "global_time", "defaultValue": "-30d@d,now"}}
        if by_app:
            self.dropdown("app", "App", "`appstore_apps` | stats count by app_name | fields app_name", "app_name")

    def dropdown(self, token, title, query, field):
        ds = "ds_" + token
        self.ds[ds] = {"type": "ds.search", "name": title, "options": {"query": query}}
        column = '>primary | seriesByName("%s") | renameSeries("%s") | formatByType(formattedConfig)'
        self.inputs["input_" + token] = {
            "type": "input.dropdown", "title": title, "dataSources": {"primary": ds},
            "options": {"items": ">frame(label, value) | prepend(formattedStatics) | objects()",
                        "token": token, "defaultValue": "*"},
            "context": {"formattedConfig": {"number": {"prefix": ""}},
                        "formattedStatics": ">statics | formatByType(formattedConfig)",
                        "statics": [["All"], ["*"]],
                        "label": column % (field, "label"), "value": column % (field, "value")}}

    def base(self, query):
        """One search that several panels share. Their queries then start with "|"."""
        self.ds["ds_base"] = {"type": "ds.search", "name": "Shared data", "options": {"query": query}}

    def row(self, h, *panels):
        """panels: (type, title, query, options[, width share[, description]])"""
        x = 0
        for i, p in enumerate(panels):
            vtype, title, query, options = p[:4]
            share = p[4] if len(p) > 4 and p[4] else 1 / len(panels)
            w = round(W * share) if i < len(panels) - 1 else W - x
            self.n += 1
            ds, key = "ds_%d" % self.n, "viz_%d" % self.n
            if query.startswith("| ") and "ds_base" in self.ds:
                self.ds[ds] = {"type": "ds.chain", "name": title, "options": {"extend": "ds_base", "query": query}}
            else:
                self.ds[ds] = {"type": "ds.search", "name": title, "options": {"query": query}}
            self.viz[key] = {
                "type": vtype, "title": title, "options": options, "dataSources": {"primary": ds},
                "eventHandlers": [{"type": "drilldown.linkToSearch", "options": {"type": "auto", "newTab": True}}]}
            if len(p) > 5:
                self.viz[key]["description"] = p[5]
            self.structure.append({"item": key, "type": "block", "position": {"x": x, "y": self.y, "w": w, "h": h}})
            x += w
        self.y += h

    def drill(self, title, dashboard, **tokens):
        """Open another dashboard with the clicked row."""
        tokens = dict({"global_time.earliest": "$global_time.earliest$",
                       "global_time.latest": "$global_time.latest$"}, **tokens)
        found = [v for v in self.viz.values() if v["title"] == title]
        assert len(found) == 1, title
        found[0]["eventHandlers"] = [{"type": "drilldown.linkToDashboard", "options": {
            "app": APP, "dashboard": dashboard, "newTab": False,
            "tokens": [{"token": k, "value": v} for k, v in tokens.items()]}}]

    def xml(self):
        times = {"earliest": "$global_time.earliest$", "latest": "$global_time.latest$"}
        body = json.dumps({
            "title": self.title, "description": self.description, "inputs": self.inputs,
            "dataSources": self.ds, "visualizations": self.viz,
            "defaults": {"dataSources": {"ds.search": {"options": {"queryParameters": times}}}},
            "layout": {"type": "grid", "options": {"width": W, "height": self.y},
                       "structure": self.structure, "globalInputs": list(self.inputs)}}, indent=2)
        assert "]]>" not in body
        return ('<dashboard version="2" theme="light">\n  <label>%s</label>\n  <description>%s</description>\n'
                "  <definition><![CDATA[\n%s\n  ]]></definition>\n</dashboard>\n"
                % (escape(self.title), escape(self.description), body))


def overview():
    d = Dash("appstore_overview", "Overview", "Downloads, proceeds, ad spend and ratings of your apps.")
    # Sales and ad spend together, because some panels compare the two.
    d.base(SALES + " | append [search `appstore_ads(campaign)`" + BY_APP + ' | eval kind="Ad"]'
           ' | fillnull value="-" country_code' + PER_DAY + "sum(units) as units sum(proceeds_usd) as proceeds_usd"
           " sum(spend_usd) as spend_usd sum(total_installs) as total_installs by _time app kind country_code")
    d.row(130,
          (SV, "First downloads", total("units", 'kind="First download"'), NUM),
          (SV, "Proceeds (USD)", total("proceeds_usd"), USD, None, ESTIMATE),
          (SV, "Purchases", total("units", 'kind="Purchase"'), NUM),
          (SV, "Ad spend (USD)", total("spend_usd"), USD, None, ESTIMATE),
          (SV, "Installs from ads", total("total_installs"), NUM),
          (SV, "New reviews", "`appstore_reviews`" + BY_APP + " | stats count as n", NUM))
    d.row(300,
          (COL, "Downloads per day", "|" + SPLIT + ' timechart span=1d sum(first) as "First downloads" sum(again) as Redownloads | fillnull',
           dict(NAMED, stackMode="stacked")),
          (COL, "Proceeds and ad spend per day (USD)",
           '| timechart span=1d sum(proceeds_usd) as Proceeds sum(spend_usd) as "Ad spend" | fillnull', NAMED, None, ESTIMATE))
    d.row(340,
          (TABLE, "Apps", "|" + SPLIT +
           " stats sum(first) as first sum(again) as again sum(updates) as updates sum(purchases) as purchases"
           " sum(proceeds_usd) as proceeds sum(spend_usd) as spend by app | fillnull first again updates purchases proceeds spend"
           " | eval difference=round(proceeds-spend, 2), proceeds=round(proceeds, 2), spend=round(spend, 2) | sort - first"
           ' | rename app as App first as "First downloads" again as Redownloads updates as Updates purchases as Purchases'
           ' proceeds as "Proceeds (USD)" spend as "Ad spend (USD)" difference as "Proceeds minus ads (USD)"',
           {"count": 10}, 0.68),
          (BAR, "Countries by first downloads", '| search kind="First download"'
           ' | stats sum(units) as "First downloads" by country_code | sort 10 - "First downloads"', ONE))
    d.row(260, (TABLE, "Latest reviews", "`appstore_reviews`" + BY_APP +
                ' | sort 20 - _time | eval Date=strftime(_time, "%F") | table Date app rating territory title body response'
                " | rename app as App rating as Rating territory as Country title as Title body as Review response as Answer",
                {"count": 5}))
    d.drill("Apps", "appstore_downloads", app="row.App.value")
    return d


def revenue():
    d = Dash("appstore_revenue", "Revenue", "Proceeds after Apple's commission, by app, product, country and currency.")
    d.base(SALES + ' (kind="Purchase" OR proceeds_local!=0)'
           ' | eval paid=if(proceeds_local!=0, units, 0), refunded=if(units<0, abs(units), 0)'
           ' | fillnull value="-" title country_code currency_of_proceeds' + PER_DAY + "sum(units) as units sum(paid) as paid"
           " sum(refunded) as refunded sum(proceeds_local) as proceeds_local sum(proceeds_usd) as proceeds_usd"
           " latest(usd_rate) as usd_rate by _time app title country_code currency_of_proceeds")
    d.row(130,
          (SV, "Proceeds (USD)", total("proceeds_usd"), USD, None, ESTIMATE),
          (SV, "Paid units", total("paid"), NUM),
          (SV, "Countries with proceeds", "| search paid!=0 | stats dc(country_code) as n", NUM),
          (SV, "Refunded units", total("refunded"), NUM))
    d.row(300, (COL, "Proceeds per day by app (USD)", "| search paid!=0 | timechart span=1d limit=7 sum(proceeds_usd) by app | fillnull",
                STACK, None, ESTIMATE))
    d.row(340,
          (TABLE, "Products", "| stats sum(units) as units sum(proceeds_usd) as proceeds by app title"
           " | eval proceeds=round(proceeds, 2) | sort - proceeds"
           ' | rename app as App title as Product units as Units proceeds as "Proceeds (USD)"', {"count": 10}, 0.5),
          (BAR, "Countries by proceeds (USD)", "| search paid!=0 | stats sum(proceeds_usd) as proceeds by country_code | sort 10 - proceeds"
           ' | eval proceeds=round(proceeds, 2) | rename proceeds as "Proceeds (USD)"', ONE))
    d.row(340, (TABLE, "Proceeds by currency", "| search paid!=0 | stats sum(paid) as units sum(proceeds_local) as local"
                " latest(usd_rate) as rate sum(proceeds_usd) as usd by currency_of_proceeds"
                " | eval local=round(local, 2), usd=round(usd, 2) | sort - usd"
                " | rename currency_of_proceeds as Currency units as Units local as Proceeds rate as \"USD rate\""
                ' usd as "Proceeds (USD)"', {"count": 10}, None,
                "A currency without a USD rate is missing from the USD totals. Add it to the lookup appstore_currency_rates."))
    return d


def downloads():
    d = Dash("appstore_downloads", "Downloads", "First downloads, redownloads and updates by app, country, device and version.")
    d.base(SALES + ' kind IN ("First download", "Redownload", "Update") | fillnull value="-" country_code device version' + PER_DAY +
           "sum(units) as units max(report_date) as report_date by _time app kind country_code device version")
    first = '| search kind="First download"'
    d.row(130, *[(SV, title, total("units", 'kind="%s"' % kind), NUM) for title, kind in (
        ("First downloads", "First download"), ("Redownloads", "Redownload"), ("Updates", "Update"))])
    d.row(300, (COL, "First downloads per day by app", first + " | timechart span=1d limit=7 sum(units) by app | fillnull", STACK))
    d.row(320,
          (BAR, "Countries", first + ' | stats sum(units) as "First downloads" by country_code | sort 15 - "First downloads"', ONE),
          (BAR, "Devices", first + ' | stats sum(units) as "First downloads" by device | sort - "First downloads"', ONE))
    d.row(340, (TABLE, "App versions", "|" + SPLIT +
                " stats sum(first) as first sum(again) as again sum(updates) as updates max(report_date) as last by app version"
                " | sort 0 app - last - version"
                ' | rename app as App version as Version first as "First downloads" again as Redownloads updates as Updates last as "Last day"',
                {"count": 10}))
    return d


def ad_performance():
    d = Dash("appstore_ads", "Ad Performance", "Apple Ads spend and results by campaign, keyword and search term.")
    d.dropdown("campaign", "Campaign", "`appstore_index` sourcetype=apple:ads:campaign_settings earliest=-8d@d latest=now"
               " | stats count by campaign_name | fields campaign_name", "campaign_name")
    d.base(ads("campaign") + PER_DAY + "sum(spend_usd) as spend_usd sum(impressions) as impressions sum(taps) as taps"
           " sum(total_installs) as total_installs by _time app campaign_name")
    sums = "| stats sum(spend_usd) as spend sum(impressions) as impressions sum(taps) as taps sum(total_installs) as installs"
    rates = (" | eval cpi=if(installs>0, round(spend/installs, 2), null()), cpt=if(taps>0, round(spend/taps, 2), null()),"
             " ttr=if(impressions>0, round(100*taps/impressions, 1), null()), spend=round(spend, 2) | sort - spend")
    names = (' | rename app as App campaign_name as Campaign ad_group_name as "Ad group" keyword as Keyword match_type as Match'
             ' search_term as "Search term" spend as "Spend (USD)" impressions as Impressions taps as Taps installs as Installs'
             ' cpi as "Cost per install (USD)" cpt as "Cost per tap (USD)" ttr as "Tap rate (%)"')
    d.row(130,
          (SV, "Spend (USD)", sums + " | fields spend | fillnull spend", USD, None, ESTIMATE),
          (SV, "Impressions", sums + " | fields impressions | fillnull impressions", NUM),
          (SV, "Taps", sums + " | fields taps | fillnull taps", NUM),
          (SV, "Tap rate", sums + " | eval n=round(100*taps/impressions, 1) | fields n", PCT),
          (SV, "Installs", sums + " | fields installs | fillnull installs", NUM),
          (SV, "Cost per install (USD)", sums + " | eval n=round(spend/installs, 2) | fields n", USD))
    d.row(300,
          (COL, "Spend per day by campaign (USD)", "| timechart span=1d limit=7 sum(spend_usd) by campaign_name | fillnull",
           STACK, None, ESTIMATE),
          (COL, "Installs per day by campaign", "| timechart span=1d limit=7 sum(total_installs) by campaign_name | fillnull", STACK))
    d.row(260, (TABLE, "Campaigns", sums + " by app campaign_name" + rates + names, {"count": 10}))
    d.row(400, (TABLE, "Keywords", ads("keyword") + " " + sums + " by campaign_name keyword match_type" + rates + names, {"count": 10}))
    d.row(400, (TABLE, "Search terms", ads("search_term") + ' | fillnull value="(not shown by Apple)" search_term '
           + sums + " by campaign_name search_term" + rates + names, {"count": 10}))
    d.row(220, (TABLE, "Campaign status and budget", "`appstore_index` sourcetype=apple:ads:campaign_settings"
                " | dedup campaign_id sortby - _time | search campaign_name=\"$campaign$\""
                ' | eval Seen=strftime(_time, "%F %H:%M"), system_status_reasons=mvjoin(\'system_status_reasons{}\', ", ")'
                " | table campaign_name status display_status daily_budget currency system_status_reasons Seen"
                " | rename campaign_name as Campaign status as Status display_status as Delivery daily_budget as \"Daily budget\""
                " currency as Currency system_status_reasons as Reasons", {"count": 5}))
    return d


def reviews():
    d = Dash("appstore_reviews", "Reviews and Versions", "Customer reviews and the App Store status of every version.")
    d.base("`appstore_reviews`" + BY_APP + " | table _time app rating territory reviewer title body response")
    d.row(130,
          (SV, "Reviews", "| stats count as n", NUM),
          (SV, "Average rating", "| stats avg(rating) as n", {"numberPrecision": 1}, None, "Reviews with text only, not all ratings."),
          (SV, "Low ratings (1 or 2)", "| search rating<=2 | stats count as n", NUM),
          (SV, "Without an answer", "| where isnull(response) | stats count as n", NUM))
    d.row(260,
          (COL, "Reviews per day", "| timechart span=1d count as Reviews", ONE, 0.6),
          (BAR, "Ratings", "| chart count as Reviews over rating | sort - rating", ONE))
    d.row(340, (TABLE, "All reviews", '| sort 200 - _time | eval Date=strftime(_time, "%F")'
                " | table Date app rating territory reviewer title body response"
                " | rename app as App rating as Rating territory as Country reviewer as Reviewer title as Title body as Review response as Answer",
                {"count": 10}))
    d.row(340, (TABLE, "Latest versions", "`appstore_index` sourcetype=apple:asc:version earliest=-8d@d latest=now"
                " | dedup version_id sortby - _time | rename app_name as app" + BY_APP +
                " | sort 0 - created_date | dedup 2 app platform | eval created_date=substr(created_date, 1, 10)"
                " | table app platform version state release_type created_date | sort app platform - created_date"
                " | rename app as App platform as Platform version as Version state as Status release_type as Release created_date as Created",
                {"count": 15}))
    return d


def data_check():
    d = Dash("appstore_data_check", "Data Check", "What arrives, what is missing and what went wrong.", by_app=False)
    d.row(340, (TABLE, "Collected data", "`appstore_index` sourcetype IN (apple:asc:*, apple:ads:*)"
                " | stats count min(report_date) as first max(report_date) as last max(_indextime) as arrived values(index) as index"
                ' by sourcetype account | eval arrived=strftime(arrived, "%F %T"), index=mvjoin(index, ", ")'
                " | rename sourcetype as Sourcetype account as Account count as Events first as \"First report day\""
                ' last as "Last report day" arrived as "Last arrival" index as Index', {"count": 15}))
    d.row(260, (TABLE, "Currencies without a USD rate", "`appstore_index` (sourcetype=apple:asc:sales OR sourcetype=apple:ads:campaign)"
                " | eval cur=coalesce(currency_of_proceeds, currency), amount=coalesce(units*abs(developer_proceeds), local_spend)"
                " | lookup appstore_currency_rates currency AS cur OUTPUT usd_rate | where amount!=0 AND isnull(usd_rate)"
                " | stats count sum(amount) as amount by sourcetype cur"
                " | rename sourcetype as Sourcetype cur as Currency count as Rows amount as Amount",
                {"count": 5}, 0.5, "These amounts are missing from the USD totals. An empty table is good."),
          (TABLE, "Exchange rates in use", "| inputlookup appstore_currency_rates | rename currency as Currency usd_rate as \"USD rate\""
           " rate_date as Date rate_source as Source", {"count": 5}))
    d.row(300, (TABLE, "Errors and warnings of the add-on", "index=_internal source=*ta-appstore* (log_level=ERROR OR log_level=WARNING)"
                ' | eval Time=strftime(_time, "%F %T") | sort 100 - _time | table Time log_level _raw'
                " | rename log_level as Level _raw as Message", {"count": 5}, None,
                "Needs permission to search the index _internal."))
    return d


ALL = (overview, revenue, downloads, ad_performance, reviews, data_check)

if __name__ == "__main__":
    os.makedirs(VIEWS, exist_ok=True)
    for make in ALL:
        dash = make()
        with open(os.path.join(VIEWS, dash.name + ".xml"), "w", encoding="utf-8") as f:
            f.write(dash.xml())
        print(dash.name, len(dash.viz), "panels")
