"""Month-end reconciliation of invoices, ledger and payment processor."""
import random

from ._common2 import B, G, R, V, at, chk, make, val

SID, TITLE, SEED = "billing", "Invoicing and ledger reconciliation at month close", 103

PLANS = ["starter", "team", "business", "scale"]
CUR = ["EUR", "USD", "GBP", "CHF"]


def session(s):
    s.t("Finance says September doesn't close: the ledger and the payment processor disagree. Can you find out by how much and where?",
        "The gap is 18,442.17 EUR, with the ledger higher than what the processor settled. It is spread over several hundred invoices, so it is not a single bad entry.",
        B("python recon/run.py --month 2026-09", V(
            "reconciliation 2026-09 (all amounts EUR at booking rate)\nledger_revenue=1,204,889.40   processor_settled=1,186,447.23   difference=18,442.17\nmatched=9,814  amount_mismatch=388  missing_in_processor=61  missing_in_ledger=7\n\nunmatched items",
            "inv_{hex}  {cls:<22} ledger={a:>9.2f} processor={b:>9.2f} {cur}", cls=["amount_mismatch"] * 6 + ["missing_in_processor", "missing_in_ledger"], a=(9.0, 900.0), b=(9.0, 900.0), cur=CUR)),
        B("psql \"$BILLING_RO\" -f recon/sql/gap_by_type.sql", V(
            "gap decomposition by invoice type\nproration 7,918.55 | fx 5,120.08 | duplicate_credit 3,344.00 | tax_rounding 212.64 | unexplained 1,846.90\n\ninvoice        type         delta_eur  plan       customer",
            "inv_{hex}  {ty:<12} {d:>8.2f}  {p:<9} cus_{c:05d}", ty=["proration", "proration", "fx", "duplicate_credit", "tax_rounding", "unexplained"], d=(0.01, 96.0), p=PLANS, c=(100, 9000))))

    s.t("Proration is the biggest bucket. Show me a concrete case.",
        "For upgrades mid-cycle the invoice charges the new plan from the start of the day, while the processor prorates to the second. The sample account differs by 3.87 EUR.",
        B("python recon/explain.py inv_7f21c9aa", V(
            "inv_7f21c9aa  cus_04411  upgrade team -> business on 2026-09-17T15:42:08Z\nour line:        business 14 days  = 130.67   credit team 14 days = -46.67   net 84.00\nprocessor line:  business 13.35 days = 124.59  credit team = -44.46   net 80.13\ndifference 3.87 EUR\n\naccount event history",
            "{t} {e} plan={p} seats={s}", t=at("2026-09-01", 0, 0, 5400000), e=["invoice.created", "seat.added", "seat.removed", "payment.succeeded", "plan.viewed", "usage.reported"], p=PLANS, s=(3, 40))),
        R("billing/proration.py",
          "from datetime import datetime\nfrom decimal import Decimal, ROUND_HALF_UP\n\ndef prorate(plan_price: Decimal, change_at: datetime, period_start, period_end) -> Decimal:\n    total_days = (period_end.date() - period_start.date()).days\n    # charges the whole day of the change\n    remaining = (period_end.date() - change_at.date()).days + 1\n    return (plan_price * remaining / total_days).quantize(Decimal(\"0.01\"), ROUND_HALF_UP)\n"),
        B("psql \"$BILLING_RO\" -c \"select change_hour, count(*), sum(delta) from proration_deltas('2026-09') group by 1 order by 1\"", V(
            "508 proration events in September; 341 produced a mismatch; average delta grows with hour of day: 00-06h 1.92, 18-24h 41.30\n\nevent  hour_utc  plan_from  plan_to  delta_eur",
            "ev_{hex}  {h:>2}  {a:<8} {b:<8} {d:>7.2f}", h=(0, 23), a=PLANS, b=PLANS, d=(0.2, 74.0))))

    s.t("So which is right, ours or the processor's?",
        "The contract language says charges are prorated by time used, so the processor is right and we overbill slightly. That has a customer-facing side.",
        G("prorat", "legal/ docs/", V(
            "legal/terms_v7.md:118: Upgrades are charged pro rata for the time remaining in the billing period, measured to the second.\ndocs/billing.md:44: proration is day based (outdated since terms v7, effective 2026-03-01)\nother mentions",
            "docs/{area}/{f}_{i}.md:{ln}: see proration rules for {p} plan", area=["help", "sales", "support"], f=["upgrade", "downgrade", "seats", "faq"], ln=(3, 160), p=PLANS)),
        B("psql \"$BILLING_RO\" -f recon/sql/overbilled_since_terms.sql", V(
            "overbilled since 2026-03-01: customers=1,207  invoices=2,066  total=41,803.22 EUR  largest single customer=612.40 EUR\n\ncustomer   invoices  overbilled_eur  first_month",
            "cus_{c:05d}  {n2:>8}  {a:>13.2f}  2026-{m:02d}", c=(100, 9000), n2=(1, 6), a=(0.4, 180.0), m=(3, 9))))

    s.t("Rule for this whole exercise: never edit or delete a posted ledger entry. Corrections are new entries that reference the original, or the auditors will reject the books.",
        "Understood, the ledger stays append only and every correction will be a new entry pointing at the one it corrects.",
        R("billing/ledger.py",
          "class Ledger:\n    def post(self, entry: Entry) -> str:\n        if entry.period_locked():\n            raise PeriodClosed(entry.period)\n        return self.db.insert(\"ledger_entries\", entry.row())\n\n    def reverse(self, entry_id: str, reason: str) -> str:\n        original = self.get(entry_id)\n        return self.post(original.negated(reverses=entry_id, reason=reason))\n\n    # update() intentionally not implemented\n"),
        B("psql \"$BILLING_RO\" -c '\\d ledger_entries' -c \"select source, count(*), sum(amount_eur) from ledger_entries where period='2026-09' group by 1\"", V(
            "trigger ledger_no_update: BEFORE UPDATE OR DELETE raise exception\nperiod 2026-09 status=open  entries=24,118\nsource            count      sum_eur\ninvoice           10,270   1,221,314.90\ncredit_note          402     -16,425.50\nfx_revaluation     1,884           0.00\n\nrecent entries",
            "le_{hex}  {src:<14} {a:>9.2f}  inv_{inv}", src=["invoice", "invoice", "credit_note", "fx_revaluation"], a=(-90.0, 900.0), inv=lambda r, i: "%08x" % r.randrange(16 ** 8))))

    s.t("Now the FX bucket.",
        "We convert at the invoice date rate but the processor converts at capture, and capture can be days later for bank debits. The GBP invoices contribute most of it.",
        B("python recon/fx.py --month 2026-09", V(
            "fx delta by currency (EUR): GBP 3,011.44  USD 1,702.19  CHF 406.45  total 5,120.08\nmedian days invoice->capture: card 0, sepa_debit 4, bacs_debit 6; max 19\n\ninvoice        cur  amount     rate_booked  rate_captured  days  delta_eur",
            "inv_{hex}  {c}  {a:>9.2f}  {r1:.5f}      {r2:.5f}   {d:>4}  {dd:>7.2f}", c=["GBP", "GBP", "USD", "CHF"], a=(20.0, 2400.0), r1=(0.93, 1.19), r2=(0.93, 1.19), d=(0, 19), dd=(-6.0, 21.0))),
        R("config/accounting.yaml",
          "base_currency: EUR\nrate_source: ecb_daily\nbooking_rate: invoice_date\nrevaluation:\n  enabled: true\n  account_gain: \"7650\"\n  account_loss: \"6650\"\n  post_on: capture      # not wired for debit methods\ntolerance:\n  per_invoice_eur: 0.02\n  per_month_eur: 50\n"),
        G("post_on|revaluation", "billing/", V(
            "billing/fx.py:31:    if payment.method == \"card\" and cfg.revaluation.post_on == \"capture\":\nbilling/fx.py:32:        post_revaluation(payment)\nother references",
            "billing/{f}.py:{ln}:    {code}", f=["webhooks", "reports", "exports", "fx"], ln=(10, 260), code=["rates.get(day, currency)", "entry.account = cfg.revaluation.account_gain", "amount_eur = convert(amount, currency, invoice.date)", "# revaluation handled upstream"])))

    s.t("Duplicate credits sound bad. What happened?",
        "The processor redelivered refund webhooks during their incident on the 11th and we booked some credit notes twice. There are 38 duplicated pairs.",
        B("psql \"$BILLING_RO\" -f recon/sql/duplicate_credits.sql", V(
            "duplicate credit notes: 38 pairs, 3,344.00 EUR, all created 2026-09-11 between 13:02 and 13:49 UTC\n\ncredit_note  original_cn  refund_id        amount  created_at",
            "cn_{hex}  cn_{o}  re_{rf}  {a:>6.2f}  2026-09-11 13:{m:02d}:{sec:02d}", o=lambda r, i: "%08x" % r.randrange(16 ** 8), rf=lambda r, i: "%010x" % r.randrange(16 ** 10), a=(12.0, 240.0), m=(2, 49), sec=(0, 59))),
        B("grep 'evt_' logs/webhooks-2026-09-11.log | grep refund", V(
            "processor redelivery window: 96 events delivered more than once; handler dedupe keyed on delivery_id (changes per attempt) instead of event_id\n\nlog",
            "{t} webhook refund.updated event_id=evt_{ev:04d} delivery_id=dlv_{hex} attempt={at_} -> {res}", t=at("2026-09-11", 13, 2, 8000), ev=(1, 420), at_=(1, 4), res=["credit_note created", "credit_note created", "ignored (duplicate delivery)"])),
        R("billing/webhooks.py",
          "def handle(event: dict, delivery_id: str):\n    if seen.exists(delivery_id):\n        return 200\n    seen.add(delivery_id, ttl=3600)\n    if event[\"type\"] == \"refund.updated\" and event[\"data\"][\"status\"] == \"succeeded\":\n        credit_notes.create(invoice_for(event), amount=event[\"data\"][\"amount\"])\n    return 200\n"))

    s.t("The unexplained part is what bothers me. Dig into it.",
        "Most of it is a group of invoices for one reseller billed in CHF with a manual discount that only exists on our side. A smaller residue is payments captured just after midnight on the 1st of October.",
        B("python recon/cluster.py --bucket unexplained", V(
            "clusters in unexplained (1,846.90 EUR)\nreseller cus_00882 manual discount: 14 invoices 1,388.00\ncaptured 2026-10-01 00:00-01:59 (period boundary): 23 invoices 431.55\nsingletons: 9 invoices 27.35\n\ninvoice       cluster   delta_eur  captured_at",
            "inv_{hex}  {cl:<9} {d:>8.2f}  2026-{when}", cl=["reseller", "boundary", "boundary", "single"], d=(0.05, 140.0), when=lambda r, i: "10-01T0%d:%02d" % (r.randrange(2), r.randrange(60)))),
        B("psql \"$CRM_RO\" -c \"select * from reseller_agreements where customer_id='cus_00882'\"", V(
            "agreement RA-2041: discount 12% on all seats, signed 2026-06-30, entered in billing as manual line, not as processor coupon\n\nchange log",
            "{t} agreement field={f} by role={r}", t=at("2026-06-30", 9, 0, 90000000), f=["seats", "contact", "address", "notes", "po_number"], r=["sales-ops", "finance", "account-manager"])))

    s.t("And tax rounding?",
        "We round VAT per line while the processor rounds on the invoice total. It is only a cent or two each, but it breaks exact matching.",
        B("python recon/tax.py --month 2026-09", V(
            "invoices with per-line vs total rounding difference: 9,006 lines checked, 3,120 invoices differ, max 0.07 EUR, sum 212.64 EUR\nby country: DE 61.20, FR 48.11, NL 30.02, other 73.31\n\ninvoice       lines  vat_per_line  vat_on_total  diff",
            "inv_{hex}  {l:>5}  {a:>12.2f}  {b:>12.2f}  {d:+.2f}", l=(2, 24), a=(1.0, 180.0), b=(1.0, 180.0), d=(-0.04, 0.05))),
        R("billing/tax.py",
          "def vat(lines, rate):\n    # rounds each line, then sums\n    return sum((l.net * rate).quantize(CENT, ROUND_HALF_UP) for l in lines)\n"))

    s.t("Summarise the fix plan and what needs finance's sign-off.",
        "Code fixes for proration, webhook dedupe and tax rounding, correcting entries for the duplicates, and FX revaluation postings. The customer refunds for overbilling need finance to approve.",
        B("python recon/plan.py --month 2026-09 --dry-run", V(
            "proposed September corrections (dry run)\nreversals for duplicate credit notes: 38 entries  +3,344.00\nfx revaluation postings (debit methods): 611 entries  -5,120.08\nreseller discount credit: 14 entries  -1,388.00\nperiod boundary reclass to 2026-10: 23 entries  -431.55\nremaining difference after corrections: within tolerance? NO (proration and tax need credit notes)\n\nentry preview",
            "draft {i:04d} {k:<14} {a:>9.2f} reverses=le_{hex}", k=["dup_reversal", "fx_reval", "fx_reval", "discount", "reclass"], a=(-90.0, 90.0))),
        B("cat finance/close_calendar.csv", V(
            "close calendar: September books lock 2026-10-09 17:00 CET; VAT return due 2026-10-20\n\ndate,task,owner_role",
            "2026-{m:02d}-{d:02d},{task},{o}", m=[10, 11, 12], d=(1, 28), task=["bank recon", "accruals", "intercompany", "payroll journal", "vat prep", "flux review"], o=["controller", "ap", "ar", "tax"])))

    s.t("Finance decided: we refund the overbilled customers as credit on their next invoice, not cash back to card. Card refunds would cost fees and half those cards have rotated.",
        "Noted, the overbilling will go back as account credit on the next invoice. I will prepare the list for review before anything is issued.",
        B("python recon/credit_preview.py --since 2026-03-01", V(
            "credit preview: 1,207 customers, total 41,803.22 EUR; 44 churned customers (1,906.18 EUR) cannot receive credit and need a manual path\n\ncustomer   status   next_invoice  credit_eur",
            "cus_{c:05d}  {st:<7}  2026-10-{d:02d}    {a:>8.2f}", c=(100, 9000), st=["active"] * 12 + ["churned"], d=(1, 31), a=(0.4, 180.0))))


    s.t("Is August clean, or have we been closing on top of this for months?",
        "August closed with a smaller gap that was written off as FX. The same proration and tax patterns are in it, so this is not new in September.",
        B("python recon/run.py --month 2026-08 && cat finance/close_2026-08.md", V(
            "reconciliation 2026-08: difference=11,208.66 EUR; close note: 'FX difference, booked to 6650' (11,208.66)\nof which by current classifier: proration 6,402.10 | fx 3,911.40 | tax_rounding 198.37 | unexplained 696.79\n\nitems",
            "inv_{hex} {c} delta={d:.2f}", c=["proration"] * 4 + ["fx", "tax_rounding"], d=(0.01, 92.0))),
        B("psql \"$BILLING_RO\" -c \"select period, status, sum(amount_eur) from ledger_entries where account='6650' group by 1,2 order by 1\"", V(
            "account 6650 by period (locked months): 2026-03 4,812.20 | 2026-04 6,117.95 | 2026-05 7,004.10 | 2026-06 8,441.33 | 2026-07 9,870.41 | 2026-08 11,208.66\n\nentry detail",
            "le_{hex} 2026-{m:02d} {a:.2f} memo={why}", m=(3, 8), a=(5.0, 900.0), why=["fx diff", "recon plug", "rounding", "fx diff"])))

    s.t("Who has been booking those plug entries?",
        "They come from the month-end script, which books whatever is left into the FX loss account without a threshold. That is why nobody saw the gap growing.",
        R("finance/scripts/month_end.py",
          "def close(period):\n    diff = reconcile(period).difference\n    if diff != 0:\n        # whatever is left is FX\n        ledger.post(Entry(period=period, account=\"6650\", amount=-diff, memo=\"recon plug\"))\n    lock(period)\n"),
        B("git log --format='%h %ad %s' --date=short -- finance/scripts/month_end.py billing/proration.py", V(
            "d41e7a0 2026-02-27 month_end: auto-book residual to 6650\n9a1c3bd 2026-03-01 terms v7 published (no change to proration.py)\n\nhistory",
            "{hex} 202{y}-{m:02d}-{d:02d} {msg}", y=(4, 5), m=(1, 12), d=(1, 28), msg=["adjust proration tests", "add plan", "rename field", "currency formatting", "export tweak"])))

    s.t("Add it to the plan: the plug goes. Which customers were hit hardest by the overbilling?",
        "A handful of large accounts that change seats often carry a disproportionate share. They deserve a personal note rather than the bulk email.",
        B("psql \"$BILLING_RO\" -f recon/sql/overbilled_top.sql", V(
            "top accounts since 2026-03-01: cus_00417 612.40 | cus_02201 588.15 | cus_00091 511.02 | cus_05530 402.77; top 20 = 11.3% of total\n\ncustomer plan seat_changes overbilled",
            "cus_{c:05d} {p} {n2} {a:.2f}", c=(100, 9000), p=PLANS, n2=(1, 90), a=(40.0, 400.0))),
        B("psql \"$CRM_RO\" -c \"select customer_id, owner_role, renewal_date, health from accounts where customer_id in (...)\"", V(
            "of the top 20: 4 renew before 2027-01-01, 2 marked at-risk (cus_02201, cus_05530)\n\ncustomer owner renewal health",
            "cus_{c:05d} {o} 2027-{m:02d}-{d:02d} {h}", c=(100, 9000), o=["account-manager", "csm", "sales"], m=(1, 12), d=(1, 28), h=["good", "good", "neutral"])))

    s.t("Do any invoices in the gap have open disputes? I don't want to credit something that's being charged back.",
        "A few do. I will exclude disputed invoices from any credit until the dispute is resolved.",
        B("processor disputes list --status open,under_review --since 2026-03-01", V(
            "open disputes: 14 totalling 6,220.00 EUR; 3 of them on overbilled invoices\n\ndispute invoice amount status reason",
            "dp_{hex} inv_{hex} {a:.2f} {s} {r}", a=(20.0, 900.0), s=["open", "under_review", "won", "lost"], r=["duplicate", "not_recognized", "product", "fraudulent"])),
        B("psql \"$BILLING_RO\" -f recon/sql/disputed_overbilled.sql", V(
            "disputed and overbilled: inv_3c9e11a0 (cus_00733, 41.20), inv_88b0f2d1 (cus_01944, 12.75), inv_a02c7e94 (cus_06012, 88.00)\n\nnear matches by customer",
            "cus_{c:05d} inv_{hex} {a:.2f} disputed=no", c=(100, 9000), a=(1.0, 300.0))))

    s.t("Anything wrong with seat counts themselves? If seats are off, proration math is moot.",
        "Seat counts agree with the product database almost everywhere. A small number differ because deactivations arrive after the invoice is cut.",
        B("python recon/seats.py --month 2026-09", V(
            "accounts checked 9,012; seat mismatch 47 (0.52%); cause: deactivation event lag, median 3h10m\n\ncustomer billed actual lag_min",
            "cus_{c:05d} {b} {a} {l}", c=(100, 9000), b=(3, 200), a=(3, 200), l=(30, 900))),
        R("billing/seats.py",
          "def seats_for_invoice(account, cutoff):\n    # reads the last snapshot, not the event stream\n    return SeatSnapshot.latest(account.id, before=cutoff).count\n# snapshots are written every 6 hours by jobs/seat_snapshot.py\n"))

    s.t("How long does the recon itself take? Finance says it runs for an hour.",
        "Most of the time is one unindexed join on the processor export. That is easy to fix and will matter if we run it daily.",
        B("python -X importtime recon/run.py --month 2026-09 --profile", V(
            "total 58m12s: load_processor_export 3m01s | match 52m40s | classify 2m31s\n\nprofile",
            "{ms:>9} ms  recon/{f}.py:{ln}({fn})", ms=(2, 90000), f=["match", "load", "classify", "report"], ln=(10, 300), fn=["join_rows", "parse_line", "lookup_invoice", "to_eur"])),
        B("psql \"$BILLING_RO\" -c 'explain analyze select * from processor_lines p join invoices i on i.external_ref = p.invoice_ref where p.period = $$2026-09$$'", V(
            "Nested Loop (actual time=0.8..3120441.2 rows=10210)\n  Seq Scan on invoices (no index on external_ref) loops=10270\nExecution Time: 3120912 ms\n\nworker timings",
            "worker {n2}: rows={r} buffers_hit={h}", n2=(0, 4), r=(100, 2600), h=(1000, 900000))))

    s.t("Add the index while you're at it, on the replica first.",
        "With the index the matching step drops to under a minute on the replica.",
        B("psql \"$BILLING_REPLICA_COPY\" -c 'create index concurrently invoices_external_ref_idx on invoices(external_ref)' && python recon/run.py --month 2026-09 --db copy --profile", V(
            "index built 41 s, 96 MB; recon total 6m04s: load 2m58s | match 48 s | classify 2m18s\n\nstep log",
            "{t} step={s} rows={r}", t=at("2026-10-05", 16, 0, 1500), s=["load", "match", "classify"], r=(100, 1000))),
        R("migrations/0208_invoices_external_ref.sql",
          "-- run outside a transaction\nSET lock_timeout = '2s';\nCREATE INDEX CONCURRENTLY IF NOT EXISTS invoices_external_ref_idx ON invoices (external_ref);\n"))


    s.t("Before we change code, is there a test environment with September's data?",
        "I restored a copy of the billing database into staging and confirmed it reproduces the same difference.",
        B("./ops/restore.sh billing 2026-10-01 staging && python recon/run.py --month 2026-09 --db staging", V(
            "restored snapshot 2026-10-01T00:00Z (41 GB) in 18m; staging difference=18,442.17 (same as production)\n\nrestore log",
            "{t} restoring table {tb} rows={r}", t=at("2026-10-05", 17, 0, 1500), tb=["invoices", "invoice_lines", "ledger_entries", "processor_lines", "accounts", "seat_snapshots"], r=(1000, 900000))))

    s.second_half()

    s.t("Start with the proration code.",
        "Proration now works to the second, matching the processor on every upgrade I replayed from September.",
        B("git diff -- billing/proration.py && pytest tests/test_proration.py -q", V(
            "-    total_days = (period_end.date() - period_start.date()).days\n-    remaining = (period_end.date() - change_at.date()).days + 1\n+    total = Decimal((period_end - period_start).total_seconds())\n+    remaining = Decimal((period_end - change_at).total_seconds())\n34 passed in 2.81s\n\nparametrised cases",
            "tests/test_proration.py::test_case[{p}-{h:02d}h-{d}d] PASSED", p=PLANS, h=(0, 23), d=[28, 30, 31])),
        B("python recon/replay.py --events proration --month 2026-09", V(
            "replayed 508 events: 506 match processor to the cent, 2 differ by 0.01 (rounding of half cent)\n\nevent   old_net  new_net  processor_net",
            "ev_{hex}  {a:>8.2f} {b:>8.2f} {c:>8.2f}", a=(5.0, 400.0), b=(5.0, 400.0), c=(5.0, 400.0))))

    s.t("Now the webhook dedupe.",
        "Deduplication is on the event id in a database table with a unique constraint, so it survives restarts. Replaying the incident log creates no duplicates.",
        B("git diff -- billing/webhooks.py migrations/ && pytest tests/test_webhooks.py -q", V(
            "-    if seen.exists(delivery_id):\n+    if not db.insert_ignore(\"processed_events\", event_id=event[\"id\"]):\n+CREATE TABLE processed_events (event_id text PRIMARY KEY, received_at timestamptz NOT NULL DEFAULT now());\n retention: rows pruned after 45 days\n19 passed in 3.40s\n\ncases",
            "tests/test_webhooks.py::test_{k}[attempts={a}] PASSED", k=["redelivery", "concurrent", "out_of_order", "unknown_type"], a=(1, 8))),
        B("python tools/replay_webhooks.py logs/webhooks-2026-09-11.log --target staging", V(
            "replayed 1,412 deliveries: credit notes created 210, duplicates rejected 96, errors 0, p99 handler 84 ms\n\ndeliveries",
            "{t} event=evt_{ev:04d} -> {r} {ms}ms", t=at("2026-10-03", 10, 0, 120), ev=(1, 420), r=["created", "duplicate", "ignored"], ms=(4, 80))))

    s.t("Tax rounding next. Which way should we go?",
        "I changed to rounding on the invoice total, which matches the processor and is allowed in the countries we bill. I flagged it for the tax owner to confirm.",
        B("git diff -- billing/tax.py && python recon/tax.py --month 2026-09 --engine new", V(
            "-    return sum((l.net * rate).quantize(CENT, ROUND_HALF_UP) for l in lines)\n+    return (sum(l.net for l in lines) * rate).quantize(CENT, ROUND_HALF_UP)\nrecomputed September: invoices differing from processor: 3 (was 3,120), sum 0.03 EUR\n\nsample",
            "inv_{hex}  lines={l} vat_new={a:.2f} vat_processor={a:.2f} ok", l=(2, 24), a=(1.0, 180.0))))

    s.t("Post the duplicate reversals.",
        "All 38 reversals are posted as new entries referencing the originals. The duplicate bucket is now zero.",
        B("python recon/post.py --batch dup_reversal --period 2026-09", V(
            "posted 38 reversal entries, batch JB-2026-09-014, total +3,344.00 EUR, posted_by role=billing-eng approved_by role=controller at 2026-10-06T14:12:00Z\n\nentry        reverses     amount",
            "le_{hex}  le_{o}  {a:>8.2f}", o=lambda r, i: "%08x" % r.randrange(16 ** 8), a=(12.0, 240.0))))

    s.t("FX revaluation for the debit payments.",
        "The revaluation now posts on capture for every method, and I ran the September catch-up. It nets to a loss.",
        B("git diff -- billing/fx.py && python recon/post.py --batch fx_reval --period 2026-09", V(
            "-    if payment.method == \"card\" and cfg.revaluation.post_on == \"capture\":\n+    if cfg.revaluation.post_on == \"capture\":\nposted 611 entries, batch JB-2026-09-015, account 6650 debit 6,204.31, account 7650 credit 1,084.23, net loss 5,120.08\n\nentries",
            "le_{hex}  inv_{inv}  {m:<10} {a:>7.2f}  acct={ac}", inv=lambda r, i: "%08x" % r.randrange(16 ** 8), m=["sepa_debit", "bacs_debit", "sepa_debit"], a=(-6.0, 21.0), ac=["6650", "7650"])))

    s.t("And the reseller discount?",
        "I created a coupon at the processor for the agreement and posted a credit for September. Future invoices will carry it on both sides.",
        B("processor coupons create --percent 12 --customer cus_00882 && python recon/post.py --batch discount", V(
            "coupon co_RA2041 percent=12 duration=until 2027-06-30 applied to cus_00882\nposted 14 entries batch JB-2026-09-016 total -1,388.00 EUR\n\nentries",
            "le_{hex}  inv_{inv}  {a:>8.2f}  RA-2041", inv=lambda r, i: "%08x" % r.randrange(16 ** 8), a=(-140.0, -40.0))),
        B("processor invoices upcoming --customer cus_00882", V(
            "upcoming invoice 2026-11-01: 186 seats, subtotal 8,370.00, coupon -1,004.40, total 7,365.60 EUR\n\nlines",
            "seat line {i:03d}  plan=business  from=2026-10-{d:02d}  amount={a:.2f}", d=(1, 28), a=(2.0, 45.0))))

    s.t("Rerun the reconciliation.",
        "The gap dropped to the parts that need credit notes, which is expected. Everything else now matches.",
        B("python recon/run.py --month 2026-09", V(
            "reconciliation 2026-09 rerun 2026-10-07\ndifference=8,131.19 EUR   amount_mismatch=341  missing_in_processor=0  missing_in_ledger=0\nremaining: proration 7,918.55 (credit notes pending), tax_rounding 212.64 (credit notes pending)\n\nopen items",
            "inv_{hex}  {cls:<10} delta={d:>7.2f}", cls=["proration"] * 5 + ["tax"], d=(0.01, 74.0))))

    s.t("Issue the September credits so we can close.",
        "The September credit notes are issued and the difference is within tolerance. Older months are handled by the account credit on upcoming invoices.",
        B("python recon/issue_credits.py --month 2026-09 && python recon/run.py --month 2026-09", V(
            "issued 341 credit notes CN-2026-09-0001..0341 total 8,131.19 EUR\nfinal difference=0.00 EUR (tolerance 50)  status=CLOSED candidate\n\ncredit notes",
            "CN-2026-09-{n:04d}  cus_{c:05d}  {a:>7.2f}  {why}", c=(100, 9000), a=(0.01, 74.0), why=["proration correction", "vat rounding correction"])),
        B("python recon/lock.py --period 2026-09", V(
            "period 2026-09 locked 2026-10-09T13:47:00Z; trial balance debits=2,611,940.22 credits=2,611,940.22; checksum 9be41c07\n\naccount  debit  credit",
            "{acct}  {d:>12.2f}  {c:>12.2f}", acct=lambda r, i: "%04d" % (1000 + i * 13), d=(0.0, 9000.0), c=(0.0, 9000.0))))

    s.t("Now the earlier months' credits. Generate them but don't send yet.",
        "The batch is staged, not issued. The churned customers are split out for finance to handle by bank transfer.",
        B("python recon/issue_credits.py --since 2026-03-01 --until 2026-08-31 --stage", V(
            "staged 1,688 credit lines for 1,050 active customers, 31,765.85 EUR; churned: 44 customers, 1,906.18 EUR, exported to finance/churned_refunds.csv\n\nstaged",
            "stage {i:04d}  cus_{c:05d}  apply_on=2026-11-{d:02d}  {a:>7.2f}", c=(100, 9000), d=(1, 30), a=(0.4, 180.0))),
        R("emails/overbilling_credit.md",
          "Subject: A correction on your recent invoices\n\nBetween March and August 2026 some plan upgrades were charged for a full day instead of the time remaining.\nWe have added a credit of {amount} {currency} to your account. It will be applied to your next invoice automatically.\nYou do not need to do anything.\n"),
        B("python recon/check_stage.py", V(
            "validation: 0 negative amounts, 0 duplicate customer-month pairs, 3 credits above 500 EUR need second approval (largest 612.40)\n\ncustomer  months  total  currency",
            "cus_{c:05d}  {m}  {a:>7.2f}  {cur}", c=(100, 9000), m=(1, 6), a=(0.4, 400.0), cur=CUR)))

    s.t("We need to make sure October doesn't end up like this. Daily recon?",
        "I added a daily job that reconciles the previous day and alerts past a small threshold. The first runs look clean apart from one known reseller item.",
        R(".github/workflows/recon-daily.yml",
          "name: recon-daily\non:\n  schedule: [{cron: \"30 5 * * *\"}]\njobs:\n  recon:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n      - run: python recon/run.py --day yesterday --fail-over-eur 25 --notify '#finance-ops'\n"),
        B("python recon/run.py --range 2026-10-01..2026-10-07", V(
            "daily results (difference EUR): 01: 0.00  02: 0.00  03: 4.12  04: 0.00  05: 0.00  06: 0.02  07: 0.00\n10/03 item: inv_b07e11d2 reseller invoice created before coupon, 4.12\n\nmatched sample",
            "2026-10-{d:02d} inv_{hex} {a:>8.2f} matched", d=(1, 7), a=(9.0, 900.0))),
        B("pytest tests -q", V(
            "412 passed, 2 skipped in 58.91s; coverage billing/ 87.4% (was 81.9%)\n\nfile  stmts  miss  cover",
            "billing/{f}_{i}.py  {st}  {m}  {c}%", f=["invoice", "ledger", "export", "rates", "seats"], st=(20, 300), m=(0, 40), c=(70, 100))))

    s.t("Close the loop with the auditors: they'll ask for evidence of every correction.",
        "I exported each correction batch with the originals it references and the approver. The pack is in the finance folder.",
        B("python recon/audit_pack.py --period 2026-09", V(
            "audit pack 2026-09: batches JB-014 (38), JB-015 (611), JB-016 (14), JB-017 reclass (23); 341 credit notes; 1,027 rows; sha256 4d9a0c61\n\nbatch  entry  references  approver_role",
            "{b}  le_{hex}  le_{o}  {r}", b=["JB-014", "JB-015", "JB-015", "JB-016", "JB-017"], o=lambda r, i: "%08x" % r.randrange(16 ** 8), r=["controller", "finance-director"])))

    s.t("One more: does the VAT return need restating because of the rounding change?",
        "Not for September, since the credit notes fall inside the same return. Earlier months are under the threshold where an amendment is required, according to the tax note.",
        R("finance/tax_note_2026-10.md",
          "VAT note: September rounding corrections (212.64 EUR gross) are included in the September return.\nMarch-August proration credits reduce taxable base by 26,690.63 EUR net; per local rules these are declared in the period the credit is issued (November), no amendment.\nThreshold for amending a filed return: 1,000 EUR VAT per country per period.\n"),
        B("psql \"$BILLING_RO\" -f finance/vat_by_country.sql", V(
            "VAT on proration credits by country (EUR): DE 1,918.40  FR 1,203.77  NL 702.15  AT 311.09  other 935.60\n\ncountry  month  net  vat",
            "{c}  2026-{m:02d}  {n2:>9.2f}  {v:>7.2f}", c=["DE", "FR", "NL", "AT", "BE", "IE", "ES"], m=(3, 8), n2=(10.0, 2400.0), v=(2.0, 460.0))))


    s.t("Remove that plug line in the month-end script.",
        "The script now refuses to lock a period when the difference is above tolerance and reports it instead.",
        B("git diff -- finance/scripts/month_end.py && pytest tests/test_month_end.py -q", V(
            "-        ledger.post(Entry(period=period, account=\"6650\", amount=-diff, memo=\"recon plug\"))\n+    if abs(diff) > cfg.tolerance.per_month_eur:\n+        raise CloseBlocked(period, diff)\n11 passed in 1.20s\n\ncases",
            "tests/test_month_end.py::test_{k}[{d}] PASSED", k=["blocks", "allows", "reports"], d=[0, 1, 49, 50, 51, 500, 11208])),
        B("python finance/scripts/month_end.py --period 2026-10 --dry-run", V(
            "October dry run: difference 4.12 EUR, within tolerance 50, would lock\n\nopen items",
            "inv_{hex} matched {a:.2f}", a=(9.0, 900.0))))

    s.t("Does the October invoice run use the new proration?",
        "Yes, the invoice run on the first of November used it, and I spot-checked upgrades against the processor.",
        B("python recon/replay.py --events proration --month 2026-10", V(
            "October proration events 471: exact match 471, max delta 0.00\n\nevent net processor",
            "ev_{hex} {a:.2f} ok", a=(1.0, 400.0))),
        B("kubectl logs job/invoice-run-2026-11-01 | tail -n 300", V(
            "invoice run 2026-11-01: 10,388 invoices, 0 errors, total 1,231,004.18 EUR, duration 22m09s\n\nlog",
            "{t} invoice created inv_{hex} cus_{c:05d} {a:.2f}", t=at("2026-11-01", 2, 0, 130), c=(100, 9000), a=(9.0, 900.0))))

    s.t("Credits for March to August: send them.",
        "The staged credits are issued and will net off the November invoices. The disputed ones are held back.",
        B("python recon/issue_credits.py --release-stage --exclude-disputed", V(
            "released 1,685 lines (held 3 disputed: 141.95 EUR), total 31,623.90 EUR, credit batch CB-2026-11-01\n\nline",
            "CB-{n:04d} cus_{c:05d} {a:.2f} released", c=(100, 9000), a=(0.4, 180.0))),
        B("python emails/send.py --template overbilling_credit --batch CB-2026-11-01", V(
            "sent 1,046 emails, 9 bounced, 4 held for personal outreach (top accounts)\n\ndelivery",
            "e_{hex} {s}", s=["delivered"] * 30 + ["opened"] * 10 + ["bounced"])))

    s.t("And the churned customers' transfers?",
        "Finance has the file and has paid most of them. A few are missing bank details.",
        B("python finance/churned_status.py", V(
            "churned refunds: 44 customers 1,906.18 EUR; paid 36 (1,611.40); awaiting bank details 8 (294.78)\n\ncustomer amount status",
            "cus_{c:05d} {a:.2f} {s}", c=(100, 9000), a=(2.0, 180.0), s=["paid"] * 9 + ["awaiting_details"])),
        R("finance/unclaimed_policy.md",
          "Unclaimed refunds are held for 24 months on account 2480 (liability) and reported in the annual review.\nAfter three reminders at 30 day intervals no further contact is required.\n"))

    s.t("How have support and customers reacted?",
        "Very few replies, mostly asking how the amount was calculated. I added a breakdown per invoice to the help page.",
        B("python tools/tickets.py --tag billing-credit", V(
            "tickets about the credit: 63 (6.0% of emailed); 'how calculated' 41; 'want cash' 7; other 15\n\nticket date topic",
            "T-{n2} 2026-11-{d:02d} {t}", n2=(70000, 79999), d=(2, 14), t=["how calculated", "how calculated", "want cash", "thanks", "vat question"])),
        B("python recon/explain_batch.py --batch CB-2026-11-01 --publish help", V(
            "published per-invoice breakdowns for 1,046 accounts\n\naccount lines total",
            "cus_{c:05d} {l} {a:.2f}", c=(100, 9000), l=(1, 6), a=(0.4, 180.0))))


    s.t("Put the reconciliation numbers on a dashboard for finance.",
        "The dashboard shows the daily difference by bucket and the close status of each period.",
        B("python ops/dashboard_publish.py recon", V(
            "published dashboard recon-daily: panels difference_by_day, buckets, open_items, close_status; data since 2026-09-01\n\nseries",
            "2026-10-{d:02d} {b} {v:.2f}", d=(1, 31), b=["proration", "fx", "tax", "duplicate", "unexplained"], v=(0.0, 6.0))))


# Sessions were completed and hashed here; the questions were written afterwards.
FROZEN = "3ba6e93239b4e3a065f819426e1bc8706d16c6b177407659a8453546b6e0e928"


def DRAW(n0, n1):
    """A seeded permutation of the tool outputs (flat call index) of each half."""
    r = random.Random("draw-billing")
    return [r.sample(range(n0), n0), r.sample(range(n1), n1)]


# (half, draw position, reason) for drawn outputs passed over.
SKIPPED = []

def questions(q):
    q.detail(0, 0, "Looking at the closed months, how much had ended up in the FX loss account for March, and how much for August?",
        chk("Account 6650 held 4,812.20 EUR for March 2026.", r"(?<![\d.])4,?812(\.20?)?(?!\d)"),
        chk("Account 6650 held 11,208.66 EUR for August 2026.", r"(?<![\d.])11,?20[89](\.\d+)?(?!\d)"))
    q.detail(0, 1, "When we checked September's seat counts, how many accounts were mismatched and what was the median event lag behind it?",
        chk("47 accounts had a seat count mismatch in September.", r"(?<![\d.,])47\s*(\(|accounts?\b|mismatch|of\b|seat)", r"mismatch\w*\W{0,30}47(?!\d|[.,]\d)"),
        chk("The median deactivation event lag was 3h10m.", r"(?<![\d])3\s*(h|hr|hrs|hours?)[\s,]*(and\s*)?10\s*(m\b|min)", r"(?<![\d.])190\s*min", r"(?<![\d:])3:10(?!\d)"))
    q.work(0, 2, [(1, 5), (0, 12)], "Write the September ledger overview for the auditors: how many entries the period had, the invoice entry count and sum, the credit note sum, and the batch id and total of the reversals we later posted for the duplicates.",
        chk("September 2026 had 24,118 ledger entries.", val("24,118")),
        chk("September had 10,270 invoice entries.", val("10,270")),
        chk("September invoice entries summed to 1,221,314.90 EUR.", r"(?<![\d.])1,?221,?31[45](\.\d+)?(?!\d)", r"(?<![\d.])1\.22\d?\s*(m\b|million)"),
        chk("September credit notes summed to -16,425.50 EUR.", r"(?<![\d.])16,?42[56](\.\d+)?(?!\d)"),
        chk("The duplicate reversal batch is JB-2026-09-014.", r"JB-(2026-09-)?014(?!\d)"),
        chk("The duplicate reversals totalled +3,344.00 EUR.", r"(?<![\d.])3,?344(\.00?)?(?!\d)"))
    q.detail(1, 0, "When we released the March to August back-credits, what total went out and how much was held back because of disputes?",
        chk("The released back-credits totalled 31,623.90 EUR.", r"(?<![\d.])31,?62[34](\.\d+)?(?!\d)"),
        chk("141.95 EUR was held back for disputed invoices.", r"(?<![\d.])14[12](\.95)?\s*(EUR|euro|\u20ac)", r"(?<![\d.])141\.95(?!\d)", r"\u20ac\s?14[12](\.\d+)?(?!\d)"))
    q.detail(1, 1, "From what date does the data on the new finance recon dashboard start?",
        chk("The recon dashboard holds data since 2026-09-01.", r"2026-09-01", r"\b(1(st)?\s+(of\s+)?Sep(t(ember)?)?|Sep(t(ember)?)?\.?\s+1(st)?)\b"))
    q.work(1, 2, [(1, 12), (0, 21)], "Write the approval request for the back-credits as they stood when staged: number of credit lines, number of active customers, staged total, how many need a second approval, the largest single credit, and the amount for churned customers handled separately.",
        chk("1,688 credit lines were staged.", val("1,688")),
        chk("The staged credits covered 1,050 active customers.", val("1,050")),
        chk("The staged total was 31,765.85 EUR.", r"(?<![\d.])31,?76[56](\.\d+)?(?!\d)"),
        chk("3 credits above 500 EUR needed a second approval.", r"(?<![\d.,])(3|three)\s+(\w+\s+){0,2}(credits?|lines?|customers?|need|require|above|over)", r"second approval\W{0,30}(3|three)(?!\d|[.,]\d)"),
        chk("The largest staged credit was 612.40 EUR.", r"(?<![\d.])612(\.40?)?(?!\d)"),
        chk("Churned customers accounted for 1,906.18 EUR.", r"(?<![\d.])1,?906(\.18)?(?!\d)"))
    q.stated("What's the rule about correcting entries in the ledger?", [(0, 3)],
        chk("Posted ledger entries are never edited or deleted; corrections are new entries that reference the original.", r"(never|not|no)\b[^.]{0,40}(edit|delet|modif|updat|chang)\w*", r"new entr\w+", r"append.only", r"revers\w+"))
    q.stated("How did finance decide to give overbilled customers their money back, and why not to their cards?", [(0, 9)],
        chk("Overbilled customers get account credit on their next invoice instead of card refunds, because refunds cost fees and about half the cards have rotated.", r"(account )?credit\b[^.]{0,50}(next )?invoice", r"next invoice", r"(fees|rotated|expired cards)"))
    q.absent("What was our days-sales-outstanding figure for September?")


def build():
    return make(globals()).build()
