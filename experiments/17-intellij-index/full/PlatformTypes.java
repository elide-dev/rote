import com.sun.source.tree.ClassTree;
import com.sun.source.util.DocTrees;
import com.sun.source.util.JavacTask;
import com.sun.source.util.TreePath;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileSystems;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.zip.ZipFile;
import javax.tools.JavaFileObject;
import javax.tools.SimpleJavaFileObject;
import javax.tools.ToolProvider;

/** Attach top-level source type declarations and docs to matching system-image entries. */
public class PlatformTypes {
    public static void main(String[] args) throws Exception {
        var image = FileSystems.getFileSystem(URI.create("jrt:/"));
        var compiler = ToolProvider.getSystemJavaCompiler();
        boolean platform = args.length == 0;
        Path sources = platform ? Path.of(System.getProperty("java.home"), "lib/src.zip") : Path.of(args[1]);
        try (var binaryJar = platform ? null : new ZipFile(args[0]);
             var archive = new ZipFile(sources.toFile());
             var manager = compiler.getStandardFileManager(null, null, StandardCharsets.UTF_8)) {
            var files = new ArrayList<JavaFileObject>();
            for (var entry : archive.stream().toList()) {
                String name = entry.getName();
                if (!name.endsWith(".java") || name.endsWith("/module-info.java") || name.endsWith("/package-info.java")) continue;
                files.add(new SimpleJavaFileObject(new URI("memory", null, "/" + name, null), JavaFileObject.Kind.SOURCE) {
                    public CharSequence getCharContent(boolean ignore) throws java.io.IOException {
                        try (var stream = archive.getInputStream(entry)) {
                            return new String(stream.readAllBytes(), StandardCharsets.UTF_8);
                        }
                    }
                });
            }
            for (int i = 0; i < files.size(); i += 100) {
                var batch = files.subList(i, Math.min(i + 100, files.size()));
                JavacTask task = (JavacTask) compiler.getTask(null, manager, null, List.of("-proc:none"), null, batch);
                var trees = DocTrees.instance(task);
                for (var unit : task.parse()) {
                    String name = unit.getSourceFile().toUri().getPath().substring(1);
                    for (var item : unit.getTypeDecls()) {
                        if (!(item instanceof ClassTree type)) continue;
                        String symbol = unit.getPackageName() + "." + type.getSimpleName();
                        String module = platform ? name.substring(0, name.indexOf('/')) : "jar";
                        String binary = module + "/" + symbol.replace('.', '/') + ".class";
                        if (platform && !Files.isRegularFile(image.getPath("/modules/" + binary))) continue;
                        if (!platform && binaryJar.getEntry(symbol.replace('.', '/') + ".class") == null) continue;
                        long start = trees.getSourcePositions().getStartPosition(unit, type);
                        var lines = unit.getLineMap();
                        String docs = trees.getDocComment(TreePath.getPath(unit, type));
                        System.out.println(String.join("\t", module, symbol, name,
                                Long.toString(lines.getLineNumber(start)), Long.toString(lines.getColumnNumber(start)),
                                Base64.getEncoder().encodeToString((docs == null ? "" : docs).getBytes(StandardCharsets.UTF_8))));
                    }
                }
            }
        }
    }
}
