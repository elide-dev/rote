package rote.jvm;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import com.google.gson.JsonParser;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.zip.ZipFile;
import javax.tools.ToolProvider;

public final class RoteTest {
  public static void main(String[] args) throws Exception {
    Path temp = Files.createTempDirectory("rote-test-");
    try {
      Path binary = temp.resolve("lib.jar");
      Path sources = temp.resolve("lib-sources.jar");
      Path index = temp.resolve("lib-rote-index.jar");
      Path consumer = temp.resolve("app.jar");
      Path appSources = temp.resolve("app-sources.jar");
      Path appIndex = temp.resolve("app-rote-index.jar");
      String source = "package fx; /** API comment. */ public class Api { public static int use(){ return 1; } public static int twice(){ return use() + use(); } }";
      fixture(temp, "Api", source, binary, sources, null, "8");
      invoke("produce", binary, sources, index);
      String expectedHash = Archives.digest(index);
      var timezone = java.util.TimeZone.getDefault();
      try {
        java.util.TimeZone.setDefault(java.util.TimeZone.getTimeZone("Pacific/Kiritimati"));
        invoke("produce", binary, sources, index);
      } finally { java.util.TimeZone.setDefault(timezone); }
      check(expectedHash.equals(Archives.digest(index)), "output varied across runs");
      ReleaseIndex reader = ReleaseIndex.open(binary, index, expectedHash);
      var declarations = reader.query(ReleaseIndex.Operation.DECLARATION, "fx.Api");
      declarations.get(0).getAsJsonObject().remove("source");
      check(reader.query(ReleaseIndex.Operation.DECLARATION, "fx.Api").get(0).getAsJsonObject().has("source"),
          "mutating results changed the open index");
      try {
        ReleaseIndex.open(binary, index, "0".repeat(64));
        throw new AssertionError("reader accepted wrong index digest");
      } catch (IOException expected) { check(expected.getMessage().equals("Index SHA-256 mismatch"), "wrong error: " + expected); }
      check(invoke("query", binary, index, "declaration", "fx.Api").contains("API comment."), "missing documentation");
      check(invoke("query", binary, index, "prefix", "Ap").contains("fx.Api|class"), "missing prefix export");
      check(invoke("query", binary, index, "declaration", "unknown").trim().equals("[]"), "unknown declaration");
      String appSource = "package fx; public class App { public int run(){ return Api.use(); } "
          + "public Api make(){ return new Api(); } public String name(){ return \"x\".trim(); } }";
      fixture(temp, "App", appSource,
          consumer, appSources, binary, "17");
      invoke("produce", consumer, appSources, appIndex, binary);
      String refs = invoke("closure-references", "fx.Api#use()", consumer, appIndex, binary, index);
      check(refs.contains(Archives.digest(binary)) && refs.contains("fx/App.java"), "missing bound reference " + refs);
      int call = appSource.indexOf("use()") + 1;
      JsonObject navigation = JsonParser.parseString(invoke("navigate", "fx/App.java", "1", Integer.toString(call + 2),
          consumer, appIndex, binary, index)).getAsJsonObject();
      String owner = Archives.digest(binary);
      check(navigation.get("target").getAsString().equals("fx.Api#use()"), "wrong cursor target");
      check(navigation.get("origin").getAsString().equals(owner), "wrong cursor origin");
      check(navigation.getAsJsonObject("definition").getAsJsonObject("source").getAsJsonObject("span")
          .get("file").getAsString().equals("fx/Api.java"), "missing cross-release definition");
      var uses = navigation.getAsJsonArray("usages");
      check(uses.size() == 3, "missing or duplicate cross-release uses: " + uses);
      check(uses.get(0).getAsJsonObject().get("unit").getAsString().equals(Archives.digest(consumer)), "wrong consumer unit");
      check(uses.get(2).getAsJsonObject().get("unit").getAsString().equals(owner), "wrong producer unit");
      var app = ReleaseIndex.open(consumer, appIndex);
      check(Archives.digest(temp.resolve("App/src/fx/App.java")).equals(app.sourceDigest("fx/App.java")), "source digest mismatch");
      refusedNavigation(List.of(app, reader), call + 3, "No recorded reference");
      checkOverlappingOccurrences(temp, consumer, appIndex, reader, call);
      refusedNavigation(List.of(app, reader), appSource.indexOf("trim()") + 1, "outside supplied releases");
      refusedNavigation(List.of(app), call, "Unbound");
      refusedNavigation(List.of(app, reader, reader), call, "Duplicate");
      check(invoke("own", temp.resolve("App/src"), binary, index).contains("fx.App#run()"), "own-code indexing");
      try {
        invoke("query", binary, appIndex, "prefix", "");
        throw new AssertionError("foreign index accepted");
      } catch (IOException expected) { check(expected.toString().contains("SHA-256"), "wrong error: " + expected); }
      try {
        invoke("closure-references", "fx.Api#use()", consumer, appIndex);
        throw new AssertionError("incomplete classpath accepted");
      } catch (IOException expected) { check(expected.toString().contains("Unbound"), "wrong error: " + expected); }
      Path binaryIndex = temp.resolve("binary-only.jar");
      invoke("produce", binary, "-", binaryIndex);
      ReleaseIndex noSources = ReleaseIndex.open(binary, binaryIndex);
      refusedNavigation(List.of(app, noSources), call, "Missing source span");
      var api = noSources.query(ReleaseIndex.Operation.DECLARATION, "fx.Api").get(0).getAsJsonObject();
      check(api.get("sourceStatus").getAsString().equals("no-sources") && !api.has("source"), "missing-source status");
      check(noSources.query(ReleaseIndex.Operation.PREFIX, "Ap").size() == 1, "binary exports missing");
      check(invoke("own", temp.resolve("App/src"), binary, binaryIndex).contains("fx.App#run()"), "binary ABI missing");
      try {
        noSources.query(ReleaseIndex.Operation.REFERENCES, "fx.Api");
        throw new AssertionError("reference query accepted without sources");
      } catch (IOException expected) { check(expected.getMessage().contains("no-sources"), "wrong error: " + expected); }
      // Same public surface, different bytecode. Source-derived facts must be withheld.
      Path wrong = temp.resolve("wrong-sources.jar");
      Archives.write(wrong, Map.of("fx/Api.java", Archives.utf8(source.replace("return 1", "return 2"))));
      Path partialIndex = temp.resolve("partial.jar");
      invoke("produce", binary, wrong, partialIndex);
      check(invoke("query", binary, partialIndex, "declaration", "fx.Api").contains("bytecode-mismatch"), "stale source accepted");
      try {
        invoke("query", binary, partialIndex, "references", "fx.Api");
        throw new AssertionError("mismatched source reported complete references");
      } catch (IOException expected) { check(expected.toString().contains("not produced"), "wrong error: " + expected); }
      // Published source archive omits an entire top-level class.
      Path incomplete = temp.resolve("two-classes.jar");
      Archives.write(incomplete, Map.of("fx/Api.class", Files.readAllBytes(temp.resolve("Api/classes/fx/Api.class")),
          "fx/App.class", Files.readAllBytes(temp.resolve("App/classes/fx/App.class"))));
      invoke("produce", incomplete, sources, partialIndex);
      check(invoke("query", incomplete, partialIndex, "declaration", "fx.Api").contains("bytecode-mismatch"), "partial source accepted");
      // A Java 21 consumer selects the 11 overlay. Its different method body
      // must invalidate source facts even though the base matches the sources.
      Path variant = Files.createDirectory(temp.resolve("variant"));
      fixture(variant, "Api", source.replace("return 1", "return 3"), variant.resolve("api.jar"),
          variant.resolve("src.jar"), null, "11");
      Archives.write(incomplete, Map.of(
          "META-INF/MANIFEST.MF", Archives.utf8("Manifest-Version: 1.0\r\nMulti-Release: true\r\n\r\n"),
          "fx/Api.class", Files.readAllBytes(temp.resolve("Api/classes/fx/Api.class")),
          "META-INF/versions/11/fx/Api.class", Files.readAllBytes(variant.resolve("Api/classes/fx/Api.class"))));
      invoke("produce", incomplete, sources, partialIndex);
      check(invoke("query", incomplete, partialIndex, "declaration", "fx.Api").contains("bytecode-mismatch"),
          "source of unselected multi-release base was accepted");
      String beforeFailure = Archives.digest(index);
      Archives.write(sources, Map.of("../escape.java", Archives.utf8("class Escape {}")));
      try {
        invoke("produce", binary, sources, index);
        throw new AssertionError("traversal entry accepted");
      } catch (IOException expected) { check(expected.toString().contains("Invalid path"), "wrong error: " + expected); }
      check(beforeFailure.equals(Archives.digest(index)), "failed production replaced last valid bundle");
    } finally { Archives.clean(temp); }
  }

  private static void checkOverlappingOccurrences(Path temp, Path binary, Path index, ReleaseIndex dependency,
      int column) throws IOException {
    try (var zip = new ZipFile(index.toFile())) {
      var facts = JsonParser.parseString(Archives.decode(Archives.bytes(zip, zip.getEntry(ReleaseIndex.FACTS)))).getAsJsonObject();
      // Exercise the legacy unordered layout when appending duplicate target rows.
      facts.remove("referenceOrder");
      facts.remove("sourceDigests");
      JsonArray references = facts.getAsJsonArray("references");
      JsonArray call = references.asList().stream().map(e -> e.getAsJsonArray())
          .filter(row -> row.get(4).getAsString().equals("fx.Api#use()")).findFirst().orElseThrow();
      references.add(call.deepCopy());
      JsonArray otherOrigin = call.deepCopy();
      otherOrigin.set(0, new JsonPrimitive("fx/Other.java"));
      otherOrigin.set(6, new JsonPrimitive(Archives.digest(binary)));
      references.add(otherOrigin);
      JsonArray otherKind = call.deepCopy();
      otherKind.set(0, new JsonPrimitive("fx/Other.java"));
      otherKind.set(5, new JsonPrimitive("field"));
      references.add(otherKind);
      Path copy = temp.resolve("overlap-index.jar");
      Map<String, byte[]> members = new java.util.HashMap<>();
      members.put(ReleaseIndex.ARTIFACT, Archives.bytes(zip, zip.getEntry(ReleaseIndex.ARTIFACT)));
      members.put(ReleaseIndex.STUB, Archives.bytes(zip, zip.getEntry(ReleaseIndex.STUB)));
      members.put(ReleaseIndex.FACTS, Archives.utf8(facts.toString()));
      Archives.write(copy, members);
      var closure = List.of(ReleaseIndex.open(binary, copy), dependency);
      check(ReleaseIndex.navigate(closure, "fx/App.java", 1, column).getAsJsonArray("usages").size() == 3,
          "duplicate or differently bound usages included");
      // Moving a different target identity over the selected token makes the cursor ambiguous.
      otherOrigin.set(0, call.get(0));
      members.put(ReleaseIndex.FACTS, Archives.utf8(facts.toString()));
      Archives.write(copy, members);
      refusedNavigation(List.of(ReleaseIndex.open(binary, copy), dependency), column, "Ambiguous cursor");
    }
  }

  private static void refusedNavigation(List<ReleaseIndex> releases, int column, String reason) throws IOException {
    try {
      ReleaseIndex.navigate(releases, "fx/App.java", 1, column);
      throw new AssertionError("navigation should have failed: " + reason);
    } catch (IOException expected) {
      check(expected.getMessage().contains(reason), "wrong navigation failure: " + expected);
    }
  }

  private static void fixture(Path root, String name, String source, Path binary, Path sources, Path dep, String release) throws IOException {
    Path dir = Files.createDirectories(root.resolve(name + "/src/fx"));
    Path file = Files.writeString(dir.resolve(name + ".java"), source);
    Path classes = Files.createDirectory(root.resolve(name + "/classes"));
    String classpath = dep == null ? classes.toString() : dep.toString();
    int status = ToolProvider.getSystemJavaCompiler().run(null, null, null, "-proc:none", "--release", release,
        "-classpath", classpath, "-d", classes.toString(), file.toString());
    check(status == 0, "could not compile fixture");
    Archives.write(binary, Map.of("fx/" + name + ".class", Files.readAllBytes(classes.resolve("fx/" + name + ".class"))));
    Archives.write(sources, Map.of("fx/" + name + ".java", Archives.utf8(source)));
  }

  private static String invoke(Object... args) throws Exception {
    var bytes = new ByteArrayOutputStream();
    try (var output = new PrintStream(bytes, true, StandardCharsets.UTF_8)) {
      Rote.run(java.util.Arrays.stream(args).map(Object::toString).toArray(String[]::new), output);
    }
    return bytes.toString(StandardCharsets.UTF_8);
  }

  private static void check(boolean value, String message) { if (!value) throw new AssertionError(message); }
}
