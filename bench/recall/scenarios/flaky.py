"""Hunting flaky tests in a Go job-scheduling service."""
from ._common import (Scenario, bash, chk, codes, dec, dur, grep, hexid, lit, num, pick,
                      read, rows, go_source)

PKG = ["lease", "retry", "cron", "webhook", "store", "queue", "api", "worker"]
CASES = ["Basic", "Empty", "Expired", "Concurrent", "Cancel", "Restart", "Idempotent", "LargeBatch"]


def gotest(header, pkgs, mid=(), w=1.0):
    def row(rng, i):
        p = pick(rng, pkgs)
        name = "Test%s%s%d" % (p.title(), pick(rng, CASES), i)
        return "=== RUN   %s\n    %s_test.go:%d: tenant=%s job=%s\n--- PASS: %s (%.2fs)" % (
            name, p, rng.randrange(12, 400), pick(rng, ["acme-test", "tenant-b", "t-%d" % rng.randrange(99)]),
            hexid(rng, 10), name, rng.uniform(0, 1.4))
    return rows(header, row, mid=mid, w=w)


def ci_history(header, mid=(), w=1.0, rate=0.15):
    def row(rng, i):
        bad = rng.random() < rate
        return "%-7d %-8s %-7s %-6s %s" % (
            9120 - i, hexid(rng, 7), pick(rng, ["linux", "linux", "linux-race"]),
            "FAIL" if bad else "ok",
            ("failed: %s/Test%s%s" % (pick(rng, PKG), pick(rng, ["Store", "Queue", "API"]),
                                      pick(rng, CASES))) if bad else "")
    return rows(header, row, mid=mid, w=w)


def loop_log(cmd_note, test, mid=(), w=1.0):
    def row(rng, i):
        return "iter %03d seed=%d %s %s (%.2fs) goroutines=%d" % (
            i, rng.randrange(10 ** 9, 2 * 10 ** 9), "ok  ", test, rng.uniform(0.05, 0.9), rng.randrange(8, 60))
    return rows(cmd_note, row, mid=mid, w=w)


def build(seed=31):
    s = Scenario("flaky", "Flaky test hunt in a Go scheduling service", seed)

    s.turn("start", "Main has been red on and off for two weeks and everyone just hits re-run. Can you figure out which tests are actually flaky?",
           "I pulled the main build history first. Failures are frequent and not confined to one package, so I will rank the failing tests before reproducing anything.",
           bash("gh run list --branch main --workflow test.yml --limit 150", ci_history(
               "main builds, last 150: 127 passed, 23 failed (19 of the failures passed on rerun of the same commit)\nRUN     SHA      RUNNER  RESULT DETAIL")))

    s.turn("rank", "Aggregate that by test name.",
           "A handful of tests account for most of the red builds. The rest look like one-off infrastructure noise.",
           bash("python tools/flake_rank.py --builds 150", rows(
               "test                                      package   failures  last_seen\nTestLeaseRenewalUnderContention          lease     9         build 9118\nTestRetryBackoffSchedule                 retry     6         build 9111\nTestCronNextAcrossDST                    cron      4         build 9097\nTestWebhookDeliveryOrdering              webhook   3         build 9105\n(remaining failed builds were infrastructure errors; tests with no failures follow)",
               lambda r, i: "Test%s%s%d %s 0 -" % (pick(r, ["Store", "Queue", "API"]), pick(r, CASES), i,
                                                 pick(r, ["store", "queue", "api"])), w=0.7)))

    s.turn("rule", "One ground rule before you start: no adding t.Skip or retry wrappers to make things green unless there's a ticket with an owner. We've buried real bugs that way.",
           "Agreed, I will not skip or retry anything without a ticket and owner. The aim is to fix root causes.",
           grep("t\\.Skip|flaky\\.Retry", "./", rows(
               "", lambda r, i: "./%s/%s_%d_test.go:%d:\tt.Skip(\"requires docker\")" % (
                   pick(r, PKG), pick(r, CASES).lower(), i, r.randrange(10, 300)), w=0.3)))

    s.turn("runner_split", "Is it worse on particular runners?",
           "The race-enabled runner fails more often than the plain one, which hints at timing and concurrency problems rather than bad environments.",
           bash("python tools/flake_rank.py --builds 150 --by runner", rows(
               "build,runner,cpu_model,load_avg_start,result", lambda r, i: "%d,%s,%s,%.2f,%s" % (
                   9120 - i % 150, pick(r, ["linux", "linux-race"]), pick(r, ["std-4", "std-4", "std-8"]),
                   r.uniform(0.2, 7.5), pick(r, ["ok"] * 8 + ["fail"])), w=0.7)))

    s.turn("lease_loop", "Start with the lease one. Can you reproduce it locally?",
           "It reproduces, though only occasionally, which fits how often CI trips on it. The failures show a lease held by two workers at once.",
           bash("go test ./lease -run TestLeaseRenewalUnderContention -count=200 -v", loop_log(
               "RUN TestLeaseRenewalUnderContention x200", "TestLeaseRenewalUnderContention", mid=[
                   (0.3, "iter --- FAIL: lease_test.go:141: lease job-7 held by 2 owners: w-3, w-9"),
                   (0.999, "RESULT: 186 passed, 14 failed out of 200")])))

    s.turn("lease_race", "Run it under the race detector.",
           "The detector reports an unsynchronized access in the lease manager, between renewal and expiry. That is a real bug in production code, not only in the test.",
           bash("go test ./lease -run TestLeaseRenewalUnderContention -race -count=50", gotest(
               "==================\nWARNING: DATA RACE\nWrite at 0x00c0004a2180 by goroutine 41:\n  example.test/sched/lease.(*Manager).expire()\n      /src/lease/manager.go:188 +0x1a4\nPrevious read at 0x00c0004a2180 by goroutine 38:\n  example.test/sched/lease.(*Manager).Renew()\n      /src/lease/manager.go:142 +0xc8\n==================",
               ["lease"])),
           read("lease/manager.go", go_source(
               "package lease\n\nfunc (m *Manager) Renew(id, owner string) error {\n\tl := m.leases[id]\n\tif l == nil || l.Owner != owner {\n\t\treturn ErrNotHeld\n\t}\n\tl.Expires = m.clock.Now().Add(m.ttl)\n\treturn nil\n}\n\nfunc (m *Manager) expire() {\n\tfor id, l := range m.leases {\n\t\tif l.Expires.Before(m.clock.Now()) {\n\t\t\tdelete(m.leases, id)\n\t\t}\n\t}\n}\n",
               ["lease", "holder"])))

    s.turn("retry_loop", "Now the backoff test.",
           "This one fails because it measures real elapsed time with a narrow tolerance. On a loaded machine the scheduler delay alone exceeds it.",
           bash("go test ./retry -run TestRetryBackoffSchedule -count=200 -v -cpu=2", loop_log(
               "RUN TestRetryBackoffSchedule x200 (-cpu=2)", "TestRetryBackoffSchedule", mid=[
                   (0.4, "iter --- FAIL: backoff_test.go:57: attempt 2 delay = 212.4ms, want 200ms \u00b1 10ms"),
                   (0.999, "RESULT: 191 passed, 9 failed out of 200")])),
           read("retry/backoff_test.go", go_source(
               "package retry\n\nfunc TestRetryBackoffSchedule(t *testing.T) {\n\tstart := time.Now()\n\tfor i, want := range []time.Duration{100, 200, 400} {\n\t\tb.Wait(i)\n\t\tassertWithin(t, time.Since(start), want*time.Millisecond, 10*time.Millisecond)\n\t\tstart = time.Now()\n\t}\n}\n",
               ["backoff", "attempt"])))

    s.turn("tolerance", "Don't just widen the tolerance, inject a fake clock. Last year someone widened a tolerance in this package and it hid a backoff that had silently doubled.",
           "Understood, I will inject a clock so the test asserts exact delays without sleeping.",
           grep("time\\.(Now|Sleep|After|NewTimer)", "retry/", rows(
               "retry/backoff.go:33:\ttime.Sleep(d)\nretry/backoff.go:48:\tdeadline := time.Now().Add(max)",
               lambda r, i: "retry/%s_%d.go:%d:\t<-time.After(%d * time.Millisecond)" % (
                   pick(r, ["policy", "jitter", "budget"]), i, r.randrange(10, 200), r.choice([5, 25, 50, 250])), w=0.4)))

    s.turn("retry_other", "Are other tests in that package timing-sensitive as well?",
           "Two other tests in the package also sleep and compare wall time, with looser bounds. They should move to the same fake clock.",
           grep("assertWithin|time\\.Since", "retry/", rows(
               "retry/backoff_test.go:61:\t\tassertWithin(t, time.Since(start), want*time.Millisecond, 10*time.Millisecond)",
               lambda r, i: "retry/%s_%d_test.go:%d:\tif time.Since(start) > %d*time.Millisecond {" % (
                   pick(r, ["policy", "jitter", "budget"]), i, r.randrange(10, 200), r.choice([250, 500, 900])), w=0.4)))

    s.turn("cron_loop", "The DST one has never failed on my laptop. Why?",
           "It depends on the machine's timezone data and the date the test runs. With a southern hemisphere zone it fails every time, which explains why it only shows up on some runners.",
           bash("for tz in UTC Europe/Berlin America/Santiago Asia/Kolkata; do TZ=$tz go test ./cron -run TestCronNextAcrossDST -count=20; done",
                rows("TZ=UTC               20/20 ok\nTZ=Europe/Berlin     20/20 ok\nTZ=America/Santiago  0/20 ok   cron_test.go:88: Next(\"0 0 * * *\") = 2026-09-06 01:00, want 2026-09-07 00:00\nTZ=Asia/Kolkata      20/20 ok\n\nverbose trace",
                     lambda r, i: "  %s probe %d: from=2026-%02d-%02dT%02d:%02d next=+%dm" % (
                         pick(r, ["UTC", "Europe/Berlin", "Asia/Kolkata"]), i, r.randrange(1, 13), r.randrange(1, 28),
                         r.randrange(24), r.randrange(60), r.randrange(1, 1440)))),
           read("cron/next.go", go_source("package cron\n\nfunc Next(spec Schedule, from time.Time) time.Time {\n\tt := from.In(time.Local).Truncate(time.Minute)\n\tfor !spec.matches(t) {\n\t\tt = t.Add(time.Minute)\n\t}\n\treturn t\n}\n", ["schedule", "field"])))

    s.turn("cron_bug", "Is that a test bug or a product bug?",
           "Both: the scheduler uses the host's local zone instead of the schedule's configured zone. A midnight job can be skipped on a day where local midnight does not exist.",
           grep("time\\.Local|LoadLocation", "./", rows(
               "cron/next.go:4:\tt := from.In(time.Local).Truncate(time.Minute)",
               lambda r, i: "%s/%s_%d.go:%d:\tloc, err := time.LoadLocation(cfg.Zone)" % (
                   pick(r, ["api", "store", "worker"]), pick(r, ["report", "export", "digest"]), i, r.randrange(10, 300)), w=0.4)))

    s.turn("webhook_loop", "What about webhook ordering?",
           "It binds a fixed port, so it collides with another package's test server when packages run in parallel. The ordering assertion then reads the other server's traffic.",
           bash("go test ./... -run 'Webhook|APIServer' -count=40 -p 8", gotest(
               "--- FAIL: TestWebhookDeliveryOrdering (0.31s)\n    delivery_test.go:64: listen tcp 127.0.0.1:48233: bind: address already in use\nsummary: TestWebhookDeliveryOrdering failed 5 of 40",
               ["webhook", "api"])),
           grep("48233", "./", "./webhook/delivery_test.go:29:const testAddr = \"127.0.0.1:48233\"\n./api/server_test.go:18:\tsrv := newTestServer(t, \"127.0.0.1:48233\")\n"))

    s.turn("webhook_why", "Why does it only collide sometimes?",
           "The packages are scheduled in parallel in a varying order, so the two servers only overlap on some runs. On a busy runner the window is wider.",
           bash("go test ./webhook ./api -v -p 2 -json | jq -r '[.Time,.Package,.Action]|@tsv'", rows(
               "", lambda r, i: "2026-12-02T10:%02d:%02d.%03dZ\texample.test/sched/%s\t%s" % (
                   i // 60 % 60, i % 60, r.randrange(1000), pick(r, ["webhook", "api"]), pick(r, ["run", "output", "pass"])))))

    s.turn("timing", "How long does the whole suite take, by the way? CI feels slow.",
           "The suite is slower than it should be, mostly because of real sleeps in tests. Fixing the flaky ones with a fake clock will help here too.",
           bash("go test ./... -json | tparse -slow 60", rows(
               "total wall time 6m41s (GOMAXPROCS=4)\nPACKAGE     ELAPSED\nretry       118.4s\nlease       96.2s\nworker      71.9s\nwebhook     33.0s\n\nslowest tests",
               lambda r, i: "%6.2fs  %s/Test%s%s%d" % (r.uniform(0.5, 22), pick(r, PKG), pick(r, ["Retry", "Worker", "Store"]), pick(r, CASES), i))))

    s.turn("sleeps", "Find the sleeps in tests.",
           "There are many fixed sleeps used to wait for goroutines. Most can become channel waits or fake clock advances.",
           grep("time\\.Sleep", "./**/*_test.go", rows(
               "", lambda r, i: "./%s/%s_%d_test.go:%d:\ttime.Sleep(%d * time.Millisecond)" % (
                   pick(r, PKG), pick(r, CASES).lower(), i, r.randrange(10, 400), r.choice([10, 50, 100, 500, 2000])))))

    s.turn("shuffle", "Are there order dependencies too? Try shuffling.",
           "Shuffling turns up one more problem in the store package, where a test relies on rows left behind by an earlier one. It has not hit CI because order is fixed there.",
           bash("go test ./store -shuffle=on -count=30 -v", gotest(
               "-test.shuffle 1766023411\n--- FAIL: TestStoreListPagination (0.04s)\n    list_test.go:52: got 3 items, want 0 before insert\nseeds failing: 1766023411, 1766023977 (2 of 30)", ["store"])))

    s.turn("leaks", "Check for goroutine leaks while you're in there.",
           "The worker package leaves its ticker goroutine running after tests finish. It is not causing failures yet, but it adds noise to the race output.",
           bash("go test ./worker -run . -count=1 -tags leakcheck -v", gotest(
               "goleak: found unexpected goroutines: example.test/sched/worker.(*Pool).heartbeat [chan receive] x14", ["worker", "queue"])))

    s.turn("vet", "Does vet or staticcheck flag anything related?",
           "There are a few copied-lock and unchecked-error warnings, none of which explain the failures. I will leave them for a separate change.",
           bash("staticcheck ./... && go vet ./...", rows(
               "", lambda r, i: "%s/%s_%d.go:%d:%d: %s" % (
                   pick(r, PKG), pick(r, CASES).lower(), i, r.randrange(5, 400), r.randrange(1, 60),
                   pick(r, ["error return value not checked (SA4006)", "this value of err is never used (SA4006)",
                            "should use strings.Builder (S1039)", "context.TODO passed where ctx is available"])))))

    s.turn("plan", "Good. Write me a plan, smallest-risk first.",
           "Port allocation and test isolation come first, then the fake clock, then the timezone fix, and the lease race last with the most careful review.",
           bash("git log --oneline -n 120 -- lease retry cron webhook", rows(
               "", lambda r, i: "%s %s(%s): %s" % (hexid(r, 7), pick(r, ["fix", "feat", "refactor", "test"]),
                                                  pick(r, ["lease", "retry", "cron", "webhook"]),
                                                  pick(r, ["tighten ttl handling", "add jitter", "rename options", "log attempts", "support seconds field"])), w=0.7)))

    s.side(*codes("lease/manager_test.go:lease,owner", "retry/policy.go:policy,attempt", "cron/parse.go:field,schedule",
                  "webhook/delivery.go:delivery,endpoint", "store/list.go:item,page", "worker/pool.go:worker,task",
                  "queue/queue.go:message,offset", "api/server_test.go:route,handler", "cron/next_test.go:schedule,zone",
                  "lease/options.go:option,lease", "retry/jitter.go:jitter,budget", "webhook/sign.go:signature,secret",
                  "store/store_test.go:item,fixture", "worker/heartbeat.go:beat,worker", "api/handlers.go:job,tenant",
                  ".github/workflows/test.yml:step,matrix", "tools/flake_rank.py:build,failure", "internal/clock/clock.go:timer,ticker",
                  "queue/queue_test.go:message,batch", "store/migrate.go:migration,table"))
    s.second_half()

    s.turn("port_fix", "Go ahead with the port and isolation fixes.",
           "Test servers now bind an ephemeral port and the store test creates its own schema. Both pass repeatedly in parallel.",
           bash("git diff main -- webhook api store", "-const testAddr = \"127.0.0.1:48233\"\n+srv := httptest.NewServer(h)\n+addr := srv.URL\n-\tsrv := newTestServer(t, \"127.0.0.1:48233\")\n+\tsrv := newTestServer(t, \"127.0.0.1:0\")\n+\tdb := testdb.NewSchema(t)\n"),
           bash("go test ./webhook ./api ./store -count=100 -p 8 -shuffle=on -v", gotest(
               "summary: 100 iterations, 0 failures (webhook, api, store)", ["webhook", "api", "store"])))

    s.turn("port_review", "Any other hard-coded ports left?",
           "Only ones in example configs, which tests do not bind. I added a lint rule that rejects literal ports in test files.",
           grep("127\\.0\\.0\\.1:[0-9]+", "./", rows(
               "", lambda r, i: "examples/%s_%d/config.yaml:%d:  listen: 127.0.0.1:%d" % (
                   pick(r, PKG), i, r.randrange(3, 60), r.choice([8080, 8443, 9090, 9100])), w=0.3)))

    s.turn("clock_fix", "Now the fake clock for retry.",
           "The backoff code takes a clock interface and the test advances it by hand. It asserts exact delays and no longer sleeps.",
           bash("git diff main -- retry", "-\ttime.Sleep(d)\n+\tselect {\n+\tcase <-b.clock.After(d):\n+\tcase <-ctx.Done():\n+\t\treturn ctx.Err()\n+\t}\n"),
           bash("go test ./retry -count=500 -v -cpu=2", loop_log(
               "RUN ./retry x500 (-cpu=2)", "TestRetryBackoffSchedule", mid=[(0.999, "RESULT: 500 passed, 0 failed\nok  example.test/sched/retry  11.6s")])))

    s.turn("cron_fix", "Fix the timezone handling.",
           "The schedule now carries its own location and skipped local times roll forward to the next valid minute. I added table cases for both transitions.",
           bash("git diff main -- cron", "-\tt := from.In(time.Local).Truncate(time.Minute)\n+\tt := from.In(spec.Location).Truncate(time.Minute)\n+\t// a skipped local midnight fires at the first valid minute after the gap\n"),
           bash("for tz in UTC America/Santiago Europe/Berlin Pacific/Auckland; do TZ=$tz go test ./cron -count=50 -v; done",
                gotest("all zones: ok (cron package, 4 zones x 50)", ["cron"])))

    s.turn("cron_behavior", "What happens to users who relied on the old local-time behaviour?",
           "Schedules without a zone now default to UTC, which matches what production hosts were doing anyway. I noted it in the changelog.",
           bash("psql \"$SCHED_RO_URL\" -c \"select id, spec, zone from schedules where zone is null or zone <> 'UTC' order by id\"", rows(
               " id | spec | zone\n rows where zone is null: 312; rows with explicit non-UTC zone: 1,906", lambda r, i: " sch_%s | %d %d * * %s | %s" % (
                   hexid(r, 8), r.randrange(60), r.randrange(24), pick(r, ["*", "1-5", "0"]),
                   pick(r, ["Europe/Paris", "America/Lima", "Asia/Tokyo", "Africa/Cairo", ""])))))

    s.turn("lease_review", "Before the lease fix, who else calls Renew and expire? I don't want a deadlock.",
           "Renew is called from the heartbeat and the API handler, and neither holds the manager lock already. The expiry loop is the only caller of expire.",
           grep("\\.Renew\\(|\\.expire\\(", "./", rows(
               "lease/manager.go:205:\t\tm.expire()\nworker/pool.go:91:\t\tif err := p.leases.Renew(job.ID, p.name); err != nil {\napi/handlers.go:144:\terr := s.leases.Renew(req.ID, req.Owner)",
               lambda r, i: "lease/%s_%d_test.go:%d:\trequire.NoError(t, m.Renew(\"job-%d\", \"w-%d\"))" % (
                   pick(r, ["renew", "expiry", "options"]), i, r.randrange(10, 250), r.randrange(40), r.randrange(12)), w=0.5)))

    s.turn("lease_fix", "Now the lease race. Show me the fix before you push it.",
           "Both renewal and expiry now hold the manager mutex, and expiry re-reads the deadline under the lock. The diff is small.",
           bash("git diff main -- lease/manager.go", "@@ -138,8 +138,10 @@ func (m *Manager) Renew(id, owner string) error {\n+\tm.mu.Lock()\n+\tdefer m.mu.Unlock()\n \tl := m.leases[id]\n@@ -183,6 +185,8 @@ func (m *Manager) expire() {\n+\tm.mu.Lock()\n+\tdefer m.mu.Unlock()\n \tfor id, l := range m.leases {\n"),
           bash("go test ./lease -run TestLeaseRenewalUnderContention -count=500 -race -v", loop_log(
               "RUN TestLeaseRenewalUnderContention x500 (-race)", "TestLeaseRenewalUnderContention", mid=[(0.999, "RESULT: 500 passed, 0 failed, 0 race reports")])))

    s.turn("lease_bench", "Does the mutex cost us anything?",
           "Renewal is a little slower under contention but still far below anything that matters at our request rates.",
           bash("benchstat old.txt new.txt", rows(
               "name                  old time/op  new time/op  delta\nRenew-8               41.2ns       58.9ns       +42.96%\nRenewContended-8      187ns        264ns        +41.18%\nAcquire-8             312ns        309ns        ~\n\nraw samples",
               lambda r, i: "Benchmark%s-8 %d %.1f ns/op %d B/op" % (pick(r, ["Acquire", "Release", "List"]), r.randrange(10 ** 6, 10 ** 7), r.uniform(280, 340), r.choice([0, 16, 48])), w=0.6)))

    s.turn("leak_fix", "Fix that heartbeat leak too.",
           "The pool now stops its heartbeat on close and the leak check is clean.",
           bash("go test ./worker -count=20 -tags leakcheck -v", gotest("goleak: no unexpected goroutines", ["worker", "queue"])))

    s.turn("sleep_fix", "Replace the worst of the sleeps.",
           "I converted the longest waits to clock advances and channel signals. There are smaller ones left that are not worth the churn now.",
           bash("git diff main --stat", rows(
               " 31 files changed, 604 insertions(+), 389 deletions(-)", lambda r, i: " %s/%s_%d_test.go | %d %s%s" % (
                   pick(r, PKG), pick(r, CASES).lower(), i, r.randrange(2, 40), "+" * r.randrange(1, 9), "-" * r.randrange(1, 6)), w=0.3)),
           bash("go test ./... -json | tparse -slow 60", rows(
               "total wall time 4m52s (GOMAXPROCS=4)\nPACKAGE     ELAPSED\nworker      69.8s\nlease       41.5s\nwebhook     12.7s\nretry       11.3s\n\nslowest tests",
               lambda r, i: "%6.2fs  %s/Test%s%s%d" % (r.uniform(0.2, 12), pick(r, PKG), pick(r, ["Worker", "Store", "Queue"]), pick(r, CASES), i))))

    s.turn("race_all", "Run the race detector over everything now.",
           "The full race run is clean. The earlier reports were all from the lease manager.",
           bash("go test ./... -race -count=3 -v", gotest("ok: all packages passed with -race, 0 DATA RACE reports", PKG)))

    s.turn("coverage", "Did we lose coverage by removing sleeps and rewriting tests?",
           "Coverage is essentially unchanged, and slightly better in retry because the fake clock makes the cap branch reachable.",
           bash("go test ./... -coverprofile=c.out && go tool cover -func=c.out", rows(
               "total: (statements) 78.3% (was 78.1%)", lambda r, i: "example.test/sched/%s/%s_%d.go:%d:\t%s%d\t%.1f%%" % (
                   pick(r, PKG), pick(r, CASES).lower(), i, r.randrange(10, 300), pick(r, ["Get", "Put", "Ack", "Plan"]), i,
                   r.uniform(30, 100)))))

    s.turn("soak", "Before merging, soak the whole suite.",
           "The soak surfaced one remaining intermittent failure in the queue package that had not appeared before. Everything we targeted stayed green.",
           bash("go test ./... -count=100 -shuffle=on -p 8 -v 2>&1 | tee soak.log | tail -n 400", gotest(
               "soak: 100 iterations; failures: TestQueueRedeliveryVisibility 2/100; all other tests 0/100", PKG)))

    s.turn("queue_ticket", "That queue one can wait, but then it needs a ticket.",
           "I drafted the ticket with the seeds and assigned it to the queue owners. I am only quarantining it now that there is an owner.",
           bash("gh issue create --title 'Flaky: TestQueueRedeliveryVisibility' --body-file ticket.md && gh issue list --label flaky",
                rows("created issue #2741 (assignee: team-queue)\n\nopen issues with label flaky",
                     lambda r, i: "#%d  old flake: %s/%s  closed-stale" % (2600 - i * 7, pick(r, PKG), pick(r, CASES)), w=0.3)),
           read("queue/redelivery_test.go", go_source("package queue\n\nfunc TestQueueRedeliveryVisibility(t *testing.T) {\n\tquarantine(t, \"#2741\")\n", ["delivery", "message"])))

    s.turn("testing_docs", "Write down the testing rules we just learned.",
           "I added a short page covering fake clocks, ephemeral ports, isolated schemas and the quarantine rule.",
           bash("git diff main -- docs/testing.md", rows(
               "diff --git a/docs/testing.md b/docs/testing.md\n+## Writing deterministic tests",
               lambda r, i: "+- %s: %s (example in %s/%s_test.go)" % (
                   pick(r, ["ports", "clocks", "schemas", "goroutines", "ordering"]),
                   pick(r, ["use the helper", "never rely on defaults", "clean up in t.Cleanup", "wait on a channel"]),
                   pick(r, PKG), pick(r, CASES).lower()), w=0.3)))

    s.turn("ci_guard", "Add something to CI so new flakes show up early.",
           "There is now a nightly job that shuffles and repeats the suite under the race detector and files a report. PR builds are unchanged.",
           read(".github/workflows/nightly-flake.yml", "name: nightly-flake\non:\n  schedule: [{cron: \"17 2 * * *\"}]\njobs:\n  soak:\n    runs-on: ubuntu-latest\n    timeout-minutes: 90\n    steps:\n      - uses: actions/checkout@v4\n      - run: go test ./... -race -shuffle=on -count=25 -json > soak.json\n      - run: python tools/flake_rank.py --from soak.json --open-issues\n"),
           bash("gh workflow run nightly-flake.yml && gh run watch", gotest("nightly-flake run 9204: completed, 0 new flakes", PKG)))

    s.turn("after_merge", "Merged yesterday. How's main looking?",
           "Main has been far quieter since the merge, with only one failure that was a runner network problem.",
           bash("gh run list --branch main --workflow test.yml --limit 60", ci_history(
               "main builds since merge of flake fixes: 60 builds, 59 passed, 1 failed (module proxy timeout)\nRUN     SHA      RUNNER  RESULT DETAIL", rate=0.0)))

    s.turn("ci_minutes", "Did the faster suite show up in CI time too?",
           "The test job is noticeably shorter on the runners, in line with the local improvement.",
           bash("gh run list --workflow test.yml --limit 60 --json databaseId,durationMs", rows(
               "databaseId  durationMs  runner", lambda r, i: "%d  %d  %s" % (
                   9250 - i, r.randrange(330000, 420000), pick(r, ["linux", "linux-race"])), w=0.6)))

    s.turn("changelog", "Draft the changelog line for the scheduler behaviour change.",
           "I added an entry under behaviour changes explaining the timezone default and what to set for local scheduling.",
           read("CHANGELOG.md", rows(
               "# Changelog\n## Unreleased\n### Behaviour changes\n- Schedules without an explicit zone are now evaluated in UTC.\n",
               lambda r, i: "## 1.%d.%d\n- %s %s %s" % (30 - i % 30, r.randrange(9), pick(r, ["Fix", "Add", "Speed up", "Document"]),
                                                        pick(r, ["lease", "retry", "webhook", "queue"]), pick(r, ["metrics", "options", "errors", "logging"])), w=0.6)))

    s.side(*codes("webhook/delivery_test.go:delivery,server", "internal/testdb/testdb.go:schema,fixture", "retry/backoff.go:backoff,attempt",
                  "internal/clock/fake.go:timer,waiter", "cron/next_test.go:schedule,zone", "cron/location.go:zone,offset",
                  "store/schedules.go:schedule,tenant", "lease/manager.go:lease,owner", "lease/bench_test.go:lease,holder",
                  "worker/pool.go:worker,task", "worker/pool_test.go:worker,slot", "queue/queue.go:message,offset",
                  "queue/visibility.go:message,receipt", "tools/flake_rank.py:build,failure", "Makefile.yaml:target,step",
                  "api/handlers.go:job,tenant", "docs/testing.yaml:guideline,example", "store/list.go:item,page",
                  "lease/metrics.go:counter,gauge", "webhook/retry.go:endpoint,attempt"))

    s.detail("Before any fixes, how often did the lease contention test fail in our 200-iteration local loop?",
             ["lease_loop"], chk("", "14 of 200", r"(?<![\d.])14\s*(/|of|out of|times|fail)", r"\b14 (failures|failed)", r"(?<![\d.])7(\.0)?\s*%", r"failed[^.\n\d]{0,15}(?<![\d.])14(?![\d.])"))
    s.detail("Which file and line did the race detector point at for the write side of the lease race?",
             ["lease_race"], chk("", "manager.go:188", r"manager\.go[:\s,]*(line\s*)?188", r"line 188[^.]{0,30}manager\.go"))
    s.detail("Under which timezone did the DST test fail when we tried several?",
             ["cron_loop"], chk("", "America/Santiago", r"Santiago"))
    s.detail("What was the full-suite wall time before we touched any tests?",
             ["timing"], chk("", "6m41s", *dur(6, 41)))
    s.work("Write the PR description covering the lease and suite-speed work: how often the lease test failed before and after, under how many iterations, the renewal benchmark timings under contention before and after, and total suite time before and after.",
           ["lease_loop", "lease_fix", "lease_bench", "timing", "sleep_fix"],
           chk("", "before 14/200", r"(?<![\d.])14\s*(/|of|out of)\s*200", r"(?<![\d.])14 (failures|failed|fails)\b[^.\n]{0,25}200", r"(?<![\d.])7(\.0)?\s*%"),
           chk("", "after 0/500", r"(?<![\d.])0\s*(/|of|out of|failures (in|over|across)( all)?)\s*500", r"(?<![\d.])500\s*(/\s*500|passed|passes|iterations|runs)", r"(zero|no) failures[^.\n]{0,25}500"),
           chk("", "187ns before", num(187) + r"\s*ns"),
           chk("", "264ns after", num(264) + r"\s*ns"),
           chk("", "6m41s before", *dur(6, 41)),
           chk("", "4m52s after", *dur(4, 52)))
    s.work("Write a handover note for whoever picks up the remaining flakiness: the queue test's name and how often it failed in the soak, the ticket number, and the original main-branch numbers we started from (builds failed out of how many).",
           ["start", "soak", "queue_ticket"],
           chk("", "queue test name", lit("TestQueueRedeliveryVisibility")),
           chk("", "2/100 in soak", r"(?<![\d.])(2|two)\s*(/|of|out of|in)\s*(the\s*)?100(?!\d)", r"(?<![\d.])2\s*%"),
           chk("", "issue 2741", r"(#|issue\s*|ticket\s*)2741(?!\d)", num(2741)),
           chk("", "23 failed", r"(?<![\d.])23(?!\d)\s*(of|/|out of|failed|fail|failures|red|builds)", r"failed[^.\n\d]{0,20}(?<![\d.])23(?!\d)"),
           chk("", "of 150 builds", num(150) + r"(?!\s*ns)"))
    s.stated("What did I say about skipping or retrying failing tests?", ["rule"],
             chk("", "only with a ticket and an owner", r"ticket", r"owner"))
    s.stated("Why did we go with a fake clock for the backoff test instead of loosening the tolerance?", ["tolerance"],
             chk("", "widening hid a doubled backoff before", r"(doubl|hid|mask)\w*"))
    s.absent("How did the Windows runner do in the soak run?")
    return s.build()
