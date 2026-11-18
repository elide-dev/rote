package rote17.index;

import com.intellij.ide.impl.ProjectUtil;
import com.intellij.openapi.application.ApplicationManager;
import com.intellij.openapi.application.ApplicationStarter;
import com.intellij.openapi.application.ReadAction;
import com.intellij.openapi.application.WriteAction;
import com.intellij.openapi.command.WriteCommandAction;
import com.intellij.openapi.editor.Document;
import com.intellij.openapi.fileEditor.FileDocumentManager;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.projectRoots.JavaSdk;
import com.intellij.openapi.projectRoots.ProjectJdkTable;
import com.intellij.openapi.projectRoots.Sdk;
import com.intellij.openapi.roots.ProjectRootManager;
import com.intellij.openapi.vfs.LocalFileSystem;
import com.intellij.openapi.vfs.VirtualFile;
import com.intellij.psi.PsiDocumentManager;
import com.intellij.psi.PsiElement;
import com.intellij.psi.PsiJavaFile;
import com.intellij.psi.PsiManager;
import com.intellij.psi.PsiMethod;
import com.intellij.psi.PsiMethodCallExpression;
import com.intellij.psi.PsiReference;
import com.intellij.psi.impl.cache.impl.id.IdIndex;
import com.intellij.psi.impl.cache.impl.id.IdIndexEntry;
import com.intellij.psi.search.GlobalSearchScope;
import com.intellij.psi.search.UsageSearchContext;
import com.intellij.psi.search.searches.MethodReferencesSearch;
import com.intellij.util.indexing.FileBasedIndex;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Objects;
import java.util.concurrent.TimeUnit;

/** Runs the ordinary Java method search and tests the built-in word index in a real IDE. */
public final class Rote17Probe implements ApplicationStarter {
  private static final String GRAAL_CALLS =
      "compiler/src/jdk.graal.compiler/src/jdk/graal/compiler/truffle/AbstractKnownTruffleTypes.java";
  private static final String GRAAL_DECL =
      "truffle/src/com.oracle.truffle.compiler/src/com/oracle/truffle/compiler/TruffleCompilerRuntime.java";

  @Override public int getRequiredModality() { return NOT_IN_EDT; }
  @Override public boolean isHeadless() { return true; }

  @Override public void main(List<String> args) {
    try {
      if (args.size() != 3) throw new IllegalArgumentException("rote17-probe <mode> <project>");
      Path root = Path.of(args.get(2)).toRealPath();
      Project project = ProjectUtil.openOrImport(root, null, true);
      if (project == null) throw new IllegalStateException("Could not open " + root);
      ApplicationManager.getApplication().invokeAndWait(() -> WriteAction.run(() -> {
        ProjectRootManager roots = ProjectRootManager.getInstance(project);
        String name = roots.getProjectSdkName();
        if (name != null && roots.getProjectSdk() == null) {
          Sdk sdk = JavaSdk.getInstance().createJdk(name, System.getProperty("java.home"), false);
          ProjectJdkTable.getInstance().addJdk(sdk);
        }
      }));
      switch (args.get(1)) {
        case "fixture" -> checkFixture(project, root);
        case "fixture-warm", "fixture-native" -> checkWarmFixture(project, root, args.get(1).equals("fixture-warm"));
        case "graal", "graal-native" -> checkGraal(project, root, args.get(1).equals("graal"));
        default -> throw new IllegalArgumentException("Unknown probe " + args.get(1));
      }
      System.out.printf("Rote distinct imported files=%d scanner imports=%d live posting reads=%d%n",
          RoteInfrastructure.importedFiles(), RoteInfrastructure.scannerImports(), RoteInfrastructure.liveReads());
      System.exit(0);
    } catch (Throwable failure) {
      failure.printStackTrace(System.err);
      System.exit(1);
    }
  }

  // A project can be opened before its initial indexing task starts. Check real answers
  // in smart mode until the project is ready, retaining the last mismatch on timeout.
  private static void await(Project project, String name, Runnable checks) throws InterruptedException {
    long deadline = System.nanoTime() + TimeUnit.MINUTES.toNanos(3);
    String lastMismatch = null;
    while (true) {
      String mismatch = ReadAction.nonBlocking(() -> {
        try {
          checks.run();
          return (String) null;
        } catch (AssertionError e) {
          return e.getMessage();
        }
      }).inSmartMode(project).executeSynchronously();
      if (mismatch == null) {
        System.out.println("PASS " + name);
        return;
      }
      if (!mismatch.equals(lastMismatch)) {
        System.out.println("Waiting for " + name + " (" + mismatch + ")");
        lastMismatch = mismatch;
      }
      if (System.nanoTime() >= deadline) throw new AssertionError(name + ": " + mismatch);
      Thread.sleep(250);
    }
  }

  private static void equal(Object actual, Object expected, String operation) {
    if (!Objects.equals(actual, expected))
      throw new AssertionError(operation + " expected " + expected + ", got " + actual);
  }

  private static VirtualFile file(Path root, String relative) {
    VirtualFile file = LocalFileSystem.getInstance().findFileByNioFile(root.resolve(relative));
    if (file == null) throw new AssertionError("VFS has not discovered " + relative);
    return file;
  }

  private static boolean hasWord(Project project, VirtualFile file, String word, short context) {
    boolean[] found = {false};
    FileBasedIndex.getInstance().processValues(IdIndex.NAME, new IdIndexEntry(word, true), file,
        (ignored, value) -> {
          found[0] |= (value & context) != 0;
          return true;
        }, GlobalSearchScope.projectScope(project));
    return found[0];
  }

  private static void checkLiveLookup(Project project, VirtualFile file, String word) {
    long before = RoteInfrastructure.liveReads();
    boolean found = FileBasedIndex.getInstance().getContainingFiles(IdIndex.NAME, new IdIndexEntry(word, true),
        GlobalSearchScope.projectScope(project)).contains(file);
    equal(found, true, "built-in IdIndex lookup for " + word);
    equal(RoteInfrastructure.liveReads() > before, true, "lookup reached Rote");
  }

  private record Sites(List<String> calls, List<String> otherReferences) {}

  private static Sites usages(Project project, Path root, String declaration, String name, int arity) {
    if (!(PsiManager.getInstance(project).findFile(file(root, declaration)) instanceof PsiJavaFile javaFile)
        || javaFile.getClasses().length == 0) throw new AssertionError("Missing PSI for " + declaration);
    for (PsiMethod method : javaFile.getClasses()[0].findMethodsByName(name, false)) {
      if (method.getParameterList().getParametersCount() != arity) continue;
      List<String> calls = new ArrayList<>(), other = new ArrayList<>();
      for (PsiReference reference : MethodReferencesSearch.search(method, GlobalSearchScope.projectScope(project), true)) {
        PsiElement element = reference.getElement();
        VirtualFile host = element.getContainingFile().getVirtualFile();
        Document doc = PsiDocumentManager.getInstance(project).getDocument(element.getContainingFile());
        int line = doc.getLineNumber(element.getTextOffset()) + 1;
        String site = root.relativize(host.toNioPath()) + ":" + line;
        if (element.getParent() instanceof PsiMethodCallExpression call && call.getMethodExpression().equals(element)) {
          calls.add(site);
        } else {
          other.add(site);
        }
      }
      Collections.sort(calls);
      Collections.sort(other);
      return new Sites(calls, other);
    }
    throw new AssertionError("Missing " + name + "/" + arity + " in " + declaration);
  }

  private static void checkFixture(Project project, Path root) throws InterruptedException {
    if (!Files.isRegularFile(root.resolve(".rote17-test-fixture"))) {
      throw new IllegalArgumentException("Saved-edit test requires a disposable generated fixture");
    }
    String decl = "src/demo/Calls.java";
    String caller = "src/demo/Covered.java";
    String uncovered = "src/demo/Uncovered.java";
    await(project, "IdIndex import, local fallback, and exact overloads", () -> {
      VirtualFile covered = file(root, caller);
      VirtualFile stale = file(root, "src/demo/Stale.java");
      equal(RoteInfrastructure.wasImported(covered), true, "covered import");
      equal(RoteInfrastructure.wasImported(file(root, decl)), true, "declaration import");
      equal(RoteInfrastructure.scannerImports() >= 2, true, "scanner supplied covered files");
      equal(RoteInfrastructure.wasImported(stale), false, "stale import");
      equal(RoteInfrastructure.wasImported(file(root, uncovered)), false, "uncovered import");
      checkLiveLookup(project, covered, "beforeRoteEdit");
      equal(hasWord(project, covered, "beforeRoteEdit", UsageSearchContext.IN_CODE), true, "code word");
      equal(hasWord(project, covered, "roteCommentToken", UsageSearchContext.IN_COMMENTS), true, "comment");
      equal(hasWord(project, covered, "roteCommentToken", UsageSearchContext.IN_CODE), false, "comment as code");
      equal(hasWord(project, covered, "roteStringToken", UsageSearchContext.IN_STRINGS), true, "string");
      equal(hasWord(project, stale, "changedBeforeOpen", UsageSearchContext.IN_CODE), true, "stale fallback");
      equal(hasWord(project, stale, "originalRoteToken", UsageSearchContext.IN_CODE), false, "stale posting");
      long beforeSearch = RoteInfrastructure.liveReads();
      equal(usages(project, root, decl, "select", 2), new Sites(List.of(caller + ":7", uncovered + ":5"), List.of()), "two args");
      equal(usages(project, root, decl, "select", 3), new Sites(List.of(caller + ":8"), List.of()), "three args");
      equal(RoteInfrastructure.liveReads() > beforeSearch, true, "Java method search reached Rote");
    });

    ApplicationManager.getApplication().invokeAndWait(() -> {
      Document doc = FileDocumentManager.getInstance().getDocument(file(root, caller));
      WriteCommandAction.runWriteCommandAction(project, () -> doc.setText(doc.getText()
          .replace("beforeRoteEdit", "afterRoteEdit").replace("select(1, 2);", "select(1, 2, 3);")));
      PsiDocumentManager.getInstance(project).commitDocument(doc);
    });
    await(project, "unsaved edit drops old word and updates stock Find Usages", () -> {
      equal(FileDocumentManager.getInstance().isFileModified(file(root, caller)), true, "unsaved buffer");
      checkEditedFixture(project, root);
    });
    ApplicationManager.getApplication().invokeAndWait(() -> {
      FileDocumentManager manager = FileDocumentManager.getInstance();
      manager.saveDocument(manager.getDocument(file(root, caller)));
    });
    await(project, "saved edit drops old word and updates stock Find Usages", () -> checkEditedFixture(project, root));
  }

  private static void checkEditedFixture(Project project, Path root) {
    String caller = "src/demo/Covered.java", decl = "src/demo/Calls.java";
    VirtualFile file = file(root, caller);
    equal(hasWord(project, file, "afterRoteEdit", UsageSearchContext.IN_CODE), true, "new word");
    equal(hasWord(project, file, "beforeRoteEdit", UsageSearchContext.IN_CODE), false, "old word");
    equal(usages(project, root, decl, "select", 2), new Sites(List.of("src/demo/Uncovered.java:5"), List.of()), "two args after edit");
    equal(usages(project, root, decl, "select", 3), new Sites(List.of(caller + ":7", caller + ":8"), List.of()), "three args after edit");
  }

  private static void checkWarmFixture(Project project, Path root, boolean projected) throws InterruptedException {
    await(project, projected ? "warm reopen, snapshot configured" : "warm reopen, Rote disabled", () -> {
      VirtualFile decl = file(root, "src/demo/Calls.java");
      equal(RoteInfrastructure.wasImported(file(root, "src/demo/Covered.java")), false, "edited file import on reopen");
      if (!projected) equal(RoteInfrastructure.importedFiles(), 0L, "imports with Rote disabled");
      if (RoteInfrastructure.wasImported(decl)) checkLiveLookup(project, decl, "select");
      equal(hasWord(project, decl, "select", UsageSearchContext.IN_CODE), true, "unchanged declaration posting");
      checkEditedFixture(project, root);
    });
  }

  private static void checkGraal(Project project, Path root, boolean projected) throws InterruptedException {
    await(project, "Graal " + (projected ? "Rote" : "native") + " IdIndex and both resolveType overloads", () -> {
      equal(RoteInfrastructure.wasImported(file(root, GRAAL_CALLS)), projected, "caller import");
      equal(RoteInfrastructure.wasImported(file(root, GRAAL_DECL)), projected, "declaration import");
      if (projected) checkLiveLookup(project, file(root, GRAAL_CALLS), "resolveType");
      equal(hasWord(project, file(root, GRAAL_CALLS), "resolveType", UsageSearchContext.IN_CODE), true, "resolveType");
      long beforeSearch = RoteInfrastructure.liveReads();
      Sites two = usages(project, root, GRAAL_DECL, "resolveType", 2);
      Sites three = usages(project, root, GRAAL_DECL, "resolveType", 3);
      equal(two.calls(), List.of(GRAAL_CALLS + ":67", GRAAL_CALLS + ":89"), "two-argument callers");
      equal(three.calls(), List.of(GRAAL_CALLS + ":73", GRAAL_DECL + ":300"), "three-argument callers");
      long searchReads = RoteInfrastructure.liveReads() - beforeSearch;
      equal(searchReads > 0, projected, "Java method search reached Rote");
      System.out.println("resolveType/2 " + two);
      System.out.println("resolveType/3 " + three);
      System.out.println("Live posting reads during Java method search=" + searchReads);
    });
  }
}
