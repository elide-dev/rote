package rote.workspace;

import com.google.gson.Gson;
import com.google.gson.JsonParseException;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileVisitResult;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.SimpleFileVisitor;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Authored workspace inventory and the source/class path for one attributed compiler request. */
final class WorkspaceModel {
  record Project(List<Path> sourcepath, List<Path> classpath, List<String> javacOptions) {}

  private record Description(List<String> roots, List<String> sources, List<String> binaries,
                             List<String> options) {}

  private static final Set<String> OUTPUTS = Set.of(
      ".git", ".hg", ".gradle", ".idea", "mxbuild", "node_modules", "target", "build", "out");
  private final Path workspace;
  private final Map<Path, Project> owners = new HashMap<>();
  private final List<Path> files;

  WorkspaceModel(Path workspace) throws IOException {
    this.workspace = workspace.toAbsolutePath().normalize();
    if (!Files.isDirectory(this.workspace)) throw new IOException("Missing workspace: " + workspace);
    boolean mx;
    try (var children = Files.list(this.workspace)) {
      mx = children.anyMatch(dir -> Files.isRegularFile(dir.resolve("mx." + dir.getFileName()).resolve("suite.py")));
    }
    if (mx) readMxProjects();
    files = inventory();
  }

  List<Path> files() { return files; }

  /** Whether a source inherits a declared mx or local IGV reactor project model. */
  boolean modeled(Path absoluteFile) { return owner(absoluteFile) != null; }

  private Project owner(Path absoluteFile) {
    Path file = absoluteFile.toAbsolutePath().normalize();
    for (Path dir = file.getParent(); dir != null && dir.startsWith(workspace); dir = dir.getParent()) {
      Project owner = owners.get(dir);
      if (owner != null) return owner;
    }
    return null;
  }

  Project project(Path absoluteFile) {
    Project declared = owner(absoluteFile);
    if (declared != null) return declared;
    Path file = absoluteFile.toAbsolutePath().normalize();
    // A Maven-shaped sample outside the mx graph can use its own conventional source root.
    for (Path dir = file.getParent(); dir != null && dir.startsWith(workspace); dir = dir.getParent()) {
      if (dir.endsWith("src/main/java")) return new Project(List.of(dir), List.of(), List.of());
      if (dir.endsWith("src/test/java")) {
        var main = dir.resolve("../../main/java").normalize();
        return new Project(Files.isDirectory(main) ? List.of(dir, main) : List.of(dir), List.of(), List.of());
      }
      if (dir.endsWith("src")) return new Project(List.of(dir), List.of(), List.of());
    }
    return new Project(List.of(workspace), List.of(), List.of());
  }

  private void readMxProjects() throws IOException {
    String script;
    try (var input = WorkspaceModel.class.getResourceAsStream("/mx_model.py")) {
      if (input == null) throw new IOException("Missing bundled mx project reader");
      script = new String(input.readAllBytes(), StandardCharsets.UTF_8);
    }
    var builder = new ProcessBuilder("python3", "-I", "-c", script, workspace.toString(),
        String.valueOf(Runtime.version().feature()));
    builder.redirectErrorStream(true);
    var process = builder.start();
    byte[] json = output(process, "read mx suite metadata");
    try {
      for (var desc : new Gson().fromJson(new String(json, StandardCharsets.UTF_8), Description[].class)) {
        var project = new Project(paths(desc.sources), paths(desc.binaries), List.copyOf(desc.options));
        for (Path path : paths(desc.roots)) owners.put(path, project);
      }
    } catch (JsonParseException e) {
      throw new IOException("Invalid mx project model for " + workspace, e);
    }
  }

  private static List<Path> paths(List<String> values) {
    return values.stream().map(Path::of).toList();
  }

  private List<Path> inventory() throws IOException {
    if (Files.exists(workspace.resolve(".git"))) {
      var builder = new ProcessBuilder("git", "-C", workspace.toString(), "ls-files", "-z",
          "--cached", "--others", "--exclude-standard", "--", "*.java");
      var bytes = output(builder.redirectError(ProcessBuilder.Redirect.INHERIT).start(), "list workspace sources");
      var result = new ArrayList<Path>();
      for (var name : new String(bytes, StandardCharsets.UTF_8).split("\\x00")) {
        if (name.isEmpty()) continue;
        Path file = workspace.resolve(name).normalize();
        if (file.startsWith(workspace) && Files.isRegularFile(file)) result.add(file);
      }
      return result.stream().distinct().sorted().toList();
    }
    var result = new ArrayList<Path>();
    Files.walkFileTree(workspace, new SimpleFileVisitor<>() {
      @Override public FileVisitResult preVisitDirectory(Path dir, BasicFileAttributes attrs) {
        String name = dir.getFileName().toString();
        return !dir.equals(workspace) && (OUTPUTS.contains(name) || name.startsWith("bazel-"))
            ? FileVisitResult.SKIP_SUBTREE : FileVisitResult.CONTINUE;
      }
      @Override public FileVisitResult visitFile(Path file, BasicFileAttributes attrs) {
        if (attrs.isRegularFile() && file.toString().endsWith(".java")) result.add(file);
        return FileVisitResult.CONTINUE;
      }
    });
    result.sort(Comparator.naturalOrder());
    return List.copyOf(result);
  }

  private static byte[] output(Process process, String action) throws IOException {
    try (var in = process.getInputStream()) {
      byte[] bytes = in.readAllBytes();
      int status = process.waitFor();
      if (status != 0) {
        String detail = new String(bytes, 0, Math.min(2048, bytes.length), StandardCharsets.UTF_8).strip();
        throw new IOException("Could not " + action + " (exit " + status + ")" + (detail.isEmpty() ? "" : ": " + detail));
      }
      return bytes;
    } catch (InterruptedException e) {
      process.destroyForcibly();
      Thread.currentThread().interrupt();
      throw new IOException("Interrupted trying to " + action, e);
    }
  }
}
