# IntelliJ IDEA with JetBrains shared indexes: a JVM baseline for 15 (draft, UNSCORED)

First increment, 2026-11-17, following Sam's decision of 2026-11-17 to accept the
JetBrains User Agreement and the shared-index download consent for this benchmark.
Pinned in [`config/baseline-intellij-v1.toml`](../config/baseline-intellij-v1.toml)
(status draft). Code in [`rote15/intellij/`](../rote15/intellij/). **Not integrated** into
`baselines.py` or the report (see "Proposed integration").

**All timings are single runs on a shared machine that was in use** (another worker's
baseline ran in the same experiment). Every number is UNSCORED.

## What was installed and what was asserted

| Item | Value |
| --- | --- |
| IDE | IntelliJ IDEA 2026.3, build **263.7307.200** (unified distribution, product code IU), released 2026-11-05 |
| Download | `https://download.jetbrains.com/idea/idea-2026.3-aarch64.dmg`, 1,559,271,818 bytes |
| sha256 | `6de6512375736915faec6166026a7572dd03a03fa7e8c87bb51f8fef3d5cc5aa`, equal to the published `idea-2026.3-aarch64.dmg.sha256` |
| Extracted | `build/intellij/ide/IntelliJ IDEA.app` (`hdiutil attach -readonly` + `ditto`) |
| User agreement | **JetBrains User Agreement, Version 2.0, effective April 10, 2025** (`eua.html` in `lib/intellij.platform.resources.jar`). Asserted headlessly with `-Djb.consents.confirmation.enabled=false -Djb.privacy.policy.text=<!--999.999-->` (as JetBrains' own IDE test starter does); headless app starters show no dialog |
| Shared-index consent | `-Dshared.indexes.download.auto.consent=true` (registry key of the bundled "Shared Indexes" plugin `intellij.indexing.shared.core`), with `-Dshared.indexes.download=true -Dshared.indexes.jdk.download=true -Dshared.indexes.maven.download=true -Dshared.indexes.wait.default=true` |
| Project JDK | the experiment's pinned Corretto 25.0.4.8.1 (mise), registered by the starter as `rote15-jdk` |
| Extra JDK (for the CDN check only) | Corretto 21.0.2.13.1 macOS aarch64, `amazon-corretto-21.0.2.13.1-macosx-aarch64.tar.gz`, sha256 `14bb4b9146a15daad93b273a952f88f4e0e6256b2cdd9f45c1447555000a27ac` (matches the corretto/corretto-21 GitHub release notes), in `build/intellij/jdk/` |

No account was created, nothing was signed in to, no trial was started, no licence key
was entered. The IDE runs in its free tier: its log says `Marking plugins 'disabled':
[com.intellij.modules.ultimate]` and `Trial was not started, skipping paid plugins
loading`. Nothing in the query set needs an Ultimate feature.

### Account isolation: one problem found and fixed (needs Sam's attention)

Isolating `HOME` and `user.home` is **not enough** on macOS. `java.util.prefs` writes to the
account-wide `~/Library/Preferences/com.apple.java.util.prefs.plist`, whatever `HOME`
says. On this machine that file already holds a JetBrains Account token
(`jetbrains/auth-tokens/account_jetbrains_com`) left there by an earlier JetBrains tool.
In the first two runs (14:08 and 14:09) the IDE:
- logged `trialPromotion - No available licenses found` (a licence query that succeeded);
- logged `Cannot load the AI terms through JetBrains Account: Error fetching agreement
  for AI / <the account's e-mail>`.

So it **used the existing account credential** to query licences and the AI terms. It
started no trial and changed no licence.

It also wrote to the real home:
- `~/Library/Preferences/com.apple.java.util.prefs.plist` (modified at 14:09:00; the
  content written is unknown: the token key was already there);
- a new `~/Library/Preferences/jetbrains.iu.263.plist` (14:08:53, holding one empty
  `noncommerciallicense/` node).

Fix (in every later run):
- [`prefs/MemoryPreferencesFactory.java`](../rote15/intellij/prefs/rote15/prefs/MemoryPreferencesFactory.java),
  an in-memory `PreferencesFactory` on `-Xbootclasspath/a`, set with
  `-Djava.util.prefs.PreferencesFactory=rote15.prefs.MemoryPreferencesFactory`.
- Git and the AI/account-facing plugins disabled (see the config).

After the fix:
- the log says `Get licenses: request requires authentication`;
- no account e-mail appears;
- both plists keep their 14:09:00 / 14:08:53 timestamps across all later runs.

Sam may want to delete `~/Library/Preferences/jetbrains.iu.263.plist`. I did not touch
either plist.

Network the IDE still makes (headless, no account): update check
(`www.jetbrains.com/updates/updates.xml`), Marketplace plugin-update queries
(`plugins.jetbrains.com`), and the shared-index CDN (`index-cdn.jetbrains.com`). These are
not charged in TTR (the JDT LS session makes none).

## Shared indexes: what is actually available (increment 2)

Evidence is the IDE log (`build/intellij/work/<config>/<variant>/<mode>/log/idea.log`,
`#com.intellij.indexing.shared` at DEBUG) and the CDN itself.

- **Bundled with the IDE:** one JDK shared index,
  `Contents/jdk-shared-indexes/jdk-30f59d01ecdd-ac68fc9d2b05.ijx` (84.4 MB). It is built for
  the IDE's own runtime (JBR 25), not for the project JDK. It is attached to the project
  anyway because many of the JDK's files are identical. Log: `Chunk
  bundled-jdk-30f59d01ecdd-… is registered for project 'proj': matching: (fb=103,
  stub=152), incompatible: (fb=4, stub=0), unknown: (fb=22, stub=47)`.
- **JDK shared indexes from the CDN: none usable for this IDE build.**
  - `https://index-cdn.jetbrains.com/v2/jdk/list.json.xz` (9,156 bytes, 531 names) lists
    nothing newer than JDK 22 and 21.0.2. Its newest index metadata are dated 2024-03-18,
    built by IU-241.x (2024.1).
  - For Corretto 25.0.4 the IDE logs `…/jdk/1c41d607… is not listed, will be skipped`
    (also `-25.0.4` and `-25`), then `No shared indexes are found`.
  - With the listed Corretto 21.0.2 as project JDK it fetches `-21.0.2/index.json.xz` and
    `-21/index.json.xz`, then logs `No suitable shared indexes are found`. The 44 entries
    are for IU-241 builds, and the index format is build-specific.
  - So nothing is downloaded (0 bytes in `system/shared-index`). The cost is three or four
    CDN round trips (about 1.5 s, in parallel with indexing).
- **Maven-library shared indexes: not reachable.**
  - `https://index-cdn.jetbrains.com/v2/mvn/list.json.xz` and `…/v2/mvn/` answer
    **HTTP 403 AccessDenied** (S3), from the IDE and from curl.
  - The IDE never asked for Maven indexes for our libraries. No `MavenSuggester` line
    appears, even with the libraries named `Maven: g:a:v` and their jars in Maven layout.
    I did not find out whether it also needs Maven-imported libraries, because the CDN
    refuses the list anyway.
  - Whether a licence would open that CDN is **unknown**. Nothing in the free tier asks
    for one.
- **Project shared indexes** ("Shared Project Indexes", paid plugin 14437): not bundled,
  not tried. That needs a licence, so it stops there.

Conclusion: for this IDE build, "shared indexes on" means the bundled JBR index only.
The comparison below therefore uses two variants:
- **shared-on**: the plugin enabled with downloads and consent;
- **shared-off**: the Shared Indexes plugin disabled (`intellij.indexing.shared.core` in
  `disabled_plugins.txt`). With only `shared.indexes.download=false`, the bundled index
  is still attached.

## The headless session (increments 3 and 4)

- **Starter.** [`plugin/src/rote15/intellij/Rote15Starter.java`](../rote15/intellij/plugin/src/rote15/intellij/Rote15Starter.java)
  is an `ApplicationStarter` (`appStarter id="rote15-queries"`, headless, `NOT_IN_EDT`).
  - It is compiled with `javac --release 21` against the IDE's jars (no Gradle, no
    Maven) and packaged as a plugin under the session's own `idea.plugins.path`.
  - It registers the JDK and opens the generated project (`ProjectUtil.openOrImport`;
    `-Didea.trust.all.projects=true`).
  - It attempts every query each 0.5 s while the project is in smart mode. Index queries
    cannot run in dumb mode, so a pass made then answers nothing.
  - It stops when everything is answered, or when a pass made after 3 s of stable smart
    mode answers nothing new (the JDT LS driver's rule).
  - It writes `answer`/`miss` lines with epoch-ms timestamps.
- **Project model.** [`session.py`](../rote15/intellij/session.py) `idea_project` writes
  `.idea/` and `consumer.iml` from the same input the JDT LS session uses:
  `baselines.jvm_inventory` (00's resolved closure).
  - Every jar is a project library (`Maven: g:a:v`) with its sources jar attached.
  - The own source roots are the clone root (Java), or each top-level source set
    directory of the kit (Kotlin: `commonJvmAndroid/`, `jvmMain/`, …).
  - Language level is from 00's run; Gradle is disabled; the Maven plugin is enabled but
    imports nothing (no `pom.xml` in the clone).
- **Fresh state.** Cold uses an empty `idea.system.path` (caches, VFS, indexes) and an
  empty `idea.config.path`. Warm reuses both from the cold session of the same variant.
  `HOME`/`user.home` are under the session directory; `java.util.prefs` is in memory.
- **Measurement.** `/usr/bin/time -l` around the launcher (the macOS launcher runs the
  JVM in-process) gives wall, user+sys CPU and peak RSS. The process is niced (10).
- **Output.** `results/intellij/<utc>-<config>-<variant>-<mode>.json` holds:
  - `answers` in the JDT LS session's shape: `{qid: {t, detail}}`, `t` seconds from the
    launch, null when unanswered;
  - IDE events, `indexing_ms` (the IDE's own `Unindexed files update took N ms`), the
    registered shared-index chunks, the shared-index log lines, the system directory
    size, and the closure inventory.

### Answer checks (the JDT LS checks, as close as the IDE allows)

| Kind | JDT LS (baselines.py) | IntelliJ (starter) |
| --- | --- | --- |
| declaration (+docs) | `workspace/symbol` finds the class, `documentSymbol` finds the member within ±1 line of the truth, `hover` is non-empty | the **file-name index** (`FilenameIndex`) finds the truth file in the unit's sources jar; a `PsiNamedElement` of that name whose identifier is within ±1 line of the truth; documentation non-empty: `generateDoc`, else quick-navigate info, else a doc comment, else the platform documentation hint (`PsiDocumentationTargetProvider` → `computeDocumentationHint`, the hover analogue; Kotlin K2 answers only there) |
| prefix | every expected name among `workspace/symbol` results | every expected name among the names of the Go to Class + Go to Symbol contributors (`ChooseByNameContributor`, all scopes) |
| references | definition at the first truth site, then references; every truth site (file, line) in the result | `findReferenceAt` + `resolve` at the same anchor column (`baselines.anchor_col`), then `ReferencesSearch` over `allScope` (project + libraries, which includes library sources); every truth site (sources jar, file, line) in the result |
| own | the same, anchored at the consumer's own use | the same |

Differences that matter:
- Declarations are located through the sources jar's file name, not a class-name
  search. Both are index lookups.
- Kotlin library declarations are answerable here (the Kotlin plugin parses `.kt`
  library sources). JDT LS cannot answer them ("Kotlin-level declaration").
- The answers are checked inside the starter, so timing is credited at the first
  correct answer. The raw answers are not exported, so `rote15 check` cannot re-check
  them yet (see the integration).

## Results

Run 2026-11-17, 14:15–14:31 PST.
- The sessions are `results/intellij/2026111722{15..31}*.json`; `summary.py --since
  20261117T2215` selects them.
- Earlier runs are in `results/intellij/superseded/`.
- Some configurations were re-run after harness fixes; the latest session per
  (configuration, variant, mode) counts.
- One session per cell (no repetitions).
- JDT LS numbers come from `results/20261117T022210Z-9dd1884f` (README, "JVM run with the
  demand link step"), cold rep 0, same query sets.

Command per cell, from `experiments/15-time-to-ready`:

```sh
mise exec -- python3 -m rote15.intellij.session <config> {cold|warm} {on|off}
mise exec -- python3 -m rote15.intellij.summary --since 20261117T2215   # per-config table
```

### Aggregate (medians over configurations)

| Group | Variant | Mode | Answered | decl / prefix / refs / own | TTR session s (min–max) | TTR cold broadband / far s | TTR on Q_both, IntelliJ / JDT LS (median ratio) | CPU s | peak RSS MiB | IDE indexing ms |
| --- | --- | --- | ---: | --- | --- | --- | ---: | ---: | ---: | ---: |
| Java (8) | shared-on | cold | 0.98 | 0.99 / 1.00 / 0.97 / 0.97 | 11.57 (8.7–13.1) | 13.03 / 14.62 | 1.55 | 115 | 3,255 | 4,270 |
| Java (8) | shared-on | warm | 0.98 | 0.99 / 1.00 / 0.97 / 0.95 | 6.09 (4.3–7.6) | 6.22 / 6.22 | 0.89 | 48 | 2,483 | <1,000 |
| Java (8) | shared-off | cold | 0.98 | 0.99 / 1.00 / 0.97 / 0.97 | 13.09 (11.3–14.1) | 14.41 / 15.71 | 1.84 | 138 | 3,439 | 6,234 |
| Java (8) | shared-off | warm | 0.98 | 0.99 / 1.00 / 0.97 / 0.95 | 5.32 (4.9–6.4) | 5.53 / 5.53 | 0.78 | 41 | 2,231 | <1,000 |
| Kotlin (4) | shared-on | cold | 0.87 | 0.70 / 1.00 / 0.95 / 1.00 | 14.97 (12.1–16.7) | 15.88 / 17.08 | (no JDT LS) | 154 | 3,757 | 5,184 |
| Kotlin (4) | shared-on | warm | 0.87 | 0.70 / 1.00 / 0.95 / 1.00 | 8.29 (6.2–9.4) | 8.36 / 8.36 | – | 65 | 2,913 | <1,000 |
| Kotlin (4) | shared-off | cold | 0.87 | 0.70 / 1.00 / 0.95 / 1.00 | 15.65 (13.9–17.3) | 16.50 / 17.70 | – | 172 | 3,911 | 6,820 |
| Kotlin (4) | shared-off | warm | 0.87 | 0.70 / 1.00 / 0.95 / 1.00 | 7.87 (6.3–9.2) | 7.93 / 7.93 | – | 58 | 2,528 | <1,000 |

Java (8) is google-java-format, jib-core, retrofit, swagger-parser-v3, s3-transfer-manager,
spring-boot, springdoc-openapi-starter-webmvc-api and grpc-netty. Kotlin (4) is okhttp,
moshi-kotlin, ktor-client-okhttp and clikt (all `elide-jvm21`). hibernate-core: see below.

How to read it:
- **TTR session.** Time from launching the IDE to the last correct answer, on every query
  IntelliJ answers. It includes IDE start-up (about 2 s).
- **Cold TTR.** Adds what JDT LS's cold row adds (`report.baseline_side`):
  - 00's Elide resolution wall time;
  - the modeled download of the closure: jars + sources jars + POMs, graph depth + 1
    round trips, the same bytes JDT LS is charged;
  - 0 shared-index bytes, because nothing was downloaded. The few CDN round trips run in
    parallel with indexing and are not added.
- **Q_both.** Queries both IntelliJ and JDT LS answer. The ratio compares session times
  only, since both get the same resolution and download additions. JDT LS has no warm
  state (fresh workspace every session), so warm IntelliJ is compared with the same JDT
  LS session.
- **CPU** is user+sys of the whole IDE process; it uses 17 indexing workers.

### Findings

- **Answers.**
  - Java: IntelliJ answers 196/200 queries; JDT LS answers 126/200 on the same sets
    (0.62). IntelliJ answers every query JDT LS answers except one: s3-transfer-manager
    o3, below.
  - Kotlin: 87/100 (Kotlin-level declarations, Kotlin own code). JDT LS has no Kotlin
    baseline at all.
- **Not answered.** Every one has a recorded cause.
  - **13 declarations have no source span in the ground truth** ("no span or no sources
    jar for the unit"): s3 1, moshi 8, ktor 1, clikt 3. A position-based check cannot
    pass them in either tool. Most of the Kotlin gap is these.
  - **s3-transfer-manager**, two misses (it scores 22/25 with the declaration above):
    - r0 "no definition at anchor";
    - o3: 89 of 89 sites missing. JDT LS answers it. The anchor is `.add` in
      `ToString.builder(…).add("listeners", listeners)` (`software.amazon.awssdk.utils.ToString#add`).
      The IDE resolves it, but `ReferencesSearch` returns none of the own sites. This was
      not investigated: an overload chosen differently, or a search over a compiled
      library method.
  - **clikt r2:** the truth anchor is the `+` operator of `storage + elements.storage`.
    `anchor_col` finds no identifier there.
  - **google-java-format o3, warm only, both variants:** 8 of 53 own sites missing. Cold
    answers it. This was not investigated: a stale-index effect in the IDE, or the
    starter's stop rule.
- **Time.**
  - Cold, IntelliJ is slower than JDT LS on the shared queries: 1.55× (shared on) and
    1.84× (off).
  - Warm (persisted indexes), it is faster: 0.89× and 0.78×.
  - Against the Rote client (README: Java tier 1, cold broadband 1.65 s, warm 1.48 s),
    IntelliJ's cold broadband median is 13.0 s (shared on), about 7.9×. Its warm median
    is 6.2 s, about 4.2×. These are different query sets: the Rote figure is on Q_both
    with JDT LS.
- **Shared indexes, on vs off.**
  - With the only index available (the bundled JBR index), the IDE's own indexing time
    drops by about a third: 6.2 s → 4.3 s for Java, 6.8 s → 5.2 s for Kotlin.
  - Cold CPU drops by about 17% (138 → 115 s Java), and cold TTR by about 1.5 s.
  - Warm is unaffected, or slightly slower with the plugin on.
  - JetBrains-published shared indexes for the project JDK and for Maven libraries
    contributed **nothing**: none exist for this IDE build, or the CDN refuses access.
    That is the main finding for the "producer-published indexes" prior art.
- **Harness fix found by this run, which also affects JDT LS.** Ground-truth columns
  count a tab as 8 columns (javac). `baselines.anchor_col` indexes the raw line. On
  tab-indented sources (Spring, springdoc) it anchors on the wrong identifier or none.
  - The IntelliJ session expands tabs before calling it (`session.anchor_col`). That took
    spring-boot from 20 to 25/25 and springdoc from 19 to 25/25.
  - JDT LS's 0.35 reference rate on Java may be partly this. **Proposed:** fix
    `baselines.anchor_col` itself (a shared file, not edited here).

### hibernate-core (JDT LS never finished it, so it is outside the aggregate)

| Variant | Mode | Answered | TTR session s | CPU s | IDE indexing ms |
| --- | --- | ---: | ---: | ---: | ---: |
| shared-on | cold | 22/25 | 12.54 | 127.6 | 4,982 |
| shared-on | warm | 22/25 | 7.42 | 59.4 | 841 |
| shared-off | cold | 22/25 | 15.59 | 167.7 | 7,763 |
| shared-off | warm | 22/25 | 5.85 | 42.1 | – |

Its three misses are declarations with no source span in the truth. The JDT LS run in
the README was stopped at this configuration: own-code javac took 140 s per Rote client
run, and with JDT LS it did not fit the time box.

Disk use: the IDE is 4.4 GB extracted and its dmg 1.5 GB. Each variant's
`idea.system.path` held about 0.4–0.9 GB of caches and indexes, 10 GB over the matrix.
After the run I deleted the `system/` and `proj/` directories under
`build/intellij/work/`; logs, tasks and answers are kept.

## Proposed integration (not done)

1. `config/evaluation-v1.toml` (or v2): add `[baselines.jvm] intellij = "baseline-intellij-v1"`
   and the IDE pins. `make build` would call `rote15.intellij.session.install` (download
   with the sha256 check, like `jdtls_install`), `build_plugin` and `build_prefs`.
2. `baselines.py`:
   - add `"jvm-intellij": intellij.session.run_for_driver` to `SESSION`, returning
     `{"answers", "passes", "session_s", "cpu_s"}`;
   - map `answers[q]["t"]` unchanged and `session_s` = `wall_s`;
   - in `run_config`, run it for Kotlin consumers as well (today they return None);
   - keep JDT LS as the second JVM baseline.
3. `report.baseline_side` already handles the TTR model. Add the measured shared-index
   bytes plus one round trip to `inv["bytes"]`/`inv["rtts"]` for shared-on cold, and
   report shared-on and shared-off as two baseline rows.
4. `check`: have the starter also write its raw results (definition targets, reference
   sites, prefix names), so 15's comparison code re-checks them instead of trusting
   the starter. Add a unit test for `member_of` and the `.iml` writer.
5. Sandbox: run the IDE with `sandbox-exec`, denying the account's
   `~/Library/Preferences/com.apple.java.util.prefs.plist`, `~/Library/Application
   Support/JetBrains` and the macOS keychain, so the account isolation above is enforced,
   not only configured.
6. Repetitions: 2 (median), like the other baselines.

## Files

- `config/baseline-intellij-v1.toml`: pins, sha256s, flags, terms (draft).
- `rote15/intellij/__init__.py`.
- `rote15/intellij/session.py`: install/verify, plugin and prefs builds, project
  generation, task, launch, record.
- `rote15/intellij/summary.py`: the table above, beside JDT LS's recorded run.
- `rote15/intellij/plugin/src/rote15/intellij/Rote15Starter.java` and
  `plugin/resources/META-INF/plugin.xml`: the starter plugin.
- `rote15/intellij/prefs/rote15/prefs/MemoryPreferencesFactory.java`: the in-memory
  preferences.
- Ignored outputs:
  - `build/intellij/{dl,ide,jdk,plugin-build,prefs-build,work}`;
  - `results/intellij/*.json`;
  - `results/intellij/superseded/`: development runs, made before the documentation-hint
    check and the preferences isolation.
