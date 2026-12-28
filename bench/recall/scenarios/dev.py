"""Tuning scenario: cutting CI pipeline time in a monorepo."""
from ._common import (Clock, Scenario, bash, chk, dec, dur, grep, hexid, jsonl_array,
                      lit, num, pick, py_source, read, rows, ts_source)

PKGS = ["api", "web", "worker", "billing", "notifier", "search", "admin", "gateway"]
JOBS = ["lint", "typecheck", "unit-api", "unit-worker", "unit-web", "image-api",
        "image-worker", "build-web", "e2e"]
AUTHORS = ["dev-a", "dev-b", "dev-c", "dev-d", "release-bot", "deps-bot"]


def run_table(start, date, note, lo, hi, mid=()):
    def row(rng, i):
        secs = rng.randrange(lo, hi)
        return "%-6d %-10s %-34s %-12s %3dm%02ds  %s" % (
            start - i, pick(rng, ["success"] * 8 + ["failure", "cancelled"]),
            "%s/%s-%s" % (pick(rng, ["feat", "fix", "chore"]), pick(rng, PKGS),
                          pick(rng, ["pagination", "retry", "schema", "headers", "locale",
                                     "timeouts", "cleanup", "webhooks"])),
            pick(rng, AUTHORS), secs // 60, secs % 60, "%s %02d:%02d" % (
                date, rng.randrange(7, 20), rng.randrange(60)))
    return rows(note + "\nRUN    CONCLUSION BRANCH                             ACTOR        DURATION  STARTED",
                row, mid=mid)


def docker_log(service, mid=()):
    pk = ["fastapi", "pydantic", "sqlalchemy", "alembic", "redis", "httpx", "uvicorn",
          "celery", "boto3", "orjson", "tenacity", "structlog", "jinja2", "pyjwt",
          "psycopg", "arrow", "click", "rich", "anyio", "certifi", "idna", "urllib3"]

    def row(rng, i):
        kind = rng.randrange(4)
        name = pick(rng, pk)
        ver = "%d.%d.%d" % (rng.randrange(0, 5), rng.randrange(0, 30), rng.randrange(0, 12))
        t = 12 + i * 0.31
        if kind == 0:
            return "#9 %.3f Collecting %s==%s (from -r requirements/%s.txt (line %d))" % (
                t, name, ver, service, rng.randrange(2, 90))
        if kind == 1:
            return "#9 %.3f   Downloading %s-%s-py3-none-any.whl (%d kB)" % (
                t, name, ver, rng.randrange(12, 4200))
        if kind == 2:
            return "#9 %.3f   Building wheel for %s-ext-%d: finished with status 'done'" % (
                t, name, rng.randrange(40))
        return "#9 %.3f Requirement already satisfied: %s>=%s in /usr/local/lib/python3.11" % (
            t, name, ver)
    return rows("#1 [internal] load build definition from Dockerfile (%s)\n#1 DONE 0.0s\n"
                "#5 [2/7] WORKDIR /srv\n#5 CACHED" % service, row, mid=mid)


def push_log(header, mid=()):
    def row(rng, i):
        return "#11 %.1f pushing layer sha256:%s %d.%dMB / %d.%dMB" % (
            3 + i * 0.05, hexid(rng, 12), rng.randrange(1, 40), rng.randrange(10),
            rng.randrange(40, 80), rng.randrange(10))
    return rows(header, row, mid=mid, w=0.8)


def pytest_log(area, names, lo, hi, mid=()):
    def row(rng, i):
        return "%-9s %7.2fs call     tests/%s/test_%s.py::test_%s_%s_%d" % (
            "", rng.uniform(lo, hi), area, pick(rng, names), pick(rng, names),
            pick(rng, ["roundtrip", "rejects_bad_input", "pagination", "retries",
                       "permissions", "empty", "timezone"]), i)
    return rows("============================= slowest durations =============================",
                row, mid=mid)


def vitest_log(suites, mid=()):
    def row(rng, i):
        return " \u2713 src/%s/%s%s.test.tsx (%d tests) %dms" % (
            pick(rng, suites), pick(rng, ["Table", "Form", "Modal", "Panel", "Badge", "List"]),
            i, rng.randrange(2, 31), rng.randrange(40, 2400))
    return rows(" RUN  v1.6.0 apps/web", row, mid=mid)


def build(seed=11):
    s = Scenario("dev", "Cutting CI pipeline time in a monorepo", seed)

    s.turn("start",
           "Our PR pipeline has crept past half an hour and people are complaining. Can you work out where the time goes? Start with recent history.",
           "I pulled the recent run history and the summary for the last two weeks. The pipeline is consistently slow rather than spiky, so the next step is a per-job breakdown.",
           bash("gh run list --workflow ci.yml --limit 120",
                run_table(4817, "2026-11-30", "ci.yml summary (last 14 days, successful PR runs): median 38m12s, p90 46m51s, n=212",
                          1900, 2900)),
           bash("gh run view 4817 --json jobs,createdAt,headSha",
                jsonl_array({"run": 4817, "headSha": "9c1f4e2", "wall_clock": "39m04s"}, "steps",
                            lambda r, i: {"job": JOBS[i % len(JOBS)], "step": pick(r, [
                                "checkout", "setup-runtime", "restore cache", "install",
                                "run", "upload artifacts", "post cache"]) + " #%d" % i,
                                "seconds": r.randrange(1, 95), "conclusion": "success"},
                            {"job_totals": {"lint": "3m12s", "typecheck": "4m40s", "unit-api": "11m27s",
                                            "unit-web": "8m02s", "image-api": "14m06s",
                                            "image-worker": "9m48s", "build-web": "6m33s",
                                            "e2e (shard 1/2)": "17m40s", "e2e (shard 2/2)": "7m05s"}})))

    s.turn("workflow", "Show me how the workflow is wired. I want to know what blocks what.",
           "The workflow runs most jobs in sequence behind the image builds, and e2e waits for both images and the web build. That chain is the critical path.",
           read(".github/workflows/ci.yml", rows(
               "name: ci\non:\n  pull_request:\n  push:\n    branches: [main]\njobs:",
               lambda r, i: ("  %s-%s:\n    runs-on: ubuntu-4vcpu\n    timeout-minutes: %d\n"
                             "    needs: [%s]\n    steps:\n      - uses: actions/checkout@v4\n"
                             "      - uses: ./.github/actions/setup\n        with: { package: %s }\n"
                             "      - run: make %s PKG=%s") % (
                   pick(r, ["contract", "schema", "smoke", "licence", "docs", "migrations"]),
                   PKGS[i % len(PKGS)] + str(i), r.choice([10, 15, 20, 30]),
                   pick(r, ["lint", "typecheck", "image-api"]), PKGS[i % len(PKGS)],
                   pick(r, ["check", "verify", "test-contract"]), PKGS[i % len(PKGS)]),
               mid=[(0.5, "  e2e:\n    runs-on: ubuntu-4vcpu\n    needs: [image-api, image-worker, build-web]\n"
                          "    strategy:\n      matrix:\n        shard: [1, 2]\n    steps:\n"
                          "      - run: npx playwright test --shard=${{ matrix.shard }}/2 --workers=2")])))

    s.turn("image_log", "The api image job looks absurd at that length. What is it actually doing?",
           "The build log shows the dependency install reruns from scratch on this commit even though requirements did not change. I will check the Dockerfile for the ordering.",
           bash("gh run view 4817 --log --job image-api | grep '^#'",
                docker_log("api", mid=[
                    (0.3, "#8 [4/7] COPY . /srv\n#8 DONE 6.4s"),
                    (0.97, "#9 [5/7] RUN pip install -r requirements/api.txt\n#9 DONE 412.6s\n"
                           "#10 [6/7] RUN python -m compileall -q /srv\n#10 DONE 58.9s\n"
                           "#11 exporting to image\n#11 pushing layers 121.7s done\n#12 exporting cache to gha\n#12 DONE 143.2s")])))

    s.turn("dockerfile", "Yeah, let's look at the Dockerfile.",
           "The source tree is copied before the install step, so any code change invalidates the dependency layer. The worker image has the same pattern.",
           read("services/api/Dockerfile",
                "FROM python:3.11-slim AS base\nENV PIP_NO_CACHE_DIR=1\nWORKDIR /srv\nRUN apt-get update && apt-get install -y build-essential libpq-dev\n"
                "COPY . /srv\nRUN pip install -r requirements/api.txt\nRUN python -m compileall -q /srv\nCMD [\"uvicorn\", \"app.main:app\", \"--host\", \"0.0.0.0\"]\n"),
           read("services/api/requirements/api.txt", rows(
               "# pinned by pip-compile",
               lambda r, i: "%s-%s==%d.%d.%d    # via %s" % (
                   pick(r, ["opentelemetry", "types", "sqlalchemy", "django", "google", "azure", "pytest"]),
                   pick(r, ["core", "utils", "sdk", "proto", "ext", "common", "auth"]) + str(i),
                   r.randrange(1, 6), r.randrange(30), r.randrange(10), pick(r, PKGS))), w=0.4))

    s.turn("cache", "Are we getting any value from the Actions cache at all? It's been 'on' forever.",
           "The cache is doing much less than expected. Keys include the commit SHA in several places, which makes them effectively single use.",
           bash("python tools/ci/cache_report.py --days 14", rows(
               "cache report, 14 days\nrestores=1864  overall_hit_rate=31.4%  evictions=402  repo_cache_used=9.8GiB of 10GiB\n\nkey                                              restores  size_mb  last_used",
               lambda r, i: "%-48s %8d %8d  2026-11-%02d" % (
                   "%s-%s-%s" % (pick(r, ["pip", "npm", "buildx", "playwright", "tsc"]),
                                 pick(r, PKGS), hexid(r, 10)), r.randrange(0, 4),
                   r.randrange(20, 900), r.randrange(17, 31)))),
           grep("key:", ".github/actions/setup/action.yml",
                "14:        key: pip-${{ inputs.package }}-${{ github.sha }}\n22:        key: npm-${{ github.sha }}\n31:        key: tsc-${{ runner.os }}-${{ github.sha }}\n"))

    s.turn("api_tests", "What about the api unit tests, is it a few slow ones or death by a thousand cuts?",
           "A handful of export and migration tests dominate, with a long tail behind them. The suite also runs on a single process.",
           bash("pytest tests/api --durations=150 -q", pytest_log(
               "api", ["invoices", "accounts", "exports", "auth", "plans", "usage", "tax"], 0.4, 21.0,
               mid=[(0.0, "           94.20s call     tests/api/test_exports.py::test_invoice_export_large_account\n"
                          "           61.75s call     tests/api/test_migrations.py::test_upgrade_downgrade_all\n"
                          "           38.10s call     tests/api/test_exports.py::test_invoice_export_medium_account"),
                    (1.0, "1487 passed, 9 skipped in 648.31s (0:10:48)")])),
           read("tests/api/test_exports.py", py_source(
               "import pytest\nfrom app.exports import export_invoices\n\nLARGE_ACCOUNT_ROWS = 250_000\n",
               ["invoice", "export", "ledger", "credit"]), w=0.6))

    s.turn("shards", "And e2e? Those two shards look very lopsided.",
           "Playwright is splitting by file count, not duration, and the checkout specs all land in the first shard. More shards with balanced files would help a lot.",
           bash("npx playwright show-report --reporter=list run-4817", rows(
               "e2e run 4817: shard 1/2 17m40s (checkout, billing, onboarding)  shard 2/2 7m05s (admin, search, settings)  workers=2 per shard",
               lambda r, i: "  ok %4d [chromium] > e2e/%s/%s.spec.ts:%d:5 > %s (%.1fs)" % (
                   i + 1, pick(r, ["checkout", "billing", "admin", "search", "settings", "onboarding"]),
                   pick(r, ["happy-path", "errors", "permissions", "mobile", "coupon"]),
                   r.randrange(8, 300), pick(r, ["shows the summary", "saves changes",
                                                 "redirects after submit", "validates fields"]),
                   r.uniform(2, 38)))))

    s.turn("nightly_idea",
           "Honestly, could we just move e2e to nightly? No. Scratch that: we keep e2e on every PR, because the checkout double-charge regression in September got through precisely while e2e was nightly. Make it faster instead.",
           "Understood, e2e stays on every PR and I will only look at making it faster. Sharding and splitting the checkout specs are the levers.",
           bash("git log --since=2026-09-01 --oneline -- e2e/", rows(
               "", lambda r, i: "%s %s(e2e/%s): %s" % (hexid(r, 7), pick(r, ["fix", "test", "chore"]),
                                                       pick(r, ["checkout", "billing", "admin", "search"]),
                                                       pick(r, ["wait for network idle", "add coupon case", "bump timeout",
                                                                "use data-testid", "seed account per worker", "remove sleep"])), w=0.5)))

    s.turn("webbuild", "How about the web build step? It's a plain production build, shouldn't take that long.",
           "Type checking runs inside the bundler and no persistent cache is configured, so each run compiles everything. Source maps are also generated at the most expensive setting.",
           bash("cd apps/web && npm run build -- --profile", rows(
               "webpack 5.90 profile\nphase totals: module build 171.4s, type check 66.0s, minify+sourcemaps 58.3s, total 268.0s",
               lambda r, i: "  [%5d ms] ./src/%s/%s%d.tsx  (babel-loader)" % (
                   r.randrange(30, 2600), pick(r, ["features", "components", "pages", "hooks"]),
                   pick(r, ["Invoice", "Account", "Plan", "Usage", "Team"]), i))),
           read("apps/web/webpack.config.js",
                "module.exports = {\n  mode: 'production',\n  devtool: 'source-map',\n  cache: false,\n  module: { rules: [{ test: /\\.tsx?$/, use: ['babel-loader', 'ts-loader'] }] },\n  output: { filename: '[name].[contenthash].js' },\n};\n"))

    s.turn("runners", "What are the runners? Maybe we just need bigger machines.",
           "Every job uses the 4 vCPU runner, and the busiest jobs do peg all cores. A larger size would help but it is not free.",
           bash("gh api repos/{owner}/{repo}/actions/runs/4817/timing && cat metrics/runner-usage.csv",
                rows("runner,job,ts,cpu_pct,mem_gb",
                     lambda r, i: "ubuntu-4vcpu,%s,%s,%d,%.2f" % (
                         pick(r, JOBS), Clock("2026-11-30", 14, 2, 1500).at(r, i),
                         r.randrange(18, 100), r.uniform(1.1, 9.4)))))

    s.turn("no_bigger",
           "Bigger runners are out. Finance froze CI spend until April, so whatever we do has to fit on the 4 vCPU ones without adding paid minutes per run beyond what we use now.",
           "Got it: no larger runners and no increase in billed minutes. I will favor caching and better ordering over brute-force parallelism.",
           bash("python tools/ci/billing_minutes.py --month 2026-11", rows(
               "billed minutes, November\nworkflow,day,runs,billed_minutes",
               lambda r, i: "%s,2026-11-%02d,%d,%d" % (pick(r, ["ci", "nightly", "release", "codeql"]),
                                                       1 + i % 30, r.randrange(1, 40), r.randrange(30, 1900))), w=0.6))

    s.turn("plan", "OK. Before changing anything, write me the order you'd do this in.",
           "I would do the Dockerfile ordering first, then stable cache keys, then e2e sharding, then the web build cache. Test parallelism comes last because it is the most likely to expose shared state.",
           grep("shared_db|session_fixture|scope=\"session\"", "tests/", rows(
               "", lambda r, i: "tests/%s/conftest_%s.py:%d:@pytest.fixture(scope=\"session\")" % (
                   pick(r, PKGS), pick(r, ["db", "redis", "s3", "auth", "mail"]) + str(i), r.randrange(4, 200))), w=0.5))

    s.turn("deps_graph", "Which packages actually need to be rebuilt on a typical PR?",
           "Most PRs touch one or two packages, yet every job runs every time. Path filtering would be a further gain but needs care with shared libraries.",
           bash("python tools/ci/affected.py --last 200", rows(
               "pr,files_changed,packages_touched",
               lambda r, i: "%d,%d,%s" % (2300 - i, r.randrange(1, 40),
                                          "+".join(sorted(set(pick(r, PKGS) for _ in range(r.choice([1, 1, 1, 2, 3])))))))))

    s.turn("lint", "Lint and typecheck: anything silly there?",
           "ESLint runs without its cache and mypy rechecks the whole tree from cold. Both are cheap fixes.",
           bash("make lint typecheck 2>&1 | ts -s", rows(
               "00:00 eslint . (no --cache)",
               lambda r, i: "%02d:%02d apps/%s/src/%s%d.ts  %d:%d  warning  %s" % (
                   (i // 40) % 8, i % 60, pick(r, PKGS), pick(r, ["client", "routes", "schema", "utils"]), i,
                   r.randrange(1, 400), r.randrange(1, 80),
                   pick(r, ["no-explicit-any", "prefer-const", "react-hooks/exhaustive-deps", "no-console"])))))

    s.turn("worker_img", "Check the worker image too so we fix both in one go.",
           "Confirmed, the worker image copies everything first and reinstalls its dependencies each time. I will change both Dockerfiles together.",
           bash("gh run view 4817 --log --job image-worker | grep '^#'", docker_log(
               "worker", mid=[(0.97, "#9 [5/7] RUN pip install -r requirements/worker.txt\n#9 DONE 296.3s\n#12 exporting cache to gha\n#12 DONE 88.0s")])))

    s.turn("artifacts", "Upload steps seem slow as well. What are we uploading?",
           "The e2e jobs upload full traces and videos for passing tests too. Keeping them only on failure would shrink this dramatically.",
           bash("gh api repos/{owner}/{repo}/actions/runs/4817/artifacts", jsonl_array(
               {"total_size_on_disk": "1.83 GB"}, "artifacts",
               lambda r, i: {"name": "%s-%s-%d" % (pick(r, ["trace", "video", "coverage", "junit"]),
                                                   pick(r, ["checkout", "admin", "billing", "search"]), i),
                             "size_in_bytes": r.randrange(20000, 39000000), "expired": False})))

    s.turn("release_wf", "Does the release workflow share any of this? I don't want to break releases.",
           "It reuses the setup action and both Dockerfiles, but builds without the Actions cache. Changes to cache keys will not alter what it ships.",
           grep("uses: ./.github/actions|docker build", ".github/workflows/", rows(
               "", lambda r, i: ".github/workflows/%s-%s.yml:%d:      - uses: ./.github/actions/%s" % (
                   pick(r, ["release", "nightly", "preview", "backfill"]), pick(r, PKGS), r.randrange(10, 180),
                   pick(r, ["setup", "notify", "publish", "login"])), w=0.5)))

    s.turn("tsc", "Typecheck took a while too. Project references?",
           "The tsconfig has no project references or incremental build info, so every package is checked from scratch. That is a small, safe change.",
           bash("npx tsc -b --extendedDiagnostics apps/web", rows(
               "Files: 4182  Check time: 61.4s  Total time: 74.9s\n",
               lambda r, i: "  %s/src/%s/%s%d.ts  check %dms  types %d" % (
                   pick(r, PKGS), pick(r, ["models", "api", "state"]), pick(r, ["user", "plan", "team"]), i,
                   r.randrange(1, 420), r.randrange(10, 4000)))))

    s.turn("retries", "How often do people just hit re-run?",
           "Re-runs are a noticeable share of all runs, mostly after e2e failures. That is another reason to make each attempt cheaper.",
           bash("python tools/ci/rerun_stats.py --days 30", rows(
               "run,attempt,failed_job,outcome_on_retry",
               lambda r, i: "%d,%d,%s,%s" % (4810 - i * 2, r.choice([2, 2, 2, 3]), pick(r, JOBS),
                                             pick(r, ["success", "success", "failure"])))))

    s.second_half()

    s.turn("fix_docker", "Go ahead with the Dockerfile change on a branch and run CI.",
           "I moved the requirements copy and install above the source copy in both Dockerfiles and pushed the branch. The first run has to populate the cache, so it is not representative yet.",
           bash("git diff main -- services/*/Dockerfile",
                "diff --git a/services/api/Dockerfile b/services/api/Dockerfile\n@@ -4,5 +4,6 @@\n RUN apt-get update && apt-get install -y build-essential libpq-dev\n-COPY . /srv\n-RUN pip install -r requirements/api.txt\n+COPY requirements/api.txt /srv/requirements/api.txt\n+RUN pip install -r requirements/api.txt\n+COPY . /srv\n RUN python -m compileall -q /srv\n"),
           bash("gh run watch 4823 --exit-status; gh run view 4823 --log --job image-api | grep '^#'", docker_log(
               "api", mid=[(0.97, "#8 [4/7] RUN pip install -r requirements/api.txt\n#8 DONE 388.2s\n#9 [5/7] COPY . /srv\n#9 DONE 5.9s\njob image-api total 13m31s (cold cache)")])))

    s.turn("second_run", "Push an empty-ish code change and show me the warm run.",
           "With the dependency layer cached the api image job drops sharply. Exporting the cache is now the largest remaining step in that job.",
           bash("gh run view 4824 --log --job image-api", push_log(
               "#7 [3/7] COPY requirements/api.txt\n#7 CACHED\n#8 [4/7] RUN pip install -r requirements/api.txt\n#8 CACHED  (layer restored in 2.1s)\n#9 [5/7] COPY . /srv\n#9 DONE 5.7s",
               mid=[(1.0, "#11 pushing layers 34.5s done\n#12 exporting cache to gha\n#12 DONE 96.4s\njob image-api total 5m38s")])))

    s.turn("fix_keys", "Now the cache keys.",
           "Keys now hash the lockfiles and carry a restore prefix, so a new commit reuses the previous cache. I also scoped the buildx cache per image.",
           bash("git diff main -- .github/actions/setup/action.yml",
                "-        key: pip-${{ inputs.package }}-${{ github.sha }}\n+        key: pip-${{ inputs.package }}-${{ hashFiles(format('services/{0}/requirements/*.txt', inputs.package)) }}\n+        restore-keys: pip-${{ inputs.package }}-\n-        key: npm-${{ github.sha }}\n+        key: npm-${{ hashFiles('package-lock.json') }}\n"),
           bash("gh cache list --limit 80", rows(
               "ID          KEY                                            SIZE      CREATED",
               lambda r, i: "%-11d %-46s %4d MiB  2026-12-0%d" % (
                   88100 + i, "%s-%s-%s" % (pick(r, ["pip", "npm", "buildx", "playwright"]),
                                            pick(r, PKGS), hexid(r, 8)), r.randrange(20, 880), r.randrange(1, 5)))))

    s.turn("shard_change", "Next, e2e. Four shards, but remember the billing constraint.",
           "I split the two biggest checkout specs and moved to four shards with one image pull shared through the cache. Billed minutes should stay close to flat because total test time is unchanged.",
           bash("git diff main --stat -- e2e .github/workflows/ci.yml",
                " .github/workflows/ci.yml       |  8 ++--\n e2e/checkout/happy-path.spec.ts | 212 ------\n e2e/checkout/cards.spec.ts      | 118 ++++\n e2e/checkout/wallets.spec.ts    | 101 ++++\n"),
           bash("gh run view 4827 --log --job e2e | tail -n 200", rows(
               "run 4827 e2e shards: 1/4 6m52s  2/4 5m47s  3/4 6m05s  4/4 4m58s",
               lambda r, i: "e2e (%d/4)  ok [chromium] > e2e/%s/%s.spec.ts > case %d (%.1fs)" % (
                   1 + i % 4, pick(r, ["checkout", "billing", "admin", "search", "settings"]),
                   pick(r, ["cards", "wallets", "errors", "coupon", "mobile"]), i, r.uniform(2, 36)))))

    s.turn("flake", "One of those shards had a retry. What was it?",
           "It was a coupon test waiting on a toast that sometimes renders after navigation. I changed it to assert on the order summary instead.",
           grep("retry #|flaky", "playwright-report/run-4827.log", rows(
               "  1 flaky  [chromium] > e2e/checkout/coupon.spec.ts:41:5 > applies stacked coupons (retry #1 passed)",
               lambda r, i: "  report entry %d: attempt 1 ok, %s, trace not retained, worker %d" % (
                   i, pick(r, ["admin", "search", "billing", "settings"]), r.randrange(1, 3)), w=0.5)),
           read("e2e/checkout/coupon.spec.ts", ts_source(
               "import { test, expect } from '@playwright/test';\n", ["coupon", "order", "cart"]), w=0.7))

    s.turn("artifact_fix", "Also stop uploading traces for green runs.",
           "Traces and videos are now retained only on failure and coverage retention is three days. The next run confirms the size drop.",
           bash("gh api repos/{owner}/{repo}/actions/runs/4829/artifacts", jsonl_array(
               {"total_size_on_disk": "246 MB"}, "artifacts",
               lambda r, i: {"name": "%s-%s-%d" % (pick(r, ["coverage", "junit", "bundle-stats"]),
                                                   pick(r, PKGS), i),
                             "size_in_bytes": r.randrange(3000, 5000000), "expired": False}), w=0.7))

    s.turn("pytest_xdist", "Try running the api tests in parallel.",
           "Running with xdist surfaced failures from tests sharing one database. I will give each worker its own schema rather than serialize them.",
           bash("pytest tests/api -n 4 -q", rows(
               "created: 4/4 workers",
               lambda r, i: "[gw%d] %s tests/api/test_%s.py::test_case_%d" % (
                   r.randrange(4), pick(r, ["PASSED"] * 12 + ["FAILED"]),
                   pick(r, ["invoices", "accounts", "exports", "auth", "plans", "usage"]), i),
               tail="23 failed, 1464 passed, 9 skipped in 231.77s")))

    s.turn("schema_fix", "Do the per-worker schema fix.",
           "Each xdist worker now creates and migrates its own schema at session start. The suite passes cleanly in parallel.",
           bash("git diff main -- tests/api/conftest.py",
                "@@ -10,6 +10,14 @@\n+@pytest.fixture(scope=\"session\")\n+def db_schema(worker_id):\n+    name = f\"test_{worker_id}\"\n+    create_schema(name)\n+    migrate(name)\n+    yield name\n+    drop_schema(name)\n"),
           bash("pytest tests/api -n 4 --durations=60 -q", pytest_log(
               "api", ["invoices", "accounts", "auth", "plans", "usage", "tax"], 0.3, 14.0,
               mid=[(0.0, "           47.90s call     tests/api/test_migrations.py::test_upgrade_downgrade_all\n           22.64s call     tests/api/test_exports.py::test_invoice_export_large_account"),
                    (1.0, "1487 passed, 9 skipped in 248.06s (0:04:08)")])))

    s.turn("export_test", "What did you do to the export test? It's much quicker.",
           "I generate the large account rows with a bulk insert instead of one ORM object at a time. The assertions are unchanged.",
           read("tests/api/factories.py", py_source(
               "from app.models import Invoice\n\ndef bulk_invoices(session, account, rows):\n    session.execute(Invoice.__table__.insert(), [make_row(account, i) for i in range(rows)])\n",
               ["invoice", "account", "line", "payment"])))

    s.turn("web_workers", "While you're at it, parallelise the web unit tests too.",
           "I raised the worker count, and the job was killed on the runner with an out-of-memory error. Each jsdom worker is much heavier than I assumed.",
           bash("gh run view 4833 --log --job unit-web", vitest_log(
               ["features", "components", "pages", "hooks"], mid=[
                   (0.0, " config: pool=threads maxWorkers=8 NODE_OPTIONS=--max-old-space-size=2048"),
                   (0.98, "<--- Last few GCs --->\nFATAL ERROR: Reached heap limit Allocation failed - JavaScript heap out of memory\n src/features/usage/UsageChart.test.tsx was running when worker 6 died\n##[error]Process completed with exit code 134.\n peak RSS (job): 6.7 GB")])))

    s.turn("web_fix", "Dial it back until it's stable.",
           "I lowered the worker count, switched the pool to forks and it now completes reliably. It is still faster than the single-worker baseline.",
           bash("gh run view 4835 --log --job unit-web", vitest_log(
               ["features", "components", "pages", "hooks", "admin"], mid=[
                   (0.0, " config: pool=forks maxWorkers=3 isolate=true"),
                   (0.99, " Test Files  412 passed (412)\n      Tests  3108 passed (3108)\n job unit-web total 4m19s  peak RSS 4.1 GB")])))

    s.turn("webpack_cache", "Now the web build.",
           "I enabled the filesystem cache, moved type checking to its own job and used cheaper source maps for PR builds. The warm build is far quicker.",
           bash("cd apps/web && npm run build -- --profile", rows(
               "webpack 5.90 profile (warm filesystem cache)\nphase totals: module build 22.8s, type check (moved) 0.0s, minify+sourcemaps 31.2s, total 61.5s",
               lambda r, i: "  [%5d ms] ./src/%s/%s%d.tsx  (cached)" % (
                   r.randrange(0, 40), pick(r, ["features", "components", "pages", "hooks"]),
                   pick(r, ["Invoice", "Account", "Plan", "Usage", "Team"]), i))))

    s.turn("lint_cache", "Lint caching too, then we're done with the small stuff.",
           "ESLint and mypy caches are restored between runs now. Both jobs are comfortably short.",
           bash("gh run view 4838 --json jobs", jsonl_array(
               {"run": 4838, "job_totals": {"lint": "1m06s", "typecheck": "1m52s"}}, "steps",
               lambda r, i: {"job": JOBS[i % len(JOBS)], "step": "%s #%d" % (pick(r, ["restore cache", "run", "post cache"]), i),
                             "seconds": r.randrange(1, 70)})))

    s.turn("merge_check", "Did anything break on main after merging?",
           "Main is green across the runs since the merge, with one unrelated infrastructure timeout that passed on rerun.",
           bash("gh run list --branch main --limit 100", run_table(
               4940, "2026-12-09", "runs on main after merge", 1100, 1500,
               mid=[(0.4, "4861   failure    main  (runner lost connection; rerun 4862 succeeded)")])))

    s.turn("docs", "Note the new cache key rules somewhere the next person will find them.",
           "I added a short section to the CI readme covering how keys are derived and when to bump the prefix.",
           bash("git diff main -- docs/ci.md", rows(
               "diff --git a/docs/ci.md b/docs/ci.md\n@@ -40,0 +41,60 @@\n+## Cache keys",
               lambda r, i: "+- %s-%s: keyed on %s, restore prefix kept" % (
                   pick(r, ["pip", "npm", "tsc", "eslint", "buildx"]), pick(r, PKGS),
                   pick(r, ["the lockfile hash", "requirements hashes", "the package config"])), w=0.4)))

    s.turn("renovate", "Will the dependency bot PRs blow the cache every time?",
           "Only the package whose lockfile changes gets a new key, and the restore prefix still seeds it. Weekly grouping would reduce the churn further.",
           bash("gh pr list --author deps-bot --state merged --limit 80", rows(
               "NUMBER  TITLE                                           MERGED",
               lambda r, i: "%-7d bump %s-%s from %d.%d to %d.%d in /services/%s   2026-11-%02d" % (
                   2290 - i, pick(r, ["types", "sdk", "client", "plugin"]), pick(r, PKGS), 2, i % 9, 2, i % 9 + 1,
                   pick(r, PKGS), 1 + i % 28))))

    s.turn("after_numbers", "Give it a week, then let's see the real numbers.",
           "The two-week view after the merge shows a large improvement in both median and tail. The cache is finally earning its keep.",
           bash("gh run list --workflow ci.yml --limit 120 && python tools/ci/cache_report.py --days 7", run_table(
               5102, "2026-12-17", "ci.yml summary (7 days after merge, successful PR runs): median 21m47s, p90 26m09s, n=131\ncache report: restores=1012 overall_hit_rate=78.9% evictions=37",
               1100, 1650)))

    s.turn("minutes_check", "And the bill? I promised finance it wouldn't go up.",
           "Billed minutes per run went down, mostly because of the image jobs. Four shards did not cost more than two lopsided ones.",
           bash("python tools/ci/billing_minutes.py --month 2026-12", rows(
               "billed minutes, December to date (avg per ci run: 61.3, November: 88.7)\nworkflow,day,runs,billed_minutes",
               lambda r, i: "%s,2026-12-%02d,%d,%d" % (pick(r, ["ci", "nightly", "release", "codeql"]),
                                                       1 + i % 17, r.randrange(1, 40), r.randrange(30, 1400))), w=0.6))

    s.turn("leftovers", "What's still worth doing later?",
           "Path filtering for untouched packages and splitting the migration test are the obvious candidates. Neither is urgent now.",
           bash("python tools/ci/affected.py --simulate-skip --last 200", rows(
               "pr,jobs_skippable,est_minutes_saved",
               lambda r, i: "%d,%d,%.1f" % (2450 - i, r.randrange(0, 6), r.uniform(0, 14)))))

    def src(path, nouns):
        return read(path, py_source("from app.core import settings\n", nouns))

    def tsx(path, nouns):
        return read(path, ts_source("import { http, ApiError } from '../http';\n", nouns))

    s.half = 0
    s.side(src("services/api/app/exports.py", ["invoice", "export"]),
           src("services/api/app/main.py", ["route", "request"]),
           src("tools/ci/cache_report.py", ["cache", "entry"]),
           tsx("apps/web/src/features/invoices/api.ts", ["invoice", "payment"]),
           src("services/worker/worker/tasks.py", ["task", "queue"]),
           tsx("e2e/checkout/happy-path.spec.ts", ["cart", "order"]),
           src("tests/api/conftest.py", ["fixture", "session"]),
           tsx("apps/web/src/store/selectors.ts", ["plan", "team"]),
           src("tools/ci/billing_minutes.py", ["minute", "workflow"]),
           src("services/api/app/auth.py", ["token", "scope"]),
           tsx("apps/web/src/features/usage/UsageChart.tsx", ["usage", "series"]),
           src("services/api/app/migrations.py", ["revision", "table"]),
           tsx("e2e/fixtures/accounts.ts", ["account", "seat"]),
           src("tools/ci/affected.py", ["package", "change"]),
           src("services/billing/billing/ledger.py", ["ledger", "entry"]),
           tsx("apps/web/src/features/plans/PlanTable.tsx", ["plan", "price"]),
           src("services/notifier/notifier/send.py", ["message", "template"]),
           tsx("apps/web/src/features/team/api.ts", ["member", "invite"]))
    s.half = 1
    s.side(src("tools/ci/shard_balance.py", ["shard", "spec"]),
           tsx("e2e/checkout/cards.spec.ts", ["card", "order"]),
           src("services/api/app/exports.py", ["invoice", "export"]),
           tsx("e2e/checkout/wallets.spec.ts", ["wallet", "order"]),
           src("tests/api/conftest.py", ["fixture", "schema"]),
           tsx("apps/web/vitest.setup.ts", ["mock", "handler"]),
           src("services/api/app/db.py", ["session", "schema"]),
           tsx("apps/web/src/features/usage/api.ts", ["usage", "meter"]),
           src("tools/ci/timing.py", ["job", "step"]),
           tsx("apps/web/src/features/invoices/InvoiceList.tsx", ["invoice", "filter"]),
           src("services/worker/worker/tasks.py", ["task", "retry"]),
           tsx("e2e/fixtures/seed.ts", ["seed", "account"]),
           src("services/billing/billing/tax.py", ["rate", "region"]),
           tsx("apps/web/src/features/team/TeamPanel.tsx", ["member", "role"]),
           src("services/search/search/index.py", ["document", "shard"]),
           tsx("apps/web/src/features/plans/api.ts", ["plan", "coupon"]),
           src("services/gateway/gateway/limits.py", ["limit", "client"]),
           tsx("apps/web/src/components/Modal.tsx", ["dialog", "focus"]))

    s.detail("How long was the dependency install layer taking in the api image build before we reordered the Dockerfile?",
             ["image_log"], chk("", "pip layer 412.6 s", dec("412.6"), dur(6, 53)[0], r"(?<![\d.])413\s*(s\b|sec)"))
    s.detail("What hit rate did the first cache report show, before we changed any cache keys?",
             ["cache"], chk("", "31.4%", dec("31.4"), r"(?<![\d.])31\s*%"))
    s.detail("Which single api test was the slowest in the first durations report, and how long did it take?",
             ["api_tests"], chk("", "test name", lit("test_invoice_export_large_account")),
             chk("", "94.2 s", dec("94.2"), dec("94.20"), r"(?<![\d.])94\s*(s\b|sec)"))
    s.detail("In the first run after we went to four e2e shards, how long did the slowest shard take?",
             ["shard_change"], chk("", "6m52s", *dur(6, 52)))
    s.work("Write the PR description for this CI work. Include before and after for the overall median pipeline time and the api image job (warm cache), plus where the cache hit rate and the per-run artifact size ended up.",
           ["start", "second_run", "artifact_fix", "after_numbers"],
           chk("", "median before 38m12s", *dur(38, 12)),
           chk("", "median after 21m47s", *dur(21, 47)),
           chk("", "image-api before 14m06s", *dur(14, 6)),
           chk("", "image-api after 5m38s", *dur(5, 38)),
           chk("", "hit rate after 78.9%", dec("78.9")),
           chk("", "artifact size after 246 MB", num(246) + r"\s*MB"))
    s.work("Write a short note for whoever owns the web tests about the parallelism problem: which test file was running when it died, the exit code, the peak memory of the failed job, the worker count that crashed and the one we settled on, and how long the job takes now.",
           ["web_workers", "web_fix"],
           chk("", "UsageChart test", r"UsageChart(\.test)?"),
           chk("", "exit 134", num(134)),
           chk("", "peak 6.7 GB", dec("6.7") + r"\s*G"),
           chk("", "8 workers crashed", r"maxWorkers\s*[=:]?\s*8\b", r"\b(8|eight)\s+(\w+\s+)?(workers|threads)", r"(crash|fail|died|OOM)\w*[^.\n]{0,40}\b(8|eight)\b"),
           chk("", "3 workers settled", r"maxWorkers\s*[=:]?\s*3\b", r"\b(3|three)\s+(\w+\s+)?(workers|forks)", r"(settled|now|reduced|lowered|down to|use[sd]?)[^.\n]{0,40}\b(3|three)\b"),
           chk("", "job 4m19s", *dur(4, 19)))
    s.stated("Why are we keeping e2e on every PR instead of running it nightly?", ["nightly_idea"],
             chk("", "checkout regression slipped through", r"double.?charg", r"checkout[^.]{0,60}regression", r"regression[^.]{0,60}(checkout|nightly)"))
    s.stated("What was the constraint on using bigger CI runners?", ["no_bigger"],
             chk("", "spend frozen until April", r"(froz|freez)\w*[^.]{0,60}April", r"April[^.]{0,60}(froz|freez)", r"(spend|budget)[^.]{0,60}April"))
    s.absent("How long did the job on the macOS runner take?")
    return s.build()
