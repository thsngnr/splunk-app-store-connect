# How to use the add-on

This guide takes you from an empty Splunk server to the first dashboard. It needs about 20 minutes of work. The first
sales data arrives with the first run, analytics reports one to two days later.

1. [Before you start](#1-before-you-start)
2. [Install](#2-install)
3. [Connect App Store Connect](#3-connect-app-store-connect)
4. [Connect Apple Ads](#4-connect-apple-ads)
5. [Choose what to collect](#5-choose-what-to-collect)
6. [Check that data arrives](#6-check-that-data-arrives)
7. [Search the data](#7-search-the-data)
8. [Solve problems](#8-solve-problems)

## 1. Before you start

- Splunk Enterprise 10.2 or later with Python 3.13, and a Splunk user who may install apps.
- For App Store Connect: someone who may create team keys under **Users and Access > Integrations**.
- For Apple Ads: an account admin who can invite a user with a read-only API role.
- An index for the data. A new one keeps the data apart and makes the dashboards faster:
  **Settings > Indexes > New Index**, for example `appstore`.
- The server that collects must reach `api.appstoreconnect.apple.com`, `api.ads.apple.com` and `appleid.apple.com` over
  HTTPS, and the download addresses Apple gives for analytics files. If it needs a proxy, set it under
  **Configuration > Proxy**.

## 2. Install

1. In Splunk open **Apps > Manage Apps > Install app from file**, choose the package of the add-on and restart Splunk.
2. Install the companion app with the dashboards the same way, on the search head.

If you have more than one Splunk server, install the add-on on the server that collects the data and on the search
head. Create inputs on one server only, or everything is collected twice.

## 3. Connect App Store Connect

1. In App Store Connect open **Users and Access > Integrations > App Store Connect API > Team Keys** and create a key.
   Take the smallest role that can read what you want. *Sales and Reports* covers sales and existing analytics reports.
2. Download the `.p8` file. Apple offers it only once. Note the **Issuer ID** and the **Key ID** on the same page.
3. For sales and subscriptions also note the **vendor number**, at the top left of **Payments and Financial Reports**.
4. In the add-on open **Configuration > App Store Connect > Add** and fill in the form.

![The form for an App Store Connect account](images/add-app-store-connect-account.jpg)

**Add** checks the key with Apple first. If Apple refuses it, you see the reason and nothing is saved. Splunk stores the
key encrypted.

## 4. Connect Apple Ads

Skip this step if you do not advertise.

1. Create a key pair on your own computer:

   ```bash
   openssl ecparam -genkey -name prime256v1 -noout -out private-key.pem
   openssl ec -in private-key.pem -pubout -out public-key.pem
   ```
2. An account admin invites a user with a read-only API role under **Account Settings > User Management**.
3. That user signs in to Apple Ads, opens **Account Settings > API** and pastes the content of `public-key.pem`. Apple
   then shows the **Client ID**, **Team ID** and **Key ID**.
4. In the add-on open **Configuration > Apple Ads > Add**, enter the three IDs and choose `private-key.pem`.

![The form for an Apple Ads account](images/add-apple-ads-account.jpg)

## 5. Choose what to collect

Open **Inputs > Create New Input** and choose **App Store Connect** or **Apple Ads**.

![The form for an App Store Connect input](images/add-app-store-connect-input.jpg)

| Field | What to enter |
|---|---|
| Name | any name, for example `appstore` |
| Account | the account from step 3 or 4 |
| Data to collect | see the next table |
| App IDs / Ad account IDs | leave empty for everything, or enter IDs separated by commas |
| Interval | 3600 seconds is enough, Apple publishes daily reports once a day |
| Index | the index from step 1 |
| Initial backfill (days) | how far back the first run reads. Apple keeps 365 days of sales and 90 days of ad numbers |

The form for Apple Ads looks almost the same:

![The form for an Apple Ads input](images/add-apple-ads-input.jpg)

| Data to collect | You need it for |
|---|---|
| Sales and downloads | Overview, Revenue, Downloads |
| Apps, version status and changes | the app filter on every page, version status, change events. Always choose it |
| Customer reviews | Reviews and Versions |
| Subscription summary and events | Subscriptions |
| Analytics reports | Discovery |
| Users, invitations and certificates | Changes and Access. Contains names and email addresses, and the key needs a role that may read them |
| Campaign, keyword and search term reports, campaign settings | Ad Performance |

**Analytics reports** exist only after they were requested once for each app. If you have never done that, select
*Request analytics reports*. This needs a key with the Admin role, and it is the only thing the add-on ever changes in
App Store Connect. After the first reports have arrived you can go back to a key with a smaller role.

## 6. Check that data arrives

The first run starts as soon as the input is saved. Search for your index:

```
index=appstore sourcetype IN (apple:asc:*, apple:ads:*) | stats count max(report_date) as last_day by sourcetype
```

Choose **All time** or the last 30 days: sales rows carry the date of the report, not the time of collection. In the
companion app the page **Data Check** shows the same, together with errors and missing exchange rates.

![The page Data Check with sample data](images/datacheck.jpg)

To make the dashboards faster, tell them your index: **Settings > Advanced search > Search macros**, app
`appstore_insights`, macro `appstore_index`, definition `index=appstore`.

## 7. Search the data

First downloads per app and day:

```
index=appstore sourcetype=apple:asc:sales product_type_identifier IN ("1*", "F1*")
| timechart span=1d sum(units) by title
```

Low ratings of the last week:

```
index=appstore sourcetype=apple:asc:review rating<=2 earliest=-7d | dedup review_id
| table _time app_name rating territory title body
```

Ad spend by campaign. Apple corrects recent days, so keep only the newest version of each row:

```
index=appstore sourcetype=apple:ads:campaign | sort 0 - collected_at | dedup row_id
| stats sum(local_spend) as spend sum(total_installs) as installs by campaign_name currency
```

Versions whose status changed:

```
index=appstore sourcetype=apple:asc:change object_category=app_version | table _time object old_state new_state
```

All sourcetypes and more hints are in the [README](../README.md).

## 8. Solve problems

The add-on writes its log to Splunk: `index=_internal source=*ta-appstore*`.

| What you see | What to do |
|---|---|
| The account cannot be saved | Compare Issuer ID and Key ID with App Store Connect and choose the `.p8` file of exactly this key |
| "The key is valid but may not list apps" | Give the key a role that can see apps |
| No sales data | Check the vendor number. Apple publishes the report of a day on the next day |
| No analytics data | The reports must be requested once, see step 5. The first ones arrive one to two days later |
| No reviews | Only reviews with text are collected. Ratings without text are not in Apple's API |
| "The role of this key may not read ..." | This part was left out and the rest was collected. Use a key with a larger role if you need it |
| Everything twice | The same data is collected by two inputs or on two servers. Keep one |
| Empty dashboards | Set the macro `appstore_index` and check that your Splunk role may search the index |

Still stuck? [Open an issue](https://github.com/thsngnr/splunk-app-store-connect/issues). Please leave out keys, IDs and
real sales numbers.
