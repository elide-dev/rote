# Apache NetBeans's Java LSP server as a second JVM baseline (draft, UNSCORED, 2026-12-03)

Added at the owner's request (2026-12-03). The baseline is the IDE's own Java language
server (`java.lsp.server`, the module the "Apache NetBeans Language Server" VS Code
extension drives), run inside a stock NetBeans 32 distribution with no window system,
over the same query set and the same lenient checks as JDT LS. Code in
[`rote15/netbeans.py`](../rote15/netbeans.py); pins in
[`config/evaluation-v1.toml`](../config/evaluation-v1.toml) `[tools]`; wired into
`baselines.run_extras`, `run.py` and the report as a **further baseline** beside JDT LS
(the gates still use JDT LS).

**Not yet run on the corpus.** The machine this was built on holds no 00/12/13/14 build
trees, so no configuration of `[corpus] jvm` could be measured. What is verified
(below) is the session end to end on a synthetic one-dependency inventory
(`org.graalvm.polyglot:polyglot:25.4.4.1.1` with its sources jar, from a local Maven
repository). Every number here is from single runs on a shared laptop and is UNSCORED.

## Tool (pinned)

| Item | Value |
| --- | --- |
| Distribution | Apache NetBeans 32 (released 2026-11-16), local install `/Applications/Apache NetBeans.app/Contents/Resources/netbeans` (`[tools] netbeans_home`, override `ROTE15_NETBEANS_HOME`) |
| Build id | `32-fc5046fd498585541bc4319289bacced991054ec` (`OpenIDE-Module-Build-Version` of `java/modules/org-netbeans-modules-java-lsp-server.jar`; `make check` verifies it) |
| Download fallback | `https://downloads.apache.org/netbeans/netbeans/32/netbeans-32-bin.zip`, sha512 `f4a7e658…3f0c24` (the published `.sha512`), extracted by `make build` into `build/tools/netbeans/32/` when no local install is found. Not exercised here (a local install was present). |
| JDK | the session's `java` (mise's Corretto 25 in the experiment), resolved to its `java.home` through launcher shims and passed as `--jdkhome` |
| Protocol | lsp4j 0.24.0 inside NetBeans; the experiment's stdlib client ([`lsp.py`](../rote15/lsp.py)), now with a loopback-socket transport |

## How the server is started

```
platform/lib/nbexec --jdkhome <jdk> --branding nb --clusters <nb:ide:extide:java:…>   # every cluster but ergonomics
    <netbeans_default_options from etc/netbeans.conf>
    --userdir <work>/userdir --cachedir <work>/cachedir --nogui --nosplash
    -J-Djava.awt.headless=true -J-Duser.home=<work>/home
    --start-java-language-server=listen:0
```

Findings that shaped this (all from NetBeans 32's binaries and sources):

1. **Features on demand must be off.** The IDE's `ergonomics` cluster keeps every Java
   module disabled until a Java project is opened through the IDE. With it,
   `--start-java-language-server` is listed by `--help` but reported as
   `Unrecognized option` and the IDE exits (status 50346). Passing `--clusters` without
   that cluster (which is how `nbexec` sets `-Dnetbeans.dirs`) enables the Java cluster
   at startup; the owner confirmed this is the intended knob.
2. **Connection.** The option takes `stdio`, `listen:<port>` or `connect:<port>`
   (`ConnectionSpec`). `listen:0` binds a loopback port and prints
   `Java Language Server listening at port N` on stdout; the client connects there.
   stdio would share the launcher's stdout with the IDE's startup output.
3. **`nbcodeCapabilities` are required.** NetBeans 32 answers `initialize` with
   `Internal error` (a NullPointerException in `NbCodeClientCapabilities.get`) when the
   initialization options carry no `nbcodeCapabilities` element. The session sends the
   VS Code extension's set (`wantsJavaSupport: true`, `wantsGroovySupport: false`,
   command prefix `nbls`, configuration prefixes `netbeans.`/`java+.`). A patch making
   them optional (defaults when absent) was made in the owner's NetBeans checkout
   (`java/java.lsp.server/src/org/netbeans/modules/java/lsp/server/protocol/NbCodeClientCapabilities.java`,
   uncommitted); the session keeps sending them so it also works on the released build.
4. **`exit` does not always end the process.** `LanguageServerImpl.exit` calls
   `LifecycleManager.exit`. With a task still pending at that moment (in the smoke:
   the "Background scanning of projects" progress of the Maven project), the
   core.execution on-stop hook tries to show the "pending tasks" dialog; without a GUI
   that throws (headless: `Fontconfig head is null` here) or would block, and the
   exception counts as a refusal to close, so the IDE stays up with the client gone.
   With nothing pending, `exit` ends the JVM within about a second. Fixed in the owner's
   NetBeans checkout: without a GUI the hook waits until the pending tasks have finished
   (keeping the event queue running) instead of asking, a throwing on-stop hook is no
   longer a veto, and `--nogui` skips the exit dialog like headless does. Verified
   against a patched copy of NetBeans 32: the scan is waited for, then the JVM exits
   (3 s after `exit` in the smoke). The session gives the server 20 s to exit by itself
   after reading the launcher's descendants' CPU time from `ps`; the released build does
   not, and is then killed (`lsp.kill_tree`).
5. **No `$/progress`.** Scanning reports no work-done progress to this client; the
   server sends `window/showMessage` `Indexing completed.` (type Info) when the scan is
   done. The session treats that message as "started" for the quiet rule, like JDT LS's
   `ServiceReady`. Headless start-up logs a `java.awt.HeadlessException` from the Apple
   menu module and a `Fontconfig head is null` error from the progress status line;
   both are harmless here.

## Project model: Maven

By the owner's choice (NetBeans's Java support works best with Maven projects):

- `pom.xml` lists **every component of 00's resolved closure as a direct dependency at
  its exact version** (classifier kept), compiler release = the configuration's JVM. This
  is the Maven form of JDT LS's flat `.classpath`: the closure NetBeans sees is 00's, not
  a re-resolution of the root's POM. Transitive information is not needed, so a missing
  or unreadable POM in the local repository costs a warning, not a dependency.
- The consumer's own sources are copied to `src/main/java` (own-code truth paths are
  mapped under it).
- `<work>/home/.m2/settings.xml` sets `<offline>true</offline>` and `localRepository`
  to the Maven-layout repository that holds the closure's jars (00's Elide repository
  for the `elide-jvm21` configurations, derived from the artifact paths); components
  outside that root are counted and reported (`components_outside_repository`).
- NetBeans resolves the project with its embedded Maven **in-session**, so resolution
  is measured, not charged from 00's record (`charges_resolution = False`;
  `report.baseline_side` skips 00's resolution wall/CPU for this baseline, unlike JDT
  LS). The cold download model (bytes, round trips) applies as for JDT LS.
- Sources jars present in the local repository are attached by NetBeans itself:
  definitions resolve to `jar:file:<x>-sources.jar!/<path>` URIs.

An earlier smoke used an Ant-based J2SE project (`nbproject/project.xml`,
`file.reference`/`source.reference` properties): it worked the same way, but the IDE
writes `build.xml`, `build-impl.xml` and `private/` into the project; Maven is cleaner.

## Query mapping (same checks as JDT LS)

| Kind | Request | Note |
| --- | --- | --- |
| declaration | `textDocument/documentSymbol` on the declaring sources-jar entry, the member at the truth line ±1, then `textDocument/hover` at it | The server answers hover, document symbols and definition on a `jar:` URI only after `textDocument/didOpen` with the entry's text, which the session reads from the sources jar. Hover carries the Javadoc. Units without a sources jar are unanswered (JDT LS reads class files instead) |
| prefix | `workspace/symbol` with the prefix, every truth leaf among the names | Types only, like JDT LS on binaries: `newBuilder` or `asInt` return no methods; `Polyglot` returns the three polyglot types (and JDK types from `nbjrt:` roots) |
| references | definition at the first truth site (anchor in the sources jar), then `textDocument/references` at it; every truth `(jar, file, line)` must be in the result | Results inside dependencies come back as positions in the **sources jar** (mapped to the binary jar's name for the site key); own code as `file:` URIs. Find usages of `polyglot.Context` returned 31 sites: the consumer's 5 and 26 inside `Engine.java` of the sources jar, i.e. closure-wide usages are found |
| own | the same, anchored at the consumer's own use | |

## Smoke results (synthetic inventory, 1 dependency, 2026-12-03, single runs)

| Step | Time |
| --- | --- |
| port announced (IDE start-up without GUI) | 2.7–2.9 s |
| `initialize` answered | +0.2 s |
| `Indexing completed.` (JDK + 1 jar + 1 file) | 6–7 s after start |
| session (9 queries, 6 passes, quiet rule) | 15.4 s; 46 CPU-s |

Answers: 2/2 declarations with hover (plus a negative control refused), 1/2 prefix
(`Polyglot` answered; the member-name prefix is not, as for JDT LS), 1/1 references
(3 of 3 sites, plus a negative control refused), 1/1 own (3 of 3 sites, plus a negative
control refused). No process left after the session.

## What a corpus run needs

1. 00's JVM build (corpus v3), 12, 13, 14 and 15's `make build` (kits, inventories,
   query sets), as for JDT LS. `make check` then verifies the NetBeans build id.
2. `make run ONLY=jvm`: JDT LS and NetBeans run for every Java configuration (cold and
   warm, 2 repetitions each; `--skip extras` leaves NetBeans out). Kotlin consumers are
   unmeasured for both (no Kotlin front end).
3. The report shows NetBeans in the time-to-ready and ratio tables as a second row per
   ecosystem and in "Further baselines, per configuration"; `summary.json` carries it
   under `baselines.netbeans` per configuration and per ecosystem.

Open points for the owner:
- Whether to also measure a **kept cache** variant (NetBeans's `cachedir` persists its
  index between sessions; the session now starts from an empty one every time, like JDT
  LS's fresh workspace), which would be NetBeans's real warm start.
- Whether declarations in units without a sources jar should be attempted on the
  server's `jar:…!/?CLASS#fqn` class URIs instead of being reported unanswered.
