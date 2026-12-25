# App Store Connect and Apple Ads Add-on for Splunk

Connect your App Store Connect and Apple Ads accounts to Splunk. Collects sales, subscriptions, analytics reports,
customer reviews, version status and ad campaign reports. The separate app
`appstore_insights` shows the data on dashboards.

For **Splunk Enterprise 10.2 and later** (Python 3.13). Not affiliated with Apple.

## Set up App Store Connect

1. In App Store Connect open **Users and Access > Integrations > App Store Connect API > Team Keys** and create a
   key. The add-on needs its Issuer ID, Key ID and `.p8` file.
2. In the add-on open **Configuration > App Store Connect** and add the account. The key is checked with Apple before
   it is saved, and Splunk stores it encrypted. Sales and subscription reports also need the vendor number from
   **Payments and Financial Reports**.
3. Open **Inputs**, create an input and choose what to collect.

| Data | Sourcetype | `_time` |
|---|---|---|
| Daily sales and downloads | `apple:asc:sales` | noon UTC of the report date |
| Daily subscription summary | `apple:asc:subscription` | noon UTC of the report date |
| Daily subscription events | `apple:asc:subscription_event` | noon UTC of the report date |
| Analytics reports | `apple:asc:analytics` | noon UTC of the row's date |
| Customer reviews | `apple:asc:review` | when the review was written |
| Apps and versions | `apple:asc:app`, `apple:asc:version` | when it was collected |

## Set up Apple Ads

1. Create a key pair on your own computer. The private key never goes to Apple:

   ```bash
   openssl ecparam -genkey -name prime256v1 -noout -out private-key.pem
   openssl ec -in private-key.pem -pubout -out public-key.pem
   ```
2. In Apple Ads an account admin invites a user with an API role that can only read (**Account Settings > User
   Management**). That user signs in, opens **Account Settings > API** and pastes the content of `public-key.pem`. Apple
   then shows the Client ID, Team ID and Key ID.
3. In the add-on open **Configuration > Apple Ads**, enter the three IDs and choose `private-key.pem`. The account is
   checked with Apple before it is saved.
4. Open **Inputs** and create an **Apple Ads** input.

| Data | Sourcetype |
|---|---|
| Campaign, ad group, keyword and search term reports, daily per country | `apple:ads:campaign`, `apple:ads:ad_group`, `apple:ads:keyword`, `apple:ads:search_term` |
| Campaign status and daily budget | `apple:ads:campaign_settings` |

The add-on only reads from Apple Ads. Dates are in the ad account's time zone, `_time` is noon UTC of that date.

Apple corrects the numbers of recent days, so every run reads the last 7 days again and writes the rows that changed.
Keep only the newest version of each row:

```
sourcetype="apple:ads:campaign" | sort 0 - collected_at | dedup row_id
| stats sum(local_spend) as spend sum(total_installs) as installs by campaign_name currency
```

## Dashboards

Install `appstore_insights` on the search head. It has seven pages: Overview, Revenue, Subscriptions, Downloads,
Ad Performance, Reviews and Versions, and Data Check. Select **Apps and versions** in the App Store Connect input, the app
filter needs it.

- The dashboards look in every index you may search. To make them faster, set the macro `appstore_index`, for example to
  `index=appstore`.
- The Subscriptions page needs the datasets "Subscription summary" and "Subscription events". Apple reports the state of
  each day, so the page shows the newest report day and never adds up days. Monthly recurring revenue is an estimate:
  full-price subscriptions only, from the proceeds Apple reports, with yearly plans counted as a twelfth of their price.
- The world maps are part of Splunk and load nothing from outside. Country names come from the lookup `appstore_countries`.
- Proceeds come from Apple's reports. Apple has already taken off its commission at your own rate (for example 15% in the
  App Store Small Business Program, or the standard rate of the region) and the taxes it collects, so there is nothing to set. The Revenue page
  shows what you keep of the customer price. Apple does not report commission and tax separately.
- Your own income tax is not in Apple's reports. Set your rate in percent in the macro `appstore_income_tax_percent`
  (Settings > Advanced search > Search macros) to see "After income tax" on the Revenue page. The default is 0. It is a
  simple percentage of the proceeds, without costs or allowances.
- Amounts in USD are estimates. The rates are in the lookup `appstore_currency_rates` (ECB reference rates and official
  dollar pegs of 2026-12-24). Update the file when you need newer rates or another currency.

## Field names

Column names of Apple's reports become lower case field names with underscores (`Developer Proceeds` is
`developer_proceeds`).

## Good to know

- **Analytics reports** are only generated after they are requested once per app, with an Admin key. The input can do
  that with *Request analytics reports*, which is off by default. It is the only thing the add-on ever changes in App
  Store Connect. The first reports arrive one to two days later.
- Apple sends corrected analytics numbers for earlier dates. Every row has `processing_date`; for each app, report and
  `date` use only the rows with the latest one:

  ```
  sourcetype="apple:asc:analytics"
  | eventstats max(processing_date) as latest by app_id report_name date
  | where processing_date=latest
  ```
- A review that is edited or answered within 30 days is written again. Use `| dedup review_id` for the current text.
- Apple's data contains reviewer nicknames. Choose the index and its access accordingly.

## Develop

```bash
uv venv -p 3.13 .venv
uv pip install -p .venv pytest cryptography==44.0.2 urllib3==1.26.20 PySocks certifi
./build.sh                          # needs ucc-gen on PATH, writes dist/
.venv/bin/python -m pytest
```

MIT License
