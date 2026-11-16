package rote.jvm;

import java.io.BufferedWriter;
import java.io.IOException;
import java.io.OutputStreamWriter;
import java.lang.classfile.Annotation;
import java.lang.classfile.AnnotationElement;
import java.lang.classfile.AnnotationValue;
import java.lang.classfile.Attributes;
import java.lang.classfile.ClassFile;
import java.lang.classfile.ClassModel;
import java.lang.classfile.FieldModel;
import java.lang.classfile.MethodModel;
import java.lang.classfile.attribute.InnerClassInfo;
import java.lang.classfile.attribute.ModuleExportInfo;
import java.lang.constant.ClassDesc;
import java.lang.constant.MethodTypeDesc;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.jar.JarFile;
import java.util.jar.Manifest;
import java.util.zip.ZipEntry;
import kotlin.Metadata;
import kotlin.metadata.KmClass;
import kotlin.metadata.KmClassifier;
import kotlin.metadata.KmConstructor;
import kotlin.metadata.KmFunction;
import kotlin.metadata.KmPackage;
import kotlin.metadata.KmProperty;
import kotlin.metadata.KmType;
import kotlin.metadata.KmTypeAlias;
import kotlin.metadata.KmTypeParameter;
import kotlin.metadata.KmTypeProjection;
import kotlin.metadata.KmValueParameter;
import kotlin.metadata.Visibility;
import kotlin.metadata.jvm.JvmExtensionsKt;
import kotlin.metadata.jvm.JvmMetadataUtil;
import kotlin.metadata.jvm.JvmMethodSignature;
import kotlin.metadata.jvm.KotlinClassMetadata;

/**
 * Declarations and exported names of one binary jar, read from its class files.
 *
 * <p>Usage: {@code ClassFacts <jar> <release|-> <out.json>}. The release selects
 * versioned entries of a multi-release jar (highest version not above it); "-"
 * reads base entries only. Classes carrying {@code @kotlin.Metadata} are
 * described at the Kotlin level (kotlin-metadata-jvm); others at the JVM level.
 */
public final class ClassFacts {
    private static final int ACC_PUBLIC = 0x0001, ACC_PROTECTED = 0x0004, ACC_STATIC = 0x0008,
            ACC_FINAL = 0x0010, ACC_BRIDGE = 0x0040, ACC_VARARGS = 0x0080, ACC_INTERFACE = 0x0200,
            ACC_ABSTRACT = 0x0400, ACC_SYNTHETIC = 0x1000, ACC_ANNOTATION = 0x2000, ACC_ENUM = 0x4000;

    record Parsed(String internal, ClassModel model, int flags, String outer, boolean nested,
                  boolean anonymous, Map<String, Object> kotlin) {}

    private final Map<String, Object> declarations = new TreeMap<>();
    private final Map<String, Object> exports = new TreeMap<>();
    private final List<Object> kotlinErrors = new ArrayList<>();

    public static void main(String[] args) throws IOException {
        if (args.length != 3) throw new IllegalArgumentException("usage: ClassFacts <jar> <release|-> <out>");
        Integer release = args[1].equals("-") ? null : Integer.valueOf(args[1]);
        Map<String, Object> out = new ClassFacts().read(Path.of(args[0]), release);
        try (var w = new BufferedWriter(new OutputStreamWriter(Files.newOutputStream(Path.of(args[2])),
                StandardCharsets.UTF_8))) {
            Json.write(w, out);
        }
    }

    Map<String, Object> read(Path jarPath, Integer release) throws IOException {
        Map<String, Object> result = new TreeMap<>();
        Map<String, byte[]> classes = new TreeMap<>();
        boolean multiRelease = false;
        String automaticModule = null;
        TreeSet<Integer> versionsUsed = new TreeSet<>();
        try (JarFile jar = new JarFile(jarPath.toFile())) {
            Manifest mf = jar.getManifest();
            if (mf != null) {
                multiRelease = "true".equalsIgnoreCase(mf.getMainAttributes().getValue("Multi-Release"));
                automaticModule = mf.getMainAttributes().getValue("Automatic-Module-Name");
            }
            Map<String, Integer> chosenVersion = new HashMap<>();
            for (var it = jar.entries(); it.hasMoreElements(); ) {
                ZipEntry e = it.nextElement();
                String name = e.getName();
                if (!name.endsWith(".class") || e.isDirectory()) continue;
                int version = 0;
                String path = name;
                if (name.startsWith("META-INF/versions/")) {
                    if (!multiRelease || release == null) continue;
                    String rest = name.substring("META-INF/versions/".length());
                    int slash = rest.indexOf('/');
                    if (slash < 0) continue;
                    try {
                        version = Integer.parseInt(rest.substring(0, slash));
                    } catch (NumberFormatException ex) {
                        continue;
                    }
                    if (version > release) continue;
                    path = rest.substring(slash + 1);
                } else if (name.startsWith("META-INF/")) {
                    continue;
                }
                Integer prev = chosenVersion.get(path);
                if (prev != null && prev >= version) continue;
                chosenVersion.put(path, version);
                classes.put(path, jar.getInputStream(e).readAllBytes());
            }
            for (int v : chosenVersion.values()) if (v > 0) versionsUsed.add(v);
        }
        result.put("multi_release", multiRelease);
        result.put("versioned_entries_used", new ArrayList<>(versionsUsed));
        result.put("automatic_module_name", automaticModule);

        ClassFile cf = ClassFile.of();
        Map<String, Parsed> parsed = new TreeMap<>();
        Map<String, Object> module = null;
        int kotlinCount = 0;
        for (var e : classes.entrySet()) {
            ClassModel cm = cf.parse(e.getValue());
            String internal = cm.thisClass().asInternalName();
            if (internal.equals("module-info")) {
                var attr = cm.findAttribute(Attributes.module());
                if (attr.isPresent()) {
                    module = new TreeMap<>();
                    module.put("name", attr.get().moduleName().name().stringValue());
                    List<String> exported = new ArrayList<>();
                    for (ModuleExportInfo ex : attr.get().exports()) {
                        if (ex.exportsTo().isEmpty()) {
                            exported.add(ex.exportedPackage().name().stringValue().replace('/', '.'));
                        }
                    }
                    exported.sort(null);
                    module.put("exports", exported);
                }
                continue;
            }
            int flags = cm.flags().flagsMask();
            String outer = null;
            boolean nested = false, anonymous = false;
            var inner = cm.findAttribute(Attributes.innerClasses());
            if (inner.isPresent()) {
                for (InnerClassInfo ic : inner.get().classes()) {
                    if (ic.innerClass().asInternalName().equals(internal)) {
                        nested = true;
                        flags = ic.flagsMask();
                        if (ic.outerClass().isPresent()) outer = ic.outerClass().get().asInternalName();
                        else anonymous = true; // local or anonymous class
                        if (ic.innerName().isEmpty()) anonymous = true;
                    }
                }
            }
            Map<String, Object> kotlin = kotlinMetadata(cm);
            if (kotlin != null) kotlinCount++;
            parsed.put(internal, new Parsed(internal, cm, flags, outer, nested, anonymous, kotlin));
        }
        result.put("module", module);
        result.put("classes", parsed.size());
        result.put("kotlin_classes", kotlinCount);

        TreeSet<String> exportedPackages = null;
        if (module != null) {
            @SuppressWarnings("unchecked")
            List<String> ex = (List<String>) module.get("exports");
            exportedPackages = new TreeSet<>(ex);
        }
        Map<String, Boolean> visible = new HashMap<>();
        for (Parsed p : parsed.values()) {
            boolean vis = isVisible(p, parsed, visible, 0);
            String pkg = packageOf(p.internal);
            boolean exported = vis && (exportedPackages == null || exportedPackages.contains(pkg));
            if (p.kotlin != null) {
                kotlinDeclarations(p, vis, exported);
            } else if (vis) {
                javaDeclarations(p, exported);
            }
        }
        Map<String, Object> jvmNames = new TreeMap<>();
        Map<String, Boolean> jvmVisible = new HashMap<>();
        for (Parsed p : parsed.values()) {
            if (p.kotlin == null || !isJvmVisible(p, parsed, jvmVisible, 0)) continue;
            String pkg = packageOf(p.internal);
            if (exportedPackages != null && !exportedPackages.contains(pkg)) continue;
            jvmNames(p, jvmNames);
        }
        result.put("declarations", declarations);
        result.put("jvm_names", jvmNames);
        result.put("exports", exports);
        result.put("kotlin_metadata_errors", kotlinErrors);
        return result;
    }

    private boolean isVisible(Parsed p, Map<String, Parsed> all, Map<String, Boolean> memo, int depth) {
        Boolean known = memo.get(p.internal);
        if (known != null) return known;
        boolean vis;
        if (p.anonymous || depth > 64) {
            vis = false;
        } else if (p.kotlin != null && p.kotlin.get("visibility") != null) {
            String v = (String) p.kotlin.get("visibility");
            vis = v.equals("PUBLIC") || v.equals("PROTECTED");
            if (p.kotlin.get("kind").equals("synthetic") || p.kotlin.get("kind").equals("multifile-facade")) {
                vis = false;
            }
        } else if (p.kotlin != null) {
            // File facades and multi-file class parts hold top-level declarations.
            // Parts are package-private synthetic classes reached through their
            // public facade, so the JVM flags say nothing about API visibility;
            // each member's Kotlin visibility decides.
            String kind = (String) p.kotlin.get("kind");
            vis = kind.equals("file-facade") || kind.equals("multifile-part");
        } else {
            vis = (p.flags & (ACC_PUBLIC | ACC_PROTECTED)) != 0 && (p.flags & ACC_SYNTHETIC) == 0;
        }
        if (vis && p.nested && p.outer != null) {
            Parsed o = all.get(p.outer);
            vis = o != null && isVisible(o, all, memo, depth + 1);
        }
        memo.put(p.internal, vis);
        return vis;
    }

    // ------------------------------------------------------------ JVM level

    /** JVM-flag visibility (what javac sees), independent of Kotlin metadata. */
    private boolean isJvmVisible(Parsed p, Map<String, Parsed> all, Map<String, Boolean> memo, int depth) {
        Boolean known = memo.get(p.internal);
        if (known != null) return known;
        boolean vis = !p.anonymous && depth <= 64
                && (p.flags & (ACC_PUBLIC | ACC_PROTECTED)) != 0 && (p.flags & ACC_SYNTHETIC) == 0;
        if (vis && p.nested && p.outer != null) {
            Parsed o = all.get(p.outer);
            vis = o != null && isJvmVisible(o, all, memo, depth + 1);
        }
        memo.put(p.internal, vis);
        return vis;
    }

    /**
     * JVM binary names of a Kotlin class's JVM-visible class and members, keyed
     * exactly as javaDeclarations keys Java classes (what javac + RoteIndex name
     * when Java code references the class), each mapped to the Kotlin
     * declaration it implements (or null: e.g. a facade, a $default bridge, a
     * companion field). Kept apart from `declarations`, which name Kotlin
     * classes at the Kotlin level.
     */
    private void jvmNames(Parsed p, Map<String, Object> out) {
        ClassModel cm = p.model;
        String type = binaryName(p.internal);
        String kind = typeKind(p.flags);
        Map<String, String> sigs = kotlinBySignature.getOrDefault(p.internal, Map.of());
        Map<String, Object> c = new TreeMap<>();
        c.put("kotlin", sigs.get("class"));
        c.put("superclass", cm.superclass().map(x -> binaryName(x.asInternalName())).orElse(null));
        List<String> ifaces = new ArrayList<>();
        cm.interfaces().forEach(i -> ifaces.add(binaryName(i.asInternalName())));
        c.put("interfaces", ifaces);
        out.put(type + "|" + kind, c);
        for (MethodModel m : cm.methods()) {
            int f = m.flags().flagsMask();
            if ((f & (ACC_PUBLIC | ACC_PROTECTED)) == 0 || (f & (ACC_SYNTHETIC | ACC_BRIDGE)) != 0) continue;
            String name = m.methodName().stringValue();
            if (name.equals("<clinit>")) continue;
            String mkind = name.equals("<init>") ? "constructor" : "method";
            Map<String, Object> e = new TreeMap<>();
            e.put("kotlin", sigs.get("m:" + name + m.methodType().stringValue()));
            out.putIfAbsent(type + "#" + name + "(" + params(m.methodTypeSymbol()) + ")|" + mkind, e);
        }
        for (FieldModel fm : cm.fields()) {
            int f = fm.flags().flagsMask();
            if ((f & (ACC_PUBLIC | ACC_PROTECTED)) == 0 || (f & ACC_SYNTHETIC) != 0) continue;
            String name = fm.fieldName().stringValue();
            String fkind = (f & ACC_ENUM) != 0 ? "enum_constant" : "field";
            Map<String, Object> e = new TreeMap<>();
            e.put("kotlin", sigs.get("f:" + name));
            out.putIfAbsent(type + "#" + name + "|" + fkind, e);
        }
    }

    private static String binaryName(String internal) {
        return internal.replace('/', '.');
    }

    private static String packageOf(String internal) {
        int i = internal.lastIndexOf('/');
        return i < 0 ? "" : internal.substring(0, i).replace('/', '.');
    }

    /** Export path: package dotted, then '::' between type nesting levels and members. */
    private static String exportPath(String internal) {
        String pkg = packageOf(internal);
        String simple = internal.substring(internal.lastIndexOf('/') + 1).replace("$", "::");
        return pkg.isEmpty() ? simple : pkg + "::" + simple;
    }

    static String typeName(ClassDesc d) {
        if (d.isArray()) return typeName(d.componentType()) + "[]";
        if (d.isPrimitive()) return d.displayName();
        String desc = d.descriptorString();
        return desc.substring(1, desc.length() - 1).replace('/', '.');
    }

    static String params(MethodTypeDesc mt) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < mt.parameterCount(); i++) {
            if (i > 0) sb.append(',');
            sb.append(typeName(mt.parameterType(i)));
        }
        return sb.toString();
    }

    private static String typeKind(int flags) {
        if ((flags & ACC_ANNOTATION) != 0) return "annotation";
        if ((flags & ACC_INTERFACE) != 0) return "interface";
        if ((flags & ACC_ENUM) != 0) return "enum";
        return "class";
    }

    private static List<String> annotations(java.lang.classfile.AttributedElement el) {
        List<String> out = new ArrayList<>();
        el.findAttribute(Attributes.runtimeVisibleAnnotations()).ifPresent(a -> {
            for (Annotation an : a.annotations()) out.add("@" + typeName(an.classSymbol()));
        });
        el.findAttribute(Attributes.runtimeInvisibleAnnotations()).ifPresent(a -> {
            for (Annotation an : a.annotations()) out.add("@" + typeName(an.classSymbol()) + "(class)");
        });
        out.sort(null);
        return out;
    }

    private static boolean deprecated(java.lang.classfile.AttributedElement el, List<String> annotations) {
        return el.findAttribute(Attributes.deprecated()).isPresent()
                || annotations.contains("@java.lang.Deprecated");
    }

    private static List<String> modifiers(int flags) {
        List<String> m = new ArrayList<>();
        if ((flags & ACC_PUBLIC) != 0) m.add("public");
        if ((flags & ACC_PROTECTED) != 0) m.add("protected");
        if ((flags & ACC_STATIC) != 0) m.add("static");
        if ((flags & ACC_FINAL) != 0) m.add("final");
        if ((flags & ACC_ABSTRACT) != 0) m.add("abstract");
        if ((flags & ACC_VARARGS) != 0) m.add("varargs");
        return m;
    }

    private void javaDeclarations(Parsed p, boolean exported) {
        ClassModel cm = p.model;
        String type = binaryName(p.internal);
        String kind = typeKind(p.flags);
        if (kind.equals("class") && cm.superclass().map(s -> s.asInternalName().equals("java/lang/Record")).orElse(false)) {
            kind = "record";
        }
        List<String> anns = annotations(cm);
        Map<String, Object> sig = new TreeMap<>();
        sig.put("modifiers", modifiers(p.flags));
        sig.put("superclass", cm.superclass().map(s -> binaryName(s.asInternalName())).orElse(null));
        List<String> ifaces = new ArrayList<>();
        cm.interfaces().forEach(i -> ifaces.add(binaryName(i.asInternalName())));
        sig.put("interfaces", ifaces);
        sig.put("generic", cm.findAttribute(Attributes.signature()).map(s -> s.signature().stringValue()).orElse(null));
        sig.put("class_file_major", cm.majorVersion());
        put(type, kind, sig, anns, deprecated(cm, anns), "classfile");
        if (exported) export(exportPath(p.internal), kind, type + "|" + kind);
        for (MethodModel m : cm.methods()) {
            int f = m.flags().flagsMask();
            if ((f & (ACC_PUBLIC | ACC_PROTECTED)) == 0 || (f & (ACC_SYNTHETIC | ACC_BRIDGE)) != 0) continue;
            String name = m.methodName().stringValue();
            if (name.equals("<clinit>")) continue;
            MethodTypeDesc mt = m.methodTypeSymbol();
            String mkind = name.equals("<init>") ? "constructor" : "method";
            String path = type + "#" + name + "(" + params(mt) + ")";
            List<String> ma = annotations(m);
            Map<String, Object> ms = new TreeMap<>();
            ms.put("modifiers", modifiers(f));
            ms.put("descriptor", m.methodType().stringValue());
            ms.put("generic", m.findAttribute(Attributes.signature()).map(s -> s.signature().stringValue()).orElse(null));
            List<String> thrown = new ArrayList<>();
            m.findAttribute(Attributes.exceptions()).ifPresent(ex -> ex.exceptions().forEach(c -> thrown.add(binaryName(c.asInternalName()))));
            ms.put("throws", thrown);
            put(path, mkind, ms, ma, deprecated(m, ma), "classfile");
            if (exported && mkind.equals("method")) export(exportPath(p.internal) + "::" + name, mkind, path + "|" + mkind);
        }
        for (FieldModel fm : cm.fields()) {
            int f = fm.flags().flagsMask();
            if ((f & (ACC_PUBLIC | ACC_PROTECTED)) == 0 || (f & ACC_SYNTHETIC) != 0) continue;
            String name = fm.fieldName().stringValue();
            String fkind = (f & ACC_ENUM) != 0 ? "enum_constant" : "field";
            String path = type + "#" + name;
            List<String> fa = annotations(fm);
            Map<String, Object> fs = new TreeMap<>();
            fs.put("modifiers", modifiers(f));
            fs.put("descriptor", fm.fieldType().stringValue());
            fs.put("generic", fm.findAttribute(Attributes.signature()).map(s -> s.signature().stringValue()).orElse(null));
            fm.findAttribute(Attributes.constantValue()).ifPresent(cv -> fs.put("constant", cv.constant().constantValue().toString()));
            put(path, fkind, fs, fa, deprecated(fm, fa), "classfile");
            if (exported) export(exportPath(p.internal) + "::" + name, fkind, path + "|" + fkind);
        }
    }

    private String put(String path, String kind, Map<String, Object> signature, List<String> attrs,
                     boolean deprecated, String origin) {
        String key = path + "|" + kind;
        int n = 2;
        while (declarations.containsKey(key)) key = path + "|" + kind + "#" + n++;
        Map<String, Object> fact = new TreeMap<>();
        fact.put("path", path);
        fact.put("kind", kind);
        fact.put("signature", signature);
        fact.put("attrs", attrs);
        fact.put("deprecated", deprecated);
        fact.put("origin", origin);
        declarations.put(key, fact);
        return key;
    }

    private void export(String path, String kind, String target) {
        Map<String, Object> e = new TreeMap<>();
        e.put("path", path);
        e.put("kind", kind);
        e.put("target", target);
        exports.putIfAbsent(path + "|" + kind, e);
    }

    // ------------------------------------------------------------ Kotlin level

    private Map<String, Object> kotlinMetadata(ClassModel cm) {
        var attr = cm.findAttribute(Attributes.runtimeVisibleAnnotations());
        if (attr.isEmpty()) return null;
        Annotation meta = null;
        for (Annotation a : attr.get().annotations()) {
            if (a.className().stringValue().equals("Lkotlin/Metadata;")) meta = a;
        }
        if (meta == null) return null;
        Integer k = null, xi = null;
        int[] mv = null;
        String[] d1 = null, d2 = null;
        String xs = null, pn = null;
        for (AnnotationElement el : meta.elements()) {
            AnnotationValue v = el.value();
            switch (el.name().stringValue()) {
                case "k" -> k = ((AnnotationValue.OfInt) v).intValue();
                case "xi" -> xi = ((AnnotationValue.OfInt) v).intValue();
                case "mv" -> mv = ((AnnotationValue.OfArray) v).values().stream()
                        .mapToInt(x -> ((AnnotationValue.OfInt) x).intValue()).toArray();
                case "d1" -> d1 = ((AnnotationValue.OfArray) v).values().stream()
                        .map(x -> ((AnnotationValue.OfString) x).stringValue()).toArray(String[]::new);
                case "d2" -> d2 = ((AnnotationValue.OfArray) v).values().stream()
                        .map(x -> ((AnnotationValue.OfString) x).stringValue()).toArray(String[]::new);
                case "xs" -> xs = ((AnnotationValue.OfString) v).stringValue();
                case "pn" -> pn = ((AnnotationValue.OfString) v).stringValue();
                default -> { }
            }
        }
        Map<String, Object> info = new TreeMap<>();
        info.put("metadata_version", mv == null ? null : mv);
        info.put("package", pn == null || pn.isEmpty() ? null : pn.replace('/', '.'));
        try {
            Metadata md = JvmMetadataUtil.Metadata(k, mv, d1, d2, xs, pn, xi);
            KotlinClassMetadata kcm = KotlinClassMetadata.readStrict(md);
            if (kcm instanceof KotlinClassMetadata.Class c) {
                info.put("kind", "class");
                info.put("visibility", kotlin.metadata.Attributes.getVisibility(c.getKmClass()).name());
                info.put("km", c.getKmClass());
            } else if (kcm instanceof KotlinClassMetadata.FileFacade f) {
                info.put("kind", "file-facade");
                info.put("km", f.getKmPackage());
            } else if (kcm instanceof KotlinClassMetadata.MultiFileClassPart p) {
                info.put("kind", "multifile-part");
                info.put("km", p.getKmPackage());
                info.put("facade", p.getFacadeClassName());
            } else if (kcm instanceof KotlinClassMetadata.MultiFileClassFacade) {
                info.put("kind", "multifile-facade");
            } else {
                info.put("kind", "synthetic");
            }
        } catch (RuntimeException ex) {
            Map<String, Object> err = new TreeMap<>();
            err.put("class", cm.thisClass().asInternalName());
            err.put("error", ex.getClass().getName() + ": " + String.valueOf(ex.getMessage()).lines().findFirst().orElse(""));
            kotlinErrors.add(err);
            info.put("kind", "unreadable");
        }
        return info;
    }

    private static String join(String owner, String name) {
        return owner.isEmpty() ? name : owner + "::" + name;
    }

    private static boolean kVisible(Visibility v) {
        return v == Visibility.PUBLIC || v == Visibility.PROTECTED;
    }

    /** Kotlin class names: "a/b/Outer.Inner" -> "a.b.Outer.Inner"; local names start with '.'. */
    private static String kName(String name) {
        return name.replace('/', '.');
    }

    private static String kExportPath(String kotlinName) {
        int slash = kotlinName.lastIndexOf('/');
        String pkg = slash < 0 ? "" : kotlinName.substring(0, slash).replace('/', '.');
        String rest = kotlinName.substring(slash + 1).replace(".", "::");
        return pkg.isEmpty() ? rest : pkg + "::" + rest;
    }

    static String renderType(KmType t, List<KmTypeParameter> scope) {
        if (t == null) return "?";
        StringBuilder sb = new StringBuilder();
        KmClassifier c = t.getClassifier();
        if (c instanceof KmClassifier.Class cc) sb.append(kName(cc.getName()));
        else if (c instanceof KmClassifier.TypeAlias ta) sb.append(kName(ta.getName()));
        else if (c instanceof KmClassifier.TypeParameter tp) {
            String name = "T#" + tp.getId();
            for (KmTypeParameter p : scope) if (p.getId() == tp.getId()) name = p.getName();
            sb.append(name);
        }
        if (!t.getArguments().isEmpty()) {
            sb.append('<');
            boolean first = true;
            for (KmTypeProjection a : t.getArguments()) {
                if (!first) sb.append(", ");
                first = false;
                if (a.getType() == null) sb.append('*');
                else {
                    if (a.getVariance() != null && a.getVariance() != kotlin.metadata.KmVariance.INVARIANT) {
                        sb.append(a.getVariance().name().toLowerCase()).append(' ');
                    }
                    sb.append(renderType(a.getType(), scope));
                }
            }
            sb.append('>');
        }
        if (kotlin.metadata.Attributes.isNullable(t)) sb.append('?');
        return sb.toString();
    }

    private static Map<String, Object> functionSig(KmFunction f, List<KmTypeParameter> outerScope) {
        List<KmTypeParameter> scope = new ArrayList<>(outerScope);
        scope.addAll(f.getTypeParameters());
        Map<String, Object> s = new TreeMap<>();
        s.put("type_parameters", f.getTypeParameters().stream().map(KmTypeParameter::getName).toList());
        s.put("receiver", f.getReceiverParameterType() == null ? null : renderType(f.getReceiverParameterType(), scope));
        List<Object> ps = new ArrayList<>();
        for (KmValueParameter vp : f.getValueParameters()) {
            Map<String, Object> pm = new LinkedHashMap<>();
            pm.put("name", vp.getName());
            pm.put("type", renderType(vp.getType(), scope));
            pm.put("vararg", vp.getVarargElementType() == null ? null : renderType(vp.getVarargElementType(), scope));
            ps.add(pm);
        }
        s.put("parameters", ps);
        s.put("returns", renderType(f.getReturnType(), scope));
        s.put("suspend", kotlin.metadata.Attributes.isSuspend(f));
        s.put("visibility", kotlin.metadata.Attributes.getVisibility(f).name());
        JvmMethodSignature js = JvmExtensionsKt.getSignature(f);
        s.put("jvm", js == null ? null : js.getName() + js.getDescriptor());
        return s;
    }

    private static String paramKey(Map<String, Object> sig) {
        StringBuilder sb = new StringBuilder();
        if (sig.get("receiver") != null) sb.append(sig.get("receiver")).append(';');
        @SuppressWarnings("unchecked")
        List<Map<String, Object>> ps = (List<Map<String, Object>>) sig.get("parameters");
        for (int i = 0; i < ps.size(); i++) {
            if (i > 0) sb.append(',');
            sb.append(ps.get(i).get("type"));
        }
        return sb.toString();
    }

    private static boolean declaredOrSynthesized(kotlin.metadata.MemberKind k) {
        // SYNTHESIZED: data-class copy/componentN, enum values/valueOf/entries: callable API.
        return k == kotlin.metadata.MemberKind.DECLARATION || k == kotlin.metadata.MemberKind.SYNTHESIZED;
    }

    /** JVM class (internal name) -> "m:name+descriptor" / "f:name" -> Kotlin declaration key. */
    private final Map<String, Map<String, String>> kotlinBySignature = new HashMap<>();

    private void bySignature(String jvmOwner, String sig, String key) {
        if (jvmOwner == null) return;
        kotlinBySignature.computeIfAbsent(jvmOwner, k -> new HashMap<>()).putIfAbsent(sig, key);
    }

    private void kotlinMembers(String owner, String exportOwner, boolean exported, List<KmFunction> fns,
                               List<KmProperty> props, List<KmTypeAlias> aliases, List<KmTypeParameter> scope,
                               String jvmOwner) {
        for (KmFunction f : fns) {
            if (!kVisible(kotlin.metadata.Attributes.getVisibility(f))) continue;
            if (!declaredOrSynthesized(kotlin.metadata.Attributes.getKind(f))) continue;
            Map<String, Object> sig = functionSig(f, scope);
            String path = "kotlin:" + owner + "#" + f.getName() + "(" + paramKey(sig) + ")";
            String fkey = put(path, "kotlin_function", sig, List.of(), false, "kotlin-metadata");
            JvmMethodSignature fjs = JvmExtensionsKt.getSignature(f);
            if (fjs != null) bySignature(jvmOwner, "m:" + fjs.getName() + fjs.getDescriptor(), fkey);
            if (exported) export(join(exportOwner, f.getName()), "kotlin_function", path + "|kotlin_function");
        }
        for (KmProperty p : props) {
            if (!kVisible(kotlin.metadata.Attributes.getVisibility(p))) continue;
            if (!declaredOrSynthesized(kotlin.metadata.Attributes.getKind(p))) continue;
            List<KmTypeParameter> ps = new ArrayList<>(scope);
            ps.addAll(p.getTypeParameters());
            Map<String, Object> sig = new TreeMap<>();
            sig.put("receiver", p.getReceiverParameterType() == null ? null : renderType(p.getReceiverParameterType(), ps));
            sig.put("type", renderType(p.getReturnType(), ps));
            sig.put("var", kotlin.metadata.Attributes.isVar(p));
            sig.put("const", kotlin.metadata.Attributes.isConst(p));
            sig.put("visibility", kotlin.metadata.Attributes.getVisibility(p).name());
            JvmMethodSignature g = JvmExtensionsKt.getGetterSignature(p);
            sig.put("jvm_getter", g == null ? null : g.getName() + g.getDescriptor());
            String recv = sig.get("receiver") == null ? "" : sig.get("receiver") + ";";
            String path = "kotlin:" + owner + "#" + recv + p.getName();
            String pkey = put(path, "kotlin_property", sig, List.of(), false, "kotlin-metadata");
            if (g != null) bySignature(jvmOwner, "m:" + g.getName() + g.getDescriptor(), pkey);
            JvmMethodSignature st = JvmExtensionsKt.getSetterSignature(p);
            if (st != null) bySignature(jvmOwner, "m:" + st.getName() + st.getDescriptor(), pkey);
            var fs = JvmExtensionsKt.getFieldSignature(p);
            if (fs != null) bySignature(jvmOwner, "f:" + fs.getName(), pkey);
            if (exported) export(join(exportOwner, p.getName()), "kotlin_property", path + "|kotlin_property");
        }
        for (KmTypeAlias a : aliases) {
            if (!kVisible(kotlin.metadata.Attributes.getVisibility(a))) continue;
            List<KmTypeParameter> as = new ArrayList<>(scope);
            as.addAll(a.getTypeParameters());
            Map<String, Object> sig = new TreeMap<>();
            sig.put("type_parameters", a.getTypeParameters().stream().map(KmTypeParameter::getName).toList());
            sig.put("underlying", renderType(a.getUnderlyingType(), as));
            sig.put("expanded", renderType(a.getExpandedType(), as));
            String path = "kotlin:" + owner + "." + a.getName();
            put(path, "kotlin_typealias", sig, List.of(), false, "kotlin-metadata");
            if (exported) export(join(exportOwner, a.getName()), "kotlin_typealias", path + "|kotlin_typealias");
        }
    }

    private void kotlinDeclarations(Parsed p, boolean visible, boolean exported) {
        Object km = p.kotlin.get("km");
        String kind = (String) p.kotlin.get("kind");
        if (!visible) return;
        if (km instanceof KmClass c) {
            String name = kName(c.getName());
            Map<String, Object> sig = new TreeMap<>();
            sig.put("class_kind", kotlin.metadata.Attributes.getKind(c).name());
            sig.put("modality", kotlin.metadata.Attributes.getModality(c).name());
            sig.put("visibility", kotlin.metadata.Attributes.getVisibility(c).name());
            sig.put("type_parameters", c.getTypeParameters().stream().map(KmTypeParameter::getName).toList());
            sig.put("supertypes", c.getSupertypes().stream().map(t -> renderType(t, c.getTypeParameters())).toList());
            sig.put("jvm_name", binaryName(p.internal));
            sig.put("metadata_version", p.kotlin.get("metadata_version"));
            List<String> anns = annotations(p.model);
            String classKey = put("kotlin:" + name, "kotlin_class", sig, anns, deprecated(p.model, anns), "kotlin-metadata");
            bySignature(p.internal, "class", classKey);
            String exportOwner = kExportPath(c.getName());
            if (exported) export(exportOwner, "kotlin_class", "kotlin:" + name + "|kotlin_class");
            for (KmConstructor k : c.getConstructors()) {
                if (!kVisible(kotlin.metadata.Attributes.getVisibility(k))) continue;
                Map<String, Object> ks = new TreeMap<>();
                List<Object> ps = new ArrayList<>();
                StringBuilder key = new StringBuilder();
                for (KmValueParameter vp : k.getValueParameters()) {
                    Map<String, Object> pm = new LinkedHashMap<>();
                    pm.put("name", vp.getName());
                    pm.put("type", renderType(vp.getType(), c.getTypeParameters()));
                    if (key.length() > 0) key.append(',');
                    key.append(pm.get("type"));
                    ps.add(pm);
                }
                ks.put("parameters", ps);
                ks.put("visibility", kotlin.metadata.Attributes.getVisibility(k).name());
                JvmMethodSignature js = JvmExtensionsKt.getSignature(k);
                ks.put("jvm", js == null ? null : js.getName() + js.getDescriptor());
                String ckey = put("kotlin:" + name + "#<init>(" + key + ")", "kotlin_constructor", ks, List.of(), false,
                        "kotlin-metadata");
                if (js != null) bySignature(p.internal, "m:" + js.getName() + js.getDescriptor(), ckey);
            }
            if (kotlin.metadata.Attributes.getKind(c) == kotlin.metadata.ClassKind.ENUM_CLASS) {
                // values(), valueOf() and entries are synthesized by the language for every
                // enum class and are not serialized in its metadata.
                Map<String, Object> vs = new TreeMap<>();
                vs.put("synthesized", true);
                String vkey = put("kotlin:" + name + "#values()", "kotlin_function", vs, List.of(), false,
                        "kotlin-metadata");
                bySignature(p.internal, "m:values()[L" + p.internal + ";", vkey);
                String okey = put("kotlin:" + name + "#valueOf(kotlin.String)", "kotlin_function", vs, List.of(), false,
                        "kotlin-metadata");
                bySignature(p.internal, "m:valueOf(Ljava/lang/String;)L" + p.internal + ";", okey);
                if (kotlin.metadata.Attributes.getHasEnumEntries(c)) {
                    String ekey = put("kotlin:" + name + "#entries", "kotlin_property", vs, List.of(), false,
                            "kotlin-metadata");
                    bySignature(p.internal, "m:getEntries()Lkotlin/enums/EnumEntries;", ekey);
                }
            }
            for (var en : c.getKmEnumEntries()) {
                String ekey = put("kotlin:" + name + "#" + en.getName(), "kotlin_enum_entry", new TreeMap<>(),
                        List.of(), false, "kotlin-metadata");
                bySignature(p.internal, "f:" + en.getName(), ekey);
                if (exported) export(exportOwner + "::" + en.getName(), "kotlin_enum_entry", ekey);
            }
            kotlinMembers(name, exportOwner, exported, c.getFunctions(), c.getProperties(), c.getTypeAliases(),
                    c.getTypeParameters(), p.internal);
        } else if (km instanceof KmPackage pkg) {
            // The Kotlin package (@JvmPackageName moves the facade to another JVM package).
            String pkgName = p.kotlin.get("package") != null ? (String) p.kotlin.get("package") : packageOf(p.internal);
            String owner = pkgName;
            // Top-level members are reached from Java through the file facade, or
            // through the multi-file facade for a part.
            String facade = kind.equals("multifile-part") ? (String) p.kotlin.get("facade") : p.internal;
            kotlinMembers(owner, pkgName.isEmpty() ? "" : pkgName, exported, pkg.getFunctions(), pkg.getProperties(),
                    pkg.getTypeAliases(), List.of(), facade);
        } else if (kind.equals("unreadable")) {
            // Counted in kotlin_metadata_errors; the class is not described.
        }
    }
}
