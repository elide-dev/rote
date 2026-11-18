package rote17.index;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.intellij.openapi.actionSystem.ActionManager;
import com.intellij.openapi.application.ApplicationManager;
import com.intellij.openapi.editor.Editor;
import com.intellij.openapi.fileEditor.FileEditorManager;
import com.intellij.openapi.fileEditor.OpenFileDescriptor;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.startup.StartupActivity;
import com.intellij.openapi.vfs.LocalFileSystem;
import java.nio.file.Files;
import java.nio.file.Path;
import javax.swing.Timer;

/** Opt-in visible action test. Wait for focus and observe the editor reached by the registered action. */
public final class OnlyWindowProbe implements StartupActivity.DumbAware {
  public void runActivity(Project project) {
    String input = System.getProperty("rote17.windowProbe");
    if (input == null) return;
    ApplicationManager.getApplication().invokeLater(() -> {
      try {
        var spec = JsonParser.parseString(Files.readString(Path.of(input))).getAsJsonObject();
        var tests = spec.getAsJsonArray("queries");
        var results = new com.google.gson.JsonArray();
        var report = new JsonObject();
        report.add("events", results);
        var manager = FileEditorManager.getInstance(project);
        var timer = new Timer(100, null);
        timer.addActionListener(new java.awt.event.ActionListener() {
          int index = 0, phase = 0;
          long dispatchedAt;
          Editor editor;
          JsonObject test;
          void event(String name) {
            var row = new JsonObject();
            row.addProperty("event", name);
            row.addProperty("query", index);
            row.addProperty("epochMs", System.currentTimeMillis());
            results.add(row);
            try {
              Files.writeString(Path.of(spec.get("report").getAsString()), report.toString());
            } catch (java.io.IOException failure) { throw new java.io.UncheckedIOException(failure); }
          }
          void finish() throws Exception {
            timer.stop();
            Files.writeString(Path.of(spec.get("report").getAsString()), report.toString());
            ApplicationManager.getApplication().exit(true, true, false);
          }
          public void actionPerformed(java.awt.event.ActionEvent ignored) {
            try {
              if (index == tests.size()) { finish(); return; }
              test = tests.get(index).getAsJsonObject();
              if (phase == 0) {
                var file = LocalFileSystem.getInstance().refreshAndFindFileByNioFile(Path.of(test.get("path").getAsString()));
                editor = manager.openTextEditor(new OpenFileDescriptor(project, file, test.get("line").getAsInt()-1,
                    test.get("column").getAsInt()-1), true);
                phase = 1;
              } else if (phase == 1 && editor.getContentComponent().isShowing() && manager.getSelectedTextEditor() == editor) {
                if (!test.has("observed")) {
                  event("visibleEditor");
                  test.addProperty("observed", true);
                }
                if (Boolean.getBoolean("rote17.stock") && com.intellij.openapi.project.DumbService.isDumb(project)) return;
                String action = test.get("action").getAsString();
                var actions = ActionManager.getInstance();
                dispatchedAt = System.nanoTime();
                var dispatch = actions.tryToExecute(actions.getAction(action), null, editor.getContentComponent(), "RoteWindowProbe", true);
                dispatch.doWhenRejected(() -> {
                  report.addProperty("rejectedAction", action);
                  phase = 1;
                });
                if (!dispatch.isRejected()) phase = 2;
              } else if (phase == 2 && test.get("action").getAsString().equals("GotoDeclaration")) {
                var selected = manager.getSelectedTextEditor();
                if (selected == editor && Boolean.getBoolean("rote17.stock")
                    && System.nanoTime() - dispatchedAt > 2_000_000_000L) {
                  event("retryJump");
                  phase = 1;
                  return;
                }
                if (selected == null || selected.getVirtualFile() == null) return;
                if (!selected.getVirtualFile().getPath().endsWith(test.get("destination").getAsString())
                    || selected.getCaretModel().getLogicalPosition().line + 1 != test.get("definitionLine").getAsInt()) return;
                event("verifiedJump"); phase = 0; index++;
              } else if (phase == 2 && Boolean.getBoolean("rote17.stock")) {
                var view = com.intellij.usages.UsageViewManager.getInstance(project).getSelectedUsageView();
                if (view == null || view.isSearchInProgress() || view.getUsagesCount() == 0) return;
                var sites = new com.google.gson.JsonArray();
                for (var usage : view.getUsages()) {
                  if (usage instanceof com.intellij.usages.UsageInfo2UsageAdapter hit && hit.getFile() != null) {
                    var site = new JsonObject();
                    site.addProperty("file", hit.getFile().getPath());
                    site.addProperty("line", hit.getLine() + 1);
                    sites.add(site);
                  }
                }
                report.add("stockUsages", sites);
                event("stockUsages"); phase = 0; index++;
              } else if (phase == 2 && usagePopup != null) {
                report.add("usagePopup", usagePopup);
                event(usagePopup.get("complete").getAsBoolean() ? "completeUsages" : "partialUsages"); phase = 0; index++;
              }
            } catch (Exception failure) {
              report.addProperty("error", failure.toString());
              try { finish(); } catch (Exception nested) { throw new RuntimeException(nested); }
            }
          }
        });
        timer.start();
      } catch (Exception failure) { throw new RuntimeException(failure); }
    });
  }

  static JsonObject usagePopup;
}
