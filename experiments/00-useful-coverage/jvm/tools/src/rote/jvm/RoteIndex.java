package rote.jvm;

import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.IdentifierTree;
import com.sun.source.tree.LineMap;
import com.sun.source.tree.MemberReferenceTree;
import com.sun.source.tree.MemberSelectTree;
import com.sun.source.tree.NewClassTree;
import com.sun.source.tree.Tree;
import com.sun.source.tree.TypeParameterTree;
import com.sun.source.tree.VariableTree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.Plugin;
import com.sun.source.util.SourcePositions;
import com.sun.source.util.TaskEvent;
import com.sun.source.util.TaskListener;
import com.sun.source.util.TreePath;
import com.sun.source.util.TreePathScanner;
import com.sun.source.util.Trees;
import java.io.BufferedWriter;
import java.io.IOException;
import java.io.OutputStreamWriter;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import javax.lang.model.element.Element;
import javax.lang.model.element.ElementKind;
import javax.lang.model.element.ExecutableElement;
import javax.lang.model.element.Modifier;
import javax.lang.model.element.NestingKind;
import javax.lang.model.element.TypeElement;
import javax.lang.model.element.VariableElement;
import javax.lang.model.util.Elements;
import javax.lang.model.util.Types;
import javax.tools.JavaFileObject;

/**
 * javac plugin: every compiler-resolved reference occurrence in the compiled
 * sources, with its target symbol (keyed like {@link ClassFacts}) and the file
 * object javac loaded the target's class from. Usage:
 * {@code -Xplugin:"RoteIndex out=<file> root=<dir>"}.
 */
public final class RoteIndex implements Plugin, TaskListener {
    private Trees trees;
    private Elements elements;
    private Types types;
    private Path out;
    private Path root;
    private Map<String, List<Object>> declarations;
    private final Map<String, String> sourceDigests = new TreeMap<>();
    private final Set<CompilationUnitTree> importsDone = new HashSet<>();
    private final List<Object> occurrences = new ArrayList<>();
    private final Map<String, Integer> origins = new TreeMap<>();
    private final List<String> originTable = new ArrayList<>();
    private final Map<Element, String> localDecls = new HashMap<>();
    private int classesAnalyzed;
    private int packageRefs;
    private int staticImportRefs;

    @Override
    public String getName() {
        return "RoteIndex";
    }

    @Override
    public void init(JavacTask task, String... args) {
        for (String a : args) {
            if (a.equals("declarations")) declarations = new TreeMap<>();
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
        if (declarations != null && e.getKind() == TaskEvent.Kind.PARSE) {
            var source = e.getSourceFile();
            Path path = Path.of(source.toUri());
            try {
                byte[] bytes = source.getCharContent(false).toString().getBytes(StandardCharsets.UTF_8);
                String sha = java.util.HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256").digest(bytes));
                sourceDigests.put(root.relativize(path).toString(), sha);
            } catch (IOException failure) {
                throw new UncheckedIOException(failure);
            } catch (java.security.NoSuchAlgorithmException impossible) {
                throw new AssertionError(impossible);
            }
        }
        if (e.getKind() == TaskEvent.Kind.ANALYZE && e.getTypeElement() != null) {
            CompilationUnitTree cu = e.getCompilationUnit();
            Scanner s = new Scanner(cu);
            if (importsDone.add(cu)) {
                s.inImport = true;
                for (Tree imp : cu.getImports()) s.scan(new TreePath(new TreePath(cu), imp), null);
                s.inImport = false;
            }
            TreePath path = trees.getPath(e.getTypeElement());
            if (path != null) s.scan(path, null);
            classesAnalyzed++;
        } else if (e.getKind() == TaskEvent.Kind.COMPILATION) {
            write();
        }
    }

    private void write() {
        Map<String, Object> result = new TreeMap<>();
        result.put("occurrences", occurrences);
        result.put("origins", originTable);
        if (declarations != null) {
            result.put("declarationSites", declarations);
            result.put("sourceDigests", sourceDigests);
        }
        result.put("classes_analyzed", classesAnalyzed);
        result.put("package_references", packageRefs);
        result.put("static_import_references", staticImportRefs);
        try (var w = new BufferedWriter(new OutputStreamWriter(Files.newOutputStream(out), StandardCharsets.UTF_8))) {
            Json.write(w, result);
        } catch (IOException ex) {
            throw new UncheckedIOException(ex);
        }
    }

    private int origin(String o) {
        return origins.computeIfAbsent(o, k -> {
            originTable.add(k);
            return originTable.size() - 1;
        });
    }

    private static boolean isLocalKind(ElementKind k) {
        return switch (k) {
            case LOCAL_VARIABLE, PARAMETER, EXCEPTION_PARAMETER, RESOURCE_VARIABLE, BINDING_VARIABLE, TYPE_PARAMETER -> true;
            default -> false;
        };
    }

    private TypeElement owningType(Element e) {
        Element x = e;
        while (x != null && !(x instanceof TypeElement)) x = x.getEnclosingElement();
        return (TypeElement) x;
    }

    private boolean inLocalType(TypeElement t) {
        for (Element x = t; x instanceof TypeElement te; x = x.getEnclosingElement()) {
            if (te.getNestingKind() == NestingKind.LOCAL || te.getNestingKind() == NestingKind.ANONYMOUS) return true;
        }
        return false;
    }

    /** Symbol key and kind, or null when the target is local to the compiled source. */
    private String[] symbol(Element e) {
        if (e instanceof TypeElement te) {
            if (inLocalType(te)) return null;
            return new String[] {elements.getBinaryName(te).toString(), JavaSymbols.kind(te)};
        }
        TypeElement owner = owningType(e);
        if (owner == null || inLocalType(owner)) return null;
        String o = elements.getBinaryName(owner).toString();
        if (e instanceof ExecutableElement ex) {
            boolean ctor = e.getKind() == ElementKind.CONSTRUCTOR;
            List<String> ps = new ArrayList<>();
            if (ctor && owner.getNestingKind() == NestingKind.MEMBER && !owner.getModifiers().contains(Modifier.STATIC)
                    && owner.getKind() == ElementKind.CLASS
                    && owner.getEnclosingElement() instanceof TypeElement outer
                    && outer.getKind() != ElementKind.INTERFACE && outer.getKind() != ElementKind.ANNOTATION_TYPE) {
                ps.add(elements.getBinaryName(outer).toString());
            }
            for (VariableElement p : ex.getParameters()) ps.add(JavaSymbols.erased(p.asType(), types, elements));
            String name = ctor ? "<init>" : e.getSimpleName().toString();
            return new String[] {o + "#" + name + "(" + String.join(",", ps) + ")", ctor ? "constructor" : "method"};
        }
        if (e.getKind() == ElementKind.FIELD) return new String[] {o + "#" + e.getSimpleName(), "field"};
        if (e.getKind() == ElementKind.ENUM_CONSTANT) return new String[] {o + "#" + e.getSimpleName(), "enum_constant"};
        if (e.getKind() == ElementKind.RECORD_COMPONENT) return new String[] {o + "#" + e.getSimpleName(), "record_component"};
        return new String[] {o + "#" + e.getSimpleName(), e.getKind().name().toLowerCase()};
    }

    private String fileObjectOrigin(Element e) {
        TypeElement t = owningType(e);
        if (t == null) return "builtin";
        while (t.getEnclosingElement() instanceof TypeElement outer) t = outer;
        JavaFileObject fo;
        try {
            fo = elements.getFileObjectOf(t);
        } catch (RuntimeException ex) {
            fo = null;
        }
        if (fo == null) return "builtin";
        String uri = fo.toUri().toString();
        if (fo.getKind() == JavaFileObject.Kind.SOURCE) {
            Path p = Path.of(fo.toUri());
            return root != null && p.startsWith(root) ? "self-source" : "source:" + uri;
        }
        return uri;
    }

    private final class Scanner extends TreePathScanner<Void, Void> {
        private final CompilationUnitTree cu;
        private final SourcePositions pos;
        private final LineMap lines;
        private final String file;
        boolean inImport;

        Scanner(CompilationUnitTree cu) {
            this.cu = cu;
            this.pos = trees.getSourcePositions();
            this.lines = cu.getLineMap();
            Path p = Path.of(cu.getSourceFile().toUri());
            this.file = root != null && p.startsWith(root) ? root.relativize(p).toString() : "?" + p.getFileName();
        }

        private String at(long start) {
            return file + "#" + lines.getLineNumber(start) + ":" + lines.getColumnNumber(start);
        }

        private void record(long start, int len, Element e, String name) {
            if (start < 0) return;
            if (e == null && inImport) {
                staticImportRefs++; // a static import names an overload set, not one element
                return;
            }
            List<Object> occ = new ArrayList<>(7);
            occ.add(file);
            occ.add(lines.getLineNumber(start));
            occ.add(lines.getColumnNumber(start));
            occ.add(len);
            if (e == null || e.getKind() == ElementKind.OTHER || e.asType().getKind() == javax.lang.model.type.TypeKind.ERROR) {
                occ.add("unresolved:" + name);
                occ.add("unresolved");
                occ.add(origin("unresolved"));
            } else if (e.getKind() == ElementKind.PACKAGE || e.getKind() == ElementKind.MODULE) {
                packageRefs++;
                return;
            } else if (isLocalKind(e.getKind())) {
                occ.add("local:" + localDecls.getOrDefault(e, "?" + name));
                occ.add(e.getKind().name().toLowerCase());
                occ.add(origin("self-source"));
            } else {
                String[] sym = symbol(e);
                if (sym == null) {
                    occ.add("local-type:" + localDecls.getOrDefault(e, "?" + name));
                    occ.add(e.getKind().name().toLowerCase());
                    occ.add(origin("self-source"));
                } else {
                    occ.add(sym[0]);
                    occ.add(sym[1]);
                    occ.add(origin(fileObjectOrigin(e)));
                }
            }
            occurrences.add(occ);
        }

        private void declare(Tree t, String name) {
            Element e = trees.getElement(getCurrentPath());
            long start = pos.getStartPosition(cu, t);
            if (e == null || start < 0) return;
            localDecls.putIfAbsent(e, at(start));
            if (declarations != null && !isLocalKind(e.getKind())) {
                String[] key = symbol(e);
                if (key != null) declarations.put(key[0], List.of(file, lines.getLineNumber(start), lines.getColumnNumber(start)));
            }
        }

        @Override
        public Void visitVariable(VariableTree t, Void v) {
            declare(t, t.getName().toString());
            return super.visitVariable(t, v);
        }

        @Override
        public Void visitTypeParameter(TypeParameterTree t, Void v) {
            declare(t, t.getName().toString());
            return super.visitTypeParameter(t, v);
        }

        @Override
        public Void visitClass(com.sun.source.tree.ClassTree t, Void v) {
            declare(t, t.getSimpleName().toString());
            return super.visitClass(t, v);
        }

        @Override
        public Void visitMethod(com.sun.source.tree.MethodTree t, Void v) {
            declare(t, t.getName().toString());
            return super.visitMethod(t, v);
        }

        @Override
        public Void visitIdentifier(IdentifierTree t, Void v) {
            String name = t.getName().toString();
            record(pos.getStartPosition(cu, t), name.length(), trees.getElement(getCurrentPath()), name);
            return super.visitIdentifier(t, v);
        }

        @Override
        public Void visitMemberSelect(MemberSelectTree t, Void v) {
            String name = t.getIdentifier().toString();
            long end = pos.getEndPosition(cu, t);
            if (end >= 0) record(end - name.length(), name.length(), trees.getElement(getCurrentPath()), name);
            return super.visitMemberSelect(t, v);
        }

        @Override
        public Void visitMemberReference(MemberReferenceTree t, Void v) {
            String name = t.getName().toString();
            String shown = name.equals("<init>") ? "new" : name;
            long end = pos.getEndPosition(cu, t);
            if (end >= 0) record(end - shown.length(), shown.length(), trees.getElement(getCurrentPath()), shown);
            return super.visitMemberReference(t, v);
        }

        @Override
        public Void visitNewClass(NewClassTree t, Void v) {
            Tree id = t.getIdentifier();
            long start = pos.getStartPosition(cu, t);
            if (start >= 0) record(start, 3, trees.getElement(getCurrentPath()), "new " + id);
            return super.visitNewClass(t, v);
        }
    }
}
