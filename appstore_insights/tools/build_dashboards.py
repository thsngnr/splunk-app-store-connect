#!/usr/bin/env python3
"""Generate the Dashboard Studio views: python3 tools/build_dashboards.py"""

import json
import os
from xml.sax.saxutils import escape

APP = "appstore_insights"
VIEWS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "default", "data", "ui", "views")
W = 1440

SV, LINE, AREA, COL, BAR, PIE, MAP, TABLE = (
    "splunk." + t for t in ("singlevalue", "line", "area", "column", "bar", "pie", "map", "table"))
PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
COLORS = {"First downloads": "#257de0", "Redownloads": "#00b894", "Proceeds": "#6a4ce2", "Ad spend": "#f47230"}
NUM = {"numberPrecision": 0}
USD = {"numberPrecision": 2, "unit": "$", "unitPosition": "before"}
PCT = {"numberPrecision": 1, "unit": "%"}
PLAIN = {"xAxisTitleVisibility": "hide", "yAxisTitleVisibility": "hide"}
ONE = dict(PLAIN, legendDisplay="off", seriesColors=PALETTE)
MANY = dict(PLAIN, legendDisplay="bottom", seriesColors=PALETTE)
STACK = dict(MANY, stackMode="stacked", seriesColorsByField={"OTHER": "#8a94a3"})
NAMED = dict(PLAIN, legendDisplay="bottom", seriesColorsByField=COLORS)

STACKED_AREA = dict(STACK, nullValueDisplay="zero")
STATE = dict(STACK, nullValueDisplay="gaps")  # a day without a report is unknown, not zero
LABELED = dict(ONE, dataValuesDisplay="all")
DONUT = {"showDonutHole": True, "labelDisplay": "valuesAndPercentage", "seriesColors": PALETTE}
SHADES = {"blue": ["#ffffff", "#a9cdf7"], "orange": ["#ffffff", "#fbc9ae"], "green": ["#ffffff", "#9fe3d0"]}


def spark(options, color="#257de0"):
    """A big number with its daily course below; the query comes from daily()."""
    return dict(options, majorValue="> primary | seriesByName(\"n\") | lastPoint()",
                sparklineValues="> primary | seriesByName(\"daily\")", sparklineDisplay="below", trendDisplay="off",
                showSparklineAreaGraph=True, sparklineStrokeColor=color)


def world(value, colors=("#cfe2fb", "#5b9ff0", "#0b3f86")):
    """Countries shaded by value. The shapes are part of Splunk, so no map tiles are loaded from outside."""
    return {"layers": [{"type": "choropleth", "source": "geo://default/world",
                        "areaIds": "> primary | seriesByName(\"Country\")",
                        "areaValues": "> primary | seriesByName(\"%s\")" % value,
                        "dataColors": "> areaValues | gradient(mapColors)", "choroplethOpacity": 1,
                        "choroplethEmptyAreaColor": "#e4e8ee", "choroplethStrokeColor": "#ffffff"}],
            "center": [30, 10], "zoom": 0.7, "showBaseLayer": False, "showZoomControls": False, "showScale": False,
            "_context": {"mapColors": {"colors": list(colors)}}}


def table(count=10, shade=None, left=(), trend=(), words=None):
    """shade: column -> SHADES name; left: number-like text; trend: sparkline columns; words: column -> text colors."""
    columns, context = {}, {}
    for i, (column, name) in enumerate((shade or {}).items()):
        columns[column] = {"rowBackgroundColors": '> table | seriesByName("%s") | gradient(shade%d)' % (column, i)}
        context["shade%d" % i] = {"colors": SHADES[name]}
    for column in left:
        columns.setdefault(column, {})["align"] = '> table | seriesByName("%s") | pick(leftAlign)' % column
        context["leftAlign"] = ["left"]
    for column in trend:
        columns[column] = {
            "sparklineTypes": '> table | seriesByName("%s") | pick(trendType)' % column,
            "sparklineColors": '> table | seriesByName("%s") | pick(trendColor)' % column,
            "sparklineAreaColors": '> table | seriesByName("%s") | pick(trendArea)' % column}
        context.update(trendType=["area"], trendColor=["#257de0"], trendArea=["#a9cdf7"])
    for i, (column, colors) in enumerate((words or {}).items()):
        columns[column] = {"rowColors": '> table | seriesByName("%s") | matchValue(words%d)' % (column, i)}
        context["words%d" % i] = [{"match": k, "value": v} for k, v in colors.items()]
    return {"count": count, "columnFormat": columns, "_context": context}


BY_APP = ' | search app="$app$"'
SALES = "`appstore_sales`" + BY_APP
ESTIMATE = "Estimate from stored exchange rates"


def ads(dataset):
    return "`appstore_ads(%s)`" % dataset + BY_APP + ' campaign_name="$campaign$"'


def total(field, where=""):
    # The count gives a row, and so a zero, when there is no data at all.
    return "| %sstats sum(%s) as n count as rows | eval n=coalesce(n, 0) | fields n" % ("search %s | " % where if where else "", field)


def daily(field, where=""):
    """Total as n and the days as daily. Today is left out of the course because its reports are not complete."""
    return ("| %stimechart span=1d sum(%s) as daily | eval daily=coalesce(daily, 0) | eventstats sum(daily) as n"
            ' | where _time<relative_time(now(), "@d")' % ("search %s | " % where if where else "", field) + ZERO)


def by_country(field, where="", label=None):
    return ("| %sstats sum(%s) as value by country_code" % ("search %s | " % where if where else "", field) + COUNTRY +
            " | stats sum(value) as value by Country | where value>0 | eval value=round(value, 2) | sort - value"
            + ' | rename value as "%s"' % (label or field))


# One row with zeros when there is no data, so that a number does not stay blank.
# The mini chart leaves a gap at an exact zero, hence the tiny number.
ZERO = " | eval daily=if(daily=0, 0.0001, daily) | appendpipe [| stats count | where count=0 | eval _time=now(), daily=0, n=0 | fields _time daily n]"
COUNTRY = (" | lookup appstore_countries iso2 AS country_code OUTPUT country AS Country"
           " | eval Country=coalesce(Country, country_code)")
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
            options = dict(options)
            context = options.pop("_context", None)
            self.viz[key] = {
                "type": vtype, "title": title, "options": options, "dataSources": {"primary": ds},
                "eventHandlers": [{"type": "drilldown.linkToSearch", "options": {"type": "auto", "newTab": True}}]}
            if context:
                self.viz[key]["context"] = context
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
    first = 'kind="First download"'
    d.row(170,
          (SV, "First downloads", daily("units", first), spark(NUM)),
          (SV, "Proceeds (USD)", daily("proceeds_usd"), spark(USD, "#6a4ce2"), None, ESTIMATE),
          (SV, "Purchases", daily("units", 'kind="Purchase"'), spark(NUM, "#6a4ce2")),
          (SV, "Ad spend (USD)", daily("spend_usd"), spark(USD, "#f47230"), None, ESTIMATE),
          (SV, "Installs from ads", daily("total_installs"), spark(NUM, "#f47230")),
          (SV, "New reviews", "`appstore_reviews`" + BY_APP + " | stats count as n", NUM))
    d.row(300,
          (COL, "Downloads per day", "|" + SPLIT + ' timechart span=1d sum(first) as "First downloads" sum(again) as Redownloads | fillnull',
           dict(NAMED, stackMode="stacked")),
          (COL, "Proceeds and ad spend per day (USD)",
           '| timechart span=1d sum(proceeds_usd) as Proceeds sum(spend_usd) as "Ad spend" | fillnull', NAMED, None, ESTIMATE))
    d.row(380,
          (MAP, "First downloads around the world", by_country("units", first, "First downloads"), world("First downloads"), 0.5),
          (PIE, "First downloads by app", "| search " + first + " | stats sum(units) as n by app | sort - n", DONUT, 0.25),
          (PIE, "Proceeds by app (USD)", "| stats sum(proceeds_usd) as n by app | where n>0 | eval n=round(n, 2) | sort - n",
           DONUT, 0.25, ESTIMATE))
    d.row(380,
          (TABLE, "Apps", "|" + SPLIT +
           " stats sparkline(sum(first), 1d) as trend sum(first) as first sum(again) as again sum(updates) as updates"
           " sum(purchases) as purchases sum(proceeds_usd) as proceeds sum(spend_usd) as spend by app"
           " | fillnull first again updates purchases proceeds spend"
           " | eval difference=round(proceeds-spend, 2), proceeds=round(proceeds, 2), spend=round(spend, 2) | sort - first"
           " | table app trend first again updates purchases proceeds spend difference"
           ' | rename app as App trend as "Downloads per day" first as "First downloads" again as Redownloads updates as Updates'
           ' purchases as Purchases proceeds as "Proceeds (USD)" spend as "Ad spend (USD)" difference as "Proceeds minus ads (USD)"',
           table(10, {"First downloads": "blue", "Proceeds (USD)": "green", "Ad spend (USD)": "orange"}, trend=["Downloads per day"])))
    d.row(240, (TABLE, "Latest reviews", "`appstore_reviews`" + BY_APP +
                ' | sort 20 - _time | eval Date=strftime(_time, "%F"), Rating=substr("★★★★★", 1, rating)'
                " | table Date app Rating territory title body response"
                " | rename app as App territory as Country title as Title body as Review response as Answer", STARS))
    d.drill("Apps", "appstore_downloads", app="row.App.value")
    return d


def revenue():
    d = Dash("appstore_revenue", "Revenue", "What customers paid and what Apple pays you, by app, product, country and currency.")
    d.base(SALES + ' (kind="Purchase" OR proceeds_local!=0)'
           ' | eval paid=if(proceeds_local!=0, units, 0), refunded=if(units<0, abs(units), 0)'
           ' | fillnull value="-" title country_code currency_of_proceeds' + PER_DAY + "sum(units) as units sum(paid) as paid"
           " sum(refunded) as refunded sum(proceeds_local) as proceeds_local sum(proceeds_usd) as proceeds_usd"
           " sum(price_usd) as price_usd latest(usd_rate) as usd_rate by _time app title country_code currency_of_proceeds")
    d.row(170,
          (SV, "Customers paid (USD)", daily("price_usd", "paid!=0"), spark(USD), None, "Taxes included"),
          (SV, "Proceeds (USD)", daily("proceeds_usd"), spark(USD, "#6a4ce2"), None, "What Apple pays you"),
          (SV, "Share you keep", "| where paid!=0 AND isnotnull(price_usd) AND isnotnull(proceeds_usd)"
           " | stats sum(price_usd) as price sum(proceeds_usd) as proceeds | eval n=round(100*proceeds/price, 1) | fields n",
           PCT, None, "After commission and taxes"),
          (SV, "After income tax (USD)", daily("proceeds_usd") +
           " | eval left=1-`appstore_income_tax_percent`/100, n=n*left, daily=daily*left | fields _time daily n",
           spark(USD, "#00b796"), None, "Set your own rate, see README"),
          (SV, "Paid units", daily("paid"), spark(NUM, "#6a4ce2")),
          (SV, "Refunded units", daily("refunded"), spark(NUM, "#ec4647")))
    d.row(300, (COL, "Proceeds per day by app (USD)", "| search paid!=0 | timechart span=1d limit=7 sum(proceeds_usd) by app | fillnull",
                STACK, 0.6, ESTIMATE),
          (AREA, "Proceeds added up (USD)", "| timechart span=1d sum(proceeds_usd) as Proceeds | fillnull | accum Proceeds"
           " | eval Proceeds=round(Proceeds, 2)", dict(ONE, seriesColors=["#6a4ce2"]), None, ESTIMATE))
    d.row(380,
          (MAP, "Proceeds around the world (USD)", by_country("proceeds_usd", "paid!=0", "Proceeds"),
           world("Proceeds", ("#dcd5f9", "#9682ec", "#3a2296")), 0.5, ESTIMATE),
          (BAR, "Top countries (USD)", by_country("proceeds_usd", "paid!=0", "Proceeds") + " | head 10",
           dict(LABELED, seriesColors=["#6a4ce2"]), None, ESTIMATE))
    product = '| eval product=app.": ".title | stats sum(%s) as n by product | where n>0 | eval n=round(n, 2) | sort - n'
    d.row(320,
          (PIE, "Proceeds by product (USD)", product % "proceeds_usd", DONUT, 0.5, ESTIMATE),
          (BAR, "Units by product", product % "units" + " | rename n as Units", LABELED, 0.5, "Includes free units, such as trials."))
    d.row(340,
          (TABLE, "What you keep by country", "| where paid!=0 AND isnotnull(price_usd) AND isnotnull(proceeds_usd)"
           " | stats sum(price_usd) as price sum(proceeds_usd) as proceeds by country_code" + COUNTRY +
           " | stats sum(price) as price sum(proceeds) as proceeds by Country | sort - price"
           " | eval share=round(100*proceeds/price, 1), price=round(price, 2), proceeds=round(proceeds, 2)"
           ' | rename price as "Customers paid (USD)" proceeds as "Proceeds (USD)" share as "You keep (%)"',
           table(10, {"You keep (%)": "blue"}), 0.5,
           "Apple takes off its commission at your own rate and the taxes it collects there."),
          (TABLE, "Proceeds by currency", "| search paid!=0 | stats sum(paid) as units sum(proceeds_local) as local"
           " latest(usd_rate) as rate sum(proceeds_usd) as usd by currency_of_proceeds"
           " | eval local=round(local, 2), usd=round(usd, 2) | sort - usd"
           " | rename currency_of_proceeds as Currency units as Units local as Proceeds rate as \"USD rate\""
           ' usd as "Proceeds (USD)"', table(10, {"Proceeds (USD)": "green"}), None,
           "A currency without a USD rate is missing from the USD totals. Add it to the lookup appstore_currency_rates."))
    return d


def downloads():
    d = Dash("appstore_downloads", "Downloads", "First downloads, redownloads and updates by app, country, device and version.")
    d.base(SALES + ' kind IN ("First download", "Redownload", "Update") | fillnull value="-" country_code device version' + PER_DAY +
           "sum(units) as units max(report_date) as report_date by _time app kind country_code device version")
    kind = 'kind="First download"'
    d.row(170,
          (SV, "First downloads", daily("units", kind), spark(NUM)),
          (SV, "Redownloads", daily("units", 'kind="Redownload"'), spark(NUM, "#00b894")),
          (SV, "Updates", daily("units", 'kind="Update"'), spark(NUM, "#f2a600")))
    d.row(300, (COL, "First downloads per day by app", "| search " + kind + " | timechart span=1d limit=7 sum(units) by app | fillnull", STACK))
    d.row(380,
          (MAP, "First downloads around the world", by_country("units", kind, "First downloads"), world("First downloads"), 0.5),
          (BAR, "Top countries", by_country("units", kind, "First downloads") + " | head 12", LABELED, 0.27),
          (PIE, "Devices", "| search " + kind + " | stats sum(units) as n by device | sort - n", DONUT))
    d.row(320, (AREA, "Versions people install and update to",
                '| eval release=app." ".version | timechart span=1d limit=7 sum(units) by release | fillnull', STACKED_AREA, None,
                "Downloads and updates per day. Choose one app to compare its versions."))
    d.row(340, (TABLE, "App versions", "|" + SPLIT +
                " stats sparkline(sum(units), 1d) as trend sum(first) as first sum(again) as again sum(updates) as updates"
                " max(report_date) as last by app version | sort 0 app - last - version"
                " | table app version trend first again updates last"
                ' | rename app as App version as Version trend as "Units per day" first as "First downloads" again as Redownloads'
                ' updates as Updates last as "Last day"',
                table(10, {"First downloads": "blue", "Updates": "orange"}, left=["Version"], trend=["Units per day"])))
    return d


def discovery():
    d = Dash("appstore_discovery", "Discovery", "How people find the apps on the App Store: impressions, product page views and first downloads.")
    d.base("`appstore_discovery`" + BY_APP + PER_DAY + "sum(impressions) as impressions sum(views) as views"
           " sum(downloads) as downloads by _time app country_code device source_type")
    sums = "sum(impressions) as impressions sum(views) as views sum(downloads) as downloads"
    rates = (" | where impressions+views+downloads>0 | eval view_rate=if(impressions>0, round(100*views/impressions, 1), null()),"
             " rate=if(impressions>0, round(100*downloads/impressions, 1), null()) | sort 0 - impressions")
    names = (' impressions views downloads view_rate rate | rename impressions as Impressions views as "Page views" downloads as "First downloads"'
             ' view_rate as "Views per 100 impressions" rate as "Downloads per 100 impressions"')
    shade = {"Impressions": "blue", "First downloads": "green"}

    def rate(field):
        return "| stats sum(%s) as part sum(impressions) as whole | eval n=if(whole>0, 100*part/whole, 0) | fields n" % field

    d.row(170,
          (SV, "Impressions", daily("impressions"), spark(NUM)),
          (SV, "Product page views", daily("views"), spark(NUM, "#6a4ce2")),
          (SV, "First downloads", daily("downloads"), spark(NUM, "#00b894")),
          (SV, "Page views per 100 impressions", rate("views"), {"numberPrecision": 1}),
          (SV, "Downloads per 100 impressions", rate("downloads"), {"numberPrecision": 1}, None,
           "Many people download from the search results, without a page view."))
    d.row(300,
          (COL, "Impressions per day by app", "| timechart span=1d limit=7 sum(impressions) by app", STACK),
          (LINE, "Page views and first downloads per day", '| timechart span=1d sum(views) as "Page views" sum(downloads) as "First downloads"',
           dict(PLAIN, legendDisplay="bottom", seriesColorsByField={"Page views": "#6a4ce2", "First downloads": "#00b894"})))
    d.row(320, (TABLE, "Apps", "| stats sparkline(sum(impressions), 1d) as trend " + sums + " by app" + rates +
                " | table app trend" + names + ' app as App trend as "Impressions per day"',
                table(10, shade, trend=["Impressions per day"])))
    d.row(300,
          (TABLE, "Where people come from", "| stats " + sums + " by source_type" + rates + " | table source_type" + names +
           " source_type as Source", table(6, shade), 0.7, "Apple counts impressions only inside the App Store."),
          (PIE, "First downloads by source", "| stats sum(downloads) as n by source_type | where n>0 | sort - n", DONUT))
    d.row(380,
          (MAP, "Impressions around the world", by_country("impressions", "", "Impressions"), world("Impressions"), 0.5),
          (TABLE, "Countries", "| stats " + sums + " by country_code" + rates + COUNTRY + " | table Country" + names, table(8, shade)))
    d.row(300,
          (PIE, "Impressions by device", "| stats sum(impressions) as n by device | where n>0 | sort - n", DONUT),
          (PIE, "First downloads by device", "| stats sum(downloads) as n by device | where n>0 | sort - n", DONUT))
    return d


def subscriptions():
    d = Dash("appstore_subscriptions", "Subscriptions", "Active subscriptions, trials, recurring revenue and what subscribers do.")
    d.base("`appstore_subscriptions`" + BY_APP + PER_DAY + "sum(paid) as paid sum(trial) as trial sum(retry) as retry"
           " sum(mrr_usd) as mrr_usd values(last_day) as last_day by _time report_date app plan country_code device")
    events = "`appstore_subscription_events`" + BY_APP

    def now(field):
        # A daily report shows the state of that day, so days are never added up.
        return ("| stats sum(%s) as daily values(last_day) as last_day by _time report_date"
                " | eventstats sum(eval(if(report_date=last_day, daily, 0))) as n | sort 0 _time | fields _time daily n" % field + ZERO)

    today = "| where report_date=last_day "
    d.row(170,
          (SV, "Paid subscriptions", now("paid"), spark(NUM), None, "On the newest report day"),
          (SV, "Free trials and offers", now("trial"), spark(NUM, "#00b894"), None, "On the newest report day"),
          (SV, "Monthly recurring revenue (USD)", now("mrr_usd"), spark(USD, "#6a4ce2"), None, "Estimate from Apple's proceeds"),
          (SV, "Payment problems", now("retry"), spark(NUM, "#ec4647"), None, "Billing retry or grace period"),
          (SV, "Trials turned paid", events + ' event="Paid Subscription from *" | stats sum(quantity) as n | fillnull n', NUM, None,
           "In the time range"),
          (SV, "Cancellations", events + ' event="Cancel*" | stats sum(quantity) as n | fillnull n', NUM, None, "In the time range"))
    d.row(320,
          (AREA, "Active subscriptions per day", '| timechart span=1d sum(paid) as Paid sum(trial) as "Free trials and offers"'
           ' sum(retry) as "Payment problems"',
           dict(STATE, seriesColorsByField={"Paid": "#257de0", "Free trials and offers": "#00b894", "Payment problems": "#ec4647"})),
          (AREA, "Monthly recurring revenue by app (USD)", "| timechart span=1d limit=7 sum(mrr_usd) by app", STATE, None,
           "Estimate: yearly plans count with a twelfth of their price"))
    d.row(320,
          (COL, "What subscribers did per day", events + " | timechart span=1d limit=7 sum(quantity) by event | fillnull", STACK, 0.6),
          (BAR, "Events in total", events + ' | stats sum(quantity) as Subscriptions by event | sort - Subscriptions', LABELED))
    d.row(380,
          (PIE, "Active plans", today + "| eval n=paid+trial | stats sum(n) as n by plan | where n>0 | sort - n", DONUT, 0.25,
           "Paid and free, newest report day"),
          (MAP, "Active subscriptions around the world",
           today + "| eval active=paid+trial " + by_country("active", "", "Subscriptions"), world("Subscriptions"), 0.5,
           "Paid and free, newest report day"),
          (PIE, "Devices", today + "| eval n=paid+trial | stats sum(n) as n by device | where n>0 | sort - n", DONUT, None,
           "Paid and free, newest report day"))
    d.row(320, (TABLE, "Latest events", events + ' | sort 100 - _time | eval Date=strftime(_time, "%F")' + COUNTRY +
                " | table Date app event plan previous_subscription_name Country device quantity"
                " | rename app as App event as Event plan as Plan previous_subscription_name as \"Previous plan\""
                " device as Device quantity as Subscriptions",
                table(8, words={"Event": {"Cancel": "#c62828", "Paid Subscription from Introductory Offer": "#008a17",
                                          "Subscribe": "#008a17"}})))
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
    look = table(10, {"Spend (USD)": "orange", "Installs": "green", "Tap rate (%)": "blue"})
    d.row(170,
          (SV, "Spend (USD)", daily("spend_usd"), spark(USD, "#f47230"), None, ESTIMATE),
          (SV, "Impressions", daily("impressions"), spark(NUM)),
          (SV, "Taps", daily("taps"), spark(NUM)),
          (SV, "Installs", daily("total_installs"), spark(NUM, "#00b894")),
          (SV, "Tap rate", sums + " | eval n=round(100*taps/impressions, 1) | fields n", PCT),
          (SV, "Cost per install (USD)", sums + " | eval n=round(spend/installs, 2) | fields n", USD))
    d.row(300,
          (COL, "Spend per day by campaign (USD)", "| timechart span=1d limit=7 sum(spend_usd) by campaign_name | fillnull",
           STACK, None, ESTIMATE),
          (COL, "Installs per day by campaign", "| timechart span=1d limit=7 sum(total_installs) by campaign_name | fillnull", STACK))

    def top(dataset, field, value, label, color):
        fill = ' | fillnull value="(not shown by Apple)" search_term' if field == "search_term" else ""
        return (BAR, "%s by %s" % ({"keyword": "Keywords", "search_term": "Search terms"}[field], label.lower().replace("usd", "USD")),
                ads(dataset) + fill + " | stats sum(%s) as n by %s | where n>0 | eval n=round(n, 2) | sort 8 - n | rename n as \"%s\""
                % (value, field, label), dict(LABELED, seriesColors=[color]))

    d.row(320, top("keyword", "keyword", "spend_usd", "Spend (USD)", "#f47230"),
          top("keyword", "keyword", "total_installs", "Installs", "#00b894"))
    d.row(320, top("search_term", "search_term", "taps", "Taps", "#257de0"),
          top("search_term", "search_term", "total_installs", "Installs", "#00b894"))
    d.row(220, (TABLE, "Campaigns", sums + " by app campaign_name" + rates + names, look))
    d.row(400, (TABLE, "Keywords", ads("keyword") + " " + sums + " by campaign_name keyword match_type" + rates + names, look))
    d.row(400, (TABLE, "Search terms", ads("search_term") + ' | fillnull value="(not shown by Apple)" search_term '
           + sums + " by campaign_name search_term" + rates + names, look))
    d.row(220, (TABLE, "Campaign status and budget", "`appstore_index` sourcetype=apple:ads:campaign_settings"
                " | dedup campaign_id sortby - _time | search campaign_name=\"$campaign$\""
                ' | eval Seen=strftime(_time, "%F %H:%M"), system_status_reasons=mvjoin(\'system_status_reasons{}\', ", ")'
                " | table campaign_name status display_status daily_budget currency system_status_reasons Seen"
                " | rename campaign_name as Campaign status as Status display_status as Delivery daily_budget as \"Daily budget\""
                " currency as Currency system_status_reasons as Reasons", {"count": 5}))
    return d


STARS = table(5, words={"Rating": {"★": "#c62828", "★★": "#c62828", "★★★": "#a86a00", "★★★★": "#008a17", "★★★★★": "#008a17"}})


def reviews():
    d = Dash("appstore_reviews", "Reviews and Versions", "Customer reviews and the App Store status of every version.")
    d.base("`appstore_reviews`" + BY_APP + " | table _time app rating territory reviewer title body response")
    d.row(130,
          (SV, "Reviews", "| stats count as n", NUM),
          (SV, "Average rating", "| stats avg(rating) as n", {"numberPrecision": 1}, None, "Reviews with text only, not all ratings."),
          (SV, "Low ratings (1 or 2)", "| search rating<=2 | stats count as n", NUM),
          (SV, "Without an answer", "| where isnull(response) | stats count as n", NUM))
    d.row(260,
          (COL, "Reviews per day by app", "| timechart span=1d limit=7 count by app", STACK, 0.6),
          (BAR, "Ratings", '| append [| makeresults count=5 | streamstats count as rating | eval empty=1]'
           ' | stats sum(eval(if(isnull(empty), 1, 0))) as Reviews by rating | sort - rating'
           ' | eval rating=substr("★★★★★", 1, rating)', dict(LABELED, seriesColors=["#f2a600"])))
    d.row(300, (TABLE, "All reviews", '| sort 200 - _time | eval Date=strftime(_time, "%F"), Rating=substr("★★★★★", 1, rating)'
                " | table Date app Rating territory reviewer title body response"
                " | rename app as App territory as Country reviewer as Reviewer title as Title body as Review response as Answer",
                dict(STARS, count=10)))
    d.row(480, (TABLE, "Latest versions", "`appstore_index` sourcetype=apple:asc:version earliest=-8d@d latest=now"
                " | dedup version_id sortby - _time | rename app_name as app" + BY_APP +
                " | sort 0 - created_date | dedup 2 app platform | eval created_date=substr(created_date, 1, 10),"
                ' platform=case(platform="IOS", "iOS", platform="TV_OS", "tvOS", platform="MAC_OS", "macOS", platform="VISION_OS", "visionOS",'
                ' true(), platform), state=replace(state, "_", " "), state=upper(substr(state, 1, 1)).lower(substr(state, 2)),'
                ' release_type=case(release_type="AFTER_APPROVAL", "Automatic", release_type="MANUAL", "By hand", release_type="SCHEDULED",'
                ' "Scheduled", true(), release_type)'
                " | table app platform version state release_type created_date | sort app platform - created_date"
                " | rename app as App platform as Platform version as Version state as Status release_type as Release created_date as Created",
                table(15, left=["Version"], words={"Status": {
                    "Ready for distribution": "#008a17", "Ready for sale": "#008a17", "Waiting for review": "#a86a00", "In review": "#a86a00",
                    "Pending developer release": "#a86a00", "Prepare for submission": "#5c6773", "Rejected": "#c62828",
                    "Metadata rejected": "#c62828", "Developer rejected": "#c62828", "Invalid binary": "#c62828"}})))
    return d


CHANGES = "`appstore_index` sourcetype IN (apple:asc:change, apple:ads:change)"
WHAT = (' | eval What=case(object_category="app", "App", object_category="app_version", "App version", object_category="user", "User",'
        ' object_category="user_invitation", "Invitation", object_category="certificate", "Certificate",'
        ' object_category="ad_campaign", "Ad campaign", true(), object_category)')
NEEDS_ACCESS = 'Needs the data set "Users, invitations and certificates" and a key that may read it.'


def changes():
    d = Dash("appstore_changes", "Changes and Access",
             "What changed in App Store Connect and Apple Ads, who has access, and the signing certificates.", by_app=False)
    d.base(CHANGES + " | table _time account object object_category action object_attrs" + WHAT)
    d.row(130, *((SV, title, "| search object_category IN (%s) | stats count as n" % kinds, NUM) for title, kinds in (
        ("App and version changes", "app, app_version"), ("Campaign changes", "ad_campaign"),
        ("Access changes", "user, user_invitation"), ("Certificate changes", "certificate"))))
    d.row(260, (COL, "Changes per day", "| timechart span=1d limit=7 count by What", STACK))
    d.row(400, (TABLE, "All changes", '| sort 500 - _time | eval Time=strftime(_time, "%F %H:%M")'
                ' | table Time What object action object_attrs account'
                " | rename object as Name action as Action object_attrs as \"Old and new values\" account as Account",
                table(10, words={"Action": {"created": "#008a17", "deleted": "#c62828"}}), None,
                "Time is when the add-on saw the change. Apple does not say who made it."))
    d.row(300, (TABLE, "Users and open invitations", "`appstore_index` sourcetype=apple:asc:user earliest=-50h latest=now"
                " | dedup user_id sortby - _time | eval What=if(kind=\"user\", \"User\", \"Invitation\"),"
                ' Apps=if(all_apps_visible="true", "All apps", "Selected apps")'
                " | table user user_name What roles Apps | sort What user"
                " | rename user as User user_name as Name roles as Roles", {"count": 5}, 0.5, NEEDS_ACCESS),
          (TABLE, "Signing certificates", "`appstore_index` sourcetype=apple:asc:certificate earliest=-50h latest=now"
           " | dedup certificate_id sortby - _time"
           ' | eval end=strptime(substr(expiration_date, 1, 10), "%F"), Days=floor((end-now())/86400), Expires=substr(expiration_date, 1, 10)'
           " | sort Days | table certificate_name certificate_type Expires Days"
           " | rename certificate_name as Name certificate_type as Type Days as \"Days left\"", {"count": 5}, None, NEEDS_ACCESS))
    return d


def data_check():
    d = Dash("appstore_data_check", "Data Check", "What arrives, what is missing and what went wrong.", by_app=False)
    d.row(260, (COL, "Events per report day", "`appstore_index` sourcetype IN (apple:asc:*, apple:ads:*)"
                " | timechart span=1d limit=7 count by sourcetype", STACK))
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


ALL = (overview, revenue, subscriptions, discovery, downloads, ad_performance, reviews, changes, data_check)

if __name__ == "__main__":
    os.makedirs(VIEWS, exist_ok=True)
    for make in ALL:
        dash = make()
        with open(os.path.join(VIEWS, dash.name + ".xml"), "w", encoding="utf-8") as f:
            f.write(dash.xml())
        print(dash.name, len(dash.viz), "panels")
