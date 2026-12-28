"""Battery drain and resets in a cold-chain sensor fleet after a firmware update."""
import random

from ._common2 import B, G, R, V, at, chk, make, val

SID, TITLE, SEED = "firmware", "Sensor fleet battery drain and resets after a firmware update", 109

SITES = ["depot-north", "depot-south", "dairy-hall", "pharma-a", "pharma-b", "reefer-trailers", "freezer-ware"]


def session(s):
    s.t("Customers say sensor batteries that should last years are dying. It started around the 2.7.0 update. Can you confirm from telemetry?",
        "It is real: devices on 2.7.0 lose about 0.41% of battery per day against 0.07% on 2.6.3. Reset counts are up as well.",
        B("python telemetry/fleet_summary.py --days 30", V(
            "fleet summary, last 30 days\nfw     devices  drain_pct_per_day  resets_per_device_week  uplinks_per_hour  est_life_months\n2.6.3     1,912              0.07                    0.02               4.0              46\n2.7.0     6,344              0.41                    1.90               4.9               8\n\nper device sample\ndevice     fw     site             batt_pct  resets_7d",
            "SN-{hex}  {f}  {s:<15} {b:>5}  {r}", f=["2.7.0", "2.7.0", "2.7.0", "2.6.3"], s=SITES, b=(9, 98), r=(0, 7))),
        B("python telemetry/drain_by.py --group site,temp_band --fw 2.7.0", V(
            "2.7.0 drain by temperature band: above 0C 0.19%/day, -20..0C 0.38%/day, below -20C 0.93%/day\nworst site: freezer-ware 0.97%/day\n\nsite  device  temp_c  rssi  drain",
            "{s:<15} SN-{hex}  {t:>5}  {r:>5}  {d:.2f}", s=SITES, t=(-31, 8), r=(-128, -79), d=(0.05, 1.3))))

    s.t("Why would cold make it that much worse? What are the resets?",
        "The reset reason is almost always the watchdog, and it clusters on cold devices. The raw logs show it happening during radio transmission.",
        B("python telemetry/reset_reasons.py --fw 2.7.0 --days 30", V(
            "resets on 2.7.0: 51,780 total\nwatchdog 88.4% | brownout 9.1% | user 0.2% | unknown 2.3%\nwatchdog resets where last_state=radio_tx: 93%; median temperature at reset -22C\n\ndevice  time  reason  last_state  temp_c  vbat_mv",
            "SN-{hex}  {t}  {r:<8}  {st:<9} {tc:>4}  {v}", t=at("2026-11-04", 0, 0, 90000), r=["watchdog"] * 8 + ["brownout"], st=["radio_tx"] * 9 + ["sample", "sleep"], tc=(-31, 4), v=(2480, 3050))),
        B("cat logs/bench/SN-7a31_uart.log", V(
            "device SN-7a31 fw 2.7.0 in climate chamber at -25C\nwatchdog timeout configured 4000 ms; observed radio_tx durations up to 6,140 ms at SF12\n\nuart",
            "{t} [{lvl}] {m}", t=at("2026-11-08", 10, 0, 350), lvl=["I", "I", "D", "W"], m=["radio tx start sf=12 len=34", "radio tx done", "tx wait flag", "sample temp ok", "sleep enter", "wdt feed", "ack timeout, retry", "vbat read"])))

    s.t("Show me what changed in the radio code between those versions.",
        "2.7.0 added confirmed uplinks with retries and waits for completion in a busy loop that never feeds the watchdog. It also keeps the MCU fully awake while waiting.",
        B("git diff v2.6.3..v2.7.0 -- src/radio.c", V(
            "@@ radio_send @@\n-    radio_tx_async(buf, len);\n-    pm_sleep_until(EVT_TX_DONE, 8000);\n+    for (int attempt = 0; attempt < 8; attempt++) {\n+        radio_tx_async(buf, len);\n+        while (!tx_done_flag) { }            /* busy wait, MCU at 64 MHz */\n+        if (wait_ack(3000)) break;\n+    }\nTX_MAX_ATTEMPTS was 1, now 8; confirmed uplinks enabled for every message\n\nother hunks",
            "@@ -{a},{b} +{a},{b} @@ {fn}\n-    {old}\n+    {new}", a=(10, 600), b=(3, 12), fn=["radio_init", "radio_set_region", "radio_stats", "radio_rx"], old=["LOG_DBG(\"rx\");", "uint8_t dr = 5;", "stats.tx++;"], new=["LOG_DBG(\"rx %d\", rssi);", "uint8_t dr = adr_get();", "stats.tx_total++;"])),
        R("src/main.c",
          "void main(void) {\n    wdt_init(WDT_TIMEOUT_MS);          /* 4000 */\n    sensor_init();\n    radio_init(region_from_nvm());\n    for (;;) {\n        wdt_feed();\n        sample_t s = sensor_read();\n        queue_push(&s);\n        if (queue_due()) radio_send_pending();\n        pm_sleep_ms(SAMPLE_PERIOD_MS);\n    }\n}\n"))

    s.t("Measure the current draw. I want numbers, not theory.",
        "On the bench a single 2.7.0 transmission with retries costs many times what 2.6.3 did. The busy wait alone holds several milliamps for seconds.",
        B("python bench/power.py --dut SN-7a31 --fw 2.6.3 --temp -25 --cycles 50", V(
            "fw 2.6.3 @ -25C, 50 cycles\nsleep 3.1 uA | sample 1.9 mA 42 ms | tx 44 mA 1,480 ms | charge per uplink 66 mC | wait state: sleep\n\ncycle  peak_ma  tx_ms  charge_mc",
            "{n:>5}  {p:.1f}  {t}  {c:.1f}", p=(42.0, 47.0), t=(1420, 1540), c=(62.0, 70.0))),
        B("python bench/power.py --dut SN-7a31 --fw 2.7.0 --temp -25 --cycles 50", V(
            "fw 2.7.0 @ -25C, 50 cycles\nsleep 3.2 uA | busy-wait 6.8 mA | tx attempts per uplink mean 3.7 | charge per uplink 291 mC | watchdog resets 11/50\n\ncycle  attempts  wait_ms  charge_mc  reset",
            "{n:>5}  {a}  {w}  {c:.1f}  {r}", a=(1, 8), w=(900, 17000), c=(70.0, 610.0), r=["-", "-", "-", "wdt"])),
        B("python bench/plot_to_csv.py trace_2.7.0.ppk", V(
            "trace summary: vbat sag during tx 2.71 V -> 2.38 V at -25C (brownout threshold 2.30 V); recovery 900 ms\n\nms,current_ma,vbat_v",
            "{ms},{c:.2f},{v:.3f}", ms=lambda r, i: i * 20, c=(0.01, 46.0), v=(2.38, 2.91))))

    s.t("Why do devices retry so much? Are the acks getting lost?",
        "Gateways are hearing the uplinks but the downlink acks mostly fail, because the gateways are duty-cycle limited and cannot acknowledge a whole fleet. Devices then retry for nothing.",
        B("python telemetry/gateway_stats.py --days 7", V(
            "uplinks received 4,118,002; acks requested 100% of 2.7.0 uplinks; acks actually sent 27%; reason for drop: duty cycle limit 91%\nuplink delivery (at least one copy) 98.6%\n\ngateway  site  uplinks  acks_sent  duty_pct",
            "gw-{n2:02d}  {s:<15} {u:>7}  {a:>6}  {d:.1f}", n2=(1, 48), s=SITES, u=(2000, 110000), a=(400, 9000), d=(6.0, 10.0))),
        R("config/network.yaml",
          "region: EU868\nconfirmed_uplinks: true        # enabled in 2.7.0 for 'no lost readings'\nduty_cycle_limit_pct: 10\nadr: false                     # fixed spreading factor\ndefault_sf: 12\nqueue_depth: 96\nbatch_max_readings: 6\n"))

    s.t("Constraint: we cannot lose temperature readings. Pharma customers are audited on gaps, so whatever we do to save power, every sample must eventually arrive.",
        "Understood, no sample may be dropped. Any change has to keep readings queued until they are known to have arrived.",
        R("src/queue.c",
          "#define QUEUE_DEPTH 96            /* 24 h at one sample per 15 min */\n\nbool queue_push(const sample_t *s) {\n    if (q.count == QUEUE_DEPTH) {\n        q.head = (q.head + 1) % QUEUE_DEPTH;   /* overwrites oldest */\n        q.count--;\n        stats.dropped++;\n    }\n    q.items[(q.head + q.count++) % QUEUE_DEPTH] = *s;\n    return true;\n}\n/* queue lives in RAM; lost on reset */\n"),
        B("python telemetry/gaps.py --fw 2.7.0 --days 30", V(
            "readings expected 18,271,000; missing 212,417 (1.16%); 96% of gaps coincide with a reset (RAM queue lost); longest gap 7h45m at SN-c09d in pharma-b\n\ndevice  site  gap_start  minutes",
            "SN-{hex}  {s:<15} {t}  {m}", s=SITES, t=at("2026-10-12", 0, 0, 1800000), m=(15, 120))))

    s.t("So 2.7.0 loses data too, which is what confirmed uplinks were meant to prevent. What's the design that fixes all of it?",
        "Keep the queue in flash, send unconfirmed and batched, and have the server report missing sequence numbers so only those are resent. The radio wait goes back to sleeping.",
        B("python sim/protocol.py --designs confirmed,unconfirmed,gapfill --loss 0.014 --days 90", V(
            "design        charge_mc_per_day  delivered_pct  est_life_months\nconfirmed(2.7.0)          27900          98.84                8\nunconfirmed                6300          98.60               47\ngapfill                    6650          100.00              44\n\nrun details",
            "run {i} design={d} seed={s} delivered={p:.3f}", d=["confirmed", "unconfirmed", "gapfill"], s=(1, 999), p=(98.2, 100.0))),
        B("python sim/flash_wear.py --writes-per-day 96 --page-size 4096", V(
            "flash queue: 16 pages ring, 2,688 records capacity (28 days); erase cycles per page per year 2.1; rated 10,000\n\nday  page  erases",
            "{n:>5}  {p}  {e}", p=(0, 15), e=(0, 3))))

    s.t("Can the server side actually do gap detection?",
        "Yes, each payload already carries a sequence number and the ingest service only needs to record holes and queue a downlink request.",
        G("seq", "ingest/", V(
            "ingest/decode.py:41:    seq = int.from_bytes(payload[0:2], \"big\")\ningest/store.py:88:    # seq stored but never checked\nother references",
            "ingest/{f}_{i}.py:{ln}:    {c}", f=["decode", "export", "alerts"], ln=(10, 300), c=["row['seq'] = seq", "order_by('seq')", "# seq wraps at 65536"])),
        B("psql \"$TELEMETRY_RO\" -f sql/seq_wrap.sql", V(
            "max uplinks per device per year 35,040; 16-bit sequence wraps after 1.87 years; devices older than that: 402\n\ndevice  first_seen  last_seq  wraps",
            "SN-{hex}  202{y}-{m:02d}-01  {s}  {w}", y=(3, 6), m=(1, 12), s=(0, 65535), w=(0, 1))))

    s.t("Estimate the battery already lost. Which customers need replacements?",
        "A few hundred devices are projected to die within two months. Most of them are in the freezer sites.",
        B("python telemetry/forecast.py --horizon 180", V(
            "devices projected below 10% within 60 days: 412; within 180 days: 1,907\nby site (60d): freezer-ware 268, reefer-trailers 91, pharma-b 31, others 22\n\ndevice  site  batt_pct  days_left",
            "SN-{hex}  {s:<15} {b:>3}  {d}", s=["freezer-ware", "freezer-ware", "reefer-trailers", "pharma-b"], b=(9, 60), d=(5, 180))),
        B("python ops/replacement_cost.py --devices 412", V(
            "battery pack 6.80 EUR, site visit 140 EUR per 25 devices; 412 devices => 5,101.60 EUR; lead time on packs 3 weeks\n\nsite  batch  devices  cost_eur",
            "{s:<15} batch {n}  {d}  {c:.2f}", s=SITES, d=(1, 25), c=(146.8, 310.0))))


    s.t("Is this all hardware revisions, or only some boards?",
        "Both board revisions drain faster on 2.7.0, but revision B resets far more in the cold. Rev B has a different regulator with a higher dropout.",
        B("python telemetry/by_hwrev.py --fw 2.7.0", V(
            "hw_rev devices drain_pct_day resets_per_week_below_-20C\nrevA 2,101 0.37 2.1\nrevB 4,243 0.43 5.8\n\nsample",
            "SN-{hex} rev{h} {s} drain={d:.2f} resets={r}", h=["A", "B", "B"], s=SITES, d=(0.05, 1.2), r=(0, 9))),
        R("hw/BOM_diff_revA_revB.md",
          "| ref | rev A | rev B |\n|-----|-------|-------|\n| U3 regulator | TPS62840 (dropout 80 mV @ 45 mA) | AP2112K (dropout 250 mV @ 45 mA) |\n| C14 bulk cap | 220 uF | 100 uF |\n| Y1 | 32.768 kHz, 20 ppm | same |\n"))

    s.t("Could a bigger capacitor or a regulator change matter for the ones already out there?",
        "Not for deployed units, since nobody is going to rework sensors in freezers. It is worth changing for the next production run.",
        B("python bench/cap_sim.py --regulator AP2112K --cap 100,220,470 --temp -25", V(
            "rev B at -25C, 44 mA tx: cap_uF min_vbat_mcu\n100 2.38\n220 2.47\n470 2.55\nbrownout 2.30\n\nwaveform",
            "cap={c} t_ms={i} v={v:.3f}", c=[100, 220, 470], v=(2.38, 2.91))),
        B("python ops/inventory.py --sku sensor_v2", V(
            "rev B units in warehouse not yet shipped: 1,150; next production run 2027-01, 5,000 units\n\nlot qty status",
            "LOT-{n2} {q} {s}", n2=(2400, 2699), q=(10, 250), s=["shipped", "shipped", "warehouse"])))

    s.t("How did 2.7.0 get through release testing?",
        "The power test ran at room temperature with the radio at a low spreading factor, where transmissions are short and acks usually arrive.",
        R("ci/power_test.yaml",
          "temp_c: 22\nspreading_factor: 7\nduration_min: 30\ngateway: bench-gw (no duty limit)\npass_if:\n  avg_current_ua_max: 60\n"),
        B("cat ci/reports/release-2.7.0.json | python -m json.tool | head -200", V(
            "release 2.7.0 gates: avg_current_ua 41.2 (limit 60) PASS; unit tests 188/188; soak: skipped (approved by role=release-manager)\n\nunit tests",
            "test_{m}_{k}[{i}] passed {ms}ms", m=["radio", "queue", "sensor", "pm"], k=["init", "send", "retry", "timeout"], ms=(1, 90))))

    s.t("What does a confirmed uplink cost the gateways? I wonder if other customers on the same network suffer.",
        "Shared gateways are pinned at their duty limit for long stretches, which also delays downlinks for the other device types on them.",
        B("python telemetry/gateway_neighbors.py --days 7", V(
            "shared gateways: 11; hours per day at duty limit: median 14; other tenants' downlink delay p95 9m40s (was 3s before 2.7.0)\n\ngateway hour duty delayed",
            "gw-{g:02d} 2026-11-{d:02d}T{h:02d} {u:.1f}% {n2}", g=(1, 11), d=(1, 7), h=(0, 23), u=(6.0, 10.0), n2=(0, 400))),
        B("python ops/tickets.py --tag gateway --since 2026-10-01", V(
            "gateway tickets from other tenants: 6 since 2.7.0 rollout (0 in the month before)\n\nticket date summary",
            "NT-{n2} 2026-{m}-{d:02d} {s}", n2=(400, 499), m=[10, 11], d=(1, 28), s=["actuator slow to respond", "config downlink timed out", "join accept delayed"])))

    s.t("Can we change anything server side right now, before a new firmware?",
        "Yes: the network server can stop honouring confirmations selectively and instead ack with short downlinks, or we can push the retry count down by downlink. The second is supported by 2.7.0.",
        G("CMD_SET|downlink", "src/", V(
            "src/downlink.c:33:    case CMD_SET_TX_ATTEMPTS:  cfg.tx_max_attempts = buf[1]; break;\nsrc/downlink.c:36:    case CMD_SET_PERIOD:       cfg.sample_period_s = get_u16(&buf[1]); break;\nsrc/downlink.c:40:    case CMD_SET_SF:           cfg.sf = buf[1]; break;\nother hits",
            "src/{f}.c:{ln}:    {c}", f=["downlink", "radio", "nvm"], ln=(10, 300), c=["downlink_parse(buf, len);", "nvm_store(&cfg);", "/* downlink window RX2 */"])),
        B("python ops/downlink.py --cmd SET_TX_ATTEMPTS=2 --fleet 2.7.0 --dry-run", V(
            "dry run: 6,344 devices, delivery over 3 days within duty budget; expected charge per uplink -41%\n\nschedule",
            "day {d} gw-{g:02d} devices={n2}", d=(1, 3), g=(1, 48), n2=(10, 90))))

    s.t("Do it for a small group first.",
        "On the trial group the retries fell as expected and resets dropped, though not to zero.",
        B("python ops/downlink.py --cmd SET_TX_ATTEMPTS=2 --group pharma-b --limit 200", V(
            "sent 200, confirmed applied 188 after 48h\n\ndevice sent applied",
            "SN-{hex} 2026-11-09 {a}", a=["yes"] * 15 + ["pending"])),
        B("python telemetry/compare.py --group trial_tx2 --hours 72", V(
            "trial vs control 72h: uplink attempts 3.6 -> 1.7; resets/device/week 1.90 -> 0.71; drain 0.41 -> 0.24 %/day\n\ndevice group attempts",
            "SN-{hex} {g} {a:.1f}", _x=lambda r, i: (lambda g: {"g": g, "a": r.uniform(1.0, 2.4) if g == "trial" else r.uniform(2.8, 4.4)})(r.choice(["trial", "control"])))))

    s.t("Roll that downlink to the whole 2.7.0 fleet.",
        "It is out to the fleet. This buys time while the real fix is built.",
        B("python ops/downlink.py --cmd SET_TX_ATTEMPTS=2 --fleet 2.7.0", V(
            "sent 6,344 over 2026-11-13..15, applied 6,102 (96.2%), pending 242 (offline)\n\nbatch gateway applied",
            "batch {n} gw-{g:02d} {a}", g=(1, 48), a=(20, 140))),
        B("python telemetry/fleet_summary.py --days 3", V(
            "after mitigation (3 days): 2.7.0 drain 0.25 %/day, resets 0.74/device/week, missing readings 0.71%\n\ndevice site drain",
            "SN-{hex} {s} {d:.2f}", s=SITES, d=(0.05, 0.6))))

    s.t("Update the customer status note with where we are.",
        "I drafted it: cause identified, mitigation applied, fix in progress, and replacements for the worst units.",
        R("comms/status_2026-11-16.md",
          "We have identified why sensor batteries drained faster after firmware 2.7.0 and applied a remote change on 13-15 November that slows the drain.\nA firmware fix follows. We will replace battery packs in the most affected sensors at no cost.\n"),
        B("python ops/customers.py --affected", V(
            "customers affected: 214; with freezer deployments 37; with contractual uptime clauses 9\n\ncustomer devices sites",
            "C-{n2} {d} {s}", n2=(100, 999), d=(1, 400), s=(1, 12))))


    s.t("Put the findings in one root cause note before we implement.",
        "The note covers the busy wait, the retry storm from missing acks and the RAM queue, with the measurements for each.",
        B("cat docs/rca/2.7.0.md; python telemetry/attribution.py --fw 2.7.0", V(
            "attribution of extra drain: retries 68%, busy-wait current 27%, extra sensor wakeups 5%\n\ndevice extra_mah_day retries_share",
            "SN-{hex} {m:.2f} {r:.2f}", m=(0.1, 9.0), r=(0.4, 0.85))))

    s.second_half()

    s.t("Implement it. Start with the radio wait and the watchdog.",
        "The radio wait sleeps until the interrupt again and the send path feeds the watchdog between attempts. Confirmed uplinks are off.",
        B("git diff main -- src/radio.c config/network.yaml && west build -b sensor_v2 -d build", V(
            "-        while (!tx_done_flag) { }\n+        pm_sleep_until(EVT_TX_DONE, 8000);\n+        wdt_feed();\n-confirmed_uplinks: true\n+confirmed_uplinks: false\nbuild ok: FLASH 214,880 B (83.9% of 256 KB)  RAM 41,216 B (62.9%)\n\nbuild log",
            "[{n}/412] Building C object {d}/{f}{i}.c.obj", d=["src", "drivers", "kernel", "lib/radio", "modules/crypto"], f=["radio", "queue", "pm", "spi", "timer"])),
        B("python bench/power.py --dut SN-7a31 --fw 2.7.1-rc1 --temp -25 --cycles 200", V(
            "fw 2.7.1-rc1 @ -25C, 200 cycles: charge per uplink 68 mC; attempts 1.0; watchdog resets 0; min vbat 2.37 V\n\ncycle  tx_ms  charge_mc  vbat_min",
            "{n:>5}  {t}  {c:.1f}  {v:.2f}", t=(1420, 1540), c=(63.0, 73.0), v=(2.37, 2.52))))

    s.t("That voltage sag is still close to brownout in deep cold. Anything we can do?",
        "Lowering transmit power by a couple of dB keeps link margin at these sites and reduces the sag noticeably. I would make it temperature dependent.",
        B("python bench/txpower_sweep.py --temp -30", V(
            "-30C sweep\ntx_dbm  peak_ma  vbat_min  link_margin_db\n14         44.1      2.31             19\n12         36.5      2.39             17\n10         30.2      2.46             15\nbrownout threshold 2.30\n\nshots",
            "shot {i} dbm={p} vbat_min={v:.2f}", p=[10, 12, 14], v=(2.31, 2.5))),
        B("python telemetry/link_margin.py --by site --percentile 5", V(
            "5th percentile link margin (dB): depot-north 14, depot-south 17, dairy-hall 11, pharma-a 12, pharma-b 9, reefer-trailers 4, freezer-ware 8\n\ndevice  site  margin_db  sf",
            "SN-{hex}  {s:<15} {m}  12", s=SITES, m=(4, 31))),
        R("src/txpower.c",
          "int tx_power_dbm(int temp_c, int margin_db) {\n    if (temp_c > -20) return 14;\n    if (margin_db < 8) return 14;      /* never trade a weak link for voltage */\n    return 12;\n}\n"))

    s.t("Now the persistent queue.",
        "The queue lives in a flash ring now and records are only freed once the server's watermark passes them. Power-cut tests recover everything.",
        R("src/flash_queue.c",
          "#define FQ_PAGES 16\n#define REC_SIZE 24\ntypedef struct { uint16_t seq; uint16_t crc; sample_t s; } rec_t;\n\nint fq_push(const sample_t *s) {\n    rec_t r = { .seq = next_seq++, .s = *s };\n    r.crc = crc16(&r.s, sizeof r.s);\n    if (page_full(write_page)) advance_page();      /* only erases pages below the ack watermark */\n    return flash_write(write_addr(), &r, sizeof r);\n}\nvoid fq_ack_watermark(uint16_t seq) { watermark = seq; }\n"),
        B("python bench/powercut.py --cycles 500", V(
            "500 random power cuts during write/erase: records written 48,000, recovered 48,000, corrupt 0; boot recovery time max 38 ms\n\ncycle  cut_at_ms  recovered  boot_ms",
            "{n:>5}  {c}  {r}  {b}", c=(1, 900), r=(96, 2688), b=(9, 38))))

    s.t("And the server side gap fill.",
        "Ingest records missing sequence numbers and sends at most one request downlink per device per day. A replay of last month's gaps shows the requests stay well within gateway limits.",
        B("git diff main -- ingest/ && pytest ingest -q", V(
            "+    holes = missing_ranges(device, seq)        # handles 16-bit wrap\n+    if holes and not requested_today(device): schedule_downlink(device, holes[:4])\n57 passed in 6.73s\n\ncases",
            "ingest/test_gapfill.py::test_{k}[{n}] PASSED", k=["wrap", "reorder", "duplicate", "multi_hole"])),
        B("python sim/replay_gapfill.py --month 2026-11", V(
            "replay: holes 212,417 readings across 4,880 devices; downlinks needed 31,220 (1,041/day); peak gateway duty 2.3% (limit 10%)\n\nday  gateway  downlinks  duty",
            "2026-11-{d:02d}  gw-{g:02d}  {n2}  {u:.2f}%", d=(1, 30), g=(1, 48), n2=(1, 80), u=(0.1, 2.3))))

    s.t("How do we test the whole thing before touching customers?",
        "I ran a soak with devices in the chamber and on the roof for a week. There were no resets and every reading arrived.",
        B("python bench/soak_report.py --run SOAK-19", V(
            "SOAK-19: 24 devices (12 at -25C, 12 ambient), 7 days, fw 2.7.1-rc2\nresets 0; readings expected 16,128 received 16,128; gap-fill requests 9; mean drain 0.072%/day cold, 0.051% ambient\n\ndevice  loc  uplinks  drain  resets",
            "SN-{hex}  {l}  {u}  {d:.3f}  0", l=["chamber", "roof"], u=(660, 690), d=(0.045, 0.085))))

    s.t("Rollout plan: nobody gets an OTA update while their battery is under 25%. A failed flash on a dying cell bricks the unit and we'd have to replace the whole sensor.",
        "Agreed, devices under 25% are excluded from OTA and will get the new firmware when their pack is swapped. I will enforce it in the campaign filter.",
        B("python ops/ota_eligibility.py --fw 2.7.1", V(
            "devices on 2.7.0: 6,344; eligible (battery >= 25%): 5,706; excluded for battery: 638; offline >7d: 51\nOTA image delta 41,872 B, 214 fragments, est 0.9% battery per update at -25C\n\ndevice  site  batt  eligible",
            "SN-{hex}  {s:<15} {b}  {e}", s=SITES, _b=lambda r, i: (lambda b: {"b": b, "e": "yes" if b >= 25 else "no"})(r.randint(9, 99)))),
        R("ops/campaigns/ota_2_7_1.yaml",
          "firmware: 2.7.1\nfilter: {current: \"2.7.0\", min_battery_pct: 25, seen_within_days: 7}\nwaves:\n  - {name: canary, devices: 60}\n  - {name: wave1, percent: 10}\n  - {name: wave2, percent: 40}\n  - {name: rest, percent: 100}\nhalt_if: {resets_per_device_day: 0.05, update_failure_pct: 1.0}\n"))

    s.t("Start the canary.",
        "The canary is complete: all devices updated on the first attempt and none has reset since.",
        B("otactl campaign start ota_2_7_1 --wave canary && otactl campaign status", V(
            "wave canary: 60 targeted, 60 updated, 0 failed, median transfer 5h12m, max 19h40m\n\ndevice  site  started  duration_h  result",
            "SN-{hex}  {s:<15} {t}  {d:.1f}  ok", s=SITES, t=at("2026-12-02", 8, 0, 60000), d=(3.1, 19.6))),
        B("python telemetry/compare.py --wave canary --hours 72", V(
            "canary vs matched 2.7.0 controls, 72h: resets 0 vs 49; drain 0.08 vs 0.40 %/day; readings missing 0 vs 214; uplinks/h 4.0 vs 4.9\n\ndevice  group  resets  missing",
            "SN-{hex}  {g}  {r}  {m}", _g=lambda r, i: (lambda g: {"g": g, "r": 0 if g == "canary" else r.randint(0, 4), "m": 0 if g == "canary" else r.randint(0, 12)})(r.choice(["canary", "control"])))))

    s.t("Go to wave 1.",
        "Wave 1 finished with a small number of failed transfers, all at the trailer site where links are weakest. They retried successfully.",
        B("otactl campaign start ota_2_7_1 --wave wave1 && otactl campaign status --failures", V(
            "wave1: 565 targeted, 561 updated, 4 failed first attempt (0.71%), all reefer-trailers, all succeeded on retry; bricked 0\n\ndevice  site  attempt  result  rssi",
            "SN-{hex}  {s:<15} {a}  ok  {r}", s=SITES, a=[1, 1, 1, 1, 2], r=(-124, -82))),
        B("python telemetry/reset_reasons.py --fw 2.7.1 --days 7", V(
            "2.7.1 resets in 7 days: 3 total (watchdog 0, brownout 3), all below -28C on devices under 30% battery\n\ndevice  time  reason  temp_c  batt",
            "SN-{hex}  {t}  healthy-uplink  {tc}  {b}", t=at("2026-12-07", 0, 0, 3600000), tc=(-31, 6), b=(26, 98))))

    s.t("Roll out the rest and tell me where we end up.",
        "The full rollout is done apart from the excluded low-battery units and a few offline ones. Fleet drain is close to the old level.",
        B("otactl campaign status ota_2_7_1", V(
            "campaign complete 2026-12-18: updated 5,698 of 5,706 eligible; 8 unreachable; excluded 638 (battery); bricked 0\n\nwave  day  updated",
            "rest  2026-12-{d:02d}  batch {i}: {u}", d=(9, 18), u=(20, 160))),
        B("python telemetry/fleet_summary.py --days 7", V(
            "fw     devices  drain_pct_per_day  resets_per_device_week  uplinks_per_hour  missing_readings_pct\n2.7.1     5,698              0.08                  0.001               4.0              0.00\n2.7.0       646              0.39                   1.84               4.9              1.12\n\nper device sample",
            "SN-{hex}  {f}  {s:<15} {b}", f=["2.7.1"] * 8 + ["2.7.0"], s=SITES, b=(10, 96))))

    s.t("What do we change so this doesn't ship again?",
        "The release pipeline now runs a cold-chamber power test with a charge budget and a soak with resets counted. Either one failing blocks the release.",
        R("ci/release_gates.yaml",
          "gates:\n  power_cold:\n    temp_c: -25\n    max_charge_per_uplink_mc: 90\n  soak:\n    days: 7\n    devices: 24\n    max_resets: 0\n    max_missing_readings: 0\n  size:\n    max_flash_pct: 90\n"),
        B("python ci/run_gates.py --fw 2.7.0", V(
            "retroactive check of 2.7.0: power_cold FAIL (291 mC > 90); soak FAIL (resets 37, missing 1,204); size PASS\n\nsoak event  device  detail",
            "{n:>4}  SN-{hex}  {d}", d=["watchdog reset", "gap 30 min", "gap 45 min", "brownout reset"])))


    s.t("The ambient drain in the soak looks lower than 2.6.3 ever was. Is that right?",
        "It is, because batching sends fewer, fuller packets. The fleet average will settle higher than the soak since field links are worse.",
        B("python bench/airtime.py --fw 2.6.3,2.7.1", V(
            "fw uplinks_per_day bytes_per_uplink airtime_s_per_day\n2.6.3 96 14 142\n2.7.1 24 41 71\n\nuplink log",
            "{t} fw={f} len={l} airtime_ms={a}", t=at("2026-11-27", 0, 0, 400000), f=["2.6.3", "2.7.1"], l=(12, 51), a=(1100, 2900))),
        R("src/batch.c",
          "#define BATCH_MAX 4\n#define BATCH_AGE_MS (60 * 60 * 1000)\n\nbool batch_due(void) {\n    return fq_unsent() >= BATCH_MAX || fq_oldest_age_ms() >= BATCH_AGE_MS || alarm_pending();\n}\n"))

    s.t("Alarms: with batching, is a temperature excursion still reported immediately?",
        "Yes, an excursion bypasses batching and is sent right away. I added a test for the threshold crossing.",
        B("pytest tests/hil/test_alarm_latency.py -v", V(
            "alarm latency over 200 excursions: median 3.1 s, p95 5.8 s, max 9.4 s; all delivered\n\ncases",
            "test_alarm_latency[{n}-{t}C] PASSED {s:.1f}s", t=[-18, -15, 2, 8, 25], s=(1.5, 9.4))),
        B("psql \"$TELEMETRY_RO\" -c \"select device, ts, temp_c, latency_s from alarms where fw='2.7.1' order by ts desc limit 200\"", V(
            "alarms from canary devices: 61, max latency 8.9 s\n\ndevice time temp latency_s",
            "SN-{hex} {t} {tc:.1f} {l:.1f}", t=at("2026-12-03", 0, 0, 5400000), tc=(-15.0, 12.0), l=(1.5, 8.9))))

    s.t("Schedule the replacements for the units already too low.",
        "The visits are planned by site with the worst ones first.",
        B("python ops/schedule_replacements.py --days-left 60", V(
            "412 devices: 17 site visits between 2026-12-07 and 2027-01-15; freezer-ware first (268 devices, 11 visits)\n\nvisit date site devices",
            "V-{n:02d} 2026-12-{d:02d} {s} {c}", d=(7, 23), s=["freezer-ware", "reefer-trailers", "pharma-b"], c=(4, 30))),
        B("python ops/parts_order.py --sku BAT-AA-LITH --qty 450", V(
            "PO-7731: 450 packs at 6.80 = 3,060.00 EUR, delivery 2026-12-04\n\nstock movements",
            "{t} {k} qty={q}", t=at("2026-11-20", 8, 0, 3600000), k=["reserve", "receive", "ship"], q=(1, 50))))

    s.t("The new production run: what changes on the board?",
        "A lower-dropout regulator and a larger bulk capacitor, matching what rev A had. I wrote the change order.",
        R("hw/ECO-0142.md",
          "ECO-0142 (sensor_v2 rev C)\n- U3: AP2112K -> TPS62840\n- C14: 100 uF -> 220 uF\n- No layout change to RF section; antenna retest not required\nEffective: January 2027 production run. Warehouse rev B units ship with firmware 2.7.1 preloaded.\n"),
        B("python ops/preflash.py --lot warehouse --fw 2.7.1", V(
            "1,150 warehouse units flashed and verified; 3 failed verification and were quarantined\n\nunit result crc",
            "SN-{hex} {r} {hex}", r=["ok"] * 60 + ["fail"])))

    s.t("One month on. Anything regressing?",
        "No resets from the watchdog since rollout, and gap-filled readings are trickling in as expected.",
        B("python telemetry/gaps.py --fw 2.7.1 --days 30", V(
            "readings expected 16,416,000; initially missing 231,004; recovered by gap fill 231,004; permanently missing 0\n\ndevice gap_minutes recovered_after_h",
            "SN-{hex} {m} {h:.1f}", m=(15, 90), h=(0.5, 30.0))),
        B("python telemetry/forecast.py --horizon 365 --fw 2.7.1", V(
            "median projected life 44 months; devices projected under 12 months: 188 (all previously drained under 2.7.0)\n\ndevice batt months",
            "SN-{hex} {b} {m}", b=(12, 96), m=(5, 52))))


    s.t("Are gateway neighbours back to normal?",
        "Shared gateways are no longer pinned and other tenants' downlinks are quick again.",
        B("python telemetry/gateway_neighbors.py --days 7", V(
            "shared gateways: 11; hours per day at duty limit: 0; other tenants downlink delay p95 4s\n\ngateway hour duty delayed",
            "gw-{g:02d} 2026-12-{d:02d}T{h:02d} {u:.1f}% {n2}", g=(1, 11), d=(19, 25), h=(0, 23), u=(0.4, 3.0), n2=(0, 2))))

    s.t("Close out the customer communication.",
        "Affected customers got a final note with their own device figures, and the replacement schedule.",
        B("python comms/send_final.py --affected", V(
            "final notices sent to 214 customers; bounced 3; replacement visits still open 4 of 17\n\ncustomer status",
            "C-{n2} {s}", n2=(100, 999), s=["delivered", "delivered", "opened"])))

    s.t("Add a fleet alert so drain creeping up gets noticed.",
        "An alert now watches median daily drain per firmware version and pages when it rises well above the usual level.",
        R("monitoring/fleet_alerts.yaml",
          "alerts:\n  - name: DrainRegression\n    expr: median_drain_pct_per_day by (fw) > 0.12\n    for: 48h\n  - name: ResetRate\n    expr: resets_per_device_week by (fw) > 0.1\n    for: 24h\n  - name: DutyPinned\n    expr: gateway_duty_pct > 8\n    for: 2h\n"),
        B("python monitoring/backtest.py --alerts fleet_alerts.yaml --since 2026-09-01", V(
            "backtest: DrainRegression would have fired 2026-10-06 for 2.7.0 (first complaint 2026-10-29)\n\nday fw median_drain",
            "2026-10-{d:02d} {f} {m:.3f}", d=(1, 31), f=["2.6.3", "2.7.0"], m=(0.06, 0.45))))


# Sessions were completed and hashed here; the questions were written afterwards.
FROZEN = "fb35306ba90c6c58c6e6044b16552bc5e000e835dea863440e54e5597013f8b6"


def DRAW(n0, n1):
    """A seeded permutation of the tool outputs (flat call index) of each half."""
    r = random.Random("draw-firmware")
    return [r.sample(range(n0), n0), r.sample(range(n1), n1)]


# (half, draw position, reason) for drawn outputs passed over.
SKIPPED = []

def questions(q):
    q.detail(0, 0, "In the 72-hour trial where we limited devices to two transmit attempts, what did daily drain and weekly resets per device come to for the trial group?",
        chk("The trial group drained 0.24% of battery per day.", val("0.24")),
        chk("The trial group had 0.71 resets per device per week.", val("0.71")))
    q.detail(0, 1, "What temperature and spreading factor did the old release power test run at?",
        chk("The 2.7.0 release power test ran at 22 degrees C.", r"(?<![\d.\-])22\s*(\u00b0|deg|C\b)", r"temp\w*\W{0,20}22(?!\d|\.\d)"),
        chk("The old power test used spreading factor 7.", r"\bSF\s*7\b", r"spreading[ _]factor\W{0,20}7\b"))
    q.work(0, 2, [(0, 26), (0, 9)], "Write the note to the network operator about the shared gateways: how many are affected, how many hours a day they sat at the duty limit, the other tenants' downlink delay during the problem, how many tickets those tenants raised, what share of requested acks we actually got sent, and what share of dropped acks was due to the duty limit.",
        chk("11 gateways are shared with other tenants.", r"(?<![\d.,])11\s+(shared\s+)?gateways", r"(shared\s+)?gateways\W{0,30}11(?![\d\-]|[.,]\d)"),
        chk("Shared gateways were at their duty limit a median of 14 hours per day.", r"(?<![\d.,])14\s*(h\b|hr|hours?)", r"hours\W[^\n]{0,40}(?<![\d.])14(?!\d|\.\d)"),
        chk("Other tenants' p95 downlink delay was 9 minutes 40 seconds.", r"(?<![\d])9\s*(m|min|mins|minutes?)[\s,]*(and\s*)?40", r"(?<![\d:])9:40(?!\d)", r"(?<![\d.])580\s*s"),
        chk("Other tenants raised 6 gateway tickets since the 2.7.0 rollout.", r"(?<![\d.,])(6|six)\s+(\w+\s+){0,2}tickets", r"tickets\b[^\n\d]{0,40}(?<![\d.,])(6|six)(?!\d|[.,]\d)"),
        chk("Only 27% of requested acks were actually sent.", r"(?<![\d.])27\s*%"),
        chk("91% of dropped acks were due to the duty cycle limit.", r"(?<![\d.])91\s*%"))
    q.detail(1, 0, "How did wave 1 of the OTA go: how many devices were targeted, and how many failed on the first attempt?",
        chk("Wave 1 targeted 565 devices.", val("565")),
        chk("4 devices (0.71%) failed the first update attempt in wave 1.", r"(?<![\d.])0\.71\s*%", r"(?<![\d.,])(4|four)\s+(\w+\s+){0,2}fail", r"fail\w*[^\n\d]{0,40}(?<![\d.])(4|four)(?!\d|\.\d)"))
    q.detail(1, 1, "After the full rollout, how many devices were still on 2.7.0, and what was the daily drain on those on 2.7.1?",
        chk("646 devices were still on 2.7.0 after the rollout.", val("646")),
        chk("Devices on 2.7.1 drained 0.08% of battery per day after the full rollout.", val("0.08")))
    q.work(1, 2, [(1, 12), (1, 11)], "Write the canary sign-off: how many devices were in it, median and longest transfer time, resets in the matched control group, the control group's daily drain, and how many readings the controls were missing.",
        chk("The canary wave contained 60 devices.", r"(?<![\d.,:])60\s+(\w+\s+)?(devices|targeted|updated|units|sensors)", r"(devices|targeted|canary)\W{0,20}60(?!\d|[.,]\d)"),
        chk("The median transfer time in the canary was 5h12m.", r"(?<!\d)5\s*(h|hr|hrs|hours?)[\s,]*(and\s*)?12\s*(m|min)", r"(?<![\d:])5:12(?!\d)", r"(?<![\d.])5\.2\s*h"),
        chk("The longest transfer time in the canary was 19h40m.", r"(?<!\d)19\s*(h|hr|hrs|hours?)[\s,]*(and\s*)?40\s*(m|min)", r"(?<![\d:])19:40(?!\d)", r"(?<![\d.])19\.7\s*h"),
        chk("The matched 2.7.0 controls had 49 resets in 72 hours.", r"(?<![\d.,])49(?!\d|[.,]\d)"),
        chk("The matched controls drained 0.40% of battery per day.", r"(?<![\d.])0?\.40?\s*%"),
        chk("The matched controls were missing 214 readings.", val("214")))
    q.stated("What did I say we absolutely cannot lose, and why does it matter?", [(0, 5)],
        chk("No temperature readings may be lost, because pharma customers are audited on gaps; every sample must eventually arrive.", r"reading|sample", r"audit"))
    q.stated("Which devices are excluded from the over-the-air update, and why?", [(1, 5)],
        chk("Devices with battery under 25% are not updated over the air, because a failed flash on a dying cell bricks the sensor.", r"25\s*%", r"brick"))
    q.absent("What did the certification lab measure for radio emissions on the new firmware?")


def build():
    return make(globals()).build()
