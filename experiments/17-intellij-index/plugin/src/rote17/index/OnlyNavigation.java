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
  final rote.jvm.WorkspaceNavigation workspace;
  public OnlyNavigation() throws IOException {
    if (System.getProperty("rote17.repository") != null) {
      sources = Path.of(System.getProperty("rote17.checkout")).toRealPath();
      workspace = new rote.jvm.WorkspaceNavigation(sources, java.net.URI.create(System.getProperty("rote17.repository")),
          System.getProperty("rote17.manifest"), Path.of(System.getProperty("rote17.cache")));
      release = null;
      return;
    }
    workspace = null;
    sources = Path.of(System.getProperty("rote17.sources")).toRealPath();
    release = ReleaseIndex.open(Path.of(System.getProperty("rote17.binary")),
        Path.of(System.getProperty("rote17.snapshot")));
  }

  Path verify(String name) throws IOException {
    if (workspace != null) {
      Path path = workspace.verifySource(name);
      VirtualFile vf = LocalFileSystem.getInstance().findFileByNioFile(path);
      if (vf != null && FileDocumentManager.getInstance().isFileModified(vf)) throw new IOException("Unsaved source: " + name);
      return path;
    }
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
    return lookup(path, line, column, true);
  }

  JsonObject lookup(Path path, int line, int column, boolean usages) throws IOException {
    return lookup(path, line, column, usages, false);
  }

  JsonObject lookup(Path path, int line, int column, boolean usages, boolean documentation) throws IOException {
    if (workspace == null && !path.startsWith(sources)) throw new IOException("Outside the indexed source root");
    String name = workspace != null ? workspace.relative(path) : sources.relativize(path).toString().replace(java.io.File.separatorChar, '/');
    if (workspace != null) {
      var documents = FileDocumentManager.getInstance();
      for (var document : documents.getUnsavedDocuments()) {
        var file = documents.getFile(document);
        if (file != null && file.toNioPath().startsWith(sources)) throw new IOException("Unsaved project source: " + file.getName());
      }
    }
    verify(name);
    var result = workspace == null ? ReleaseIndex.navigate(List.of(release), name, line, column)
        : workspace.lookup(name, line, column, usages);
    if (documentation) {
      var definition = result.getAsJsonObject("definition");
      if (workspace == null || !definition.has("source")) throw new IOException("Documentation unavailable");
      var source = definition.getAsJsonObject("source").getAsJsonObject("span").get("file").getAsString();
      result.addProperty("documentation", workspace.documentation(source, result.get("target").getAsString()));
      return result;
    }
    var files = new HashSet<String>();
    if (result.getAsJsonObject("definition").has("source")) files.add(result.getAsJsonObject("definition").getAsJsonObject("source").getAsJsonObject("span").get("file").getAsString());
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
