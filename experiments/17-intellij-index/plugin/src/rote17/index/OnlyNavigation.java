package rote17.index;

import com.google.gson.JsonObject;
import com.intellij.openapi.editor.Document;
import com.intellij.openapi.fileEditor.FileDocumentManager;
import com.intellij.openapi.vfs.LocalFileSystem;
import com.intellij.openapi.vfs.VirtualFile;
import rote.jvm.ReleaseIndex;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.List;


/** Only published release facts can answer. All positions are checked against checkout bytes. */
public final class OnlyNavigation {
  final Path sources;
  final ReleaseIndex release;
  public OnlyNavigation() throws IOException {
    sources = Path.of(System.getProperty("rote17.sources")).toRealPath();
    release = ReleaseIndex.open(Path.of(System.getProperty("rote17.binary")),
        Path.of(System.getProperty("rote17.snapshot")));
  }

  Path verify(String name) throws IOException {
    String expected = release.sourceDigest(name);
    Path path = sources.resolve(name).normalize();
    if (expected == null || !path.startsWith(sources) || !Files.isRegularFile(path)
        || !path.toRealPath().startsWith(sources)) throw new IOException("Uncovered source: " + name);
    VirtualFile vf = LocalFileSystem.getInstance().findFileByNioFile(path);
    FileDocumentManager manager = FileDocumentManager.getInstance();
    if (vf != null && manager.isFileModified(vf)) throw new IOException("Unsaved source: " + name);
    try {
      if (!expected.equals(HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(path)))))
        throw new IOException("Stale source: " + name);
    } catch (NoSuchAlgorithmException impossible) { throw new AssertionError(impossible); }
    return path;
  }

  JsonObject lookup(Path path, int line, int column) throws IOException {
    if (!path.startsWith(sources)) throw new IOException("Outside the indexed source root");
    String name = sources.relativize(path).toString().replace(java.io.File.separatorChar, '/');
    verify(name);
    var result = ReleaseIndex.navigate(List.of(release), name, line, column);
    var files = new HashSet<String>();
    files.add(result.getAsJsonObject("definition").getAsJsonObject("source").getAsJsonObject("span").get("file").getAsString());
    for (var hit : result.getAsJsonArray("usages")) files.add(hit.getAsJsonObject().get("file").getAsString());
    files.remove(name);
    for (String file : files) verify(file);
    return result;
  }

  static int column(Document doc, int start, int end) {
    int col = 1;
    for (int i = start; i < end; i++) col += doc.getCharsSequence().charAt(i) == '\t' ? 8 - (col - 1) % 8 : 1;
    return col;
  }
}
