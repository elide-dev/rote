import com.sun.source.tree.*;
import com.sun.source.util.*;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import javax.lang.model.element.ExecutableElement;
import javax.lang.model.element.TypeElement;
import javax.lang.model.type.ArrayType;
import javax.lang.model.type.DeclaredType;
import javax.lang.model.type.TypeMirror;
import javax.lang.model.util.Elements;
import javax.tools.ToolProvider;

/** Independent identities for a deterministic sample of explicit Java calls. */
public final class CursorOracle {
    private static String name(TypeMirror type, Elements elements) {
        if (type instanceof ArrayType array) return name(array.getComponentType(), elements) + "[]";
        if (type instanceof DeclaredType declared && declared.asElement() instanceof TypeElement t)
            return elements.getBinaryName(t).toString();
        return type.toString();
    }

    public static void main(String[] args) throws Exception {
        var compiler = ToolProvider.getSystemJavaCompiler();
        var errors = new javax.tools.DiagnosticCollector<javax.tools.JavaFileObject>();
        try (var manager = compiler.getStandardFileManager(errors, null, java.nio.charset.StandardCharsets.UTF_8)) {
            var task = (JavacTask) compiler.getTask(null, manager, errors, Files.readAllLines(Path.of(args[0])),
                    null, manager.getJavaFileObjectsFromStrings(java.util.Arrays.asList(args).subList(1, args.length)));
            var parsed = new java.util.ArrayList<CompilationUnitTree>();
            task.parse().forEach(parsed::add);
            var file = parsed.stream().filter(unit -> Path.of(unit.getSourceFile().toUri()).equals(Path.of(args[1]).toAbsolutePath()))
                    .findFirst().orElseThrow();
            task.analyze();
            for (var diagnostic : errors.getDiagnostics())
                if (diagnostic.getKind() == javax.tools.Diagnostic.Kind.ERROR)
                    throw new IllegalArgumentException(diagnostic.toString());
            var trees = Trees.instance(task);
            var text = file.getSourceFile().getCharContent(true).toString();
            var elements = task.getElements();
            new TreePathScanner<Void, Void>() {
                int count;
                public Void visitMethodInvocation(MethodInvocationTree call, Void unused) {
                    if (count >= 3) return null;
                    var element = trees.getElement(getCurrentPath());
                    if (element instanceof ExecutableElement method && method.getEnclosingElement() instanceof TypeElement owner) {
                        String methodName = method.getSimpleName().toString();
                        long end = trees.getSourcePositions().getEndPosition(file, call.getMethodSelect());
                        long start = end - methodName.length();
                        if (start >= 0 && text.startsWith(methodName, (int) start)) {
                            var params = method.getParameters().stream().map(p -> name(task.getTypes().erasure(p.asType()), elements)).toList();
                            var lines = file.getLineMap();
                            System.out.println(lines.getLineNumber(start) + "\t" + lines.getColumnNumber(start) + "\t"
                                    + elements.getBinaryName(owner) + "#" + methodName + "(" + String.join(",", params) + ")");
                            count++;
                        }
                    }
                    return super.visitMethodInvocation(call, unused);
                }
            }.scan(file, null);
        }
    }
}
