"""Moving a web product from home-grown login to an identity provider."""
import random

from ._common2 import B, G, R, V, at, chk, make, val

SID, TITLE, SEED = "authmig", "Authentication migration from legacy sessions to OIDC", 113

APPS = ["web", "admin", "mobile-bff", "partner-api", "reports", "support-console"]


def session(s):
    s.t("We're replacing our home-grown login with the identity provider this quarter. First inventory what we have. Who depends on the current sessions?",
        "Six applications read the session cookie, and two of them query the sessions table directly. The partner API is the odd one out with long-lived tokens.",
        B("python audit/auth_inventory.py", V(
            "consumers of legacy auth\napp              method                    daily_auth_requests\nweb              session cookie                     2,412,000\nadmin            session cookie + direct table         8,900\nmobile-bff       session cookie                       655,000\npartner-api      static bearer token (no expiry)      121,400\nreports          session cookie + direct table         2,300\nsupport-console  session cookie (impersonation)        1,150\n\nendpoints",
            "{a:<15} {m:<6} /{p}/{q}  {n2}", a=APPS, m=["GET", "POST", "PUT"], p=["api", "v1", "internal"], q=["orders", "profile", "reports", "users", "export", "settings"], n2=(10, 90000))),
        G("sessions\\b|session_id", "services/", V(
            "services/admin/queries.py:52:  SELECT user_id FROM sessions WHERE id = :sid\nservices/reports/auth.py:19:   db.execute(\"select * from sessions where id=%s\" % sid)    # string formatting\nmatches",
            "services/{a}/{f}_{i}.py:{ln}:    {c}", a=APPS, f=["views", "auth", "middleware", "jobs"], ln=(5, 300), c=["sid = request.cookies.get('sid')", "session_id=session.id", "if not session: abort(401)"])))

    s.t("How are passwords stored?",
        "Three generations coexist: unsalted SHA-1 from the earliest days, bcrypt, and a newer bcrypt cost. The SHA-1 group is small but nonzero.",
        B("psql \"$AUTH_RO\" -f audit/hash_formats.sql", V(
            "hash format census, users table (total 1,208,441)\nsha1_unsalted 61,207 | bcrypt_cost8 402,880 | bcrypt_cost12 701,993 | none(sso only) 42,361\nsha1 accounts active in last 12 months: 3,944\n\nuser_id  format  last_login",
            "u_{hex}  {f:<13} 202{y}-{m:02d}-{d:02d}", f=["sha1_unsalted", "bcrypt_cost8", "bcrypt_cost12"], y=(1, 6), m=(1, 12), d=(1, 28))),
        R("services/web/auth.py",
          "def check_password(user, password):\n    if user.hash.startswith(\"$2\"):\n        return bcrypt.checkpw(password.encode(), user.hash.encode())\n    return hashlib.sha1(password.encode()).hexdigest() == user.hash\n\ndef create_session(user):\n    sid = uuid4().hex\n    db.insert(\"sessions\", id=sid, user_id=user.id, expires=now() + timedelta(days=90))\n    return Cookie(\"sid\", sid, max_age=90 * 86400, httponly=True)   # no Secure, no SameSite\n"))

    s.t("Can the provider import those hashes, or do we force resets?",
        "It imports bcrypt directly, and SHA-1 only through a lazy-migration hook that verifies on first login. That avoids a mass reset for almost everyone.",
        B("idpctl docs show user-import --section hashing", V(
            "supported import formats: bcrypt (any cost), argon2id, pbkdf2; NOT supported: unsalted sha1\nlazy migration hook: timeout 3000 ms, called once per user on first password login; rate limit 50 rps\nbulk import limit: 500 users per request, 10 requests per second\n\nerror codes",
            "IMP{n:03d}  {m}", m=["duplicate email", "invalid hash string", "email not normalised", "attribute too long", "rate limited", "unknown field"])),
        B("python audit/email_conflicts.py", V(
            "emails differing only by case or whitespace: 1,873 groups (3,802 accounts); provider requires unique lowercased email\nlargest group: 9 accounts\n\ngroup  email_hash  accounts  last_active",
            "g{i:04d}  e_{hex}  {n2}  202{y}-{m:02d}", n2=(2, 4), y=(2, 6), m=(1, 12))))

    s.t("What do we do with the duplicates?",
        "Most groups have only one recently active account, so those can keep the email and the rest get deactivated after notice. A few hundred have two or more active and need support to merge.",
        B("python audit/email_conflicts.py --classify", V(
            "one_active 1,498 groups | two_plus_active 217 | none_active 158\nactive = login in last 180 days\ngroups with paid subscriptions on two accounts: 31\n\ngroup  class  accounts  paid",
            "g{i:04d}  {c:<15} {n2}  {p}", c=["one_active", "one_active", "one_active", "two_plus_active", "none_active"], n2=(2, 4), p=(0, 1))))

    s.t("Hard rule: nobody gets logged out by the cutover. Last time we invalidated sessions, support got buried for a week.",
        "Understood: existing sessions keep working and are exchanged for provider sessions quietly. No forced logout.",
        B("psql \"$AUTH_RO\" -f audit/session_ages.sql", V(
            "live sessions 3,904,118; distinct users 688,230; older than 30d 61%; median sessions per user 3; max 4,112 (a partner integration account)\n\nuser_id  sessions  oldest_days  user_agent_family",
            "u_{hex}  {n2}  {o}  {ua}", n2=(1, 40), o=(0, 89), ua=["chrome", "safari", "mobile-app", "curl", "python-requests"])),
        R("design/session_bridge.md",
          "Session bridge\n1. Request arrives with legacy `sid` cookie and no provider session.\n2. Edge validates sid against legacy store, calls provider token-exchange, sets new cookies.\n3. Legacy session row is marked `bridged_at`; it stays valid until cutover + 30 days.\n4. New logins go to the provider only.\nOpen: what to do with sessions for SHA-1 accounts that never re-enter a password.\n"))

    s.t("And token lifetimes? Security wants short ones.",
        "Fifteen-minute access tokens with rotating refresh tokens. The absolute session length stays what users have today.",
        R("idp/tenant.yaml",
          "access_token_ttl: 15m\nrefresh_token:\n  rotation: true\n  reuse_detection: true\n  reuse_grace_seconds: 10\n  idle_timeout: 30d\n  absolute_timeout: 90d\nmfa:\n  admin: required\n  support-console: required\n  web: optional\nbrute_force:\n  max_attempts: 10\n  lockout_minutes: 15\n"),
        B("python audit/token_load.py --ttl 15m", V(
            "projected token refreshes: peak 410 rps, average 160 rps; provider plan limit 300 rps sustained, 500 burst 60s\npeak exceeds sustained limit for ~22 minutes each weekday morning\n\nhour  avg_rps  peak_rps",
            "2026-10-{d:02d}T{h:02d}  {a}  {p}", d=(1, 14), h=(0, 23), a=(20, 250), p=(60, 410))))

    s.t("That limit is a problem. Options?",
        "Jittering refresh and lengthening the web token to thirty minutes brings the peak under the sustained limit. Admin stays short.",
        B("python audit/token_load.py --ttl web=30m,mobile=30m,admin=15m --jitter 0.2", V(
            "projected: peak 228 rps, average 84 rps; under sustained limit 300 at all hours\nrefresh reuse races expected per day with grace 10s: 14 (grace 30s: 1)\n\nhour  avg_rps  peak_rps",
            "2026-10-{d:02d}T{h:02d}  {a}  {p}", d=(1, 14), h=(0, 23), a=(10, 130), p=(30, 228))))

    s.t("The partner tokens worry me most. What do we know about them?",
        "There are a few hundred static tokens, many unused for a year or more, and some with full scope. They need to move to client credentials with expiry.",
        B("psql \"$AUTH_RO\" -f audit/partner_tokens.sql", V(
            "partner tokens: 318 issued; used in last 30d: 141; unused > 365d: 126; with scope '*': 47; oldest issued 2019-02-11\n\ntoken_id  partner  scope  last_used",
            "pt_{hex}  partner-{p:03d}  {s:<12} 2026-{m:02d}-{d:02d}", p=(1, 160), s=["orders:read", "orders:write", "*", "reports:read"], m=(1, 10), d=(1, 28))),
        B("grep 'partner-api' logs/access-2026-10-07.log | python audit/scopes_used.py", V(
            "of 47 full-scope tokens active today, only 3 ever call write endpoints; 2 call /v1/users (PII)\n\ntoken  endpoint  calls",
            "pt_{hex}  /v1/{e}  {c}", e=["orders", "orders", "reports", "catalog", "invoices"], c=(1, 9000))))

    s.t("Do a trial import into the staging tenant.",
        "The trial imported the bulk of users but rejected some for malformed hashes and unnormalised emails. Both are fixable in the export.",
        B("python migrate/export.py --sample 100000 && idpctl import --tenant staging users.ndjson", V(
            "import job imp_9f31: submitted 100,000; created 98,212; failed 1,788 (IMP001 duplicate 912, IMP002 invalid hash 541, IMP003 not normalised 335); duration 4m05s\n\nfailed rows",
            "row {n2}  u_{hex}  IMP00{c}", n2=(1, 100000), c=(1, 3))),
        B("python migrate/inspect_hashes.py --failed imp_9f31", V(
            "541 invalid hashes: 529 use prefix $2y$ from the old PHP import (provider accepts $2a$/$2b$ only); 12 truncated at 59 chars\n\nuser_id  prefix  length",
            "u_{hex}  {p}  {l}", p=["$2y$"] * 30 + ["$2a$"], l=[60] * 30 + [59])))

    s.t("Fix the export and rerun.",
        "After rewriting the prefix and normalising emails, only duplicates and the truncated rows fail.",
        B("git diff migrate/export.py && idpctl import --tenant staging users.ndjson --replace", V(
            "+    h = \"$2b$\" + h[4:] if h.startswith(\"$2y$\") else h\n+    email = email.strip().lower()\nimport job imp_a044: submitted 100,000; created 99,076; failed 924 (IMP001 912, IMP002 12)\n\nfailed rows",
            "row {n2}  u_{hex}  IMP001 duplicate email", n2=(1, 100000))),
        B("python migrate/verify_login.py --tenant staging --accounts test_accounts.csv", V(
            "test logins: 240 accounts; bcrypt8 80/80 ok, bcrypt12 80/80 ok, sha1-lazy 77/80 ok; 3 lazy failures = hook timeout >3000ms\nhook latency p50 180ms p99 2,940ms\n\nattempt  format  ms  result",
            "{n:>4}  {f}  {ms}  ok", f=["bcrypt8", "bcrypt12", "sha1-lazy"], ms=(60, 900))))


    s.t("What protects the current login against credential stuffing? We must not regress there.",
        "There is a per-IP rate limit and nothing per account. The provider adds breached-password detection, which is an improvement.",
        R("services/web/ratelimit.py",
          "LOGIN_LIMIT = Limit(per=\"ip\", requests=30, window_s=60)\n# no per-account limit: removed in 2024 after lockout complaints\n"),
        B("python audit/login_attacks.py --days 90", V(
            "failed logins 90d: 2,104,882; suspected stuffing waves: 7; largest 2026-08-14 with 311,000 attempts from 4,200 IPs; accounts compromised confirmed: 23\n\ntime ips attempts success",
            "{t} {i2} {a} {s}", t=at("2026-08-14", 0, 0, 120000), i2=(20, 900), a=(100, 4000), s=(0, 2))))

    s.t("And password reset today? The reset flow is where I'd worry.",
        "Reset tokens do not expire for a full day and can be reused until the password changes. The provider's defaults are stricter.",
        R("services/web/reset.py",
          "def request_reset(email):\n    user = db.find_by_email(email)\n    if not user:\n        return render(\"no such account\")          # leaks account existence\n    token = sha1(f\"{user.id}{time.time()}\".encode()).hexdigest()\n    db.insert(\"reset_tokens\", token=token, user_id=user.id, expires=now() + timedelta(hours=24))\n    mail.send(email, link(token))\n"),
        B("psql \"$AUTH_RO\" -f audit/reset_tokens.sql", V(
            "outstanding reset tokens: 18,204; used more than once: 112; older than expiry still present: 9,951\n\ntoken_hash user uses",
            "t_{hex} u_{hex} {n2}", n2=(0, 3))))

    s.t("Which clients can't follow redirects? That kills an OIDC flow.",
        "Older mobile app versions post credentials directly to the login endpoint. They need a forced minimum version or a temporary password grant.",
        B("grep 'POST /login' logs/access-2026-10-07.log | python audit/clients.py", V(
            "direct POST /login by client: browser 201,004 | mobile-app<5.0 8,812 (2.9% of mobile) | scripts 1,204 | monitoring 288\n\ntime client ua status",
            "{t} {c} {u} {s}", t=at("2026-10-07", 0, 0, 30000), c=["browser", "browser", "mobile-app<5.0", "script"], u=["chrome", "safari", "app/4.8", "app/4.6", "curl", "python"], s=[200, 200, 401])),
        B("python audit/app_versions.py", V(
            "mobile active users by version: 5.x 97.1%, 4.x 2.9% (8,812 users); 4.x cannot be updated on iOS 14 devices: 1,140\n\nversion users os",
            "{v} {u} {o}", v=["4.6", "4.8", "5.0", "5.2", "5.4"], u=(20, 4000), o=["ios14", "ios16", "ios17", "android10", "android13"])))

    s.t("What about roles and permissions? Are those in the session too?",
        "Roles are looked up on every request from the users database, so they can stay where they are. Only identity moves to the provider.",
        R("services/admin/permissions.py",
          "def permissions_for(user_id):\n    rows = db.execute(\"select role from user_roles where user_id=%s\", [user_id])\n    return {p for r in rows for p in ROLE_PERMS[r.role]}\n# cached per request only\n"),
        B("psql \"$AUTH_RO\" -c 'select role, count(*) from user_roles group by 1'", V(
            "role count\nadmin 46\nsupport 23\nfinance 11\nmember 1,201,770\nowner 74,112\n\nrecent grants",
            "u_{hex} {r} 2026-{m:02d}-{d:02d}", r=["member", "owner", "support", "member"], m=(8, 10), d=(1, 28))))

    s.t("Write the rollback story for cutover. If the provider goes down, what happens?",
        "Existing sessions keep working since we validate tokens locally with cached keys. New logins would fail, so the legacy login stays deployable behind a flag for a month.",
        B("idpctl status history --days 365", V(
            "provider availability 365d: 99.982%; incidents 4; longest 47 min (2026-03-22, token endpoint)\n\nincident date minutes component",
            "inc_{hex} 2026-{m:02d}-{d:02d} {mm} {c}", m=(1, 10), d=(1, 28), mm=(3, 40), c=["dashboard", "logs", "management api", "email"])),
        R("design/rollback.md",
          "Provider outage: access tokens validate against cached JWKS (cache 24h). Logins fail closed.\nFlag auth.legacy_login restores the old form for 30 days after cutover.\nRollback of the bridge: disable auth.bridge; legacy cookies are still valid because rows are not deleted until cutover+30d.\n"))

    s.t("Before we build anything: get security's review comments on the design.",
        "Their main points are secure cookie flags, a per-account rate limit, and no long-lived partner secrets. All are addressable.",
        B("gh pr view 912 --comments", V(
            "review PR #912 design/session_bridge.md: changes requested\n1. set Secure and SameSite=Lax on new cookies\n2. client secrets rotate every 180 days\n3. log every token exchange with actor\n4. no tokens in localStorage\n\nthread",
            "[{t}] {r}: {m}", t=at("2026-10-09", 9, 0, 240000), r=["security-reviewer", "author", "platform-lead"], m=["agreed", "will add to design", "what about mobile deep links?", "covered in section 3", "please add a sequence diagram", "nit: wording"])),
        G("localStorage", "apps/web/src", V(
            "apps/web/src/api/client.ts:18:  const token = localStorage.getItem('partner_preview_token')\nother uses",
            "apps/web/src/{d}/{f}{i}.ts:{ln}:  localStorage.setItem('{k}', value)", d=["features", "hooks", "components"], f=["Prefs", "Draft", "Theme"], ln=(5, 200), k=["theme", "columns", "locale", "draft"])))

    s.t("How much load will the bridge add to the legacy database?",
        "One extra lookup per first request per session, which is small next to current session reads.",
        B("psql \"$AUTH_RO\" -c 'select calls, mean_exec_time, query from pg_stat_statements where query like $$%sessions%$$ order by calls desc'", V(
            "session lookups: 3,020 qps average, mean 0.4 ms; projected bridge extra: 180 qps peak first day, under 5 qps after a week\n\ncalls mean_ms query",
            "{c} {m:.2f} {q}", c=(10, 9000000), m=(0.1, 9.0), q=["select user_id from sessions where id=$1", "update sessions set last_seen=$1 where id=$2", "delete from sessions where expires<$1", "insert into sessions values (...)"])),
        B("python audit/session_first_requests.py --simulate", V(
            "distinct sessions seen per day: day1 812,000; day7 61,000 new-to-bridge; day30 9,400\n\nhour first_requests",
            "2026-10-{d:02d}T{h:02d} {n2}", d=(1, 14), h=(0, 23), n2=(900, 52000))))


    s.t("Who needs to be trained on the new admin console?",
        "Support and two platform people. I listed what they do today against the equivalent action in the provider.",
        B("python audit/admin_actions.py --days 90", V(
            "support actions on accounts, 90d: unlock 1,204 | force reset 388 | change email 912 | impersonate 1,150 | delete 71\n\nticket action agent_role",
            "T-{n2} {a} {r}", n2=(50000, 59999), a=["unlock", "reset", "change_email", "impersonate"], r=["support", "support-lead"])))

    s.second_half()

    s.t("Why is the lazy hook slow sometimes?",
        "The hook opens a new database connection per call and the lookup is on an unindexed lowercased email. Both are easy to fix.",
        R("idp/hooks/legacy_verify.py",
          "def handler(event):\n    conn = psycopg.connect(os.environ[\"LEGACY_DSN\"])          # new connection per call\n    row = conn.execute(\"select id, hash from users where lower(email) = %s\", [event[\"email\"]]).fetchone()\n    if not row or not check(row.hash, event[\"password\"]):\n        return {\"ok\": False}\n    return {\"ok\": True, \"user_id\": row.id}\n"),
        B("psql \"$AUTH_STAGING\" -c \"explain analyze select id, hash from users where lower(email)='x@example.test'\"", V(
            "Seq Scan on users  (actual time=2411.902..2411.905 rows=1 loops=1)\n  Filter: (lower(email) = 'x@example.test')\n  Rows Removed by Filter: 1208440\nExecution Time: 2412.017 ms\n\nrepeat runs",
            "run {n}: {ms:.1f} ms", ms=(2100.0, 2800.0))),
        B("python migrate/hook_bench.py --after index,pool --calls 500", V(
            "after expression index + pooled connection: p50 22ms p99 71ms max 140ms; 500/500 ok\n\ncall  ms",
            "{n:>4}  {ms}", ms=(14, 70))))

    s.t("Check the bridge end to end in staging.",
        "Bridging works for web and mobile. The support console fails, because impersonation relied on writing a second row into the sessions table.",
        B("pytest tests/bridge -v --env staging", V(
            "tests/bridge: 44 passed, 3 failed\nFAILED test_impersonation_start - 401 from token exchange\nFAILED test_impersonation_audit_actor - actor claim missing\nFAILED test_reports_direct_table - session row not found\n\nresults",
            "tests/bridge/test_{f}.py::test_{k}_{i} PASSED", f=["web", "mobile", "logout", "refresh"], k=["bridge", "expired", "tampered", "parallel"])),
        R("services/support-console/impersonate.py",
          "def impersonate(agent, customer):\n    require(agent.role == \"support\")\n    sid = uuid4().hex\n    db.insert(\"sessions\", id=sid, user_id=customer.id, impersonator_id=agent.id, expires=now() + timedelta(hours=1))\n    audit.log(\"impersonate\", agent=agent.id, customer=customer.id)\n    return sid\n"))

    s.t("Decision: impersonation goes through the provider's token exchange with an actor claim. We're not keeping a side door that writes sessions ourselves; auditors flagged it.",
        "Agreed, I will use token exchange with an actor claim so every impersonated action names the agent. The sessions-table write gets removed.",
        B("git diff main -- services/support-console services/reports", V(
            "+    token = idp.token_exchange(subject=customer.id, actor=agent.id, ttl=\"20m\", scope=\"support:read\")\n-    db.insert(\"sessions\", id=sid, user_id=customer.id, impersonator_id=agent.id, expires=now() + timedelta(hours=1))\n+    claims = verify_jwt(request)          # reports no longer reads the sessions table\n\nfiles",
            " services/{a}/{f}_{i}.py | {c} ++--", a=["support-console", "reports", "admin"], f=["views", "auth", "middleware"], c=(1, 30))),
        B("pytest tests/bridge -q --env staging", V(
            "47 passed in 81.44s\nimpersonation tokens: ttl 1200s, act.sub present, scope support:read, write endpoints return 403\n\ntimings",
            "{s:.2f}s call tests/bridge/test_{f}.py::test_{i}", s=(0.1, 4.0), f=["web", "mobile", "impersonation", "reports"])))

    s.t("Move partners to client credentials. How will they cope?",
        "Partners get a client id and secret now, with the old tokens working during a ninety-day window. Unused tokens are revoked right away after notice.",
        B("python migrate/partners.py plan", V(
            "active partners needing new credentials: 88 (141 tokens); dormant tokens to revoke: 126; sunset for static tokens: 2027-02-15\nfull-scope tokens downscoped to observed scopes: 47\n\npartner  tokens  new_scopes",
            "partner-{p:03d}  {t}  {s}", p=(1, 160), t=(1, 4), s=["orders:read", "orders:read orders:write", "reports:read", "catalog:read"])),
        B("python migrate/partners.py adoption --since 2026-10-20", V(
            "after first notice (2 weeks): 34 of 88 partners have called the token endpoint; 22 fully switched; 0 errors above baseline\n\npartner  first_token_call  static_calls_7d",
            "partner-{p:03d}  2026-11-{d:02d}  {c}", p=(1, 160), d=(1, 14), c=(0, 9000))))

    s.t("Now the production import.",
        "The production import is done. The remaining failures are the duplicate-email groups and the truncated hashes, which are queued for resets.",
        B("idpctl import --tenant prod users.ndjson --batch 500 --rps 8", V(
            "import job imp_prod_01: submitted 1,206,568 (excluded: 1,873 duplicate-group losers); created 1,206,197; failed 371 (IMP001 198, IMP002 173); duration 5h14m\n\nbatches",
            "batch {n:05d}  created={c}  failed={f}  {ms}ms", c=(498, 500), f=(0, 2), ms=(300, 1900))),
        B("python migrate/reconcile_users.py --tenant prod", V(
            "legacy 1,208,441 vs provider 1,206,197; difference 2,244 = 1,873 excluded duplicates + 371 failed; unexplained 0\n\nsample checks",
            "u_{hex}  legacy={f}  idp=present  email_verified={v}", f=["bcrypt8", "bcrypt12", "sso"], v=["true", "false"])))

    s.t("Turn on the bridge for 5% of web traffic.",
        "The canary is healthy. Error rate is the same as control and bridge latency is small.",
        B("flagctl set auth.bridge --percent 5 --app web && python ops/bridge_dash.py --hours 6", V(
            "bridge canary 5% web, 6h: bridged sessions 14,802; failures 9 (0.06%), all expired legacy rows; added latency p50 31ms p99 180ms; logouts attributable 0\n\nminute  bridged  failed  p99",
            "{t}  {b}  0  {p}", t=at("2026-11-18", 9, 0, 60000), b=(20, 70), p=(90, 260))),
        B("grep 'bridge_failed' logs/edge-2026-11-18.log", V(
            "9 failures: legacy session expired between read and exchange; users saw normal login page\n\nedge log",
            "{t} edge bridge ok user=u_{hex} ms={ms}", t=at("2026-11-18", 9, 0, 3000), ms=(18, 170))))

    s.t("Go to 100% for web and mobile.",
        "Both are fully on the bridge. One thing to watch: refresh reuse detection fired for some mobile users who have flaky connections.",
        B("flagctl set auth.bridge --percent 100 --app web,mobile-bff && python ops/bridge_dash.py --hours 48", V(
            "48h at 100%: bridged 512,906 sessions; failures 0.05%; refresh peak 262 rps (limit 300); reuse_detected 342 events, 318 on mobile app 4.12 on cellular\n\nhour  bridged  refresh_peak",
            "2026-11-{d}T{h:02d}  {b}  {p}", d=(20, 21), h=(0, 23), b=(2000, 30000), p=(60, 262))),
        B("python ops/reuse_analysis.py --event refresh_reuse --days 2", V(
            "reuse events: median gap between the two uses 14s (grace is 10s); 96% same IP prefix and device id => retry, not theft\n\nuser  gap_s  same_device",
            "u_{hex}  {g}  {s}", g=(11, 29), s=["yes"] * 20 + ["no"])))

    s.t("Raise the grace window then.",
        "With a thirty second grace the false reuse events stopped. Detection still revokes a token family when it comes from another device.",
        R("idp/tenant.prod.yaml",
          "access_token_ttl: {web: 30m, mobile: 30m, admin: 15m, support-console: 15m}\nrefresh_token:\n  rotation: true\n  reuse_detection: true\n  reuse_grace_seconds: 30\n  idle_timeout: 30d\n  absolute_timeout: 90d\n"),
        B("python ops/reuse_analysis.py --event refresh_reuse --since 2026-11-23", V(
            "after grace=30s (3 days): reuse events 11, of which 2 from a different device (families revoked, users notified)\n\nuser  gap_s  same_device  action",
            "u_{hex}  {g}  yes  none", g=(31, 95))))

    s.t("Where's the SHA-1 cleanup?",
        "Lazy migration has moved many of them. The rest will get a reset email at cutover and their old hashes deleted.",
        B("psql \"$AUTH_RO\" -f audit/sha1_remaining.sql", V(
            "sha1 accounts: 61,207 at start; migrated by lazy login 2,918; still pending 58,289, of which active in last 12 months 1,026\nplan: reset email to 1,026; delete all sha1 hashes at cutover\n\nuser_id  last_login",
            "u_{hex}  202{y}-{m:02d}-{d:02d}", y=(1, 5), m=(1, 12), d=(1, 28))),
        B("python migrate/send_resets.py --segment sha1_active --dry-run", V(
            "dry run: 1,026 recipients, 17 hard-bounced addresses, scheduled send 2026-12-01 09:00 in batches of 200\n\nrecipient  batch",
            "e_{hex}  {b}", b=(1, 6))))

    s.t("Final cutover checklist, then decommission the old login.",
        "Legacy login is disabled and the cookie bridge stays for thirty more days, as designed. All checks passed.",
        B("python ops/cutover_check.py", V(
            "cutover 2026-12-08T07:00Z: legacy /login returns 410; new logins 100% provider; bridged remaining sessions 212,400; static partner tokens still active 19; MFA enrolled admin 46/46, support 23/23\n\ncheck  status  detail",
            "{c}-{i}  PASS  {d}", c=["login", "logout", "refresh", "mfa", "audit", "partner"], d=["200 as expected", "redirect ok", "claims ok", "log line present"])),
        B("python ops/support_volume.py --tag login --weeks 6", V(
            "login tickets per week: baseline 41; cutover week 63; prior forced logout (2025) peaked at 900\n\nticket  opened  category",
            "T-{n2}  2026-{m:02d}-{d:02d}  {c}", n2=(60000, 69999), m=[11, 12], d=(1, 28), c=["password reset", "mfa setup", "email not found", "locked out", "sso redirect"])))


    s.t("Add the per-account rate limit security asked for.",
        "The provider's per-account protection is enabled, with a notice email on lockout.",
        B("idpctl protection set --brute-force 10 --lockout 15m --notify && idpctl protection show", V(
            "brute_force: max_attempts=10 lockout=15m notify=email; breached_password=block; ip_throttle=100/day per ip\n\nrecent blocks",
            "{t} account=u_{hex} reason={r}", t=at("2026-11-26", 0, 0, 600000), r=["brute_force", "breached_password", "ip_throttle"])),
        B("python ops/login_failures.py --days 7", V(
            "7 days after: failed logins 141,220; lockouts 912; support tickets about lockout 6\n\nday failures lockouts",
            "2026-11-{d} {f} {l}", d=(26, 30), f=(12000, 31000), l=(60, 220))))

    s.t("Cookie flags: check what the browser actually gets.",
        "The new cookies carry the secure attributes and nothing sensitive is in local storage any more.",
        B("curl -sI https://app.example.test/callback | grep -i set-cookie; npx playwright test cookies.spec.ts", V(
            "set-cookie: __Host-session=...; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=1800\nset-cookie: __Host-refresh=...; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=2592000\n12 passed\n\nchecks",
            "cookies.spec.ts {b} {k} ok {ms}ms", b=["chromium", "webkit", "firefox"], k=["flags", "expiry", "cross-site", "logout"], ms=(120, 2400))),
        G("partner_preview_token|localStorage", "apps/web/src", V(
            "apps/web/src/api/client.ts: no token reads remain\nnon-sensitive uses",
            "apps/web/src/{d}/{f}{i}.ts:{ln}:  localStorage.getItem('{k}')", d=["features", "hooks"], f=["Prefs", "Theme"], ln=(5, 200), k=["theme", "columns", "locale"])))

    s.t("The old mobile versions: what did we end up doing?",
        "They get an upgrade prompt, and the devices stuck on the old operating system use the web app. The password grant was not needed.",
        B("python audit/app_versions.py --since 2026-11-01", V(
            "4.x users: 8,812 -> 1,402; of those on iOS 14: 1,050; direct POST /login from apps last 7d: 310\n\nversion users day",
            "{v} {u} 2026-11-{d:02d}", v=["4.6", "4.8", "5.4"], u=(10, 3000), d=(1, 30))),
        R("apps/mobile/min_version.yaml",
          "ios: {minimum: \"5.0\", message: \"Please update to keep signing in\", os14_fallback_url: \"https://app.example.test\"}\nandroid: {minimum: \"5.0\"}\nenforce_after: 2026-12-01\n"))

    s.t("Secret rotation for partners, as security asked.",
        "Client secrets now expire on a schedule with two overlapping secrets allowed, and partners get reminders.",
        B("python migrate/partners.py rotation --set 180d --overlap 14d", V(
            "policy applied to 88 clients; first expiry 2027-04-19; reminders at 30, 14 and 3 days\n\nclient created expires",
            "partner-{p:03d} 2026-{m}-{d:02d} 2027-0{m2}-{d:02d}", p=(1, 160), m=[10, 11], m2=(4, 5), d=(1, 28))),
        B("python migrate/partners.py adoption", V(
            "81 of 88 partners fully switched; 7 still on static tokens (19 tokens), contacted 3 times\n\npartner static_calls_7d",
            "partner-{p:03d} {c}", p=(1, 160), c=(0, 4000))))

    s.t("After cutover, any auth-related latency change?",
        "Request latency is slightly lower because token validation is local instead of a database read.",
        B("python ops/latency_compare.py --route-prefix /api --before 2026-11-01 --after 2026-12-09", V(
            "p50 42ms -> 39ms; p95 188ms -> 171ms; session-table qps 3,020 -> 140\n\nroute p95_before p95_after",
            "/api/{a}/{b}_{i} {x} {y}", a=["v1", "internal"], b=["orders", "profile", "reports", "users"], x=(40, 420), y=(38, 390))),
        B("python audit/token_load.py --actual --days 7", V(
            "actual refresh load: peak 241 rps (projection 228), average 91; limit 300 never exceeded\n\nhour avg peak",
            "2026-12-{d:02d}T{h:02d} {a} {p}", d=(9, 15), h=(0, 23), a=(10, 140), p=(30, 241))))


    s.t("Delete what's left of the legacy auth code.",
        "The old login, reset and session creation code is gone, along with the tables after a final backup.",
        B("git diff --stat && pytest -q", V(
            "38 files changed, 112 insertions(+), 3,904 deletions(-); 2,214 passed\n\nfiles",
            " services/{a}/{f}_{i}.py | {c} ----", a=APPS, f=["auth", "session", "reset", "middleware"], c=(4, 220))),
        B("psql \"$AUTH_PRIMARY\" -f migrations/drop_legacy_auth.sql", V(
            "backup auth-final-2027-01-08 (2.1 GB) verified; dropped sessions, reset_tokens; users.hash column dropped\n\nrow counts before drop",
            "{t} batch={i} rows={r}", t=["sessions", "reset_tokens"], r=(1000, 90000))))

    s.t("Update the incident runbook for login problems.",
        "The runbook now starts from the provider status and the edge validation errors.",
        R("docs/runbooks/login.md",
          "1. Check provider status page and token endpoint latency.\n2. Edge 401 spike: check JWKS cache age (alert at 12h).\n3. Lockout spike: idpctl protection show; look for stuffing.\n4. Partner errors: check client secret expiry dates.\n"),
        B("python ops/alerts_auth.py --apply && python ops/alerts_auth.py --list", V(
            "alerts: jwks_cache_age>12h, token_endpoint_p95>800ms, lockouts_per_hour>50, client_secret_expiry<14d\n\nbacktest firings",
            "{t} {a}", t=at("2026-12-09", 0, 0, 3600000), a=["none"])))

    s.t("Last thing: the security team wants the evidence that no static tokens remain.",
        "The sunset date passed and the remaining tokens are revoked. I exported the audit log showing it.",
        B("python migrate/partners.py revoke --static --confirm && python migrate/partners.py audit", V(
            "revoked 19 static tokens (7 partners) 2027-02-15T00:00Z; static tokens active: 0; 401s from revoked tokens first 24h: 2,204 from 3 partners\n\nrevocations",
            "pt_{hex} partner-{p:03d} revoked", p=(1, 160))))


# Sessions were completed and hashed here; the questions were written afterwards.
FROZEN = "def1d6a58de3acde502bf26bda0822e5876ed5e8f5146be6f3cc4687b073ae46"


def DRAW(n0, n1):
    """A seeded permutation of the tool outputs (flat call index) of each half."""
    r = random.Random("draw-authmig")
    return [r.sample(range(n0), n0), r.sample(range(n1), n1)]


# (half, draw position, reason) for drawn outputs passed over.
SKIPPED = []

def questions(q):
    q.detail(0, 0, "What was the login rate limit in the old system: how many requests, and over what window?",
        chk("The legacy login allowed 30 requests per IP address.", r"(?<![\d.,])30\s*(requests|req\b|attempts|login|per|/)", r"requests\W{0,20}30(?!\d|[.,]\d)"),
        chk("The legacy rate limit window was 60 seconds.", r"(?<![\d.])60[\s-]*(s\b|sec)", r"(per|/|a|one|1)\s*min(ute)?\b", r"window\w*\W{0,20}60(?!\d)"))
    q.detail(0, 1, "Among the full-scope partner tokens, how many ever call write endpoints and how many touch the users endpoint?",
        chk("Only 3 of the full-scope partner tokens ever call write endpoints.", r"(?<![\d.,])(3|three)\s+(\w+\s+){0,4}write", r"write\w*[^\n\d]{0,40}(?<![\d.])(3|three)(?!\d|\.\d)", r"only (3|three)\b"),
        chk("2 of the full-scope partner tokens call /v1/users.", r"(?<![\d.,/v])(2|two)\s+(\w+\s+){0,3}(/v1/)?users", r"users\W{0,30}(2|two)(?!\d|\.\d)", r"(?<![\d.,])(2|two)\s+(\w+\s+){0,2}(call|touch|hit|read)"))
    q.work(0, 2, [(0, 21), (0, 18)], "Write the current-state security baseline for the review: failed logins over the last 90 days, the date of the biggest stuffing wave, its attempt and source IP counts, confirmed compromised accounts, and how many password reset tokens are outstanding.",
        chk("There were 2,104,882 failed logins over 90 days.", val("2,104,882"), r"(?<![\d.])2\.1\d?\s*(m\b|million)"),
        chk("The largest credential stuffing wave was on 2026-08-14.", r"2026-08-14", r"\b(Aug(ust)?\.?\s+14|14(th)?\s+(of\s+)?Aug(ust)?)\b"),
        chk("The largest wave had 311,000 attempts.", val("311,000"), r"(?<![\d.])311\s*k\b"),
        chk("The largest wave came from 4,200 IP addresses.", val("4,200"), r"(?<![\d.])4\.2\s*k\b"),
        chk("23 accounts were confirmed compromised.", r"(?<![\d.,])23(?![\d%]|[.,]\d)"),
        chk("18,204 password reset tokens were outstanding.", val("18,204")))
    q.detail(1, 0, "What lifetime and scope do impersonation tokens get now?",
        chk("Impersonation tokens live for 20 minutes.", r"(?<![\d.])20[\s-]*(m\b|min)", r"(?<![\d.,])1,?200\s*s", r"ttl\W{0,10}20m"),
        chk("Impersonation tokens have the scope support:read.", r"support:read"))
    q.detail(1, 1, "Which environment variable does the lazy-migration hook get its database connection string from?",
        chk("The hook reads its database connection string from LEGACY_DSN.", r"\bLEGACY_DSN\b"))
    q.work(1, 2, [(1, 11), (1, 13)], "Write the change record for the bridge rollout: sessions bridged in the 5% canary, its failure count and failure rate, added latency at p50 and p99, and how many sessions were bridged in the first 48 hours at 100%.",
        chk("The 5% canary bridged 14,802 sessions.", val("14,802"), r"(?<![\d.])14\.8\s*k\b"),
        chk("The canary had 9 bridge failures.", r"(?<![\d.,])(9|nine)\s+(\w+\s+)?fail", r"fail\w*[^\n\d]{0,40}(?<![\d.])(9|nine)(?!\d|\.\d)"),
        chk("The canary failure rate was 0.06%.", r"(?<![\d.])0?\.06\s*%"),
        chk("The bridge added 31 ms latency at p50.", r"(?<![\d.])31\s*(ms\b|\|)", r"p50\W{0,30}31(?!\d|\.\d)"),
        chk("The bridge added 180 ms latency at p99.", r"(?<![\d.])180\s*(ms\b|\|)", r"p99\W{0,30}180(?!\d|\.\d)"),
        chk("512,906 sessions were bridged in the first 48 hours at 100%.", val("512,906"), r"(?<![\d.])51[23]\s*k\b"))
    q.stated("What was my hard rule about the cutover for people who are already signed in?", [(0, 4)],
        chk("Nobody may be logged out by the cutover, because the last session invalidation buried support for a week.", r"(no\s?one|nobody|no user\w*|not)\b[^.]{0,40}log\w*[\s-]?(ged )?out", r"no forced log\s?out"))
    q.stated("How did we decide support impersonation should work, and why not keep the old way?", [(1, 2)],
        chk("Impersonation uses the provider's token exchange with an actor claim; no side door writing sessions is kept because auditors flagged it.", r"token.exchange", r"actor claim", r"audit"))
    q.absent("How many users have enrolled a passkey so far?")


def build():
    return make(globals()).build()
