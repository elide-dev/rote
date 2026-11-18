import java.lang.classfile.ClassFile;
import java.lang.constant.ClassDesc;
import java.lang.constant.MethodTypeDesc;
import java.net.URI;
import java.nio.file.FileSystems;
import java.nio.file.Files;
import java.util.Arrays;
import java.util.stream.Collectors;

/** Enumerate binary symbols and their owning module from this runtime's system image. */
public class ImageDeclarations {
    private static String type(ClassDesc cls) {
        if (cls.isArray()) return type(cls.componentType()) + "[]";
        if (cls.isPrimitive()) return cls.displayName();
        return cls.descriptorString().substring(1, cls.descriptorString().length()-1).replace('/', '.');
    }

    private static void emit(String module, byte[] bytes) {
        var model = ClassFile.of().parse(bytes);
        String owner = model.thisClass().asInternalName().replace('/', '.');
        String prefix = module + "\t" + owner;
        System.out.println(prefix);
        for (var field : model.fields()) System.out.println(prefix + "#" + field.fieldName());
        for (var method : model.methods()) {
            MethodTypeDesc desc = method.methodTypeSymbol();
            String params = Arrays.stream(desc.parameterArray()).map(ImageDeclarations::type)
                    .collect(Collectors.joining(","));
            System.out.println(prefix + "#" + method.methodName() + "(" + params + ")");
        }
    }

    public static void main(String[] args) throws Exception {
        if (args.length == 2 && args[0].equals("ct.sym")) {
            int release = Integer.parseInt(args[1]);
            char tag = Character.toUpperCase(Character.forDigit(release, 36));
            var path = java.nio.file.Path.of(System.getProperty("java.home"), "lib/ct.sym");
            try (var zip = new java.util.zip.ZipFile(path.toFile())) {
                for (var entry : zip.stream().toList()) {
                    String[] parts = entry.getName().split("/", 3);
                    if (parts.length != 3 || parts[0].indexOf(tag) < 0 || !parts[2].endsWith(".sig")
                            || parts[2].equals("module-info.sig")) continue;
                    try (var input = zip.getInputStream(entry)) { emit(parts[1], input.readAllBytes()); }
                }
            }
            return;
        }
        if (args.length > 0) {
            try (var jar = new java.util.jar.JarFile(new java.io.File(args[0]), true,
                    java.util.zip.ZipFile.OPEN_READ, Runtime.Version.parse(args[1]))) {
                for (var entry : jar.versionedStream().filter(e -> e.getName().endsWith(".class")).toList()) {
                    if (entry.getName().endsWith("module-info.class")) continue;
                    try (var input = jar.getInputStream(entry)) { emit("jar", input.readAllBytes()); }
                }
            }
            return;
        }
        var modules = FileSystems.getFileSystem(URI.create("jrt:/")).getPath("/modules");
        try (var paths = Files.walk(modules)) {
            for (var path : paths.filter(p -> p.toString().endsWith(".class")).toList()) {
                if (path.getFileName().toString().equals("module-info.class")) continue;
                emit(modules.relativize(path).getName(0).toString(), Files.readAllBytes(path));
            }
        }
    }
}
