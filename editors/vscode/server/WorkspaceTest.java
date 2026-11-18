package rote.workspace;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Comparator;
import java.util.List;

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
      methodReferenceCandidates(root.resolve("method-shapes"));
      unqualifiedMethodCandidates(root.resolve("implicit-receivers"));
    } finally {
      try (var paths = Files.walk(root)) {
        for (var p : paths.sorted(Comparator.reverseOrder()).toList()) Files.delete(p);
      }
    }
  }

  private static void methodReferenceCandidates(Path root) throws Exception {
    Path sources = Files.createDirectories(root.resolve("src/demo"));
    String declaration = "src/demo/Methods.java";
    Files.writeString(
        root.resolve(declaration),
        """
        package demo;
        class Methods {
          <T> void choose(T item) {}
          void choose(int x, int y) {}
          void spread(String... values) {}
        }
        """);
    Path nested = sources.resolve("Nested.java");
    Files.writeString(
        nested,
        """
        package demo;
        class Nested {
          void use(Methods m) {
            m.<java.util.Map<String,Integer>>choose(java.util.Map.of("key", 1));
          }
        }
        """);
    Files.writeString(
        sources.resolve("Binder.java"),
        """
        package demo;
        class Binder {
          java.util.function.Consumer<String> bind(Methods m) { return m::<String>choose; }
        }
        """);
    Path other = sources.resolve("Other.java");
    String two = "package demo; class Other { void use(Methods m) { m.choose(1, 2); } }";
    Files.writeString(other, two);
    Path comment = sources.resolve("Comment.java");
    Files.writeString(comment, "package demo; class Comment { /* choose, spread */ }");
    Files.writeString(
        sources.resolve("Spreads.java"),
        """
        package demo;
        class Spreads {
          void use(Methods m) {
            m.spread();
            m.spread("a", "b", "c");
            m.spread(new String[]{"a", "b"});
          }
        }
        """);

    var workspace = new Workspace(root);
    int first = "  <T> void ".length(), second = "  void ".length();
    var oneArg = workspace.query("references", declaration, 2, first, false);
    check(
        oneArg.complete()
            && oneArg.locations().stream()
                .map(SourceText.Location::file)
                .toList()
                .equals(List.of("src/demo/Binder.java", "src/demo/Nested.java")),
        oneArg.toString());
    check(!workspace.compiled.containsKey(comment), "comment-only candidate was attributed");
    check(!workspace.compiled.containsKey(other), "different-arity call was attributed");
    var twoArgs = workspace.query("references", declaration, 3, second, false);
    check(
        twoArgs.complete()
            && twoArgs.locations().size() == 1
            && twoArgs.locations().getFirst().file().equals("src/demo/Other.java"),
        twoArgs.toString());
    var variadic = workspace.query("references", declaration, 4, second, false);
    check(
        variadic.complete()
            && variadic.locations().stream()
                .map(SourceText.Location::line)
                .toList()
                .equals(List.of(3, 4, 5)),
        variadic.toString());

    String otherFile = "src/demo/Other.java";
    workspace.update("change", otherFile, two.replace("choose(1, 2)", "choose(1)"));
    var edited = workspace.query("references", declaration, 2, first, false);
    check(edited.complete() && edited.locations().size() == 3, edited.toString());
    workspace.update("close", otherFile, null);
    check(
        workspace.query("references", declaration, 2, first, false).equals(oneArg),
        "discarding the changed arity must restore the original callers");
    Files.delete(nested);
    workspace.update("refresh", "src/demo/Nested.java", null);
    var removed = workspace.query("references", declaration, 2, first, false);
    check(
        removed.complete()
            && removed.locations().size() == 1
            && removed.locations().getFirst().file().equals("src/demo/Binder.java"),
        removed.toString());

    String unresolved = two.replace("m.choose(1, 2)", "missing.choose(1, 2, 3)");
    workspace.update("change", otherFile, unresolved);
    var before = workspace.query("references", declaration, 2, first, false);
    check(before.equals(removed), "three arguments cannot call the one-argument overload");
    workspace.query("definition", otherFile, 0, unresolved.indexOf("choose"), false);
    var after = workspace.query("references", declaration, 2, first, false);
    check(after.equals(before), "previous query changed reference completeness: " + after);

    workspace.update("change", otherFile, two.replace("choose(1, 2);", "choose(1, 2, 3)"));
    var malformed = workspace.query("references", declaration, 2, first, false);
    check(!malformed.complete(), "parse failure discarded as a nonmatching arity");
  }

  private static void unqualifiedMethodCandidates(Path root) throws Exception {
    Path sources = Files.createDirectories(root.resolve("src/demo"));
    String declaration = "src/demo/Contract.java";
    Files.writeString(
        root.resolve(declaration),
        """
        package demo;
        interface Contract {
          default void inherited() {}
          static void shared() {}
        }
        """);
    Files.writeString(
        sources.resolve("Impl.java"),
        """
        package demo;
        class Impl implements Contract {
          void direct() { inherited(); }
          class Nested { void lexicalOuter() { inherited(); } }
        }
        class Derived extends Impl { void direct() { inherited(); } }
        """);
    Files.writeString(
        sources.resolve("Anonymous.java"),
        """
        package demo;
        class Anonymous {
          Contract c = new Contract() {
            void use() { inherited(); }
          };
        }
        """);
    Path unrelated = sources.resolve("Unrelated.java");
    Files.writeString(
        unrelated,
        """
        package demo;
        class Unrelated {
          void inherited() {}
          void local() { inherited(); }
        }
        """);
    Files.writeString(
        sources.resolve("StaticUser.java"),
        """
        package demo;
        import static demo.Contract.shared;
        class StaticUser { void use() { shared(); } }
        """);
    var workspace = new Workspace(root);
    var inherited =
        workspace.query("references", declaration, 2, "  default void ".length(), false);
    check(
        inherited.complete()
            && inherited.locations().stream()
                .map(site -> site.file() + ":" + site.line())
                .toList()
                .equals(
                    List.of(
                        "src/demo/Anonymous.java:3",
                        "src/demo/Impl.java:2",
                        "src/demo/Impl.java:3",
                        "src/demo/Impl.java:5")),
        inherited.toString());
    check(
        !workspace.compiled.containsKey(unrelated),
        "unqualified call on an unrelated receiver required attribution");
    var shared = workspace.query("references", declaration, 3, "  static void ".length(), false);
    check(
        shared.locations().stream()
            .anyMatch(site -> site.file().equals("src/demo/StaticUser.java") && site.line() == 2),
        "statically imported call was filtered: " + shared);
  }

  private WorkspaceTest() {}
}
