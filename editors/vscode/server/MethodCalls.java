package rote.workspace;

import com.sun.source.tree.ClassTree;
import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.IdentifierTree;
import com.sun.source.tree.MemberReferenceTree;
import com.sun.source.tree.MemberSelectTree;
import com.sun.source.tree.MethodInvocationTree;
import com.sun.source.tree.Tree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.TreePath;
import com.sun.source.util.TreePathScanner;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.BitSet;
import java.util.List;
import java.util.Locale;
import javax.tools.Diagnostic;
import javax.tools.DiagnosticCollector;
import javax.tools.JavaFileObject;
import javax.tools.ToolProvider;

/**
 * Parse one candidate without resolving any dependencies. Only attribution can identify a caller.
 */
final class MethodCalls extends TreePathScanner<Void, Void> {
  private final String name;
  private final BitSet argumentCounts = new BitSet();
  private final BitSet plainClassCalls = new BitSet();
  private boolean needsAttribution;

  private MethodCalls(String name) {
    this.name = name;
  }

  static MethodCalls parse(SourceText source, String name) throws IOException {
    var calls = new MethodCalls(name);
    var javac = ToolProvider.getSystemJavaCompiler();
    var diagnostics = new DiagnosticCollector<JavaFileObject>();
    try (var fm = javac.getStandardFileManager(diagnostics, Locale.ROOT, StandardCharsets.UTF_8)) {
      JavacTask task =
          (JavacTask)
              javac.getTask(
                  null,
                  fm,
                  diagnostics,
                  List.of("-proc:none"),
                  null,
                  List.of(new Semantics.Input(source)));
      for (CompilationUnitTree unit : task.parse()) calls.scan(unit, null);
      if (diagnostics.getDiagnostics().stream().anyMatch(d -> d.getKind() == Diagnostic.Kind.ERROR))
        calls.needsAttribution = true;
    }
    return calls;
  }

  boolean mightReferTo(Semantics.MethodSignature method, boolean sameFile) {
    return needsAttribution
        || matches(argumentCounts, method)
        || ((sameFile || !method.needsOwnerInstance()) && matches(plainClassCalls, method));
  }

  private static boolean matches(BitSet counts, Semantics.MethodSignature method) {
    return method.variable()
        ? counts.nextSetBit(method.parameters() - 1) >= 0
        : counts.get(method.parameters());
  }

  // A bare call can use an implicit receiver from any enclosing class. If every
  // enclosing class inherits only Object, an instance method declared in another
  // file on any other owner cannot be selected. Keep anonymous and special classes.
  private boolean onlyPlainEnclosingClasses() {
    boolean insideClass = false;
    for (TreePath scope = getCurrentPath(); scope != null; scope = scope.getParentPath()) {
      if (!(scope.getLeaf() instanceof ClassTree type)) continue;
      if (type.getKind() != Tree.Kind.CLASS
          || type.getSimpleName().length() == 0
          || type.getExtendsClause() != null
          || !type.getImplementsClause().isEmpty()) return false;
      insideClass = true;
    }
    return insideClass;
  }

  private void record(Tree selection, CharSequence spelling) {
    if (!name.contentEquals(spelling)) return;
    Tree parent = getCurrentPath().getParentPath().getLeaf();
    if (parent instanceof MethodInvocationTree call && call.getMethodSelect() == selection) {
      var counts =
          selection instanceof IdentifierTree && onlyPlainEnclosingClasses()
              ? plainClassCalls
              : argumentCounts;
      counts.set(call.getArguments().size());
    } else
      needsAttribution = true; // Static imports and other non-call uses have no argument count.
  }

  @Override
  public Void visitIdentifier(IdentifierTree tree, Void p) {
    record(tree, tree.getName());
    return null;
  }

  @Override
  public Void visitMemberSelect(MemberSelectTree tree, Void p) {
    record(tree, tree.getIdentifier());
    return super.visitMemberSelect(tree, p);
  }

  @Override
  public Void visitMemberReference(MemberReferenceTree tree, Void p) {
    if (name.contentEquals(tree.getName())) needsAttribution = true;
    return super.visitMemberReference(tree, p);
  }
}
