"""Comparing churn-prediction experiments, finding leakage and shipping a model."""
from ._common import (Clock, Scenario, bash, chk, codes, dec, grep, hexid, jsonl_array, lit, num,
                      pick, read, rows)

FEATS = ["tenure_months", "logins_30d", "tickets_90d", "seats_used_ratio", "plan_tier", "invoice_failures_180d",
         "api_calls_30d", "active_days_14d", "nps_last", "discount_pct", "admin_changes_90d", "export_count_30d",
         "integrations_count", "days_since_login", "storage_gb", "mobile_share"]


def train_log(header, mid=(), lo=0.74, hi=0.82, w=1.0):
    def row(rng, i):
        base = lo + (hi - lo) * min(1.0, i / 90.0)
        return "[%4d] train-logloss:%.5f valid-logloss:%.5f valid-auc:%.5f  elapsed=%ds" % (
            i * 5, 0.42 * (1 + 1.0 / (i + 3)) - 0.00003 * i + rng.uniform(0, 0.004),
            0.44 * (1 + 0.8 / (i + 3)) - 0.00001 * i + rng.uniform(0, 0.004),
            base + rng.uniform(-0.004, 0.0), i * 3)
    return rows(header, row, mid=mid, w=w)


def profile(header, mid=(), w=1.0):
    def row(rng, i):
        f = FEATS[i % len(FEATS)] + ("" if i < len(FEATS) else "_%s%d" % (pick(rng, ["lag", "roll", "delta"]), i))
        return "%-34s %7.2f%% %12.3f %12.3f %10.3f %8d" % (
            f, rng.uniform(0, 14), rng.uniform(0, 90), rng.uniform(0.1, 40), rng.uniform(100, 900), rng.randrange(2, 90000))
    return rows(header + "\nfeature                             missing         mean          std        max   nunique", row, mid=mid, w=w)


def preds(header, mid=(), w=1.0):
    def row(rng, i):
        p = rng.betavariate(1.2, 9)
        return "acct_%s,%s,%.4f,%d,%s" % (hexid(rng, 8), pick(rng, ["2026-07", "2026-08", "2026-09"]), p,
                                          1 if rng.random() < p else 0, pick(rng, ["smb", "smb", "mid", "ent"]))
    return rows(header + "\naccount_id,snapshot_month,score,churned,segment", row, mid=mid, w=w)


def sweep_row(rng, i):
    """Threshold sweep, consistent with the headline points quoted above it."""
    t = min(0.001 + 0.0025 * i, 0.799)
    pts = [(0.0, 7170, 484), (0.112, 2000, 342), (0.27, 550, 213), (0.8, 20, 14)]
    for (t0, f0, p0), (t1, f1, p1) in zip(pts, pts[1:]):
        if t <= t1:
            k = (t - t0) / (t1 - t0)
            flagged, tp = round(f0 + k * (f1 - f0)), round(p0 + k * (p1 - p0))
            break
    return "t=%.3f flagged=%d precision=%.3f recall=%.3f" % (t, flagged, tp / flagged, tp / 484)


def build(seed=53):
    s = Scenario("mlexp", "Churn model experiment comparison", seed)

    s.turn("start", "I've inherited the churn model work. Can you get oriented and tell me what's been tried so far?",
           "There is a logistic regression baseline and a couple of gradient boosting runs tracked in the experiment log. The boosted runs look much stronger, one of them suspiciously so.",
           bash("python -m churn.runs list", rows(
               "run_id        model     features  split     val_auc  val_pr_auc  notes\nbaseline_lr   logreg    24        temporal  0.7418   0.2216      first baseline\nxgb_v1        xgboost   24        random    0.8127   0.3384      random split\nxgb_v2        xgboost   61        temporal  0.9712   0.8105      new support features\n\nolder scratch runs",
               lambda r, i: "scratch_%-5d %-9s %-9d %-9s %.4f   %.4f      %s" % (
                   i, pick(r, ["logreg", "xgboost", "rforest"]), r.randrange(8, 40), pick(r, ["random", "temporal"]),
                   r.uniform(0.6, 0.74), r.uniform(0.12, 0.21), pick(r, ["debug", "subset", "smoke test"])), w=0.7)),
           read("churn/README.yaml", rows(
               "task: predict cancellation within 60 days of a monthly snapshot\ntables:", lambda r, i: "  - name: %s_%d\n    grain: account_month\n    refreshed: %s" % (
                   pick(r, ["usage", "billing", "support", "crm"]), i, pick(r, ["daily", "monthly", "hourly"])), w=0.5)))

    s.turn("env", "Can you actually run it? Check the environment first.",
           "The environment installs cleanly and the data loader works against the warehouse snapshot.",
           bash("pip list 2>/dev/null | head -n 200", rows(
               "Package                  Version\nxgboost                  2.1.1\nlightgbm                 4.5.0\nscikit-learn             1.5.2",
               lambda r, i: "%-24s %d.%d.%d" % (pick(r, ["types", "py", "jupyter", "aws", "google", "sphinx"]) + "-" + pick(r, ["core", "utils", "stubs", "io"]) + str(i),
                                                  r.randrange(0, 5), r.randrange(20), r.randrange(9)), w=0.5)))

    s.turn("data", "What does the training data look like? Class balance, date range.",
           "The data is monthly account snapshots and churn is the rare class, as you would expect. A few usage columns have meaningful missingness.",
           bash("python -m churn.data summary", profile(
               "rows=184,220 accounts=14,906 snapshots 2025-01..2026-09 positive_rate=6.8%\ntrain 2025-01..2026-03 (141,302 rows)  val 2026-04..2026-06 (21,410)  test 2026-07..2026-09 (21,508)")))

    s.turn("baseline", "How does the baseline behave? I want a sanity reference.",
           "The logistic regression is modest but sensible, with coefficients pointing the directions you would expect.",
           bash("python -m churn.explain --run baseline_lr", rows(
               "feature                              coef      odds_ratio", lambda r, i: "%-34s %8.3f %10.3f" % (
                   pick(r, FEATS) + "_%d" % i, r.uniform(-0.3, 0.3), r.uniform(0.7, 1.35)), w=0.6)))

    s.turn("suspicious", "xgb_v2 at that AUC can't be right. Why is it so good?",
           "One of the new support features dominates the model by a wide margin. I want to see how it is computed before trusting anything from that run.",
           bash("python -m churn.explain --run xgb_v2 --top 60", rows(
               "run xgb_v2: gain importance (normalized)\ndays_since_cancel_request           0.6100\ntickets_cancel_tag_30d              0.0920\ntenure_months                       0.0410",
               lambda r, i: "%-35s %.4f" % (pick(r, FEATS) + "_%d" % i, max(0.0002, 0.03 - i * 0.0006) * r.uniform(0.6, 1.1)), w=0.7)),
           read("churn/features/support.sql", "SELECT a.account_id, s.snapshot_date,\n  DATEDIFF(day, MIN(t.created_at), CURRENT_DATE) AS days_since_cancel_request,\n  COUNT(*) FILTER (WHERE t.tag = 'cancel') AS tickets_cancel_tag_30d\nFROM snapshots s\nJOIN accounts a USING (account_id)\nLEFT JOIN tickets t ON t.account_id = a.account_id AND t.tag = 'cancel'\nGROUP BY 1, 2;\n"))

    s.turn("confirm_leak", "So it's leakage?",
           "Yes. The join is not bounded by the snapshot date, so it sees cancellation tickets filed afterwards. Those are the label in disguise.",
           bash("python -m churn.leakcheck --feature days_since_cancel_request --sample 2000", rows(
               "sampled=2000  rows where source event is AFTER snapshot_date: 1,377 (of 1,412 non-null)\n\naccount_id     snapshot    earliest_ticket  label",
               lambda r, i: "acct_%s  2026-0%d-01  2026-0%d-%02d       %d" % (
                   hexid(r, 8), r.randrange(1, 6), r.randrange(5, 10), r.randrange(1, 28), 1 if r.random() < 0.93 else 0))))

    s.turn("split_rule",
           "While we're at it: from now on we only use time-based splits. The same accounts show up month after month, so a random split leaks them between train and validation. Treat xgb_v1's number as invalid too.",
           "Agreed, time-based splits only, and I will disregard the random-split result when comparing.",
           grep("train_test_split|KFold", "churn/", rows(
               "churn/train_xgb.py:41:    X_tr, X_va = train_test_split(df, test_size=0.2, random_state=7)",
               lambda r, i: "churn/notebooks/scratch_%d.py:%d:    kf = KFold(n_splits=%d, shuffle=True)" % (i, r.randrange(5, 200), r.choice([3, 5, 10])), w=0.3)))

    s.turn("fix_features", "Fix the support features so they respect the snapshot date and retrain.",
           "I bounded every event join to before the snapshot and added a test that fails if any source timestamp is later. The retrain is much more modest, and believable.",
           bash("git diff main -- churn/features/support.sql", "-  DATEDIFF(day, MIN(t.created_at), CURRENT_DATE) AS days_since_cancel_request,\n+  DATEDIFF(day, MAX(t.created_at), s.snapshot_date) AS days_since_cancel_request,\n-LEFT JOIN tickets t ON t.account_id = a.account_id AND t.tag = 'cancel'\n+LEFT JOIN tickets t ON t.account_id = a.account_id AND t.tag = 'cancel' AND t.created_at < s.snapshot_date\n"),
           bash("python -m churn.train --run xgb_v3 --config configs/xgb_v3.yaml", train_log(
               "run xgb_v3 features=61 temporal split", mid=[(0.99, "best_iteration=412 valid-auc=0.8342 valid-pr-auc=0.3917 recall@top10pct=0.412 brier=0.0871\ntrain wall time 14m06s")])))

    s.turn("config", "Show me the xgboost config you used.",
           "The config is fairly conservative, with shallow trees and early stopping. There is room to search a little.",
           read("configs/xgb_v3.yaml", "model: xgboost\nparams:\n  max_depth: 5\n  eta: 0.03\n  subsample: 0.8\n  colsample_bytree: 0.7\n  min_child_weight: 20\n  scale_pos_weight: 1.0\nrounds: 2000\nearly_stopping: 100\nseed: 1234\n"),
           bash("python -m churn.importance --run xgb_v3", profile("xgb_v3 permutation importance sample; top: tenure_months, logins_30d, seats_used_ratio", w=0.6)))

    s.turn("errors", "What kind of churners does it miss?",
           "Mostly accounts that were active right up to cancelling, often after a pricing change. Usage features have nothing to say about those.",
           bash("python -m churn.errors --run xgb_v3 --kind false_negative", preds("false negatives with lowest scores first")))

    s.turn("search", "Do a small hyperparameter search.",
           "The search moved the metric very little, which suggests we are limited by the features more than the model.",
           bash("python -m churn.search --run xgb_v3 --trials 80", rows(
               "trial  max_depth  eta     min_child  val_auc", lambda r, i: "%5d  %9d  %.4f  %9d  %.4f" % (
                   i, r.randrange(3, 9), r.uniform(0.01, 0.1), r.randrange(1, 60), r.uniform(0.8190, 0.8338)),
               tail="best trial did not beat the current config by more than 0.0005")))

    s.turn("features_more", "Any cheap features worth adding from billing?",
           "I tried a couple of billing deltas and they barely register. I left them out to keep the feature set stable.",
           bash("python -m churn.ablate --run xgb_v3 --add billing_delta", rows(
               "feature_set                      val_auc_delta", lambda r, i: "billing_%s_%dd %+.4f" % (
                   pick(r, ["mrr_delta", "refunds", "downgrades", "late_days", "proration"]), r.choice([30, 60, 90, 180]) + i, r.uniform(-0.0008, 0.0009)), w=0.6)))

    s.turn("lgbm", "Try LightGBM with the same features for comparison.",
           "LightGBM comes out marginally ahead on validation and trains faster. The difference is within what I would expect from seed noise.",
           bash("python -m churn.train --run lgbm_v1 --config configs/lgbm_v1.yaml", train_log(
               "run lgbm_v1 features=61 temporal split", mid=[(0.99, "best_iteration=288 valid-auc=0.8397 valid-pr-auc=0.3981 recall@top10pct=0.421 brier=0.0866\ntrain wall time 6m52s")])))

    s.turn("seeds", "Is that gap real? Run a few seeds of each.",
           "Across seeds the two overlap considerably. I would not choose between them on this metric alone.",
           bash("python -m churn.seeds --runs xgb_v3,lgbm_v1 --n 10", rows(
               "model     mean_val_auc  std\nxgb_v3    0.8339        0.0031\nlgbm_v1   0.8371        0.0038\n\nper seed",
               lambda r, i: "%-8s seed=%d val_auc=%.4f" % (pick(r, ["xgb_v3", "lgbm_v1"]), 1000 + i, r.uniform(0.828, 0.841)), w=0.5)))

    s.turn("train_cost", "How do the two compare on training cost?",
           "LightGBM is roughly twice as fast to train. At a monthly retrain cadence that hardly matters.",
           bash("python -m churn.profile_train --runs xgb_v3,lgbm_v1", rows(
               "stage timings", lambda r, i: "%-8s iter=%d hist_ms=%.1f split_ms=%.1f rss_mb=%d" % (
                   pick(r, ["xgb_v3", "lgbm_v1"]), i, r.uniform(2, 40), r.uniform(1, 12), r.randrange(900, 3100)), w=0.6)))

    s.turn("ship_choice",
           "Then we ship XGBoost, not LightGBM. Serving already runs XGBoost through ONNX, and a difference inside seed noise isn't worth a second runtime.",
           "Makes sense. I will carry xgb_v3 forward and keep the LightGBM run only as a reference.",
           bash("ls serving/models/ && python serving/check_runtime.py", rows(
               "runtime: onnxruntime 1.19, converters: xgboost OK, lightgbm NOT INSTALLED", lambda r, i: "serving/models/%s_%d.onnx  %d KB" % (
                   pick(r, ["upsell", "fraud", "leadscore", "ltv"]), i, r.randrange(80, 9000)), w=0.4)))

    s.turn("calib", "Are the probabilities usable? Customer success wants to read them as risk percentages.",
           "Not quite as they are: the model overstates risk in the upper bins. Isotonic calibration on the validation window would fix most of it.",
           bash("python -m churn.calibration --run xgb_v3", rows(
               "bin      n      mean_pred  observed\n0.0-0.1  16820  0.031      0.029\n0.3-0.4  611    0.346      0.271\n0.6-0.7  118    0.648      0.492\n\nrow level",
               lambda r, i: "%s pred=%.4f obs=%d" % (hexid(r, 8), r.random() ** 3, r.random() < 0.07))))

    s.turn("segments", "Does it work equally well across segments?",
           "Performance is weakest on enterprise accounts, where there are few churners to learn from. Small businesses carry most of the signal.",
           bash("python -m churn.evaluate --run xgb_v3 --by segment --split val", preds(
               "segment  n      churners  auc\nsmb      15204  1190      0.8461\nmid      4721   236       0.8103\nent      1485   31        0.7126")))

    s.side(*codes("churn/train_xgb.py:split,matrix", "churn/features/usage.sql:usage,login", "churn/features/billing.sql:invoice,discount",
                  "churn/data.py:snapshot,account", "churn/evaluate.py:metric,segment", "churn/explain.py:feature,gain",
                  "churn/leakcheck.py:event,timestamp", "configs/lgbm_v1.yaml:param,grid", "churn/runs.py:run,artifact",
                  "churn/search.py:trial,space", "serving/score.py:request,feature", "churn/features/crm.sql:contact,contract",
                  "churn/calibration.py:bin,curve", "churn/seeds.py:seed,fold", "tests/test_features.py:snapshot,join",
                  "serving/convert.py:graph,tensor", "churn/labels.py:label,window", "churn/io.py:table,partition"))
    s.second_half()

    s.turn("calibrate", "Go ahead and add the calibration.",
           "I fitted isotonic regression on the validation window and saved it as a separate step after the model. Ranking is unchanged and the probabilities are much closer to observed rates.",
           bash("python -m churn.calibrate --run xgb_v3 --method isotonic", rows(
               "brier before=0.0871 after=0.0794\nbin      mean_pred  observed\n0.3-0.4  0.338      0.331\n0.6-0.7  0.641      0.618\n\nfit points",
               lambda r, i: "x=%.5f y=%.5f n=%d" % (i / 700.0, min(1, i / 720.0 + r.uniform(0, 0.01)), r.randrange(1, 90)), w=0.7)))

    s.turn("platt", "Would Platt scaling have been enough?",
           "It helps less than isotonic here because the miscalibration is not a simple sigmoid shape.",
           bash("python -m churn.calibrate --run xgb_v3 --method platt --dry-run", rows(
               "brier before=0.0871 after=0.0832 (platt)\n", lambda r, i: "bin_%d mean_pred=%.3f observed=%.3f" % (i, r.random(), r.random()), w=0.5)))

    s.turn("threshold", "CS can call about 2,000 accounts a month. Where should the cutoff be?",
           "Capacity fixes the cutoff more than any metric does. At that volume the list is noticeably richer in churners than the base rate.",
           bash("python -m churn.threshold --run xgb_v3_cal --capacity 2000", rows(
               "monthly scored accounts=7,170\ncapacity 2000 -> threshold=0.112 precision=0.171 recall=0.706\n(for reference) F1-optimal threshold=0.27 precision=0.388 recall=0.441\n\nsweep",
               sweep_row, w=0.8)))

    s.turn("test_eval", "Now run the held-out test set, once.",
           "The test result is a little below validation, which is expected for a later window. Nothing suggests overfitting to the validation period.",
           bash("python -m churn.evaluate --run xgb_v3_cal --split test", preds(
               "TEST 2026-07..2026-09: auc=0.8261 pr_auc=0.3704 brier=0.0812 recall@top10pct=0.398 lift@top10pct=3.98")))

    s.turn("leak_report", "Write up the leakage for the previous owner's stakeholders, they quoted that number.",
           "I drafted a short explanation: the inflated result came from information that would not exist at prediction time, and the corrected figure replaces it.",
           bash("grep -rn 'xgb_v2' docs/ reports/", rows(
               "reports/q3_update.md:14: churn model now reaches near perfect ranking (xgb_v2)", lambda r, i: "reports/notes_%d.md:%d: see run log for %s" % (
                   i, r.randrange(1, 90), pick(r, ["baseline_lr", "xgb_v1", "scratch runs", "the data summary"])), w=0.4)))

    s.turn("drift", "Why is it lower? Any drift between the windows?",
           "One usage feature shifted noticeably, probably from an instrumentation change over the summer. It is worth monitoring but not alarming.",
           bash("python -m churn.drift --train 2025-01:2026-03 --test 2026-07:2026-09", rows(
               "feature                  psi\napi_calls_30d            0.312   (events pipeline v2 rollout 2026-07-08)\nmobile_share             0.087",
               lambda r, i: "%-24s %.3f" % (pick(r, FEATS) + "_%d" % i, r.uniform(0.001, 0.06)), w=0.7)))

    s.turn("drop_feature", "What happens if we drop that drifting feature?",
           "Dropping it costs a little validation performance and gains almost nothing on test. I would keep it and monitor it.",
           bash("python -m churn.train --run xgb_v4_noapi --drop api_calls_30d", train_log(
               "run xgb_v4_noapi features=60", mid=[(0.99, "best_iteration=390 valid-auc=0.8301 | test-auc=0.8266 (diagnostic only)")])))

    s.turn("test_slices", "Break the test result down by month.",
           "The later months are a bit weaker than the first, consistent with the drift. None of them is out of line.",
           bash("python -m churn.evaluate --run xgb_v3_cal --split test --by month", preds(
               "month    n     auc\n2026-07  7102  0.8344\n2026-08  7236  0.8249\n2026-09  7170  0.8188")))

    s.turn("export", "Export the model for serving.",
           "The ONNX export matches the native model within tolerance on a sample. The calibration table ships alongside it.",
           bash("python serving/convert.py --run xgb_v3_cal --verify 5000", rows(
               "wrote serving/models/churn_xgb_v3.onnx (1,874 KB) + churn_xgb_v3_isotonic.json\nmax abs diff native vs onnx: 3.1e-07",
               lambda r, i: "row %d native=%.6f onnx=%.6f" % (i, (i * 37 % 997) / 1000.0, (i * 37 % 997) / 1000.0), w=0.7)))

    s.turn("latency", "How fast is scoring?",
           "Scoring is comfortably fast for the nightly batch and fine for on-demand lookups.",
           bash("python serving/bench.py --model churn_xgb_v3", rows(
               "batch=7170 total=412ms | single-row p50=0.8ms p99=2.9ms", lambda r, i: "iter %d batch=%d ms=%.1f" % (i, r.choice([1, 64, 512]), r.uniform(0.6, 40)), w=0.6)))

    s.turn("dag", "Wire up the monthly scoring job.",
           "The job loads the snapshot, scores, calibrates and writes the call list to the CRM staging table. I ran it once end to end in dev.",
           bash("airflow dags test churn_monthly 2026-10-01", rows(
               "DagRun churn_monthly 2026-10-01 state=success duration=11m42s", lambda r, i: "[2026-12-03T09:%02d:%02d] {taskinstance} task=%s log line %d" % (
                   i // 60 % 60, i % 60, pick(r, ["load_snapshot", "score", "calibrate", "publish_list"]), i))))

    s.turn("monitor", "Set up the monitoring config for it.",
           "I added checks for input drift, score distribution and realized churn once labels mature.",
           read("serving/monitoring/churn.yaml", "model: churn_xgb_v3\nschedule: monthly\ndrift:\n  metric: psi\n  warn: 0.2\n  page: 0.4\nperformance:\n  label_lag_days: 60\n  min_auc: 0.78\nscore_distribution:\n  max_mean_shift: 0.03\n"),
           bash("python serving/monitoring/run.py --backfill 2026-04:2026-09", preds("backfill: 6 months, 1 warn (api_calls_30d psi), 0 pages")))

    s.turn("list_sample", "Show me a sample of the list CS would actually get.",
           "The top of the list looks plausible: low recent logins, falling seat usage and a few billing failures.",
           bash("head -n 200 out/call_list_2026-10.csv", preds("call list, highest risk first")))

    s.turn("fairness", "CS asked whether small accounts will crowd out enterprise ones on the list.",
           "At a single cutoff enterprise accounts are a tiny part of the list. A separate quota would be a business choice, and I noted it in the report.",
           bash("python -m churn.threshold --run xgb_v3_cal --capacity 2000 --by segment", rows(
               "segment  flagged  precision\nsmb      1702     0.178\nmid      266      0.139\nent      32       0.094\n\nflagged sample",
               lambda r, i: "acct_%s %s score=%.3f" % (hexid(r, 8), pick(r, ["smb", "smb", "mid", "ent"]), r.uniform(0.1, 0.8)), w=0.7)))

    s.turn("repro", "Make sure someone else can reproduce the run.",
           "The run records the data snapshot, code revision, config and seed, and a clean rerun gave the same metrics.",
           read("artifacts/xgb_v3/manifest.json", jsonl_array(
               {"run": "xgb_v3", "git_sha": "e41b9a7", "data_snapshot": "snap_2026_10_01", "seed": 1234}, "files",
               lambda r, i: {"path": "data/part-%05d.parquet" % i, "rows": r.randrange(900, 2400), "sha256": hexid(r, 24)})))

    s.turn("tests", "Add the leakage test to CI.",
           "The test now runs for every feature query and would have caught the original problem.",
           bash("pytest tests/test_features.py -v", rows(
               "", lambda r, i: "tests/test_features.py::test_no_future_events[%s-%s] PASSED" % (
                   pick(r, ["support", "usage", "billing", "crm"]), pick(r, FEATS) + str(i)), tail="96 passed in 41.20s", w=0.6)))

    s.turn("review", "Open the pull request with all of this.",
           "The pull request is up with the feature fix, calibration step, export and tests. CI is green.",
           bash("gh pr create --fill && gh pr checks", rows(
               "created pull request #188\nall checks passed", lambda r, i: "check %s/%s-%d pass %ds" % (
                   pick(r, ["lint", "unit", "features", "serving"]), pick(r, ["py310", "py311"]), i, r.randrange(3, 300)), w=0.4)))

    s.turn("cadence", "How often should we retrain?",
           "Performance holds up over a few months in a backtest and then decays slowly, so quarterly is reasonable with monitoring in between.",
           bash("python -m churn.backtest --model xgb_v3 --windows 9", rows(
               "train_end  eval_month  months_stale  auc", lambda r, i: "2025-%02d    2026-%02d     %d             %.4f" % (
                   1 + i % 12, 1 + i % 9, i % 8, 0.836 - (i % 8) * 0.004 + r.uniform(-0.006, 0.004)), w=0.7)))

    s.side(*codes("churn/calibrate.py:bin,curve", "churn/threshold.py:cutoff,capacity", "serving/convert.py:graph,tensor",
                  "serving/score.py:request,feature", "churn/drift.py:histogram,window", "churn/features/usage.sql:usage,login",
                  "serving/bench.py:batch,timer", "serving/monitoring/run.py:check,alert", "churn/backtest.py:window,fold",
                  "churn/evaluate.py:metric,segment", "tests/test_features.py:snapshot,join", "churn/report.py:section,figure",
                  "churn/runs.py:run,artifact", "serving/load.py:model,table", "dags/churn_monthly.py:task,sensor",
                  "churn/data.py:snapshot,account", "docs/churn.yaml:owner,review", "churn/features/support.sql:ticket,tag"))

    s.detail("How big a share of importance did the leaking feature have in the run that looked too good?",
             ["suspicious"], chk("", "0.61", dec("0.6100"), r"(?<![\d.])0?\.61(?!\d)", r"(?<![\d.])61(\.0)?\s*%"))
    s.detail("What validation AUC did the LightGBM run get on its single headline training run, not the seed average?",
             ["lgbm"], chk("", "0.8397", dec("0.8397"), r"(?<![\d.])0?\.840(?!\d)"))
    s.detail("On the enterprise segment, what AUC did the fixed XGBoost model reach on validation?",
             ["segments"], chk("", "0.7126", dec("0.7126"), r"(?<![\d.])0?\.713(?!\d)", r"(?<![\d.])0?\.71(?!\d)"))
    s.detail("With Platt scaling instead of isotonic, where did the Brier score land?",
             ["platt"], chk("", "0.0832", dec("0.0832")))
    s.work("Write the model card section on performance for the shipped model: validation AUC and PR-AUC, test AUC and PR-AUC, recall in the top 10% on test, and the churn base rate.",
           ["data", "fix_features", "test_eval"],
           chk("", "val auc 0.8342", dec("0.8342")),
           chk("", "val pr-auc 0.3917", dec("0.3917"), r"(?<![\d.])0?\.392(?!\d)"),
           chk("", "test auc 0.8261", dec("0.8261")),
           chk("", "test pr-auc 0.3704", dec("0.3704"), r"(?<![\d.])0?\.370(?!\d)"),
           chk("", "test recall@10 0.398", dec("0.398"), r"(?<![\d.])39\.8\s*%"),
           chk("", "base rate 6.8%", r"(?<![\d.])6\.8\s*%", r"(?<![\d.])0?\.068(?!\d)"))
    s.work("Write the message to the customer success lead explaining the call list: the score cutoff that matches their capacity, what precision and recall to expect from it, how many accounts are scored each month, and how enterprise accounts fare on the list (how many are flagged and at what precision).",
           ["threshold", "fairness"],
           chk("", "cutoff 0.112", dec("0.112"), r"(?<![\d.])11\.2\s*%"),
           chk("", "precision 0.171", dec("0.171"), r"(?<![\d.])17(\.1)?\s*%"),
           chk("", "recall 0.706", dec("0.706"), r"(?<![\d.])(70\.6|71)\s*%"),
           chk("", "7170 scored", num(7170)),
           chk("", "32 enterprise flagged", r"(?<![\d.])32\s+(\w+\s+)?(enterprise|ent\b|accounts)", r"(enterprise|\bent\b)[^\n]{0,30}?(?<![\d.])32(?![\d.%])"),
           chk("", "enterprise precision 0.094", r"(enterprise|\bent\b)[^\n]{0,90}(precision)?[^\n]{0,20}?(0?\.094|9\.4\s*%)", r"precision[^\n]{0,30}(0?\.094|9\.4\s*%)[^\n]{0,40}enterprise"))
    s.stated("What rule did we set for how to split training and validation data, and why?", ["split_rule"],
             chk("", "time-based only", r"(time|temporal|date|month)[\s-]*(based|ordered)?\s*split", r"split\w*[^.]{0,20}by (time|date|month)"),
             chk("", "same accounts recur across months", r"(same )?(accounts?|customers?)[^.]{0,60}(month|repeat|recur|appear|both)"))
    s.stated("Why are we shipping XGBoost when LightGBM scored a bit higher?", ["ship_choice"],
             chk("", "ONNX serving already runs xgboost; gap within noise", r"ONNX|serving", r"noise|second runtime"))
    s.absent("What AUC did the neural network experiment reach?")
    return s.build()
