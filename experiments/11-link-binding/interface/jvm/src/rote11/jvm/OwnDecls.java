package rote11.jvm;

import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.LineMap;
import com.sun.source.util.JavacTask;
import com.sun.source.util.Plugin;
import com.sun.source.util.SourcePositions;
import com.sun.source.util.TaskEvent;
import com.sun.source.util.TaskListener;
import com.sun.source.util.TreePath;
import com.sun.source.util.Trees;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.TreeSet;
import javax.lang.model.element.Element;
import javax.lang.model.element.ElementKind;
import javax.lang.model.element.ExecutableElement;
import javax.lang.model.element.TypeElement;
import javax.lang.model.element.VariableElement;
import javax.lang.model.type.ArrayType;
import javax.lang.model.type.DeclaredType;
import javax.lang.model.type.TypeMirror;
import javax.lang.model.util.Elements;
import javax.lang.model.util.Types;

/**
 * javac plugin: the consumer's own declarations, as the compiler attributed
 * them. One row per declared type, constructor, method, field, enum constant
 * and record component of the compiled sources:
 * binary symbol (same scheme as 00's RoteIndex/ClassFacts), kind, file,
 * line:col, modifiers, the erased signature (parameter and return types,
 * field type) and direct supertypes. Signature and supertypes name dependency
 * types, so they only agree with the full baseline when the classpath the
 * compiler saw resolves them identically.
 *
 * Usage: -Xplugin:"OwnDecls out=<file> root=<dir>"
 */
public final class OwnDecls implements Plugin, TaskListener {
    private Trees trees;
    private Elements elements;
    private Types types;
    private Path out;
    private Path root;
    private final Map<String, String> rows = new TreeMap<>();

    @Override
    public String getName() {
        return "OwnDecls";
    }

    @Override
    public void init(JavacTask task, String... args) {
        for (String a : args) {
            if (a.startsWith("out=")) out = Path.of(a.substring(4));
            if (a.startsWith("root=")) root = Path.of(a.substring(5));
        }
        trees = Trees.instance(task);
        elements = task.getElements();
        types = task.getTypes();
        task.addTaskListener(this);
    }

    @Override
    public void finished(TaskEvent e) {
        if (e.getKind() == TaskEvent.Kind.ANALYZE && e.getTypeElement() != null) {
            type(e.getCompilationUnit(), e.getTypeElement());
        } else if (e.getKind() == TaskEvent.Kind.COMPILATION) {
            write();
        }
    }

    private String erased(TypeMirror t) {
        TypeMirror x = types.erasure(t);
        return switch (x.getKind()) {
            case ARRAY -> erased(((ArrayType) x).getComponentType()) + "[]";
            case DECLARED -> elements.getBinaryName((TypeElement) ((DeclaredType) x).asElement()).toString();
            case ERROR -> "?" + x;
            default -> x.toString();
        };
    }

    private String kindOf(Element e) {
        return switch (e.getKind()) {
            case ANNOTATION_TYPE -> "annotation";
            case INTERFACE -> "interface";
            case ENUM -> "enum";
            case RECORD -> "record";
            case CLASS -> "class";
            case CONSTRUCTOR -> "constructor";
            case METHOD -> "method";
            case FIELD -> "field";
            case ENUM_CONSTANT -> "enum_constant";
            case RECORD_COMPONENT -> "record_component";
            default -> e.getKind().name().toLowerCase();
        };
    }

    private void type(CompilationUnitTree cu, TypeElement t) {
        if (trees.getPath(t) == null) return;
        String owner = elements.getBinaryName(t).toString();
        List<String> sup = new ArrayList<>();
        sup.add(erased(t.getSuperclass()));
        for (TypeMirror i : t.getInterfaces()) sup.add(erased(i));
        emit(cu, t, owner, kindOf(t), "extends " + String.join(",", sup));
        for (Element m : t.getEnclosedElements()) {
            if (trees.getPath(m) == null) continue; // implicit members (default ctor, values()) have no source
            if (m instanceof TypeElement nested) {
                type(cu, nested);
                continue;
            }
            String sym;
            String sig;
            if (m instanceof ExecutableElement ex) {
                boolean ctor = m.getKind() == ElementKind.CONSTRUCTOR;
                List<String> ps = new ArrayList<>();
                for (VariableElement p : ex.getParameters()) ps.add(erased(p.asType()));
                sym = owner + "#" + (ctor ? "<init>" : m.getSimpleName()) + "(" + String.join(",", ps) + ")";
                List<String> th = new ArrayList<>();
                for (TypeMirror x : ex.getThrownTypes()) th.add(erased(x));
                sig = "returns " + erased(ex.getReturnType()) + " throws " + String.join(",", th);
            } else {
                sym = owner + "#" + m.getSimpleName();
                sig = "type " + erased(m.asType());
            }
            emit(cu, m, sym, kindOf(m), sig);
        }
    }

    private void emit(CompilationUnitTree cu, Element e, String sym, String kind, String sig) {
        TreePath p = trees.getPath(e);
        SourcePositions pos = trees.getSourcePositions();
        long start = p == null ? -1 : pos.getStartPosition(p.getCompilationUnit(), p.getLeaf());
        CompilationUnitTree unit = p == null ? cu : p.getCompilationUnit();
        LineMap lm = unit.getLineMap();
        Path f = Path.of(unit.getSourceFile().toUri());
        String file = root != null && f.startsWith(root) ? root.relativize(f).toString() : "?" + f.getFileName();
        String at = start < 0 ? "?" : lm.getLineNumber(start) + ":" + lm.getColumnNumber(start);
        TreeSet<String> mods = new TreeSet<>();
        e.getModifiers().forEach(x -> mods.add(x.toString()));
        String key = sym + "|" + kind;
        String row = file + "#" + at + "\t" + String.join(" ", mods) + "\t" + sig;
        int n = 2;
        while (rows.containsKey(key) && !rows.get(key).equals(row)) key = sym + "|" + kind + "#" + n++;
        rows.put(key, row);
    }

    private void write() {
        StringBuilder b = new StringBuilder();
        for (var en : rows.entrySet()) b.append(en.getKey()).append('\t').append(en.getValue()).append('\n');
        try {
            Files.writeString(out, b.toString(), StandardCharsets.UTF_8);
        } catch (IOException ex) {
            throw new UncheckedIOException(ex);
        }
    }
}
