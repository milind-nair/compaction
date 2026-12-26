"""Shrinking a web app bundle and fixing accessibility problems."""
import json

from ._common import (Scenario, bash, chk, codes, dec, grep, hexid, jsonl_array, lit, num, pick,
                      read, rows)

ROUTES = ["/dashboard", "/bookings", "/bookings/new", "/guests", "/rooms", "/reports", "/settings", "/login"]
COMPS = ["DatePicker", "GuestTable", "BookingForm", "RoomCard", "Sidebar", "Toast", "Modal", "FilterBar",
         "Avatar", "Pagination", "RateEditor", "ExportMenu"]
RULES = ["color-contrast", "label", "button-name", "aria-required-attr", "heading-order", "region",
         "image-alt", "link-name", "aria-valid-attr-value", "tabindex"]


def modules(header, mid=(), w=1.0):
    def row(rng, i):
        pkg = pick(rng, ["@floating-ui", "date-fns", "react-aria", "zod", "immer", "@tanstack", "classnames", "@emotion", "uuid"])
        return "  %6.1f kB  %5.1f kB gz  node_modules/%s/%s/%s%d.js" % (
            rng.uniform(0.4, 38), rng.uniform(0.2, 11), pkg, pick(rng, ["dist", "esm", "lib"]),
            pick(rng, ["index", "core", "utils", "locale", "hooks"]), i)
    return rows(header, row, mid=mid, w=w)


def axe(meta, rule_weights, w=1.0):
    def item(rng, i):
        return {"id": pick(rng, rule_weights), "impact": pick(rng, ["serious", "serious", "moderate", "critical"]),
                "route": pick(rng, ROUTES), "target": [".%s > .%s-%d" % (
                    pick(rng, COMPS).lower(), pick(rng, ["btn", "cell", "field", "icon", "title"]), rng.randrange(40))],
                "helpUrl": "https://docs.example.test/a11y/rules"}
    return jsonl_array(meta, "nodes", item, w=w)


def asset(rng, name, lo, hi, ratio):
    size = rng.uniform(lo, hi)
    return "dist/assets/%s-%s  %.2f kB \u2502 gzip: %.2f kB" % (
        name, hexid(rng, 6), size, size * ratio * rng.uniform(0.85, 1.15))


def test_out(header, mid=(), tail="", w=1.0):
    def row(rng, i):
        return " \u2713 src/components/%s/%s.%s.test.tsx > %s %d (%d ms)" % (
            pick(rng, COMPS), pick(rng, COMPS), pick(rng, ["render", "keyboard", "a11y", "state"]),
            pick(rng, ["renders", "handles focus", "updates value", "announces change"]), i, rng.randrange(2, 400))
    return rows(header, row, mid=mid, tail=tail, w=w)


def build(seed=61):
    s = Scenario("frontend", "Bundle size and accessibility cleanup", seed)

    s.turn("start", "Our booking app feels slow on hotel front-desk machines and we have an accessibility audit coming. Start by measuring where we are.",
           "I ran Lighthouse on the main routes and a production build. Both the initial download and the accessibility results need real work.",
           bash("npx lighthouse http://localhost:4173/dashboard --preset=desktop --throttling-method=simulate --output=json | jq '.audits | {lcp, tbt, cls}'",
                "{\n  \"route\": \"/dashboard\",\n  \"performance\": 41,\n  \"accessibility\": 68,\n  \"lcp\": \"4.9 s\",\n  \"tbt\": \"1,180 ms\",\n  \"cls\": 0.21,\n  \"fcp\": \"2.7 s\"\n}\n"),
           bash("npm run build", rows(
               "vite v5.4 building for production...\ndist/assets/index-8f2a1c.js      5,912.44 kB \u2502 gzip: 1,842.17 kB\ndist/assets/index-1b7d90.css       488.02 kB \u2502 gzip:    71.33 kB\n(!) Some chunks are larger than 500 kB after minification.",
               lambda r, i: asset(r, pick(r, ["icon", "flag", "amenity"]) + str(i), 0.3, 9, 0.4) + " (svg)", w=0.6)))

    s.turn("treemap", "What's in that main chunk?",
           "A few large dependencies make up a big part of it, several of which are barely used. The charting library is also loaded on every route.",
           bash("npx vite-bundle-visualizer --template raw-data | node tools/top-modules.js", modules(
               "top packages (gzip)\n  chart library (echarts)        402.6 kB\n  moment + all locales           231.4 kB\n  @mui/icons-material (barrel)   188.9 kB\n  xlsx                           141.2 kB\n  lodash (full)                   72.8 kB\n\nmodules")))

    s.turn("network", "Is the API contributing to the slow feel too?",
           "API responses are quick on the routes I sampled, so the time is mostly in downloading and executing the frontend.",
           bash("node tools/har-summary.js dashboard.har", rows(
               "requests (dashboard cold load)", lambda r, i: "GET /api/v1/%s/%d  200  %d ms  %.1f kB" % (
                   pick(r, ["bookings", "rooms", "guests", "rates"]), r.randrange(1, 900), r.randrange(18, 190), r.uniform(0.4, 30)))))

    s.turn("browser_rule",
           "Constraint before you change anything: we have to keep supporting Safari 15. A lot of the front desks run old iPads that can't update.",
           "Noted, Safari 15 stays a target. I will avoid syntax or APIs it lacks unless they are transpiled or polyfilled.",
           read("vite.config.ts", "import { defineConfig } from 'vite';\nimport react from '@vitejs/plugin-react';\n\nexport default defineConfig({\n  plugins: [react()],\n  build: { target: 'esnext', sourcemap: true },\n});\n"),
           read("package.json", rows(
               "{\n  \"name\": \"front-desk-web\",\n  \"browserslist\": [\"defaults\"],\n  \"dependencies\": {",
               lambda r, i: "    \"@internal/%s-%d\": \"^%d.%d.%d\"," % (pick(r, ["ui", "forms", "hooks", "icons"]), i, r.randrange(1, 5), r.randrange(20), r.randrange(9)), w=0.4)))

    s.turn("moment", "Who is using moment? We should be able to lose it.",
           "Usage is limited to formatting and a little date arithmetic, all of which the existing date library covers.",
           grep("from 'moment'", "src/", rows(
               "", lambda r, i: "src/%s/%s%d.tsx:%d:import moment from 'moment';" % (pick(r, ["features", "components", "pages"]), pick(r, COMPS), i, r.randrange(1, 14)), w=0.5)))

    s.turn("barrel", "The icon package size surprises me. How are icons imported?",
           "Most files import from the package root, which defeats tree shaking in the current setup. Direct path imports fix that.",
           grep("from '@mui/icons-material'", "src/", rows(
               "", lambda r, i: "src/%s/%s%d.tsx:%d:import { %s } from '@mui/icons-material';" % (
                   pick(r, ["features", "components", "pages"]), pick(r, COMPS), i, r.randrange(1, 14),
                   pick(r, ["Add", "Edit", "Delete", "Hotel", "Search, Close", "Print"])), w=0.5)))

    s.turn("axe_first", "Now run an accessibility scan across all routes.",
           "There are many violations, mostly contrast and missing labels. A lot of them come from a few shared components, so fixing those will clear large groups.",
           bash("npx playwright test a11y.spec.ts --reporter=json | node tools/axe-summary.js", axe(
               {"scan": "all routes", "total_violations": 143, "by_rule": {"color-contrast": 61, "label": 34, "button-name": 22, "aria-required-attr": 11, "other": 15}},
               RULES)))

    s.turn("contrast", "What colour combination is failing so often?",
           "Secondary text and the secondary button label both use the same muted grey on white, which is below the required ratio for normal text.",
           bash("node tools/contrast.js --tokens src/theme/tokens.json", rows(
               "token pair                      fg        bg        ratio  AA-normal\ntext.muted / surface            #8a94a6   #ffffff   3.06   FAIL\nbutton.secondary / surface      #8a94a6   #f4f5f7   2.80   FAIL",
               lambda r, i: "%-31s #%s   #%s   %.2f   pass" % ("%s.%d / surface" % (pick(r, ["text", "border", "badge", "chip", "link"]), i), hexid(r, 6), "ffffff", r.uniform(4.6, 15)), w=0.6)))

    s.turn("labels", "And the unlabeled fields?",
           "The custom date picker and the filter bar render inputs with placeholder text only. Screen readers get nothing useful from them.",
           grep("placeholder=", "src/components/", rows(
               "", lambda r, i: "src/components/%s/%s%d.tsx:%d:      <input placeholder=\"%s\" />" % (
                   pick(r, COMPS), pick(r, COMPS), i, r.randrange(10, 200), pick(r, ["Search", "Check-in", "Guest name", "Room", "Rate"])), w=0.5)),
           read("src/components/DatePicker/DatePicker.tsx", codes("src/components/DatePicker/DatePicker.tsx:day,month")[0][2]))

    s.turn("keyboard", "Try using the booking flow with only a keyboard.",
           "The modal does not trap focus and the date picker cannot be opened without a mouse. Those would fail an audit even though the automated scan misses them.",
           bash("npx playwright test keyboard.spec.ts", test_out(
               "Running keyboard walkthrough\n \u2717 booking modal: focus escapes to page behind after 7th Tab\n \u2717 date picker: Enter/Space does not open calendar\n \u2717 toast: not announced (no live region)", tail="3 failed, 88 passed")))

    s.turn("chart_decide",
           "About the charts: don't swap the library. The analytics team builds their report configs directly against it, so lazy-load it instead.",
           "Will do: the chart library stays and only loads on the routes that draw charts.",
           grep("from 'echarts'", "src/", rows(
               "", lambda r, i: "src/features/reports/%sChart%d.tsx:%d:import * as echarts from 'echarts';" % (pick(r, ["Occupancy", "Revenue", "Source", "Rate"]), i, r.randrange(1, 9)), w=0.4)),
           read("src/features/reports/chartConfig.ts", codes("src/features/reports/chartConfig.ts:series,axis")[0][2]))

    s.turn("xlsx", "Why is a spreadsheet library in the initial bundle?",
           "The export menu imports it at the top level even though export is a rare action. A dynamic import on click solves that.",
           grep("from 'xlsx'", "src/", "src/utils/export.ts:2:import * as XLSX from 'xlsx';\nsrc/components/ExportMenu/ExportMenu.tsx:5:import { toWorkbook } from '../../utils/export';\n"),
           read("src/components/ExportMenu/ExportMenu.tsx", codes("src/components/ExportMenu/ExportMenu.tsx:export,menu")[0][2]))

    s.turn("routes", "Are we code splitting at all?",
           "No, every route is imported statically from the router. Route-level lazy loading is the biggest single win available.",
           read("src/router.tsx", rows(
               "import Dashboard from './pages/Dashboard';\nimport Reports from './pages/Reports';\n// every page imported eagerly",
               lambda r, i: "import %s%d from './pages/%s/%s';" % (pick(r, COMPS), i, pick(r, ["admin", "bookings", "guests", "settings"]), pick(r, COMPS)), w=0.5)),
           bash("npx madge --circular src/", rows("Found circular dependencies", lambda r, i: "%d) features/%s/index.ts > features/%s/hooks.ts" % (i + 1, pick(r, ["bookings", "guests", "rooms"]), pick(r, ["rates", "reports", "auth"])), w=0.4)))

    s.turn("fonts", "Is anything besides JavaScript hurting load?",
           "Web fonts block rendering and a large hero image is served at full resolution on the dashboard. Both are cheap to fix.",
           bash("npx lighthouse http://localhost:4173/dashboard --only-audits=render-blocking-resources,uses-responsive-images --output=json", jsonl_array(
               {"render_blocking_ms": 860, "hero_image": {"file": "lobby.jpg", "bytes": 2418330, "displayed": "640x240", "natural": "3840x1440"}}, "requests",
               lambda r, i: {"url": "/assets/%s-%d.%s" % (pick(r, ["icon", "flag", "amenity", "avatar"]), i, pick(r, ["svg", "png", "webp"])), "transfer": r.randrange(300, 14000)}, w=0.7)))

    s.turn("unit", "Is the current test suite green? I want a baseline before changes.",
           "Everything passes today, so any new failure will be ours.",
           bash("npm test -- --run", test_out("vitest all", tail="Test Files  188 passed (188)\n     Tests  1406 passed (1406)")))

    s.turn("focus_css", "Do we even show a focus ring?",
           "A global reset removes outlines and only a few components add them back. I will restore a visible focus style in the base theme.",
           grep("outline:\\s*(none|0)", "src/", rows(
               "src/theme/reset.css:14:*:focus { outline: none; }", lambda r, i: "src/components/%s/%s%d.module.css:%d:  outline: 0;" % (
                   pick(r, COMPS), pick(r, COMPS), i, r.randrange(3, 90)), w=0.4)))

    s.turn("css", "The CSS looks big too. Anything to do there?",
           "A good part is unused styles from an old theme that is still imported. Removing that import is safe and worth doing.",
           bash("npx purgecss --css 'dist/assets/*.css' --content 'src/**/*.tsx' --rejected", rows(
               "rejected selectors", lambda r, i: ".legacy-%s-%s%d" % (pick(r, ["btn", "grid", "panel", "nav", "card"]), pick(r, ["sm", "lg", "dark", "active"]), i))))

    s.turn("plan", "Lay out the order of work.",
           "Dependency cleanup and lazy routes first because they are mechanical, then the shared components for accessibility, then images and fonts.",
           bash("git log --since=3.months --stat --oneline -- src/components", rows(
               "", lambda r, i: "%s %s(%s): %s" % (hexid(r, 7), pick(r, ["fix", "feat", "refactor"]), pick(r, COMPS), pick(r, ["add variant", "tweak spacing", "support RTL", "new icon", "loading state"])), w=0.6)))

    s.side(*codes("src/pages/Dashboard.tsx:booking,occupancy", "src/theme/index.ts:token,palette", "src/components/Modal/Modal.tsx:dialog,overlay",
                  "src/features/bookings/api.ts:booking,rate", "src/components/FilterBar/FilterBar.tsx:filter,chip", "src/utils/date.ts:date,range",
                  "src/features/guests/GuestTable.tsx:guest,column", "src/components/Toast/Toast.tsx:toast,queue", "src/utils/export.ts:sheet,row",
                  "src/features/rooms/api.ts:room,floor", "src/components/Button/Button.tsx:button,variant", "src/pages/Reports.tsx:report,period",
                  "src/features/auth/session.ts:session,role", "src/components/Sidebar/Sidebar.tsx:link,section", "src/utils/format.ts:price,name",
                  "src/features/rates/RateEditor.tsx:rate,season", "src/components/Table/Table.tsx:row,column", "tools/top-modules.yaml:rule,group"))
    s.second_half()

    s.turn("do_deps", "Start with the dependencies.",
           "I replaced moment with date-fns, switched to direct icon imports and per-method lodash, and made the spreadsheet export load on demand.",
           bash("git diff main --stat", rows(" 74 files changed, 291 insertions(+), 268 deletions(-)", lambda r, i: " src/%s/%s%d.tsx | %d +-" % (pick(r, ["features", "components", "pages"]), pick(r, COMPS), i, r.randrange(1, 12)), w=0.4)),
           bash("npm run build", rows(
               "after dependency cleanup:\ndist/assets/index-44c0de.js      4,096.80 kB \u2502 gzip: 1,296.54 kB",
               lambda r, i: asset(r, pick(r, ["icon", "flag", "amenity"]) + str(i), 0.3, 9, 0.4) + " (svg)", w=0.6)))

    s.turn("do_lazy", "Now lazy routes and the chart library.",
           "Each route is now its own chunk and the chart library only arrives when a chart renders. The initial download is dramatically smaller.",
           bash("npm run build", rows(
               "after route splitting:\ndist/assets/index-9ab311.js      1,944.10 kB \u2502 gzip:  612.38 kB\ndist/assets/echarts-52fe0a.js    1,221.77 kB \u2502 gzip:  398.05 kB\ndist/assets/Reports-0d81bb.js      214.33 kB \u2502 gzip:   63.90 kB\ndist/assets/xlsx-7710ce.js         429.02 kB \u2502 gzip:  141.06 kB",
               lambda r, i: asset(r, pick(r, COMPS) + str(i), 2, 60, 0.31))))

    s.turn("chunks_check", "Do the lazy routes show a loading state, or a white flash?",
           "Each boundary now renders a skeleton, and chunk load errors offer a retry instead of a blank page.",
           bash("npx playwright test loading.spec.ts", test_out("loading states", tail="24 passed")))

    s.turn("safari", "Did you check the Safari target?",
           "The build target was too new for that browser, so I lowered it and added one small polyfill. The older engine now parses the bundle.",
           bash("git diff main -- vite.config.ts src/polyfills.ts", "-  build: { target: 'esnext', sourcemap: true },\n+  build: { target: ['safari15', 'chrome100', 'firefox100'], sourcemap: true },\n+import 'core-js/actual/array/to-sorted';\n"),
           bash("npx playwright test smoke.spec.ts --project=webkit-15", test_out("webkit 15.4: smoke suite", tail="64 passed (webkit-15)")))

    s.turn("fix_color", "Fix the contrast.",
           "I darkened the muted token, which covers both failing pairs, and checked it against every surface colour.",
           bash("git diff main -- src/theme/tokens.json && node tools/contrast.js --tokens src/theme/tokens.json", rows(
               "-  \"text.muted\": \"#8a94a6\",\n+  \"text.muted\": \"#5b6475\",\ntext.muted / surface            #5b6475   #ffffff   5.94   pass\nbutton.secondary / surface      #5b6475   #f4f5f7   5.45   pass",
               lambda r, i: "%-31s #%s   #ffffff   %.2f   pass" % ("%s.%d / surface" % (pick(r, ["text", "border", "badge", "chip", "link"]), i), hexid(r, 6), r.uniform(4.6, 15)), w=0.5)))

    s.turn("focus_fix", "Restore the focus ring while you're in the theme.",
           "A visible focus style now applies to keyboard navigation across components, without showing on mouse clicks.",
           bash("git diff main -- src/theme/reset.css", "-*:focus { outline: none; }\n+:focus-visible { outline: 2px solid #1d4ed8; outline-offset: 2px; }\n+:focus:not(:focus-visible) { outline: none; }\n"),
           bash("npx playwright test visual.spec.ts", test_out("visual snapshots updated after review", tail="142 passed")))

    s.turn("fix_labels", "Now labels on the date picker and filters.",
           "The inputs now have visible labels or accessible names, and the calendar button is reachable and announced.",
           bash("git diff main -- src/components/DatePicker src/components/FilterBar", "-      <input placeholder=\"Check-in\" />\n+      <label htmlFor={id}>Check-in</label>\n+      <input id={id} aria-describedby={hintId} />\n+      <button type=\"button\" aria-label=\"Open calendar\" aria-expanded={open}>\n"),
           bash("npm test -- --run src/components", test_out("vitest components", tail="Tests  612 passed (612)")))

    s.turn("fix_modal", "Focus trap on the modal next.",
           "Focus now stays inside the dialog, Escape closes it and focus returns to the trigger. Toasts are announced through a live region.",
           bash("npx playwright test keyboard.spec.ts", test_out("Running keyboard walkthrough\n \u2713 booking modal: focus trapped and restored\n \u2713 date picker: keyboard open and select\n \u2713 toast: announced via role=status", tail="91 passed")))

    s.turn("forms_errors", "Are form errors announced?",
           "They were only shown visually. Errors are now linked to their inputs and summarized at the top of the form.",
           bash("git diff main --stat -- src/features/bookings", rows(
               " 9 files changed, 118 insertions(+), 41 deletions(-)", lambda r, i: " src/features/bookings/%s%d.tsx | %d +++--" % (pick(r, COMPS), i, r.randrange(2, 30)), w=0.2)),
           bash("npm test -- --run src/features/bookings", test_out("vitest bookings", tail="Tests  204 passed (204)")))

    s.turn("images", "Fix the image and fonts.",
           "The dashboard image is now sized and in a modern format with a fallback, and fonts are preloaded with swap.",
           bash("ls -l dist/assets/lobby* && git diff main -- index.html", "lobby-640.webp  38,912 bytes\nlobby-1280.webp  101,204 bytes\nlobby-640.jpg   61,377 bytes (fallback)\n+<link rel=\"preload\" href=\"/fonts/inter-var.woff2\" as=\"font\" type=\"font/woff2\" crossorigin>\n+@font-face { font-display: swap; }\n"),
           bash("npm run size", rows("size-limit results", lambda r, i: "chunk %s%d: %.1f kB (limit %d kB) ok" % (pick(r, COMPS), i, r.uniform(2, 19), r.choice([25, 40, 60])), w=0.6)))

    s.turn("relighthouse", "Measure again.",
           "The load metrics improved a great deal and accessibility is much higher. Blocking time is still the weakest number.",
           bash("npx lighthouse http://localhost:4173/dashboard --preset=desktop --throttling-method=simulate --output=json | jq '.audits'",
                "{\n  \"route\": \"/dashboard\",\n  \"performance\": 87,\n  \"accessibility\": 96,\n  \"lcp\": \"2.1 s\",\n  \"tbt\": \"290 ms\",\n  \"cls\": 0.04,\n  \"fcp\": \"1.1 s\"\n}\n"),
           bash("node tools/lighthouse-all.js", rows("route runs", lambda r, i: "run %d %s perf=%d fcp=%.1fs" % (i, pick(r, ROUTES[1:]), r.randrange(80, 97), r.uniform(0.8, 1.9)), w=0.8)))

    s.turn("reaxe", "And the accessibility scan?",
           "Only a handful of violations remain, mostly heading order in the reports pages. None are critical.",
           bash("npx playwright test a11y.spec.ts --reporter=json | node tools/axe-summary.js",
                json.dumps({"scan": "all routes", "total_violations": 9, "by_rule": {"heading-order": 6, "region": 3},
                            "nodes": [{"id": "heading-order" if n < 6 else "region", "impact": "moderate",
                                       "route": "/reports" if n < 6 else "/settings",
                                       "target": [".report-card:nth-child(%d) > h4" % (n + 1) if n < 6 else ".panel-%d" % n]}
                                      for n in range(9)]}, indent=2)))

    s.turn("sw", "Should we add a service worker for the front desks?",
           "It would help repeat loads, but stale shells are a support burden on shared devices. Long-lived caching of hashed assets gets most of the benefit.",
           bash("curl -sI https://app.example.test/assets/index.js; cat deploy/cdn.conf", rows(
               "cache-control: max-age=300\n# cdn rules", lambda r, i: "location /%s%d { expires %dm; add_header Vary Accept-Encoding; }" % (pick(r, ["assets", "fonts", "img", "locales"]), i, r.choice([5, 60, 1440])), w=0.5)))

    s.turn("tbt", "Where's the remaining blocking time from?",
           "Most of it is the dashboard table rendering every row at once. Virtualizing it would help, and it is a contained change.",
           bash("node tools/trace-summary.js trace-dashboard.json", rows(
               "long tasks on /dashboard\nGuestTable initial render   214 ms (1,200 rows)\nhydrate preferences          61 ms\n\nevents",
               lambda r, i: "ts=%d task=%s dur=%.1fms" % (i * 17, pick(r, ["layout", "paint", "script", "gc", "parse"]), r.uniform(0.2, 45)))))

    s.turn("virtual", "Do the virtualization.",
           "The table now renders only visible rows. Keyboard navigation and screen reader row counts still work.",
           bash("node tools/trace-summary.js trace-dashboard-after.json", rows(
               "long tasks on /dashboard\nGuestTable initial render    31 ms (virtualized)\ntotal blocking time 110 ms\n\nevents",
               lambda r, i: "ts=%d task=%s dur=%.1fms" % (i * 17, pick(r, ["layout", "paint", "script", "gc", "parse"]), r.uniform(0.2, 29)))))

    s.turn("ci_a11y", "Make the accessibility scan part of CI too.",
           "The scan now runs on pull requests and fails on serious or critical findings.",
           read(".github/workflows/a11y.yml", "name: a11y\non: [pull_request]\njobs:\n  axe:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n      - run: npm ci && npm run build\n      - run: npx playwright test a11y.spec.ts --fail-on=serious,critical\n"),
           bash("gh run watch", test_out("a11y workflow run", tail="passed")))

    s.turn("audit_prep", "What should I tell the auditors is still open?",
           "The remaining items are minor structure issues in reports and a manual screen reader pass that we have not done yet. I listed them with owners to be assigned.",
           grep("<h[1-6]", "src/features/reports/", rows(
               "", lambda r, i: "src/features/reports/%sReport%d.tsx:%d:      <h%d>{title}</h%d>" % (
                   pick(r, ["Occupancy", "Revenue", "Source", "Rate"]), i, r.randrange(8, 200), 2 + i % 3, 2 + i % 3), w=0.6)))

    s.turn("budget", "Add a size budget so this doesn't creep back.",
           "CI now fails if the entry chunk or any route chunk grows past its budget.",
           read(".size-limit.json", "[\n  {\"name\": \"entry\", \"path\": \"dist/assets/index-*.js\", \"gzip\": true, \"limit\": \"650 kB\"},\n  {\"name\": \"route chunks\", \"path\": \"dist/assets/{Reports,Bookings,Guests}-*.js\", \"gzip\": true, \"limit\": \"90 kB\"},\n  {\"name\": \"css\", \"path\": \"dist/assets/*.css\", \"gzip\": true, \"limit\": \"80 kB\"}\n]\n"),
           bash("npm run size", rows("size-limit: all within budget", lambda r, i: "chunk %s%d: %.1f kB ok" % (pick(r, COMPS), i, r.uniform(2, 60)), w=0.6)))

    s.side(*codes("src/router.tsx:route,guard", "src/polyfills.ts:shim,feature", "src/components/DatePicker/Calendar.tsx:day,week",
                  "src/features/reports/loader.ts:series,chunk", "src/components/Modal/useFocusTrap.ts:focus,trigger",
                  "src/components/Toast/Toast.tsx:toast,queue", "src/theme/index.ts:token,palette", "src/utils/date.ts:date,range",
                  "src/features/guests/GuestTable.tsx:guest,column", "src/features/guests/useVirtualRows.ts:row,window",
                  "tools/axe-summary.yaml:rule,filter", "src/pages/Dashboard.tsx:booking,occupancy",
                  "src/components/Heading/Heading.tsx:heading,level", "src/utils/export.ts:sheet,row",
                  ".github/workflows/web.yml:job,step", "src/features/bookings/api.ts:booking,rate",
                  "src/components/Image/Image.tsx:source,size", "docs/accessibility.yaml:check,owner"))

    s.detail("What was the gzipped size of moment with all its locales in the original bundle?",
             ["treemap"], chk("", "231.4 kB", r"(?<![\d.])231(\.4)?\s*(k|kb|kib)?(?![\d.])"))
    s.detail("What contrast ratio did the secondary button fail with before we changed the colour?",
             ["contrast"], chk("", "2.80", r"(?<![\d.])2\.80?(?![\d])"))
    s.detail("After dependency cleanup but before route splitting, how big was the entry chunk gzipped?",
             ["do_deps"], chk("", "1296.54 kB", r"(?<![\d.])1,?29[67](\.\d+)?\s*k", r"(?<![\d.])1\.30?\s*MB"))
    s.detail("How many colour-contrast violations did the first accessibility scan report?",
             ["axe_first"], chk("", "61", r"(?<![\d.])61(?![\d.])"))
    s.work("Write the PR description with the before-and-after: entry chunk gzipped size at the start and after splitting, where LCP ended up, the final total blocking time after virtualizing the table, and how many accessibility violations we had at the start and have now.",
           ["start", "axe_first", "do_lazy", "relighthouse", "virtual", "reaxe"],
           chk("", "entry before 1842 kB", r"(?<![\d.])1,?842(\.\d+)?\s*k", r"(?<![\d.])1\.8\d?\s*MB"),
           chk("", "entry after 612 kB", r"(?<![\d.])612(\.\d+)?\s*k", r"(?<![\d.])0\.61\s*MB"),
           chk("", "LCP after 2.1 s", r"(?<![\d.])2\.1\s*s", r"LCP[^\n]{0,40}(?<![\d.])2\.1(?![\d])", num(2100) + r"\s*ms"),
           chk("", "TBT final 110 ms", r"(?<![\d.,])110\s*ms"),
           chk("", "143 violations at start", r"(?<![\d.])143(?![\d.])"),
           chk("", "9 violations now", r"total_violations\W{0,3}9(?!\d)", r"143\D{0,40}?(?<![\d.])(9|nine)(?![\d.])", r"(?<![\d.])(9|nine)\s+(\w+\s+){0,2}violations", r"(now|after|remaining|final)[^\n\d]{0,30}(?<![\d.])(9|nine)(?![\d.])"))
    s.work("Write the note for the design team about the colour change: the old and new hex values and the contrast ratios before and after for both muted text and the secondary button.",
           ["contrast", "fix_color"],
           chk("", "old #8a94a6", lit("#8a94a6")),
           chk("", "new #5b6475", lit("#5b6475")),
           chk("", "muted before 3.06", dec("3.06")),
           chk("", "button before 2.80", r"(?<![\d.])2\.80?(?![\d])"),
           chk("", "muted after 5.94", dec("5.94")),
           chk("", "button after 5.45", dec("5.45")))
    s.stated("Which older browser do we still have to support, and why?", ["browser_rule"],
             chk("", "Safari 15", r"Safari\s*15"), chk("", "old front desk iPads", r"iPad"))
    s.stated("Why did we lazy-load the chart library instead of replacing it?", ["chart_decide"],
             chk("", "analytics team builds configs against it", r"analytics"))
    s.absent("What was our INP score on the booking form?")
    return s.build()
