thsngnr App for App Store Connect and Apple Ads

Nine dashboards for downloads, proceeds, subscriptions, discovery, ad performance, reviews and changes, and five
detections for Splunk Enterprise Security (all off by default).

REQUIREMENTS
  Splunk Enterprise 10.2 or later.
  Data collected by the add-on "TA-appstore" (thsngnr Add-on for App Store Connect and Apple Ads).

INSTALL
  1. Install the add-on TA-appstore first and collect some data. Choose "Apps, version status and changes" in its input.
  2. Apps > Manage Apps > Install app from file, on the search head.

CONFIGURE
  Settings > Advanced search > Search macros, app appstore_insights:
  appstore_index                the index of the data, for example index=appstore (makes the dashboards faster)
  appstore_income_tax_percent   your own income tax in percent, 0 by default
  The lookup appstore_currency_rates holds the exchange rates for the US dollar estimates.

EXTERNAL DATA SOURCES
  None. The app only searches data in Splunk.

TROUBLESHOOTING
  Empty panels: open the page Data Check. It shows which data has arrived and which currency has no rate.

SUPPORT
  Questions and problems: https://github.com/thsngnr/splunk-app-store-connect/issues
  Full documentation:     https://github.com/thsngnr/splunk-app-store-connect
  License: MIT. Not affiliated with Apple or Splunk.
