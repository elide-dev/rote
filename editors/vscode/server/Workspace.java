package rote.workspace;

import static rote.workspace.Semantics.*;
import static rote.workspace.SourceText.Location;

import java.io.IOException;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.CancellationException;
import java.util.function.BooleanSupplier;

/**
 * Resident tracked source inventory, unsaved buffers and compiler facts for the current snapshot.
 */
final class Workspace {
  static final ThreadLocal<BooleanSupplier> cancellation =
      ThreadLocal.withInitial(() -> () -> false);

  static void checkCancelled() {
    if (cancellation.get().getAsBoolean())
      throw new CancellationException("Navigation request cancelled");
  }

  record Answer(List<Location> locations, boolean complete, String message) {}

  final Path root;
  final WorkspaceModel model;
  final Set<Path> files;
  final Map<Path, SourceText> dirty = new LinkedHashMap<>();
  final Map<Path, Facts> compiled = new HashMap<>();
  final Map<WorkspaceModel.Project, WorkspaceModel.Project> sourceFallbacks = new HashMap<>();
  final WorkspaceCandidates candidates = new WorkspaceCandidates();
  final Map<Path, Map<String, MethodCalls>> methodCalls = new HashMap<>();
  final Map<Path, SourceText> analyzedSources = new HashMap<>();

  Workspace(Path root) throws IOException {
    this.root = root.toRealPath();
    model = new WorkspaceModel(this.root);
    files = new LinkedHashSet<>(model.files());
  }

  Path path(String relative) {
    Path p = root.resolve(relative).normalize();
    if (Path.of(relative).isAbsolute() || !p.startsWith(root) || !p.toString().endsWith(".java"))
      throw new IllegalArgumentException("Expected a Java file relative to the workspace");
    return p;
  }

  void update(String method, String relative, String text) throws IOException {
    Path p = path(relative);
    if (method.equals("refresh") && dirty.containsKey(p)) return;
    if (method.equals("close") && !dirty.containsKey(p)) return;
    SourceText before = dirty.getOrDefault(p, analyzedSources.get(p));
    if (method.equals("change")) {
      var buffer = dirty.get(p);
      if (buffer != null && buffer.value.equals(text)) return;
      dirty.put(p, new SourceText(p, Objects.requireNonNull(text)));
    } else dirty.remove(p);
    boolean present = dirty.containsKey(p) || Files.isRegularFile(p);
    if (present) files.add(p);
    else files.remove(p);
    analyzedSources.remove(p);
    // Method-body-only edits cannot change overload selection in other Java source files.
    // Keep verified peers hot. Additions, removals and API changes invalidate the closure.
    if (before != null && present && Semantics.sameSurface(before, read(p))) {
      compiled.remove(p);
      compiled.values().removeIf(facts -> facts.failure() != null);
    } else {
      compiled.clear();
      sourceFallbacks.clear();
    }
    candidates.invalidate(p);
    methodCalls.remove(p);
  }

  SourceText read(Path p) throws IOException {
    SourceText text = dirty.get(p);
    if (text == null) text = analyzedSources.get(p);
    if (text == null) text = new SourceText(p, Files.readString(p));
    return text;
  }

  void analyze(WorkspaceModel.Project project, List<Path> paths) {
    checkCancelled();
    WorkspaceModel.Project selected = sourceFallbacks.getOrDefault(project, project);
    try {
      List<SourceText> units = new ArrayList<>();
      for (Path p : paths) {
        var source = read(p);
        analyzedSources.put(p, source);
        units.add(source);
      }
      Map<Path, Facts> facts;
      try {
        facts = Semantics.analyze(selected, units, dirty);
      } catch (IllegalStateException compilerFailure) {
        // javac may assert while entering an annotated declaration from both sources and
        // existing mx class directories. Keep explicit dependency JARs and generated sources.
        if (selected != project || !(compilerFailure.getCause() instanceof AssertionError))
          throw compilerFailure;
        List<Path> libraries =
            project.classpath().stream().filter(p -> !Files.isDirectory(p)).toList();
        if (libraries.size() == project.classpath().size()) throw compilerFailure;
        checkCancelled();
        var fallback =
            new WorkspaceModel.Project(project.sourcepath(), libraries, project.javacOptions());
        facts = Semantics.analyze(fallback, units, dirty);
        sourceFallbacks.put(project, fallback);
        System.err.println(
            "Rote recovered javac attribution for "
                + root.relativize(paths.getFirst())
                + " using project sources without compiled output directories");
      }
      for (var p : paths)
        compiled.put(
            p,
            facts.getOrDefault(
                p, Facts.unavailable("No compilation unit for " + root.relativize(p))));
    } catch (CancellationException cancelled) {
      throw cancelled;
    } catch (IOException | RuntimeException failed) {
      String message = "Could not attribute " + root.relativize(paths.getFirst()) + ": " + failed;
      System.err.println("Rote: " + message);
      for (Path p : paths) compiled.put(p, Facts.unavailable(message));
    }
    checkCancelled();
  }

  Answer query(String method, String relative, int line, int character, boolean includeDeclaration)
      throws IOException {
    checkCancelled();
    Path from = path(relative);
    if (!files.contains(from)) return unsupported("File is outside the Java workspace inventory");
    SourceText source = read(from);
    int cursor = source.offset(line, character);
    if (cursor < 0) return unsupported("Cursor is outside the buffer");
    if (!compiled.containsKey(from)) analyze(model.project(from), List.of(from));
    if (compiled.get(from).failure() != null) return unsupported(compiled.get(from).failure());
    var hits = new LinkedHashSet<Symbol>();
    for (var site : compiled.get(from).sites())
      if (cursor >= site.start() && cursor < site.end()) hits.add(site.target());
    if (hits.size() != 1)
      return unsupported(
          hits.isEmpty()
              ? "No compiler-resolved workspace symbol at this position"
              : "Ambiguous compiler facts at this position");
    Symbol target = hits.iterator().next();
    Path origin = target.origin();
    if (!files.contains(origin))
      return unsupported("The resolved definition is outside the workspace inventory");
    if (!compiled.containsKey(origin)) analyze(model.project(origin), List.of(origin));
    if (compiled.get(origin).failure() != null) return unsupported(compiled.get(origin).failure());
    List<Site> declarations =
        compiled.get(origin).sites().stream()
            .filter(s -> s.declaration() && s.target().equals(target))
            .toList();
    if (declarations.size() != 1)
      return unsupported("A unique source definition could not be verified");
    Site declaration = declarations.getFirst();
    var def = read(origin).location(root, declaration.start(), declaration.end());
    if (method.equals("definition")) return new Answer(List.of(def), true, null);

    var potential =
        candidates.find(
            target.name(),
            files,
            p -> {
              var buffer = dirty.get(p);
              return buffer == null ? Files.readString(p) : buffer.value;
            });
    List<Path> relevant = new ArrayList<>();
    Map<WorkspaceModel.Project, List<Path>> groups = new LinkedHashMap<>();
    for (Path p : potential) {
      WorkspaceModel.Project project = model.project(p);
      if (model.modeled(p)
          && !p.equals(origin)
          && project.sourcepath().stream().noneMatch(origin::startsWith)) continue;
      if (!mightReference(p, target)) continue;
      relevant.add(p);
      if (!compiled.containsKey(p))
        groups.computeIfAbsent(project, ignored -> new ArrayList<>()).add(p);
    }
    for (var entry : groups.entrySet()) {
      List<Path> paths = entry.getValue();
      for (int i = 0; i < paths.size(); i += 24) {
        var batch = paths.subList(i, Math.min(i + 24, paths.size()));
        analyze(entry.getKey(), batch);
      }
    }
    int incomplete = 0;
    Set<Location> locations = new LinkedHashSet<>();
    if (includeDeclaration) locations.add(def);
    for (var p : relevant) {
      checkCancelled();
      var f = compiled.get(p);
      if (f == null) {
        incomplete++;
        continue;
      }
      if (f.unresolved().contains(target.name()) || f.errors()) incomplete++;
      for (var site : f.sites()) {
        if (!site.declaration() && site.target().equals(target))
          locations.add(read(p).location(root, site.start(), site.end()));
      }
    }
    List<Location> sorted =
        locations.stream()
            .sorted(
                Comparator.comparing(Location::file)
                    .thenComparingInt(Location::line)
                    .thenComparingInt(Location::character))
            .toList();
    return new Answer(
        sorted,
        incomplete == 0,
        incomplete == 0
            ? null
            : "Partial references: "
                + incomplete
                + " candidate source file(s) contain unresolved compiler facts");
  }

  private boolean mightReference(Path p, Symbol target) {
    var previous = compiled.get(p);
    if (target.method() == null
        || (previous != null
            && !previous.errors()
            && !previous.unresolved().contains(target.name()))) return true;
    // Check syntax before loading a project's dependency closure for comments,
    // declarations or calls that cannot select this method.
    checkCancelled();
    var names = methodCalls.computeIfAbsent(p, ignored -> new HashMap<>());
    var calls = names.get(target.name());
    if (calls == null) {
      try {
        calls = MethodCalls.parse(read(p), target.name());
      } catch (IOException | IllegalStateException e) {
        // Full attribution handles unreadable files and reports incomplete queries.
        return true;
      }
      names.put(target.name(), calls);
    }
    return calls.mightReferTo(target.method(), p.equals(target.origin()));
  }

  private static Answer unsupported(String message) {
    return new Answer(List.of(), false, message);
  }
}
