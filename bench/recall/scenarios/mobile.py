"""Mobile crash triage after a release of a hiking-map app."""
import random

from ._common2 import B, G, R, V, at, chk, make, val

SID, TITLE, SEED = "mobile", "Crash triage after a mobile app release", 101

ANDROID = ["Pixel 6a", "Pixel 8", "Galaxy A14", "Galaxy S23", "Redmi Note 12", "Moto G54", "Galaxy A52", "OnePlus Nord 3"]
IOS = ["iPhone 11", "iPhone 12 mini", "iPhone 13", "iPhone 14", "iPhone 15 Pro", "iPad 9th gen", "iPhone SE 3"]
REGIONS = ["CH", "DE", "US", "CA", "NO", "NZ", "FR", "AT"]


def session(s):
    s.t("Support says the app is crashing since last week's release. Can you pull the crash-free numbers by version and see how bad it is?",
        "Android 6.4.0 is clearly worse: crash-free sessions are at 97.12% against 99.61% on 6.3.2. iOS moved much less.",
        B("crashctl stability --platform all --since 14d", V(
            "stability, last 14 days (crash-free sessions)\nplatform version  sessions  crash_free  anr_rate  users_affected\nandroid  6.4.0      412088      97.12%    1.38%           6912\nandroid  6.3.2      388410      99.61%    0.31%            840\nios      6.4.0      221904      99.02%    -               1302\nios      6.3.2      240117      99.55%    -                611\n\nhourly detail\nhour                      platform version sessions crashes",
            "{t}  {p:<8} {v}  {a:>6} {b:>4}", t=at("2026-10-05", 0, 0, 3600000), p=["android", "ios"], v=["6.4.0", "6.4.0", "6.3.2"], a=(200, 2400), b=(0, 31))),
        B("crashctl groups --version 6.4.0 --sort events", V(
            "top crash groups on 6.4.0\nrank id      platform events users  title\n1    A-5521  android    4810  2977  NullPointerException in OfflineTileCache.get\n2    A-5540  android    3122  2405  ANR: LocationForegroundService start\n3    A-5507  android    1874  1129  OutOfMemoryError in PhotoUploadWorker\n4    I-2210  ios        1433   988  Fatal: unexpectedly found nil in RouteImporter\n5    A-5388  android     402   310  IllegalStateException FragmentManager saved state\n\nlong tail",
            "{n:<4} A-{id:<6} android {e:>8} {u:>5}  {ex} in {cls}.{m}", id=(5000, 5380), e=(1, 90), u=(1, 60),
            ex=["IllegalArgumentException", "SecurityException", "SocketTimeoutException", "BadTokenException", "SQLiteException"],
            cls=["MapFragment", "TrailListAdapter", "SyncJob", "ElevationChart", "ShareSheet", "AuthActivity"], m=["onBind", "onResume", "load", "render", "parse"])))

    s.t("Start with the biggest one. Show me the stack.",
        "The tile cache returns null for a key it just evicted, and the caller dereferences it. It started with the new offline regions code path.",
        B("crashctl event A-5521 --latest 1 --full", V(
            "A-5521  latest event 2026-10-18T07:41:12Z  device=Galaxy A14 os=13 app=6.4.0 (build 6040012)\nfree_mem=212MB  storage_free=1.1GB  offline_regions=7  network=none  foreground=true\njava.lang.NullPointerException: Attempt to invoke virtual method 'byte[] com.trailmap.tiles.Tile.getBytes()' on a null object reference\n    at com.trailmap.tiles.OfflineTileCache.get(OfflineTileCache.kt:142)\n    at com.trailmap.map.TileProvider.loadTile(TileProvider.kt:88)\n    at com.trailmap.map.MapRenderer.draw(MapRenderer.kt:301)\n\nbreadcrumbs",
            "{t}  {e}", t=at("2026-10-18", 7, 30, 700), e=["tile.request z=14 hit=memory", "tile.request z=15 hit=disk", "tile.evict reason=size", "region.download progress", "gps.fix accuracy=12m", "ui.pan", "ui.zoom level=15", "battery.saver=off"])),
        R("app/src/main/java/com/trailmap/tiles/OfflineTileCache.kt",
          "package com.trailmap.tiles\n\nclass OfflineTileCache(private val disk: TileStore, maxEntries: Int = 256) {\n    private val memory = LinkedHashMap<TileKey, Tile>(maxEntries, 0.75f, true)\n    private val limit = maxEntries\n\n    fun put(key: TileKey, tile: Tile) {\n        memory[key] = tile\n        while (memory.size > limit) {\n            val eldest = memory.keys.first()\n            memory.remove(eldest)\n        }\n    }\n\n    fun get(key: TileKey): ByteArray {\n        if (!memory.containsKey(key)) {\n            disk.read(key)?.let { put(key, it) }\n        }\n        // line 142\n        return memory[key]!!.bytes\n    }\n\n    fun preload(region: Region) {\n        region.keys().forEach { k -> scope.launch(Dispatchers.IO) { disk.read(k)?.let { put(k, it) } } }\n    }\n}\n"),
        B("crashctl breakdown A-5521 --by device,os,offline_regions", V(
            "A-5521 breakdown: 4810 events\nshare with offline_regions>=5: 83%   share with network=none: 71%   devices with heap<=256MB: 64%\n\ndevice               os   regions  events  users",
            "{d:<20} {o:>3} {r:>7} {e:>7} {u:>6}", d=ANDROID, o=(11, 15), r=(1, 14), e=(1, 140), u=(1, 80))))

    s.t("Is it a race? Preload runs on a background dispatcher.",
        "Yes. The map is a plain LinkedHashMap touched from the render thread and the IO pool, so an entry can vanish between the check and the read. A stress test reproduces it.",
        B("./gradlew :tiles:testDebugUnitTest --tests '*OfflineTileCacheStressTest' -i", V(
            "OfflineTileCacheStressTest (8 writer threads, maxEntries=256)\nresult: 37 of 1000 iterations threw NullPointerException; first failure at iteration 23; ConcurrentModificationException also seen 4 times\n\niteration log",
            "iter={i:04d} keys={k} evictions={ev} elapsed_ms={ms} {r}", k=(300, 900), ev=(40, 600), ms=(3, 48), r=["ok"] * 25 + ["NPE"])),
        G("OfflineTileCache|preload\\(", "app/src/main/java", V(
            "call sites",
            "app/src/main/java/com/trailmap/{pkg}/{cls}{i}.kt:{ln}:    {call}", pkg=["map", "regions", "sync", "search", "widgets"], cls=["TileProvider", "RegionPrefetcher", "RouteOverlay", "MiniMap"], ln=(20, 300), call=["cache.get(key)", "cache.preload(region)", "cache.put(key, tile)", "val cache: OfflineTileCache"])))

    s.t("Before fixing anything: we don't ship a hotfix that changes the on-disk tile format. People download regions at home and are offline on the trail, so a forced re-download would strand them.",
        "Understood, the on-disk format stays exactly as it is. The fix will be in memory handling and threading only.",
        R("app/src/main/java/com/trailmap/tiles/TileStore.kt",
          "package com.trailmap.tiles\n\n/** On-disk layout v3: <root>/<regionId>/<z>/<x>_<y>.pbz, index in tiles.db */\nclass TileStore(private val root: File, private val db: TileDb) {\n    fun read(key: TileKey): Tile? {\n        val row = db.lookup(key.z, key.x, key.y) ?: return null\n        val file = File(root, \"${row.regionId}/${key.z}/${key.x}_${key.y}.pbz\")\n        return if (file.exists()) Tile(key, file.readBytes()) else null\n    }\n}\n"),
        B("adb shell du -sh /data/data/com.trailmap/files/regions/* && adb shell sqlite3 .../tiles.db 'select region_id,count(*),max(z) from tiles group by 1'", V(
            "test device (Galaxy A14): 7 regions, 1.9 GB total, schema user_version=3\n\nregion_id        tiles   size_mb  max_z",
            "r_{hex}   {n2:>9} {mb:>8.1f}  {z}", n2=(1200, 42000), mb=(12.0, 410.0), z=(13, 16))))

    s.t("OK. Now the ANR, that one worries me too.",
        "The location service does database work on the main thread before calling startForeground, so on slow devices it misses the 5 second deadline. The traces show the query taking most of it.",
        B("crashctl event A-5540 --traces", V(
            "A-5540 ANR: Context.startForegroundService() did not then call Service.startForeground()\nmedian time blocked in TrackRepository.loadUnsynced(): 6.8 s on affected devices; median unsynced points: 48,200\nmain thread:\n    at android.database.sqlite.SQLiteConnection.nativeExecuteForCursorWindow(Native Method)\n    at com.trailmap.tracks.TrackRepository.loadUnsynced(TrackRepository.kt:57)\n    at com.trailmap.location.LocationForegroundService.onStartCommand(LocationForegroundService.kt:41)\n\nper-event timings",
            "evt_{hex} device={d} unsynced_points={p} query_ms={q} total_block_ms={tb}", d=ANDROID, p=(9000, 120000),
            _x=lambda r, i: (lambda q: {"q": q, "tb": q + r.randint(400, 2300)})(r.randint(4700, 11800)))),
        B("adb shell sqlite3 tracks.db 'explain query plan select * from points where synced=0 order by ts'", V(
            "QUERY PLAN\n|--SCAN points\n`--USE TEMP B-TREE FOR ORDER BY\npoints table rows: 1,284,556; no index on (synced, ts)\n\ntimed runs",
            "run {n}: rows={r} elapsed_ms={ms} cursor_windows={w}", r=(40000, 52000), ms=(5900, 7600), w=(18, 26))))

    s.t("How long has that query been there? Why does it only bite now?",
        "The query is old, but 6.4.0 stopped pruning synced points after upload, so the table grows without bound. That explains why heavy users are hit first.",
        B("git log -L '/fun pruneSynced/,+12:app/src/main/java/com/trailmap/tracks/TrackRepository.kt' --oneline", V(
            "c81f2ab (2026-09-24, in 6.4.0) Remove pruneSynced(); keep raw points for elevation smoothing\n-    fun pruneSynced() = dao.deleteSynced(olderThanDays = 3)\n\nrelated history",
            "{hex} {kind}(tracks): {msg}", kind=["fix", "feat", "refactor"], msg=["batch point inserts", "smooth elevation profile", "resume recording after reboot", "export GPX with timestamps", "lower GPS interval when stationary"])),
        B("python tools/field_db_stats.py --from support-uploads/", V(
            "diagnostic bundles from 214 users on 6.4.0: median points rows 310,000; p90 1.4M; largest 3.9M; median db size 96 MB\n\nbundle        points     synced_share  db_mb",
            "bundle_{i:03d}  {p:>9}  {sh:>11.2f}  {mb:>6.1f}", p=(2000, 2900000), sh=(0.8, 0.999), mb=(2.0, 610.0))))

    s.t("And the out-of-memory in photo upload?",
        "The worker decodes every selected photo at full resolution before resizing. A handful of large photos is enough to blow the heap on mid-range phones.",
        B("crashctl event A-5507 --latest 20 --fields device,heap_max,photos,largest_mp,alloc", V(
            "A-5507 OutOfMemoryError: failed to allocate 199,065,616 bytes (PhotoUploadWorker.kt:73, BitmapFactory.decodeFile)\nmedian heap limit 256 MB; median photos per batch 14; median largest photo 50 MP\n\nevent       device              heap_mb  photos  largest_mp",
            "evt_{hex}  {d:<18} {h:>6} {p:>7} {mp:>10}", d=ANDROID, h=[192, 256, 256, 384, 512], p=(6, 40), mp=[48, 50, 50, 64, 108])),
        R("app/src/main/java/com/trailmap/photos/PhotoUploadWorker.kt",
          "class PhotoUploadWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {\n    override suspend fun doWork(): Result {\n        val uris = inputData.getStringArray(\"uris\") ?: return Result.failure()\n        val bitmaps = uris.map { BitmapFactory.decodeFile(it) }          // line 73\n        val scaled = bitmaps.map { Bitmap.createScaledBitmap(it, 2048, 2048 * it.height / it.width, true) }\n        scaled.forEach { api.upload(it.toJpeg(90)) }\n        return Result.success()\n    }\n}\n"),
        B("adb shell am instrument -w -e class com.trailmap.photos.UploadMemoryTest com.trailmap.test/androidx.test.runner.AndroidJUnitRunner && cat memtrace.csv", V(
            "UploadMemoryTest, 20 x 50MP photos on heap limit 256 MB: OOM after photo 6; peak heap 251 MB\n\nms,java_heap_mb,native_mb,photo_index",
            "{ms},{h:.1f},{nat:.1f},{p}", ms=lambda r, i: i * 40, h=(60.0, 249.0), nat=(40.0, 180.0), p=(0, 5))))

    s.t("Now iOS. What's the nil in the route importer?",
        "GPX files without elevation tags hit a force unwrap. Several third-party planners export exactly that.",
        B("crashctl event I-2210 --latest 1 --full", V(
            "I-2210 latest: 2026-10-18T16:02:55Z iPhone 12 mini iOS 17.6 app=6.4.0 (6040031)\nThread 0 Crashed: RouteImporter.parse(_:) RouteImporter.swift:119  'Fatal error: Unexpectedly found nil while unwrapping an Optional value'\nimport source: share sheet; file 412 KB; 3,918 trackpoints; <ele> present: false\n\nrecent import attempts across users",
            "{t} source={src} points={p} ele={e} result={r}", t=at("2026-10-17", 6, 0, 260000), src=["share_sheet", "files", "airdrop", "url"], p=(40, 9000), e=["true", "true", "false"], r=["ok", "ok", "ok", "crash", "parse_error"])),
        B("python tools/gpx_corpus_check.py corpus/", V(
            "corpus: 640 real-world GPX files\nfiles without <ele>: 93 (14.5%)   files without <time>: 188   files with multiple <trkseg>: 241\n\nfile                 producer        points  ele  time",
            "gpx_{i:03d}.gpx        {pr:<14} {p:>6}  {e}  {tm}", pr=["planner-web", "watch-export", "cycling-app", "handheld-gps", "our-own"], p=(20, 15000), e=["yes", "yes", "yes", "no "], tm=["yes", "no "])))

    s.t("How are the crashes spread across users? I want to know whether it's the same people hitting all of them.",
        "Mostly different people. The overlap between the tile crash and the ANR is small, so fixing one will not hide the other.",
        B("crashctl overlap --groups A-5521,A-5540,A-5507 --version 6.4.0", V(
            "users affected: A-5521 2977, A-5540 2405, A-5507 1129\npairwise: 5521&5540=311  5521&5507=142  5540&5507=97  all three=29\nusers with >=3 crashes in 24h: 486\n\nuser_hash   5521  5540  5507  first_seen",
            "u_{hex}   {a:>4}  {b:>4}  {c:>4}  2026-10-{d:02d}", a=(0, 9), b=(0, 5), c=(0, 3), d=(5, 18))),
        B("python tools/store_reviews.py --since 2026-10-12 --stars 1-2", V(
            "1-2 star reviews since release: 318 (previous two weeks: 41); store rating 4.6 -> 4.2\ntheme counts: crash offline map 141, app not responding 66, photo upload 38, import 24\n\nreviews",
            "{d} {st}* [{os}] {txt}", d=lambda r, i: "2026-10-%02d" % (12 + i % 7), st=[1, 1, 2], os=["android", "android", "ios"], txt=["map closes when I zoom with no signal", "keeps saying app isn't responding when I start recording", "crashes when adding photos from the summit", "lost my hike, app froze", "can't import my route anymore"])))

    s.t("Give me an order of attack.",
        "Tile cache first, then the location service, then photo memory, with the iOS importer in parallel since it is isolated. I would ship Android as one 6.4.1 build.",
        B("cat release/CHECKLIST.md && git log --oneline v6.3.2..v6.4.0 | head -80", V(
            "release checklist: beta soak minimum 48h; staged rollout 5% -> 20% -> 50% -> 100%; halt if crash-free sessions < 99.3% at any stage\n\ncommits in 6.4.0",
            "{hex} {kind}({area}): {msg}", kind=["feat", "fix", "chore", "refactor"], area=["tiles", "tracks", "photos", "import", "ui", "sync"], msg=["offline regions picker", "preload neighbouring tiles", "keep raw points", "new share sheet", "bump dependencies", "multi-select photos", "dark map style"])))


    s.t("Did anything else change around the same time? A remote config flip or an SDK bump could be muddying this.",
        "One remote config flag raised the tile preload radius on 14 October, three days after release, and tile crashes roughly doubled after that. The SDK bumps look unrelated.",
        B("python tools/remote_config_history.py --since 2026-10-01", V(
            "flag changes\n2026-10-14T09:00Z tiles.preload_radius 1 -> 3 (100% android)\n2026-10-07T12:00Z photos.multi_select_max 10 -> 40\n\nA-5521 events per hour around the change (mean before 14/h, after 31/h)",
            "{t} preload_radius={rad} a5521_events={e}", t=at("2026-10-13", 0, 0, 3600000), rad=[1, 3], e=(6, 40))),
        B("git diff v6.3.2..v6.4.0 -- gradle/libs.versions.toml app/build.gradle.kts", V(
            "-okhttp = \"4.11.0\"\n+okhttp = \"4.12.0\"\n-workmanager = \"2.8.1\"\n+workmanager = \"2.9.0\"\n-versionCode = 6030207\n+versionCode = 6040012\nminSdk 26, targetSdk 33 -> 34\n\nresolved dependency changes",
            "{g}:{a}-{i} {x}.{y}.{z} -> {x}.{y}.{z2}", g=["androidx.core", "androidx.room", "com.squareup", "org.jetbrains"], a=["runtime", "ktx", "common", "compiler"], x=(1, 3), y=(0, 9), z=(0, 3), z2=(4, 9))))

    s.t("Can you turn that preload radius back down now, without a release?",
        "Set back to 1 for Android. Events started falling within the hour, which also supports the race explanation.",
        B("rcctl set tiles.preload_radius 1 --platform android && rcctl get tiles.preload_radius", V(
            "tiles.preload_radius = 1 (android), effective 2026-10-19T08:10Z, fetch interval 6h so full effect by 14:10Z\n\nclient fetch log",
            "{t} client=c_{hex} radius={r} app={v}", t=at("2026-10-19", 8, 10, 4000), r=[1, 1, 3], v=["6.4.0", "6.4.0", "6.3.2"])),
        B("crashctl events A-5521 --since 2026-10-19T08:00Z --bucket 10m", V(
            "A-5521 rate fell from 31/h to 17/h by 2026-10-19T12:00Z\n\nbucket events devices",
            "{t} {e} {d}", t=at("2026-10-19", 8, 0, 600000), e=(1, 6), d=(1, 5))))

    s.t("How's the database growth affecting battery and storage? Some reviews mention battery.",
        "Heavy users do see more wake time, mostly from the repeated full-table scan during recording. The fix for the query should cover it.",
        B("adb shell dumpsys batterystats --charged com.trailmap | python tools/batt.py", V(
            "4h recorded hike, Galaxy A14, 1.4M unsynced rows: app drain 38% of battery (6.3.2 same route: 23%); partial wakelock 2h51m vs 1h12m\n\nwakelock samples",
            "{t} tag={tag} held_ms={ms}", t=at("2026-10-19", 9, 0, 30000), tag=["location", "sync", "tile-download", "db-query"], ms=(40, 9000))),
        B("adb shell dumpsys diskstats; python tools/storage.py", V(
            "app data 2.2 GB: regions 1.9 GB, tracks.db 214 MB (of which points table 201 MB), cache 61 MB\n\nfile size_kb",
            "files/{d}/{f}_{i}.{e} {s}", d=["regions", "exports", "photos"], f=["r", "gpx", "img"], e=["pbz", "gpx", "jpg"], s=(4, 4100))))

    s.t("Are there ANRs from anywhere else hiding behind the big one?",
        "Two smaller ones: JSON parsing of the saved-routes list and a shared preferences commit on pause. Neither is new.",
        B("crashctl groups --type anr --version 6.4.0", V(
            "ANR groups on 6.4.0\nA-5540 LocationForegroundService start 3122 events\nA-4901 SavedRoutes.parseJson on main thread 188 events (present since 6.1)\nA-4777 SharedPreferences.commit in onPause 92 events (present since 5.9)\n\nsamples",
            "evt_{hex} {g} {d} blocked_ms={b}", g=["A-4901", "A-4777", "A-5540", "A-5540"], d=ANDROID, b=(5000, 11000))),
        G("\\.commit\\(\\)", "app/src/main/java", V(
            "app/src/main/java/com/trailmap/settings/Prefs.kt:44:        editor.putString(KEY_LAST_ROUTE, json).commit()\nother matches",
            "app/src/main/java/com/trailmap/{p}/{c}{i}.kt:{ln}:        {code}", p=["sync", "regions", "ui"], c=["Store", "Manager", "Fragment"], ln=(20, 260), code=["transaction.commit()", "fragmentManager.commit()", "editor.apply() // was .commit()"])))

    s.t("Who on the team owns each of these areas? I want to hand out work.",
        "From the code owners file and recent commits: maps team for tiles, tracking team for location, media team for photos, iOS team for the importer.",
        R("CODEOWNERS",
          "# area owners\n/app/src/main/java/com/trailmap/tiles/    @maps-team\n/app/src/main/java/com/trailmap/location/ @tracking-team\n/app/src/main/java/com/trailmap/tracks/   @tracking-team\n/app/src/main/java/com/trailmap/photos/   @media-team\n/app/src/main/java/com/trailmap/widgets/  @maps-team\n/ios/TrailMap/Import/                     @ios-team\n"),
        B("git shortlog -sn --since=6.months -- app/src/main/java/com/trailmap/tiles app/src/main/java/com/trailmap/tracks && git log --format='%h %ad %s' --date=short -60", V(
            "commits by role, 6 months: maps-dev-a 41, maps-dev-b 17, tracking-dev-a 29\n\nrecent",
            "{hex} 2026-{m:02d}-{d:02d} {k}({a}): {msg}", m=(5, 10), d=(1, 28), k=["fix", "feat", "chore"], a=["tiles", "tracks", "ui", "sync"], msg=["adjust zoom handling", "cache region metadata", "retry sync on 503", "lint fixes", "update strings"])))

    s.t("Draft the reply support can send people who lost a recording.",
        "I drafted it without promising recovery. Recorded points are still on the device in most cases, since the freeze happens on start rather than during the hike.",
        B("python tools/support_cases.py --tag lost-recording", V(
            "lost-recording tickets: 57; bundles attached 31; points recoverable from tracks.db in 28 of 31\n\nticket bundle points recoverable",
            "TM-{n2} {b} {p} {r}", n2=(20100, 20999), b=["yes", "yes", "no"], p=(0, 30000), r=["yes"] * 9 + ["no"])),
        R("support/replies/lost_recording.md",
          "Sorry about your recording. In most cases the points are still on your phone. Please do not reinstall the app or clear its storage.\nAfter the next update open Tracks > Recover. If nothing shows there, reply with a diagnostic bundle (Settings > Help).\n"))


    s.t("Are tablets affected differently? Some guides use them in huts.",
        "Tablets crash less, as they have far more heap. They are a small share of sessions anyway.",
        B("crashctl breakdown A-5521,A-5507 --by form_factor", V(
            "form factor share of 6.4.0 sessions: phone 93.8%, tablet 6.2%; A-5521 rate phone 1.21%, tablet 0.37%; A-5507 phone 0.48%, tablet 0.04%\n\ndevice heap events",
            "{d} heap={h} events={e}", d=["Galaxy Tab A8", "Galaxy Tab S9", "Lenovo M10", "iPad 9th gen"], h=[256, 384, 512], e=(1, 40))))

    s.t("Turn what we know into a ticket per fix.",
        "I filed one for each of the four fixes with the reproduction and the owner.",
        B("gh issue list --label crash-6.4.0 --json number,title,assignees", V(
            "#1412 Tile cache race (maps) | #1413 Location service ANR (tracking) | #1414 Photo upload OOM (media) | #1415 GPX import crash (ios)\n\nlinked older issues",
            "#{n2} closed {t}", n2=(800, 1400), t=["tile flicker", "slow import", "photo rotation", "gps drift", "widget blank"])))

    s.second_half()

    s.t("Go. Tile cache fix first.",
        "I switched to a synchronized LruCache sized by bytes and made get return nullable so the renderer can draw a placeholder. The disk layout is untouched.",
        B("git diff -- app/src/main/java/com/trailmap/tiles", V(
            "-    private val memory = LinkedHashMap<TileKey, Tile>(maxEntries, 0.75f, true)\n+    private val memory = object : LruCache<TileKey, Tile>(cacheBytes(activityManager)) {\n+        override fun sizeOf(key: TileKey, value: Tile) = value.bytes.size\n+    }\n-    fun get(key: TileKey): ByteArray {\n+    fun get(key: TileKey): ByteArray? = memory.get(key)?.bytes ?: disk.read(key)?.also { memory.put(key, it) }?.bytes\n cacheBytes = memoryClass / 8, capped at 48 MB\n\ncall sites updated for nullable return",
            " app/src/main/java/com/trailmap/{pkg}/{cls}{i}.kt | {c} +-", pkg=["map", "regions", "widgets"], cls=["TileProvider", "MapRenderer", "MiniMap", "RouteOverlay"], c=(1, 14))),
        B("./gradlew :tiles:testDebugUnitTest --tests '*StressTest' -i -Piterations=5000", V(
            "after fix: 0 of 5000 iterations failed; mean get latency 0.84 ms (was 0.61 ms); memory cache hit rate 91.3%\n\niteration log",
            "iter={i:04d} keys={k} hit_rate={h:.3f} get_us={g} ok", k=(300, 900), h=(0.86, 0.95), g=(410, 1900))))

    s.t("Does the new cache size hurt panning on the cheap phones?",
        "No. Frame times on the A14 are about the same, with a few more disk reads when zoomed far in.",
        B("./gradlew :macrobenchmark:connectedCheck -Pandroid.testInstrumentationRunnerArguments.class=MapPanBenchmark", V(
            "MapPanBenchmark on Galaxy A14 (10 iterations)\n             frameDurationCpuMs P50  P90   P99   jank%\nv6.4.0                         9.8  18.4  41.7   6.1\nfix branch                    10.1  17.9  38.2   5.4\n\nframes",
            "iter={it} frame={i} cpu_ms={c:.1f} overrun_ms={o:.1f}", it=(1, 10), c=(4.0, 36.0), o=(-9.0, 14.0))))

    s.t("Now the location service.",
        "startForeground now runs first with a placeholder notification, the point query moved off the main thread, and pruning is back with an index.",
        B("git diff -- app/src/main/java/com/trailmap/location app/src/main/java/com/trailmap/tracks", V(
            "+        startForeground(NOTIF_ID, placeholderNotification())\n+        scope.launch(Dispatchers.IO) { resumeUnsynced() }\n+    fun pruneSynced() = dao.deleteSynced(olderThanDays = 7)   // was 3 before 6.4.0; elevation smoothing needs 7\n+    @Query(\"CREATE INDEX IF NOT EXISTS points_synced_ts ON points(synced, ts)\")   // Room migration 11 -> 12\n+    fun loadUnsynced(limit: Int = 5000): List<Point>\n\nfiles",
            " app/src/{dir}/java/com/trailmap/{pkg}/{cls}{i}.kt | {c} ++-", dir=["main", "test", "androidTest"], pkg=["tracks", "location"], cls=["TrackRepository", "PointDao", "Migration", "Service"], c=(2, 60))),
        B("adb shell am instrument -w -e class com.trailmap.tracks.MigrationTest ... && python tools/time_queries.py big.db", V(
            "Room migration 11->12 on a 3.9M row db: passed, index build 4.2 s, run once on a background thread\nloadUnsynced after migration: 38 ms (was 6,812 ms)\n\nsample queries",
            "run {n}: points={p} unsynced={u} query_ms={q}", p=(300000, 3900000), u=(100, 120000), q=(12, 61))),
        B("adb shell am start-foreground-service ... (50 cold starts, 1.4M points)", V(
            "cold starts: 50; ANRs: 0; time to startForeground p50=96 ms max=410 ms\n\nstart  to_foreground_ms  resume_ms",
            "{n:>5} {f:>17} {rs:>10}", f=(60, 390), rs=(40, 900))))

    s.t("And the photos?",
        "Photos are decoded one at a time with a sample size chosen from the image bounds, and recycled after upload. The memory test now stays far below the limit.",
        B("git diff -- app/src/main/java/com/trailmap/photos && cat memtrace_after.csv", V(
            "-        val bitmaps = uris.map { BitmapFactory.decodeFile(it) }\n+        uris.forEach { uri -> decodeSampled(uri, maxEdge = 2048).use { api.upload(it.toJpeg(85)) } }\nUploadMemoryTest 40 x 108MP, heap 256 MB: passed, peak heap 94 MB, duration 71 s\n\nms,java_heap_mb,photo_index",
            "{ms},{h:.1f},{p}", ms=lambda r, i: i * 110, h=(38.0, 92.0), p=(0, 39))),
        B("python tools/compare_jpeg.py --quality 90 85 samples/", V(
            "quality 90 vs 85 on 60 summit photos: average upload 1.31 MB -> 0.92 MB; SSIM 0.991 -> 0.987\n\nfile          q90_kb  q85_kb  ssim85",
            "IMG_{i:04d}.jpg  {a:>6}  {b:>6}  {s:.3f}", a=(700, 2400), b=(500, 1700), s=(0.979, 0.993))))

    s.t("iOS importer next.",
        "Missing elevation is now treated as unknown and filled from our terrain tiles when available. The whole corpus imports without crashing.",
        B("git diff -- ios/TrailMap/Import/RouteImporter.swift && xcodebuild test -only-testing:ImportTests", V(
            "-        let ele = Double(node.child(\"ele\")!.text)!\n+        let ele = node.child(\"ele\").flatMap { Double($0.text) }\nImportTests: 41 passed, 0 failed (18.6 s)\n\ncorpus replay",
            "gpx_{i:03d}.gpx imported points={p} elevation={e} ms={ms}", p=(20, 15000), e=["file", "file", "terrain", "none"], ms=(4, 380))),
        B("xcrun xctrace export --input import.trace", V(
            "largest file (15,000 points): parse 212 ms, terrain lookup 640 ms, peak memory 61 MB\n\nsample t_ms symbol",
            "{i} {t} {sym}", t=lambda r, i: i * 3, sym=["XMLParser.parse", "RouteImporter.parse", "TerrainStore.elevation", "CoreData.save", "MapOverlay.build"])))

    s.t("Cut a 6.4.1 beta for both.",
        "Both betas are uploaded. Android is build 6041007 and iOS is 6041012, and testers have been notified.",
        B("fastlane android beta", V(
            "uploaded com.trailmap 6.4.1 (6041007) to beta track, 2026-10-22T09:14:00Z; aab 48.7 MB; testers 1,850\n\nbuild log",
            "{t} [gradle] :{m}:{task} {st}", t=at("2026-10-22", 9, 0, 900), m=["app", "tiles", "tracks", "photos", "sync"], task=["compileReleaseKotlin", "lintVitalRelease", "minifyReleaseWithR8", "mergeReleaseResources", "bundleRelease"], st=["SUCCESS", "UP-TO-DATE", "FROM-CACHE"])),
        B("fastlane ios beta", V(
            "uploaded TrailMap 6.4.1 (6041012) to TestFlight 2026-10-22T09:31:00Z; ipa 71.2 MB; external testers 640\n\nbuild log",
            "{t} ▸ {act} {f}{i}.swift", t=at("2026-10-22", 9, 15, 800), act=["Compiling", "Linking", "Signing"], f=["RouteImporter", "MapView", "TrackStore", "ShareController"])))

    s.t("Two days later: what does the beta look like?",
        "Good so far: Android crash-free sessions are 99.54% in beta and there are no ANRs from the location service. One new low-volume crash appeared in the placeholder notification on Android 14.",
        B("crashctl stability --track beta --version 6.4.1", V(
            "beta 6.4.1 after 48h\nandroid sessions=9,412 crash_free=99.54% anr_rate=0.22% new_groups=1 (A-5602, 11 events)\nios     sessions=3,206 crash_free=99.71% new_groups=0\n\nsession sample",
            "s_{hex} {p} {d} duration_s={s} offline={o} crashed=no", p=["android", "android", "ios"], d=ANDROID + IOS, s=(20, 9000), o=["true", "false"])),
        B("crashctl event A-5602 --latest 11", V(
            "A-5602 android.app.ForegroundServiceStartNotAllowedException; all 11 events on Android 14, app restarted by system after reboot; 9 devices\n\nevents",
            "evt_{hex} {d} os=14 since_boot_s={b}", d=["Pixel 8", "Galaxy S23", "OnePlus Nord 3", "Pixel 6a"], b=(12, 90))))

    s.t("Fix that before we promote.",
        "The service is now resumed through a notification the user taps after a reboot, which Android 14 allows. The new build replaces the beta.",
        R("app/src/main/java/com/trailmap/location/BootReceiver.kt",
          "class BootReceiver : BroadcastReceiver() {\n    override fun onReceive(context: Context, intent: Intent) {\n        if (intent.action != Intent.ACTION_BOOT_COMPLETED) return\n        if (!RecordingState.wasRecording(context)) return\n        if (Build.VERSION.SDK_INT >= 34) {\n            Notifications.showResumeRecording(context)   // user tap starts the service\n        } else {\n            context.startForegroundService(Intent(context, LocationForegroundService::class.java))\n        }\n    }\n}\n"),
        B("./gradlew connectedCheck -Pandroid.testInstrumentationRunnerArguments.class=BootResumeTest", V(
            "BootResumeTest on API 29, 33, 34, 35: 16 passed, 0 failed; uploaded as 6.4.1 (6041009)\n\nlogcat",
            "{t} I BootReceiver: api={a} wasRecording={w} action={ac}", t=at("2026-10-24", 11, 0, 1500), a=[29, 33, 34, 35], w=["true", "false"], ac=["startService", "showResume", "ignored"])))

    s.t("Promote to production, staged as usual.",
        "Both platforms are at the first stage. I set the halt threshold from the checklist on the dashboard alert.",
        B("fastlane android promote rollout:0.05 && crashctl alert set --metric crash_free --min 99.3", V(
            "android 6.4.1 (6041009) production rollout 5% started 2026-10-25T08:00:00Z; alert id AL-771 created\n\nadoption by hour",
            "{t} users_on_6.4.1={u} sessions={s}", t=at("2026-10-25", 8, 0, 600000), u=(100, 9000), s=(20, 900))),
        B("fastlane ios release phased:true", V(
            "iOS 6.4.1 (6041012) phased release day 1 of 7 (1% of users), approved by review 2026-10-25T06:42:00Z\n\nphase schedule and installs",
            "{t} installs={u} crashes={c}", t=at("2026-10-25", 7, 0, 600000), u=(1, 300), c=(0, 0))))

    s.t("Check the 5% stage.",
        "The first stage is healthy and well above the halt threshold, so I moved Android to the next step.",
        B("crashctl stability --version 6.4.1 --since 24h", V(
            "production 6.4.1, first 24h at 5%\nandroid sessions=21,870 crash_free=99.58% anr_rate=0.27% users_affected=64\nios     sessions=2,944 crash_free=99.66%\n\ncrashes in window",
            "{t} {g} {d} count=1", t=at("2026-10-25", 8, 0, 420000), g=["A-5388", "A-5521-residual", "A-5602", "A-5107", "A-5230"], d=ANDROID)))

    s.t("A-5521 still shows up? I thought we fixed it.",
        "Those few events are from a home screen widget that builds its own cache with the old class. I moved the widget onto the shared one for the next build.",
        B("crashctl event A-5521 --version 6.4.1 --full", V(
            "A-5521 on 6.4.1: 7 events, 5 users, all from TileWidgetProvider.kt:64 (process :widget)\nstack: LegacyTileCache.get(LegacyTileCache.kt:51) <- TileWidgetProvider.render\n\nbreadcrumbs",
            "{t} widget.{e}", t=at("2026-10-25", 14, 0, 2100), e=["update", "tile.request", "tile.evict", "render", "options_changed"])),
        G("LegacyTileCache", "app/src", V(
            "app/src/main/java/com/trailmap/widgets/TileWidgetProvider.kt:64:    private val cache = LegacyTileCache(store, 64)\napp/src/main/java/com/trailmap/widgets/LegacyTileCache.kt:12:class LegacyTileCache\ntest references",
            "app/src/test/java/com/trailmap/widgets/LegacyTileCacheTest{i}.kt:{ln}:    val cache = LegacyTileCache(fake, {sz})", ln=(10, 200), sz=[4, 16, 64])))

    s.t("How's 20%?",
        "Stable and comparable to 6.3.2. The alert has not fired.",
        B("crashctl stability --version 6.4.1 --since 48h --by device", V(
            "production 6.4.1 at 20% (48h): android crash_free=99.57% anr_rate=0.29% sessions=96,330\nworst device: Galaxy A14 at 99.18%; best: Pixel 8 at 99.81%\n\ndevice              os  sessions  crash_free",
            "{d:<18} {o:>3} {s:>9}  {c:.2f}%", d=ANDROID, o=(11, 15), s=(40, 2600), c=(99.18, 99.81))),
        B("crashctl stability --version 6.4.1 --since 48h --by region", V(
            "no region below 99.4%; offline sessions share 38% (6.4.0: 37%)\n\nregion sessions crash_free offline_share",
            "{rg} {s} {c:.2f}% {o:.2f}", rg=REGIONS, s=(200, 9000), c=(99.4, 99.8), o=(0.2, 0.6))))

    s.t("Write down what we'd do differently, for the retro. Start with why testing missed the tile race.",
        "The unit tests only ever touched the cache from one thread, and no test device had more than two offline regions. I added the stress test to CI and a fixture with many regions.",
        G("OfflineTileCache", "app/src/test app/src/androidTest", V(
            "before 6.4.1: 6 tests referenced the cache, 0 multi-threaded; device lab fixture regions=2\nnow: OfflineTileCacheStressTest runs in CI with 200 iterations; fixture regions=9\n\nreferences",
            "app/src/{d}/java/com/trailmap/tiles/{f}{i}Test.kt:{ln}: OfflineTileCache(store)", d=["test", "androidTest"], f=["Cache", "Provider", "Region"], ln=(8, 240))),
        B("gh run list --workflow android.yml --limit 40", V(
            "CI duration with stress test: median 14m22s (was 13m05s)\n\nrun   result  duration  branch",
            "{id}  {r:<7} {m}m{sec:02d}s  {b}", id=lambda r, i: 8800 - i, r=["success"] * 9 + ["failure"], m=(12, 16), sec=(0, 59), b=["main", "fix/tile-widget", "release/6.4.1", "chore/deps"])))

    s.t("Finish the rollout if it still looks right.",
        "Android is at full rollout and iOS is on day four of the phased release. Store reviews mentioning crashes have mostly stopped.",
        B("fastlane android promote rollout:1.0 && crashctl stability --version 6.4.1 --since 72h", V(
            "android 6.4.1 at 100% since 2026-10-30T08:00:00Z: crash_free=99.63% anr_rate=0.26% sessions=188,540\n\nhourly",
            "{t} sessions={s} crashes={c}", t=at("2026-10-30", 8, 0, 1800000), s=(400, 3200), c=(0, 11))),
        B("python tools/store_reviews.py --since 2026-10-26", V(
            "since 6.4.1: 1-2 star reviews 52 in 5 days; mentioning crash: 9; store rating 4.3\n\nreviews",
            "{d} {st}* [{os}] {txt}", d=lambda r, i: "2026-10-%02d" % (26 + i % 5), st=[1, 2, 4, 5, 5], os=["android", "ios"], txt=["fixed, thanks", "works offline again", "battery usage is high on long hikes", "widget closed once", "would like route sharing", "import works now"])))


    s.t("Add a startup metric so we'd see a regression like the service one before users do.",
        "I added a trace around service start and a dashboard alert on its 95th percentile.",
        B("git diff -- app/src/main/java/com/trailmap/perf && crashctl perf alert set --trace location_service_start --p95 1000", V(
            "+    Trace.beginSection(\"location_service_start\")\n+    Trace.endSection()\nalert AL-779: location_service_start p95 > 1000 ms (current p95 212 ms on 6.4.1)\n\nrecent samples",
            "{t} device={d} ms={ms}", t=at("2026-10-31", 6, 0, 120000), d=ANDROID, ms=(60, 520))),
        B("crashctl perf report --trace location_service_start --version 6.4.1", V(
            "p50 88 ms, p95 212 ms, p99 640 ms over 41,377 starts\n\ndevice samples p95_ms",
            "{d} {n2} {p}", d=ANDROID, n2=(200, 9000), p=(120, 480))))

    s.t("Do the same database growth problems exist on iOS?",
        "iOS still prunes synced points, so the table stays small there. I checked a few diagnostic bundles to confirm.",
        G("pruneSynced|deleteSynced", "ios/", "ios/TrailMap/Tracks/TrackStore.swift:88:    func pruneSynced(olderThan days: Int = 7)\nios/TrailMap/Sync/SyncCoordinator.swift:61:        store.pruneSynced()\n"),
        B("python tools/field_db_stats.py --platform ios --from support-uploads/", V(
            "iOS bundles: 96; median points rows 18,400; max 212,000; median db 4 MB\n\nbundle points db_mb",
            "bundle_{i:03d} {p} {m:.1f}", p=(100, 212000), m=(0.3, 31.0))))

    s.t("Clean up the dead LegacyTileCache.",
        "The class and its tests are gone and the widget uses the shared cache. This goes into the next regular release.",
        B("git diff --stat && ./gradlew test", V(
            " 6 files changed, 14 insertions(+), 212 deletions(-)\nBUILD SUCCESSFUL: 1,188 tests, 0 failed\n\ntest tasks",
            "> Task :{m}:{t}{i} {r}", m=["app", "tiles", "tracks", "photos"], t=["testDebugUnitTest", "testReleaseUnitTest", "lint"], r=["", "UP-TO-DATE", "FROM-CACHE"])),
        B("./gradlew :app:bundleRelease && bundletool get-size total", V(
            "release 6.4.2 candidate: download size 31.4 MB (6.4.1: 31.5 MB)\n\nr8 removed",
            "com.trailmap.{p}.{c}{i}: {n2} bytes", p=["widgets", "tiles", "ui", "sync"], c=["Legacy", "Helper", "Compat"], n2=(80, 4000))))

    s.t("Is the preload radius safe to put back to 3 now?",
        "Yes for 6.4.1 and later. I scoped the flag by app version so old clients stay at 1.",
        B("rcctl set tiles.preload_radius 3 --platform android --min-version 6.4.1 && crashctl events A-5521 --version 6.4.1 --since 24h", V(
            "rule saved 2026-11-01T10:00Z; A-5521 on 6.4.1 in last 24h: 2 events (widget only)\n\nfetch log",
            "{t} client=c_{hex} app={v} radius={r}", t=at("2026-11-01", 10, 0, 5000), v=["6.4.1", "6.4.1", "6.4.1"], r=[3])),
        B("python tools/version_adoption.py", V(
            "android active users: 6.4.1 78.2%, 6.4.0 13.1%, 6.3.x and older 8.7%\n\nday v641 v640",
            "2026-10-{d} {a:.1f} {b:.1f}", d=(25, 31), a=(1.0, 78.0), b=(10.0, 80.0))))

    s.t("How much did all this cost in support terms? Management will ask.",
        "Crash-related tickets peaked the week of the release and are back to their usual level.",
        B("python tools/support_cases.py --weekly --since 2026-09-28", V(
            "weekly crash-related tickets: wk40 22, wk41 37, wk42 261, wk43 198, wk44 41\nrefund requests citing crashes: 17\n\nticket week platform",
            "TM-{n2} wk{w} {p}", n2=(19000, 21999), w=(40, 44), p=["android", "android", "ios"])),
        B("python tools/subscriptions.py --churn-reason crash", V(
            "cancellations citing stability since 2026-10-11: 44 (prior 3 weeks: 6); monthly revenue affected 219 EUR\n\ncancel_id date plan",
            "c_{hex} 2026-10-{d} {p}", d=(12, 31), p=["monthly", "yearly"])))




# Sessions were completed and hashed here; the questions were written afterwards.
FROZEN = "73014557c98522720e626e96b1e61c7ad2748cb2859a9e0b031e93faa43a4518"


def DRAW(n0, n1):
    """A seeded permutation of the tool outputs (flat call index) of each half."""
    r = random.Random("draw-mobile")
    return [r.sample(range(n0), n0), r.sample(range(n1), n1)]


# (half, draw position, reason) for drawn outputs passed over.
SKIPPED = []

def questions(q):
    q.detail(0, 0, "In the ANR reports for the location service on 6.4.0, how long was the main thread typically stuck in the unsynced-points query on affected devices, and how many unsynced points did they have?",
        chk("On devices hit by the location service ANR, the median time blocked in TrackRepository.loadUnsynced() was 6.8 s.", val("6.8"), val("6,800")),
        chk("The median number of unsynced points on those devices was 48,200.", val("48,200"), r"(?<![\d.])48(\.2)?\s*k\b"))
    q.detail(0, 1, "Which commit took out the pruning of synced points, and how many days of synced points did the old pruning keep?",
        chk("Commit c81f2ab removed pruneSynced().", r"\bc81f2ab"),
        chk("The old pruneSynced() deleted synced points older than 3 days.", r"olderThanDays\s*=\s*3\b", r"(keep|kept|older than|retain\w*|prun\w*|delet\w*)\b[^.\n]{0,40}(?<![\d.])(3|three)[\s-]*days?\b", r"(?<![\d.])(3|three)[\s-]*days?[\s-]*(of\s+)?(synced|points|data|retention|worth|history)"))
    q.work(0, 2, [(0, 4), (0, 2)], "Write the standup triage summary for 6.4.0: event counts for each of the four biggest crash groups, how many users the tile-cache one hit, and what share of tile-cache events came from people with five or more offline regions.",
        chk("The OfflineTileCache NullPointerException (A-5521) had 4,810 events.", val("4,810")),
        chk("The LocationForegroundService ANR (A-5540) had 3,122 events.", val("3,122")),
        chk("The photo upload OutOfMemoryError (A-5507) had 1,874 events.", val("1,874")),
        chk("The iOS RouteImporter crash (I-2210) had 1,433 events.", val("1,433")),
        chk("The tile-cache crash affected 2,977 users.", val("2,977")),
        chk("83% of tile-cache crash events came from devices with 5 or more offline regions.", r"(?<![\d.])83\s*%"))
    q.detail(1, 0, "At the 20% stage of the 6.4.1 rollout, what was the crash-free rate on the worst device model?",
        chk("At 20% rollout the worst device was the Galaxy A14 at 99.18% crash-free sessions.", r"(?<![\d.])99\.18", r"(?<![\d.])99\.2\s*%"))
    q.detail(1, 1, "In the map panning benchmark, what were P99 frame time and jank percentage on the fix branch?",
        chk("On the fix branch the P99 frame CPU time was 38.2 ms.", val("38.2"), r"(?<![\d.])38\s*ms"),
        chk("On the fix branch jank was 5.4%.", val("5.4")))
    q.work(1, 2, [(1, 27), (1, 5)], "Write a short note on location-service start health after the fix: p50, p95 and p99 from the production trace, how many starts that covers, the p95 alert threshold we set, and the p50 we had seen in the cold-start test on the bench.",
        chk("The production location_service_start p50 was 88 ms.", r"(?<![\d.,])88\s*(ms\b|\|)", r"p50\W{0,20}88(?!\d)"),
        chk("The production location_service_start p95 was 212 ms.", val("212")),
        chk("The production location_service_start p99 was 640 ms.", val("640")),
        chk("The production trace covered 41,377 service starts.", val("41,377"), r"(?<![\d.])41\.4\s*k\b"),
        chk("The alert fires when location_service_start p95 exceeds 1000 ms.", val("1,000"), r"(?<![\d.])1(\.0)?\s*s(ec(ond)?)?\b"),
        chk("In the bench cold-start test the p50 time to startForeground was 96 ms.", r"(?<![\d.,])96\s*(ms\b|\|)", r"p50\W{0,20}96(?!\d)"))
    q.stated("What constraint did I put on the hotfix regarding how map tiles are stored, and why?", [(0, 3)],
        chk("The hotfix must not change the on-disk tile format, because users download regions at home and are offline on the trail, so a forced re-download would strand them.", r"on.?disk", r"(tile|storage) format", r"re-?download"))
    q.stated("Why did our testing miss the tile cache race before release?", [(1, 12)],
        chk("Testing missed it because the unit tests used the cache from a single thread only and no test device had more than two offline regions.", r"(one|single)[\s-]*thread", r"(two|2) offline regions"))
    q.absent("What did crash-free sessions look like for the Wear OS companion app?")


def build():
    return make(globals()).build()
