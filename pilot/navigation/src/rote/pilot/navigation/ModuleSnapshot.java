package rote.pilot.navigation;

import java.io.File;
import java.io.IOException;
import java.io.StringWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TreeMap;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;
import javax.tools.StandardLocation;
import javax.tools.ToolProvider;
import rote.jvm.Producer;
import rote.jvm.ReleaseIndex;

/** One compiled module and its verified source facts in the navigation demo. */
record ModuleSnapshot(Path binary, ReleaseIndex index) {
  static ModuleSnapshot build(Path outputDir, Map<String, String> sources, ModuleSnapshot dependency) throws Exception {
    Path work = Files.createDirectories(outputDir.toAbsolutePath());
    Path src = Files.createDirectory(work.resolve("sources"));
    Path classes = Files.createDirectory(work.resolve("classes"));
    List<Path> units = new ArrayList<>();
    for (var source : new TreeMap<>(sources).entrySet()) {
      Path relative = Path.of(source.getKey());
      if (relative.isAbsolute() || !relative.normalize().equals(relative) || relative.startsWith("..")
          || !source.getKey().endsWith(".java")) {
        throw new IOException("Expected a relative Java source path: " + source.getKey());
      }
      Path file = src.resolve(relative);
      Files.createDirectories(file.getParent());
      units.add(Files.writeString(file, source.getValue(), StandardCharsets.UTF_8));
    }
    if (units.isEmpty()) throw new IOException("A module snapshot needs at least one Java source");

    var compiler = ToolProvider.getSystemJavaCompiler();
    if (compiler == null) throw new IOException("Building a module snapshot requires a JDK");
    var diagnostics = new StringWriter();
    List<Path> classpath = dependency == null ? List.of() : List.of(dependency.binary());
    try (var files = compiler.getStandardFileManager(null, Locale.ROOT, StandardCharsets.UTF_8)) {
      files.setLocationFromPaths(StandardLocation.CLASS_PATH, classpath);
      files.setLocationFromPaths(StandardLocation.SOURCE_PATH, List.of());
      files.setLocationFromPaths(StandardLocation.CLASS_OUTPUT, List.of(classes));
      var task = compiler.getTask(diagnostics, files, null, List.of("--release", "21", "-proc:none", "-g:none"),
          null, files.getJavaFileObjectsFromPaths(units));
      if (!task.call()) throw new IOException("Module compilation failed:\n" + diagnostics);
    }

    Path binary = work.resolve("module.jar");
    Path sourceJar = work.resolve("module-sources.jar");
    Path index = work.resolve("module-rote-index.jar");
    archive(classes, binary);
    archive(src, sourceJar);

    Producer.produce(binary, sourceJar, index, classpath);
    return new ModuleSnapshot(binary, ReleaseIndex.open(binary, index));
  }

  private static void archive(Path directory, Path jar) throws IOException {
    try (var entries = Files.walk(directory); var zip = new ZipOutputStream(Files.newOutputStream(jar))) {
      for (Path path : entries.filter(Files::isRegularFile).sorted().toList()) {
        var entry = new ZipEntry(directory.relativize(path).toString().replace(File.separatorChar, '/'));
        entry.setTimeLocal(LocalDateTime.of(2000, 1, 1, 0, 0));
        zip.putNextEntry(entry);
        Files.copy(path, zip);
        zip.closeEntry();
      }
    }
  }
}
