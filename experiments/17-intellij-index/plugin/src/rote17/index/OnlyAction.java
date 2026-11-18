package rote17.index;

import com.intellij.openapi.actionSystem.*;
import com.intellij.openapi.fileChooser.*;
import com.intellij.openapi.fileEditor.OpenFileDescriptor;
import com.intellij.openapi.project.DumbAwareAction;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.ui.Messages;
import com.intellij.openapi.ui.popup.JBPopupFactory;
import com.intellij.openapi.vfs.*;
import java.nio.file.Path;
import java.util.ArrayList;

/** Navigation in an isolated text workspace, including while IDEA is in dumb mode. */
public final class OnlyAction extends DumbAwareAction {
  private record Site(String file, int line, int column, String kind) {
    public String toString() { return file.isEmpty() ? kind : kind + "  " + file + ":" + line + ":" + column; }
  }

  @Override public void actionPerformed(AnActionEvent e) {
    Project p = e.getProject();
    if (p == null) return;
    String action = ActionManager.getInstance().getId(this);
    if ("RoteOnly.Open".equals(action)) {
      var base = LocalFileSystem.getInstance().refreshAndFindFileByNioFile(Path.of(System.getProperty("rote17.checkout")));
      var descriptor = FileChooserDescriptorFactory.createSingleFileDescriptor().withRoots(base);
      FileChooser.chooseFile(descriptor, p, base, vf -> new OpenFileDescriptor(p, vf).navigate(true));
      return;
    }
    var editor = e.getData(CommonDataKeys.EDITOR);
    var file = e.getData(CommonDataKeys.VIRTUAL_FILE);
    if (editor == null || file == null) return;
    var doc = editor.getDocument();
    int off = editor.getCaretModel().getOffset(), line = doc.getLineNumber(off);
    int column = OnlyNavigation.column(doc, doc.getLineStartOffset(line), off);
    com.intellij.openapi.application.ReadAction.nonBlocking(() -> {
      try {
        boolean documentation = "RoteOnly.Documentation".equals(action);
        return p.getService(OnlyNavigation.class).lookup(file.toNioPath(), line + 1, column,
            !documentation && !"GotoDeclaration".equals(action), documentation);
      } catch (java.io.IOException gap) {
        var miss = new com.google.gson.JsonObject();
        miss.addProperty("miss", gap.getMessage());
        return miss;
      }
    }).expireWith(p).finishOnUiThread(com.intellij.openapi.application.ModalityState.nonModal(), result -> {
      if (result.has("miss")) {
        Messages.showInfoMessage(p, result.get("miss").getAsString(), "Rote Coverage");
        return;
      }
      if (result.has("documentation")) {
        var text = new javax.swing.JTextArea(result.get("documentation").getAsString(), 20, 70);
        text.setEditable(false);
        text.setLineWrap(true);
        text.setWrapStyleWord(true);
        text.setCaretPosition(0);
        JBPopupFactory.getInstance().createComponentPopupBuilder(new javax.swing.JScrollPane(text), text)
            .setTitle(result.get("target").getAsString()).setResizable(true).createPopup().showInBestPositionFor(editor);
        return;
      }
      var store = p.getService(OnlyNavigation.class);
      var sites = new ArrayList<Site>();
      if (!"FindUsages".equals(action)) {
        var def = result.getAsJsonObject("definition");
        if (!def.has("source")) {
          Messages.showInfoMessage(p, result.get("target").getAsString() + "\n" + def.get("origin").getAsString(),
              "Binary Declaration · Source Unavailable");
          return;
        }
        var span = def.getAsJsonObject("source").getAsJsonObject("span");
        var begin = span.getAsJsonArray("begin");
        sites.add(new Site(span.get("file").getAsString(), begin.get(0).getAsInt(), begin.get(1).getAsInt(), "Definition"));
      }
      if (!"GotoDeclaration".equals(action)) {
        for (var hit : result.getAsJsonArray("usages")) {
          var row = hit.getAsJsonObject();
          sites.add(new Site(row.get("file").getAsString(), row.get("line").getAsInt(), row.get("column").getAsInt(), "Usage"));
        }
      }
      if (editor.isDisposed()) return;
      boolean partial = result.has("complete") && !result.get("complete").getAsBoolean();
      if (partial) sites.add(new Site("", 0, 0, "Coverage details"));
      if (sites.size() == 1 && !partial) {
        navigate(p, store, sites.getFirst());
      } else {
        JBPopupFactory.getInstance().createPopupChooserBuilder(sites).setTitle((partial ? "Partial project usages · " : "") + result.get("target").getAsString())
            .setItemChosenCallback(site -> {
              if (!site.file().isEmpty()) { navigate(p, store, site); return; }
              var gaps = result.getAsJsonObject("missingUnits");
              var message = new StringBuilder("Compiler references in the published units. Documentation links and unresolved targets have incomplete coverage.\n");
              for (var gap : gaps.entrySet()) message.append("\n").append(gap.getKey()).append(" (").append(gap.getValue()).append(" files)");
              Messages.showInfoMessage(p, message.toString(), "Partial Project Usages");
            }).createPopup().showInBestPositionFor(editor);
        if ("FindUsages".equals(action) && System.getProperty("rote17.windowProbe") != null) {
          result.add("reader", store.workspace.metrics());
          OnlyWindowProbe.usagePopup = result;
        }
      }
    }).submit(com.intellij.util.concurrency.AppExecutorUtil.getAppExecutorService());
  }

  private static void navigate(Project project, OnlyNavigation store, Site site) {
    try {
      var vf = LocalFileSystem.getInstance().refreshAndFindFileByNioFile(store.verify(site.file()));
      if (vf == null) return;
      var dest = com.intellij.openapi.fileEditor.FileDocumentManager.getInstance().getDocument(vf);
      if (dest == null || site.line() > dest.getLineCount()) return;
      int offset = dest.getLineStartOffset(site.line() - 1);
      int end = dest.getLineEndOffset(site.line() - 1);
      for (int col = 1; col < site.column() && offset < end; offset++)
        col += dest.getCharsSequence().charAt(offset) == '\t' ? 8 - (col - 1) % 8 : 1;
      new OpenFileDescriptor(project, vf, offset).navigate(true);
    } catch (java.io.IOException stale) {
      Messages.showInfoMessage(project, stale.getMessage(), "Rote");
    }
  }
}
