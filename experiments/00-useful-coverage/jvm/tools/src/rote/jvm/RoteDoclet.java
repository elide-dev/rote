package rote.jvm;

import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.LineMap;
import com.sun.source.util.DocTrees;
import com.sun.source.util.TreePath;
import java.io.BufferedWriter;
import java.io.IOException;
import java.io.OutputStreamWriter;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import javax.lang.model.SourceVersion;
import javax.lang.model.element.Element;
import javax.lang.model.element.ElementKind;
import javax.lang.model.element.ExecutableElement;
import javax.lang.model.element.Modifier;
import javax.lang.model.element.NestingKind;
import javax.lang.model.element.TypeElement;
import javax.lang.model.element.VariableElement;
import javax.lang.model.type.ArrayType;
import javax.lang.model.type.DeclaredType;
import javax.lang.model.type.TypeMirror;
import javax.lang.model.util.ElementFilter;
import javax.lang.model.util.Elements;
import javax.lang.model.util.Types;
import jdk.javadoc.doclet.Doclet;
import jdk.javadoc.doclet.DocletEnvironment;
import jdk.javadoc.doclet.Reporter;

/**
 * Javadoc doclet: documentation comments and source spans of every documented
 * (public or protected) declaration, keyed exactly like {@link ClassFacts}'s
 * JVM-level declarations so the two can be joined.
 */
public final class RoteDoclet implements Doclet {
    private String out;
    private Path root;

    @Override
    public void init(Locale locale, Reporter reporter) {}

    @Override
    public String getName() {
        return "rote";
    }

    @Override
    public Set<? extends Option> getSupportedOptions() {
        return Set.of(new Opt("-rote-out", v -> out = v), new Opt("-rote-root", v -> root = Path.of(v)));
    }

    @Override
    public SourceVersion getSupportedSourceVersion() {
        return SourceVersion.latest();
    }

    @Override
    public boolean run(DocletEnvironment env) {
        DocTrees trees = env.getDocTrees();
        Elements el = env.getElementUtils();
        Types types = env.getTypeUtils();
        Map<String, Object> facts = new TreeMap<>();
        for (TypeElement te : ElementFilter.typesIn(env.getIncludedElements())) {
            if (te.getNestingKind() == NestingKind.LOCAL || te.getNestingKind() == NestingKind.ANONYMOUS) continue;
            String owner = el.getBinaryName(te).toString();
            emit(facts, owner, kind(te), te, trees, el);
            for (Element m : te.getEnclosedElements()) {
                if (m instanceof TypeElement || !env.isIncluded(m)) continue;
                switch (m.getKind()) {
                    case METHOD, CONSTRUCTOR -> {
                        ExecutableElement ex = (ExecutableElement) m;
                        List<String> ps = new ArrayList<>();
                        boolean ctor = m.getKind() == ElementKind.CONSTRUCTOR;
                        if (ctor && te.getNestingKind() == NestingKind.MEMBER && !te.getModifiers().contains(Modifier.STATIC)
                                && te.getKind() == ElementKind.CLASS
                                && te.getEnclosingElement() instanceof TypeElement outer
                                && outer.getKind() != ElementKind.INTERFACE
                                && outer.getKind() != ElementKind.ANNOTATION_TYPE) {
                            ps.add(el.getBinaryName(outer).toString()); // javac's outer-instance parameter
                        }
                        for (VariableElement p : ex.getParameters()) ps.add(erased(p.asType(), types, el));
                        String name = ctor ? "<init>" : m.getSimpleName().toString();
                        emit(facts, owner + "#" + name + "(" + String.join(",", ps) + ")", ctor ? "constructor" : "method",
                                m, trees, el);
                    }
                    case FIELD -> emit(facts, owner + "#" + m.getSimpleName(), "field", m, trees, el);
                    case ENUM_CONSTANT -> emit(facts, owner + "#" + m.getSimpleName(), "enum_constant", m, trees, el);
                    default -> { }
                }
            }
        }
        try (var w = new BufferedWriter(new OutputStreamWriter(Files.newOutputStream(Path.of(out)), StandardCharsets.UTF_8))) {
            Json.write(w, Map.of("elements", facts));
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        return true;
    }

    static String kind(TypeElement te) {
        return switch (te.getKind()) {
            case ANNOTATION_TYPE -> "annotation";
            case INTERFACE -> "interface";
            case ENUM -> "enum";
            case RECORD -> "record";
            default -> "class";
        };
    }

    static String erased(TypeMirror t, Types types, Elements el) {
        TypeMirror e = types.erasure(t);
        return switch (e.getKind()) {
            case ARRAY -> erased(((ArrayType) e).getComponentType(), types, el) + "[]";
            case DECLARED -> el.getBinaryName((TypeElement) ((DeclaredType) e).asElement()).toString();
            case ERROR -> "?" + e;
            default -> e.toString();
        };
    }

    private void emit(Map<String, Object> facts, String path, String kind, Element e, DocTrees trees, Elements el) {
        Map<String, Object> f = new TreeMap<>();
        f.put("path", path);
        f.put("kind", kind);
        f.put("docs", el.getDocComment(e));
        f.put("deprecated", el.isDeprecated(e));
        f.put("span", span(e, trees));
        String key = path + "|" + kind;
        int n = 2;
        while (facts.containsKey(key)) key = path + "|" + kind + "#" + n++;
        facts.put(key, f);
    }

    private Map<String, Object> span(Element e, DocTrees trees) {
        TreePath p = trees.getPath(e);
        if (p == null) return null;
        CompilationUnitTree cu = p.getCompilationUnit();
        long start = trees.getSourcePositions().getStartPosition(cu, p.getLeaf());
        long end = trees.getSourcePositions().getEndPosition(cu, p.getLeaf());
        if (start < 0) return null;
        LineMap lm = cu.getLineMap();
        Map<String, Object> s = new TreeMap<>();
        s.put("file", relative(cu));
        s.put("begin", List.of(lm.getLineNumber(start), lm.getColumnNumber(start)));
        s.put("end", end < 0 ? null : List.of(lm.getLineNumber(end), lm.getColumnNumber(end)));
        return s;
    }

    private String relative(CompilationUnitTree cu) {
        Path file = Path.of(cu.getSourceFile().toUri());
        return root != null && file.startsWith(root) ? root.relativize(file).toString() : "?" + file.getFileName();
    }

    private record Opt(String name, java.util.function.Consumer<String> sink) implements Option {
        @Override
        public int getArgumentCount() {
            return 1;
        }

        @Override
        public String getDescription() {
            return name;
        }

        @Override
        public Kind getKind() {
            return Kind.STANDARD;
        }

        @Override
        public List<String> getNames() {
            return List.of(name);
        }

        @Override
        public String getParameters() {
            return "value";
        }

        @Override
        public boolean process(String option, List<String> arguments) {
            sink.accept(arguments.get(0));
            return true;
        }
    }
}
