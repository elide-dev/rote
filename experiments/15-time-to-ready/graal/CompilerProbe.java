package rote.workspace;

import com.google.gson.Gson;
import com.sun.source.util.JavacTask;
import com.sun.source.util.Plugin;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import rote.jvm.RoteIndex;

/** Prepare the editor's spelling candidates, then delegate compiler fact extraction to RoteIndex. */
public final class CompilerProbe implements Plugin {
  public static void main(String[] args) throws Exception {
    Path root = Path.of(args[0]).toRealPath();
    Path declaration = root.resolve(args[1]);
    var model = new WorkspaceModel(root);
    var files = new WorkspaceCandidates().find("resolveType", model.files(), Files::readString);
    var groups = new LinkedHashMap<WorkspaceModel.Project, List<String>>();
    for (Path file : files) {
      var project = model.project(file);
      if (model.modeled(file) && project.sourcepath().stream().noneMatch(declaration::startsWith)) {
        continue;
      }
      groups.computeIfAbsent(project, unused -> new ArrayList<>()).add(file.toString());
    }
    var tasks = new ArrayList<>();
    groups.forEach((project, sources) -> tasks.add(Map.of(
        "sources", sources,
        "classpath", project.classpath().stream().map(Path::toString).toList(),
        "options", project.javacOptions())));
    System.out.println(new Gson().toJson(Map.of("spellings", files.size(), "tasks", tasks)));
  }

  @Override
  public String getName() {
    return "RoteGraalCompilerProbe";
  }

  @Override
  public void init(JavacTask task, String... args) {
    boolean nativeImage = "runtime".equals(System.getProperty("org.graalvm.nativeimage.imagecode"));
    boolean expectNative = Boolean.parseBoolean(System.getenv("ROTE_PROBE_NATIVE"));
    if (nativeImage != expectNative) {
      throw new IllegalStateException("Unexpected compiler runtime: " + System.getProperty("java.vm.name"));
    }
    new RoteIndex().init(task, "root=" + System.getenv("ROTE_PROBE_ROOT"), "out=facts.json");
  }
}
