"""Relevance tuning for the search of an electronic components catalogue."""
import random

from ._common2 import B, G, R, V, at, chk, make, val

SID, TITLE, SEED = "search", "Search relevance tuning for a parts catalogue", 107

Q = ["10k resistor 0603", "usb c connector", "lm317", "m3 standoff", "100nf capacitor", "esp32 devkit", "mosfet n channel", "jst xh 2.54",
     "schottky diode", "crystal 16mhz", "heat shrink", "oled 128x64", "buck converter 5v", "pin header", "fuse 5x20", "rotary encoder"]
CAT = ["resistors", "capacitors", "connectors", "semiconductors", "modules", "hardware", "cables"]


def session(s):
    s.t("Sales keeps forwarding complaints that search is useless for part numbers and values. Can you measure how bad it actually is?",
        "On the judged query set NDCG@10 is 0.583 and part-number queries are by far the weakest group. A sizeable share of real queries return nothing at all.",
        B("python eval/run.py --judgments eval/judged_v3.tsv --index products_v12", V(
            "judged queries: 420   index: products_v12\noverall NDCG@10=0.583  MRR=0.512  recall@50=0.741\nby group: part_number 0.402 | value+package 0.551 | descriptive 0.702 | brand 0.688\n\nworst queries\nndcg   group          query",
            "{v:.3f}  {g:<13} {q} #{i}", v=(0.0, 0.42), g=["part_number", "part_number", "value_package", "descriptive"], q=Q)),
        B("python analytics/zero_results.py --days 30", V(
            "searches: 1,284,330   zero-result: 11.8%   searches followed by reformulation: 27.4%\ntop zero-result patterns: hyphenated part numbers, value without space (100nf), unit variants (uF/µF)\n\ncount  query",
            "{c:>6}  {q} {suf}", c=(20, 900), q=["lm-317t", "4k7", "0.1uf", "usbc", "ne555-p", "2n2222a", "atmega328p-au", "1n4148w", "10uh inductor"], suf=["", "smd", "tht", "reel"])))

    s.t("How is the index analyzing those fields today?",
        "Part numbers go through the standard English analyzer, which splits on hyphens and stems them. Values like 100nf are a single token that never matches \"100 nF\".",
        R("search/mappings/products_v12.json",
          "{\n  \"settings\": {\"analysis\": {\"filter\": {}, \"analyzer\": {\"default\": {\"type\": \"english\"}}}},\n  \"mappings\": {\"properties\": {\n    \"mpn\":        {\"type\": \"text\"},\n    \"title\":      {\"type\": \"text\"},\n    \"attributes\": {\"type\": \"text\"},\n    \"description\":{\"type\": \"text\"},\n    \"stock\":      {\"type\": \"integer\"},\n    \"sales_90d\":  {\"type\": \"integer\"}\n  }}\n}\n"),
        B("curl -s localhost:9200/products_v12/_analyze -d @analyze_samples.json | jq -r '.[]|.input+\" -> \"+(.tokens|join(\"|\"))'", V(
            "LM317T-DG -> lm317t|dg\n100nF -> 100nf\n4K7 -> 4k7\nUSB-C -> usb|c\nMOSFETs -> mosfet\n\nmore samples from the catalogue",
            "{p}{a}-{suf} -> {p2}{a}|{suf2}", _p=lambda r, i: (lambda p, s_: {"p": p, "p2": p.lower(), "suf": s_, "suf2": s_.lower()})(r.choice(["LM", "NE", "TL", "STM", "BC", "IRF", "AT"]), r.choice(["N", "P", "SM", "TR", "DG"])), a=(100, 9999))))

    s.t("And the query side? What are we actually sending to the engine?",
        "It is a single multi_match across all fields with equal weight, so a long description can outrank an exact part number.",
        R("search/query.py",
          "def build(q: str, size: int = 24):\n    return {\n        \"size\": size,\n        \"query\": {\"multi_match\": {\"query\": q, \"fields\": [\"mpn\", \"title\", \"attributes\", \"description\"], \"type\": \"best_fields\"}},\n    }\n"),
        B("curl -s localhost:9200/products_v12/_search?explain=true -d @q_lm317.json | python tools/explain_top.py", V(
            "query \"lm317\": expected P-10442 (LM317T) at rank 1, actual rank 14\nrank 1 is P-88310 'Adjustable regulator kit' score 18.71 (description mentions lm317 6 times)\nP-10442 score 9.34 (mpn token lm317t does not match lm317)\n\nrank  id        score  matched_field  title",
            "{n:>4}  P-{id}  {sc:>5.2f}  {f:<11} {t}", id=(10000, 99999), sc=(2.0, 18.7), f=["description", "description", "title", "attributes"], t=["regulator module", "power supply kit", "breakout board", "heatsink TO-220", "regulator tutorial set"])))

    s.t("How good are the judgments themselves? I don't want to tune to noise.",
        "Two raters agree reasonably well, with weighted kappa of 0.71. Descriptive queries are the noisiest, so small changes there should not be trusted.",
        B("python eval/agreement.py eval/judged_v3.tsv", V(
            "pairs rated by both: 1,902   weighted kappa 0.71   exact agreement 68%\nby group: part_number 0.89 | value_package 0.76 | descriptive 0.52 | brand 0.80\n\nquery  product  rater_a  rater_b",
            "{q:<20} P-{p}  {a}  {b}", q=Q, p=(10000, 99999), a=(0, 3), b=(0, 3))),
        B("python eval/coverage.py --index products_v12", V(
            "unjudged results in top 10: 19.6% on average; 57 queries have more than half unjudged\n\nquery  judged_in_top10  unjudged",
            "{q} #{i}  {j}  {u}", q=Q, j=(2, 10), u=(0, 8))))

    s.t("One rule before you touch ranking: never boost on margin. Legal looked at it last year and said we'd have to label results as sponsored.",
        "Understood, margin stays out of ranking entirely. I will only use relevance, stock and sales signals.",
        G("margin", "search/", V(
            "search/features.py:44:    # \"margin_pct\" intentionally excluded, see legal review\nsearch/indexer.py:71:    \"margin_pct\": product.margin_pct,   # stored, not used in ranking\nother hits",
            "search/{f}.py:{ln}:    {c}", f=["export", "admin", "reports"], ln=(10, 300), c=["row.margin_pct", "columns += ['margin_pct']", "# margin shown to buyers only"])))

    s.t("OK. Try fixing the analyzers first and measure only that.",
        "With a part-number analyzer and unit normalization, overall NDCG goes to 0.668 and zero results drop sharply. Part-number queries benefit most.",
        R("search/mappings/products_v13.json",
          "{\n  \"settings\": {\"analysis\": {\n    \"char_filter\": {\"units\": {\"type\": \"mapping\", \"mappings\": [\"µ => u\", \"Ω => ohm\"]}},\n    \"filter\": {\"mpn_parts\": {\"type\": \"word_delimiter_graph\", \"catenate_all\": true, \"preserve_original\": true},\n               \"mpn_prefix\": {\"type\": \"edge_ngram\", \"min_gram\": 3, \"max_gram\": 18}},\n    \"analyzer\": {\"mpn_index\": {\"tokenizer\": \"keyword\", \"filter\": [\"lowercase\", \"mpn_parts\", \"mpn_prefix\"]},\n                 \"value\": {\"char_filter\": [\"units\"], \"tokenizer\": \"pattern_value_unit\", \"filter\": [\"lowercase\"]}}\n  }}\n}\n"),
        B("python eval/run.py --index products_v13 --query-template baseline", V(
            "index: products_v13 (analyzers only)\nNDCG@10=0.668  MRR=0.634  recall@50=0.862\nby group: part_number 0.611 | value+package 0.679 | descriptive 0.698 | brand 0.690\nimproved 171 queries, worse 38\n\nregressions",
            "{q} #{i}: {a:.3f} -> {b:.3f}", q=Q, a=(0.5, 0.9), b=(0.2, 0.49))),
        B("curl -s localhost:9200/_cat/indices/products_v1*?v && python tools/index_stats.py products_v13", V(
            "products_v12 docs=184,220 size=412mb\nproducts_v13 docs=184,220 size=1.1gb (edge ngrams on mpn account for 610mb)\nindexing time 14m31s (v12: 6m02s)\n\nsegment  docs  size_mb",
            "_{hex}  {d}  {m:.1f}", d=(200, 9000), m=(0.4, 48.0))))

    s.t("That index got big. Can the ngrams be trimmed?",
        "Raising the minimum gram to four saves a lot of space with a negligible effect on quality. I will use that.",
        B("python eval/sweep_ngram.py --min 3 4 5 6", V(
            "min_gram  size_gb  ndcg_part_number  ndcg_overall\n3         1.10     0.611             0.668\n4         0.78     0.609             0.667\n5         0.61     0.571             0.657\n6         0.53     0.502             0.638\n\nper query at min_gram=4",
            "{q} #{i}  ndcg={v:.3f}", q=Q, v=(0.2, 1.0))))

    s.t("Now field weighting.",
        "Boosting exact part-number matches and demoting description gives a large further gain. The best configuration reaches 0.741.",
        B("python eval/sweep_boosts.py --index products_v13b --trials 120", V(
            "best trial #83: mpn.exact^12 mpn^6 title^3 attributes^2 description^0.3 tie_breaker=0.2  NDCG@10=0.741  MRR=0.722\nsecond #57 0.738; baseline boosts 0.667\n\ntrial  mpn_exact  title  attrs  desc  ndcg",
            "{n:>5}  {a:>9}  {b:>5}  {c:>5}  {d:>4.1f}  {v:.3f}", a=(2, 20), b=(1, 6), c=(1, 5), d=(0.1, 2.0), v=(0.66, 0.736))),
        B("python eval/diff_runs.py baseline_v13b trial_83", V(
            "improved 140, unchanged 231, worse 49; largest regression 'heat shrink' 0.81 -> 0.44 (kits lost description boost)\n\nquery  before  after",
            "{q} #{i}  {a:.3f}  {b:.3f}", q=Q, a=(0.3, 0.9), b=(0.4, 1.0))))

    s.t("What about stock? Showing out of stock parts first drives people mad.",
        "A mild function score on stock and recent sales helps a little on judged relevance and a lot on clicks in replay. A hard filter would hide parts people order on backorder.",
        B("python eval/replay_clicks.py --config trial_83 --with stock,sales", V(
            "replay on 50,000 logged sessions\nconfig              ndcg   ctr@1   add_to_cart_rank_mean  out_of_stock_in_top5\ntrial_83            0.741  0.284   6.9                    21.3%\n+stock(x1.4)        0.743  0.301   6.1                    7.8%\n+stock+log(sales)   0.752  0.327   5.2                    7.5%\n\nsessions",
            "s_{hex} q=\"{q}\" clicked_rank={c} new_rank={n2}", q=Q, c=(1, 24), n2=(1, 24))),
        R("search/query_v2.py",
          "def build(q, size=24):\n    text = {\"multi_match\": {\"query\": q, \"tie_breaker\": 0.2,\n            \"fields\": [\"mpn.exact^12\", \"mpn^6\", \"title^3\", \"attributes^2\", \"description^0.3\"]}}\n    return {\"size\": size, \"query\": {\"function_score\": {\"query\": text, \"score_mode\": \"multiply\", \"functions\": [\n        {\"filter\": {\"range\": {\"stock\": {\"gt\": 0}}}, \"weight\": 1.4},\n        {\"field_value_factor\": {\"field\": \"sales_90d\", \"modifier\": \"log2p\", \"factor\": 0.3, \"missing\": 0}}]}}}\n"))

    s.t("Synonyms: people type 'pot' and mean potentiometer. Where do we stand?",
        "I mined reformulations and built a small curated synonym list, applied at query time so it can change without reindexing.",
        B("python analytics/mine_synonyms.py --min-support 40", V(
            "candidate pairs: 312; accepted after review: 74; rejected as harmful include 'led' <-> 'lead'\n\nsupport  from  to  decision",
            "{s:>6}  {a:<12} {b:<22} {d}", s=(40, 2200), _a=lambda r, i: (lambda p: {"a": p[0], "b": p[1]})(r.choice([("pot", "potentiometer"), ("cap", "capacitor"), ("xtal", "crystal"), ("res", "resistor"), ("psu", "power supply"), ("conn", "connector"), ("reg", "regulator"), ("fet", "mosfet")])), d=["accept", "accept", "reject"])),
        B("python eval/run.py --index products_v13b --query-template v2 --synonyms synonyms_v1.txt", V(
            "with 74 synonyms: NDCG@10=0.761  MRR=0.748  zero_result_on_logged_sample=4.1%\nby group: part_number 0.792 | value+package 0.744 | descriptive 0.737 | brand 0.719\n\nper query",
            "{q} #{i} {v:.3f}", q=Q, v=(0.3, 1.0))))

    s.t("How about latency with all this?",
        "p95 rose from the current production figure but is still within budget. The function score costs more than the extra fields.",
        B("k6 run load/search.js -e CONFIG=current && k6 run load/search.js -e CONFIG=v2", V(
            "current (v12): p50=21ms p95=64ms p99=140ms rps=300\ncandidate (v13b+v2+synonyms): p50=34ms p95=108ms p99=231ms rps=300\nbudget: p95 <= 150ms\n\nsamples",
            "t={i}s config={c} took_ms={ms} hits={h}", c=["current", "v2"], ms=(9, 190), h=(0, 4000))),
        B("curl -s localhost:9200/products_v13b/_search -d '{\"profile\":true,...}' | python tools/profile_sum.py", V(
            "time share: function_score 46%  text match 38%  fetch 16%; heaviest query 'resistor' 212ms (38,400 matching docs)\n\nshard  component  ms",
            "{sh}  {c}  {ms:.2f}", sh=(0, 5), c=["match", "function_score", "fetch", "collect"], ms=(0.2, 40.0))))


    s.t("What do people actually click for the worst queries? The judgments might disagree with behaviour.",
        "For part numbers, people overwhelmingly click the exact part even when it is far down. So behaviour agrees with the judges there.",
        B("python analytics/clicks.py --queries worst50 --days 30", V(
            "clicks on worst-50 queries: median clicked rank 11; exact-mpn product clicked in 71% of part-number sessions when shown at all\n\nquery clicks median_rank top_clicked",
            "{q} #{i} {c} {m} P-{p}", q=Q, c=(12, 900), m=(3, 24), p=(10000, 99999))),
        B("python analytics/abandon.py --by group --days 30", V(
            "abandonment after search: part_number 41.2% | value_package 33.0% | descriptive 24.1% | brand 18.7%\n\nhour searches abandoned",
            "2026-10-{d:02d}T{h:02d} {s} {a}", d=(1, 14), h=(0, 23), s=(400, 4200), a=(90, 1400))))

    s.t("Is catalogue data part of the problem? Attributes, I mean.",
        "Yes. A good chunk of resistors and capacitors have the value only inside the title, not in a structured attribute, and units are written several ways.",
        B("python audit/attributes.py --category resistors,capacitors", V(
            "resistors+capacitors: 61,400 products; missing structured value 14,882 (24.2%); unit spellings seen for microfarad: uF, µF, UF, mfd\n\nsku title value_attr",
            "P-{p} \"{v} {u} {pk}\" {a}", p=(10000, 99999), v=[1, 10, 22, 47, 100, 470], u=["uF", "µF", "nF", "ohm", "kohm", "mfd"], pk=["0402", "0603", "0805", "radial"], a=["present", "present", "missing"])),
        B("python audit/duplicates.py --field mpn", V(
            "duplicate mpn across suppliers: 3,912 groups (8,106 products); largest group 'NE555P' 9 listings\n\nmpn listings in_stock",
            "{a}{n2}{s} {l} {k}", a=["LM", "NE", "TL", "BC", "IRF"], n2=(100, 9999), s=["P", "N", "T", "PBF"], l=(2, 9), k=(0, 9))))

    s.t("Should duplicates be collapsed in results?",
        "Collapsing by part number keeps one listing per part and lets users expand suppliers. It frees slots on popular queries.",
        B("python eval/run.py --index products_v12 --collapse mpn", V(
            "collapse on mpn: distinct parts in top10 6.1 -> 9.4 on average; NDCG@10 (dedup judgments) 0.583 -> 0.601\n\nquery distinct_before distinct_after",
            "{q} #{i} {a} {b}", q=Q, a=(2, 9), b=(8, 10))),
        R("search/collapse.py",
          "def collapse(query):\n    query[\"collapse\"] = {\"field\": \"mpn.exact\", \"inner_hits\": {\"name\": \"suppliers\", \"size\": 5,\n                         \"sort\": [{\"stock\": \"desc\"}, {\"price\": \"asc\"}]}}\n    return query\n"))

    s.t("What about typos?",
        "Fuzzy matching helps descriptive queries but is dangerous on part numbers, where one character is a different component. I would apply it only to words without digits.",
        B("python eval/fuzzy_experiment.py --modes all,alpha_only,off", V(
            "mode overall part_number descriptive\nall        0.571  0.344  0.731\nalpha_only 0.596  0.402  0.729\noff        0.583  0.402  0.702\n\nexamples",
            "{m} {q} -> P-{p} \"{t}\"", m=["all", "alpha_only"], q=Q, p=(10000, 99999), t=["near miss part", "correct part", "different voltage", "other package"])),
        B("python analytics/typos.py --days 30", V(
            "queries with probable typos: 4.7%; most common: 'resister' 2,210, 'capaciter' 1,388, 'ardiuno' 904\n\ncount typo correction",
            "{c} {p}", c=(20, 800), p=["conector connector", "transister transistor", "sodering soldering", "potentiomter potentiometer", "diod diode"])))

    s.t("Do we have suggestions in the search box at all?",
        "Autocomplete exists but only completes product titles. Completing part numbers would help the worst group directly.",
        B("curl -s localhost:9200/suggest_v3/_mapping && k6 run load/suggest.js", V(
            "suggest_v3: field title (completion); no mpn field\nsuggest latency p50=9ms p95=23ms at 600 rps\n\nsamples",
            "t={i}s prefix={p} took_ms={ms} options={o}", p=["res", "lm3", "usb", "esp", "m3 ", "100n"], ms=(3, 40), o=(0, 8))),
        B("python analytics/suggest_usage.py", V(
            "suggestion accepted in 18.4% of searches; for part-number-like input 3.1%\n\ndate shown accepted",
            "2026-10-{d:02d} {s} {a}", d=(1, 31), s=(20000, 44000), a=(2000, 9000))))

    s.t("Add part-number suggestions to the plan. How fresh is the index, by the way?",
        "Stock updates lag by up to a few minutes at peak, because the indexer batches on a timer.",
        B("python tools/index_lag.py --days 7", V(
            "indexing lag: p50 45s, p95 4m10s, max 22m (2026-10-09 supplier bulk import)\n\ntime lag_s queue_depth",
            "{t} {l} {q}", t=at("2026-10-09", 0, 0, 600000), l=(10, 260), q=(0, 9000))),
        R("search/indexer.yaml",
          "batch_size: 500\nflush_interval_s: 30\nrefresh_interval: 1s\nbulk_retries: 3\nsources: [products_db, stock_events]\n"))

    s.t("Fine. Summarize the offline picture so far in a table file I can share.",
        "The scorecard is in the repo with one row per configuration tried, including the rejected ones.",
        B("python eval/scorecard.py --all > eval/scorecard.txt && cat eval/scorecard.txt", V(
            "config                       ndcg   part_no\nv12 baseline                 0.583  0.402\nv12 + mpn collapse           0.601  0.431\nv13 analyzers                0.668  0.611\nv13b ngram4                  0.667  0.609\n\nrun history",
            "run_{i:03d} {c} ndcg={v:.3f}", c=["v12", "v13", "v13b", "fuzzy_all", "fuzzy_alpha"], v=(0.55, 0.67))),
        B("python eval/variance.py --index products_v13b --bootstrap 1000", V(
            "bootstrap 95% interval on overall NDCG@10: +-0.019; differences under 0.02 are not distinguishable on this set\n\nsample ndcg",
            "boot {n}: {v:.4f}", v=(0.649, 0.686))))



    s.second_half()

    s.t("Let's A/B it. How long do we need to run?",
        "To detect a two percent relative change in conversion we need about twelve days at current traffic. I will run it for two full weeks to cover weekends.",
        B("python analytics/power.py --metric search_conversion --mde 0.02", V(
            "baseline search conversion 7.42%; MDE 2% relative; alpha 0.05 power 0.8 -> 289,000 searches per arm; 12 days at 50/50\n\nday  searches  conversion",
            "2026-10-{d:02d}  {s}  {c:.2f}%", d=(1, 31), s=(31000, 52000), c=(6.9, 7.9))),
        R("experiments/search_v2.yaml",
          "id: exp-search-v2\nunit: visitor\nsplit: {control: 0.5, treatment: 0.5}\nstart: 2026-11-02\nend: 2026-11-15\nprimary: search_conversion\nguardrails:\n  - name: p95_latency_ms\n    max: 150\n  - name: zero_result_rate\n    max_relative_increase: 0.0\n"))

    s.t("Before launch, reindex production alongside the old one.",
        "The new index is built in production and kept in sync by dual writes. The alias still points at the old one.",
        B("python tools/reindex.py --source products_v12 --dest products_v13b --cluster prod", V(
            "reindex done: 186,914 docs in 16m48s, 0 failures; dual-write enabled 2026-11-01T22:00Z; alias 'products' -> products_v12\n\nbatch  docs  ms",
            "{n:>5}  {d}  {ms}", d=(900, 1000), ms=(2100, 9800))),
        B("python tools/verify_sync.py products_v12 products_v13b --sample 5000", V(
            "sampled 5,000: missing 0, stale stock values 12 (max lag 41 s)\n\ndoc  stock_old  stock_new",
            "P-{p}  {a}  {a}", p=(10000, 99999), a=(0, 9000))))

    s.t("Launch it.",
        "The experiment is live at an even split. Early latency is within the guardrail.",
        B("expctl start exp-search-v2 && expctl status exp-search-v2", V(
            "exp-search-v2 RUNNING since 2026-11-02T08:00Z; assignment 50.1/49.9; SRM check p=0.62; p95 control 71ms treatment 121ms\n\nminute  arm  searches  p95_ms",
            "{t}  {a}  {s}  {p}", t=at("2026-11-02", 8, 0, 60000), a=["control", "treatment"], s=(12, 40), p=(55, 140))))

    s.t("Day three: anything odd?",
        "One thing: treatment has more zero results on a slice of queries with a leading asterisk or quotes, which our new analyzer does not handle. It is small but it breaches the guardrail.",
        B("python analytics/exp_slice.py exp-search-v2 --metric zero_result_rate", V(
            "zero-result rate: control 11.6%  treatment 4.4% overall\nslice quoted_or_wildcard (1.9% of searches): control 8.0%  treatment 31.5%\n\nquery  arm  results",
            "\"{q}*\"  {a}  {r}", q=Q, a=["control", "treatment"], r=[0, 0, 3, 12, 40])),
        G("query_string|wildcard|simple_query", "search/ web/", V(
            "search/query.py:18:    # multi_match treats * and quotes as literal text\nweb/src/searchBox.ts:52:  const q = input.value.trim()\nother references",
            "web/src/{f}{i}.ts:{ln}:  {c}", f=["filters", "history", "suggest", "analytics"], ln=(5, 200), c=["encodeURIComponent(q)", "q.replace(/\\s+/g, ' ')", "if (q.includes('*')) track('wildcard')"])))

    s.t("Fix it without restarting the experiment if that's valid.",
        "The change only strips wildcard characters and turns quoted text into a phrase clause. I recorded the deploy time so the analysis can exclude data before it.",
        B("git diff -- search/query_v2.py && pytest tests/search -q", V(
            "+    q, phrase = parse_operators(q)        # strip leading/trailing '*', quoted -> match_phrase\n+    if phrase: text = {\"bool\": {\"must\": text, \"filter\": {\"match_phrase\": {\"title\": phrase}}}}\n63 passed in 9.12s; deployed to treatment 2026-11-05T11:20Z\n\ncases",
            "tests/search/test_operators.py::test_parse[{q}{s}] PASSED", q=Q, s=["", "*", "-quoted"])),
        B("python analytics/exp_slice.py exp-search-v2 --metric zero_result_rate --since 2026-11-05T11:20Z", V(
            "after fix: slice quoted_or_wildcard control 8.1% treatment 6.7%; overall treatment 4.0%\n\nquery  arm  results",
            "\"{q}\"  {a}  {r}", q=Q, a=["control", "treatment"], r=[0, 2, 5, 18, 60])))

    s.t("Decision rule, so we don't argue later: we ship only if conversion is up and p95 stays under 150 ms. NDCG going up on its own doesn't count.",
        "Agreed: conversion up and latency within budget, or we do not ship. Offline scores are only supporting evidence.",
        B("expctl guardrails exp-search-v2", V(
            "guardrails as configured: p95_latency_ms max 150 (current treatment 119) OK; zero_result_rate OK\nsample so far: control 118,402 treatment 118,011 searches\n\nday  arm  conversion  revenue_per_search",
            "2026-11-{d:02d}  {a}  {c:.2f}%  {r:.3f}", d=(2, 6), a=["control", "treatment"], c=(6.8, 8.3), r=(0.9, 1.5))))

    s.t("Meanwhile the backorder team complained that parts with zero stock vanished.",
        "They did not vanish, but the in-stock weight pushes them down far on broad queries. For exact part-number matches I now skip the stock weight.",
        B("python tools/debug_rank.py --query 'atmega328p' --config v2", V(
            "P-20311 ATMEGA328P-AU (stock 0, backorder): rank 9 in v2, rank 1 in v12\nexact-match override: skip stock weight when mpn.exact matches\nafter override: rank 1\n\nrank  id  stock  score  title",
            "{n:>4}  P-{p}  {st:>5}  {sc:>6.2f}  {t}", p=(10000, 99999), st=(0, 900), sc=(3.0, 80.0), t=["ATmega328 nano board", "ISP programmer", "TQFP adapter", "bootloader chip kit", "arduino shield"])),
        B("python eval/run.py --index products_v13b --query-template v2.1 --synonyms synonyms_v1.txt", V(
            "v2.1 (exact-match override): NDCG@10=0.764  part_number 0.806  value+package 0.744  descriptive 0.737  brand 0.719\n\nper query",
            "{q} #{i} {v:.3f}", q=Q, v=(0.3, 1.0))))

    s.t("End of the two weeks. Results?",
        "Conversion is up by a relative 4.3% and the confidence interval excludes zero. Latency stayed inside the budget throughout, so the rule says ship.",
        B("expctl analyze exp-search-v2 --since 2026-11-05T11:20Z", V(
            "exp-search-v2 analysis window 2026-11-05T11:20Z .. 2026-11-15\nsearch_conversion control 7.39% treatment 7.71% relative +4.3% CI [+2.1%, +6.6%] p=0.0002\nrevenue_per_search +3.1% CI [-0.4%, +6.7%]\nzero_result_rate 11.7% -> 4.1%   reformulation 27.1% -> 21.3%   p95 118ms   out_of_stock_top5 8.2%\n\nsegment rows",
            "{d} {c} arm={a} searches={s} conv={v:.2f}%", d=["desktop", "mobile"], c=CAT, a=["control", "treatment"], s=(900, 22000), v=(5.1, 10.4))),
        B("python analytics/exp_slice.py exp-search-v2 --metric search_conversion --by group", V(
            "by query group (relative lift): part_number +9.8%, value_package +5.2%, descriptive -0.6% (not significant), brand +0.9%\n\nquery  control_conv  treatment_conv  searches",
            "{q} #{i}  {a:.2f}  {b:.2f}  {s}", q=Q, a=(3.0, 12.0), b=(3.0, 12.0), s=(100, 4000))))

    s.t("Ship it. Flip the alias.",
        "The alias now points at the new index and the old one is kept for a week for rollback.",
        B("python tools/alias.py --name products --to products_v13b --keep-old 7d", V(
            "alias 'products' -> products_v13b at 2026-11-16T09:05Z; rollback: alias back to products_v12 (retained until 2026-11-23); dual-write stays on until then\n\ntraffic",
            "{t} rps={r} p95={p}ms errors=0", t=at("2026-11-16", 9, 5, 60000), r=(150, 340), p=(80, 135))),
        B("python tools/cluster_health.py", V(
            "status green; heap used 61%; disk used 38% (+1.9 GB with both indices); query cache hit 72%\n\nnode  heap  cpu  disk",
            "es-{n2}  {h}%  {c}%  {d}%", n2=(1, 3), h=(48, 74), c=(8, 55), d=(36, 41))))

    s.t("What's left that's still weak?",
        "Descriptive queries did not move. They probably need embeddings or better product descriptions, which is a separate project.",
        B("python eval/run.py --index products_v13b --query-template v2.1 --group descriptive --worst 80", V(
            "descriptive group: 96 queries, NDCG@10=0.737; 22 queries below 0.4; 61% of their relevant products have descriptions under 40 words\n\nndcg  query",
            "{v:.3f}  {q} for {u}", v=(0.0, 0.6), q=["quiet fan", "waterproof switch", "small speaker", "bendable wire", "tiny screw", "long battery holder"], u=["outdoor box", "3d printer", "robot", "guitar pedal", "aquarium"])),
        B("python analytics/description_length.py --by category", V(
            "median description words: modules 112, semiconductors 34, connectors 18, hardware 9\n\nsku  category  words",
            "P-{p}  {c}  {w}", p=(10000, 99999), c=CAT, w=(2, 160))))

    s.t("Write up the synonym process so merchandising can edit it themselves.",
        "I added a short guide and a check that rejects synonyms which hurt the judged set.",
        R("docs/synonyms.md",
          "Editing synonyms\n1. Add a line to search/synonyms_v1.txt as `short => long` (one direction).\n2. CI runs eval/guard_synonyms.py and fails if NDCG@10 drops by more than 0.005 on any query group.\n3. Changes are live at the next query; no reindex needed.\nNever add led/lead or cap/cape pairs.\n"),
        B("python eval/guard_synonyms.py --candidate synonyms_pr.txt", V(
            "candidate adds 6 synonyms: overall +0.002, worst group delta -0.001 (brand); PASS (limit -0.005)\n\nquery  before  after",
            "{q} #{i}  {a:.3f}  {a:.3f}", q=Q, a=(0.3, 1.0))))


    s.t("Add the part-number suggestions now.",
        "The suggester completes part numbers once someone types a few characters containing a digit. It is noticeably faster to use.",
        B("git diff main -- search/suggest.py && k6 run load/suggest.js -e CONFIG=mpn", V(
            "+    if len(q) >= 3 and any(c.isdigit() for c in q): fields.append(\"mpn.suggest\")\nsuggest with mpn: p50=11ms p95=29ms at 600 rps; index +140MB\n\nsamples",
            "t={i}s prefix={p} took_ms={ms} options={o}", p=["lm3", "ne55", "2n22", "1n41", "atm", "esp3"], ms=(4, 48), o=(1, 8))),
        B("python analytics/suggest_usage.py --since 2026-11-18", V(
            "acceptance for part-number-like input 3.1% -> 14.8%; overall 18.4% -> 21.0% (7 days)\n\ndate shown accepted",
            "2026-11-{d} {s} {a}", d=(18, 24), s=(22000, 46000), a=(3000, 11000))))

    s.t("Backfill the missing structured values too. That was catalogue debt.",
        "I extracted values from titles with a parser and only filled where it was unambiguous. The rest are listed for the catalogue team.",
        B("python audit/extract_values.py --apply --min-confidence 0.98", V(
            "filled 12,906 of 14,882 missing values; 1,976 ambiguous sent to catalogue queue; spot check 200/200 correct\n\nsku parsed confidence",
            "P-{p} {v}{u} {c:.3f}", p=(10000, 99999), v=[1, 10, 22, 47, 100, 470], u=["uF", "nF", "ohm", "kohm"], c=(0.98, 1.0))),
        B("python eval/run.py --index products_v13b --query-template v2.1 --after-backfill", V(
            "after value backfill: NDCG@10=0.779; value+package 0.744 -> 0.801\n\nquery ndcg",
            "{q} #{i} {v:.3f}", q=Q, v=(0.3, 1.0))))

    s.t("Turn on collapsing by part number?",
        "I enabled it for desktop first, with the supplier list expandable under each result.",
        B("expctl start exp-collapse --platform desktop && expctl status exp-collapse", V(
            "exp-collapse RUNNING since 2026-11-25T08:00Z, desktop 50/50, p95 control 109ms treatment 124ms\n\nminute arm searches p95",
            "{t} {a} {s} {p}", t=at("2026-11-25", 8, 0, 60000), a=["control", "treatment"], s=(6, 30), p=(80, 149))),
        B("expctl analyze exp-collapse", V(
            "after 9 days: add_to_cart +1.2% (CI -0.8..+3.2, not significant); supplier expand used in 7.4% of searches\n\nday arm conv",
            "2026-{d} {a} {c:.2f}%", d=["11-26", "11-28", "11-30", "12-02"], a=["control", "treatment"], c=(6.9, 8.4))))

    s.t("Then leave it off for now. Clean up the old index.",
        "The old index is deleted after the retention window and dual writes are off. Disk usage came back down.",
        B("python tools/alias.py --drop products_v12 && python tools/cluster_health.py", V(
            "products_v12 deleted 2026-11-24T09:00Z; dual-write disabled; disk used 34% (was 38%); heap 57%\n\nnode heap disk",
            "es-{n2} {h}% {d}%", n2=(1, 3), h=(45, 70), d=(31, 37))),
        G("products_v12", "search/ tools/ load/", V(
            "no runtime references remain\nhistorical mentions",
            "{d}/{f}_{i}.md:{ln}: compared against products_v12", d=["docs", "eval/notes"], f=["run", "review"], ln=(2, 80))))

    s.t("Set up a weekly relevance report so this doesn't rot.",
        "A scheduled job runs the judged set and the zero-result analysis every Monday and posts a short summary.",
        R(".github/workflows/relevance-weekly.yml",
          "name: relevance-weekly\non:\n  schedule: [{cron: \"0 6 * * 1\"}]\njobs:\n  report:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n      - run: python eval/run.py --index products --fail-under 0.74\n      - run: python analytics/zero_results.py --days 7 --post '#search'\n"),
        B("python eval/run.py --index products --query-template v2.1 && python analytics/zero_results.py --days 7", V(
            "first weekly report: NDCG@10=0.779; zero-result 4.0%; reformulation 21.0%; unjudged top10 27.9% (rising, needs new judgments)\n\ncount query",
            "{c} {q} {s}", c=(10, 300), q=["xiao rp2040", "gan charger 100w", "lifepo4 bms", "stemma qt cable", "ws2815 strip"], s=["", "kit", "module"])))

    s.t("The unjudged share rising: can we fix that?",
        "I sampled the new popular queries for rating. Once rated, the set will reflect what people search now.",
        B("python eval/sample_for_rating.py --n 150 --exclude judged_v3", V(
            "sampled 150 new queries, 1,812 query-product pairs for rating; estimated 2 raters x 4 hours; new file judged_v4_pending.tsv\n\nquery volume",
            "{q} {v}", q=lambda r, i: "%s %s" % (r.choice(["usb4", "lora", "m2.5", "gan", "rs485", "nema17", "ws2812", "ina219"]), r.choice(["module", "cable", "board", "kit", "driver"])), v=(20, 900))),
        B("python eval/agreement.py eval/judged_v4_partial.tsv", V(
            "first 600 pairs rated: weighted kappa 0.69; descriptive 0.49\n\nquery product rater_a rater_b",
            "{q} P-{p} {a} {b}", q=Q, p=(10000, 99999), a=(0, 3), b=(0, 3))))


    s.t("Tell sales what changed, in their terms.",
        "I wrote a short note with before and after examples using their own complaint queries.",
        B("python eval/examples.py --queries complaints.txt --before products_v12 --after products", V(
            "complaint queries: 38; expected part now in top 3 for 34 (before: 9); still failing: 'blue box cap', 'that small 3 pin', 'relay for garage', 'thin red wire'\n\nquery before_rank after_rank",
            "{q} #{i} {a} {b}", q=Q, a=(4, 40), b=(1, 3))))


# Sessions were completed and hashed here; the questions were written afterwards.
FROZEN = "cf8a1fba278941a678ebb0a4624e1b18970c9d30aef438dbf5c660675bcccb62"


def DRAW(n0, n1):
    """A seeded permutation of the tool outputs (flat call index) of each half."""
    r = random.Random("draw-search")
    return [r.sample(range(n0), n0), r.sample(range(n1), n1)]


# (half, draw position, reason) for drawn outputs passed over.
SKIPPED = []

def questions(q):
    q.detail(0, 0, "In the original index mapping, what was the field holding recent sales called?",
        chk("The original products_v12 mapping stored recent sales in the sales_90d field.", r"sales_90d"))
    q.detail(0, 1, "When we diffed the best boost trial against the v13b baseline, how many queries got worse, and where did the 'heat shrink' query end up?",
        chk("49 queries got worse in trial 83 compared with the baseline.", r"(?<![\d.,])49\s*(\w+\s+)?(queries|worse|regress)", r"(worse|regress\w*)\W{0,30}49(?!\d|[.,]\d)"),
        chk("The 'heat shrink' query fell from 0.81 to 0.44.", val("0.44")))
    q.work(0, 2, [(0, 0), (0, 11)], "Make a before/after comparison for the analyzer-only change: MRR before and after, part-number NDCG before and after, recall@50 after, and how big the new index was.",
        chk("Baseline MRR on products_v12 was 0.512.", val("0.512"), r"(?<![\d.])0\.51(?!\d)"),
        chk("MRR with the v13 analyzers was 0.634.", val("0.634"), r"(?<![\d.])0\.63(?!\d)"),
        chk("Baseline part-number NDCG@10 was 0.402.", val("0.402"), r"(?<![\d.])0\.40(?!\d)"),
        chk("Part-number NDCG@10 with the v13 analyzers was 0.611.", val("0.611"), r"(?<![\d.])0\.61(?!\d)"),
        chk("recall@50 with the v13 analyzers was 0.862.", val("0.862"), r"(?<![\d.])(0\.86|86(\.2)?\s*%)(?!\d)"),
        chk("The products_v13 index was 1.1 GB.", r"(?<![\d.])1\.1(0)?\s*G", r"(?<![\d.,])1,?1\d\d\s*MB"))
    q.detail(1, 0, "Just after the A/B test started, what were the p95 latencies for control and for treatment?",
        chk("Right after launch, control p95 latency was 71 ms.", r"(?<![\d.])71\s*(ms\b|\|)", r"control\W{0,30}71(?!\d|\.\d)"),
        chk("Right after launch, treatment p95 latency was 121 ms.", r"(?<![\d.])121(?!\d|\.\d)"))
    q.detail(1, 1, "In the first weekly relevance report, what share of top-10 results had no judgment?",
        chk("The first weekly report showed 27.9% of top-10 results unjudged.", r"(?<![\d.])27\.9", r"(?<![\d.])28\s*%"))
    q.work(1, 2, [(1, 15), (1, 26)], "Write the cutover record for the index switch: when the alias was flipped, until when the old index was to be kept, when it was actually deleted, disk usage before and after deleting it, and the query cache hit rate right after the flip.",
        chk("The alias was switched to products_v13b on 2026-11-16 at 09:05 UTC.", r"09:05"),
        chk("The old index was to be retained until 2026-11-23.", r"2026-11-23", r"\b(Nov(ember)?\.?\s+23|23(rd)?\s+(of\s+)?Nov(ember)?)\b"),
        chk("products_v12 was deleted on 2026-11-24.", r"2026-11-24", r"\b(Nov(ember)?\.?\s+24|24(th)?\s+(of\s+)?Nov(ember)?)\b"),
        chk("Disk usage was 38% while both indices existed.", r"(?<![\d.])38\s*%"),
        chk("Disk usage was 34% after deleting the old index.", r"(?<![\d.])34\s*%"),
        chk("The query cache hit rate right after the flip was 72%.", r"(?<![\d.])72\s*%"))
    q.stated("What did I rule out as a ranking signal, and why?", [(0, 4)],
        chk("Margin must never be used to boost ranking, because legal said results would then have to be labelled as sponsored.", r"margin", r"sponsored"))
    q.stated("What was the rule we agreed for deciding whether to ship the new search?", [(1, 5)],
        chk("Ship only if conversion is up and p95 latency stays under 150 ms; an NDCG improvement alone does not count.", r"conversion", r"150\s*ms"))
    q.absent("What NDCG did the embedding-based prototype reach on the judged set?")


def build():
    return make(globals()).build()
