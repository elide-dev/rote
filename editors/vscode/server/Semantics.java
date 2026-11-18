package rote.workspace;

import com.sun.source.tree.*;
import com.sun.source.util.*;
import java.io.IOException;
import java.io.Writer;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import javax.lang.model.element.*;
import javax.lang.model.type.*;
import javax.tools.*;

/**
 * Builds source-scoped Rote identities with javac's selected overload and erased parameter types.
 */
final class Semantics {
  record MethodSignature(int parameters, boolean variable, boolean needsOwnerInstance) {}

  record Symbol(Path origin, String key, String kind, String name, MethodSignature method) {}

  record Site(Symbol target, int start, int end, boolean declaration) {}

  record Facts(List<Site> sites, Set<String> unresolved, boolean errors, String failure) {
    Facts(List<Site> sites, Set<String> unresolved, boolean errors) {
      this(sites, unresolved, errors, null);
    }

    static Facts unavailable(String message) {
      return new Facts(List.of(), Set.of(), true, message);
    }
  }

  static boolean sameSurface(SourceText before, SourceText after) throws IOException {
    if (before.value.equals(after.value)) return true;
    String oldHeader = surface(before);
    return oldHeader != null && oldHeader.equals(surface(after));
  }

  private static String surface(SourceText source) throws IOException {
    var javac = ToolProvider.getSystemJavaCompiler();
    var diagnostics = new DiagnosticCollector<JavaFileObject>();
    try (var fm = javac.getStandardFileManager(diagnostics, Locale.ROOT, StandardCharsets.UTF_8)) {
      var task =
          (JavacTask)
              javac.getTask(
                  null, fm, diagnostics, List.of("-proc:none"), null, List.of(new Input(source)));
      var unit = task.parse().iterator().next();
      if (diagnostics.getDiagnostics().stream().anyMatch(d -> d.getKind() == Diagnostic.Kind.ERROR))
        return null;
      var positions = Trees.instance(task).getSourcePositions();
      StringBuilder api = new StringBuilder();
      int[] at = {0};
      new TreeScanner<Void, Void>() {
        @Override
        public Void visitMethod(MethodTree method, Void ignored) {
          if (method.getBody() != null) {
            int start = (int) positions.getStartPosition(unit, method.getBody());
            int end = (int) positions.getEndPosition(unit, method.getBody());
            if (start >= at[0] && end >= start) {
              api.append(source.value, at[0], start).append("{}");
              at[0] = end;
            }
          }
          return null;
        }
      }.scan(unit, null);
      return api.append(source.value, at[0], source.value.length()).toString();
    }
  }

  static final class Input extends SimpleJavaFileObject {
    final SourceText source;

    Input(SourceText source) {
      super(source.file.toUri(), Kind.SOURCE);
      this.source = source;
    }

    @Override
    public CharSequence getCharContent(boolean ignoreEncodingErrors) {
      return source.value;
    }
  }

  static Map<Path, Facts> analyze(
      WorkspaceModel.Project project, List<SourceText> requested, Map<Path, SourceText> dirty)
      throws IOException {
    JavaCompiler javac = ToolProvider.getSystemJavaCompiler();
    if (javac == null) throw new IOException("Rote Java navigation requires a JDK");
    DiagnosticCollector<JavaFileObject> diagnostics = new DiagnosticCollector<>();
    try (var fm = javac.getStandardFileManager(diagnostics, Locale.ROOT, StandardCharsets.UTF_8)) {
      fm.setLocationFromPaths(StandardLocation.SOURCE_PATH, project.sourcepath());
      fm.setLocationFromPaths(StandardLocation.CLASS_PATH, project.classpath());
      List<String> options = new ArrayList<>(project.javacOptions());
      options.addAll(
          List.of(
              "-proc:none",
              "-implicit:none",
              "-Xprefer:source",
              "-Xlint:none",
              "-Xmaxerrs",
              "10000"));
      Map<Path, SourceText> inputs = new LinkedHashMap<>();
      for (var src : requested) inputs.put(src.file, src);
      // Explicit in-memory units shadow peers loaded from disk, including unsaved dependency edits.
      for (var src : dirty.values())
        if (visibleSource(src.file, project.sourcepath(), dirty)) inputs.put(src.file, src);
      JavacTask task =
          (JavacTask)
              javac.getTask(
                  Writer.nullWriter(),
                  fm,
                  diagnostics,
                  options,
                  null,
                  inputs.values().stream().map(Input::new).toList());
      List<CompilationUnitTree> parsed = new ArrayList<>();
      task.parse().forEach(parsed::add);
      Set<URI> syntaxErrors = new HashSet<>();
      for (var d : diagnostics.getDiagnostics())
        if (d.getKind() == Diagnostic.Kind.ERROR && d.getSource() != null)
          syntaxErrors.add(d.getSource().toUri());
      task.analyze();
      Map<Path, Facts> results = new HashMap<>();
      for (var unit : parsed) {
        Path path = Path.of(unit.getSourceFile().toUri());
        SourceText source = inputs.get(path);
        if (source == null) continue;
        List<Diagnostic<? extends JavaFileObject>> errors =
            diagnostics.getDiagnostics().stream()
                .filter(d ->
                    d.getKind() == Diagnostic.Kind.ERROR
                        && d.getSource() != null
                        && d.getSource().toUri().equals(path.toUri()))
                .toList();
        var scanner = new Scanner(task, source, unit, errors);
        scanner.scan(unit, null);
        results.put(
            path,
            new Facts(scanner.sites, scanner.unresolved, syntaxErrors.contains(path.toUri())));
      }
      return results;
    }
  }

  private static boolean visibleSource(Path file, List<Path> roots, Map<Path, SourceText> dirty) {
    for (int i = 0; i < roots.size(); i++) {
      Path root = roots.get(i);
      if (!file.startsWith(root)) continue;
      Path relative = root.relativize(file);
      for (int j = 0; j < i; j++) {
        Path earlier = roots.get(j).resolve(relative);
        if (dirty.containsKey(earlier) || Files.isRegularFile(earlier)) return false;
      }
      return true;
    }
    return false;
  }

  private static final class Scanner extends TreePathScanner<Void, Void> {
    final List<Site> sites = new ArrayList<>();
    final Set<String> unresolved = new HashSet<>();
    final JavacTask task;
    final Trees trees;
    final SourcePositions pos;
    final SourceText source;
    final CompilationUnitTree unit;
    final List<Diagnostic<? extends JavaFileObject>> errors;
    final Map<Element, Symbol> identities = new IdentityHashMap<>();
    final Map<TypeElement, Path> origins = new IdentityHashMap<>();
    final Map<TypeElement, Boolean> hierarchies = new IdentityHashMap<>();

    Scanner(
        JavacTask task,
        SourceText source,
        CompilationUnitTree unit,
        List<Diagnostic<? extends JavaFileObject>> errors) {
      this.task = task;
      this.trees = Trees.instance(task);
      this.pos = trees.getSourcePositions();
      this.source = source;
      this.unit = unit;
      this.errors = errors;
    }

    @Override
    public Void visitClass(ClassTree n, Void p) {
      declare(n, n.getSimpleName().toString(), "type");
      return super.visitClass(n, p);
    }

    @Override
    public Void visitMethod(MethodTree n, Void p) {
      if (n.getReturnType() != null) declare(n, n.getName().toString(), "method");
      return super.visitMethod(n, p);
    }

    @Override
    public Void visitVariable(VariableTree n, Void p) {
      if (getCurrentPath().getParentPath().getLeaf() instanceof ClassTree)
        declare(n, n.getName().toString(), "field");
      return super.visitVariable(n, p);
    }

    @Override
    public Void visitIdentifier(IdentifierTree n, Void p) {
      reference(n, n.getName().toString());
      return null;
    }

    @Override
    public Void visitMemberSelect(MemberSelectTree n, Void p) {
      reference(n, n.getIdentifier().toString());
      return super.visitMemberSelect(n, p);
    }

    @Override
    public Void visitMemberReference(MemberReferenceTree n, Void p) {
      reference(n, n.getName().toString());
      return super.visitMemberReference(n, p);
    }

    void declare(Tree n, String name, String kind) {
      int start = (int) pos.getStartPosition(unit, n), end = (int) pos.getEndPosition(unit, n);
      if (start < 0 || end < start || name.isEmpty()) return;
      if (n instanceof VariableTree field && field.getInitializer() != null) {
        // On comma-separated declarators javac can give every field the type's start offset.
        // Stop before this field's initializer; the last matching name is its own declarator.
        int initializer = (int) pos.getStartPosition(unit, field.getInitializer());
        if (initializer > start) end = initializer;
      }
      int at = source.declarationName(start, end, name, kind);
      if (at >= 0) add(name, at, at + name.length(), true);
    }

    void reference(Tree n, String name) {
      int end = (int) pos.getEndPosition(unit, n), start = end - name.length();
      if (start < 0 || !source.value.startsWith(name, start)) {
        unresolved.add(name);
        return;
      }
      // An identifier's spelling may be present only as part of a Unicode escape in physical
      // source.
      if (n instanceof IdentifierTree && start != pos.getStartPosition(unit, n)) {
        unresolved.add(name);
        return;
      }
      add(name, start, end, false);
    }

    void add(String name, int start, int end, boolean decl) {
      TreePath path = getCurrentPath();
      Element e = trees.getElement(path);
      Tree container = path.getLeaf();
      if (path.getParentPath() != null
          && path.getParentPath().getLeaf() instanceof MethodInvocationTree invocation
          && invocation.getMethodSelect() == container) container = invocation;
      long contextStart = decl ? start : pos.getStartPosition(unit, container);
      long contextEnd = decl ? end : pos.getEndPosition(unit, container);
      if (e == null
          || e.asType().getKind() == TypeKind.ERROR
          || (!decl && e.getKind() == ElementKind.METHOD && !validReceiver(path, container))
          || errors.stream()
              .anyMatch(d -> d.getPosition() >= contextStart && d.getPosition() < contextEnd)) {
        unresolved.add(name);
        return;
      }
      if (!identities.containsKey(e)) identities.put(e, symbol(e));
      Symbol sym = identities.get(e);
      if (sym != null) sites.add(new Site(sym, start, end, decl));
    }

    private boolean validReceiver(TreePath path, Tree call) {
      // In recovery mode javac may select an overload even when an unknown superclass could
      // supply a more specific one. Check the receiver's declared hierarchy before accepting it.
      Tree receiver =
          switch (path.getLeaf()) {
            case MemberSelectTree m -> m.getExpression();
            case MemberReferenceTree m -> m.getQualifierExpression();
            default -> null;
          };
      if (receiver != null) {
        var type = trees.getTypeMirror(new TreePath(path, receiver));
        if (type == null || !validHierarchy(type)) return false;
      } else {
        for (TreePath scope = path; scope != null; scope = scope.getParentPath()) {
          if (!(scope.getLeaf() instanceof ClassTree)) continue;
          Element owner = trees.getElement(scope);
          if (owner instanceof TypeElement type && !validHierarchy(type.asType())) return false;
          break;
        }
      }
      if (call instanceof MethodInvocationTree invocation) {
        for (Tree argument : invocation.getArguments()) {
          var type = trees.getTypeMirror(new TreePath(path.getParentPath(), argument));
          if (type == null || type.getKind() == TypeKind.ERROR) return false;
        }
      }
      return true;
    }

    private boolean validHierarchy(TypeMirror type) {
      if (type.getKind() == TypeKind.ERROR) return false;
      if (!(task.getTypes().erasure(type) instanceof DeclaredType declared)
          || !(declared.asElement() instanceof TypeElement owner)) return true;
      Boolean previous = hierarchies.get(owner);
      if (previous != null) return previous;
      hierarchies.put(owner, false); // Cycles are invalid hierarchies.
      boolean valid =
          validHierarchyOrNone(owner.getSuperclass())
              && owner.getInterfaces().stream().allMatch(this::validHierarchy);
      hierarchies.put(owner, valid);
      return valid;
    }

    private boolean validHierarchyOrNone(TypeMirror type) {
      return type.getKind() == TypeKind.NONE || validHierarchy(type);
    }

    Symbol symbol(Element e) {
      String kind;
      if (e instanceof TypeElement) kind = "type";
      else if (e.getKind() == ElementKind.METHOD) kind = "method";
      else if (e.getKind() == ElementKind.FIELD || e.getKind() == ElementKind.ENUM_CONSTANT)
        kind = "field";
      else return null;
      TypeElement owner =
          e instanceof TypeElement t
              ? t
              : e.getEnclosingElement() instanceof TypeElement t ? t : null;
      if (owner == null) return null;
      for (Element parent = owner;
          parent instanceof TypeElement type;
          parent = type.getEnclosingElement())
        if (type.getNestingKind() == NestingKind.LOCAL
            || type.getNestingKind() == NestingKind.ANONYMOUS) return null;
      String name = e.getSimpleName().toString();
      String key = task.getElements().getBinaryName(owner).toString();
      if (!(e instanceof TypeElement)) key += "#" + name;
      MethodSignature signature = null;
      if (e instanceof ExecutableElement method) {
        List<String> params = new ArrayList<>();
        for (var parameter : method.getParameters()) {
          String erased = erased(parameter.asType());
          if (erased == null) {
            unresolved.add(name);
            return null;
          }
          params.add(erased);
        }
        key += "(" + String.join(",", params) + ")";
        signature =
            new MethodSignature(
                params.size(),
                method.isVarArgs(),
                !method.getModifiers().contains(Modifier.STATIC)
                    && !owner.getQualifiedName().contentEquals("java.lang.Object"));
      }
      TypeElement top = owner;
      while (top.getEnclosingElement() instanceof TypeElement outer) top = outer;
      if (!origins.containsKey(top)) origins.put(top, origin(top));
      Path origin = origins.get(top);
      return origin == null ? null : new Symbol(origin, key, kind, name, signature);
    }

    Path origin(TypeElement top) {
      JavaFileObject file = task.getElements().getFileObjectOf(top);
      if (file != null
          && file.getKind() == JavaFileObject.Kind.SOURCE
          && "file".equals(file.toUri().getScheme()))
        return Path.of(file.toUri()).toAbsolutePath().normalize();
      // Class files are useful for attribution but cannot establish an edited source definition.
      return null;
    }

    String erased(TypeMirror t) {
      TypeMirror x = task.getTypes().erasure(t);
      if (x.getKind() == TypeKind.ERROR) return null;
      if (x instanceof ArrayType arr) {
        var c = erased(arr.getComponentType());
        return c == null ? null : c + "[]";
      }
      if (x instanceof DeclaredType d && d.asElement() instanceof TypeElement tpe)
        return task.getElements().getBinaryName(tpe).toString();
      return x.toString();
    }
  }

  private Semantics() {}
}
