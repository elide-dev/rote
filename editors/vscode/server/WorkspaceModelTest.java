package rote.workspace;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import javax.tools.DiagnosticCollector;
import javax.tools.JavaFileObject;
import javax.tools.StandardLocation;
import javax.tools.ToolProvider;

/** Import and source selection on a fresh checkout, with no mx executables or generated IDE model. */
public final class WorkspaceModelTest {
  private static final String WORD = "org/graalvm/word/WordFactory.java";
  private static final String SUITE = """
      suite = {
        'name': 'sdk',
        'projects': {
          'word': {'sourceDirs': ['src']},
          'word9': {'sourceDirs': ['src'], 'multiReleaseJarVersion': '9', 'overlayTarget': 'word'},
          'word21': {'sourceDirs': ['src'], 'multiReleaseJarVersion': '21', 'overlayTarget': 'word'},
          'future': {'sourceDirs': ['src'], 'multiReleaseJarVersion': '99', 'overlayTarget': 'word'},
          'unrelated': {'sourceDirs': ['src']}
        },
        'distributions': {'WORD': {'dependencies': ['word']}}
      }
      """;

  private static Path write(Path root, String path, String content) throws IOException {
    Path target = root.resolve(path);
    Files.createDirectories(target.getParent());
    return Files.writeString(target, content);
  }

  private static void check(boolean ok, Object detail) {
    if (!ok) throw new AssertionError(detail);
  }

  public static void main(String[] args) throws Exception {
    Path root = Files.createTempDirectory("rote-model-test").toRealPath();
    try {
      Path suite = write(root, "sdk/mx.sdk/suite.py", SUITE);
      for (String project : List.of("word", "word9", "word21", "future", "unrelated")) {
        write(root, "sdk/" + project + "/src/" + WORD, """
            package org.graalvm.word;
            public class WordFactory { public static int %s() { return 1; } }
            """.formatted(project));
      }
      write(root, "compiler/mx.compiler/suite.py", """
          suite = {'name': 'compiler', 'projects': {'app': {
            'sourceDirs': ['src'], 'dependencies': ['sdk:WORD'], 'requires': ['jdk.compiler'],
            'requiresConcealed': {'jdk.compiler': ['com.sun.tools.javac.util']}
          }}}
          """);
      Path caller = write(root, "compiler/app/src/demo/Caller.java", """
          package demo;
          public class Caller { int value = org.graalvm.word.WordFactory.word21(); }
          """);
      Path generated = write(root, "compiler/mxbuild/app/src_gen/gen/Generated.java",
          "package gen; public class Generated {}");
      Path bin = Files.createDirectories(root.resolve("compiler/mxbuild/app/bin"));
      Path fallback = write(root, "sample/src/demo/Example.java", "package demo; class Example {}");
      Path visualizer = root.resolve("visualizer/IdealGraphVisualizer");
      makeReactor(visualizer);

      var model = new WorkspaceModel(root);
      var task = model.project(caller);
      var allowed = List.of(root.resolve("compiler/app/src"), generated.getParent().getParent(),
          root.resolve("sdk/word21/src"), root.resolve("sdk/word9/src"), root.resolve("sdk/word/src"));
      check(task.sourcepath().equals(allowed), task.sourcepath());
      check(task.classpath().equals(List.of(bin)), task.classpath());
      check(model.modeled(caller.resolveSibling("New.java")), "new authored file lost its ownership");
      check(model.files().contains(fallback) && !model.modeled(fallback), "unmodeled source inventory");
      check(!model.files().contains(generated), "generated source entered the authored inventory");
      check(model.project(root.resolve("sdk/word/src/" + WORD)).sourcepath().equals(List.of(root.resolve("sdk/word/src"))),
          "base source should see its own definition");
      check(task.javacOptions().contains("--add-exports=jdk.compiler/com.sun.tools.javac.util=ALL-UNNAMED"),
          task.javacOptions());
      check(task.javacOptions().contains("--limit-modules=java.se,jdk.compiler,jdk.unsupported"), task.javacOptions());
      compileCaller(task, caller, root.resolve("classes"));

      Path app = visualizer.resolve("View/src/main/java");
      Path tests = visualizer.resolve("View/src/test/java");
      Path data = visualizer.resolve("Data/src/main/java");
      check(model.project(app.resolve("View.java")).sourcepath().equals(List.of(app)), "test dependency leaked");
      check(model.project(tests.resolve("ViewTest.java")).sourcepath().equals(List.of(tests, app, data)),
          "missing reactor test dependency");
      rejectInvalidMetadata(root, suite);
    } finally {
      try (var paths = Files.walk(root)) {
        for (var path : paths.sorted(Comparator.reverseOrder()).toList()) Files.delete(path);
      }
    }
  }

  private static void compileCaller(WorkspaceModel.Project project, Path caller, Path out) throws IOException {
    var compiler = ToolProvider.getSystemJavaCompiler();
    var diagnostics = new DiagnosticCollector<JavaFileObject>();
    try (var files = compiler.getStandardFileManager(diagnostics, null, null)) {
      files.setLocationFromPaths(StandardLocation.SOURCE_PATH, project.sourcepath());
      files.setLocationFromPaths(StandardLocation.CLASS_PATH, project.classpath());
      files.setLocationFromPaths(StandardLocation.CLASS_OUTPUT, List.of(Files.createDirectory(out)));
      var options = new ArrayList<>(project.javacOptions());
      options.add("-proc:none");
      boolean compiled = compiler.getTask(null, files, diagnostics, options, null,
          files.getJavaFileObjects(caller)).call();
      check(compiled, diagnostics.getDiagnostics());
    }
  }

  private static void makeReactor(Path root) throws IOException {
    String coordinates = "<groupId>example</groupId><artifactId>parent</artifactId><version>1</version>";
    write(root, "pom.xml", "<project>" + coordinates + "<modules><module>Data</module><module>View</module></modules></project>");
    String parent = "<parent>" + coordinates + "</parent>";
    write(root, "Data/pom.xml", "<project>" + parent + "<artifactId>Data</artifactId></project>");
    write(root, "View/pom.xml", "<project>" + parent + "<artifactId>View</artifactId>"
        + "<dependencies><dependency><groupId>example</groupId><artifactId>Data</artifactId>"
        + "<version>1</version><scope>test</scope></dependency></dependencies></project>");
    write(root, "Data/src/main/java/Data.java", "class Data {}");
    write(root, "View/src/main/java/View.java", "class View {}");
    write(root, "View/src/test/java/ViewTest.java", "class ViewTest {}");
  }

  private static void rejectInvalidMetadata(Path root, Path suite) throws IOException {
    Path marker = root.resolve("executed");
    String expression = "open(" + "'" + marker.toString().replace("\\", "\\\\").replace("'", "\\'") + "', 'w')";
    for (String bad : List.of("suite = " + expression, SUITE + "\n" + expression,
        "suite = {'name': 'sdk', 'projects': {'p': {'dependencies': 'not-a-list'}}}")) {
      Files.writeString(suite, bad);
      try {
        new WorkspaceModel(root);
        throw new AssertionError("Accepted unsupported suite metadata");
      } catch (IOException expected) {
        check(expected.getMessage().contains(suite.toString()), expected);
      }
      check(!Files.exists(marker), "suite code was executed");
    }
    Files.writeString(suite, SUITE);
    check(!new WorkspaceModel(root).files().isEmpty(), "reimport after fixing suite.py");
  }

  private WorkspaceModelTest() {}
}
