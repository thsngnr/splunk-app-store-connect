# App Store Connect Add-on for Splunk

Connect your App Store Connect account to Splunk and collect sales, subscriptions, analytics reports,
customer reviews and version status. Work in progress: Apple Ads and a dashboard app are planned.

For **Splunk Enterprise 10.2 and later** (Python 3.13). Not affiliated with Apple.

## Set up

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
