"""Postgres performance work and an online migration on a large orders table."""
from ._common import (Clock, Scenario, bash, chk, codes, dec, dur, grep, hexid, lit, num,
                      pick, read, rows)

TABLES = ["orders", "order_items", "orders_archive", "order_events", "shipments", "invoices",
          "payments", "customers", "carts", "returns", "audit_log", "sessions"]


def table_stats(header, mid=(), w=1.0):
    def row(rng, i):
        t = "%s%s" % (pick(rng, TABLES[1:]), "" if i < 11 else "_p%d" % i)
        return "%-24s | %10s | %12d | %11d | %9d | 2026-%02d-%02d %02d:%02d" % (
            t, "%d MB" % rng.randrange(20, 9000), rng.randrange(10 ** 4, 9 * 10 ** 7),
            rng.randrange(0, 900000), rng.randrange(0, 90000), 11, rng.randrange(1, 29),
            rng.randrange(24), rng.randrange(60))
    return rows(header + "\nrelname                  | total_size |   n_live_tup | n_dead_tup  |  seq_scan | last_autovacuum",
                row, mid=mid, w=w)


def plan(head, mid=(), w=1.0):
    def row(rng, i):
        part = "%d_%02d" % (2019 + i // 12 % 8, i % 12 + 1)
        t = rng.uniform(0.01, 3.0)
        return ("  ->  Index Scan using order_items_%s_order_id_idx on order_items_%s oi_%d  "
                "(cost=0.43..%.2f rows=%d width=48) (actual time=%.3f..%.3f rows=%d loops=%d)\n"
                "        Index Cond: (order_id = o.id)\n        Buffers: shared hit=%d read=%d" % (
                    part, part, i, rng.uniform(4, 90), rng.randrange(1, 9), t, t + rng.uniform(0.001, 0.2),
                    rng.randrange(0, 6), rng.randrange(1, 60), rng.randrange(1, 900), rng.randrange(0, 40)))
    cut = head.find("\nPlanning Time")
    if cut < 0:
        cut = head.find("\nExecution Time")
    if cut < 0:
        return rows(head, row, mid=mid, w=w)
    return rows(head[:cut], row, tail=head[cut + 1:], mid=mid, w=w)


def slowlog(header, mid=(), w=1.0):
    c = Clock("2026-11-18", 9, 0, 2500)
    q = ["SELECT * FROM shipments WHERE carrier_ref = $1", "UPDATE carts SET updated_at = now() WHERE id = $1",
         "SELECT count(*) FROM returns WHERE order_id = $1", "SELECT * FROM customers WHERE lower(email) = $1",
         "INSERT INTO order_events (order_id, kind, payload) VALUES ($1, $2, $3)",
         "SELECT sum(total_cents) FROM invoices WHERE customer_id = $1"]

    def row(rng, i):
        return "%s LOG:  duration: %.3f ms  execute s_%d: %s" % (
            c.at(rng, i), rng.uniform(100, 900), rng.randrange(400), pick(rng, q))
    return rows(header, row, mid=mid, w=w)


def progress(header, fmt, mid=(), w=1.0, hh=1, mm=0, step=20000, date="2026-11-21"):
    c = Clock(date, hh, mm, step)

    def row(rng, i):
        return c.at(rng, i)[11:19] + " " + fmt(rng, i)
    return rows(header, row, mid=mid, w=w)


def build(seed=47):
    s = Scenario("dbmig", "Orders table performance fix and online backfill", seed)

    s.turn("start", "The customer order history page is timing out for our bigger accounts. It's a Postgres query somewhere. Can you find it?",
           "The slow query log and statement statistics both point at the order history lookup. It is by far the largest consumer of time for that service.",
           bash("psql \"$DB_RO\" -c \"select calls, mean_exec_time, max_exec_time, query from pg_stat_statements order by total_exec_time desc limit 60\"",
                rows(" calls | mean_ms | max_ms | query\n 184213 | 1262.4 | 28114.9 | SELECT o.*, sum(oi.qty) FROM orders o JOIN order_items oi ON oi.order_id = o.id WHERE o.customer_id = $1 AND o.status <> $2 GROUP BY o.id ORDER BY o.created_at DESC LIMIT $3",
                     lambda r, i: " %d | %.1f | %.1f | SELECT %s FROM %s WHERE %s = $1" % (
                         r.randrange(100, 10 ** 6), r.uniform(0.1, 90), r.uniform(90, 900),
                         pick(r, ["*", "id", "count(*)", "id, status"]), pick(r, TABLES),
                         pick(r, ["id", "order_id", "customer_id", "created_at", "sku"])))),
           bash("tail -n 2000 /var/log/postgresql/slow.log | grep -v '^ '", slowlog("slow statements over 100 ms")))

    s.turn("explain", "Run explain analyze for one of the big accounts.",
           "The planner walks the created_at index backwards and discards almost everything, since this customer's orders are sparse in recent data. That is why large accounts suffer most.",
           bash("psql \"$DB_RO\" -c \"explain (analyze, buffers) $(cat q_history.sql)\"", plan(
               "Limit  (actual time=4188.201..4188.214 rows=50 loops=1)\n  ->  GroupAggregate\n  ->  Index Scan Backward using orders_created_at_idx on orders o  (actual time=3.911..4180.660 rows=50 loops=1)\n        Filter: ((status <> 'draft') AND (customer_id = 88213))\n        Rows Removed by Filter: 9412877\n        Buffers: shared hit=611204 read=1180933\nPlanning Time: 2.114 ms\nExecution Time: 4191.532 ms")))

    s.turn("orm", "Which code path issues that query?",
           "It comes from the order history view through the ORM, with a fixed page size. The filter and sort order are the same for every caller.",
           grep("order_by\\(Order\\.created_at|customer_id ==", "app/", rows(
               "app/orders/history.py:27:        .filter(Order.customer_id == customer_id, Order.status != \"draft\")\napp/orders/history.py:29:        .order_by(Order.created_at.desc())",
               lambda r, i: "app/%s/%s_%d.py:%d:        .filter(%s.customer_id == customer_id)" % (
                   pick(r, ["billing", "shipping", "reports"]), pick(r, ["views", "jobs", "export"]), i, r.randrange(5, 300),
                   pick(r, ["Invoice", "Shipment", "Return", "Cart"])), w=0.4)))

    s.turn("sizes", "How big are these tables?",
           "The orders table is very large and carries a lot of dead tuples. Autovacuum is not keeping up with the update rate.",
           bash("psql \"$DB_RO\" -f sql/table_stats.sql", table_stats(
               "orders                   |     214 GB |    486201334 |    61388204 |      1204 | 2026-11-02 03:12")),
           bash("psql \"$DB_RO\" -c \"select name, setting from pg_settings where name ~ 'autovacuum|work_mem|shared_buffers|max_wal'\"",
                "autovacuum_vacuum_scale_factor | 0.2\nautovacuum_vacuum_cost_limit | 200\nautovacuum_max_workers | 3\nwork_mem | 16384\nshared_buffers | 4194304\nmax_wal_size | 8192\n"))

    s.turn("vac_history", "Why is autovacuum so far behind on orders?",
           "With the default scale factor the threshold on a table this size is enormous, so vacuum runs rarely and then takes hours.",
           bash("grep -E 'automatic (vacuum|analyze)' /var/log/postgresql/slow.log", progress(
               "automatic vacuum log, last weeks", lambda r, i: "LOG: automatic vacuum of table \"shop.public.%s\": index scans: %d, tuples removed: %d, elapsed: %.1f s" % (
                   pick(r, TABLES[1:]), r.randrange(0, 3), r.randrange(100, 900000), r.uniform(1, 400)), date="2026-11-15", hh=0, step=90000, w=0.7)))

    s.turn("indexes", "What indexes exist on orders today?",
           "There is no index that leads with the customer, only single-column ones. Some of them have not been used since statistics were last reset.",
           bash("psql \"$DB_RO\" -c '\\d+ orders' -c \"select * from pg_stat_user_indexes where relname='orders'\"",
                rows("Table \"public.orders\": id bigint, customer_id bigint, status text, created_at timestamptz, total_cents bigint, region_code text, updated_at timestamptz\nIndexes:\n  orders_pkey (id) 10 GB idx_scan=88201334\n  orders_created_at_idx (created_at) 11 GB idx_scan=1902114\n  orders_status_idx (status) 9 GB idx_scan=0\n  orders_updated_at_idx (updated_at) 11 GB idx_scan=40118\n\nper-day scan counters",
                     lambda r, i: "2026-11-%02d %s idx_scan=%d" % (1 + i % 18, pick(r, ["orders_pkey", "orders_created_at_idx", "orders_updated_at_idx"]), r.randrange(100, 90000)), w=0.6)))

    s.turn("lock_rule",
           "Before you propose anything: this database takes orders around the clock. No migration may hold an ACCESS EXCLUSIVE lock for more than a couple of seconds, and every DDL needs a lock_timeout.",
           "Understood: concurrent index builds only, a lock_timeout on every DDL statement, and no table rewrites.",
           grep("CREATE INDEX|ALTER TABLE", "migrations/", rows(
               "", lambda r, i: "migrations/%04d_%s.sql:%d:%s" % (
                   100 + i, pick(r, TABLES), r.randrange(1, 30), pick(r, [
                       "CREATE INDEX CONCURRENTLY idx_%d ON shipments (carrier_ref);" % i,
                       "ALTER TABLE carts ADD COLUMN note_%d text;" % i])), w=0.5)))

    s.turn("hypo", "What index would you add? Test it on the replica snapshot rather than guessing.",
           "A composite index on customer and creation time, partial on non-draft rows, lets the query read exactly the rows it returns. On the snapshot the plan changes completely.",
           bash("psql \"$SNAPSHOT\" -c 'CREATE INDEX CONCURRENTLY orders_cust_created_idx ON orders (customer_id, created_at DESC) WHERE status <> $$draft$$' && psql \"$SNAPSHOT\" -c \"explain (analyze, buffers) $(cat q_history.sql)\"",
                plan("CREATE INDEX  (snapshot build time 31m08s, size 14 GB)\nLimit  (actual time=0.412..37.905 rows=50 loops=1)\n  ->  Index Scan using orders_cust_created_idx on orders o  (actual time=0.061..2.204 rows=50 loops=1)\n        Buffers: shared hit=58 read=11\nExecution Time: 38.214 ms")))

    s.turn("other_accounts", "Check a few other accounts, including a small one, so we don't regress anyone.",
           "Every account I sampled improved or stayed flat. Small accounts were already fine and remain so.",
           bash("python tools/bench_query.py --accounts sample.txt --before $DB_RO --after $SNAPSHOT", rows(
               "customer_id  orders  before_ms  after_ms", lambda r, i: "%-12d %6d %10.1f %9.1f" % (
                   r.randrange(1000, 99999), r.randrange(1, 4000), r.uniform(45, 2500), r.uniform(0.3, 29)))))

    s.turn("pagination", "Would keyset pagination help on top of the index?",
           "It would help deep pages, which are rare. The index already fixes the first page, so I would treat keyset as a later improvement.",
           bash("python tools/access_log_pages.py --route history --days 7", rows(
               "page_number,requests,share\n1,812004,0.93", lambda r, i: "%d,%d,%.4f" % (i + 2, r.randrange(1, 4000), r.uniform(0, 0.02)), w=0.5)))

    s.turn("region", "While we're in there: we need a tenant_region column on orders for the data residency work. It has to be filled from the customers table.",
           "I will add the column as nullable without a default, which is a metadata-only change, then backfill in batches. A constraint can be validated afterwards without blocking writes.",
           bash("psql \"$DB_RO\" -c \"select home_region, count(*) from customers group by 1\"",
                " home_region | count\n eu-west | 2104881\n us-east | 3988120\n ap-south | 611042\n (null) | 18223\n"),
           grep("region_code|home_region", "app/", rows(
               "", lambda r, i: "app/%s/%s_%d.py:%d:    region = customer.home_region or order.region_code" % (
                   pick(r, ["orders", "billing", "shipping", "reports"]), pick(r, ["views", "export", "jobs"]), i, r.randrange(5, 400)), w=0.6)))

    s.turn("partition_q", "Should we partition orders by month while we're doing all this?",
           "I looked at how the table is queried. Partition pruning would only help if most queries filtered on creation time.",
           bash("python tools/query_time_ranges.py --days 30", rows(
               "share of orders queries with created_at predicate: 22%\nreporting jobs touching all months: 14 of 19\n\nquery_id,calls,has_created_at,months_touched",
               lambda r, i: "q%d,%d,%s,%d" % (7000 + i, r.randrange(1, 90000), pick(r, ["f", "f", "f", "t"]), r.randrange(1, 60)))))

    s.turn("partition_decide",
           "Let's not partition now. Finance's reporting queries span every month, so pruning buys them nothing and the cutover is too risky this quarter.",
           "Agreed, partitioning is off the table for this round. The index and the backfill solve the problems we actually have.",
           grep("FROM orders", "reports/", rows(
               "", lambda r, i: "reports/%s_%d.sql:%d:FROM orders o  -- full history" % (
                   pick(r, ["revenue", "tax", "cohort", "churn", "gmv"]), i, r.randrange(3, 60)), w=0.4)))

    s.turn("disk", "Do we have disk space for another large index and the backfill churn?",
           "There is comfortable headroom on the primary and both standbys, even allowing for write-ahead log growth during the backfill.",
           bash("opsctl db disk orders-db", rows(
               "node,volume_gb,used_gb,free_pct\nprimary,2048,911,55.5\nreplica-1,2048,902,56.0\nreplica-2,2048,905,55.8\n\nwal_archive_history",
               lambda r, i: "2026-11-%02dT%02d:00 wal_gb_per_hour=%.1f" % (1 + i // 24 % 20, i % 24, r.uniform(1.2, 19)), w=0.6)))

    s.turn("mig_write", "Write the migrations.",
           "I split them into the column addition, the concurrent index and the dead index removal, each with its own timeout settings.",
           read("migrations/0412_orders_region.sql", "SET lock_timeout = '3s';\nSET statement_timeout = '15min';\nALTER TABLE orders ADD COLUMN tenant_region text;\n"),
           read("migrations/0413_orders_cust_idx.sql", "-- no transaction\nSET lock_timeout = '3s';\nSET statement_timeout = 0;\nCREATE INDEX CONCURRENTLY IF NOT EXISTS orders_cust_created_idx\n  ON orders (customer_id, created_at DESC) WHERE status <> 'draft';\n"))

    s.turn("script", "Write the backfill script so it's restartable.",
           "The script walks the primary key in ranges, commits each batch and records the last completed range, so a restart continues where it left off.",
           bash("pytest tools/tests/test_backfill.py -v", rows(
               "", lambda r, i: "tools/tests/test_backfill.py::test_%s[%d] PASSED" % (
                   pick(r, ["resume", "pause_on_lag", "idempotent", "range_edges", "checkpoint"]), i), tail="58 passed in 6.21s", w=0.5)))

    s.turn("batch_test", "How big should the backfill batches be? Try a few sizes against staging with a replica attached.",
           "Larger batches finish sooner but the standby falls behind badly. I have numbers for each size and there is a clear sweet spot.",
           bash("python tools/backfill.py --env staging --trial 1000,5000,20000 --minutes 10", progress(
               "trial results (10 min each)\nbatch  sleep_ms  rows_per_s  max_replica_lag_s  p99_app_write_ms\n 1000       200        4100                1.8                22\n 5000       200       17800                6.3                31\n20000       200       41500               94.0               410\n\ndetail",
               lambda r, i: "batch=%d rows=%d lag_s=%.1f" % (r.choice([1000, 5000, 20000]), r.randrange(900, 20000), r.uniform(0, 5)))))

    s.turn("batch_choose", "Go with the middle one and make it back off automatically if lag climbs.",
           "The script pauses when standby lag passes a threshold and resumes once it recovers. It records its position so it can be restarted safely.",
           read("tools/backfill.yaml", "batch_size: 5000\nsleep_ms: 200\nmax_replica_lag_s: 10\nresume_lag_s: 3\ncheckpoint_table: backfill_progress\nstatement_timeout_ms: 4000\n"),
           bash("python tools/backfill.py --env staging --dry-run", progress(
               "dry run: estimated rows 486201334, estimated batches 97241, estimated duration 7h35m",
               lambda r, i: "plan batch %d id_range=[%d,%d)" % (i, i * 5000 + 1, i * 5000 + 5001), w=0.5)))

    s.side(*codes("app/orders/history.py:order,line", "app/orders/models.py:order,status", "app/db/session.py:session,pool",
                  "tools/bench_query.py:account,timing", "tools/backfill.py:batch,checkpoint", "migrations/0398_shipments.sql:shipment,parcel",
                  "app/billing/invoices.py:invoice,credit", "app/reports/runner.py:report,job", "sql/table_stats.sql:stat,bloat",
                  "app/customers/models.py:customer,region", "app/orders/api.py:request,filter", "deploy/postgres/params.yaml:setting,replica",
                  "tools/query_time_ranges.py:query,window", "app/shipping/events.py:event,carrier", "migrations/0401_returns.sql:refund,parcel",
                  "app/orders/export.py:export,column", "app/db/migrate.py:migration,revision", "docs/database.yaml:policy,owner"))
    s.second_half()

    s.turn("run_column", "Apply the column migration in production.",
           "The column was added almost instantly and no sessions queued behind the lock.",
           bash("make migrate ENV=prod ONLY=0412", "applying 0412_orders_region.sql\nSET\nSET\nALTER TABLE\nTime: 41.882 ms\n"),
           bash("psql \"$DB_RO\" -c \"select pid, wait_event_type, state, left(query,60) from pg_stat_activity where wait_event_type='Lock'\"", "(0 rows)\n"))

    s.turn("long_tx", "Before the concurrent build, are there long transactions that would make it wait forever?",
           "Nothing long-running right now apart from the reporting window later tonight. I will start the build before that begins.",
           bash("psql \"$DB_RO\" -c \"select pid, usename, now()-xact_start as age, state from pg_stat_activity where xact_start is not null order by 3 desc\"", rows(
               "  pid  | usename  | age      | state", lambda r, i: " %d | %s | 00:00:%02d | %s" % (
                   20000 + i * 11, pick(r, ["app", "app", "worker", "readonly"]), r.randrange(0, 9), pick(r, ["active", "idle in transaction"])), w=0.6)))

    s.turn("run_index", "Now the index. Watch it.",
           "The concurrent build finished and the index is valid. It took longer than on the snapshot because of live write traffic.",
           bash("watch -n 20 'psql -c \"select phase, blocks_done, blocks_total from pg_stat_progress_create_index\"'", progress(
               "build started 01:00:00, finished 01:47:12 (elapsed 47m12s); indisvalid=t; size 15 GB",
               lambda r, i: "phase=%s blocks_done=%d/28011204" % (pick(r, ["building index", "scanning table"]), min(28011204, i * 190000)))))

    s.turn("verify_plan", "Verify the query in production.",
           "Production now uses the new index and the big account that used to time out returns quickly. The endpoint latency dropped accordingly.",
           bash("psql \"$DB_RO\" -c \"explain (analyze, buffers) $(cat q_history.sql)\"", plan(
               "Limit  (actual time=0.533..41.720 rows=50 loops=1)\n  ->  Index Scan using orders_cust_created_idx on orders o\nPlanning Time: 1.902 ms\nExecution Time: 42.087 ms")),
           bash("opsctl metrics latency orders-api --route 'GET /customers/{id}/orders' --compare 7d", rows(
               "window        p50_ms  p95_ms  p99_ms\n7d before       640    6120   14800\nsince index      28     112     260\n\nper-minute samples",
               lambda r, i: "02:%02d:%02d rps=%d p50=%d" % (i // 60 % 60, i % 60, r.randrange(20, 90), r.randrange(18, 44)), w=0.6)))

    s.turn("drop_idx", "Drop the useless status index while you're there.",
           "I removed it concurrently after checking that no standby had used it either. That reclaims space and saves some write overhead.",
           bash("psql \"$DB_PRIMARY\" -c 'DROP INDEX CONCURRENTLY orders_status_idx'", "DROP INDEX\nTime: 5210.447 ms\n"),
           bash("for h in replica-1 replica-2; do psql -h $h -c \"select * from pg_stat_user_indexes where relname='orders'\"; done", rows(
               "orders_status_idx idx_scan=0 on all nodes", lambda r, i: "replica-%d %s idx_scan=%d idx_tup_read=%d" % (
                   1 + i % 2, pick(r, ["orders_pkey", "orders_created_at_idx", "orders_cust_created_idx"]), r.randrange(10, 10 ** 6), r.randrange(10, 10 ** 8)), w=0.4)))

    s.turn("guard_test", "Prove the lag guard actually pauses before we trust it overnight.",
           "I induced lag on staging and the script paused, then resumed when the standby caught up.",
           bash("python tools/backfill.py --env staging --inject-lag 30", progress(
               "PAUSE lag_s=30.4\nRESUME lag_s=2.1", lambda r, i: "batch=%d lag_s=%.1f state=%s" % (i, r.uniform(0.2, 9), "running"), date="2026-11-20", w=0.6)))

    s.turn("backfill_start", "Start the backfill tonight.",
           "The backfill is running with the lag guard. Early throughput matches the staging estimate.",
           bash("nohup python tools/backfill.py --env prod & sleep 1800; tail -n 300 backfill.log", progress(
               "backfill prod started 22:00:00", lambda r, i: "batch=%d rows=5000 lag_s=%.1f took_ms=%d" % (i + 1, r.uniform(0.2, 7.5), r.randrange(60, 240)),
               hh=22, step=5000)))

    s.turn("backfill_pause", "It seems to have stalled around 2am. Why?",
           "The guard paused it because the standby fell behind during the nightly reporting job. It resumed on its own once that finished.",
           bash("grep -E 'PAUSE|RESUME|lag' backfill.log | tail -n 300", progress(
               "02:04:11 PAUSE lag_s=38.6 > 10 (cron: revenue_rollup)\n02:31:47 RESUME lag_s=2.4",
               lambda r, i: "batch=%d lag_s=%.1f" % (52000 + i, r.uniform(0.3, 8)), hh=2, mm=32, step=4000)))

    s.turn("morning_check", "Morning check on the application side: any errors from the new column?",
           "No errors mention the column and write traffic looks normal. New orders are already filling it from the application.",
           bash("kubectl logs -l app=orders-api --since=8h | grep -E 'ERROR|tenant'", progress(
               "", lambda r, i: "INFO orders-api order=ord_%s created region=%s ms=%d" % (
                   hexid(r, 8), pick(r, ["eu-west", "us-east", "ap-south"]), r.randrange(12, 90)), date="2026-11-22", hh=6)))

    s.turn("vacuum", "Is the backfill making bloat worse?",
           "Every updated row leaves a dead version behind, so it does. A more aggressive per-table autovacuum setting is keeping it in check.",
           bash("cat migrations/0415_orders_autovacuum.sql && psql \"$DB_RO\" -f sql/table_stats.sql", table_stats(
               "SET lock_timeout = '3s';\nALTER TABLE orders SET (autovacuum_vacuum_scale_factor = 0.02, autovacuum_vacuum_cost_limit = 2000);\n\norders                   |     231 GB |    486530018 |    19822410 |      1204 | 2026-11-23 04:40")))

    s.turn("backfill_done", "Did it finish?",
           "It completed and the progress table agrees with the row counts. A small set of rows belongs to customers without a home region, which needs a decision.",
           bash("tail -n 200 backfill.log && psql \"$DB_RO\" -f sql/region_check.sql", progress(
               "DONE rows_updated=485117902 batches=97310 elapsed=11h18m pauses=6\nremaining NULL tenant_region: 1412116 (customers.home_region IS NULL)",
               lambda r, i: "batch=%d rows=%d lag_s=%.1f" % (97000 + i % 310, r.randrange(3000, 5001), r.uniform(0.2, 6)), hh=9, date="2026-11-23")))

    s.turn("nulls", "For those leftover rows, fall back to the region code on the order. Check that's safe first.",
           "The order region code is populated for all of them and maps cleanly onto the three regions. I backfilled them with that mapping.",
           bash("psql \"$DB_RO\" -c \"select region_code, count(*) from orders where tenant_region is null group by 1 order by 2 desc\"", rows(
               " region_code | count\n DE | 402118\n US | 611930\n IN | 188204", lambda r, i: " %s | %d" % (
                   pick(r, ["FR", "ES", "CA", "SG", "NL", "IE", "BR"]) + str(i), r.randrange(1, 900)), w=0.5)),
           bash("python tools/backfill.py --env prod --fallback region_code", progress(
               "DONE rows_updated=1412116 remaining NULL: 0", lambda r, i: "batch=%d rows=5000 lag_s=%.1f" % (i + 1, r.uniform(0.2, 4)), hh=13)))

    s.turn("constraint", "Now make the column not null without locking everything.",
           "I added a check constraint as not valid, validated it separately and then set not null, which can use the validated constraint. None of the steps blocked writes for long.",
           bash("make migrate ENV=prod ONLY=0416,0417", "0416: ALTER TABLE orders ADD CONSTRAINT orders_region_nn CHECK (tenant_region IS NOT NULL) NOT VALID; Time: 22.104 ms\n0417: ALTER TABLE orders VALIDATE CONSTRAINT orders_region_nn; Time: 1284113.551 ms\n0417: ALTER TABLE orders ALTER COLUMN tenant_region SET NOT NULL; Time: 18.770 ms\n"),
           grep("tenant_region", "app/", rows(
               "app/orders/models.py:41:    tenant_region = Column(Text, nullable=False)",
               lambda r, i: "app/%s/%s_%d.py:%d:        tenant_region=customer.home_region," % (
                   pick(r, ["orders", "billing", "shipping", "reports"]), pick(r, ["create", "import", "jobs"]), i, r.randrange(5, 400)), w=0.4)))

    s.turn("tests", "Run the app test suite against the migrated schema.",
           "Everything passes against a fresh database built from the migrations. One fixture needed a region value added.",
           bash("pytest app -q -rA", rows(
               "", lambda r, i: "PASSED app/%s/tests/test_%s.py::test_%s_%d" % (
                   pick(r, ["orders", "billing", "shipping", "reports", "customers"]), pick(r, ["views", "models", "jobs"]),
                   pick(r, ["create", "list", "update", "export"]), i), tail="2214 passed in 301.55s")))

    s.turn("writes", "Did write latency suffer through any of this?",
           "Write latency rose slightly during the backfill window and returned to normal afterwards. No lock timeouts were hit.",
           bash("opsctl metrics latency orders-api --route 'POST /orders' --from 2026-11-22", rows(
               "window              p95_ms\nbefore backfill       48\nduring backfill       63\nafter                 46\nlock_timeout errors: 0\n\nsamples",
               lambda r, i: "2026-11-22T%02d:%02d p95=%d" % (i // 60 % 24, i % 60, r.randrange(38, 80)))))

    s.turn("summary_stats", "Where did we end up on table health?",
           "After a full autovacuum cycle dead tuples are back to a small fraction. The table is somewhat larger on disk than before, which is expected.",
           bash("psql \"$DB_RO\" -f sql/table_stats.sql", table_stats(
               "orders                   |     229 GB |    486744120 |     3104877 |      1206 | 2026-11-25 02:51")))

    s.turn("changelog", "Record what we did in the database doc.",
           "I added the new index, the column and the vacuum settings to the doc, along with why partitioning was deferred.",
           bash("git diff main -- docs/database.md", rows(
               "diff --git a/docs/database.md b/docs/database.md\n+## orders table changes, November", lambda r, i: "+- note %d: %s %s" % (
                   i, pick(r, ["index", "column", "vacuum", "monitoring"]), pick(r, ["owner recorded", "rollback documented", "dashboard linked"])), w=0.3)))

    s.turn("slow_again", "Anything else now near the top of the slow list?",
           "The history query has dropped far down the ranking. An email lookup on customers is now the most expensive and would benefit from an expression index.",
           bash("psql \"$DB_RO\" -c \"select calls, mean_exec_time, query from pg_stat_statements order by total_exec_time desc limit 60\"", rows(
               " calls | mean_ms | query\n 402118 | 212.6 | SELECT * FROM customers WHERE lower(email) = $1", lambda r, i: " %d | %.1f | SELECT * FROM %s WHERE id = $%d" % (
                   r.randrange(100, 10 ** 6), r.uniform(0.1, 40), pick(r, TABLES), 1 + i % 3))),
           bash("tail -n 1500 /var/log/postgresql/slow.log", slowlog("slow statements over 100 ms (after changes)")))

    s.side(*codes("tools/backfill.py:batch,checkpoint", "migrations/0414_drop_status_idx.sql:order,archive", "app/orders/history.py:order,line",
                  "app/db/session.py:session,pool", "sql/region_check.sql:region,residency", "app/orders/create.py:order,cart",
                  "app/customers/models.py:customer,region", "deploy/postgres/params.yaml:setting,replica", "app/shipping/events.py:event,carrier",
                  "tools/lag_guard.py:lag,standby", "app/reports/revenue.py:report,total", "app/orders/import_csv.py:row,order",
                  "tools/table_health.py:table,vacuum", "docs/runbooks/backfill.yaml:step,check", "app/billing/invoices.py:invoice,credit",
                  "app/customers/search.py:customer,email", "migrations/0418_customers_email.sql:email,contact", "app/orders/api.py:request,filter"))

    s.detail("In the original production explain for the big account, how many rows was the backward index scan throwing away?",
             ["explain"], chk("", "9412877 rows removed", num(9412877), r"9\.4\s*(m\b|million)"))
    s.detail("How far behind did the standby get with the largest batch size in the staging trial?",
             ["batch_test"], chk("", "94 s", r"(?<![\d.])94(\.0)?\s*(s\b|sec|seconds)", dec("94.0")))
    s.detail("How long did the index build take in production, as opposed to on the snapshot?",
             ["run_index"], chk("", "47m12s", *(dur(47, 12) + [r"(?<![\d.:])47\s*(m\b|min)"])))
    s.detail("What was the p95 on the order history endpoint for the week before the index went in?",
             ["verify_plan"], chk("", "6120 ms", num(6120) + r"\s*(ms)?", r"(?<![\d.])6\.12?\s*s"))
    s.work("Write the change summary for the team: history query execution time before and after in production, endpoint p95 before and after, how long the index build took, and the index we removed with its size.",
           ["explain", "indexes", "run_index", "verify_plan", "drop_idx"],
           chk("", "before 4192 ms", r"(?<![\d.])4,?19[12](\.\d+)?\s*ms", r"(?<![\d.])4\.(19|2)\s*s"),
           chk("", "after 42 ms", r"(?<![\d.])42(\.\d+)?\s*ms"),
           chk("", "endpoint p95 before 6120", num(6120), r"(?<![\d.])6\.12?\s*s"),
           chk("", "endpoint p95 after 112", num(112)),
           chk("", "build 47 min", *(dur(47, 12) + [r"(?<![\d.:])47\s*(m\b|min)"])),
           chk("", "status index 9 GB", r"orders_status_idx[^\n]{0,80}(?<![\d.])9\s*GB", r"(?<![\d.])9\s*GB[^\n]{0,80}(orders_)?status"))
    s.work("Write the handover for the backfill: batch size and sleep, the lag level that pauses it, total rows updated in the main run, how long it took, and how many rows needed the fallback.",
           ["batch_choose", "backfill_done", "nulls"],
           chk("", "batch 5000", r"batch[^\n]{0,30}(?<![\d.,])5,?000(?!\d)", r"(?<![\d.,])5,?000(?!\d)[^\n]{0,20}(batch|rows per)"),
           chk("", "sleep 200 ms", r"(?<![\d.,])200[\s-]*(ms|millisec)", r"sleep(_ms)?[^\n\d]{0,20}200(?!\d)"),
           chk("", "pause at 10 s lag", r"lag[^\n]{0,60}(?<![\d.:])10[\s-]*(s\b|sec)", r"max_replica_lag_s\s*[:=]\s*10\b", r"(?<![\d.:])10[\s-]*(s\b|sec\w*)[^\n]{0,30}lag"),
           chk("", "485117902 rows", num(485117902), r"(?<![\d.])485(\.1\d*)?\s*(m\b|million)"),
           chk("", "11h18m", r"(?<![\d.])11\s*(h|hr|hrs|hours?)[\s,]*(and\s*)?18\s*(m|min)", r"(?<![\d:])11:18(?!\d)"),
           chk("", "1412116 fallback rows", num(1412116), r"(?<![\d.])1\.41\d*\s*(m\b|million)"))
    s.stated("What locking constraint did I put on the migrations?", ["lock_rule"],
             chk("", "no ACCESS EXCLUSIVE beyond a couple of seconds; lock_timeout", r"access exclusive", r"lock_timeout", r"(couple|few|two|2)[^.]{0,10}seconds?"))
    s.stated("Why did we decide not to partition the orders table?", ["partition_decide"],
             chk("", "reporting spans all months", r"report\w*[^.]{0,80}(all|every)\b[^.]{0,20}(month|histor)", r"(span|across|scan)\w*[^.]{0,30}(all|every) (the )?months?", r"prun\w*"))
    s.absent("What connection pooler settings did we end up with in PgBouncer?")
    return s.build()
