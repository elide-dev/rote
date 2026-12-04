import com.sun.source.tree.ClassTree;
import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.LineMap;
import com.sun.source.tree.MethodTree;
import com.sun.source.tree.Tree;
import com.sun.source.tree.VariableTree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.SourcePositions;
import com.sun.source.util.Trees;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.zip.ZipEntry;
import java.util.zip.ZipFile;
import javax.tools.JavaCompiler;
import javax.tools.JavaFileObject;
import javax.tools.SimpleJavaFileObject;
import javax.tools.ToolProvider;

/**
 * What javac thinks the range of a declaration is: the reference the language
 * servers' document symbols are scored against (experiment 15).
 *
 * Reads tab-separated lines on stdin: sources jar, entry, declaration path
 * ("pkg.Outer$Inner#member(sig)" or "pkg.Outer$Inner"), hint line (the truth
 * span's first line, 1-based, or 0). Writes one line per query:
 * "OK startLine startCol endLine endCol startColumn endColumn" (lines 1-based;
 * the first column pair 0-based in UTF-16 units of the entry's text, what LSP
 * counts; the second pair javac's LineMap columns, 1-based and tab-expanded,
 * what RoteDoclet and RoteIndex record; end exclusive; javac's SourcePositions
 * of the declaration tree, which start at the modifiers and annotations and
 * exclude the doc comment) or "ERR reason". Public javac API only.
 */
public final class JavacPositions {
    public static void main(String[] args) throws Exception {
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        PrintStream out = new PrintStream(System.out, true, StandardCharsets.UTF_8);
        JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
        String line;
        while ((line = in.readLine()) != null) {
            if (line.isBlank()) continue;
            String[] f = line.split("\t", -1);
            try {
                out.println(one(compiler, f[0], f[1], f[2], f.length > 3 ? Integer.parseInt(f[3]) : 0));
            } catch (Exception e) {
                out.println("ERR " + e.getClass().getSimpleName() + ": " + String.valueOf(e.getMessage()).replace('\n', ' '));
            }
        }
    }

    static String one(JavaCompiler compiler, String jar, String entry, String path, int hint) throws Exception {
        if (!entry.endsWith(".java")) return "ERR not Java source: " + entry;
        String text;
        try (ZipFile z = new ZipFile(jar)) {
            ZipEntry e = z.getEntry(entry);
            if (e == null) return "ERR entry not in jar";
            text = new String(z.getInputStream(e).readAllBytes(), StandardCharsets.UTF_8);
        }
        final String src = text;
        SimpleJavaFileObject fo = new SimpleJavaFileObject(URI.create("string:///" + entry), JavaFileObject.Kind.SOURCE) {
            @Override public CharSequence getCharContent(boolean ignore) { return src; }
        };
        JavacTask task = (JavacTask) compiler.getTask(null, null, d -> {}, List.of("-proc:none"), null, List.of(fo));
        CompilationUnitTree cu = task.parse().iterator().next();
        SourcePositions pos = Trees.instance(task).getSourcePositions();
        String cls = path.contains("#") ? path.substring(0, path.indexOf('#')) : path;
        String member = path.contains("#") ? path.substring(path.indexOf('#') + 1) : null;
        String simple = cls.substring(cls.lastIndexOf('.') + 1);
        String[] chain = simple.split("\\$");
        ClassTree ct = null;
        for (Tree t : cu.getTypeDecls()) {
            if (t instanceof ClassTree c && c.getSimpleName().contentEquals(chain[0])) ct = c;
        }
        for (int i = 1; ct != null && i < chain.length; i++) {
            ClassTree next = null;
            for (Tree t : ct.getMembers()) {
                if (t instanceof ClassTree c && c.getSimpleName().contentEquals(chain[i])) next = c;
            }
            ct = next;
        }
        if (ct == null) return "ERR class " + simple + " not in " + entry;
        Tree target = ct;
        if (member != null) {
            String name = member.contains("(") ? member.substring(0, member.indexOf('(')) : member;
            int arity = member.contains("(") ? arity(member.substring(member.indexOf('(') + 1, member.lastIndexOf(')'))) : -1;
            // A constructor's MethodTree is named <init>, as in the path.
            List<Tree> cands = new ArrayList<>();
            for (Tree t : ct.getMembers()) {
                if (t instanceof MethodTree m && m.getName().contentEquals(name)
                        && (arity < 0 || m.getParameters().size() == arity)) cands.add(t);
                else if (t instanceof VariableTree v && v.getName().contentEquals(name) && arity < 0) cands.add(t);
                else if (t instanceof ClassTree c && c.getSimpleName().contentEquals(name) && arity < 0) cands.add(t);
            }
            if (cands.isEmpty()) return "ERR member " + member + " not in " + simple;
            target = cands.get(0);
            if (cands.size() > 1 && hint > 0) {
                for (Tree t : cands) {
                    if (cu.getLineMap().getLineNumber(pos.getStartPosition(cu, t)) == hint) target = t;
                }
            }
        }
        long start = pos.getStartPosition(cu, target), end = pos.getEndPosition(cu, target);
        if (start < 0 || end < 0) return "ERR no position (" + start + ", " + end + ")";
        LineMap lm = cu.getLineMap();
        return "OK " + lm.getLineNumber(start) + " " + col(src, lm, start) + " "
                + lm.getLineNumber(end) + " " + col(src, lm, end) + " "
                + lm.getColumnNumber(start) + " " + lm.getColumnNumber(end);
    }

    /** 0-based column in UTF-16 units (what LSP counts), not javac's tab-expanded column. */
    static long col(String src, LineMap lm, long p) {
        return p - lm.getStartPosition(lm.getLineNumber(p));
    }

    static int arity(String params) {
        if (params.isBlank()) return 0;
        int depth = 0, n = 1;
        for (char c : params.toCharArray()) {
            if (c == '<') depth++;
            else if (c == '>') depth--;
            else if (c == ',' && depth == 0) n++;
        }
        return n;
    }
}
