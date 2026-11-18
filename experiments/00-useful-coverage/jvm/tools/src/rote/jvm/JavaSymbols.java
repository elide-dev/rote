package rote.jvm;

import javax.lang.model.element.TypeElement;
import javax.lang.model.type.ArrayType;
import javax.lang.model.type.DeclaredType;
import javax.lang.model.type.TypeMirror;
import javax.lang.model.util.Elements;
import javax.lang.model.util.Types;

/** Symbol spelling shared by the compiler listener and documentation tool. */
final class JavaSymbols {
    private JavaSymbols() {}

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
}
