package rote17.index;

import com.intellij.openapi.diagnostic.Logger;
import com.intellij.openapi.editor.Document;
import com.intellij.openapi.fileEditor.FileDocumentManager;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.vfs.LocalFileSystem;
import com.intellij.openapi.vfs.VirtualFile;
import com.intellij.psi.*;
import com.intellij.psi.search.PsiSearchScopeUtil;
import com.intellij.psi.search.searches.MethodReferencesSearch;
import com.intellij.psi.util.ClassUtil;
import com.intellij.psi.util.TypeConversionUtil;
import com.intellij.util.Processor;
import com.intellij.openapi.application.QueryExecutorBase;
import rote.jvm.ReleaseIndex;
import java.io.IOException;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.concurrent.atomic.AtomicLong;
import java.util.stream.Collectors;
import java.util.Arrays;

/** Contributes verified semantic locations to IDEA's standard Java method search. */
public final class PortableSearch extends QueryExecutorBase<PsiReference, MethodReferencesSearch.SearchParameters> {
  static final AtomicLong hits = new AtomicLong();
  public PortableSearch() { super(true); }

  public static final class Store {
    private final ReleaseIndex index;
    private final Path sources;
    public Store(Project project) {
      if (!System.getProperty("rote17.project", "").equals(project.getBasePath())) {
        sources = null;
        index = null;
        return;
      }
      Path base = null;
      ReleaseIndex loaded = null;
      try {
        base = Path.of(System.getProperty("rote17.sources", "")).toRealPath();
        loaded = ReleaseIndex.open(Path.of(System.getProperty("rote17.binary", "")), Path.of(System.getProperty("rote17.snapshot", "")));
      } catch (IOException e) {
        Logger.getInstance(Store.class).warn("Cannot open configured Rote attachment", e);
      }
      sources = base;
      index = loaded;
    }
  }

  private static String erased(PsiType type) {
    type = TypeConversionUtil.erasure(type);
    if (type instanceof PsiArrayType array) return erased(array.getComponentType()) + "[]";
    if (type instanceof PsiClassType cls && cls.resolve() != null) return ClassUtil.getJVMClassName(cls.resolve());
    return type.getCanonicalText();
  }

  @Override public void processQuery(MethodReferencesSearch.SearchParameters query, Processor<? super PsiReference> consumer) {
    PsiMethod target = query.getMethod();
    Project project = target.getProject();
    Store store = project.getService(Store.class);
    if (store.index == null || target.isConstructor() || target.getContainingClass() == null) return;
    String owner = ClassUtil.getJVMClassName(target.getContainingClass());
    String params = Arrays.stream(target.getParameterList().getParameters()).map(p -> erased(p.getType())).collect(Collectors.joining(","));
    String symbol = owner + "#" + target.getName() + "(" + params + ")";
    var verified = new java.util.HashMap<String, PsiFile>();
    try {
      for (var hit : store.index.query(ReleaseIndex.Operation.REFERENCES, symbol)) {
        var row = hit.getAsJsonObject();
        String name = row.get("file").getAsString();
        if (!verified.containsKey(name)) verified.put(name, source(project, store, name));
        PsiFile psi = verified.get(name);
        if (psi == null) continue;
        Document doc = PsiDocumentManager.getInstance(project).getDocument(psi);
        if (doc == null) continue;
        int line = row.get("line").getAsInt() - 1;
        if (line < 0 || line >= doc.getLineCount()) continue;
        int offset = doc.getLineStartOffset(line), end = doc.getLineEndOffset(line);
        int column = row.get("column").getAsInt(), visual = 1;
        while (offset < end && visual < column) {
          visual += doc.getCharsSequence().charAt(offset++) == '\t' ? 8 - (visual - 1) % 8 : 1;
        }
        PsiReference ref = visual == column && offset < end ? psi.findReferenceAt(offset) : null;
        if (ref != null && ref.isReferenceTo(target) && PsiSearchScopeUtil.isInScope(query.getEffectiveSearchScope(), ref.getElement())) {
          hits.incrementAndGet();
          if (!consumer.process(ref)) return;
        }
      }
    } catch (IOException e) {
      Logger.getInstance(PortableSearch.class).debug("Rote coverage unavailable", e);
    }
  }

  private static PsiFile source(Project project, Store store, String name) throws IOException {
    String digest = store.index.sourceDigest(name);
    Path path = store.sources.resolve(name).normalize();
    if (digest == null || !path.startsWith(store.sources)) return null;
    VirtualFile vf = LocalFileSystem.getInstance().findFileByNioFile(path);
    if (vf == null || FileDocumentManager.getInstance().isFileModified(vf)) return null;
    try {
      if (!digest.equals(HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(vf.contentsToByteArray())))) return null;
    } catch (NoSuchAlgorithmException impossible) { throw new AssertionError(impossible); }
    return PsiManager.getInstance(project).findFile(vf);
  }
}
