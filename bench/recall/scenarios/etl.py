"""Backfilling an events warehouse after a timezone bug."""
import random

from ._common2 import B, G, R, V, at, chk, make, val

SID, TITLE, SEED = "etl", "Event warehouse backfill after a timestamp bug", 127

STORES = ["berlin-01", "lisbon-02", "austin-03", "denver-04", "osaka-05", "perth-06", "toronto-07", "oslo-08"]
MARTS = ["daily_sales", "hourly_traffic", "promo_effect", "staffing_forecast", "loyalty_points", "tax_report"]


def zrow(rng, i):
    """One store-day; only stores on till software 5.2.0 disagree."""
    st, day, z = STORES[i % len(STORES)], 1 + i // len(STORES) % 14, rng.randint(900, 6200)
    moved = 0 if st in ("lisbon-02", "perth-06") else rng.choice([-1, 1]) * rng.randint(20, 400)
    return {"st": st, "d": day, "z": z, "w2": z + moved}


def forecast_row(rng, i):
    """Night staffing of the bad forecast; constant per store and hour."""
    st, hour, day = STORES[i % len(STORES)], (i // len(STORES)) % 7, 16 + (i // (len(STORES) * 7)) % 7
    fixed = {("austin-03", 3): 4, ("denver-04", 4): 3}
    staff = fixed.get((st, hour), (STORES.index(st) * 3 + hour) % 4)
    return {"st": st, "d": day, "h": hour, "s": staff}


def session(s):
    s.t("The Austin store manager says yesterday's sales dashboard shows purchases at 3 in the morning. They're closed then. Can you look?",
        "The warehouse has a block of Austin purchases outside opening hours, and the raw events carry local wall-clock time labelled as UTC. It is not limited to yesterday.",
        B("bq query 'select extract(hour from event_ts at time zone \"America/Chicago\") h, count(*), sum(amount) from events.purchases where store=\"austin-03\" and date(event_ts)=\"2026-11-10\" group by 1'", V(
            "store austin-03, 2026-11-10 (hours in store local time; opening 09:00-21:00)\nrows outside opening hours: 412 of 1,930 (21.3%), amount 18,204.55 USD\nfirst affected event_ts 2026-10-28\n\nevent_id  event_ts_utc  local_hour  amount",
            "ev_{hex}  2026-11-10T{h:02d}:{m:02d}Z  {lh:>2}  {a:>7.2f}", h=(3, 23), m=(0, 59), lh=(0, 23), a=(2.0, 240.0))),
        B("gsutil cat gs://raw-events/2026/11/10/austin-03/pos-*.json.gz | zcat | head -n 200", V(
            "raw POS events, austin-03\n\"ts\" has a Z suffix but equals the till's wall clock (receipt 0041 printed 09:14, ts=2026-11-10T09:14:02Z; correct UTC is 15:14:02Z)",
            "{{\"ts\":\"2026-11-10T{h:02d}:{m:02d}:{sec:02d}Z\",\"store\":\"austin-03\",\"till\":{t},\"sw\":\"5.2.0\",\"amount\":{a:.2f},\"received_at\":\"2026-11-10T{h2:02d}:{m:02d}:{sec:02d}Z\"}}", _h=lambda r, i: (lambda h: {"h": h, "h2": (h + 6) % 24})(r.randint(9, 20)), m=(0, 59), sec=(0, 59), t=(1, 6), a=(2.0, 240.0))))

    s.t("Is it just Austin, or every store?",
        "It follows the till software version: every store that upgraded to 5.2.0 is affected, each shifted by its own UTC offset. Stores still on 5.1.4 are fine.",
        B("bq query -f audit/offset_by_store.sql", V(
            "median(received_at - ts) by store and till software since 2026-10-20\nstore       sw     median_offset_min  events\nberlin-01   5.2.0                -60   88,410\nlisbon-02   5.1.4                  0   61,002\naustin-03   5.2.0                360   54,880\ndenver-04   5.2.0                420   40,118\nosaka-05    5.2.0               -540   71,330\nperth-06    5.1.4                  0   22,904\ntoronto-07  5.2.0                300   48,775\noslo-08     5.2.0                -60   30,551\n\ndaily detail",
            "2026-11-{d:02d}  {st:<11} events={e}  late_over_1h={l}", d=(1, 10), st=STORES, e=(900, 6200), l=(0, 90))),
        B("psql \"$MDM\" -c 'select store, till, sw, upgraded_at from till_software order by upgraded_at'", V(
            "5.2.0 rollout: first till 2026-10-28T02:00 local (berlin-01), last 2026-11-03 (denver-04); 41 tills upgraded\n\nstore  till  sw  upgraded_at",
            "{st:<11} {t}  5.2.0  2026-{d} 02:{m:02d}", st=["berlin-01", "austin-03", "denver-04", "osaka-05", "toronto-07", "oslo-08"], t=(1, 8), d=["10-28", "10-29", "10-30", "11-02", "11-03"], m=(0, 59))))

    s.t("Why did the old pipeline not notice?",
        "The ingest only rejects timestamps in the future, so stores east of UTC had some events dropped while western ones slid through silently. That means there is missing data too.",
        R("pipelines/ingest/validate.py",
          "MAX_FUTURE_SKEW = timedelta(minutes=10)\n\ndef validate(event, received_at):\n    ts = parse_ts(event[\"ts\"])\n    if ts > received_at + MAX_FUTURE_SKEW:\n        return Reject(\"future_timestamp\")       # goes to dead letter, 30 day retention\n    return Accept(event)\n"),
        B("gsutil ls -l gs://dead-letter/pos/ | python audit/dlq_summary.py", V(
            "dead letter since 2026-10-28: 101,884 events rejected as future_timestamp (osaka-05 71,330, berlin-01 and oslo-08 the rest)\noldest object expires 2026-11-27 (30 day retention)\n\nobject  events  bytes",
            "gs://dead-letter/pos/2026-{d}/part-{i:05d}.json.gz  {e}  {b}", d=["10/28", "10/31", "11/04", "11/09"], e=(80, 900), b=(9000, 90000))))

    s.t("Copy the dead letter somewhere safe before anything else.",
        "All dead-letter objects are copied to a bucket with no expiry and the counts match.",
        B("gsutil -m cp -r gs://dead-letter/pos/ gs://incident-hold/pos-2026-11/ && python audit/verify_copy.py", V(
            "copied 1,204 objects, 101,884 events, 38.6 MB; checksums match 1,204/1,204; lifecycle: none\n\nobject  crc32c  status",
            "part-{i:05d}.json.gz  {hex}  ok")))

    s.t("What depends on the purchases table?",
        "Six marts read it, and the tax report is the sensitive one because it assigns sales to calendar days. Two of them have already been exported externally.",
        B("dbt ls --select purchases+ --output json", V(
            "downstream of events.purchases\nmart               schedule  exported_externally\ndaily_sales        hourly    finance system\nhourly_traffic     hourly    -\npromo_effect       daily     -\nstaffing_forecast  weekly    -\nloyalty_points     15 min    CRM\ntax_report         monthly   accountant (October filed 2026-11-05)\n\nmodels",
            "{m}.{stage}_{i}  materialized={mat}", m=MARTS, stage=["stg", "int", "fct"], mat=["view", "table", "incremental"])),
        B("bq query -f audit/tax_october.sql", V(
            "October tax report: sales moved across a day boundary 4,902; moved across the month boundary (Oct<->Nov) 188, amount 7,341.20 EUR equivalent\n\nstore  event_id  booked_day  true_day  amount",
            "{st:<11} ev_{hex}  2026-10-{d:02d}  2026-10-{d2:02d}  {a:.2f}", st=["austin-03", "denver-04", "osaka-05", "toronto-07"], _d=lambda r, i: (lambda d: {"d": d, "d2": d + 1})(r.randint(28, 30)), a=(2.0, 240.0))),
        B("bq query -f audit/loyalty_impact.sql", V(
            "loyalty: double-day bonus 2026-11-01 applied to wrong purchases: 2,210 members under-awarded, 1,874 over-awarded; net points owed 412,300\n\nmember  awarded  correct",
            "m_{hex}  {a}  {c}", a=(0, 900), c=(0, 900))))

    s.t("Ground rule for the fix: we don't overwrite the raw bucket. Raw is what the tills sent, even if it's wrong. Corrections happen in the layer above, so we can redo them if we get the offset wrong.",
        "Understood, raw stays untouched. The correction goes into the staging transform, keyed on till software version, so it can be re-run.",
        R("pipelines/dbt/models/staging/stg_purchases.sql",
          "{{ config(materialized='incremental', partition_by={'field': 'event_date', 'data_type': 'date'}) }}\nselect event_id, store, till, sw, amount,\n       cast(ts as timestamp) as event_ts,\n       date(cast(ts as timestamp)) as event_date,\n       received_at\nfrom {{ source('raw', 'pos_events') }}\n{% if is_incremental() %} where received_at > (select max(received_at) from {{ this }}) {% endif %}\n"),
        B("bq show --format=prettyjson events.stg_purchases && bq query 'select count(*) from events.INFORMATION_SCHEMA.PARTITIONS where table_name=\"stg_purchases\"'", V(
            "stg_purchases: 412,880,114 rows, 71.4 GB, 1,045 daily partitions; time travel window 7 days\n\npartition  rows  size_mb",
            "2026{d}  {r}  {m:.1f}", d=["1020", "1025", "1028", "1030", "1102", "1105", "1109"], r=(380000, 520000), m=(61.0, 82.0))))

    s.t("How exactly do you compute the right time? DST ended in the middle of this.",
        "Treat the value as local time in the store's zone and convert, which handles the daylight saving change. The repeated hour in Europe and North America needs the received time to disambiguate.",
        R("pipelines/dbt/macros/fix_ts.sql",
          "{% macro fix_ts(ts, tz, sw, received_at) %}\ncase\n  when {{ sw }} != '5.2.0' then cast({{ ts }} as timestamp)\n  else (select candidate from unnest([\n          timestamp(datetime(cast({{ ts }} as timestamp)), {{ tz }}),\n          timestamp_add(timestamp(datetime(cast({{ ts }} as timestamp)), {{ tz }}), interval 1 hour)]) candidate\n        order by abs(timestamp_diff({{ received_at }}, candidate, second)) limit 1)\nend\n{% endmacro %}\n"),
        B("dbt test --select fix_ts_cases", V(
            "18 passed, 2 failed\nFAIL dst_repeated_hour_offline_till: till offline 7h, received_at picks the wrong candidate\nFAIL dst_repeated_hour_toronto: same cause\n\ncase  store  input  expected",
            "case_{n:02d}  {st:<11} 2026-11-01T01:{m:02d}:00  ok", st=STORES, m=(0, 59))),
        B("bq query -f audit/ambiguous_hour.sql", V(
            "events in the repeated local hour: 1,388; of those received more than 1h late (ambiguous): 61, across austin-03, toronto-07, denver-04\n\nevent_id  store  till  delay_min",
            "ev_{hex}  {st:<11} {t}  {d}", st=["austin-03", "toronto-07", "denver-04"], t=(1, 8), d=(61, 600))))

    s.t("Handle those ambiguous ones explicitly.",
        "The till writes a monotonically increasing receipt number, so ambiguous events can be ordered against neighbours from the same till. All test cases pass now.",
        B("git diff pipelines/dbt && dbt test --select fix_ts_cases", V(
            "+-- ambiguous rows (late in repeated hour): resolve by receipt_no order within (store, till)\n+    lag(receipt_no) over (partition by store, till order by receipt_no) as prev_receipt\n20 passed, 0 failed\nambiguous rows resolved by receipt order: 61 of 61; 0 left for manual review\n\nsample",
            "ev_{hex}  till={t}  receipt={rn}  resolved={o}", t=(1, 8), rn=(1000, 9999), o=["first_hour", "second_hour"])))


    s.t("How did the till software get the offset wrong? Ask the vendor's release notes.",
        "Version 5.2.0 moved to a new date library and formats local time with a literal Z. The vendor lists it as a known issue.",
        R("vendor/pos_release_notes.md",
          "POS 5.2.0 (2026-10-27): new date handling library; faster receipt printing; EMV kernel update.\nKnown issue POS-3311 (added 2026-11-09): transaction timestamps are serialised as local time with a 'Z' suffix. Fixed in 5.2.1 (expected 2026-11-13).\nWorkaround: none on device.\n"),
        B("curl -s https://vendor.example.test/api/issues/POS-3311 | jq", V(
            "{{\"id\":\"POS-3311\",\"status\":\"fix_in_qa\",\"affected\":[\"5.2.0\"],\"fixed_in\":\"5.2.1\",\"reported\":\"2026-11-09\",\"customers_affected\":61}}\n\ncomment feed",
            "{{\"at\":\"2026-11-{d:02d}T{h:02d}:{m:02d}Z\",\"by\":\"{b}\",\"text\":\"{t}\"}}", d=(9, 11), h=(0, 23), m=(0, 59), b=["vendor-support", "customer", "vendor-eng"], t=["we see the same", "confirmed on our side", "any ETA?", "QA in progress", "does it affect end of day reports?"])))

    s.t("Do the tills' own end-of-day reports agree with us on totals?",
        "Z-reports use the till's local day and are right. Comparing them to the warehouse shows exactly the sales that moved across midnight.",
        B("python audit/zreport_compare.py --from 2026-10-28", V(
            "Z-report vs warehouse: days with count mismatch 96 of 112 store-days on 5.2.0 stores; 0 of 28 on 5.1.4 stores\n\nstore day z_count wh_count",
            "{st:<11} 2026-11-{d:02d} {z} {w2}", _x=zrow)),
        R("audit/zreport_compare.py",
          "for store, day in store_days(since):\n    z = load_zreport(store, day)                       # till local day\n    wh = bq(\"select count(*), sum(amount) from events.purchases where store=@s and date(event_ts)=@d\")\n    report(store, day, z.count - wh.count, z.total - wh.total)\n"))

    s.t("What other event types come from the tills? It won't only be purchases.",
        "Refunds, voids and staff clock-ins share the same serializer. Staffing forecasts use the clock-ins, so those are affected too.",
        B("bq query -f audit/event_types.sql", V(
            "affected events since 2026-10-28 by type: purchase 7,011,340 | refund 88,402 | void 41,118 | clock_in 12,880 | drawer_open 301,775\n\ntype store count",
            "{t} {st} {c}", t=["purchase", "refund", "void", "clock_in", "drawer_open"], st=STORES, c=(10, 90000))),
        G("clock_in|refund", "pipelines/dbt/models", V(
            "pipelines/dbt/models/staging/stg_clockins.sql:4: cast(ts as timestamp) as clock_in_ts\npipelines/dbt/models/staging/stg_refunds.sql:4: cast(ts as timestamp) as refund_ts\nrefs",
            "pipelines/dbt/models/marts/{m}_{i}.sql:{ln}: from {{{{ ref('{r}') }}}}", m=MARTS, ln=(3, 90), r=["stg_clockins", "stg_refunds", "stg_voids", "stg_purchases"])))

    s.t("Include refunds, voids and clock-ins in the scope. How big is the query bill going to be?",
        "A full rebuild of the affected partitions is modest. Doing it for every model from the beginning would be far more, and is not needed.",
        B("bq query --dry_run -f backfill/estimate.sql && python backfill/cost.py", V(
            "dry run estimate: affected partitions 1.9 TB processed, about 11.90 USD; full history rebuild 88 TB, about 550 USD\n\nmodel partitions gb",
            "{m}_{i} {p} {g:.1f}", m=MARTS, p=(1, 14), g=(0.2, 120.0))),
        B("bq ls -j -n 100 | python backfill/slot_usage.py", V(
            "reservation 500 slots; median utilisation 38%; peak 92% between 06:00-08:00 UTC when dashboards refresh\n\nhour slots",
            "2026-11-{d:02d}T{h:02d} {s}", d=(8, 11), h=(0, 23), s=(20, 470))))

    s.t("Schedule it away from the dashboard refresh. Who needs to know before we change numbers?",
        "Finance, the store managers and the loyalty team, since their published figures will move. I drafted a short heads-up.",
        R("comms/heads_up.md",
          "Sales figures for 28 October to today will be corrected for stores on till software 5.2.0 (Austin, Denver, Toronto, Berlin, Osaka, Oslo).\nDaily totals will move between days. Monthly totals move little except where a month boundary is involved.\nWe will send before and after figures.\n"),
        B("python ops/consumers.py --dataset events", V(
            "direct consumers of events.*: 9 service accounts, 41 users in last 30d; scheduled exports: 3\n\nprincipal queries_30d last",
            "{p}_{i}@example.test {q} 2026-11-{d:02d}", p=["analyst", "bi-service", "store-mgr", "finance"], q=(1, 900), d=(1, 11))))

    s.t("What's the dead letter retention risk exactly? When do we lose things?",
        "The oldest rejected events would have expired in late November. With the copy taken, that deadline no longer matters.",
        B("gsutil lifecycle get gs://dead-letter && gsutil ls -L gs://dead-letter/pos/2026/10/28/ | head -100", V(
            "lifecycle: delete age>30d; oldest object 2026-10-28T02:14:11Z, would delete 2026-11-27\n\nobject created size",
            "part-{i:05d}.json.gz 2026-10-28T{h:02d}:{m:02d}Z {s}", h=(2, 23), m=(0, 59), s=(9000, 90000))),
        B("zcat gs-copy/pos-2026-11/part-00001.json.gz | head -100", V(
            "rejected osaka-05 events (reason future_timestamp): ts is 9h ahead of received_at",
            "{{\"ts\":\"2026-10-28T{h:02d}:{m:02d}:00Z\",\"received_at\":\"2026-10-28T{h2:02d}:{m:02d}:05Z\",\"store\":\"osaka-05\",\"till\":{t},\"amount\":{a},\"reason\":\"future_timestamp\"}}", _h=lambda r, i: (lambda h: {"h": h, "h2": h - 9})(r.randint(9, 20)), m=(0, 59), t=(1, 6), a=(100, 24000))))

    s.t("Is the weekly staffing forecast already using the bad data?",
        "Yes, the forecast published on the ninth learned a phantom night peak for several stores. It should be regenerated after the backfill.",
        B("bq query 'select store, hour, forecast_staff from marts.staffing_forecast where week=\"2026-11-16\" and hour between 0 and 6'", V(
            "forecast week 2026-11-16 recommends staff at night: austin-03 03:00 = 4, denver-04 04:00 = 3 (stores closed)\n\nstore day hour staff",
            "{st} 2026-11-{d} {h:02d}:00 {s}", _x=forecast_row)),
        R("pipelines/forecast/train.py",
          "WINDOW_DAYS = 28\ndef features(store):\n    return bq(\"select extract(hour from event_ts) h, extract(dayofweek from event_ts) dow, count(*) n \"\n              \"from events.purchases where store=@s and event_date >= date_sub(current_date(), interval 28 day) group by 1,2\")\n"))

    s.t("Hold publishing next week's schedule until it's regenerated.",
        "The publish job is paused. Store managers see the previous week's schedule in the meantime.",
        B("airflow dags pause staffing_publish && airflow dags list-runs -d staffing_publish", V(
            "staffing_publish paused 2026-11-12T16:00Z; next scheduled run would have been 2026-11-13T06:00Z\n\nrun state start",
            "scheduled__2026-{m}-{d:02d} {s} 06:00", m=[9, 10, 11], d=(1, 28), s=["success"] * 9 + ["failed"])),
        B("python ops/schedule_status.py --week 2026-11-16", V(
            "8 stores; schedules published: 0; fallback in use: week 2026-11-09\n\nstore shifts hours",
            "{st} {n2} {h}", st=STORES, n2=(20, 80), h=(160, 640))))


    s.t("Is anything besides tills sending into the same raw table?",
        "The web shop writes there too, but it stamps time on the server and is unaffected.",
        B("bq query 'select source, count(*), approx_quantiles(timestamp_diff(received_at, ts, minute),2)[offset(1)] from raw.pos_events group by 1'", V(
            "source count median_offset_min\npos_till 9,104,882 (mixed by version)\nweb_shop 1,220,410 0\nkiosk 88,102 0\n\nhourly by source",
            "2026-11-{d:02d}T{h:02d} {s} {c}", d=(1, 10), h=(0, 23), s=["web_shop", "kiosk"], c=(5, 900))))

    s.t("Write up the scope before we touch anything.",
        "The scope note lists stores, date range, event types known so far and the consumers.",
        B("python backfill/scope.py > docs/incident/scope.md && cat docs/incident/scope.md", V(
            "scope: 6 stores on 5.2.0, 2026-10-28 .. open; dead letter 101,884; downstream marts 6; external exports 2\n\nstore first_bad_event last_checked",
            "{st} 2026-{d} 2026-11-11 till={t}", st=STORES, d=["10-28", "10-29", "10-30", "11-02", "11-03"], t=(1, 8))))

    s.second_half()

    s.t("Dry run the backfill into a scratch dataset.",
        "The dry run finished in well under an hour and no corrected event falls outside opening hours apart from a handful of genuine late closings.",
        B("dbt run --select stg_purchases+ --full-refresh --vars '{from: 2026-10-28, target: scratch}'", V(
            "scratch backfill 2026-10-28..2026-11-10: 14 partitions, 6,204,118 rows rewritten, 101,884 added from dead letter, 38 min, 412 slot-hours\n\nmodel  rows  seconds",
            "{m}.fct_{i}  {r}  {s}", m=MARTS, r=(100, 900000), s=(4, 180))),
        B("bq query -f audit/outside_hours.sql --dataset scratch", V(
            "events outside opening hours after fix: 37 (was 148,220); all within 25 min of closing\n\nstore  local_time  amount",
            "{st:<11} 21:{m:02d}  {a:.2f}", st=STORES, m=(1, 24), a=(2.0, 80.0))))

    s.t("Cross-check against something independent. The payment terminals keep their own clocks.",
        "Matching against card settlement times, almost all corrected purchases agree within two minutes. The few misses are cash-and-card split payments.",
        B("bq query -f audit/match_terminals.sql --dataset scratch", V(
            "card purchases matched to terminal records: 4,118,900; within 2 min: 99.94% (before fix: 29.1%); unmatched 2,471, of which split tender 2,402\n\nevent_id  store  fixed_ts  terminal_ts  delta_s",
            "ev_{hex}  {st:<11} 2026-11-{d:02d}T{h:02d}:{m:02d}  2026-11-{d:02d}T{h:02d}:{m:02d}  {s}", st=STORES, d=(1, 10), h=(0, 23), m=(0, 59), s=(0, 90))),
        B("bq query -f audit/dupes.sql --dataset scratch", V(
            "duplicate event_id after merging dead letter: 214, all osaka-05 tills that resent after rejection; dedupe keeps earliest received_at\n\nevent_id  copies  first_received",
            "ev_{hex}  2  2026-11-{d:02d}T{h:02d}:{m:02d}Z", d=(1, 10), h=(0, 23), m=(0, 59))))

    s.t("Add the dedupe and show me how daily totals change.",
        "Totals are unchanged overall except for the recovered Japanese and European sales, but individual days move. Osaka gains the most.",
        B("bq query -f audit/daily_delta.sql", V(
            "change in net sales 2026-10-28..11-10 (store currency)\nosaka-05 +24,880,150 JPY (recovered) | berlin-01 +18,402.10 EUR | oslo-08 +64,930.00 NOK | austin-03 net 0.00, 11 days shifted | toronto-07 net 0.00 | denver-04 net 0.00\n\nstore  day  before  after",
            "{st:<11} 2026-{d}  {a:>10.2f}  {b:>10.2f}", st=STORES, d=["10-28", "10-31", "11-01", "11-04", "11-09"], a=(900.0, 60000.0), b=(900.0, 60000.0))))

    s.t("Finance rule for the tax side: the October filing gets amended only if the month total moves by more than 500 euro for a country. Otherwise they carry it into November.",
        "Noted: an amendment only above 500 EUR per country for the month total, otherwise it is carried into November.",
        B("bq query -f audit/tax_october_delta.sql --dataset scratch", V(
            "October month total delta by country (EUR): DE +1,912.40 | NO +88.15 | US -3,204.77 | CA -141.90 | JP +6,310.02\n\ncountry  day  delta",
            "{c}  2026-10-{d}  {x:+.2f}", c=["DE", "NO", "US", "CA", "JP"], d=(28, 31), x=(-900.0, 900.0))))

    s.t("Pause the downstream jobs and run it for real.",
        "Exports and schedules were paused, then the backfill ran on production partitions. Row counts match the dry run.",
        B("airflow dags pause loyalty_points,daily_sales_export && dbt run --select stg_purchases --full-refresh --vars '{from: 2026-10-28}'", V(
            "production backfill started 2026-11-13T01:10Z finished 01:52Z; partitions 17; rows rewritten 7,011,340; added 101,670 (after dedupe of 214); snapshot events.stg_purchases_pre_fix_20261113 created, expires 2027-02-13\n\npartition  rows",
            "2026{d}  {r}", d=["1028", "1029", "1030", "1031", "1101", "1102", "1103", "1104", "1105", "1106", "1107", "1108", "1109", "1110", "1111", "1112"], r=(380000, 520000))),
        B("dbt test --select stg_purchases+", V(
            "96 tests: 95 passed, 1 warn (promo_effect: 12 rows with promo window mismatch)\n\ntest  status  seconds",
            "{m}_{k}_{i}  PASS  {s:.1f}", m=MARTS, k=["unique", "not_null", "accepted_values", "relationships"], s=(0.4, 40.0))))

    s.t("Rebuild the marts.",
        "All marts are rebuilt. The promo warning is a promotion that ran in local time, which the old data hid.",
        B("dbt run --select stg_purchases+ --exclude stg_purchases", V(
            "6 marts rebuilt in 26m10s: daily_sales 3,120 rows changed, hourly_traffic 41,880, promo_effect 212, staffing_forecast 1,344, loyalty_points 5,006, tax_report 188\n\nmodel  rows  seconds",
            "{m}.fct_{i}  {r}  {s}", m=MARTS, r=(100, 90000), s=(3, 240))),
        B("bq query -f audit/promo_mismatch.sql", V(
            "12 rows: promo 'late-night 20%' defined 21:00-23:00 local in berlin-01, previously compared against UTC\n\nevent_id  local_time  discount",
            "ev_{hex}  2{h}:{m:02d}  0.20", h=(1, 2), m=(0, 59))))

    s.t("Fix the loyalty points. People noticed.",
        "Under-awarded members get the missing points and nobody has points taken away. The adjustment is posted as its own transaction type.",
        B("python ops/loyalty_adjust.py --from 2026-10-28 --no-clawback", V(
            "posted 2,210 adjustments, +498,720 points; over-awarded 1,874 members left as is (86,420 points written off); batch LOY-1113\n\nmember  points",
            "m_{hex}  +{p}", p=(10, 900))),
        R("ops/loyalty_notice.md",
          "Some purchases between 28 October and 10 November were recorded at the wrong time of day, which affected the double-points day on 1 November.\nWe have added any missing points to your account. No points have been removed.\n"))

    s.t("Now stop it happening again, in the pipeline.",
        "Ingest now compares each event's time against its arrival time and flags anything with a whole-hour offset instead of dropping it. An alert watches the rate per store.",
        R("pipelines/ingest/validate_v2.py",
          "def validate(event, received_at):\n    ts = parse_ts(event[\"ts\"])\n    skew = (received_at - ts).total_seconds()\n    hours = round(skew / 3600)\n    if hours != 0 and abs(skew - hours * 3600) < 300:\n        return Flag(\"whole_hour_offset\", hours=hours)      # kept, not dropped\n    if ts > received_at + timedelta(minutes=10):\n        return Flag(\"future_timestamp\")\n    return Accept(event)\n"),
        B("python tests/replay_validate.py --days 2026-10-20..2026-11-10", V(
            "replay: offset flag would have fired 2026-10-28 02:14 local (berlin-01), 13 days before the report; false positives on 5.1.4 stores: 0.02% (offline tills syncing after exactly 1h)\n\nday  store  flagged_pct",
            "2026-{d}  {st:<11} {p:.2f}", d=["10-28", "10-31", "11-04", "11-09"], st=STORES, p=(0.0, 100.0))),
        R("monitoring/pos_time.yaml",
          "alert: PosWholeHourOffset\nexpr: sum by (store) (rate(pos_flag_total{reason='whole_hour_offset'}[30m])) / sum by (store) (rate(pos_events_total[30m])) > 0.05\nfor: 30m\nseverity: page\n"))

    s.t("The till vendor says 5.2.1 fixes it. How do we switch the correction off safely?",
        "The correction keys on the exact bad version, so 5.2.1 events pass through unchanged. I verified on the first upgraded till.",
        B("bq query -f audit/offset_by_store.sql --where \"sw='5.2.1'\"", V(
            "5.2.1 pilot (lisbon-02 till 3 and austin-03 till 1), 24h: median offset 0 min; 1,204 events; flagged 0\n\nevent_id  store  till  offset_s",
            "ev_{hex}  {st}  {t}  {o}", _s=lambda r, i: (lambda s_: {"st": s_[0], "t": s_[1]})(r.choice([("lisbon-02", 3), ("austin-03", 1)])), o=(0, 40))),
        B("python ops/till_rollout.py status --sw 5.2.1", V(
            "5.2.1 rollout: 2 of 41 tills; remaining scheduled 2026-11-17 to 2026-11-19 at 02:00 local\n\nstore  till  scheduled",
            "{st:<11} {t}  2026-11-{d} 02:00", st=["berlin-01", "austin-03", "denver-04", "osaka-05", "toronto-07", "oslo-08"], t=(1, 8), d=[17, 18, 19])))

    s.t("Resume the exports and send finance what they need.",
        "Exports are running again and finance has the per-country October deltas, with the countries above the threshold marked for amendment.",
        B("airflow dags unpause loyalty_points,daily_sales_export && python ops/finance_resend.py --from 2026-10-28", V(
            "resent 14 daily files to the finance system (2026-10-28..11-10), 112 rows corrected; accountant file tax_october_amend.csv generated for DE, US, JP; NO and CA carried forward\n\nfile  rows  status",
            "daily_sales_2026-{d}_{st}.csv  {r}  accepted", d=["10-28", "10-31", "11-01", "11-04", "11-09"], st=STORES, r=(1, 40))),
        B("bq query 'select count(*) from events.stg_purchases where event_date >= \"2026-10-28\"' && python ops/reconcile_pos.py", V(
            "warehouse 7,480,226 purchases vs till Z-reports 7,480,226; amount difference 0.00 across all 8 stores\n\nstore  day  z_count  wh_count",
            "{st:<11} 2026-11-{d:02d}  {c}  {c}", st=STORES, d=(1, 12), c=(900, 6200))))


    s.t("Regenerate the staffing forecast now.",
        "The forecast is retrained on the corrected data and the night staffing is gone. I published the schedule.",
        B("python pipelines/forecast/train.py --week 2026-11-16 && airflow dags unpause staffing_publish", V(
            "retrained on corrected data: night-hour staff recommended: 0 for all stores; MAPE backtest 11.8% (was 19.4%)\n\nstore hour staff",
            "{st} {h:02d}:00 {s}", st=STORES, h=(9, 21), s=(1, 9))),
        B("python ops/schedule_status.py --week 2026-11-16", V(
            "schedules published 2026-11-13T09:30Z for 8 stores; total hours 2,912 (bad version would have been 3,180)\n\nstore shifts hours",
            "{st} {n2} {h}", st=STORES, n2=(20, 80), h=(160, 640))))

    s.t("Do refunds and voids match too?",
        "They do after the same transform, checked against the Z-reports.",
        B("dbt run --select stg_refunds stg_voids stg_clockins --full-refresh --vars '{from: 2026-10-28}'", V(
            "stg_refunds 88,402 rows rewritten; stg_voids 41,118; stg_clockins 12,880; 9m41s\n\npartition rows",
            "2026{d} {r}", d=["1028", "1030", "1101", "1103", "1105", "1107", "1109", "1111"], r=(300, 9000))),
        B("python audit/zreport_compare.py --from 2026-10-28 --types purchase,refund,void", V(
            "store-days compared 128: count mismatches 0, amount mismatches 0\n\nstore day refunds voids",
            "{st:<11} 2026-11-{d:02d} {r} {v}", st=STORES, d=(1, 12), r=(1, 90), v=(0, 40))))

    s.t("Keep an eye on the rest of the 5.2.1 rollout.",
        "All tills are upgraded and no store has raised a whole-hour flag since.",
        B("python ops/till_rollout.py status --sw 5.2.1", V(
            "5.2.1: 41 of 41 tills as of 2026-11-19T02:40Z; 1 till (denver-04 #2) needed a manual reboot\n\nstore till upgraded",
            "{st:<11} {t} 2026-11-{d} 02:{m:02d}", st=["berlin-01", "austin-03", "denver-04", "osaka-05", "toronto-07", "oslo-08"], t=(1, 8), d=[17, 18, 19], m=(0, 59))),
        B("python ops/flag_report.py --since 2026-11-19", V(
            "whole_hour_offset flags since full upgrade: 0.00% of 1,904,220 events; future_timestamp 12 events (one till with dead clock battery, lisbon-02 #5)\n\nstore day events",
            "{st} 2026-11-{d} {e}", st=STORES, d=(19, 23), e=(900, 9000))))

    s.t("Fix the Lisbon till.",
        "The store replaced the clock battery and the till now syncs time on boot. Its few events were corrected from the receipt sequence.",
        B("python ops/till_diag.py --store lisbon-02 --till 5", V(
            "till 5: RTC battery 2.1V (replace below 2.6V); clock drift +41 min; NTP disabled in config\n\nsync log",
            "{t} rtc_offset_s={o} ntp={n}", t=at("2026-11-20", 6, 0, 600000), o=(2300, 2600), n=["off"])),
        B("python ops/till_diag.py --store lisbon-02 --till 5 --after-fix", V(
            "till 5 after replacement: battery 3.0V, NTP on, drift 0s; 12 events re-timed from receipt order\n\nsync log",
            "{t} rtc_offset_s={o} ntp=on", t=at("2026-11-23", 8, 0, 600000), o=(0, 1))))

    s.t("Write down the backfill procedure so the next person doesn't have to reinvent it.",
        "The runbook covers the hold copy, scratch run, terminal cross-check, snapshot and resume steps.",
        R("docs/runbooks/event_backfill.md",
          "1. Copy dead letter to incident-hold (no lifecycle).\n2. Run the transform into scratch; compare with card terminal times (expect >99.9% within 2 min).\n3. Snapshot production tables (keep 90 days).\n4. Pause exports; run; test; resume.\n5. Tell finance which months move by more than the amendment threshold.\n"),
        B("bq ls --format=prettyjson events | python ops/snapshots.py", V(
            "snapshots: stg_purchases_pre_fix_20261113 (71.6 GB, expires 2027-02-13), stg_refunds_pre_fix, stg_voids_pre_fix, stg_clockins_pre_fix\n\ntable gb created",
            "{t}_{i} {g:.1f} 2026-11-{d:02d}", t=["scratch_fct", "stg_tmp", "fct_backup"], g=(0.1, 40.0), d=(12, 20))))


    s.t("Are the external systems showing the corrected numbers now?",
        "Finance and the CRM both match the warehouse for the corrected range.",
        B("python ops/external_check.py --from 2026-10-28", V(
            "finance system: 112/112 store-days match; CRM loyalty balances: 0 mismatches of 4,084 adjusted or checked members\n\nstore day finance warehouse",
            "{st} 2026-11-{d:02d} {a:.2f} {a:.2f}", st=STORES, d=(1, 12), a=(900.0, 60000.0))))

    s.t("Did the accountant file the amendment?",
        "Yes, for the three countries above the threshold, and the others are carried into November.",
        R("finance/october_amendment.md",
          "Filed 2026-11-16 by the accountant: DE, US, JP amended for October.\nNO and CA differences carried into the November return.\nReference AMD-2026-10-03.\n"),
        B("python ops/finance_status.py", V(
            "amendment AMD-2026-10-03 accepted 2026-11-20; November return includes carried NO +88.15 and CA -141.90\n\nledger line",
            "{c} 2026-11-{d:02d} {x:+.2f}", c=["DE", "US", "JP", "NO", "CA"], d=(16, 24), x=(-900.0, 900.0))))

    s.t("Post-incident review: list the follow-ups with owners.",
        "I listed the alert, the validation change, a vendor release check and a clock health check, each with an owning team.",
        B("gh issue list --label incident-pos-time --json number,title,assignees", V(
            "#2201 whole-hour offset alert (data) | #2202 vendor release canary store (retail-it) | #2203 till clock health check (retail-it) | #2204 dead letter retention 180d (data)\n\nrelated",
            "#{n2} {t}", n2=(1500, 2200), t=["dashboard freshness", "slot usage", "dlq size alert", "schema check", "timezone docs"])))


# Sessions were completed and hashed here; the questions were written afterwards.
FROZEN = "c3cd817d711abd4a99cc7e29646c953848ab972da353a444d736fe63a577997b"


def DRAW(n0, n1):
    """A seeded permutation of the tool outputs (flat call index) of each half."""
    r = random.Random("draw-etl")
    return [r.sample(range(n0), n0), r.sample(range(n1), n1)]


# (half, draw position, reason) for drawn outputs passed over.
SKIPPED = []

def questions(q):
    q.detail(0, 0, "Before the fix, how many of the store-days on the upgraded till software had Z-report counts that disagreed with the warehouse, and out of how many?",
        chk("96 store-days on 5.2.0 stores had a count mismatch between Z-reports and the warehouse.", r"(?<![\d.,:])96(?![\d:]|[.,]\d)"),
        chk("There were 112 store-days compared for 5.2.0 stores.", r"(?<![\d.,])112(?!\d|[.,]\d)"))
    q.detail(0, 1, "In the night-staffing figures that showed the forecast was wrong, how many people did the headline say it was recommending for the Austin store and for the Denver store while they're closed?",
        chk("The bad forecast recommended 4 staff in austin-03 at 03:00.", r"austin[^\n\d]{0,10}(03)?[^\n]{0,30}?(?<![\d:.\-])(4|four)(?![\d:\-]|\.\d)", r"(?<![\d:.\-])(4|four)\s+(\w+\s+){0,3}(in\s+)?austin"),
        chk("The bad forecast recommended 3 staff in denver-04 at 04:00.", r"denver[^\n]{0,40}?(?<![\d:.\-])(3|three)(?![\d:\-]|\.\d)", r"(?<![\d:.\-])(3|three)\s+(\w+\s+){0,3}(in\s+)?denver"))
    q.work(0, 2, [(1, 10), (1, 29)], "Write the summary for the loyalty team: members under-awarded and over-awarded, the net points the audit said we owed, the points we actually posted, the points written off, and the adjustment batch id.",
        chk("2,210 loyalty members were under-awarded.", val("2,210")),
        chk("1,874 loyalty members were over-awarded.", val("1,874")),
        chk("The audit found net points owed of 412,300.", val("412,300"), r"(?<![\d.])412(\.3)?\s*k\b"),
        chk("498,720 points were posted as adjustments.", val("498,720"), r"(?<![\d.])499\s*k\b"),
        chk("86,420 points were written off.", val("86,420"), r"(?<![\d.])86(\.4)?\s*k\b"),
        chk("The loyalty adjustment batch id is LOY-1113.", r"LOY-1113"))
    q.detail(1, 0, "After the fix, how many store-days did we compare across purchases, refunds and voids, and did any mismatch?",
        chk("128 store-days were compared with no count or amount mismatches.", r"(?<![\d.,])128(?!\d|[.,]\d)"))
    q.detail(1, 1, "How many loyalty members did the external CRM check cover?",
        chk("The CRM loyalty check covered 4,084 members, with 0 mismatches.", val("4,084")))
    q.work(1, 2, [(1, 6), (1, 7)], "Write the backfill rebuild report: rows changed in daily_sales, hourly_traffic, loyalty_points, staffing_forecast and tax_report, plus the total rows rewritten by the production backfill before that.",
        chk("3,120 rows changed in daily_sales.", val("3,120")),
        chk("41,880 rows changed in hourly_traffic.", val("41,880")),
        chk("5,006 rows changed in loyalty_points.", val("5,006")),
        chk("1,344 rows changed in staffing_forecast.", val("1,344")),
        chk("188 rows changed in tax_report.", r"(?<![\d.,])188(?!\d|[.,]\d)"),
        chk("The production backfill rewrote 7,011,340 rows.", val("7,011,340"), r"(?<![\d.])7\.01?\d*\s*(m\b|million)"))
    q.stated("What did I say about the raw data while fixing this, and why?", [(0, 5)],
        chk("The raw bucket is never overwritten: corrections happen in the layer above so they can be redone if the offset is wrong.", r"raw\b[^.]{0,60}(untouched|not|never|don't|immutable)", r"(not|never|don't)[^.]{0,30}overwrit", r"layer above|staging transform"))
    q.stated("When does the October tax filing need amending?", [(1, 3)],
        chk("The October filing is amended only if a country's month total moves by more than 500 EUR; otherwise it is carried into November.", r"(?<![\d.])500\s*(EUR|euro|\u20ac)?", r"\u20ac\s?500"))
    q.absent("How far off were the inventory stock counts because of the timestamp bug?")


def build():
    return make(globals()).build()
