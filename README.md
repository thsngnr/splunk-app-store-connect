# App Store Connect and Apple Ads in Splunk

Connect your App Store Connect and Apple Ads accounts to Splunk. Collects sales, subscriptions, analytics reports,
customer reviews, version status and ad campaign reports. The separate app
`appstore_insights` shows the data on dashboards.

For **Splunk Enterprise 10.2 and later** (Python 3.13). Not affiliated with Apple or Splunk.

![Overview dashboard with sample data](docs/images/overview.jpg)

| Revenue | Subscriptions | Discovery |
|---|---|---|
| ![Revenue](docs/images/revenue.jpg) | ![Subscriptions](docs/images/subscriptions.jpg) | ![Discovery](docs/images/discovery.jpg) |

| Downloads | Ad Performance | Reviews and Versions |
|---|---|---|
| ![Downloads](docs/images/downloads.jpg) | ![Ad Performance](docs/images/ads.jpg) | ![Reviews and Versions](docs/images/reviews.jpg) |

| Countries and apps | Changes and Access | Data Check |
|---|---|---|
| ![Overview, map and apps](docs/images/overview2.jpg) | ![Changes and Access](docs/images/changes.jpg) | ![Data Check](docs/images/datacheck.jpg) |

The pictures show made-up sample data.

New here? The [step-by-step guide](docs/add-on-guide.md) goes from the keys at Apple to the first dashboard.

## Install

There are two packages. Build them with `./build.sh` (see [Develop](#develop)), then install them in Splunk with
**Apps > Manage Apps > Install app from file** and restart Splunk.

| Package | What it does | Where |
|---|---|---|
| `TA-appstore` | Accounts, inputs and collection | the server that collects the data, and the search head for the field and tag settings |
| `appstore_insights` | Dashboards and detections | the search head |

On a single Splunk server install both there. Choose an existing index for the data in each input.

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
| Daily subscription events | `apple:asc:subscription:event` | noon UTC of the report date |
| Analytics reports | `apple:asc:analytics` | noon UTC of the row's date |
| Customer reviews | `apple:asc:review` | when the review was written |
| Apps, version status and changes | `apple:asc:app`, `apple:asc:version` | when it was collected |
| Users, open invitations and signing certificates | `apple:asc:user`, `apple:asc:certificate` | when it was collected |
| Changes of all of these | `apple:asc:change` | when the add-on saw the change |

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
| Campaign, ad group, keyword and search term reports, daily per country | `apple:ads:campaign`, `apple:ads:adgroup`, `apple:ads:keyword`, `apple:ads:searchterm` |
| Campaign status and daily budget | `apple:ads:campaign:settings` |
| Changes of campaigns | `apple:ads:change` |

The add-on only reads from Apple Ads. Dates are in the ad account's time zone, `_time` is noon UTC of that date.

Apple counts installs up to 30 days after the tap, so every run reads the last 30 days again and writes the rows that changed.
Keep only the newest version of each row:

```
sourcetype="apple:ads:campaign" | sort 0 - collected_at | dedup row_id
| stats sum(local_spend) as spend sum(total_installs) as installs by campaign_name currency
```

## Dashboards

Install `appstore_insights` on the search head. It has nine pages: Overview, Revenue, Subscriptions, Discovery, Downloads,
Ad Performance, Reviews and Versions, Changes and Access, and Data Check. Select **Apps, version status and changes** in the App Store Connect input, the app
filter needs it.

- The dashboards look in every index you may search. To make them faster, set the macro `appstore_index`, for example to
  `index=appstore`.
- The Subscriptions page needs the datasets "Subscription summary" and "Subscription events". Apple reports the state of
  each day, so the page shows the newest report day and never adds up days. Monthly recurring revenue is an estimate:
  full-price subscriptions only, from the proceeds Apple reports, with yearly plans counted as a twelfth of their price.
- The Discovery page needs the data set "Analytics reports". Its first downloads come from those reports and can be slightly
  lower than on the Downloads page, which uses the sales reports.
- For your own searches: the installation report also has the field `download_type`, so always choose one `report_name` before
  you add up downloads.
- The world maps are part of Splunk and load nothing from outside. Country names come from the lookup `appstore_countries`.
- Proceeds come from Apple's reports. Apple has already taken off its commission at your own rate (for example 15% in the
  App Store Small Business Program, or the standard rate of the region) and the taxes it collects, so there is nothing to set. The Revenue page
  shows what you keep of the customer price. Apple does not report commission and tax separately.
- Your own income tax is not in Apple's reports. Set your rate in percent in the macro `appstore_income_tax_percent`
  (Settings > Advanced search > Search macros) to see "After income tax" on the Revenue page. The default is 0. It is a
  simple percentage of the proceeds, without costs or allowances.
- Amounts in USD are estimates. The rates are in the lookup `appstore_currency_rates` (ECB reference rates and official
  dollar pegs of 2026-12-24). Update the file when you need newer rates or another currency.

## Changes, CIM and Enterprise Security

Apple only shows the current state. The add-on remembers it and writes one event for every difference, with the old and
the new value (`old_state`, `new_state`, `object_attrs`). The first run only learns the state. Apple does not say who
made a change, and a change that is undone between two runs is not seen.

- **Data model:** the change events carry the fields and tags of the CIM data model **Change**; users and invitations
  also belong to its part **Account Management**. If your CIM add-on limits the indexes of this data model, add the index
  of this add-on to the macro `cim_Change_indexes`. Sales, ads and reviews are business data and fit no CIM data model.
  Signing certificates are not tagged for the data model Certificates, which is about TLS certificates on the network.
- **Users, invitations and certificates** are an extra choice in the App Store Connect input and need a key whose role may read
  them. Without it the add-on writes a warning and collects the rest. The events contain names and email addresses.
- **Detections:** `appstore_insights` has five detections for Splunk Enterprise Security. All are off.

| Detection | Reads |
|---|---|
| Access - App Store Connect User Added Or Changed | `apple:asc:change` |
| Threat - App Store Signing Certificate Created | `apple:asc:change` |
| Audit - App Store Version Released | `apple:asc:change` |
| Audit - Apple Ads Campaign Created Or Budget Doubled | `apple:ads:change` |
| Audit - Apple Rejected The Collection Key | the add-on's own log in `_internal` |

They read the hour before, by the time of the event. Set the macro `appstore_index` first, so that they read one index only.

## Field names

Column names of Apple's reports become lower case field names with underscores (`Developer Proceeds` is
`developer_proceeds`).

## Privacy and security

- Splunk stores the private keys encrypted, and they never leave the server: Apple only gets short-lived signed tokens.
- The add-on only contacts Apple, and the download addresses Apple gives for the files of the analytics reports.
- Use a key with the smallest role that can read what you want to collect.
- Reviews contain reviewer nicknames. The optional data about users contains names and email addresses. Choose the index
  and its access accordingly.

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

## Develop

```bash
uv venv -p 3.13 .venv
uv pip install -p .venv pytest cryptography==44.0.2 urllib3==1.26.20 PySocks certifi
./build.sh                          # needs ucc-gen on PATH, writes dist/
.venv/bin/python -m pytest
```

## Upgrading from TA-appstore 0.3.0 or older

Four source types have new names without an underscore. New data arrives under the new names. To see older data under the
new names too, put this into `props.conf` in the `local` folder of an app that is shared with all apps, on the search head:

```
[apple:asc:subscription_event]
rename = apple:asc:subscription:event

[apple:ads:ad_group]
rename = apple:ads:adgroup

[apple:ads:search_term]
rename = apple:ads:searchterm

[apple:ads:campaign_settings]
rename = apple:ads:campaign:settings
```

Upgrade the add-on and the app together.

## License

[MIT](LICENSE). Apple, App Store Connect and Apple Ads are trademarks of Apple Inc.
