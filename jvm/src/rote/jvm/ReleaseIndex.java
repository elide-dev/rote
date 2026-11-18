package rote.jvm;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.google.gson.Strictness;
import com.google.gson.stream.JsonReader;
import com.google.gson.stream.JsonToken;
import java.io.IOException;
import java.io.StringReader;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Objects;
import java.util.zip.ZipFile;

/**
 * An immutable snapshot of one installed JVM release's Rote facts. Opening the
 * index reads the binary for its digest. Subsequent queries use only memory.
 */
public final class ReleaseIndex {
  /** The whole-release operations available to an IDE. */
  public enum Operation {
    /** Binary symbol or exact symbol|kind with source status, docs and span where produced. */
    DECLARATION,
    /** Simple exported name prefix or fully qualified export path prefix. */
    PREFIX,
    /** Exact target symbol in this release's producer context, with source positions and origin. */
    REFERENCES
  }

  static final String RELEASE = "21";
  static final String FORMAT = "rote-jvm-whole-v1";
  static final String ARTIFACT = "META-INF/rote/artifact.sha256";
  static final String FACTS = "META-INF/rote/facts.json";
  static final String STUB = "META-INF/rote/abi.jar";

  private final String artifact;
  private final JsonObject facts;
  private final List<String> classpath;
  private final byte[] stub;

  private ReleaseIndex(String artifact, JsonObject facts, byte[] stub) {
    this.artifact = artifact;
    this.facts = facts;
    this.classpath = facts.getAsJsonArray("classpath").asList().stream()
        .map(JsonElement::getAsString).toList();
    this.stub = stub;
  }

  /**
   * Open a local attachment supplied by a trusted repository. Verifies that its
   * metadata names the supplied binary. Use the digest overload when the client
   * has an independently accepted index digest.
   *
   * @throws IOException if reading, validation, or binary identity matching fails
   */
  public static ReleaseIndex open(Path binary, Path index) throws IOException {
    return load(binary, index, false);
  }

  /**
   * Additionally require the SHA-256 of the complete index JAR (lowercase hex).
   * Decode a private snapshot of the authenticated bytes so replacement of an
   * installed JAR during this call cannot swap the data being queried.
   *
   * @throws IOException if reading, validation, or either digest check fails
   */
  public static ReleaseIndex open(Path binary, Path index, String expectedIndexSha256) throws IOException {
    Objects.requireNonNull(expectedIndexSha256, "expectedIndexSha256");
    if (!expectedIndexSha256.matches("[0-9a-f]{64}")) throw new IOException("Invalid expected index SHA-256");
    Path snapshot = Files.createTempFile("rote-index-", ".jar");
    try {
      try (var out = Files.newOutputStream(snapshot)) {
        if (!expectedIndexSha256.equals(Archives.copyBounded(index, out))) {
          throw new IOException("Index SHA-256 mismatch");
        }
      }
      return load(binary, snapshot, false);
    } finally {
      Files.deleteIfExists(snapshot);
    }
  }

  /** Lowercase SHA-256 of the binary to which these facts belong. */
  public String artifactSha256() { return artifact; }

  /** The producer's ordered dependency JAR digests, excluding its own binary. */
  public List<String> producerClasspath() { return classpath; }

  /**
   * Query this snapshot. The caller owns the returned JSON rows and may modify
   * them. A supported query with no matches returns an empty array.
   *
   * @throws IOException for malformed facts or a reference query without complete source facts
   */
  public JsonArray query(Operation operation, String term) throws IOException {
    Objects.requireNonNull(operation, "operation");
    Objects.requireNonNull(term, "term");
    try {
      return lookup(operation, term);
    } catch (RuntimeException e) {
      throw new IOException("Invalid index facts", e);
    }
  }

  /**
   * Resolve a cursor on a recorded reference in the first release, then find its definition and
   * all recorded uses in this exact producer classpath chain. The file is relative to the source
   * archive. Lines and columns are 1-based javac LineMap coordinates, with an exclusive token end.
   * Returned JSON belongs to the caller.
   *
   * @throws IOException for incomplete or ambiguous binding, cursor, reference, or source data
   */
  public static JsonObject navigate(List<ReleaseIndex> closure, String file, int line, int column) throws IOException {
    if (closure.isEmpty()) throw new IOException("Missing source release");
    if (file.isEmpty() || line < 1 || column < 1) throw new IOException("Expected a source file and positive line and column");
    var releases = List.copyOf(closure);
    var ids = releases.stream().map(ReleaseIndex::artifactSha256).toList();
    checkDistinct(ids);
    for (int i = 0; i < releases.size(); i++) releases.get(i).checkBinding(ids, i);
    try {
      Target target = releases.get(0).targetAt(file, line, column);
      int owner = ids.indexOf(target.origin);
      if (owner < 0) throw new IOException("Target origin outside supplied releases: " + target.origin);
      JsonObject definition = releases.get(owner).definition(target);
      var sites = new LinkedHashSet<JsonObject>();
      for (var release : releases) {
        for (var hit : release.query(Operation.REFERENCES, target.symbol)) {
          JsonObject row = hit.getAsJsonObject();
          if (row.get("origin").getAsString().equals(target.origin) && row.get("kind").getAsString().equals(target.kind)) {
            sites.add(row);
          }
        }
      }
      var usages = new JsonArray(sites.size());
      sites.forEach(usages::add);
      var result = new JsonObject();
      result.addProperty("target", target.symbol);
      result.addProperty("origin", target.origin);
      result.add("definition", definition);
      result.add("usages", usages);
      return result;
    } catch (RuntimeException e) {
      throw new IOException("Invalid index facts", e);
    }
  }

  static void checkDistinct(List<String> ids) throws IOException {
    if (ids.stream().distinct().count() != ids.size()) throw new IOException("Duplicate closure artifact");
  }

  void checkBinding(List<String> ids, int index) throws IOException {
    if (!artifact.equals(ids.get(index)) || !classpath.equals(ids.subList(index + 1, ids.size()))) {
      throw new IOException("Unbound producer classpath for " + artifact);
    }
  }

  private record Target(String symbol, String kind, String origin) {}

  private Target targetAt(String file, int line, int column) throws IOException {
    Target match = null;
    for (var item : references()) {
      JsonArray row = item.getAsJsonArray();
      if (!file.equals(row.get(0).getAsString()) || line != row.get(1).getAsInt()) continue;
      int start = row.get(2).getAsInt();
      long end = (long) start + row.get(3).getAsInt();
      if (column < start || column >= end) continue;
      var target = new Target(row.get(4).getAsString(), row.get(5).getAsString(), row.get(6).getAsString());
      if (match != null && !match.equals(target)) throw new IOException("Ambiguous cursor at " + file + ":" + line + ":" + column);
      match = target;
    }
    if (match == null) throw new IOException("No recorded reference at " + file + ":" + line + ":" + column);
    return match;
  }

  private JsonObject definition(Target target) throws IOException {
    JsonObject match = null;
    for (var item : query(Operation.DECLARATION, target.symbol)) {
      JsonObject declaration = item.getAsJsonObject();
      if (!declaration.get("kind").getAsString().equals(target.kind)) continue;
      if (match != null) throw new IOException("Ambiguous declaration for " + target.symbol);
      match = declaration;
    }
    if (match == null) throw new IOException("Missing declaration for " + target.symbol);
    JsonObject source = match.getAsJsonObject("source");
    JsonObject span = source != null && source.has("span") && source.get("span").isJsonObject()
        ? source.getAsJsonObject("span") : null;
    if (span == null || !span.has("file") || span.get("file").getAsString().isEmpty()
        || !span.has("begin") || !span.get("begin").isJsonArray()) {
      throw new IOException("Missing source span for " + target.symbol);
    }
    JsonArray start = span.getAsJsonArray("begin");
    if (start.size() != 2 || start.get(0).getAsInt() < 1 || start.get(1).getAsInt() < 1) {
      throw new IOException("Invalid source span for " + target.symbol);
    }
    return match;
  }

  /** Source identity for validating checkout positions. Older attachments may omit it. */
  public String sourceDigest(String path) {
    JsonObject digests = facts.getAsJsonObject("sourceDigests");
    return digests != null && digests.has(path) ? digests.get(path).getAsString() : null;
  }

  private JsonArray references() throws IOException {
    if (!facts.get("javaReferences").getAsBoolean()) throw new IOException(
        "Java references not produced: " + facts.get("sourceStatus").getAsString());
    if (facts.get("unresolvedJavaReferences").getAsBoolean()) throw new IOException(
        "Incomplete Java references: unresolved compiler targets");
    return facts.getAsJsonArray("references");
  }

  static byte[] readStub(Path artifact, Path index) throws IOException {
    return load(artifact, index, true).stub;
  }

  private static ReleaseIndex load(Path artifact, Path index, boolean readStub) throws IOException {
    String sha = Archives.digest(artifact);
    if (Files.size(index) > Archives.ARCHIVE_BYTES) throw new IOException("Index exceeds size limit");
    try (var zip = new ZipFile(index.toFile())) {
      Archives.validate(zip);
      if (zip.size() != 3 || zip.getEntry(ARTIFACT) == null || zip.getEntry(FACTS) == null
          || zip.getEntry(STUB) == null) throw new IOException("Unknown index bundle format");
      String id = Archives.decode(Archives.bytes(zip, zip.getEntry(ARTIFACT)));
      if (!id.equals(sha + "\n")) throw new IOException("Index does not match artifact SHA-256");
      byte[] bytes = Archives.bytes(zip, zip.getEntry(FACTS));
      JsonObject facts;
      try (var reader = new JsonReader(new StringReader(Archives.decode(bytes)))) {
        reader.setStrictness(Strictness.STRICT);
        facts = JsonParser.parseReader(reader).getAsJsonObject();
        if (reader.peek() != JsonToken.END_DOCUMENT) throw new IOException("Trailing index data");
      }
      if (!FORMAT.equals(facts.get("format").getAsString())
          || !RELEASE.equals(facts.get("release").getAsString())
          || !sha.equals(facts.get("artifact").getAsString())) throw new IOException("Unsupported or mismatched index metadata");
      return new ReleaseIndex(sha, facts, readStub ? Archives.bytes(zip, zip.getEntry(STUB)) : null);
    } catch (RuntimeException e) {
      throw new IOException("Invalid index metadata", e);
    }
  }

  private JsonArray lookup(Operation operation, String term) throws IOException {
    var result = new JsonArray();
    switch (operation) {
      case DECLARATION -> {
        for (var entry : facts.getAsJsonObject("declarations").entrySet()) {
          var declaration = entry.getValue().getAsJsonObject();
          if (entry.getKey().equals(term) || declaration.get("path").getAsString().equals(term)) {
            JsonObject copy = declaration.deepCopy();
            copy.add("sourceStatus", facts.get("sourceStatus").deepCopy());
            result.add(copy);
          }
        }
      }
      case PREFIX -> {
        for (var entry : facts.getAsJsonObject("exports").entrySet()) {
          var export = entry.getValue().getAsJsonObject();
          String path = export.get("path").getAsString();
          int pos = path.lastIndexOf("::");
          String name = pos < 0 ? path : path.substring(pos + 2);
          if (name.startsWith(term) || path.startsWith(term)) result.add(export.deepCopy());
        }
      }
      case REFERENCES -> {
        JsonArray rows = references();
        boolean sorted = facts.has("referenceOrder") && "target".equals(facts.get("referenceOrder").getAsString());
        int start = 0;
        if (sorted) {
          int end = rows.size();
          while (start < end) {
            int mid = (start + end) >>> 1;
            if (rows.get(mid).getAsJsonArray().get(4).getAsString().compareTo(term) < 0) start = mid + 1;
            else end = mid;
          }
        }
        for (int irow = start; irow < rows.size(); irow++) {
          JsonArray row = rows.get(irow).getAsJsonArray();
          if (!row.get(4).getAsString().equals(term)) {
            if (sorted) break;
            continue;
          }
          var ref = new JsonObject();
          ref.addProperty("unit", artifact);
          String[] columns = {"file", "line", "column", "length", "target", "kind", "origin"};
          for (int i = 0; i < columns.length; i++) ref.add(columns[i], row.get(i).deepCopy());
          result.add(ref);
        }
      }
    }
    return result;
  }
}
