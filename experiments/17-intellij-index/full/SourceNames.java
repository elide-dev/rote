import com.sun.source.tree.*;
import com.sun.source.util.*;
import com.sun.tools.javac.tree.JCTree;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import javax.tools.ToolProvider;

/** Recover declaration-name tokens from javac's preferred diagnostic positions on the pinned sources. */
public class SourceNames {
    public static void main(String[] args) throws Exception {
        var compiler = ToolProvider.getSystemJavaCompiler();
        var paths = Files.readAllLines(Path.of(args[0]));
        try (var files = compiler.getStandardFileManager(null, null, java.nio.charset.StandardCharsets.UTF_8)) {
            for (int i = 0; i < paths.size(); i += 100) {
                var batch = paths.subList(i, Math.min(paths.size(), i + 100));
                JavacTask task = (JavacTask) compiler.getTask(null, files, null, List.of("-proc:none"), null,
                        files.getJavaFileObjectsFromStrings(batch));
                var positions = Trees.instance(task).getSourcePositions();
                for (var cu : task.parse()) {
                    var file = Path.of(cu.getSourceFile().toUri());
                    var content = cu.getSourceFile().getCharContent(true);
                    var lines = cu.getLineMap();
                    var docs = DocTrees.instance(task);
                    new TreePathScanner<Void, Void>() {
                        void token(Tree node, String name) {
                            long start = positions.getStartPosition(cu, node);
                            int pos = ((JCTree) node).getPreferredPosition();
                            if (start < 0 || pos < 0 || name.isEmpty() || pos + name.length() > content.length()) return;
                            if (!name.contentEquals(content.subSequence(pos, pos + name.length()))) return;
                            if (pos + name.length() < content.length() && Character.isJavaIdentifierPart(content.charAt(pos + name.length()))) return;
                            String comment = docs.getDocComment(getCurrentPath());
                            String encoded = comment == null ? "" : java.util.Base64.getEncoder().encodeToString(
                                    comment.getBytes(java.nio.charset.StandardCharsets.UTF_8));
                            System.out.println(file + "\t" + lines.getLineNumber(start) + "\t" + lines.getColumnNumber(start)
                                    + "\t" + lines.getLineNumber(pos) + "\t" + lines.getColumnNumber(pos) + "\t" + name + "\t" + encoded);
                        }
                        public Void visitMethod(MethodTree tree, Void v) {
                            token(tree, tree.getName().toString());
                            return super.visitMethod(tree, v);
                        }
                        public Void visitClass(ClassTree tree, Void v) {
                            token(tree, tree.getSimpleName().toString());
                            return super.visitClass(tree, v);
                        }
                        public Void visitVariable(VariableTree tree, Void v) {
                            token(tree, tree.getName().toString());
                            return super.visitVariable(tree, v);
                        }
                    }.scan(cu, null);
                }
            }
        }
    }
}
