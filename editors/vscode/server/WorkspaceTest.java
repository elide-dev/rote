package rote.workspace;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Comparator;

/** Exercises real javac attribution, editor coordinates and snapshot replacement. */
public final class WorkspaceTest {
  static final String API =
      "package lib; public class Api { public int first = 1, field = first + 1;\n"
          + "public void call(int value) {}\npublic void call(String value) {}\n}";
  static final String CLIENT =
      "package app;\nimport lib.Api;\nclass Client {\n"
          + "\tvoid use(Api a) { /* 🐾 */ a.call(1); a.call(\"x\"); a.field++; }\n"
          + "\tjava.util.function.IntConsumer binder(Api a) { return a::call; }\n}";

  static void check(boolean ok, String detail) {
    if (!ok) throw new AssertionError(detail);
  }

  public static void main(String[] args) throws Exception {
    Path root = Files.createTempDirectory("rote-workspace-test");
    try {
      Path api = root.resolve("src/lib/Api.java"), client = root.resolve("src/app/Client.java");
      Files.createDirectories(api.getParent());
      Files.createDirectories(client.getParent());
      Files.writeString(api, API);
      Files.writeString(client, CLIENT);
      var w = new Workspace(root);
      int call = CLIENT.lines().toList().get(3).indexOf("call");
      String f = "src/app/Client.java", d = "src/lib/Api.java";
      var definition = w.query("definition", f, 3, call, false);
      check(
          definition.complete()
              && definition.locations().getFirst().file().equals(d)
              && definition.locations().getFirst().line() == 1,
          definition.toString());
      var refs = w.query("references", f, 3, call, true);
      check(refs.complete() && refs.locations().size() == 3, refs.toString());
      check(
          refs.locations().stream()
              .noneMatch(x -> x.file().equals(f) && x.line() == 3 && x.character() != call),
          "different overload leaked into results");
      int field = CLIENT.lines().toList().get(3).indexOf("field");
      check(
          w.query("definition", f, 3, field, false).locations().getFirst().file().equals(d),
          "field declaration");
      check(
          w.query("definition", f, 1, "import lib.".length(), false).locations().getFirst().line()
              == 0,
          "type declaration");

      w.update("change", d, "\r\n" + API);
      check(
          w.query("definition", f, 3, call, false).locations().getFirst().line() == 2,
          "unsaved dependency relocation");
      w.update("change", f, CLIENT.replace("a.call(1)", "a.call(\"s\")"));
      var changed = w.query("references", f, 3, call, false);
      check(
          changed.complete()
              && changed.locations().size() == 2
              && changed.locations().stream().allMatch(x -> x.line() == 3),
          changed.toString());
      w.update("close", f, null);
      w.update("close", d, null);
      check(
          w.query("definition", f, 3, call, false).locations().getFirst().line() == 1,
          "close restores disk");
      // A declaration change in the dependency must re-bind the unchanged caller.
      w.update("change", d, API.replace("int value", "java.lang.Integer value"));
      check(w.query("definition", f, 3, call, false).complete(), "boxing overload did not rebind");
      w.update("change", f, CLIENT.replace("a.call(1)", "a.call(null)"));
      check(!w.query("definition", f, 3, call, false).complete(), "ambiguous overload accepted");
      w.update("close", f, null);
      w.update("change", d, API.replace("int value", "boolean value"));
      check(
          !w.query("definition", f, 3, call, false).complete(),
          "removed overload leaked stale site");
      w.update("close", d, null);
      w.update("change", d, API.replace("class Api", "class Api extends MissingParent"));
      check(
          !w.query("definition", f, 3, call, false).complete(),
          "unknown inherited overload accepted");
      w.update("close", d, null);
      w.update("change", f, CLIENT.replace("a.field++;", "a.field++; missing();"));
      check(
          w.query("references", f, 3, call, false).complete(),
          "unrelated diagnostics obscured resolved calls");
      w.update("close", f, null);
      Path more = client.getParent().resolve("More.java");
      Files.writeString(more, "package app; class More {void run(lib.Api a) {a.call(8);} }");
      w.update("refresh", "src/app/More.java", null);
      check(w.query("references", f, 3, call, false).locations().size() == 3, "new caller missing");
      Files.delete(more);
      w.update("refresh", "src/app/More.java", null);
      check(
          w.query("references", f, 3, call, false).locations().size() == 2,
          "deleted caller retained");
      w.update("change", f, CLIENT.replace("a.call(1)", "a.call(missing)"));
      check(
          !w.query("definition", f, 3, call, false).complete(),
          "erroneous overload recovered as exact");
      Workspace.cancellation.set(() -> true);
      try {
        w.query("references", f, 3, call, false);
        throw new AssertionError("Cancelled query did not yield");
      } catch (java.util.concurrent.CancellationException expected) {
        Workspace.cancellation.remove();
      }
      w.update("close", f, null);
      var project = w.model.project(client);
      var broken =
          new WorkspaceModel.Project(
              project.sourcepath(),
              project.classpath(),
              java.util.List.of("--invalid-analysis-option"));
      w.analyze(broken, java.util.List.of(client));
      var failed = w.query("definition", f, 3, call, false);
      check(
          !failed.complete() && failed.message().contains("--invalid-analysis-option"),
          "a repeated query silently replaced the failed snapshot");
      w.update("refresh", f, null);
      check(w.query("definition", f, 3, call, false).complete(), "workspace refresh did not retry");
    } finally {
      try (var paths = Files.walk(root)) {
        for (var p : paths.sorted(Comparator.reverseOrder()).toList()) Files.delete(p);
      }
    }
  }

  private WorkspaceTest() {}
}
