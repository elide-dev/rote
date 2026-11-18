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
        if (!facts.get("javaReferences").getAsBoolean()) throw new IOException(
            "Java references not produced: " + facts.get("sourceStatus").getAsString());
        if (facts.get("unresolvedJavaReferences").getAsBoolean()) throw new IOException(
            "Incomplete Java references: unresolved compiler targets");
        for (JsonElement occurrence : facts.getAsJsonArray("references")) {
          JsonArray row = occurrence.getAsJsonArray();
          if (!row.get(4).getAsString().equals(term)) continue;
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
