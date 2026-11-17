package rote15.intellij;

import com.intellij.lang.LanguageDocumentation;
import com.intellij.lang.documentation.DocumentationProvider;
import com.intellij.navigation.ChooseByNameContributor;
import com.intellij.openapi.application.ApplicationManager;
import com.intellij.openapi.application.ApplicationStarter;
import com.intellij.openapi.application.ReadAction;
import com.intellij.openapi.application.WriteAction;
import com.intellij.openapi.editor.Document;
import com.intellij.openapi.project.DumbService;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.projectRoots.JavaSdk;
import com.intellij.openapi.projectRoots.ProjectJdkTable;
import com.intellij.openapi.projectRoots.Sdk;
import com.intellij.openapi.roots.ProjectRootManager;
import com.intellij.openapi.vfs.JarFileSystem;
import com.intellij.openapi.vfs.LocalFileSystem;
import com.intellij.openapi.vfs.VirtualFile;
import com.intellij.psi.PsiDocumentManager;
import com.intellij.psi.PsiElement;
import com.intellij.psi.PsiFile;
import com.intellij.psi.PsiManager;
import com.intellij.psi.PsiNameIdentifierOwner;
import com.intellij.psi.PsiNamedElement;
import com.intellij.psi.PsiReference;
import com.intellij.psi.search.FilenameIndex;
import com.intellij.psi.search.GlobalSearchScope;
import com.intellij.psi.search.searches.ReferencesSearch;
import com.intellij.psi.util.PsiTreeUtil;
import com.intellij.ide.impl.ProjectUtil;

import java.io.IOException;
import java.io.PrintWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;

/**
 * Headless starter for experiment 15 (time to ready): `idea rote15-queries <task.tsv> <out.tsv>`.
 *
 * Opens the generated project, then attempts every query of the task every 0.5 s (only in smart
 * mode: index-backed queries cannot run while IntelliJ is indexing) until all are answered or a
 * pass made in stable smart mode answers nothing new. Each answer line is written as soon as the
 * query is first answered correctly: id, epoch ms, ok, detail. Checks are the JDT LS baseline's
 * lenient checks (truth contained in the tool's answer; positions by file and line).
 */
public final class Rote15Starter implements ApplicationStarter {
  @Override public int getRequiredModality() { return NOT_IN_EDT; }
  @Override public boolean isHeadless() { return true; }

  private PrintWriter out;

  private synchronized void emit(String... cols) {
    out.println(String.join("\t", cols));
    out.flush();
  }

  @Override
  public void main(List<String> args) {
    int code = 0;
    try {
      run(Path.of(args.get(1)), Path.of(args.get(2)));
    } catch (Throwable t) {
      t.printStackTrace();
      code = 3;
    }
    System.exit(code);
  }

  private void run(Path task, Path outFile) throws Exception {
    out = new PrintWriter(Files.newBufferedWriter(outFile, StandardCharsets.UTF_8));
    emit("event", "start", Long.toString(System.currentTimeMillis()));
    Map<String, String> meta = new HashMap<>();
    List<String[]> queries = new ArrayList<>();
    for (String line : Files.readAllLines(task, StandardCharsets.UTF_8)) {
      if (line.isEmpty()) continue;
      String[] c = line.split("\t", -1);
      if (c[0].equals("M")) meta.put(c[1], c[2]); else queries.add(c);
    }
    // The project JDK: the experiment's pinned JDK (mise's Corretto), registered before opening.
    String jdkHome = meta.get("jdk_home");
    Sdk[] sdk = new Sdk[1];
    ApplicationManager.getApplication().invokeAndWait(() -> WriteAction.run(() -> {
      ProjectJdkTable t = ProjectJdkTable.getInstance();
      Sdk old = t.findJdk("rote15-jdk");
      if (old != null) t.removeJdk(old);
      sdk[0] = JavaSdk.getInstance().createJdk("rote15-jdk", jdkHome, false);
      t.addJdk(sdk[0]);
    }));
    emit("event", "jdk", Long.toString(System.currentTimeMillis()));
    Project project = ProjectUtil.openOrImport(Path.of(meta.get("project")), null, true);
    if (project == null) throw new IllegalStateException("project did not open");
    emit("event", "opened", Long.toString(System.currentTimeMillis()));
    ApplicationManager.getApplication().invokeAndWait(() -> WriteAction.run(() ->
        ProjectRootManager.getInstance(project).setProjectSdk(sdk[0])));

    long limitMs = Long.parseLong(meta.getOrDefault("limit_s", "900")) * 1000L;
    long quietMs = Long.parseLong(meta.getOrDefault("quiet_s", "3")) * 1000L;
    long t0 = System.currentTimeMillis();
    Set<String> pending = new LinkedHashSet<>();
    Map<String, String[]> byId = new LinkedHashMap<>();
    for (String[] q : queries) { pending.add(q[1]); byId.put(q[1], q); }
    Map<String, String> lastDetail = new HashMap<>();
    long smartSince = -1;
    boolean sawSmart = false;
    while (!pending.isEmpty() && System.currentTimeMillis() - t0 < limitMs) {
      boolean dumb = DumbService.getInstance(project).isDumb();
      long now = System.currentTimeMillis();
      if (dumb) { smartSince = -1; Thread.sleep(500); continue; }
      if (!sawSmart) { sawSmart = true; emit("event", "smart", Long.toString(now)); }
      if (smartSince < 0) smartSince = now;
      boolean stableBefore = now - smartSince >= quietMs;
      int answered = 0;
      Names names = new Names();
      for (String id : new ArrayList<>(pending)) {
        String[] q = byId.get(id);
        String[] r;
        try {
          r = ReadAction.nonBlocking(() -> attempt(project, q, names)).executeSynchronously();
        } catch (Throwable e) {
          r = new String[]{"0", "error: " + e.getClass().getSimpleName() + ": " + String.valueOf(e.getMessage())};
        }
        lastDetail.put(id, r[1]);
        if (r[0].equals("1")) {
          emit("answer", id, Long.toString(System.currentTimeMillis()), r[1].replace('\t', ' ').replace('\n', ' '));
          pending.remove(id);
          answered++;
        }
      }
      boolean stableAfter = !DumbService.getInstance(project).isDumb() && smartSince > 0
          && System.currentTimeMillis() - smartSince >= quietMs;
      if (pending.isEmpty() || (stableBefore && stableAfter && answered == 0)) break;
      Thread.sleep(500);
    }
    for (String id : pending)
      emit("miss", id, Long.toString(System.currentTimeMillis()),
           String.valueOf(lastDetail.getOrDefault(id, "never attempted (indexing not finished)")).replace('\t', ' ').replace('\n', ' '));
    emit("event", "end", Long.toString(System.currentTimeMillis()));
    out.close();
  }

  /** Go to Class / Go to Symbol names (the analogue of LSP workspace/symbol), computed once per pass. */
  private static final class Names {
    Set<String> all;
    Set<String> get(Project p) {
      if (all == null) {
        all = new HashSet<>();
        List<ChooseByNameContributor> cs = new ArrayList<>(ChooseByNameContributor.CLASS_EP_NAME.getExtensionList());
        cs.addAll(ChooseByNameContributor.SYMBOL_EP_NAME.getExtensionList());
        for (ChooseByNameContributor c : cs) {
          try { all.addAll(Arrays.asList(c.getNames(p, true))); } catch (Throwable ignored) { }
        }
      }
      return all;
    }
  }

  private static String[] res(boolean ok, String d) { return new String[]{ok ? "1" : "0", d}; }

  private String[] attempt(Project p, String[] q, Names names) {
    switch (q[0]) {
      case "D": return declaration(p, q);
      case "P": {
        Set<String> all = names.get(p);
        int miss = 0;
        String[] want = q[3].split(",");
        for (String w : want) if (!all.contains(w)) miss++;
        return res(miss == 0, miss + " of " + want.length + " names missing");
      }
      case "R": return references(p, q);
      default: return res(false, "unknown op");
    }
  }

  private static int lineOf(PsiElement e) {
    PsiFile f = e.getContainingFile();
    if (f == null) return -1;
    Document d = PsiDocumentManager.getInstance(f.getProject()).getDocument(f);
    if (d == null) return -1;
    return d.getLineNumber(e.getTextRange().getStartOffset()) + 1;
  }

  /** D id srcjar file line target: the declaration's file found through the file-name index. */
  private String[] declaration(Project p, String[] q) {
    String srcJar = q[2], file = q[3], target = q[5];
    int want = Integer.parseInt(q[4]);
    String base = file.substring(file.lastIndexOf('/') + 1);
    VirtualFile hit = null;
    for (VirtualFile vf : FilenameIndex.getVirtualFilesByName(base, GlobalSearchScope.allScope(p))) {
      String path = vf.getPath();
      if (path.endsWith("!/" + file) && path.startsWith(srcJar + "!/")) { hit = vf; break; }
    }
    if (hit == null) return res(false, "source file not found by the file-name index");
    PsiFile pf = PsiManager.getInstance(p).findFile(hit);
    if (pf == null) return res(false, "no PSI for the source file");
    for (PsiNamedElement e : PsiTreeUtil.findChildrenOfType(pf, PsiNamedElement.class)) {
      if (!target.equals(e.getName())) continue;
      PsiElement id = e instanceof PsiNameIdentifierOwner o && o.getNameIdentifier() != null ? o.getNameIdentifier() : e;
      int l = lineOf(id);
      if (Math.abs(l - want) <= 1 || (lineOf(e) <= want && want <= l)) {
        // The JDT LS check accepts any non-empty hover. Here: the language's documentation
        // provider, else its quick-navigate info (signature), else a doc comment on the element.
        DocumentationProvider dp = LanguageDocumentation.INSTANCE.forLanguage(e.getLanguage());
        String doc = dp == null ? null : dp.generateDoc(e, null);
        if (doc != null && !doc.isBlank()) return res(true, "found (generateDoc)");
        String qn = dp == null ? null : dp.getQuickNavigateInfo(e, e);
        if (qn != null && !qn.isBlank()) return res(true, "found (quick navigate info)");
        try {
          Object dc = e.getClass().getMethod("getDocComment").invoke(e);
          if (dc != null) return res(true, "found (doc comment)");
        } catch (ReflectiveOperationException ignored) { }
        // The hover hint (signature) of the platform documentation targets (Kotlin K2 provides
        // its documentation only through these): the analogue of a non-empty LSP hover.
        for (com.intellij.platform.backend.documentation.PsiDocumentationTargetProvider tp :
            com.intellij.platform.backend.documentation.PsiDocumentationTargetProvider.EP_NAME.getExtensionList()) {
          com.intellij.platform.backend.documentation.DocumentationTarget dt = tp.documentationTarget(e, null);
          String hint = dt == null ? null : dt.computeDocumentationHint();
          if (hint != null && !hint.isBlank()) return res(true, "found (documentation hint)");
        }
        return res(false, "found, no documentation");
      }
    }
    return res(false, "member " + target + " (line " + want + ") not among the file's named elements");
  }

  private static String siteKey(PsiElement e) {
    PsiFile f = e.getContainingFile();
    VirtualFile vf = f == null ? null : f.getVirtualFile();
    if (vf == null) return "?";
    int line = lineOf(e);
    String path = vf.getPath();
    int bang = path.indexOf("!/");
    if (bang >= 0) return "jar|" + path.substring(0, bang) + "|" + path.substring(bang + 2) + "|" + line;
    try { return "own|" + Path.of(path).toRealPath() + "|" + line; } catch (IOException x) { return "own|" + path + "|" + line; }
  }

  /** R id anchorFile(abs or jar!/path) line col sites(;-separated keys). */
  private String[] references(Project p, String[] q) {
    String anchor = q[2];
    int line = Integer.parseInt(q[3]), col = Integer.parseInt(q[4]);
    VirtualFile vf = anchor.contains("!/") ? JarFileSystem.getInstance().findFileByPath(anchor)
        : LocalFileSystem.getInstance().findFileByPath(anchor);
    if (vf == null) return res(false, "anchor file not found");
    PsiFile pf = PsiManager.getInstance(p).findFile(vf);
    Document d = pf == null ? null : PsiDocumentManager.getInstance(p).getDocument(pf);
    if (d == null) return res(false, "no document for the anchor file");
    int off = d.getLineStartOffset(line - 1) + col;
    PsiElement target = null;
    PsiReference ref = pf.findReferenceAt(off);
    if (ref != null) target = ref.resolve();
    if (target == null) {
      PsiElement at = pf.findElementAt(off);
      PsiNameIdentifierOwner o = PsiTreeUtil.getParentOfType(at, PsiNameIdentifierOwner.class);
      if (o != null && o.getNameIdentifier() != null && o.getNameIdentifier().getTextRange().contains(off)) target = o;
    }
    if (target == null) return res(false, "no definition at anchor");
    Set<String> got = new HashSet<>();
    for (PsiReference r : ReferencesSearch.search(target, GlobalSearchScope.allScope(p)).findAll())
      got.add(siteKey(r.getElement()));
    String[] want = q[5].split(";");
    int miss = 0;
    String ex = null;
    for (String w : want) if (!got.contains(w)) { miss++; if (ex == null) ex = w; }
    return res(miss == 0, miss + " of " + want.length + " sites missing" + (ex == null ? "" : "; e.g. " + ex + " not in " + got.size() + " results"));
  }
}
