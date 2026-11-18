package rote.pilot.navigation;

import com.google.gson.JsonObject;
import java.io.File;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import rote.jvm.ReleaseIndex;

/** Replays two unsaved edits against immutable, verified snapshots in one reader process. */
public final class NavigationDemo {
  private record Site(String file, int line, int column) {
    @Override public String toString() {
      return file + ":" + line + ":" + column;
    }
  }

  // These independent source positions are the expected answers for each pinned example.
  private record Fixture(String provider, int intDeclaration, int longDeclaration, List<Site> calls) {}

  private static Fixture sdk() {
    String caller = "org/graalvm/nativeimage/UnmanagedMemory.java";
    return new Fixture("org/graalvm/word/WordFactory.java", 124, 91, List.of(
        new Site(caller, 87, 35), new Site(caller, 115, 35),
        new Site("org/graalvm/nativeimage/c/struct/SizeOf.java", 77, 28)));
  }

  public static void main(String[] args) throws Exception {
    var options = new ArrayList<>(Arrays.asList(args).subList(2, args.length));
    int output = options.indexOf("--output");
    Path keep = null;
    if (output >= 0) {
      if (output + 1 == options.size()) throw new IllegalArgumentException("--output requires a new directory");
      options.remove(output);
      Path cwd = Path.of(System.getenv().getOrDefault("BUILD_WORKING_DIRECTORY", ""));
      keep = cwd.resolve(options.remove(output)).toAbsolutePath();
    }
    Fixture fixture;
    Map<String, String> library;
    Map<String, String> application;
    if (options.isEmpty()) {
      String caller = "example/Memory.java";
      fixture = new Fixture("example/WordFactory.java", 8, 4,
          List.of(new Site(caller, 5, 24), new Site(caller, 9, 24)));
      library = Map.of(fixture.provider(), Files.readString(Path.of(args[0])));
      application = Map.of(caller, Files.readString(Path.of(args[1])));
    } else if (options.size() == 3 && options.getFirst().equals("--graal-sdk")) {
      fixture = sdk();
      library = readSources(Path.of(options.get(1)));
      application = readSources(Path.of(options.get(2)));
    } else {
      throw new IllegalArgumentException("Run //pilot/navigation:demo or use pilot/navigation/graal.py CHECKOUT");
    }

    if (keep != null) {
      Files.createDirectory(keep);
      System.out.println("Writing snapshots to " + keep);
      replay(keep, fixture, library, application);
      return;
    }
    Path temp = Files.createTempDirectory("rote-navigation-");
    try {
      replay(temp, fixture, library, application);
    } finally {
      try (var files = Files.walk(temp)) {
        for (Path path : files.sorted(Comparator.reverseOrder()).toList()) Files.delete(path);
      }
    }
  }

  private static Map<String, String> readSources(Path directory) throws IOException {
    var sources = new HashMap<String, String>();
    try (var files = Files.walk(directory)) {
      for (var path : files.filter(p -> Files.isRegularFile(p) && p.toString().endsWith(".java")).toList()) {
        sources.put(directory.relativize(path).toString().replace(File.separatorChar, '/'), Files.readString(path));
      }
    }
    return sources;
  }

  private static void replay(Path temp, Fixture fixture, Map<String, String> library,
                             Map<String, String> application) throws Exception {
    var provider = ModuleSnapshot.build(temp.resolve("library"), library, null);
    var caller = ModuleSnapshot.build(temp.resolve("application"), application, provider);
    var first = fixture.calls().getFirst();
    var second = fixture.calls().get(1);
    System.out.printf("Source files: %d library, %d application%n", library.size(), application.size());
    verify("Clean", caller, provider, first, fixture, "int", fixture.intDeclaration(), fixture.calls());

    // Move the declaration down two lines without changing the debug-free binary.
    // Its new index can be paired with the original caller under exactly the same binding.
    var libraryBuffer = new HashMap<>(library);
    String decl = library.get(fixture.provider());
    int begin = lineStart(decl, fixture.intDeclaration());
    libraryBuffer.put(fixture.provider(), decl.substring(0, begin) + "\n\n" + decl.substring(begin));
    var moved = ModuleSnapshot.build(temp.resolve("library-buffer"), libraryBuffer, null);
    if (!provider.index().artifactSha256().equals(moved.index().artifactSha256())) {
      throw new AssertionError("The location-only edit changed the caller's bound dependency");
    }
    verify("Declaration moved", caller, moved, first, fixture, "int", fixture.intDeclaration() + 2, fixture.calls());

    // Keep the method name under the same cursor but switch the selected overload.
    var callerBuffer = new HashMap<>(application);
    String text = application.get(first.file());
    int name = lineStart(text, first.line()) + first.column() - 1;
    String before = "unsigned(size)";
    if (!text.startsWith(before, name)) throw new AssertionError("Pinned caller changed at " + first);
    callerBuffer.put(first.file(), text.substring(0, name) + "unsigned((long) size)" + text.substring(name + before.length()));
    var edited = ModuleSnapshot.build(temp.resolve("application-buffer"), callerBuffer, moved);
    verify("Call edited", edited, moved, first, fixture, "long", fixture.longDeclaration(), List.of(first));
    verify("Untouched call", edited, moved, second, fixture, "int", fixture.intDeclaration() + 2,
        fixture.calls().subList(1, fixture.calls().size()));

    // Discard the two buffers. Both original snapshots are still open.
    verify("Undo both", caller, provider, first, fixture, "int", fixture.intDeclaration(), fixture.calls());
  }

  private static int lineStart(String text, int line) {
    int start = 0;
    for (int i = 1; i < line; i++) {
      int newline = text.indexOf('\n', start);
      if (newline < 0) throw new IllegalArgumentException("Missing fixture line " + line);
      start = newline + 1;
    }
    return start;
  }

  private static void verify(String step, ModuleSnapshot caller, ModuleSnapshot library, Site cursor,
                             Fixture fixture, String overload, int expectedLine, List<Site> expectedUses)
      throws IOException {
    var answer = ReleaseIndex.navigate(List.of(caller.index(), library.index()), cursor.file(), cursor.line(), cursor.column());
    String owner = fixture.provider().substring(0, fixture.provider().length() - ".java".length()).replace('/', '.');
    String target = owner + "#unsigned(" + overload + ")";
    var span = answer.getAsJsonObject("definition").getAsJsonObject("source").getAsJsonObject("span");
    int line = span.getAsJsonArray("begin").get(0).getAsInt();
    var uses = new ArrayList<Site>();
    for (var element : answer.getAsJsonArray("usages")) {
      JsonObject row = element.getAsJsonObject();
      if (!row.get("unit").getAsString().equals(caller.index().artifactSha256())) {
        throw new AssertionError("Unexpected usage in another module: " + row);
      }
      uses.add(new Site(row.get("file").getAsString(), row.get("line").getAsInt(), row.get("column").getAsInt()));
    }
    if (!answer.get("target").getAsString().equals(target)
        || !answer.get("origin").getAsString().equals(library.index().artifactSha256())
        || !span.get("file").getAsString().equals(fixture.provider()) || line != expectedLine
        || uses.size() != expectedUses.size() || !new HashSet<>(uses).equals(Set.copyOf(expectedUses))) {
      throw new AssertionError("Unexpected navigation result for " + step + " at " + cursor + ": " + answer);
    }
    System.out.printf("%s: %s -> %s at %s:%d (%d %s)%n", step, cursor, target, fixture.provider(), line,
        uses.size(), uses.size() == 1 ? "usage" : "usages");
  }
}
