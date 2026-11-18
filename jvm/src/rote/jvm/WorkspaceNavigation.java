package rote.jvm;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import java.io.IOException;
import java.net.URI;
import java.net.URLConnection;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.concurrent.atomic.AtomicLong;

/** Reads immutable workspace query pages from a trusted repository or a verified local cache. */
public final class WorkspaceNavigation {
  private final JsonObject manifest;
  private final URI repository;
  private final Path cache;
  private final Path checkout;
  private final AtomicLong transferred = new AtomicLong();
  private final AtomicLong decoded = new AtomicLong();
  private final AtomicLong fetched = new AtomicLong();
  private final java.util.LinkedHashMap<String, JsonObject> pages = new java.util.LinkedHashMap<>(32, 0.75f, true);
  private final Path attachedSources;

  public WorkspaceNavigation(Path checkout, URI repository, String manifestDigest, Path cache) throws IOException {
    this.checkout = checkout.toRealPath();
    this.repository = repository.toString().endsWith("/") ? repository : URI.create(repository + "/");
    this.cache = Files.createDirectories(cache);
    manifest = page(manifestDigest);
    attachedSources = this.cache.toRealPath().resolve("sources").resolve(manifestDigest);
    if (!"rote-workspace-navigation-v2".equals(manifest.get("format").getAsString()))
      throw new IOException("Unknown workspace format");
  }

  public static String sha(byte[] bytes) {
    try {
      return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
    } catch (NoSuchAlgorithmException impossible) { throw new AssertionError(impossible); }
  }

  private byte[] object(String digest) throws IOException {
    if (!digest.matches("[0-9a-f]{64}")) throw new IOException("Invalid object digest");
    Path local = cache.resolve(digest);
    if (Files.exists(local)) {
      byte[] bytes = Files.readAllBytes(local);
      if (!sha(bytes).equals(digest)) throw new IOException("Corrupt cached object " + digest);
      return bytes;
    }
    URLConnection request = repository.resolve("objects/" + digest).toURL().openConnection();
    request.setConnectTimeout(5000);
    request.setReadTimeout(15000);
    byte[] bytes;
    try (var stream = request.getInputStream()) { bytes = stream.readNBytes(32 * 1024 * 1024 + 1); }
    fetched.incrementAndGet();
    transferred.addAndGet(bytes.length);
    if (bytes.length > 32 * 1024 * 1024 || !sha(bytes).equals(digest)) throw new IOException("Invalid object " + digest);
    Path temp = Files.createTempFile(cache, "fetch-", ".tmp");
    try {
      Files.write(temp, bytes);
      Files.move(temp, local, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
    } finally { Files.deleteIfExists(temp); }
    return bytes;
  }

  private synchronized JsonObject page(String digest) throws IOException {
    JsonObject cached = pages.get(digest);
    if (cached != null) return cached;
    try {
      byte[] data = object(digest);
      decoded.addAndGet(data.length);
      JsonObject result = JsonParser.parseString(new String(data, StandardCharsets.UTF_8)).getAsJsonObject();
      if (pages.size() >= 32) pages.remove(pages.keySet().iterator().next());
      pages.put(digest, result);
      return result;
    } catch (RuntimeException invalid) {
      throw new IOException("Malformed workspace page " + digest, invalid);
    }
  }

  private JsonObject entry(String directory, String key) throws IOException {
    var buckets = manifest.getAsJsonObject(directory);
    String prefix = sha(key.getBytes(StandardCharsets.UTF_8)).substring(0, 2);
    if (!buckets.has(prefix)) return null;
    return page(buckets.get(prefix).getAsString()).getAsJsonObject(key);
  }

  private JsonObject source(String path) throws IOException {
    var entry = entry("files", path);
    if (entry == null) throw new IOException("No published compilation for " + path);
    return entry;
  }

  public JsonObject metrics() {
    JsonObject result = new JsonObject();
    result.addProperty("objectRequests", fetched.get());
    result.addProperty("objectPayloadBytes", transferred.get());
    result.addProperty("jsonBytesDecoded", decoded.get());
    return result;
  }

  public String relative(Path path) throws IOException {
    Path actual = path.toRealPath();
    Path root = actual.startsWith(attachedSources) ? attachedSources : checkout;
    if (!actual.startsWith(root)) throw new IOException("Outside the published sources");
    return root.relativize(actual).toString().replace(java.io.File.separatorChar, '/');
  }

  public Path verifySource(String name) throws IOException {
    Path local = checkout.resolve(name).normalize();
    if (local.startsWith(checkout) && Files.isRegularFile(local)) {
      String expected = source(name).get("digest").getAsString();
      if (!relative(local).equals(name) || !sha(Files.readAllBytes(local)).equals(expected))
        throw new IOException("Stale source: " + name);
      return local;
    }
    var attachment = entry("attachments", name);
    if (attachment != null) {
      String digest = attachment.get("source").getAsString();
      byte[] bytes = object(digest);
      Path path = attachedSources.resolve(name).normalize();
      if (!path.startsWith(attachedSources)) throw new IOException("Invalid attachment path");
      Files.createDirectories(path.getParent());
      if (!Files.exists(path)) {
        Path temp = Files.createTempFile(path.getParent(), "source-", ".tmp");
        try {
          Files.write(temp, bytes);
          Files.move(temp, path, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        } finally { Files.deleteIfExists(temp); }
      }
      if (!sha(Files.readAllBytes(path)).equals(digest)) throw new IOException("Modified attachment " + name);
      return path;
    }
    throw new IOException("Source attachment unavailable: " + name);
  }

  private JsonElement targetPage(String directory, String owner, String symbol) throws IOException {
    var owners = manifest.getAsJsonObject(directory);
    if (!owners.has(owner)) return null;
    var shards = page(owners.get(owner).getAsString());
    String bucket = sha(symbol.getBytes(StandardCharsets.UTF_8)).substring(0, 2);
    if (!shards.has(bucket)) return null;
    return page(shards.get(bucket).getAsString()).get(symbol);
  }

  private void requireCleanRevision(boolean usages) throws IOException {
    var command = new ProcessBuilder("git", "-C", checkout.toString(), "diff", "--quiet",
        manifest.get("revision").getAsString(), "--");
    try {
      var revision = new ProcessBuilder("git", "-C", checkout.toString(), "rev-parse", "--verify", "HEAD").start();
      String head;
      try (var stream = revision.getInputStream()) {
        head = new String(stream.readAllBytes(), StandardCharsets.US_ASCII).strip();
      }
      if (revision.waitFor() != 0 || !head.equals(manifest.get("revision").getAsString()))
        throw new IOException("Checkout revision does not match the published manifest");
      if (command.start().waitFor() != 0) throw new IOException("Checkout differs from published revision");
      if (usages) {
        var scan = new ProcessBuilder("git", "-C", checkout.toString(), "ls-files", "-z", "--others",
            "--exclude-standard", "--", "*.java").start();
        byte[] changes;
        try (var stream = scan.getInputStream()) { changes = stream.readAllBytes(); }
        if (scan.waitFor() != 0) throw new IOException("Could not check untracked Java sources");
        for (String file : new String(changes, StandardCharsets.UTF_8).split("\u0000")) {
          if (!file.isEmpty()) verifySource(file);
        }
      }
    } catch (InterruptedException interrupted) {
      Thread.currentThread().interrupt();
      throw new IOException("Interrupted checking checkout", interrupted);
    }
  }

  public String documentation(String source, String symbol) throws IOException {
    var attachment = entry("attachments", source);
    if (attachment == null || !attachment.has("docs") || !attachment.getAsJsonObject("docs").has(symbol))
      throw new IOException("No published documentation for " + symbol);
    return new String(object(attachment.getAsJsonObject("docs").get(symbol).getAsString()), StandardCharsets.UTF_8);
  }

  public JsonObject lookup(String path, int line, int column, boolean includeUsages) throws IOException {
    requireCleanRevision(includeUsages);
    verifySource(path);
    var lines = page(source(path).get("sites").getAsString());
    var sites = lines.getAsJsonArray(Integer.toString(line));
    if (sites == null) throw new IOException("No recorded reference at cursor");
    String symbol = null, owner = null;
    for (var item : sites) {
      JsonArray row = item.getAsJsonArray();
      int start = row.get(0).getAsInt();
      if (column < start || column >= (long) start + row.get(1).getAsInt()) continue;
      if (row.get(3).isJsonNull()) throw new IOException("Unpublished target origin");
      String next = row.get(2).getAsString(), origin = row.get(3).getAsString();
      if (symbol != null && !(symbol.equals(next) && owner.equals(origin))) throw new IOException("Ambiguous cursor");
      symbol = next;
      owner = origin;
    }
    if (symbol == null) throw new IOException("No recorded reference at cursor");
    var destination = targetPage("definitions", owner, symbol);
    if (destination == null) throw new IOException("Missing declaration for " + symbol);
    var pos = destination.getAsJsonArray();
    var def = new JsonObject();
    def.addProperty("origin", owner);
    if (!pos.isEmpty()) {
      var span = new JsonObject();
      span.addProperty("file", pos.get(0).getAsString());
      var begin = new JsonArray();
      begin.add(pos.get(1));
      begin.add(pos.get(2));
      span.add("begin", begin);
      var src = new JsonObject();
      src.add("span", span);
      def.add("source", src);
    }
    var result = new JsonObject();
    result.add("definition", def);
    result.addProperty("target", symbol);
    var usages = new JsonArray();
    if (includeUsages) {
      var hits = targetPage("usages", owner, symbol);
      if (hits != null) for (var hit : hits.getAsJsonArray()) {
        var row = hit.getAsJsonArray();
        var site = new JsonObject();
        site.add("file", row.get(0)); site.add("line", row.get(1)); site.add("column", row.get(2));
        usages.add(site);
      }
      var proofs = manifest.getAsJsonObject("verified");
      var owners = proofs == null ? null : proofs.getAsJsonObject(owner);
      var proof = owners == null ? null : owners.getAsJsonObject(symbol);
      boolean certified = proof != null && proof.get("complete").getAsBoolean();
      if (certified && proof.has("siteCount") && proof.get("siteCount").getAsInt() != usages.size())
        throw new IOException("Published usage count differs from compiler certificate");
      result.addProperty("complete", certified);
      if (proof != null) result.add("verification", proof.deepCopy());
      result.add("missingUnits", page(manifest.get("missingUnits").getAsString()));
      result.addProperty("coverage", manifest.get("coverage").getAsString());
    }
    result.add("usages", usages);
    return result;
  }
}
