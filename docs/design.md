# Design

**Why:** an open source way to get App Store Connect and Apple Ads data into Splunk, with accounts connected from
Splunk's own settings screens. No comparable app was in the Splunkbase list of 2026-12-20.

**Goals:** several accounts; no duplicates after an interruption; one failing data set does not stop the others.
**Non-goals:** changing apps or campaigns; receiving App Store Server Notifications (needs a public endpoint).

**Approaches:** one package (simpler to install) or an add-on plus a dashboard app. Chosen: two packages, because
distributed Splunk installs collectors and dashboards on different machines.

**Decisions**
- Built with Splunk's UCC framework. No native libraries are bundled; ES256 signing uses the `cryptography` package in
  Splunk's Python.
- Sourcetypes start with `apple:asc:` so they cannot clash with existing `appstore:*` data.
- A missing daily report is retried for 3 days unless Apple says there were no sales.
- A damaged checkpoint stops the input with an error instead of starting over and duplicating data.
- Apple Ads uses the Apple Ads Platform API; the Campaign Management API v5 closes on 2027-01-26.
- `_time` of a report row is noon UTC of the report date (`DATETIME_CONFIG = NONE` keeps the time set by the input).
- Dashboards: proceeds and ad spend come in many currencies, so totals are estimates in US dollars from an editable
  lookup. A currency without a rate is listed on the Data Check page instead of being guessed.
- Charts first, tables for detail: maps, donuts and trend lines come from Dashboard Studio itself, without extra packages.
- The Discovery dashboard uses only the analytics reports about discovery and downloads. Reports about sessions and
  deletions are collected, but Apple leaves them out for small apps, so they have no dashboard.

**Changes:** the collector compares states, because only it knows the last one for sure; a search would need a long time
range and would miss deleted things. A list that could not be read completely never produces "deleted". Detections are in
the dashboard app, because they run on the search head. They read the events directly and not the data model, so they
work before the data model is set up for this index.
