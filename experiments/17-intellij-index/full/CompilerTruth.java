import com.sun.source.doctree.ReferenceTree;
import com.sun.source.tree.*;
import com.sun.source.util.*;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import javax.lang.model.element.ExecutableElement;
import javax.lang.model.element.TypeElement;
import javax.tools.ToolProvider;

/** Independent javac semantic oracle. Visit explicit calls, member references and documentation links. */
public class CompilerTruth {
    public static void main(String[] args) throws Exception {
        var compiler = ToolProvider.getSystemJavaCompiler();
        var root = Path.of(args[0]);
        var options = Files.readAllLines(Path.of(args[1]));
        var sources = Files.readAllLines(Path.of(args[2]));
        var errors = new javax.tools.DiagnosticCollector<javax.tools.JavaFileObject>();
        try (var files = compiler.getStandardFileManager(errors, null, java.nio.charset.StandardCharsets.UTF_8)) {
            JavacTask task = (JavacTask) compiler.getTask(null, files, errors, options, null,
                    files.getJavaFileObjectsFromStrings(sources));
            var units = new ArrayList<CompilationUnitTree>();
            task.parse().forEach(units::add);
            task.analyze();
            for (var d : errors.getDiagnostics()) if (d.getKind() == javax.tools.Diagnostic.Kind.ERROR)
                throw new IllegalStateException(d.toString());
            var trees = DocTrees.instance(task);
            for (var unit : units) {
                String path = root.relativize(Path.of(unit.getSourceFile().toUri())).toString();
                var positions = trees.getSourcePositions();
                String content = unit.getSourceFile().getCharContent(true).toString();
                new TreePathScanner<Void, Void>() {
                    void emit(javax.lang.model.element.Element element, long start, String role) {
                        if (!(element instanceof ExecutableElement method) || start < 0
                                || !method.getSimpleName().contentEquals("resolveType")) return;
                        var owner = (TypeElement) method.getEnclosingElement();
                        if (!owner.getQualifiedName().contentEquals("com.oracle.truffle.compiler.TruffleCompilerRuntime")) return;
                        var lines = unit.getLineMap();
                        System.out.println(String.join("\t", path, Long.toString(lines.getLineNumber(start)),
                                Long.toString(lines.getColumnNumber(start)), Integer.toString(method.getParameters().size()), role));
                    }
                    public Void visitMethodInvocation(MethodInvocationTree tree, Void v) {
                        long end = positions.getEndPosition(unit, tree.getMethodSelect());
                        emit(trees.getElement(getCurrentPath()), end - "resolveType".length(), "call");
                        return super.visitMethodInvocation(tree, v);
                    }
                    public Void visitMemberReference(MemberReferenceTree tree, Void v) {
                        emit(trees.getElement(getCurrentPath()), positions.getEndPosition(unit, tree) - tree.getName().length(), "member-reference");
                        return super.visitMemberReference(tree, v);
                    }
                    void docs() {
                        var doc = trees.getDocCommentTree(getCurrentPath());
                        if (doc == null) return;
                        new DocTreePathScanner<Void, Void>() {
                            public Void visitReference(ReferenceTree ref, Void v) {
                                if (ref.getSignature().contains("resolveType")) {
                                    long start = positions.getStartPosition(unit, doc, ref);
                                    long end = positions.getEndPosition(unit, doc, ref);
                                    if (start >= 0 && end >= start) {
                                        int offset = content.substring((int) start, (int) end).indexOf("resolveType");
                                        if (offset >= 0) emit(trees.getElement(getCurrentPath()), start + offset, "documentation");
                                    }
                                }
                                return super.visitReference(ref, v);
                            }
                        }.scan(new DocTreePath(getCurrentPath(), doc), null);
                    }
                    public Void visitMethod(MethodTree t, Void v) { docs(); return super.visitMethod(t, v); }
                    public Void visitClass(ClassTree t, Void v) { docs(); return super.visitClass(t, v); }
                    public Void visitVariable(VariableTree t, Void v) { docs(); return super.visitVariable(t, v); }
                }.scan(unit, null);
            }
        }
    }
}
