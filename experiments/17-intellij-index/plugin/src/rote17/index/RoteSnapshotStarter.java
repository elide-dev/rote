package rote17.index;

import com.intellij.ide.highlighter.JavaFileType;
import com.intellij.openapi.application.ApplicationStarter;
import com.intellij.openapi.vfs.limits.FileSizeLimit;
import com.intellij.testFramework.LightVirtualFile;
import com.intellij.psi.impl.cache.impl.id.IdIndex;
import com.intellij.util.indexing.FileContentImpl;

import java.io.BufferedOutputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.security.DigestOutputStream;
import java.util.Comparator;
import java.util.List;
import java.util.TreeSet;

/** Producer for the build-specific lexical projection. No IDE project or initial indexing is required. */
public final class RoteSnapshotStarter implements ApplicationStarter {
  @Override public int getRequiredModality() { return NOT_IN_EDT; }
  @Override public boolean isHeadless() { return true; }

  @Override public void main(List<String> args) {
    try {
      if (args.size() < 3) throw new IllegalArgumentException("rote17-export <root> <output> [relative.java ...]");
      export(Path.of(args.get(1)).toRealPath(), Path.of(args.get(2)).toAbsolutePath(), args.subList(3, args.size()));
    } catch (Exception e) {
      e.printStackTrace();
      System.exit(1);
    }
    System.exit(0);
  }

  private static void export(Path root, Path output, List<String> selection) throws IOException {
    if (!Files.isDirectory(root)) throw new IOException("Expected a source directory: " + root);
    if (output.getFileName().toString().endsWith(".java")) throw new IOException("Output cannot be a Java source");
    var sources = new TreeSet<Path>();
    if (selection.isEmpty()) {
      try (var walk = Files.walk(root)) {
        walk.filter(path -> path.toString().endsWith(".java") && Files.isRegularFile(path, LinkOption.NOFOLLOW_LINKS))
            .forEach(sources::add);
      }
    } else {
      for (String name : selection) {
        Path relative = Path.of(name);
        Path path = root.resolve(relative);
        if (relative.isAbsolute() || !path.normalize().equals(path) || !name.endsWith(".java")
            || !path.toRealPath().equals(path) || !Files.isRegularFile(path)) {
          throw new IOException("Expected a relative Java source under the project: " + name);
        }
        sources.add(path);
      }
    }
    if (Files.exists(output)) {
      for (Path source : sources) {
        if (Files.isSameFile(output, source)) throw new IOException("Output aliases a Java input: " + source);
      }
    }
    Files.createDirectories(output.getParent());
    Path temporary = Files.createTempFile(output.getParent(), ".rote17-export-", ".tmp");
    int count = 0;
    var digest = RoteSnapshot.sha256();
    var mapper = new IdIndex().getIndexer();
    try {
      try (var stream = new DigestOutputStream(new BufferedOutputStream(Files.newOutputStream(temporary)), digest);
           var out = new DataOutputStream(stream)) {
        RoteSnapshot.writeHeader(out);
        for (Path source : sources) {
          long length = Files.size(source);
          if (FileSizeLimit.isTooLargeForContentLoading(length, "java")) {
            System.err.println("Skipping source over the IDEA content load limit: " + source);
            continue;
          }
          byte[] bytes;
          try (var input = Files.newInputStream(source)) {
            bytes = input.readNBytes(Math.toIntExact(length));
            if (bytes.length != length || input.read() != -1) throw new IOException("Source size changed: " + source);
          }
          try {
            StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes));
          } catch (CharacterCodingException e) {
            System.err.println("Skipping non-UTF-8 source: " + source);
            continue;
          }
          // FileContent decodes the exact bytes whose digest is persisted (including any BOM).
          var vf = new LightVirtualFile(source.getFileName().toString(), JavaFileType.INSTANCE, "", StandardCharsets.UTF_8, 0);
          var data = mapper.map(FileContentImpl.createByContent(vf, bytes));
          out.writeUTF(root.relativize(source).toString().replace(java.io.File.separatorChar, '/'));
          out.write(RoteSnapshot.sha256().digest(bytes));
          out.writeInt(data.size());
          var entries = data.entrySet().stream()
              .sorted(Comparator.comparingInt(entry -> entry.getKey().getWordHashCode())).toList();
          for (var entry : entries) {
            out.writeInt(entry.getKey().getWordHashCode());
            out.writeByte(entry.getValue());
          }
          if (out.size() > RoteSnapshot.MAX_SNAPSHOT_BYTES - RoteSnapshot.DIGEST_BYTES) {
            throw new IOException("IdIndex snapshot exceeds 256 MiB");
          }
          count++;
        }
        stream.on(false);
        out.write(digest.digest());
      }
      Files.move(temporary, output, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
      System.out.printf("Exported %d Java files to %s (%d bytes)%n", count, output, Files.size(output));
    } finally {
      Files.deleteIfExists(temporary);
    }
  }
}
