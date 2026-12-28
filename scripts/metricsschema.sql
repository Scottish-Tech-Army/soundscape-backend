-- Tables of the usage-metrics database. Applied by metricsschema.sh to the live server, and
-- by metricsrestore.sh to the server a copy is restored to. Must be safe to re-run.

-- Narrow/long metrics table + natural-key unique index. NULLS NOT DISTINCT makes two
-- NULL countries collide, so the Cloudflare (NULL-country) rows upsert to one row/hour.
CREATE TABLE IF NOT EXISTS usage_metrics (
    metric_ts    timestamptz  NOT NULL,  -- start of the hour, UTC
    metric_name  varchar(64)  NOT NULL,  -- e.g. 'ios_requests', 'ios_sessions'
    source_rg    varchar(64)  NOT NULL,  -- originating RG; sum/zoom across cutovers
    country      varchar(128),           -- Front Door clientCountry_s verbatim; NULL where none
    value        bigint       NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_usage_metrics
    ON usage_metrics (metric_ts, metric_name, source_rg, country) NULLS NOT DISTINCT;

-- App usage from Google Analytics. Counts of unique users cannot be added up, so every
-- period length, total and breakdown has rows of its own. Charts must therefore filter on
-- metric_name and dimension.
CREATE TABLE IF NOT EXISTS app_usage (
    period_start     date              NOT NULL,  -- first day of the day, week or month
    metric_name      varchar(64)       NOT NULL,  -- e.g. 'active_users_weekly'
    platform         varchar(32)       NOT NULL,  -- 'Android' or 'iOS'
    dimension        varchar(64)       NOT NULL,  -- 'total' (no breakdown) or e.g. 'country'
    dimension_value  varchar(256)      NOT NULL,  -- 'TOTAL', or e.g. the country's name
    value            double precision  NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_app_usage
    ON app_usage (period_start, metric_name, platform, dimension, dimension_value);
