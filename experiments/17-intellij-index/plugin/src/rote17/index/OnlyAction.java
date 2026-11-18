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
    public String toString() { return kind + "  " + file + ":" + line + ":" + column; }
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
        return p.getService(OnlyNavigation.class).lookup(file.toNioPath(), line + 1, column);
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
      var store = p.getService(OnlyNavigation.class);
      var sites = new ArrayList<Site>();
      var span = result.getAsJsonObject("definition").getAsJsonObject("source").getAsJsonObject("span");
      var begin = span.getAsJsonArray("begin");
      if (!"FindUsages".equals(action)) {
        sites.add(new Site(span.get("file").getAsString(), begin.get(0).getAsInt(), begin.get(1).getAsInt(), "Definition"));
      }
      if (!"GotoDeclaration".equals(action)) {
        for (var hit : result.getAsJsonArray("usages")) {
          var row = hit.getAsJsonObject();
          sites.add(new Site(row.get("file").getAsString(), row.get("line").getAsInt(), row.get("column").getAsInt(), "Usage"));
        }
      }
      if (editor.isDisposed()) return;
      if (sites.size() == 1) {
        navigate(p, store, sites.getFirst());
      } else {
        JBPopupFactory.getInstance().createPopupChooserBuilder(sites).setTitle(result.get("target").getAsString())
            .setItemChosenCallback(site -> navigate(p, store, site)).createPopup().showInBestPositionFor(editor);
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
