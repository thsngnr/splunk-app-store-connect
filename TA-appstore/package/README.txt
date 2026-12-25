thsngnr Add-on for App Store Connect and Apple Ads

Collects sales, subscriptions, analytics reports, customer reviews and version status from App Store Connect, and
campaign reports from Apple Ads. The app "appstore_insights" shows the data on dashboards.

REQUIREMENTS
  Splunk Enterprise 10.2 or later with Python 3.13. Tested on Linux.
  An App Store Connect API team key and, for ads, an Apple Ads API user that can read.

INSTALL
  1. Apps > Manage Apps > Install app from file, then restart Splunk.
  2. Install it on the server that collects the data, and on the search head for the field and tag settings.

CONFIGURE
  1. Open the add-on, go to Configuration and add an App Store Connect or Apple Ads account.
     The key is checked with Apple before it is saved. Splunk stores it encrypted.
  2. Go to Inputs, create an input, choose the data and an existing index.
  Sales and subscription reports also need the vendor number from Payments and Financial Reports.

  Step by step, with pictures: https://github.com/thsngnr/splunk-app-store-connect/blob/main/docs/add-on-guide.md

CHECK
  index=<your index> sourcetype IN (apple:asc:*, apple:ads:*) | stats count by sourcetype
  Search the last 30 days: sales rows carry the date of the report, not the time of collection.

EXTERNAL DATA SOURCES
  The add-on contacts api.appstoreconnect.apple.com, api.ads.apple.com and appleid.apple.com over HTTPS, and the
  download addresses Apple gives for the files of the analytics reports. It contacts nothing else.

TROUBLESHOOTING
  Logs: index=_internal source=*ta-appstore*
  "rejected the key": check the IDs, the key file and the role of the key.
  No sales data: Apple publishes the report of a day on the next day.
  No analytics data: Apple only makes these reports after they are requested once. See the input option.

SUPPORT
  Questions and problems: https://github.com/thsngnr/splunk-app-store-connect/issues
  Full documentation:     https://github.com/thsngnr/splunk-app-store-connect
  License: MIT. Not affiliated with Apple or Splunk.
