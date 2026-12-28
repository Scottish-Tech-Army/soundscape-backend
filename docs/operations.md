# Operations processes

This document covers how to monitor and operate an existing deployment. It is intended for operators on call for the running service, not for the deployment process itself (which is described in the per-component deployment documents).

It is organised as follows.

- [Dashboards](#dashboards) — the per-component portal dashboards built by each deployment, and what they show.
- [Alerts](#alerts) — the alerts that fire when something is wrong, the first action to take for each, and how to test the certificate alerts.
- [Detailed log monitoring](#detailed-log-monitoring) — the saved log queries used to investigate issues, grouped by component.
- [Usage metrics database](#usage-metrics-database) — connecting to the long-term metrics store, the shape of the data, the meaning of each metric, and backing up and restoring it.
- [Common issues](#common-issues) — failure modes not tied to a specific alert.

## Dashboards

### iOS dashboard

The iOS deployment process creates a dashboard, named after the resource group as `iosNN`. You can view this in the portal. It displays graphs of the following.

- Front Door requests that are at least plausibly valid - i.e. are requesting tiles from one of the valid domains.

- Tile server CPU and memory usage.

- Count of tile server instances and of trigger instances running.

- Requests handled by Front Door (whether reaching this deployment instance or another one). "Total" is the number reaching Front Door, while "Origin" is the number forwarded on to the back end instance. *This includes both iOS and photon server requests.*

- Front Door latency averages.

- Front Door error counts. These are of two categories - *Invalid requests* which are caused by script kiddies and crawlers, and are expected to fail, and *Valid requests* which are not expected to fail.

- Database CPU and memory usage.

- Database storage usage.

- Count of VM instances. There are three counters covering the following.

    - Capacity (how many VMs the VMSS is configured to run - zero normally, one when an ingestion is occurring).

    - Total instances (how many VMs the VMSS actually has). This may differ from capacity if a spot instance has failed, or if the VMSS is in the middle of scaling.

    - Healthy instances (how many VMs the VMSS actually has that are running normally). This may differ from total instances only if a VM has failed, or is in the process of starting up.

    Generally, all three values should be zero, except when an ingestion occurs when they should all increase to one then return to zero after a few (typically ten) hours.

- Tile server requests reaching the actual tile server itself. (This includes metrics for health checks.)

Most of this data can be viewed in the detailed monitoring queries below, with more information.

### Android dashboard

The android deployment process creates a dashboard, named after the resource group as `androidNN`. You can view this in the portal. It displays graphs of the following.

- Ingress and egress rates for the data transfer storage account.

- Storage capacity used for the data transfer storage account.

- Count of VM instances, as for iOS above.

### Photon dashboard

The photon deployment process creates a dashboard, named after the resource group as `photonNN`. You can view this in the portal. It displays graphs of the following.

- Requests handled by Front Door (whether reaching this deployment instance or another one). "Total" is the number reaching Front Door, while "Origin" is the number forwarded on to the back end instance. *This includes both iOS and photon server requests.*

- Count of requests for real photon data that were handled on the main domains, how many hit the cache, and how many were errors.

- Count of error requests, including both requests for photon data and invalid requests.

- Total bytes transmitted by the photon load balancer (to Front Door for either health requests or real traffic).

- VMSS memory and CPU usage.

- Legacy URL traffic (to the old URL, from legacy devices).

- Count of VM instances, as for iOS above. Note however that normally one VM will be active and healthy in normal operation, rather than zero.

## Alerts

A range of alerts are configured, and will be seen in email reports sent to the configured users.
### VM related alerts

These are triggered by VM related incidents, for either iOS or Android.

- Severity 4: a VM (iOS or Android) successfully ran to completion.

    - First action: none — informational only.

- Severity 1: a VM (iOS or Android) reported an error.

    - First action: open the relevant dashboard ([iOS](#ios-dashboard) or [Android](#android-dashboard)) to confirm the VMSS state, then run the high-level ingestion query (`iOS ingestion - high level` or `Android VM processing - high level`) to find the failing step. The detailed-logs query for the same component covers the run output. (For Android, a validation failure is *expected* to leave production untouched: the upload tooling validates new data through the `*-test` workers before promoting it to the production workers, so a failure during validation never changes production. Fix the failing step and re-trigger the timer.)

- Severity 1: a VM (iOS or Android) took so long to complete that it must have failed (and presumably the termination script did not work to report the error).

    - First action: as above. Additionally, check the VMSS in the portal — if a VM is still running, terminate it manually. The next scheduled run will then start cleanly. The cause of the hang is normally visible in the detailed-logs query, even though the VM did not write a final error. (For iOS, the full-globe ingestion normally takes 8–10 hours; in the `iOS ingestion - detailed logs` query `imposm3` logs roughly once a minute, so no output for more than 30 minutes indicates a genuine hang.)

### iOS specific alerts

- Severity 2: errors are reported in Azure Front Door for Soundscape iOS requests.

    - First action: run `iOS Front Door Errors` (note that this query lives in the shared workspace, see below). If errors are concentrated on a single endpoint or path, check the corresponding tilesrv logs (`iOS tilesrv access logs`) for the same time window.

### Photon related alerts

- Severity 4: a reimage of the photon VMSS has started.

    - First action: none — informational only.

- Severity 1: no healthy VMs exist in the photon VMSS.

    - First action: open the [photon dashboard](#photon-dashboard) and check VM instance counts. Run `Photon VM logs - high level` and `Photon Container logs` to find why the VM failed to come up. If the VM is still attempting startup, allow up to 30 minutes — the photon database build is slow.

- Severity 1: more than one VM exists in the photon VMSS, implying that the VMSS reimage failed to complete in some way.

    - First action: run `Photon function app logs` and `Photon VM logs - high level` to find why the reimage health-check loop did not converge. The function app reimage logic lives in `src/trigger/reimage.py`: it waits for both VMs to be healthy before deleting the older one, and times out if the new VM never reaches a healthy state, leaving the VMSS at capacity 2. A manual delete of the stuck instance may be required.

- Severity 2: errors are reported in Azure Front Door for photon requests.

    - First action: run `Photon Front Door Errors` (in the shared workspace, see below) and `Photon Container logs` for the same window.

### Usage metrics alerts

- Severity 2: the daily check for a recent copy of the metrics database has not succeeded for 48 hours. It repeats daily until the check succeeds.

    - First action: in the portal, open the `usagemetrics-*` function app in `soundscape-metrics` and look at the recent invocations of `dbbackup_timer`. If there are failures, the error is in the invocation's log. If there are no invocations, check that the app is running and that its code has been published. After you fix the problem, the next daily check takes any overdue copy, or you can [take one now](#taking-a-copy-now). The database itself is not affected.

    - This alert may fire once when the metrics resource group is first deployed, before the first daily check has run.

### Certificate expiry alerts

These alerts warn before an Azure-managed TLS certificate expires. They discover certificates at evaluation time from Azure Resource Graph, covering every custom domain on the shared Front Door profile (`soundscape-fd` in `soundscape-shared`). Coverage is bounded by the alert identity's Reader scope on `soundscape-shared`, so a Front Door profile created in another resource group would not be monitored; see [architecture.md](architecture.md).

The two rules - `cert-expiry-early-warning` (displayed as *Certificate expiry: early warning*) and `cert-expiry-imminent` (*Certificate expiry: imminent*) - evaluate every six hours. Notifications for a given certificate are muted for 24 hours after firing, so six-hourly evaluation still yields at most one email per certificate per day.

Each affected certificate produces its own alert instance and its own email, so several domains expiring together generate several mails rather than one. Alerts do not auto-resolve — close them manually in the portal once the certificate is renewed.

To list every managed certificate with its expiry date and the days remaining, run the following. It needs `az login` against the subscription and the Azure CLI `resource-graph` extension (installed automatically on first use).

~~~bash
az graph query -q "cdnresources
| where type == 'microsoft.cdn/profiles/secrets'
| project subject = tostring(properties.parameters.subject),
          expires = todatetime(properties.parameters.expirationDate),
          daysLeft = datetime_diff('day', todatetime(properties.parameters.expirationDate), now())
| order by expires asc" -o table
~~~

The same data is visible per-domain on the Front Door `Settings → Domains` pane.

- Severity 3: a Front Door managed certificate's remaining life has just dropped below `CERT_ALERT_EARLY_DAYS` days (30 in production) - the routine early warning. The email names the affected domain and the certificate's expiry date. The rule matches a **one-day band** at that threshold, so each certificate crosses it exactly once and the alert fires **once only** without repeating. A certificate already inside the threshold when the rules are first deployed has passed the band and will never raise an early warning.

  - First action: none urgently. Open the Front Door instance (`soundscape-fd` in `soundscape-shared`) in the portal, find the named domain under `Settings → Domains`, and check its certificate state. For certs which relate to `CNAME` records, renewal should have happened automatically and this is an error; for those with `A` records, the `_dnsauth` `TXT` record must be manually updated and revalidation forced in the portal.

- Severity 1: a Front Door managed certificate will expire within `CERT_ALERT_IMMINENT_DAYS` days (10 in production) - repeats daily for as long as the condition holds. The email names the affected domain and the certificate's expiry date.

    - First action: as above, but urgently, as there is limited time remaining..

#### Testing the certificate alerts

Run this after deploying or changing the shared alerts, to confirm the rule, its managed identity and the action group are all wired up. Because the alerts only fire when a real certificate approaches expiry, the way to test them is to raise a threshold until live certificates breach it.

**Choosing the test value differs between the two alerts.** The imminent alert fires for any certificate inside its threshold, so any comfortably large value (100, say) will trigger it. The early warning only fires inside a **one-day band** just below its threshold, so its test value must be the whole number of days remaining until a live certificate expires, as seen in the portal. A value outside the band produces **no email at all**, which looks identical to a broken deployment, so check the value carefully.

Edit the relevant threshold in `config/shared-cfg.sh`, then re-source the file and redeploy:

~~~bash
. config/shared-cfg.sh
bash scripts/sharedalerts.sh
~~~

Both rules evaluate every six hours, so allow up to that long for the alert to fire. Confirm it in the portal under `Monitor → Alerts`, filtered to the `soundscape-shared` resource group, as well as by the email arriving.

**Restore both thresholds to their production values once testing is finished**, changing `config/shared-cfg.sh` back to `CERT_ALERT_EARLY_DAYS=30` and `CERT_ALERT_IMMINENT_DAYS=10`, then redeploying as above.

## Detailed log monitoring

A range of detailed diagnostics queries have been created which should allow easier checking of logs, with standard logs queries.

*Note on Front Door logs:* unlike the per-component logs (which live in the deployment RG's Log Analytics workspace), all Front Door logs — for both iOS and photon — live in the workspace in the shared resource group `soundscape-shared`. This affects all queries below whose names start with `iOS Front Door` or `Photon Front Door`. Android does not currently have Front Door log queries because Android tile and extracts traffic is served directly by Cloudflare, not Front Door.

### Using the queries

All of the requests listed here are stored in a deployed query pack. To view them, do the following.

- In the [Azure portal](https://portal.azure.com), find the resource group.

- Select the Log Analytics Workspace, and click on it.

- On the left hand panel click on `Logs`

- Click on the `Queries` button to the left of the window.

- Type in `ios` or `android` in the search window. This will show all the relevant saved queries.

- Click on the one you want to view, as listed below.

*If the queries do not show up, this is because you have never selected the query pack. Instead of searching, click the three dots by the search window, click `Select Query Packs` and find the iOS or Android pack.*

### iOS logs

#### Ingestion VMs

The ingestion of data is done by a VM that is started once a week then shuts down again when complete, and generates logs. *These logs do not appear until some time after the VM is created - typically at least ten minutes.* The main logs for this VM are in the following queries.

- `iOS ingestion - high level`: high level logs of when the ingestion started and finished.

- `iOS ingestion - detailed logs`: detailed logs of the ingestion process. These are very large, with logs at roughly one per minute intervals.

When running, the ingestion VM runs a performance test to validate that all is well (the same one run during the cutover process). Results from this test can be viewed with the following queries.

- `iOS summary of performance logs`: a summary of outputs so far, emitted every few minutes.

- `iOS detailed list of perf results`: a detailed view of every request, time taken, and result.

- `iOS detailed list of perf errors`: a detailed view of every request that failed.

You can see how many VMs were running and when using the following.

- `iOS VM instance count`: a view of VM capacity and instance counts over time.

#### Tile server

The tile server has a range of logs.

- `iOS tilesrv access logs`: all access logs for the tile server, one per request. Does not include requests satisfied by front door cache (which do not reach the tilesrv) but does include liveness checks.

- `iOS tilesrv access logs summary`: hourly summary of access logs. *This is very useful for getting an idea of whether all is well.*

#### Function app

The function apps (that trigger VM creation for ingestion) generate logs when they run. They are not usually very important, but if you need them, they are shown here.

- `iOS function app logs`: all low level logs from Azure Functions.

#### Front door logs

- `iOS Front Door metrics`: this shows an hourly summary of incoming traffic to Front Door. *It includes both iOS and photon search requests, unlike the other Front Door requests based on access logs.*

- `iOS Front Door Access Log summary`: this shows a daily summary of incoming traffic, with counts based on parsed into country, URL, and unique users.

- `iOS Front Door Access Logs`: this shows all access logs from Front Door, with some useful information.

- `iOS Front Door Errors`: this is a subset of the access log view that only shows errors.

- `iOS Front Door response times`: this shows a daily summary of response times for successful requests - average, median, and P95 and P99.

#### PostgreSQL logs

These logs show errors from the SQL database.

- `iOS SQL Logs`: all SQL logs from PostgreSQL.

### Android logs

#### Ingestion VMs

The ingestion of data is done by a VM that is started once a week then shuts down again when complete, and generates logs. *These logs do not appear until some time after the VM is created - typically at least ten minutes.* The main logs for this VM are in the following queries.

- `Android VM processing - high level`: high level logs of when the ingestion started and finished.

- `Android VM processing - detailed logs`: detailed logs of the ingestion process. These are very large, with logs at roughly one per minute intervals.

You can see how many VMs were running and when using the following.

- `Android VM instance count`: a view of VM capacity and instance counts over time.

#### Function app

The function app (that triggers VM creation for ingestion) generate logs when they run. They are not usually very important, but if you need them, they are shown here.

- `Android function app logs`: all low level logs from Azure Functions.

#### Cloudflare metrics

The cfmetrics function app runs hourly and writes worker and R2 bucket metrics to Application Insights. All entries use the `CLOUDFLARE:` prefix. The following query is available.

- `Android Cloudflare worker and R2 metrics`: hourly summary of Cloudflare metrics, one row per hour/script/metric combination. Metrics include:

    - `worker requests`: total worker invocations in the hour
    - `worker requests success`: invocations that completed successfully
    - `worker requests scriptThrewException`: invocations where the worker threw an uncaught exception
    - `worker requests clientDisconnected`: invocations where the client disconnected before the response was sent
    - `worker responseBodySize`: total response body bytes sent to clients
    - `worker wallTimeMs`: total wall-clock time in milliseconds across all invocations
    - `worker cpuTimeMs`: total CPU time in milliseconds across all invocations
    - `r2 objectCount`: current number of objects in the R2 bucket
    - `r2 payloadSizeBytes`: current total payload size of the R2 bucket in bytes

    All metrics are reported for both the pmtiles and extracts scripts.

##### Limitations

HTTP response status codes (e.g. 503 "data not available yet" from the extracts worker) are not available via the Cloudflare analytics API at the account level. Distinguishing 503s from 200s requires instrumenting the workers with the Workers Analytics Engine — this is deferred to a future phase.

### Photon logs

Photon log queries are as follows.

#### Photon VM

- `Photon VM logs - high level`: high level logs from the photon server, showing initialisation

- `Photon Container logs`: logs from the containers running on the photon server, showing what both the photon instance itself and the health container are doing.

- `Photon VM instance count`: a view of VM capacity and instance counts over time.

#### Function app

- `Photon function app logs`: all low level logs from Azure Functions; more interesting than for the other cases as the function app logic is more complex.

#### Front door logs

- `Photon Front Door metrics`: this shows an hourly summary of incoming traffic to Front Door. *It includes both iOS and photon search requests, unlike the other Front Door requests based on access logs.*

- `Photon Front Door Access Log summary`: this shows a daily summary of incoming traffic, with counts based on parsed into country, URL, and unique users.

- `Photon Front Door Access Logs`: this shows all access logs from Front Door, with some useful information.

- `Photon Front Door Errors`: this is a subset of the access log view that only shows errors.

- `Photon Front Door response times`: this shows a daily summary of response times for successful requests - average, median, and P95 and P99.

## Usage metrics database

The long-term usage metrics live in a PostgreSQL Flexible Server in the `soundscape-metrics` resource group (see [architecture.md](architecture.md#usage-metrics-architecture)). The reader function apps populate it automatically — nightly timers, plus on-demand backfills run on initial deploy. This section covers connecting to it (including from Superset), the shape of the data and the meaning of each metric, backing up and restoring the data, and recovering admin access. None of it is needed in normal operation. All the commands assume `. config/shared-cfg.sh` has been sourced (for `METRICS_RG`).

### Connecting to the database

There are two ways in, depending on who you are. Either way the client's source IP must be allowed by a firewall rule (the server's default rule admits only Azure-internal callers).

- **Superset / read-only analytics** use the `superset_ro` login, which can only read the `usage_metrics` and `app_usage` tables. Its password is generated once into the metrics Key Vault. The host and database name are deployment outputs:

    ~~~bash
    KV=$(az deployment group show -g ${METRICS_RG} -n metricsdb --query properties.outputs.keyVaultName.value -o tsv)
    az keyvault secret show --vault-name ${KV} --name superset-ro-password --query value -o tsv   # password
    az deployment group show -g ${METRICS_RG} -n metricsdb --query properties.outputs.pgServerFqdn.value -o tsv   # host
    az deployment group show -g ${METRICS_RG} -n metricsdb --query properties.outputs.pgDatabaseName.value -o tsv # database
    ~~~

    Superset's egress IP is allowed by setting `METRICS_SUPERSET_IP` in `shared-cfg.sh` and re-running `metricsschema.sh` (see [infradeploy.md](infradeploy.md#usage-metrics-resource-group-deployment)).

- **Operator / admin** access uses Microsoft Entra — connect as yourself (if you are the server's Entra admin) with an access token as the password, opening a temporary firewall rule for your workstation:

    ~~~bash
    PG_FQDN=$(az deployment group show -g ${METRICS_RG} -n metricsdb --query properties.outputs.pgServerFqdn.value -o tsv)
    PG_DB=$(az deployment group show   -g ${METRICS_RG} -n metricsdb --query properties.outputs.pgDatabaseName.value -o tsv)
    PG_SERVER=$(az deployment group show -g ${METRICS_RG} -n metricsdb --query properties.outputs.pgServerName.value -o tsv)
    MY_IP=$(curl -fsS https://api.ipify.org)
    az postgres flexible-server firewall-rule create --resource-group ${METRICS_RG} \
        --server-name ${PG_SERVER} --name operator-adhoc --start-ip-address ${MY_IP} --end-ip-address ${MY_IP}
    export PGPASSWORD=$(az account get-access-token --resource-type oss-rdbms --query accessToken -o tsv)
    psql "host=${PG_FQDN} port=5432 dbname=${PG_DB} user=$(az ad signed-in-user show --query userPrincipalName -o tsv) sslmode=require"
    # ... and when done, close the rule:
    az postgres flexible-server firewall-rule create --resource-group ${METRICS_RG} \
        --server-name ${PG_SERVER} --name operator-adhoc --start-ip-address 192.0.2.1 --end-ip-address 192.0.2.1
    ~~~

    The `oss-rdbms` token lasts about an hour.

    The rule is closed rather than deleted because of the [deletion lock](#working-with-the-locks).

### Connecting Superset

The whole point of the store is to be a database [Superset](https://superset.apache.org/) can be pointed at. Superset connects with the read-only `superset_ro` login over a SQLAlchemy URI.

- **Allow Superset's source IP.** Set `METRICS_SUPERSET_IP` in `config/shared-cfg.sh` to Superset's egress IP, then run `bash scripts/metricsschema.sh` to add the firewall rule. (The rule lives in the schema script, not the deployment template, so re-running `metricsdeploy.sh` will not add it.)

- **Get the connection string.** This prints a ready-to-paste SQLAlchemy URI for `superset_ro`:

    ~~~bash
    bash scripts/metricsconnstr.sh
    ~~~

    The output looks like:

    ~~~
    postgresql://superset_ro:<url-encoded-password>@<host>:5432/metrics?sslmode=require
    ~~~

- Create the database in superset (assuming it is not there already).

    - Click on `Settings` (top right)

    - Pick `Database Connections` from the list that appears

    - Click on the `+ Database` button on the top right of the resulting screen.

    - Select `PostgreSQL` as a database type

    - It asks a load of nonsense. Click on `Connect this database using a SQLAlchemy URI string`

    - Fill in the fields.

        - A display name `Soundscape Backend Usage` is good

        - SQLAlchemy URI should be that big old connection string you obtained above.

        - When you have filled in the above, the `Test Connection` option should just work.

        - Then click on the big `Connect` button

- Create a dataset in superset. Do not click on the `Datasets` link, as that is an evil snare to trap the unwary.

    - Click on the `SQL` dropdown at the top of the page.

    - Beneath that, select `SQL Labs`

    - That then gives you some options.

        - Pick your database, that you probably named `Soundscape Backend Usage` above

        - Pick the `public` schema

        - Pick the `usage_metrics` table

    - Enter a query. `SELECT * FROM usage_metrics` is fine

    - Click on `Save dataset` (hidden in a dropdown next to the `Save` option)

    - That then lets you pick a name for the dataset. `Soundscape Backend Usage Data` is good here.

    - Do the same again for the `app_usage` table, as a separate dataset.

- Create a dashboard in superset, with charts. This is more or less left as an exercise for the reader; initially I created three charts, iOS request, iOS sessions, and all requests. Each of these was a line graph, with:

    - `metric_ts` on the x axis

    - `SUM(value)` on the y axis

    - Either `metric_name` or `country` as the dimensions (the latter for iOS)

    - For the iOS graph, filters to only pick out a single metric.

    I also added a time grain filter so the graph could show daily or weekly data points.

- App usage charts are different, because [app usage counts must not be added up](#app-usage). Use a line graph, with:

    - `period_start` on the x axis, with a time grain no longer than the metric's own period

    - `MAX(value)` on the y axis (each point is a single row, so this adds nothing up)

    - A filter to pick out a single `metric_name`

    - For a chart of totals: a filter that sets `dimension` to `total`, and `platform` under Superset's `Dimensions`

    - For a chart of countries: filters that set `dimension` to `country` and `platform` to one platform, and `dimension_value` under Superset's `Dimensions`

### The data

There are two tables: `usage_metrics` for the back end, and `app_usage` for the apps. Superset shows the names of the metrics but not their meaning, so this section is the reference for what each one measures.

#### Back-end usage

`usage_metrics` is a narrow table: one row per `(metric_ts, metric_name, source_rg, country)`, all hourly (UTC). `source_rg` lets you sum or split a metric across instance cutovers; `country` is the Front Door client country (NULL for the Cloudflare metrics, which have no country dimension). For example, a per-day summary:

    ~~~sql
    SELECT date_trunc('day', metric_ts)::date AS day, metric_name, sum(value) AS total
    FROM usage_metrics
    GROUP BY day, metric_name ORDER BY day, metric_name;
    ~~~

Each reader re-reads a trailing window nightly and upserts, so recent hours self-correct and rows are never deleted. History dates back to 30 days before first running (June 2026) for Front Door metrics (`ios_*`, `photon_*`) and 90 days for Cloudflare metrics (`pmtiles_*`, `offline_maps_*`).

The metrics (`metric_name` values) are below. All are hourly counts.

| `metric_name` | Meaning |
|---|---|
| `ios_requests` | Successful iOS tile requests (HTTP 200) served via Front Door. |
| `ios_requests_origin` | Successful iOS tile requests served from the origin (cache MISS), i.e. not from the CDN cache. A subset of `ios_requests`. |
| `ios_requests_error` | Failed iOS tile requests (non-200). |
| `ios_requests_http2` | Successful iOS tile requests carried over HTTP/2. A subset of `ios_requests`. |
| `ios_sessions` | iOS client sessions starting in the hour. A client is an IP:port; a gap longer than the session timeout starts a new session. |
| `ios_sessions_http2` | iOS sessions starting in the hour that used HTTP/2 exclusively (no HTTP/1.1 requests). A subset of `ios_sessions`. |
| `photon_requests` | Successful Photon search requests (HTTP 200) served via Front Door. |
| `photon_requests_origin` | Successful Photon requests served from the origin (cache MISS). A subset of `photon_requests`. |
| `photon_requests_error` | Failed Photon requests (non-200). |
| `photon_sessions` | Photon client sessions starting in the hour (same session definition as `ios_sessions`). |
| `pmtiles_requests` | Total requests to the Cloudflare pmtiles worker (Android map tiles); the long-term store of its `worker requests` count — see [Cloudflare metrics](#cloudflare-metrics). |
| `offline_maps_downloads_success` | Successful offline-map downloads (the Cloudflare extracts worker's `worker requests success` count) — see [Cloudflare metrics](#cloudflare-metrics). |

#### App usage

`app_usage` holds the number of people using the Android and iOS apps, from Google Analytics. It is a narrow table, with one row per combination of these columns:

| Column | Meaning |
|---|---|
| `period_start` | First day of the day, week or month. Weeks run from Monday to Sunday. |
| `metric_name` | One of the metrics below. |
| `platform` | `Android` or `iOS`. |
| `dimension` | `total`, or `country` for a breakdown by country. |
| `dimension_value` | `TOTAL`, or the name of the country. `Unknown` means that Google could not tell. |

| `metric_name` | Meaning |
|---|---|
| `active_users_daily` | People who used the app that day: what Google calls *active users*. |
| `active_users_weekly` | People who used the app at least once that week. |
| `active_users_monthly` | People who used the app at least once that calendar month. |

**Never add these numbers up**, whether over time or across countries. Someone who uses the app every day is counted once in each day, but only once in the month. For a monthly count, use `active_users_monthly`; for a count of all countries, use `dimension = 'total'`.

So every chart must filter on one `metric_name` and one `dimension`, and show each `platform` separately. For example, monthly users by country for Android:

~~~sql
SELECT period_start, dimension_value AS country, value
FROM app_usage
WHERE metric_name = 'active_users_monthly' AND dimension = 'country' AND platform = 'Android'
ORDER BY period_start, value DESC;
~~~

Some limits to know about:

- The current day, week and month are incomplete, so the last point on a chart is always low. Google also goes on revising recent data for a few days. The nightly run re-reads this month and last month to pick that up.
- Google's counts are estimates. It recognises a copy of the app rather than a person, so someone with two phones counts twice.
- Google may leave out very small counts to protect privacy, or merge rare countries into `(other)`. The function app logs a warning when that happens.
- Days begin and end in the time zone set in Google Analytics, not UTC.

### Backups and deletion lock

Most of the history in this database cannot be collected again, so it is protected in three ways, all set up by `metricsdeploy.sh`.

| Protection | Use it for |
|---|---|
| **Automatic backups**: Azure can restore the server to any point in the last 35 days. | Recent damage, or anything that needs an exact time. |
| **Weekly copies**: the `usagemetrics-*` function app copies every table to a separate storage account, where copies are kept for a year. | Damage noticed late, or loss of the server. |
| **Deletion locks**: `metrics-pg-no-delete` on the server and `metrics-backup-no-delete` on the storage account. | Preventing accidental deletion. |

The copies are in the same Azure subscription as the server, so they would not survive losing the subscription.

#### Restoring an automatic backup

A restore always creates a new server and leaves the live one alone:

~~~bash
PG_SERVER=$(az deployment group show -g ${METRICS_RG} -n metricsdb --query properties.outputs.pgServerName.value -o tsv)
az postgres flexible-server restore --resource-group ${METRICS_RG} --name <new-server-name> \
    --source-server ${PG_SERVER} --restore-time <UTC time, e.g. 2026-12-01T09:00:00Z>
~~~

Firewall rules are not carried over, so add one for your workstation before connecting to the new server. Copy what you need back to the live server, then delete the new one.

#### Taking a copy now

Do this before any risky change to the database. In the portal, open the `usagemetrics-*` function app in `soundscape-metrics`, select the `dbbackup_now` function, and use `Code & Test → Test/Run` with the `POST` method. The response names the new copy and gives the number of rows in each table.

The next scheduled copy is then due a week later. The `BACKUP_INTERVAL_DAYS` setting of the function app controls this interval.

#### Restoring a copy

This loads a copy into a temporary PostgreSQL server on your own machine, which needs Docker and `psql`. You must be the operator who last ran `metricsdeploy.sh`, which grants that person read access to the copies.

- Start the temporary server. This prints the command to connect to it.

    ~~~bash
    bash scripts/metricsrestore.sh start
    ~~~

- List the copies.

    ~~~bash
    bash scripts/metricsrestore.sh list
    ~~~

- Load one of them. The script checks the row counts, and ends with `SUCCESS`.

    ~~~bash
    bash scripts/metricsrestore.sh copy <name from the list>
    ~~~

- Connect with the `psql` command that the script printed, and extract anything you need. To load a different copy, stop the temporary server and start it again first.

- When you have finished, remove the temporary server and its data.

    ~~~bash
    bash scripts/metricsrestore.sh stop
    ~~~

#### Replacing a lost server

If the live server has been lost, load the copy before the next nightly run, which would add rows and so stop the copy loading:

- Recreate the server with `metricsdeploy.sh` and `metricsschema.sh`.

- Load the newest copy straight into it. This needs no temporary server, and refuses to touch tables that already hold data.

    ~~~bash
    bash scripts/metricsrestore.sh list
    bash scripts/metricsrestore.sh copy <name from the list> --live
    ~~~

- Give the live Android instance's reader access again, by repeating the `metricsschema.sh --add-writer` step in [androiddeploy.md](androiddeploy.md#deploying-in-azure).

- Collect what was missed since the copy. Run the shared reader's [backfills](infradeploy.md#usage-metrics-resource-group-deployment), and `usagemetrics_backfill` in the `usagemetrics-*` function app of the live Android resource group. If the copy is more than 30 days old, add a `days` query parameter to `usagemetrics_backfill`.

#### Adding a table

Define a new table in `scripts/metricsschema.sql`, and add it to the `GRANT` lines for the shared reader and for `superset_ro` in `scripts/metricsschema.sh`. Then run `bash scripts/metricsschema.sh` to apply the change. The weekly copy includes every table automatically, but fails if the shared reader cannot read one.

#### Working with the locks

The lock on the server also stops its firewall rules being deleted, though they can still be changed. To close a rule, set its start and end addresses to `192.0.2.1`, a reserved address that cannot be routed to. The scripts that connect to the database do this to their own rule, `operator-schema-apply`, so it stays on the server between runs. Both locks also stop anyone deleting the `soundscape-metrics` resource group.

To delete something that a lock protects, remove the lock first. Unless you are retiring the server, re-run `metricsdeploy.sh` afterwards to restore the lock.

~~~bash
az lock list --resource-group ${METRICS_RG} --query "[].{name:name, id:id}" -o table
az lock delete --ids <id from the list>
~~~

### Recovering admin access

The database has no SQL admin by default — access is via Microsoft Entra. If whoever set it up is unavailable, any subscription **Owner** can take over without prior database access:

- Make yourself the server's Entra admin — a pure control-plane operation, via the portal (the server's *Authentication* blade) or:

    ~~~bash
    az postgres flexible-server microsoft-entra-admin create --resource-group ${METRICS_RG} --server-name ${PG_SERVER} \
        --display-name "$(az ad signed-in-user show --query userPrincipalName -o tsv)" \
        --object-id "$(az ad signed-in-user show --query id -o tsv)"
    ~~~

    then connect as the operator above (Entra token as password).

- Alternatively, the native break-glass admin password is in the metrics Key Vault (`metkv*`) as `pg-admin-password` (username `metricsadmin`), for password auth if Entra is unavailable.

## Common issues

Most failure modes are alert-driven — their first-actions are in the [Alerts](#alerts) section above, and the per-component log queries below cover the rest. This section captures the remaining issues that are *not* tied to a specific alert.

- **`PrincipalNotFound` during `iosbase.sh`.** Intermittent. The base deploy script assigns a managed identity a role before Entra has propagated the identity's existence. The script will then fail with `PrincipalNotFound`. Mitigation: simply re-run `iosbase.sh`. The script is safe to re-run.

- **Function apps after a Python version change.** If a template deployment changes the Python version of an existing function app, publish its code again straight away with `bash scripts/functionapp.sh <resource group>`. The published packages were built for the old version, and may not load on the new one.

- **App usage data has stopped updating.** There is no alert for this. In the portal, open the `usagemetrics-*` function app in `soundscape-metrics` and look at the recent invocations of `appusage_timer`. An `HTTP 401` or `403`, an `invalid_grant` error, or an error about the key, means that access to Google Analytics has been lost: see [googleanalytics.md](googleanalytics.md) for checking and replacing the key. Once fixed, the next nightly run fills any gap in this month and last month; to fill an older gap, [load past data](infradeploy.md#usage-metrics-resource-group-deployment).

- **Front Door 5xx spike with no corresponding origin spike.** Front Door reports errors that the origin never sees (TLS handshake failures, Front Door internal errors). Run `iOS Front Door Errors` (or `Photon Front Door Errors`) and check the error category column — `OriginConnectionAborted` and similar indicate origin-side issues; other categories may indicate Front Door or client-side issues.
