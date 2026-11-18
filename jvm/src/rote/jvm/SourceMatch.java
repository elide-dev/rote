package rote.jvm;

import java.io.IOException;
import java.lang.classfile.ClassFile;
import java.lang.classfile.ClassFileVersion;
import java.lang.classfile.ClassTransform;
import java.lang.classfile.MethodTransform;
import java.lang.classfile.attribute.MethodParametersAttribute;
import java.lang.classfile.attribute.SourceFileAttribute;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.HashSet;
import java.util.jar.JarFile;
import java.util.zip.ZipFile;

/** Evidence that the supplied Java sources account for the selected release's bytecode. */
final class SourceMatch {
  private static final ClassFile CLASSFILE = ClassFile.of(
      ClassFile.ConstantPoolSharingOption.NEW_POOL, ClassFile.DebugElementsOption.DROP_DEBUG,
      ClassFile.LineNumbersOption.DROP_LINE_NUMBERS, ClassFile.StackMapsOption.DROP_STACK_MAPS);
  private static final ClassTransform STRIP_DEBUG = ClassTransform.dropping(e -> e instanceof SourceFileAttribute)
      .andThen(ClassTransform.transformingMethods(MethodTransform.dropping(e -> e instanceof MethodParametersAttribute)));

  // The JVM21 view can contain older bytecode. Compare the class content under the
  // same header version while preserving methods, instructions and symbolic targets.
  private static final ClassTransform COMPARISON = STRIP_DEBUG.andThen((builder, element) -> {
    if (element instanceof ClassFileVersion) builder.withVersion(ClassFile.JAVA_21_VERSION, 0);
    else builder.with(element);
  });

  static boolean matches(Path binary, Path classes) throws IOException {
    var expected = new HashSet<String>();
    try (var jar = new JarFile(binary.toFile(), false, ZipFile.OPEN_READ, Runtime.Version.parse(ReleaseIndex.RELEASE))) {
      for (var entry : jar.versionedStream().filter(e -> e.getName().endsWith(".class")).toList()) {
        String name = entry.getName();
        // javac source-reference and declaration rows cover ordinary types. JPMS
        // exports come directly from the selected binary descriptor in ClassFacts.
        if (name.equals("module-info.class")) continue;
        expected.add(name);
        Path rebuilt = classes.resolve(name);
        if (!Files.isRegularFile(rebuilt)) return false;
        byte[] original = Archives.bytes(jar, entry);
        if (!Arrays.equals(normalized(original), normalized(Files.readAllBytes(rebuilt)))) return false;
      }
    }
    try (var walk = Files.walk(classes)) {
      return walk.filter(p -> p.toString().endsWith(".class") && !p.getFileName().toString().equals("module-info.class"))
          .allMatch(p -> expected.contains(classes.relativize(p).toString().replace(java.io.File.separatorChar, '/')));
    }
  }

  private static byte[] normalized(byte[] bytes) {
    return CLASSFILE.transformClass(CLASSFILE.parse(bytes), COMPARISON);
  }

  private SourceMatch() {}
}
