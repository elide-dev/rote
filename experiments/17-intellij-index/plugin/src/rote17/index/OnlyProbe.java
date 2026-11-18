package rote17.index;

import com.google.gson.Gson;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.intellij.ide.impl.ProjectUtil;
import com.intellij.openapi.actionSystem.ActionManager;
import com.intellij.openapi.fileTypes.FileTypeManager;
import com.intellij.openapi.application.ApplicationStarter;
import com.intellij.openapi.application.ReadAction;
import com.intellij.openapi.roots.ProjectRootManager;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;

/** Measures the same service as the editor action, with native project scanning disabled. */
public final class OnlyProbe implements ApplicationStarter {
  public boolean isHeadless() { return true; }
  public int getRequiredModality() { return NOT_IN_EDT; }
  public void main(List<String> args) {
    try {
      var project = ProjectUtil.openOrImport(Path.of(args.get(1)), null, true);
      if (project == null) throw new IllegalStateException("Workspace failed to open");
      var roots = ProjectRootManager.getInstance(project);
      if (!Boolean.getBoolean("idea.skip.indices.initialization") || roots.getProjectSdk() != null
          || roots.getContentRoots().length != 1 || roots.getContentSourceRoots().length != 0)
        throw new IllegalStateException("Expected one browsing root, zero source roots, no SDK and scanning disabled");
      for (String id : List.of("GotoDeclaration", "FindUsages"))
        if (!(ActionManager.getInstance().getAction(id) instanceof OnlyAction))
          throw new IllegalStateException("Native action is still active: " + id);
      String javaType = FileTypeManager.getInstance().getFileTypeByFileName("Check.java").getName();
      if (!"PLAIN_TEXT".equals(javaType)) throw new IllegalStateException("Java editor file type: " + javaType);
      var input = JsonParser.parseString(Files.readString(Path.of(args.get(2)))).getAsJsonArray();
      long start = System.nanoTime();
      var store = project.getService(OnlyNavigation.class);
      var output = new JsonObject();
      output.addProperty("attachmentOpenMs", (System.nanoTime() - start) / 1e6);
      var rows = new JsonArray();
      for (var item : input) {
        var q = item.getAsJsonObject();
        var record = q.deepCopy();
        start = System.nanoTime();
        try {
          var result = ReadAction.compute(() -> store.lookup(Path.of(q.get("path").getAsString()),
              q.get("line").getAsInt(), q.get("column").getAsInt(), !q.has("gotoOnly"), q.has("docsOnly")));
          if (q.has("docsOnly") && result.get("documentation").getAsString().isBlank())
            throw new AssertionError("Empty documentation at " + q);
          record.add("target", result.get("target"));
          if (result.has("complete")) record.add("complete", result.get("complete"));
          if (q.has("expectedUsages")) record.add("sites", result.get("usages"));
          record.addProperty("usages", result.getAsJsonArray("usages").size());
          if (!output.has("firstAnswerEpochMs")) output.addProperty("firstAnswerEpochMs", System.currentTimeMillis());
          if (q.has("definitionPath")) {
            String actual = result.getAsJsonObject("definition").getAsJsonObject("source")
                .getAsJsonObject("span").get("file").getAsString();
            if (!actual.equals(q.get("definitionPath").getAsString())) throw new AssertionError("Wrong destination: " + result);
          }
          if (q.has("definitionLine")) {
            int actual = result.getAsJsonObject("definition").getAsJsonObject("source")
                .getAsJsonObject("span").getAsJsonArray("begin").get(0).getAsInt();
            if (actual != q.get("definitionLine").getAsInt()) throw new AssertionError("Wrong definition: " + result);
          }
        } catch (java.io.IOException missing) { record.addProperty("miss", missing.getMessage()); }
        record.addProperty("ms", (System.nanoTime() - start) / 1e6);
        rows.add(record);
      }
      if (System.getProperty("rote17.editProbe") != null) {
        var query = input.get(0).getAsJsonObject();
        Path path = Path.of(query.get("path").getAsString());
        Path changed = Path.of(System.getProperty("rote17.editProbe"));
        var vf = com.intellij.openapi.vfs.LocalFileSystem.getInstance().refreshAndFindFileByNioFile(changed);
        var documents = com.intellij.openapi.fileEditor.FileDocumentManager.getInstance();
        var edits = new JsonArray();
        com.intellij.openapi.application.ApplicationManager.getApplication().invokeAndWait(() -> {
          var doc = documents.getDocument(vf);
          var editors = com.intellij.openapi.fileEditor.FileEditorManager.getInstance(project);
          var opened = editors.openFile(vf, true);
          com.intellij.openapi.command.WriteCommandAction.runWriteCommandAction(project, () -> doc.insertString(0, "// Rote test edit\n"));
          for (String phase : List.of("unsaved", "saved", "undo")) {
            if (phase.equals("saved")) documents.saveDocument(doc);
            if (phase.equals("undo")) {
              var undo = com.intellij.openapi.command.undo.UndoManager.getInstance(project);
              if (!undo.isUndoAvailable(opened[0])) throw new AssertionError("Undo unavailable");
              undo.undo(opened[0]);
              documents.saveDocument(doc);
            }
            try {
              store.lookup(path, query.get("line").getAsInt(), query.get("column").getAsInt());
              if (!phase.equals("undo")) throw new AssertionError("Dirty inbound answer during " + phase);
              edits.add("undo restored answer");
            } catch (java.io.IOException missing) {
              if (phase.equals("undo")) throw new AssertionError(missing);
              edits.add(phase + ": " + missing.getMessage());
            }
          }
        });
        output.add("editChecks", edits);
      }
      if (store.workspace != null) output.add("reader", store.workspace.metrics());
      output.add("queries", rows);
      output.addProperty("editorFileType", javaType);
      output.addProperty("sourceRoots", roots.getContentSourceRoots().length);
      output.addProperty("skipIndicesInitialization", true);
      Files.writeString(Path.of(args.get(3)), new Gson().toJson(output));
      System.exit(0);
    } catch (Throwable failure) { failure.printStackTrace(); System.exit(1); }
  }
}
