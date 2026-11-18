package rote17.index;

import com.intellij.ide.highlighter.JavaFileType;
import com.intellij.openapi.application.ApplicationInfo;
import com.intellij.openapi.util.registry.Registry;
import com.intellij.psi.impl.cache.impl.id.IdEntryToScopeMapImpl;
import com.intellij.psi.impl.cache.impl.id.IdIndex;
import com.intellij.psi.impl.cache.impl.id.IdIndexEntry;
import com.intellij.psi.impl.cache.impl.id.IdIndexer;
import com.intellij.psi.impl.cache.impl.id.IdTableBuilding;
import com.intellij.psi.search.UsageSearchContext;

import java.io.ByteArrayInputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HashMap;
import java.util.Map;

/** Immutable, build-specific projection of Java identifier hashes and usage masks by source digest. */
final class RoteSnapshot {
  static final int MAGIC = 0x52313701;
  static final int DIGEST_BYTES = 32;
  private static final int ROW_BYTES = Integer.BYTES + 1;
  static final int MAX_SNAPSHOT_BYTES = 256 * 1024 * 1024;

  private record Row(int digestOffset, int wordsOffset, int wordCount) {}

  private final byte[] bytes;
  private final Map<String, Row> rows;

  private RoteSnapshot(byte[] bytes, Map<String, Row> rows) {
    this.bytes = bytes;
    this.rows = rows;
  }

  static MessageDigest sha256() {
    try {
      return MessageDigest.getInstance("SHA-256");
    } catch (NoSuchAlgorithmException impossible) {
      throw new AssertionError(impossible);
    }
  }

  static void writeHeader(DataOutputStream out) throws IOException {
    out.writeInt(MAGIC);
    out.writeUTF(fingerprint());
  }

  private static String fingerprint() throws IOException {
    // With this option enabled the Java mapper can choose different results based on project roots.
    if (Registry.is("ide.index.id.skip.java.sources.in.libs", false)) {
      throw new IOException("The snapshot requires ide.index.id.skip.java.sources.in.libs=false");
    }
    IdIndexer mapper = IdTableBuilding.getFileTypeIndexer(JavaFileType.INSTANCE);
    if (mapper == null || !mapper.getClass().getName().equals("com.intellij.psi.impl.cache.impl.idCache.JavaIdIndexer")) {
      throw new IOException("The bundled Java IdIndexer is required");
    }
    return ApplicationInfo.getInstance().getBuild().asString() + "/" + new IdIndex().getVersion()
        + "/" + mapper.getClass().getName() + "/" + mapper.getVersion() + "/UTF-8";
  }

  static RoteSnapshot open(Path file) throws IOException {
    if (Files.size(file) > MAX_SNAPSHOT_BYTES) throw new IOException("IdIndex snapshot exceeds 256 MiB");
    final byte[] data;
    try (var input = Files.newInputStream(file)) {
      data = input.readNBytes(MAX_SNAPSHOT_BYTES + 1);
    }
    if (data.length > MAX_SNAPSHOT_BYTES || data.length < DIGEST_BYTES) throw new IOException("Invalid IdIndex snapshot size");
    int end = data.length - DIGEST_BYTES;
    var hash = sha256();
    hash.update(data, 0, end);
    if (!ByteBuffer.wrap(data, end, DIGEST_BYTES).equals(ByteBuffer.wrap(hash.digest()))) {
      throw new IOException("IdIndex snapshot checksum mismatch");
    }

    try (var in = new DataInputStream(new ByteArrayInputStream(data, 0, end))) {
      if (in.readInt() != MAGIC || !in.readUTF().equals(fingerprint())) {
        throw new IOException("Incompatible IdIndex snapshot format or Java indexer");
      }
      var rows = new HashMap<String, Row>();
      while (in.available() != 0) {
        String name = in.readUTF();
        int digestOffset = end - in.available();
        in.skipNBytes(DIGEST_BYTES);
        int count = in.readInt();
        if (count < 0 || count > in.available() / ROW_BYTES) throw new IOException("Invalid word count for " + name);
        int wordsOffset = end - in.available();
        if (rows.putIfAbsent(name, new Row(digestOffset, wordsOffset, count)) != null) {
          throw new IOException("Duplicate snapshot source " + name);
        }
        // Check the entire projection before any of its records become visible to IDEA.
        int previous = 0;
        for (int i = 0; i < count; i++) {
          int word = in.readInt();
          int mask = in.readUnsignedByte();
          if ((i > 0 && word <= previous) || mask == 0 || (mask & ~UsageSearchContext.ANY) != 0) {
            throw new IOException("Invalid IdIndex entry for " + name);
          }
          previous = word;
        }
      }
      return new RoteSnapshot(data, rows);
    }
  }

  boolean contains(String relativePath) {
    return rows.containsKey(relativePath);
  }

  /** Null delegates to IDEA. A present, empty map is the complete answer for an empty source. */
  Map<IdIndexEntry, Integer> lookup(String relativePath, byte[] content) throws IOException {
    Row row = rows.get(relativePath);
    if (row == null) return null;
    if (!ByteBuffer.wrap(bytes, row.digestOffset(), DIGEST_BYTES).equals(ByteBuffer.wrap(sha256().digest(content)))) {
      return null;
    }
    ByteBuffer words = ByteBuffer.wrap(bytes, row.wordsOffset(), row.wordCount() * ROW_BYTES);
    var result = new IdEntryToScopeMapImpl(row.wordCount());
    for (int i = 0; i < row.wordCount(); i++) {
      result.updateMask(words.getInt(), Byte.toUnsignedInt(words.get()));
    }
    return result;
  }
}
