package rote.jvm;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.LocalDateTime;
import java.util.Comparator;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.zip.CRC32;
import java.util.zip.ZipEntry;
import java.util.zip.ZipFile;
import java.util.zip.ZipOutputStream;

/** Whole-object limits shared by producer and reader. */
final class Archives {
  static final int ENTRY_BYTES = 48 * 1024 * 1024;
  static final int ARCHIVE_BYTES = 128 * 1024 * 1024;
  static final int ENTRY_COUNT = 32768;

  static String digest(Path file) throws IOException {
    return copyBounded(file, OutputStream.nullOutputStream());
  }

  /** Copy and digest exactly the same bytes, enforcing the budget if a file grows. */
  static String copyBounded(Path file, OutputStream out) throws IOException {
    if (Files.size(file) > ARCHIVE_BYTES) throw new IOException("Archive exceeds size limit: " + file);
    try {
      MessageDigest sha = MessageDigest.getInstance("SHA-256");
      try (InputStream in = Files.newInputStream(file)) {
        byte[] buf = new byte[32768];
        long total = 0;
        for (int n; (n = in.read(buf)) != -1;) {
          if ((total += n) > ARCHIVE_BYTES) throw new IOException("Archive exceeds size limit: " + file);
          out.write(buf, 0, n);
          sha.update(buf, 0, n);
        }
      }
      return HexFormat.of().formatHex(sha.digest());
    } catch (NoSuchAlgorithmException e) {
      throw new AssertionError(e);
    }
  }

  static byte[] bytes(ZipFile zip, ZipEntry e) throws IOException {
    long size = e.getSize();
    if (size < 0 || size > ENTRY_BYTES) throw new IOException("Oversized entry: " + e.getName());
    try (InputStream in = zip.getInputStream(e)) {
      byte[] result = in.readNBytes((int) size);
      if (result.length != size || in.read() != -1) throw new IOException("Invalid ZIP length");
      CRC32 crc = new CRC32();
      crc.update(result);
      if (e.getCrc() != crc.getValue()) throw new IOException("Invalid ZIP checksum: " + e.getName());
      return result;
    }
  }

  static void validate(ZipFile zip) throws IOException {
    if (zip.size() > ENTRY_COUNT) throw new IOException("Too many entries");
    long total = 0;
    var seen = new HashSet<String>();
    for (var it = zip.entries(); it.hasMoreElements();) {
      ZipEntry e = it.nextElement();
      String name = e.getName();
      if (e.isDirectory()) name = name.substring(0, name.length() - 1);
      if (!seen.add(name) || name.isEmpty() || name.contains("\\") || name.contains(":")
          || name.chars().anyMatch(c -> c < 32)) throw new IOException("Invalid archive entry: " + name);
      for (String part : name.split("/", -1)) {
        if (part.isEmpty() || part.equals("..") || part.equals(".")) throw new IOException("Invalid path: " + name);
      }
      long size = e.getSize();
      if (size < 0 || size > ENTRY_BYTES || (total += size) > ARCHIVE_BYTES) throw new IOException("Archive exceeds expanded size limit");
    }
  }

  static void rejectManifestClasspath(ZipFile zip) throws IOException {
    var e = zip.getEntry("META-INF/MANIFEST.MF");
    if (e == null) return;
    var manifest = new java.util.jar.Manifest(new java.io.ByteArrayInputStream(bytes(zip, e)));
    String cp = manifest.getMainAttributes().getValue(java.util.jar.Attributes.Name.CLASS_PATH);
    if (cp != null && !cp.isBlank()) throw new IOException("Manifest Class-Path outside explicit classpath");
  }

  static void checkClasspathJar(Path jar) throws IOException {
    try (var zip = new ZipFile(jar.toFile())) {
      validate(zip);
      rejectManifestClasspath(zip);
      // Bound expansion and validate ZIP checksums before exposing entries to javac.
      for (var it = zip.entries(); it.hasMoreElements();) bytes(zip, it.nextElement());
    }
  }

  // Write to a sibling, publish only after closing the complete ZIP.
  static void write(Path dest, Map<String, byte[]> parts) throws IOException {
    var parent = dest.toAbsolutePath().getParent();
    Files.createDirectories(parent);
    Path tmp = Files.createTempFile(parent, ".rote-", ".tmp");
    try {
      long sum = 0;
      try (ZipOutputStream out = new ZipOutputStream(Files.newOutputStream(tmp))) {
        for (var part : new TreeMap<>(parts).entrySet()) {
          byte[] bytes = part.getValue();
          if (bytes.length > ENTRY_BYTES || (sum += bytes.length) > ARCHIVE_BYTES) throw new IOException("Index exceeds size limit");
          ZipEntry e = new ZipEntry(part.getKey());
          e.setTimeLocal(LocalDateTime.of(2000, 1, 1, 0, 0));
          out.putNextEntry(e);
          out.write(bytes);
          out.closeEntry();
        }
      }
      Files.move(tmp, dest, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
    } finally {
      Files.deleteIfExists(tmp);
    }
  }

  // StubJar fixes timestamps using local time. Repack its entries with one DOS timestamp
  // so an identical release has one digest across producer time zones.
  static byte[] canonicalStub(Path stub, Path work) throws IOException {
    var entries = new TreeMap<String, byte[]>();
    try (var zip = new ZipFile(stub.toFile())) {
      validate(zip);
      for (var it = zip.entries(); it.hasMoreElements();) {
        ZipEntry e = it.nextElement();
        entries.put(e.getName(), bytes(zip, e));
      }
    }
    Path canonical = work.resolve("canonical.jar");
    write(canonical, entries);
    return Files.readAllBytes(canonical);
  }

  static void clean(Path dir) throws IOException {
    List<Path> paths;
    try (var files = Files.walk(dir)) { paths = files.sorted(Comparator.reverseOrder()).toList(); }
    for (Path p : paths) Files.deleteIfExists(p);
  }

  static byte[] utf8(String value) { return value.getBytes(StandardCharsets.UTF_8); }

  static String decode(byte[] utf8) throws IOException {
    return StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(utf8)).toString();
  }

  private Archives() {}
}
