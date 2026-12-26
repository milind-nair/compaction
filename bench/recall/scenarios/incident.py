"""Production incident: checkout errors caused by a slow third party inside a transaction."""
from ._common import (Clock, Scenario, bash, chk, codes, dec, grep, hexid, jsonl_array,
                      lit, num, pick, read, rows)

DAY = "2026-10-14"
SVC = ["checkout-api", "payments-worker", "payments-api", "ledger-api", "cart-api", "fraud-gateway"]
ROUTES = ["POST /v1/checkout", "POST /v1/checkout/confirm", "GET /v1/cart", "POST /v1/payments/intent",
          "GET /v1/orders/{id}", "POST /v1/refunds", "GET /healthz"]


def app_log(service, hh, mm, msgs, mid=(), step=700):
    c = Clock(DAY, hh, mm, step)

    def row(rng, i):
        level, msg = msgs[rng.randrange(len(msgs))]
        msg = msg.replace("{id}", hexid(rng, 10)).replace("{ms}", str(rng.randrange(8, 900))).replace(
            "{route}", pick(rng, ROUTES))
        return "%s %-5s %s pod=%s-%s trace=%s %s" % (
            c.at(rng, i), level, service, service, hexid(rng, 5), hexid(rng, 16), msg)
    return rows("# %s logs, %s" % (service, DAY), row, mid=mid)


def series(title, cols, hh, mm, fns, mid=(), step=10000):
    c = Clock(DAY, hh, mm, step)

    def row(rng, i):
        return c.at(rng, i)[11:19] + "  " + "  ".join(f(rng, i) for f in fns)
    return rows("%s\ntime      %s" % (title, "  ".join(cols)), row, mid=mid, w=0.6)


def ri(lo, hi):
    return lambda r, i: "%9d" % r.randrange(lo, hi)


GOOD = [("INFO", "{route} 200 {ms}ms"), ("INFO", "{route} 201 {ms}ms"), ("INFO", "order {id} persisted"),
        ("DEBUG", "cache hit cart:{id}"), ("INFO", "intent {id} confirmed in {ms}ms")]
BAD = GOOD + [("ERROR", "{route} 503 upstream timeout after {ms}ms"),
              ("ERROR", "sqlalchemy.exc.TimeoutError: QueuePool limit of size 20 overflow 10 reached, connection timed out, timeout 30"),
              ("WARN", "retrying charge intent {id} attempt=2"), ("WARN", "slow request {route} {ms}ms")]


def build(seed=23):
    s = Scenario("incident", "Checkout outage investigation and follow-up", seed)

    s.turn("page", "We just got paged: checkout is throwing errors. Help me figure out what's going on. Start with the alert and the error rate.",
           "The alert is real and the error rate climbed sharply after a quiet morning. It is concentrated on checkout confirm, with cart reads mostly unaffected.",
           bash("opsctl alerts show CHK-5XX --since 4h",
                "alert: checkout-api 5xx ratio > 2% for 5m\nstate: FIRING  severity: SEV1\nfirst_fired: 2026-10-14T14:07:12Z\nnotified: payments-oncall, sre-oncall\nrelated: checkout-api p95 latency > 2s (firing), payments-worker queue depth > 5000 (firing)\n"),
           bash("opsctl metrics query 'error_ratio{service=\"checkout-api\"}' --from 13:30 --to 14:35 --step 10s",
                series("checkout-api error ratio and traffic (peak error_ratio in window: 18.7% at 14:23:40)",
                       ["    rps", "  5xx/10s"], 13, 30, [ri(180, 340), ri(0, 420)])))

    s.turn("latency", "What about latency? Is it slow or just failing?",
           "Both. Latency degraded a few minutes before errors appeared, which suggests requests were queueing on something before they started timing out.",
           bash("opsctl metrics latency checkout-api --route 'POST /v1/checkout/confirm'", series(
               "baseline (13:00-13:50) p50=140ms p95=420ms p99=910ms | degraded (14:05-14:35) p50=2.9s p95=8.4s p99=30.1s",
               ["p50_ms(10s)", "max_ms(10s)"], 13, 52, [ri(100, 3200), ri(400, 31000)])))

    s.turn("logs", "Pull the checkout-api logs around the start.",
           "The service is exhausting its database connection pool; most 503s are requests waiting for a connection. That is a symptom, so I want to see who holds the connections on the database side.",
           bash("kubectl logs -l app=checkout-api --since-time=2026-10-14T14:04:00Z --tail=2000",
                app_log("checkout-api", 14, 4, BAD)))

    s.turn("pg", "Check the database. Are we out of connections there too?",
           "The database is near its connection limit and a large block of sessions is sitting idle in an open transaction. They come from the worker, not from checkout.",
           bash("psql \"$PAYMENTS_RO_URL\" -f ops/sql/activity_snapshot.sql", rows(
               "snapshot 14:19:05Z  max_connections=200  total=188\nby state: active=41  idle=90  idle in transaction=57 (all application_name=payments-worker; oldest xact_age=412s)\n\n  pid  | application_name | state               | xact_age_s | wait_event   | query",
               lambda r, i: "%6d | %-16s | %-19s | %10d | %-12s | %s" % (
                   30000 + i * 7, pick(r, ["payments-worker", "checkout-api", "ledger-api", "payments-api"]),
                   pick(r, ["active", "idle", "idle", "idle in transaction"]), r.randrange(0, 380),
                   pick(r, ["ClientRead", "transactionid", "tuple", "DataFileRead"]),
                   pick(r, ["UPDATE payment_intents SET status=$1 WHERE id=$2", "SELECT * FROM orders WHERE id=$1 FOR UPDATE",
                            "INSERT INTO ledger_entries (...)", "COMMIT", "SELECT balance FROM accounts WHERE id=$1"])))),
           read("ops/sql/activity_snapshot.sql", "SELECT pid, application_name, state, extract(epoch from now()-xact_start)::int, wait_event, left(query,80)\nFROM pg_stat_activity\nWHERE datname = current_database()\nORDER BY xact_start NULLS LAST;\n"))

    s.turn("deploys", "Did anything ship today?",
           "Two releases went out today. The worker release is the closer one in time to the onset, so I will look at its diff first.",
           bash("opsctl deploys list --since 24h", rows(
               "time(UTC)  service          version   sha      by\n11:20      checkout-api     v5.8.2    d03aa91  pipeline\n13:52      payments-worker  v2.31.0   7be1d0c  pipeline",
               lambda r, i: "yest %02d:%02d %-16s v%d.%d.%d   %s  pipeline" % (
                   15 + (i % 8), r.randrange(60), pick(r, ["search-api", "notifier", "catalog-api", "admin-web"]) + "-%d" % i,
                   r.randrange(1, 6), r.randrange(30), r.randrange(9), hexid(r, 7)), w=0.3)))

    s.turn("diff", "Show me what changed in the worker release.",
           "The release added a fraud scoring call and it runs while the intent row is locked inside the transaction. If the provider is slow, every worker thread pins a connection.",
           bash("git diff v2.30.4..v2.31.0 -- services/payments-worker",
                "diff --git a/services/payments-worker/worker/settle.py b/services/payments-worker/worker/settle.py\n@@ -41,9 +41,16 @@ def settle(intent_id):\n     with db.transaction() as tx:\n         intent = tx.intents.lock(intent_id)\n+        score = fraud.score(intent)          # new in FR-482\n+        if score.decision == \"review\":\n+            tx.intents.hold(intent_id, score.reason)\n+            return\n         charge = psp.charge(intent, idempotency_key=f\"{intent_id}:{attempt()}\")\n         tx.ledger.record(charge)\n"),
           bash("git log v2.30.4..v2.31.0 --stat --oneline", rows(
               "7be1d0c Add synchronous fraud scoring to settlement (FR-482)",
               lambda r, i: " services/payments-worker/worker/%s_%d.py | %d +%s" % (
                   pick(r, ["metrics", "config", "types", "handlers"]), i, r.randrange(1, 30), "-" * r.randrange(0, 4)), w=0.2)))

    s.turn("fraud", "Is the fraud provider actually slow today?",
           "Yes, the provider degraded shortly after the worker rollout. Our client has no explicit timeout, so calls hang for as long as the provider does.",
           bash("opsctl metrics latency fraud-gateway --upstream scorer", series(
               "upstream scorer latency: before 14:01 p99=310ms; 14:01 onward p99 climbed, worst window p99=29.6s (14:17); errors mostly none, calls just slow",
               ["p50_ms(10s)", "inflight"], 13, 55, [ri(90, 14000), ri(2, 260)])),
           grep("timeout|requests\\.|httpx", "services/payments-worker/worker/fraud.py",
                "7:import httpx\n22:client = httpx.Client(base_url=settings.FRAUD_URL, timeout=None)\n31:    resp = client.post(\"/score\", json=payload)\n"))

    s.turn("worker_logs", "Look at the worker logs. I want to be sure the worker is what's blocking checkout and not the other way round.",
           "The worker shows fraud calls taking tens of seconds with transactions held open, followed by lock waits from checkout on the same intent rows. Causality runs from the worker to checkout.",
           bash("kubectl logs -l app=payments-worker --since-time=2026-10-14T14:00:00Z --tail=2000", app_log(
               "payments-worker", 14, 0, [("INFO", "settle intent {id} ok {ms}ms"), ("WARN", "fraud.score slow intent={id}"),
                                          ("INFO", "dequeued intent {id}"), ("WARN", "redelivery of job {id}, visibility timeout exceeded"),
                                          ("ERROR", "lock wait timeout on payment_intents id={id}")])))

    s.turn("status_page", "Support is asking what to put on the status page. Give me the facts so far.",
           "Checkout is partially failing and we have a likely cause under investigation. I would avoid naming the third party until we have confirmed it with them.",
           bash("opsctl support tickets --tag checkout --since 2h", rows(
               "ticket  opened  channel  subject", lambda r, i: "T-%d 14:%02d %-5s %s" % (
                   55100 + i, r.randrange(8, 40), pick(r, ["chat", "email", "phone"]),
                   pick(r, ["payment page spins", "charged but no confirmation", "error when paying",
                            "cannot complete order", "card declined unexpectedly", "stuck on confirm"])))))

    s.turn("queue", "How backed up is the worker queue?",
           "The settlement queue has been growing since the slowdown began, and redeliveries are a large part of the traffic now. That adds load on top of the original problem.",
           bash("opsctl queues stats settlement --from 13:30", series(
               "settlement queue (normal depth < 200)", ["    depth", "redeliver"], 13, 30, [ri(50, 24000), ri(0, 900)])))

    s.turn("flags", "Is there a feature flag that would turn the new scoring off without a deploy?",
           "No flag guards the call, so disabling it needs a release either way.",
           bash("opsctl flags list --service payments-worker", rows(
               "flag  state  updated", lambda r, i: "payments.%s_%d %s 2026-%02d-%02d" % (
                   pick(r, ["retry", "ledger", "psp", "currency", "hold", "export"]), i, pick(r, ["on", "off"]),
                   r.randrange(3, 10), r.randrange(1, 28)), w=0.4)),
           grep("flags\\.|is_enabled", "services/payments-worker/", rows(
               "", lambda r, i: "services/payments-worker/worker/%s.py:%d:    if flags.is_enabled(\"payments.%s\"):" % (
                   pick(r, ["settle", "refund", "export", "hold"]), r.randrange(5, 300), pick(r, ["retry", "ledger", "psp"])), w=0.4)))

    s.turn("decision",
           "We're rolling back the worker, not hotfixing forward. The fix would touch the ledger write path and that needs a second reviewer we don't have right now.",
           "Agreed, I will roll the worker back to the previous tag and watch the pool and error rate. The proper fix can follow with review.",
           bash("opsctl deploy rollback payments-worker --to v2.30.4 --dry-run",
                "plan: payments-worker v2.31.0 -> v2.30.4\nreplicas: 6 (maxSurge 2, maxUnavailable 0)\nmigrations between versions: none\nfeature flags touched: none\n"))

    s.turn("rollback", "Do it.",
           "The rollback is complete and the old pods are draining their stuck transactions. I am watching the error rate now.",
           bash("opsctl deploy rollback payments-worker --to v2.30.4",
                rows("14:41:03Z rollback started\n14:43:30Z 6/6 replicas on v2.30.4",
                     lambda r, i: "14:%02d:%02dZ pod payments-worker-%s %s" % (
                         41 + i // 60 % 3, i % 60, hexid(r, 5), pick(r, ["Running", "Ready", "Terminating", "drained"])), w=0.3)),
           bash("opsctl metrics query 'error_ratio{service=\"checkout-api\"}' --from 14:40 --to 15:05", series(
               "checkout-api error ratio returned below 0.1% at 14:49:20 and stayed there",
               ["    rps", "  5xx/10s"], 14, 40, [ri(180, 340), ri(0, 40)])))

    s.turn("drain", "Is the queue draining now?",
           "It is draining steadily and redeliveries have dropped off. I expect it to be back to normal well within the hour.",
           bash("opsctl queues stats settlement --from 14:40", series(
               "settlement queue after rollback", ["    depth", "redeliver"], 14, 40, [ri(100, 15000), ri(0, 60)])))

    s.turn("stuck", "Are there still sessions stuck on the database?",
           "No sessions are idle in transaction for more than a few seconds now, and the connection count is back to its usual level.",
           bash("psql \"$PAYMENTS_RO_URL\" -f ops/sql/activity_snapshot.sql", rows(
               "snapshot 14:55:10Z  total=96\n  pid  | application_name | state   | xact_age_s | query",
               lambda r, i: "%6d | %-16s | %-7s | %d | %s" % (
                   41000 + i * 3, pick(r, ["payments-worker", "checkout-api", "ledger-api"]), pick(r, ["active", "idle"]),
                   r.randrange(0, 3), pick(r, ["COMMIT", "SELECT 1", "SELECT * FROM orders WHERE id=$1"])))))

    s.turn("impact", "Now impact. How many orders failed, and did anyone get charged twice?",
           "I counted failed confirmations across the window and cross-checked the processor export. There are duplicate charges, so refunds need to be queued.",
           bash("psql \"$PAYMENTS_RO_URL\" -f ops/sql/incident_impact.sql -v from=14:05 -v to=14:49", rows(
               "failed_orders=1284   orders_retried_successfully=377   duplicate_charges=17   duplicate_amount_eur=48213.60\n\nsample of failed orders\norder_id     | created_at | amount_eur | last_error",
               lambda r, i: "ord_%s | 14:%02d:%02d   | %10.2f | %s" % (
                   hexid(r, 8), r.randrange(5, 49), r.randrange(60), r.uniform(4, 640),
                   pick(r, ["pool_timeout", "upstream_timeout", "lock_wait", "client_abort"])))),
           bash("python ops/psp_reconcile.py --date 2026-10-14 --window 14:00-15:00", rows(
               "processor export vs ledger", lambda r, i: "ch_%s  intent=pi_%s  captured=%.2f  ledger=%s" % (
                   hexid(r, 12), hexid(r, 8), r.uniform(4, 640), pick(r, ["matched"] * 9 + ["pending"])))))

    s.turn("dupkey", "Why did duplicates happen at all? We have idempotency keys.",
           "The key includes the attempt number, so a redelivered job produces a new key and the processor treats it as a new charge. That needs fixing independently of the timeout.",
           grep("idempotency_key", "services/", rows(
               "services/payments-worker/worker/settle.py:47:        charge = psp.charge(intent, idempotency_key=f\"{intent_id}:{attempt()}\")",
               lambda r, i: "services/%s/%s_%d.py:%d:    idempotency_key = request.headers.get(\"Idempotency-Key\")" % (
                   pick(r, SVC), pick(r, ["views", "api", "handlers"]), i, r.randrange(8, 300)), w=0.4)))

    s.turn("refund_rule",
           "Refunds: don't write to the production database, ever, even to mark them. Everything goes through the refunds tool so finance gets an audit trail.",
           "Understood. I will only generate the input file for the refunds tool and leave the database untouched.",
           bash("python ops/refunds.py --help", "usage: refunds.py {plan,submit,status} [--file CSV] [--reason TEXT]\n\nplan    validate a CSV of charge ids and print the total\nsubmit  send to processor; requires a second approver\n"),
           bash("python ops/refunds.py plan --file /tmp/dupes.csv", "validated 17 charges, total EUR 48213.60, 0 already refunded\n"))

    s.turn("contact_vendor", "Gather what the scoring provider will need when we raise it with them.",
           "I put together request ids and timings from our side for the slow window. They should be able to correlate these with their own traces.",
           bash("kubectl logs -l app=fraud-gateway --since-time=2026-10-14T14:00:00Z | grep upstream", app_log(
               "fraud-gateway", 14, 0, [("WARN", "upstream scorer slow request_id={id} elapsed>{ms}00ms"),
                                        ("INFO", "upstream scorer ok request_id={id}"), ("INFO", "proxy /score 200 request_id={id}")])))

    s.side(*codes("services/payments-worker/worker/settle.py:intent,charge",
                  "services/checkout-api/app/confirm.py:order,checkout",
                  "services/checkout-api/app/db.py:session,pool",
                  "services/payments-worker/worker/fraud.py:score,signal",
                  "services/payments-worker/worker/queue.py:job,delivery",
                  "services/ledger-api/app/entries.py:entry,account",
                  "deploy/payments-worker/values.yaml:consumer,probe",
                  "ops/sql/incident_impact.sql:order,refund",
                  "services/payments-api/app/intents.py:intent,method",
                  "services/fraud-gateway/app/proxy.py:upstream,score",
                  "services/checkout-api/app/retry.py:attempt,request",
                  "ops/psp_reconcile.py:charge,export",
                  "services/cart-api/app/cart.py:cart,item",
                  "deploy/checkout-api/values.yaml:route,probe",
                  "services/payments-worker/worker/config.py:setting,flag",
                  "docs/runbooks/checkout.yaml:step,contact",
                  "services/checkout-api/app/errors.py:error,response",
                  "ops/refunds.py:refund,approval"))
    s.second_half()

    s.turn("next_day", "Morning. Let's start on the follow-ups. First, fix the worker so the fraud call isn't inside the transaction.",
           "I moved scoring ahead of the transaction and re-check the intent status after locking it. The charge and ledger write remain together.",
           bash("git diff main -- services/payments-worker/worker/settle.py",
                "@@ -41,12 +41,14 @@ def settle(intent_id):\n+    snapshot = db.intents.get(intent_id)\n+    score = fraud.score(snapshot)\n     with db.transaction() as tx:\n         intent = tx.intents.lock(intent_id)\n-        score = fraud.score(intent)\n+        if intent.status != \"pending\":\n+            return\n"))

    s.turn("idem", "And the idempotency key.",
           "The key is now derived from the intent id and amount only, so redeliveries are recognized by the processor. I added a test that redelivers the same job.",
           bash("git diff main -- services/payments-worker/worker/settle.py services/payments-worker/tests",
                "-        charge = psp.charge(intent, idempotency_key=f\"{intent_id}:{attempt()}\")\n+        charge = psp.charge(intent, idempotency_key=f\"settle:{intent_id}:{intent.amount_minor}\")\n+def test_redelivery_charges_once(psp_fake, queue):\n+    queue.deliver(\"pi_1\"); queue.deliver(\"pi_1\")\n+    assert len(psp_fake.charges) == 1\n"),
           bash("pytest services/payments-worker -q", rows(
               "", lambda r, i: "tests/test_%s.py::test_%s_%d PASSED" % (
                   pick(r, ["settle", "queue", "ledger", "fraud"]), pick(r, ["ok", "retry", "hold", "lock"]), i),
               tail="214 passed in 38.91s", w=0.6)))

    s.turn("breaker", "Add a timeout and a circuit breaker on the fraud client.",
           "I set an explicit client timeout and a breaker that falls back to asynchronous review when open. The settings are in the worker config so they can be tuned.",
           read("services/payments-worker/config/fraud.yaml",
                "fraud_client:\n  connect_timeout_s: 0.5\n  read_timeout_s: 2.5\n  max_retries: 0\ncircuit_breaker:\n  failure_threshold: 12\n  rolling_window_s: 30\n  open_duration_s: 45\n  half_open_probes: 3\n  on_open: enqueue_manual_review\n"),
           bash("pytest services/payments-worker/tests/test_breaker.py -v", rows(
               "", lambda r, i: "tests/test_breaker.py::test_case[%d-%s] PASSED" % (i, pick(r, ["timeout", "http500", "reset", "ok"])),
               tail="41 passed in 12.07s", w=0.4)))

    s.turn("loadsetup", "Before we change pool sizes, reproduce the failure in staging so we know we're testing the right thing.",
           "With the old worker code and an artificially slow scorer, staging shows the same pool timeouts. That gives us a usable baseline.",
           bash("k6 run load/checkout.js -e SCENARIO=slow-scorer -e BUILD=v2.31.0", rows(
               "run A: build v2.31.0, pool_size=20, scorer delay 8s, 250 rps, 10m\n  checks: 71.2% passed   http_req_failed: 28.8%\n  http_req_duration (confirm): med=2.41s p90=6.9s p95=9.12s max=30.0s",
               lambda r, i: "  t=%4ds vus=%d iter=%d pool_wait_ms=%d status=%s" % (
                   i, r.randrange(40, 400), i * 251, r.randrange(0, 30000), pick(r, ["200", "200", "503", "504"])))))

    s.turn("load_pool_before", "Now with the fixed worker, pool size unchanged.",
           "The failures are gone, but checkout latency under this load is still higher than our normal baseline. The pool is still a bit tight at peak.",
           bash("k6 run load/checkout.js -e SCENARIO=slow-scorer -e BUILD=fix-fr482 -e POOL=20", rows(
               "run B: build fix-fr482, pool_size=20 overflow=10, scorer delay 8s, 600 rps, 10m\n  checks: 99.4% passed   http_req_failed: 0.6%\n  http_req_duration (confirm): med=710ms p90=2.6s p95=3.87s max=11.2s",
               lambda r, i: "  t=%4ds vus=%d iter=%d pool_wait_ms=%d status=%s" % (
                   i, r.randrange(100, 700), i * 599, r.randrange(0, 2900), pick(r, ["200"] * 30 + ["503"])))))

    s.turn("load_pool_after", "Try raising the pool and rerun the same load.",
           "Doubling the pool cut the tail roughly in half. Database connections stay within budget at current replica counts.",
           bash("k6 run load/checkout.js -e SCENARIO=slow-scorer -e BUILD=fix-fr482 -e POOL=40", rows(
               "run C: build fix-fr482, pool_size=40 overflow=10, scorer delay 8s, 600 rps, 10m\n  checks: 99.9% passed   http_req_failed: 0.1%\n  http_req_duration (confirm): med=340ms p90=1.21s p95=1.94s max=8.3s",
               lambda r, i: "  t=%4ds vus=%d iter=%d pool_wait_ms=%d status=200" % (
                   i, r.randrange(100, 700), i * 601, r.randrange(0, 700)))))

    s.turn("load_breaker", "And with the breaker on, same conditions.",
           "With the breaker opening quickly, confirm latency is close to normal even while the scorer is slow. Intents that skip scoring land in the review queue.",
           bash("k6 run load/checkout.js -e SCENARIO=slow-scorer -e BUILD=fix-fr482-cb -e POOL=40", rows(
               "run D: build fix-fr482-cb, pool_size=40, breaker on, scorer delay 8s, 600 rps, 10m\n  checks: 100% passed   http_req_failed: 0.02%\n  http_req_duration (confirm): med=152ms p90=390ms p95=610ms max=3.4s\n  review_queue_enqueued=8412",
               lambda r, i: "  t=%4ds vus=%d breaker=%s pool_wait_ms=%d status=200" % (
                   i, r.randrange(60, 300), pick(r, ["open"] * 8 + ["half_open"]), r.randrange(0, 40)))))

    s.turn("dbtimeout", "Should the database also protect itself from idle transactions?",
           "Yes, a server-side limit on the worker role would have released those sessions automatically. I wrote it as a migration for review rather than applying it.",
           bash("cat migrations/0231_worker_timeouts.sql",
                "-- applied by pipeline only\nALTER ROLE payments_worker SET idle_in_transaction_session_timeout = '15s';\nALTER ROLE payments_worker SET statement_timeout = '20s';\nALTER ROLE payments_worker SET lock_timeout = '4s';\n"),
           bash("psql \"$STAGING_URL\" -c '\\drds'", rows(
               "  role  | database | settings", lambda r, i: " %s_%d | payments | application_name=%s, work_mem=%dMB" % (
                   pick(r, ["report", "etl", "readonly"]), i, pick(r, SVC), r.randrange(4, 64)), w=0.3)))

    s.turn("alerts", "We should have caught this earlier. What alerting would have?",
           "An alert on transaction age and one on pool saturation would both have fired before the error ratio did. I drafted both rules.",
           read("monitoring/rules/payments.yaml", rows(
               "groups:\n- name: payments-new\n  rules:\n  - alert: DbIdleInTransaction\n    expr: max(pg_xact_age_seconds{state=\"idle in transaction\"}) > 60\n    for: 2m\n  - alert: PoolSaturation\n    expr: db_pool_checked_out / db_pool_size > 0.85\n    for: 3m\n- name: existing\n  rules:",
               lambda r, i: "  - alert: %s%d\n    expr: rate(%s_errors_total[5m]) > %.2f\n    for: %dm" % (
                   pick(r, ["QueueDepth", "ErrorBurst", "Saturation"]), i, pick(r, ["cart", "catalog", "search", "mail"]),
                   r.uniform(0.01, 3), r.randrange(1, 15)))))

    s.turn("replay", "Would those new rules have fired on yesterday's data?",
           "Both would have fired well ahead of the page, the transaction age rule first. That buys several minutes of warning.",
           bash("python ops/rule_replay.py --rules monitoring/rules/payments.yaml --date 2026-10-14", rows(
               "DbIdleInTransaction would fire 14:04:00Z\nPoolSaturation       would fire 14:05:30Z\nactual page          14:07:12Z\n\nevaluation trace",
               lambda r, i: "13:%02d:%02d rule=%s value=%.3f pending=%s" % (
                   i // 60 % 60, i % 60, pick(r, ["DbIdleInTransaction", "PoolSaturation"]), r.uniform(0, 0.8), "false"))))

    s.turn("review_queue", "The breaker sends things to manual review. Can the review team absorb that?",
           "At the volume seen in the load test a long provider outage would swamp them. I noted a cap with automatic approval for low-value intents as a product decision.",
           bash("python ops/review_stats.py --days 30", rows(
               "date,reviews,median_minutes,backlog_eod", lambda r, i: "2026-%02d-%02d,%d,%d,%d" % (
                   9, 1 + i % 30, r.randrange(80, 460), r.randrange(3, 40), r.randrange(0, 60)), w=0.5)))

    s.turn("pool_budget", "Check the connection budget with the bigger pool at max replicas. I don't want to trade one outage for another.",
           "Even at the autoscaler ceiling the services stay under the database limit, though the margin is not huge. I noted that next to the setting.",
           bash("python ops/conn_budget.py --pool 40 --overflow 10", rows(
               "service replicas(max) conns(max)\ncheckout-api 3 150\ntotal across services: 186 of max_connections 200\n\nhistory of replica counts",
               lambda r, i: "2026-10-%02d %02d:00 %s replicas=%d" % (
                   1 + i // 72, i % 24, pick(r, ["checkout-api", "payments-api", "ledger-api"]), r.randrange(2, 4)), w=0.6)))

    s.turn("runbook", "Update the checkout runbook so the next on-call knows where to look.",
           "I added the database session check as the second step, right after confirming the alert, and linked the rollback command.",
           bash("git diff main -- docs/runbooks/checkout.md", rows(
               "diff --git a/docs/runbooks/checkout.md b/docs/runbooks/checkout.md\n+## Pool exhaustion\n+1. Confirm the alert\n+2. Run ops/sql/activity_snapshot.sql and group by application_name",
               lambda r, i: "+   - check %s %s dashboard panel %d" % (pick(r, SVC), pick(r, ["latency", "errors", "saturation"]), i), w=0.4)))

    s.turn("refund_status", "Did the refunds go through?",
           "All of them were accepted by the processor. A few are still settling on the customer side, which is normal for card refunds.",
           bash("python ops/refunds.py status --reason INC-1014", rows(
               "submitted=17 accepted=17 failed=0 settled=12 (approved by second reviewer 2026-10-15T09:12Z)",
               lambda r, i: "re_%s ch_%s %s" % (hexid(r, 10), hexid(r, 10), pick(r, ["settled", "pending"])), w=0.3)))

    s.turn("canary", "Ship the fixed worker behind a canary.",
           "The canary ran at a small share with no lock waits or duplicate charges, and I promoted it to the whole fleet.",
           bash("opsctl deploy payments-worker v2.31.1 --canary 10% --watch 30m", rows(
               "canary payments-worker v2.31.1 (sha 4ac9e02)", lambda r, i: "%02d:%02d canary_err=%.3f%% baseline_err=%.3f%% lock_waits=0" % (
                   10 + i // 60, i % 60, r.uniform(0, 0.05), r.uniform(0, 0.05)))),
           bash("opsctl deploys list --since 2h", "10:02 payments-worker v2.31.1 4ac9e02 canary 10%\n10:36 payments-worker v2.31.1 4ac9e02 promoted 100%\n"))

    s.turn("others", "Do any other services make network calls inside a transaction?",
           "I found a couple of similar patterns in lower-traffic paths. They are not urgent, but they should go on the backlog.",
           grep("transaction\\(\\)", "services/", rows(
               "", lambda r, i: "services/%s/app/%s_%d.py:%d:    with db.transaction() as tx:" % (
                   pick(r, SVC), pick(r, ["jobs", "views", "sync", "handlers"]), i, r.randrange(10, 400)))))

    s.turn("test_guard", "Can we stop this pattern from coming back? A lint or a test.",
           "I added a test helper that fails if any outbound HTTP request happens while a database transaction is open. It caught the old code immediately.",
           bash("pytest services/payments-worker -q -k no_network_in_tx", rows(
               "", lambda r, i: "tests/test_tx_guard.py::test_no_network_in_tx[%s-%d] PASSED" % (
                   pick(r, ["settle", "refund", "hold", "capture"]), i), tail="36 passed in 9.44s", w=0.4)),
           bash("git diff main -- services/payments-worker/tests/conftest.py",
                "@@ -1,4 +1,12 @@\n+@pytest.fixture(autouse=True)\n+def forbid_network_in_tx(monkeypatch, db):\n+    real = httpx.Client.send\n+    def guarded(self, *a, **k):\n+        assert not db.in_transaction(), \"network call inside transaction\"\n+        return real(self, *a, **k)\n+    monkeypatch.setattr(httpx.Client, \"send\", guarded)\n"))

    s.turn("verify", "Check production for the last day.",
           "Production has been clean since the promotion, with latency back at its baseline and no stuck sessions.",
           bash("opsctl metrics daily checkout-api --days 7", rows(
               "hour,requests,error_ratio_pct", lambda r, i: "2026-10-%02dT%02d,%d,%.3f" % (
                   15 + i // 24 % 6, i % 24, r.randrange(20000, 900000), r.uniform(0, 0.09)))))

    s.side(*codes("services/payments-worker/worker/settle.py:intent,charge",
                  "services/payments-worker/worker/breaker.py:breaker,probe",
                  "services/payments-worker/tests/test_queue.py:job,delivery",
                  "load/checkout.js.yaml:stage,threshold",
                  "services/checkout-api/app/db.py:session,pool",
                  "monitoring/rules/checkout.yaml:rule,panel",
                  "ops/rule_replay.py:rule,sample",
                  "migrations/0229_review_queue.sql:review,hold",
                  "services/fraud-gateway/app/proxy.py:upstream,score",
                  "services/payments-api/app/intents.py:intent,method",
                  "deploy/payments-worker/canary.yaml:step,gate",
                  "ops/review_stats.py:review,backlog",
                  "services/ledger-api/app/entries.py:entry,account",
                  "services/notifier/app/email.py:message,template",
                  "services/checkout-api/app/confirm.py:order,checkout",
                  "services/payments-worker/worker/psp.py:charge,refund",
                  "services/cart-api/app/cart.py:cart,item",
                  "docs/runbooks/payments.yaml:step,contact",
                  "services/payments-worker/worker/metrics.py:counter,histogram",
                  "services/checkout-api/app/retry.py:attempt,request"))

    s.detail("How many database sessions were sitting idle in transaction when we took the snapshot mid-incident?",
             ["pg"], chk("", "57 sessions", num(57)))
    s.detail("How bad did the fraud scorer's p99 get at its worst?",
             ["fraud"], chk("", "29.6 s", dec("29.6") + r"\s*s", num(29600) + r"\s*ms"))
    s.detail("In staging, what was p95 on confirm with the fixed worker before we raised the pool size?",
             ["load_pool_before"], chk("", "3.87 s", dec("3.87"), num(3870) + r"\s*ms"))
    s.detail("Which commit did the bad worker release come from?",
             ["deploys"], chk("", "7be1d0c", lit("7be1d0c")))
    s.work("Draft the postmortem summary and timeline: when the bad release went out, when we were first paged, the peak error rate, when the rollback started, when errors were back to normal, and how many orders failed.",
           ["deploys", "page", "rollback", "impact"],
           chk("", "release 13:52", r"\b13:52"),
           chk("", "paged 14:07", r"\b14:07"),
           chk("", "peak 18.7%", dec("18.7") + r"\s*%"),
           chk("", "rollback 14:41", r"\b14:41"),
           chk("", "recovered 14:49", r"\b14:49"),
           chk("", "1284 failed orders", num(1284)))
    s.work("Write up the hardening changes for the team: the fraud client read timeout, the breaker's failure threshold and how long it stays open, the new idle-transaction limit on the worker role, and confirm p95 in the final load test.",
           ["breaker", "dbtimeout", "load_breaker"],
           chk("", "read timeout 2.5 s", r"timeout(_s)?[^\n\d]{0,40}(?<![\d.])2\.5(?!\d)", r"(?<![\d.])2\.5[\s-]*(s\b|sec\w*)[^\n]{0,30}timeout"),
           chk("", "failure threshold 12", r"threshold[^\n]{0,30}(?<![\d.])12(?![\d.%])", r"(?<![\d.:])12\s+(consecutive\s+)?failures"),
           chk("", "open 45 s", r"(?<![\d.:])45[\s-]*(s\b|sec)", r"open\w*[^\n\d]{0,30}(?<![\d.])45(?!\d)"),
           chk("", "idle in transaction 15 s", r"(idle[ _-]*(in[ _-]*)?trans\w*)[^\n]{0,60}(?<![\d.:])15\s*(s\b|sec)", r"(?<![\d.:])15[\s-]*(s\b|sec\w*)[^\n]{0,40}idle"),
           chk("", "p95 610 ms", num(610) + r"\s*ms", r"(?<![\d.])0\.61\s*s"))
    s.stated("Why did we roll the worker back instead of fixing forward during the incident?", ["decision"],
             chk("", "ledger write path needed a second reviewer", r"ledger", r"second review"))
    s.stated("What's the rule about handling the refunds?", ["refund_rule"],
             chk("", "never write to prod DB; use refunds tool", r"refunds? tool", r"(not|never|no)\b[^.]{0,40}(writ|touch)\w*[^.]{0,40}(database|DB)\b"))
    s.absent("What was replication lag on the read replica during the incident?")
    return s.build()
