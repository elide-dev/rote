import java.lang.classfile.ClassFile;
import java.lang.classfile.instruction.InvokeInstruction;
import java.lang.classfile.instruction.LineNumber;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Collections;

/** Independent test oracle for direct calls emitted by javac. Arguments are mx class directories. */
public class ResolveTypeOracle {
    public static void main(String[] args) throws Exception {
        var calls = new ArrayList<String>();
        for (String dir : args) {
            try (var files = Files.walk(Path.of(dir))) {
                for (Path file : files.filter(p -> p.toString().endsWith(".class")).toList()) {
                    var model = ClassFile.of().parse(file);
                    for (var method : model.methods()) {
                        if (method.code().isEmpty()) continue;
                        int line = -1;
                        for (var element : method.code().get()) {
                            if (element instanceof LineNumber number) line = number.line();
                            if (element instanceof InvokeInstruction call
                                    && call.owner().asInternalName().equals("com/oracle/truffle/compiler/TruffleCompilerRuntime")
                                    && call.name().equalsString("resolveType")) {
                                calls.add(model.thisClass().asInternalName() + "\t" + method.methodName().stringValue()
                                        + "\t" + line + "\t" + call.type().stringValue());
                            }
                        }
                    }
                }
            }
        }
        Collections.sort(calls);
        calls.forEach(System.out::println);
    }
}
