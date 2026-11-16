package rote.kindex

import java.io.File
import java.nio.file.Files
import java.nio.file.Path
import java.util.zip.ZipFile
import org.jetbrains.kotlin.KtPsiSourceElement
import org.jetbrains.kotlin.KtRealSourceElementKind
import org.jetbrains.kotlin.KtSourceElement
import org.jetbrains.kotlin.backend.common.extensions.IrGenerationExtension
import org.jetbrains.kotlin.backend.common.extensions.IrPluginContext
import org.jetbrains.kotlin.builtins.jvm.JavaToKotlinClassMap
import org.jetbrains.kotlin.compiler.plugin.CompilerPluginRegistrar
import org.jetbrains.kotlin.config.CompilerConfiguration
import org.jetbrains.kotlin.diagnostics.DiagnosticReporter
import org.jetbrains.kotlin.fir.FirElement
import org.jetbrains.kotlin.fir.FirSession
import org.jetbrains.kotlin.fir.analysis.checkers.MppCheckerKind
import org.jetbrains.kotlin.fir.analysis.checkers.context.CheckerContext
import org.jetbrains.kotlin.fir.analysis.checkers.declaration.DeclarationCheckers
import org.jetbrains.kotlin.fir.analysis.checkers.declaration.FirDeclarationChecker
import org.jetbrains.kotlin.fir.analysis.extensions.FirAdditionalCheckersExtension
import org.jetbrains.kotlin.fir.declarations.FirAnonymousFunction
import org.jetbrains.kotlin.fir.declarations.FirAnonymousObject
import org.jetbrains.kotlin.fir.declarations.FirCallableDeclaration
import org.jetbrains.kotlin.fir.declarations.FirClass
import org.jetbrains.kotlin.fir.declarations.FirConstructor
import org.jetbrains.kotlin.fir.declarations.FirDeclaration
import org.jetbrains.kotlin.fir.declarations.FirDeclarationOrigin
import org.jetbrains.kotlin.fir.declarations.FirEnumEntry
import org.jetbrains.kotlin.fir.declarations.FirFile
import org.jetbrains.kotlin.fir.declarations.FirNamedFunction
import org.jetbrains.kotlin.fir.declarations.FirProperty
import org.jetbrains.kotlin.fir.declarations.FirRegularClass
import org.jetbrains.kotlin.fir.declarations.FirResolvedImport
import org.jetbrains.kotlin.fir.declarations.FirTypeAlias
import org.jetbrains.kotlin.fir.declarations.FirTypeParameter
import org.jetbrains.kotlin.fir.declarations.FirValueParameter
import org.jetbrains.kotlin.fir.declarations.FirVariable
import org.jetbrains.kotlin.fir.declarations.utils.isInner
import org.jetbrains.kotlin.fir.declarations.utils.sourceElement
import org.jetbrains.kotlin.fir.expressions.FirAnnotation
import org.jetbrains.kotlin.fir.expressions.FirAnnotationCall
import org.jetbrains.kotlin.fir.expressions.FirDelegatedConstructorCall
import org.jetbrains.kotlin.fir.expressions.FirResolvedQualifier
import org.jetbrains.kotlin.fir.expressions.FirVariableAssignment
import org.jetbrains.kotlin.fir.extensions.FirExtensionRegistrar
import org.jetbrains.kotlin.fir.extensions.FirExtensionRegistrarAdapter
import org.jetbrains.kotlin.fir.references.FirErrorNamedReference
import org.jetbrains.kotlin.fir.references.FirResolvedNamedReference
import org.jetbrains.kotlin.fir.resolve.fullyExpandedType
import org.jetbrains.kotlin.fir.resolve.toSymbol
import org.jetbrains.kotlin.fir.resolve.providers.symbolProvider
import org.jetbrains.kotlin.fir.symbols.FirBasedSymbol
import org.jetbrains.kotlin.fir.symbols.SymbolInternals
import org.jetbrains.kotlin.fir.symbols.impl.FirBackingFieldSymbol
import org.jetbrains.kotlin.fir.symbols.impl.FirCallableSymbol
import org.jetbrains.kotlin.fir.symbols.impl.FirClassLikeSymbol
import org.jetbrains.kotlin.fir.symbols.impl.FirConstructorSymbol
import org.jetbrains.kotlin.fir.symbols.impl.FirEnumEntrySymbol
import org.jetbrains.kotlin.fir.symbols.impl.FirFieldSymbol
import org.jetbrains.kotlin.fir.symbols.impl.FirFunctionSymbol
import org.jetbrains.kotlin.fir.symbols.impl.FirNamedFunctionSymbol
import org.jetbrains.kotlin.fir.symbols.impl.FirPropertySymbol
import org.jetbrains.kotlin.fir.symbols.impl.FirRegularClassSymbol
import org.jetbrains.kotlin.fir.symbols.impl.FirSyntheticPropertySymbol
import org.jetbrains.kotlin.fir.symbols.impl.FirTypeAliasSymbol
import org.jetbrains.kotlin.fir.symbols.impl.FirTypeParameterSymbol
import org.jetbrains.kotlin.fir.symbols.impl.FirValueParameterSymbol
import org.jetbrains.kotlin.fir.symbols.impl.FirVariableSymbol
import org.jetbrains.kotlin.fir.types.ConeClassLikeType
import org.jetbrains.kotlin.fir.types.ConeDefinitelyNotNullType
import org.jetbrains.kotlin.fir.types.ConeFlexibleType
import org.jetbrains.kotlin.fir.types.ConeKotlinType
import org.jetbrains.kotlin.fir.types.ConeKotlinTypeProjectionIn
import org.jetbrains.kotlin.fir.types.ConeKotlinTypeProjectionOut
import org.jetbrains.kotlin.fir.types.ConeStarProjection
import org.jetbrains.kotlin.fir.types.ConeKotlinTypeProjection
import org.jetbrains.kotlin.fir.types.ConeTypeParameterType
import org.jetbrains.kotlin.fir.types.FirErrorTypeRef
import org.jetbrains.kotlin.fir.types.FirResolvedTypeRef
import org.jetbrains.kotlin.fir.types.abbreviatedType
import org.jetbrains.kotlin.fir.types.isMarkedNullable
import org.jetbrains.kotlin.fir.unwrapFakeOverrides
import org.jetbrains.kotlin.fir.visitors.FirVisitorVoid
import org.jetbrains.kotlin.ir.declarations.IrModuleFragment
import org.jetbrains.kotlin.load.kotlin.JvmPackagePartSource
import org.jetbrains.kotlin.load.kotlin.KotlinJvmBinarySourceElement
import org.jetbrains.kotlin.name.ClassId
import org.jetbrains.kotlin.psi.KtCallableReferenceExpression
import org.jetbrains.kotlin.psi.KtDotQualifiedExpression
import org.jetbrains.kotlin.psi.KtElement
import org.jetbrains.kotlin.psi.KtFunctionType
import org.jetbrains.kotlin.psi.KtNameReferenceExpression
import org.jetbrains.kotlin.psi.KtNullableType
import org.jetbrains.kotlin.psi.KtTypeElement
import org.jetbrains.kotlin.psi.KtTypeReference
import org.jetbrains.kotlin.psi.KtUserType
import org.jetbrains.kotlin.psi.KtIntersectionType
import org.jetbrains.kotlin.psi.KtDynamicType
import org.jetbrains.kotlin.com.intellij.psi.PsiElement
import org.jetbrains.kotlin.KtFakeSourceElementKind

/**
 * kotlinc (K2) plugin: every compiler-resolved reference occurrence in the
 * compiled Kotlin sources, named the way ClassFacts names declarations, with
 * the class file its target was loaded from. The Kotlin counterpart of the
 * javac RoteIndex plugin; it writes RoteIndex's JSON shape.
 *
 * Configured by JVM system properties (the compiler runs in-process):
 *   rote.kindex.out   output JSON file
 *   rote.kindex.root  sources root (file paths are written relative to it)
 *   rote.kindex.cp    file listing the classpath jars, one per line, in order
 *
 * The plugin runs as a FIR file checker, i.e. after full body resolution, in
 * every source-set fragment's session. Output is written when the compiler
 * process exits (also when it stops on errors); when analysis has no errors
 * the IR extension exits before lowering and code generation, like javac's
 * -XDshould-stop.ifNoError=FLOW.
 */
class RoteRegistrar : CompilerPluginRegistrar() {
    override val pluginId: String = "rote.kindex"
    override val supportsK2: Boolean = true
    override fun ExtensionStorage.registerExtensions(configuration: CompilerConfiguration) {
        FirExtensionRegistrarAdapter.registerExtension(RoteFirRegistrar())
        IrGenerationExtension.registerExtension(StopBeforeLowering())
    }
}

class RoteFirRegistrar : FirExtensionRegistrar() {
    override fun ExtensionRegistrarContext.configurePlugin() {
        +::RoteCheckers
    }
}

class RoteCheckers(session: FirSession) : FirAdditionalCheckersExtension(session) {
    override val declarationCheckers: DeclarationCheckers = object : DeclarationCheckers() {
        override val fileCheckers: Set<FirDeclarationChecker<FirFile>> = setOf(RoteFileChecker)
    }
}

class StopBeforeLowering : IrGenerationExtension {
    override fun generate(moduleFragment: IrModuleFragment, pluginContext: IrPluginContext) {
        Collector.stoppedBeforeLowering = true
        System.out.flush()
        System.exit(0)
    }
}

object RoteFileChecker : FirDeclarationChecker<FirFile>(MppCheckerKind.Common) {
    context(context: CheckerContext, reporter: DiagnosticReporter)
    override fun check(declaration: FirFile) {
        try {
            FileIndexer(context.session, declaration).run()
        } catch (e: Throwable) {
            Collector.failure(declaration.name, e)
        }
    }
}

/** Process-wide result, written by a shutdown hook. */
object Collector {
    val out: Path? = System.getProperty("rote.kindex.out")?.let { Path.of(it) }
    val root: Path? = System.getProperty("rote.kindex.root")?.let { Path.of(it).toAbsolutePath().normalize() }
    val occurrences = ArrayList<List<Any>>()
    val origins = LinkedHashMap<String, Int>()
    val docs = java.util.TreeMap<String, Map<String, Any?>>()
    val failures = ArrayList<String>()
    var filesAnalyzed = 0
    var packageRefs = 0
    var importOverloadRefs = 0
    var implicitRefs = 0
    @Volatile var stoppedBeforeLowering = false

    /** Classpath entry -> its class-file names; first jar wins (JVM and kotlinc order). */
    val classIndex: Map<String, String> by lazy {
        val m = HashMap<String, String>()
        val cp = System.getProperty("rote.kindex.cp") ?: return@lazy m
        for (line in File(cp).readLines()) {
            val jar = line.trim()
            if (jar.isEmpty() || !File(jar).isFile) continue
            ZipFile(jar).use { z ->
                for (e in z.entries()) {
                    if (e.name.endsWith(".class") && !e.name.startsWith("META-INF/")) m.putIfAbsent(e.name, jar)
                }
            }
        }
        m
    }

    init {
        // kotlinc closes the plugin class loader before the JVM exits: load
        // everything the hook needs now.
        Json.write(StringBuilder(), listOf(mapOf("a" to listOf(1, true, null, "\n"))))
        Files.exists(Path.of("."))
        Runtime.getRuntime().addShutdownHook(Thread { write() })
    }

    @Synchronized fun origin(o: String): Int = origins.getOrPut(o) { origins.size }

    @Synchronized fun add(occ: List<Any>) { occurrences.add(occ) }

    @Synchronized fun failure(file: String, e: Throwable) {
        failures.add(file + ": " + e.javaClass.name + ": " + (e.message ?: "").lineSequence().firstOrNull())
    }

    @Synchronized fun write() {
        val o = out ?: return
        val sb = StringBuilder()
        sb.append("{\"classes_analyzed\":").append(filesAnalyzed)
        sb.append(",\"files_analyzed\":").append(filesAnalyzed)
        sb.append(",\"package_references\":").append(packageRefs)
        sb.append(",\"static_import_references\":").append(importOverloadRefs)
        sb.append(",\"implicit_references\":").append(implicitRefs)
        sb.append(",\"stopped_before_lowering\":").append(stoppedBeforeLowering)
        sb.append(",\"failures\":"); Json.write(sb, failures)
        sb.append(",\"origins\":"); Json.write(sb, origins.keys.toList())
        sb.append(",\"docs\":"); Json.write(sb, docs)
        sb.append(",\"occurrences\":"); Json.write(sb, occurrences)
        sb.append("}")
        Files.writeString(o, sb.toString())
    }
}

object Json {
    fun write(sb: StringBuilder, v: Any?) {
        when (v) {
            null -> sb.append("null")
            is String -> str(sb, v)
            is Boolean, is Int, is Long -> sb.append(v.toString())
            is Map<*, *> -> {
                sb.append('{')
                var first = true
                for ((k, x) in v) {
                    if (!first) sb.append(',')
                    first = false
                    str(sb, k.toString()); sb.append(':'); write(sb, x)
                }
                sb.append('}')
            }
            is Iterable<*> -> {
                sb.append('[')
                var first = true
                for (x in v) {
                    if (!first) sb.append(',')
                    first = false
                    write(sb, x)
                }
                sb.append(']')
            }
            else -> str(sb, v.toString())
        }
    }

    private fun str(sb: StringBuilder, s: String) {
        sb.append('"')
        for (c in s) {
            when {
                c == '"' -> sb.append("\\\"")
                c == '\\' -> sb.append("\\\\")
                c == '\n' -> sb.append("\\n")
                c == '\r' -> sb.append("\\r")
                c == '\t' -> sb.append("\\t")
                c < ' ' -> sb.append(String.format("\\u%04x", c.code))
                else -> sb.append(c)
            }
        }
        sb.append('"')
    }
}

private val PRIMITIVES = mapOf(
    "kotlin/Int" to "int", "kotlin/Long" to "long", "kotlin/Short" to "short", "kotlin/Byte" to "byte",
    "kotlin/Char" to "char", "kotlin/Boolean" to "boolean", "kotlin/Float" to "float", "kotlin/Double" to "double",
    "kotlin/Unit" to "void")
private val PRIMITIVE_ARRAYS = mapOf(
    "kotlin/IntArray" to "int[]", "kotlin/LongArray" to "long[]", "kotlin/ShortArray" to "short[]",
    "kotlin/ByteArray" to "byte[]", "kotlin/CharArray" to "char[]", "kotlin/BooleanArray" to "boolean[]",
    "kotlin/FloatArray" to "float[]", "kotlin/DoubleArray" to "double[]")

@OptIn(SymbolInternals::class)
class FileIndexer(private val session: FirSession, private val file: FirFile) {
    private val text: String
    private val lineStarts: IntArray
    private val path: String

    init {
        val src = file.sourceFile
        text = src?.getContentsAsStream()?.reader()?.readText() ?: ""
        val starts = ArrayList<Int>()
        starts.add(0)
        for (i in text.indices) if (text[i] == '\n') starts.add(i + 1)
        lineStarts = starts.toIntArray()
        val p = src?.path?.let { Path.of(it).toAbsolutePath().normalize() }
        val root = Collector.root
        path = if (p != null && root != null && p.startsWith(root)) root.relativize(p).toString()
        else "?" + (p?.fileName ?: file.name)
    }

    private val recorded = HashSet<Long>()
    private val localDecls = HashMap<FirBasedSymbol<*>, String>()

    private fun line(offset: Int): Int {
        var lo = 0
        var hi = lineStarts.size - 1
        while (lo < hi) {
            val mid = (lo + hi + 1) ushr 1
            if (lineStarts[mid] <= offset) lo = mid else hi = mid - 1
        }
        return lo
    }

    private fun at(offset: Int): String {
        val l = line(offset)
        return "$path#${l + 1}:${offset - lineStarts[l] + 1}"
    }

    fun run() {
        synchronized(Collector) { Collector.filesAnalyzed++ }
        file.accept(Visitor())
        for (imp in file.imports) indexImport(imp)
    }

    // ------------------------------------------------------------ naming

    private fun binaryName(id: ClassId): String {
        val pkg = id.packageFqName.asString()
        val rel = id.relativeClassName.asString().replace('.', '$')
        return if (pkg.isEmpty()) rel else "$pkg.$rel"
    }

    private fun kName(id: ClassId): String = id.asString().replace('/', '.')

    private fun isJava(s: FirBasedSymbol<*>): Boolean {
        val o = s.origin
        if (o is FirDeclarationOrigin.Java || o == FirDeclarationOrigin.Enhancement) return true
        if (s is FirCallableSymbol<*>) {
            val owner = s.callableId?.classId ?: return false
            val cls = session.symbolProvider.getClassLikeSymbolByClassId(owner) ?: return false
            return cls.origin is FirDeclarationOrigin.Java
        }
        return false
    }

    private fun javaClassKind(s: FirRegularClassSymbol): String {
        val fir = s.fir
        return when (fir.classKind.name) {
            "ANNOTATION_CLASS" -> "annotation"
            "INTERFACE" -> "interface"
            "ENUM_CLASS" -> "enum"
            else -> if (fir.superTypeRefs.any { (it as? FirResolvedTypeRef)?.coneType?.let { t -> t is ConeClassLikeType && t.lookupTag.classId.asString() == "java/lang/Record" } == true }) "record" else "class"
        }
    }

    /** Kotlin type as kotlin-metadata-jvm renders it in ClassFacts (expanded, no annotations). */
    fun render(t0: ConeKotlinType): String {
        val t = when (t0) {
            is ConeFlexibleType -> t0.lowerBound
            is ConeDefinitelyNotNullType -> t0.original
            else -> t0
        }
        val sb = StringBuilder()
        when (t) {
            is ConeClassLikeType -> {
                val e = t.fullyExpandedType(session)
                var id = e.lookupTag.classId.asString()
                var args: List<String> = e.typeArguments.map { arg ->
                    when (arg) {
                        is ConeStarProjection -> "*"
                        is ConeKotlinTypeProjectionIn -> "in " + render(arg.type)
                        is ConeKotlinTypeProjectionOut -> "out " + render(arg.type)
                        is ConeKotlinTypeProjection -> render(arg.type)
                        else -> "*"
                    }
                }
                // Metadata stores `suspend (A) -> R` as Function{n+1}<A, Continuation<R>, Any?>.
                val m = Regex("kotlin/coroutines/SuspendFunction(\\d+)").matchEntire(id)
                if (m != null) {
                    val n = m.groupValues[1].toInt()
                    id = "kotlin/Function${n + 1}"
                    val ret = args.lastOrNull() ?: "kotlin.Any?"
                    args = args.dropLast(1) + "kotlin.coroutines.Continuation<$ret>" + "kotlin.Any?"
                }
                sb.append(id.replace('/', '.'))
                if (args.isNotEmpty()) sb.append('<').append(args.joinToString(", ")).append('>')
                if (e.isMarkedNullable || t.isMarkedNullable) sb.append('?')
            }
            is ConeTypeParameterType -> {
                sb.append(t.lookupTag.name.asString())
                if (t.isMarkedNullable) sb.append('?')
            }
            else -> sb.append(t.toString())
        }
        return sb.toString()
    }

    /** Java erasure as RoteDoclet.erased writes it. */
    fun erase(t0: ConeKotlinType, depth: Int = 0): String {
        val flexible = t0 is ConeFlexibleType
        val t = when (t0) {
            is ConeFlexibleType -> t0.lowerBound
            is ConeDefinitelyNotNullType -> t0.original
            else -> t0
        }
        when (t) {
            is ConeClassLikeType -> {
                val e = t.fullyExpandedType(session)
                val id = e.lookupTag.classId.asString()
                if (!flexible && !t.isMarkedNullable) PRIMITIVES[id]?.let { return it }
                PRIMITIVE_ARRAYS[id]?.let { return it }
                if (id == "kotlin/Array") {
                    val arg = e.typeArguments.firstOrNull()
                    val inner = (arg as? ConeKotlinTypeProjection)?.type
                    return (if (inner == null) "java.lang.Object" else erase(inner, depth + 1)) + "[]"
                }
                val j = JavaToKotlinClassMap.mapKotlinToJava(e.lookupTag.classId.asSingleFqName().toUnsafe())
                return binaryName(j ?: e.lookupTag.classId)
            }
            is ConeTypeParameterType -> {
                if (depth > 8) return "java.lang.Object"
                val bound = t.lookupTag.typeParameterSymbol.resolvedBounds.firstOrNull()?.coneType
                return if (bound == null) "java.lang.Object" else erase(bound, depth + 1).let {
                    if (it in PRIMITIVES.values) "java.lang.Object" else it
                }
            }
            else -> return "?" + t
        }
    }

    private fun paramKey(receiver: ConeKotlinType?, params: List<FirValueParameterSymbol>): String {
        val sb = StringBuilder()
        if (receiver != null) sb.append(render(receiver)).append(';')
        sb.append(params.joinToString(",") { render(it.resolvedReturnType) })
        return sb.toString()
    }

    private fun outermost(id: ClassId): ClassId {
        var x = id
        while (x.outerClassId != null) x = x.outerClassId!!
        return x
    }

    /** True for symbols declared inside a local class, anonymous object or function body. */
    private fun isLocalClassId(id: ClassId?): Boolean = id != null && id.isLocal

    /** Symbol key and kind, as ClassFacts / RoteIndex name them; null when the target is local. */
    fun symbol(s0: FirBasedSymbol<*>): Pair<String, String>? {
        when (val s = s0) {
            is FirTypeAliasSymbol -> {
                if (s.classId.isLocal) return null
                return "kotlin:" + kName(s.classId) to "kotlin_typealias"
            }
            is FirRegularClassSymbol -> {
                if (s.classId.isLocal) return null
                return if (isJava(s)) binaryName(s.classId) to javaClassKind(s)
                else "kotlin:" + kName(s.classId) to "kotlin_class"
            }
            is FirClassLikeSymbol<*> -> return null // anonymous objects
            is FirSyntheticPropertySymbol -> {
                val getter = s.syntheticProperty.getter.delegate.symbol
                return symbol(getter)
            }
            is FirBackingFieldSymbol -> return symbol(s.propertySymbol)
            is FirCallableSymbol<*> -> {
                val fir = s.fir.unwrapFakeOverrides()
                val u = fir.symbol
                val cid = u.callableId ?: return null
                val owner = cid.classId
                if (isLocalClassId(owner) || cid.isLocal) return null
                val name = u.name.asString()
                if (isJava(u)) {
                    val o = owner?.let { binaryName(it) } ?: return null
                    return when (u) {
                        is FirConstructorSymbol -> {
                            val ps = ArrayList<String>()
                            val cls = owner.let { session.symbolProvider.getClassLikeSymbolByClassId(it) } as? FirRegularClassSymbol
                            val outer = owner.outerClassId
                            if (cls != null && outer != null && cls.fir.isInner) {
                                val oc = session.symbolProvider.getClassLikeSymbolByClassId(outer) as? FirRegularClassSymbol
                                val ok = oc?.fir?.classKind?.name
                                if (ok != "INTERFACE" && ok != "ANNOTATION_CLASS") ps.add(binaryName(outer))
                            }
                            for (p in u.valueParameterSymbols) ps.add(erase(p.resolvedReturnType))
                            "$o#<init>(${ps.joinToString(",")})" to "constructor"
                        }
                        is FirFunctionSymbol<*> ->
                            "$o#$name(${u.valueParameterSymbols.joinToString(",") { erase(it.resolvedReturnType) }})" to "method"
                        is FirEnumEntrySymbol -> "$o#$name" to "enum_constant"
                        else -> "$o#$name" to "field"
                    }
                }
                val ownerName = owner?.let { kName(it) } ?: cid.packageName.asString()
                return when (u) {
                    is FirConstructorSymbol -> "kotlin:$ownerName#<init>(${paramKey(null, u.valueParameterSymbols)})" to "kotlin_constructor"
                    is FirFunctionSymbol<*> -> "kotlin:$ownerName#$name(${paramKey(u.resolvedReceiverType, u.valueParameterSymbols)})" to "kotlin_function"
                    is FirEnumEntrySymbol -> "kotlin:$ownerName#$name" to "kotlin_enum_entry"
                    is FirPropertySymbol, is FirFieldSymbol -> {
                        val r = u.resolvedReceiverType?.let { render(it) + ";" } ?: ""
                        "kotlin:$ownerName#$r$name" to "kotlin_property"
                    }
                    else -> null
                }
            }
            else -> return null
        }
    }

    private fun isLocalKind(s: FirBasedSymbol<*>): Boolean = when (s) {
        is FirValueParameterSymbol, is FirTypeParameterSymbol -> true
        is FirPropertySymbol -> s.isLocal
        is FirVariableSymbol<*> -> s !is FirFieldSymbol && s.callableId?.isLocal == true
        else -> false
    }

    private fun localKind(s: FirBasedSymbol<*>): String = when (s) {
        is FirValueParameterSymbol -> "parameter"
        is FirTypeParameterSymbol -> "type_parameter"
        else -> "local_variable"
    }

    /** Where the target's class was loaded from, as RoteIndex writes origins. */
    fun originOf(s0: FirBasedSymbol<*>): String {
        var s = s0
        if (s is FirSyntheticPropertySymbol) s = s.syntheticProperty.getter.delegate.symbol
        if (s is FirBackingFieldSymbol) s = s.propertySymbol
        if (s is FirCallableSymbol<*>) s = s.fir.unwrapFakeOverrides().symbol
        val o = s.origin
        if (o is FirDeclarationOrigin.Source || o == FirDeclarationOrigin.Java.Source) return "self-source"
        val classFile: String? = when (s) {
            is FirTypeAliasSymbol -> when (val se = s.sourceElement) {
                is JvmPackagePartSource -> se.className.internalName + ".class"
                else -> outermost(s.classId).let { it.packageFqName.asString().replace('.', '/').let { p -> if (p.isEmpty()) "" else "$p/" } + it.relativeClassName.asString() + ".class" }
            }
            is FirClassLikeSymbol<*> -> outermost(s.classId).let { it.packageFqName.asString().replace('.', '/').let { p -> if (p.isEmpty()) "" else "$p/" } + it.relativeClassName.asString() + ".class" }
            is FirCallableSymbol<*> -> {
                val owner = s.callableId?.classId
                if (owner != null) outermost(owner).let { it.packageFqName.asString().replace('.', '/').let { p -> if (p.isEmpty()) "" else "$p/" } + it.relativeClassName.asString() + ".class" }
                else (s.containerSource as? JvmPackagePartSource)?.className?.internalName?.let { "$it.class" }
            }
            else -> null
        }
        if (classFile != null) {
            val jar = Collector.classIndex[classFile]
            if (jar != null) return "jar:file:$jar!/$classFile"
            if (isJava(s)) return "jrt:/$classFile"
        }
        return "builtin"
    }

    // ------------------------------------------------------------ recording

    private fun record(start: Int, len: Int, target: FirBasedSymbol<*>?, name: String) {
        if (start < 0 || len <= 0) return
        val key = start.toLong() * 100000 + len
        if (!recorded.add(key)) return
        val l = line(start)
        val occ = ArrayList<Any>(7)
        occ.add(path); occ.add(l + 1); occ.add(start - lineStarts[l] + 1); occ.add(len)
        if (target == null) {
            occ.add("unresolved:$name"); occ.add("unresolved"); occ.add(Collector.origin("unresolved"))
        } else if (isLocalKind(target)) {
            occ.add("local:" + (localDecls[target] ?: declAt(target) ?: "?$name"))
            occ.add(localKind(target)); occ.add(Collector.origin("self-source"))
        } else {
            val sym = symbol(target)
            if (sym == null) {
                occ.add("local-type:" + (declAt(target) ?: "?$name"))
                occ.add("local_type"); occ.add(Collector.origin("self-source"))
            } else {
                occ.add(sym.first); occ.add(sym.second); occ.add(Collector.origin(originOf(target)))
            }
        }
        Collector.add(occ)
    }

    private fun declAt(s: FirBasedSymbol<*>): String? {
        val src = s.source ?: return null
        if (src.kind !is KtRealSourceElementKind) return null
        val psi = (src as? KtPsiSourceElement)?.psi ?: return null
        if (psi.containingFile?.virtualFile?.path?.let { Path.of(it).toAbsolutePath().normalize() } !=
            file.sourceFile?.path?.let { Path.of(it).toAbsolutePath().normalize() }) return null
        val nameOffset = (psi as? org.jetbrains.kotlin.psi.KtNamedDeclaration)?.nameIdentifier?.textRange?.startOffset
        return at(nameOffset ?: src.startOffset)
    }

    private fun real(src: KtSourceElement?): Boolean = src != null && src.kind is KtRealSourceElementKind

    /** The identifier a reference source designates: the selector of `a.b`, the name of `a::b`. */
    private fun nameRange(src: KtSourceElement): Pair<Int, Int> {
        val psi = (src as? KtPsiSourceElement)?.psi
        val leaf: PsiElement? = when (psi) {
            is KtNameReferenceExpression -> psi.getReferencedNameElement()
            is KtDotQualifiedExpression -> (psi.selectorExpression as? KtNameReferenceExpression)?.getReferencedNameElement()
            is KtCallableReferenceExpression -> psi.callableReference.getReferencedNameElement()
            else -> psi
        }
        if (leaf != null) return leaf.textRange.startOffset to leaf.textRange.length
        return src.startOffset to (src.endOffset - src.startOffset)
    }

    private fun indexImport(imp: org.jetbrains.kotlin.fir.declarations.FirImport) {
        val r = imp as? FirResolvedImport ?: return
        val fq = r.importedFqName ?: return
        if (r.isAllUnder) {
            synchronized(Collector) { Collector.packageRefs++ }
            return
        }
        val psi = (imp.source as? KtPsiSourceElement)?.psi as? org.jetbrains.kotlin.psi.KtImportDirective ?: return
        val leaf = psi.importedReference?.let { ref ->
            when (ref) {
                is KtDotQualifiedExpression -> (ref.selectorExpression as? KtNameReferenceExpression)
                is KtNameReferenceExpression -> ref
                else -> null
            }
        }?.getReferencedNameElement() ?: return
        val parent = r.resolvedParentClassId
        val classId = if (parent != null) parent.createNestedClassId(fq.shortName()) else ClassId.topLevel(fq)
        val cls = session.symbolProvider.getClassLikeSymbolByClassId(classId)
        if (cls != null) {
            record(leaf.textRange.startOffset, leaf.textRange.length, cls, fq.shortName().asString())
        } else {
            synchronized(Collector) { Collector.importOverloadRefs++ } // callables: an overload set
        }
    }

    // ------------------------------------------------------------ types

    /** Walk a type reference's PSI alongside its resolved type, recording each classifier name. */
    private fun typeRef(ref: FirResolvedTypeRef) {
        val psi = (ref.source as? KtPsiSourceElement)?.psi
        val te: KtTypeElement? = when (psi) {
            is KtTypeReference -> psi.typeElement
            is KtTypeElement -> psi
            else -> null
        }
        if (te == null) return
        val type = ref.coneType
        val abbr = (type as? ConeClassLikeType)?.abbreviatedType ?: type
        typeElement(te, abbr)
    }

    private fun classifierSymbol(t: ConeKotlinType): FirBasedSymbol<*>? = when (val x = when (t) {
        is ConeFlexibleType -> t.lowerBound
        is ConeDefinitelyNotNullType -> t.original
        else -> t
    }) {
        // Local classes are not in the symbol provider; their lookup tag resolves them.
        is ConeClassLikeType -> x.lookupTag.toSymbol(session)
        is ConeTypeParameterType -> x.lookupTag.typeParameterSymbol
        else -> null
    }

    private fun typeElement(te0: KtTypeElement, t0: ConeKotlinType) {
        var te = te0
        while (te is KtNullableType) te = te.innerType ?: return
        val t = when (t0) {
            is ConeFlexibleType -> t0.lowerBound
            is ConeDefinitelyNotNullType -> t0.original
            else -> t0
        }
        when (te) {
            is KtUserType -> {
                val name = te.referenceExpression?.getReferencedNameElement() ?: return
                record(name.textRange.startOffset, name.textRange.length, classifierSymbol(t), te.referencedName ?: "?")
                // Outer qualifiers (`Outer.Inner`, never packages) name enclosing classes.
                var q = te.qualifier
                var id = (t as? ConeClassLikeType)?.lookupTag?.classId?.outerClassId
                while (q != null && id != null) {
                    val qn = q.referenceExpression?.getReferencedNameElement() ?: break
                    if (q.referencedName != id.shortClassName.asString()) break
                    record(qn.textRange.startOffset, qn.textRange.length,
                        session.symbolProvider.getClassLikeSymbolByClassId(id), q.referencedName ?: "?")
                    q = q.qualifier
                    id = id.outerClassId
                }
                if (q != null) synchronized(Collector) { Collector.packageRefs++ }
                val args = te.typeArgumentsAsTypes
                val targs = (t as? ConeClassLikeType)?.typeArguments ?: emptyArray()
                if (args.size == targs.size) {
                    for (i in args.indices) {
                        val a = args[i]?.typeElement ?: continue
                        val ta = (targs[i] as? ConeKotlinTypeProjection)?.type ?: continue
                        typeElement(a, ta)
                    }
                }
            }
            is KtFunctionType -> {
                val ct = t as? ConeClassLikeType ?: return
                val targs = ct.typeArguments.map { (it as? ConeKotlinTypeProjection)?.type }
                var i = 0
                val recv = te.receiverTypeReference
                if (recv != null) { recv.typeElement?.let { e -> targs.getOrNull(i)?.let { typeElement(e, it) } }; i++ }
                for (p in te.parameters) {
                    val pt = p.typeReference?.typeElement
                    val ta = targs.getOrNull(i)
                    if (pt != null && ta != null) typeElement(pt, ta)
                    i++
                }
                val ret = te.returnTypeReference?.typeElement
                val rt = targs.lastOrNull()
                if (ret != null && rt != null) typeElement(ret, rt)
            }
            else -> {}
        }
    }

    // ------------------------------------------------------------ KDoc

    /** KDoc and source span of a non-local source declaration, keyed like ClassFacts. */
    private fun document(d: FirDeclaration, src: KtSourceElement) {
        val sym: FirBasedSymbol<*> = when (d) {
            is FirRegularClass, is FirTypeAlias, is FirNamedFunction, is FirConstructor, is FirEnumEntry -> d.symbol
            is FirProperty -> if (d.isLocal) return else d.symbol
            else -> return
        }
        val psi = (src as? KtPsiSourceElement)?.psi as? org.jetbrains.kotlin.psi.KtDeclaration ?: return
        val key = symbol(sym) ?: return
        val kdoc = psi.docComment?.text?.let { cleanKDoc(it) }
        val start = psi.textRange.startOffset
        val end = psi.textRange.endOffset
        val ls = line(start)
        val le = line(end)
        val span = mapOf("file" to path, "begin" to listOf(ls + 1, start - lineStarts[ls] + 1),
            "end" to listOf(le + 1, end - lineStarts[le] + 1))
        val deprecated = psi.annotationEntries.any { it.shortName?.asString() == "Deprecated" }
        synchronized(Collector) {
            Collector.docs.putIfAbsent(key.first + "|" + key.second,
                mapOf("docs" to kdoc, "span" to span, "deprecated" to deprecated))
        }
    }

    private fun cleanKDoc(raw: String): String {
        var t = raw.removePrefix("/**").removeSuffix("*/")
        t = t.lines().joinToString("\n") { l ->
            val x = l.trimStart()
            if (x.startsWith("*")) x.removePrefix("*").removePrefix(" ") else l.trim()
        }
        return t.trim()
    }

    // ------------------------------------------------------------ visitor

    private inner class Visitor : FirVisitorVoid() {
        var inAssignmentLhs = false

        override fun visitElement(element: FirElement) {
            try {
                visit(element)
            } catch (e: Throwable) {
                // One element the indexer cannot name is counted, not allowed to drop the file.
                Collector.failure(path + "@" + (element.source?.startOffset ?: -1), e)
                element.acceptChildren(this)
            }
        }

        private fun visit(element: FirElement) {
            when (element) {
                is FirResolvedTypeRef -> {
                    if (element !is FirErrorTypeRef && real(element.source)) typeRef(element)
                    else if (element is FirErrorTypeRef && real(element.source)) {
                        val psi = (element.source as? KtPsiSourceElement)?.psi
                        val ute = ((psi as? KtTypeReference)?.typeElement ?: psi) as? KtUserType
                        val n = ute?.referenceExpression?.getReferencedNameElement()
                        if (n != null) record(n.textRange.startOffset, n.textRange.length, null, ute.referencedName ?: "?")
                    }
                    element.annotations.forEach { it.accept(this) }
                    return
                }
                is FirAnnotationCall -> {
                    element.annotationTypeRef.accept(this)
                    element.argumentList.acceptChildren(this)
                    return
                }
                is FirDelegatedConstructorCall -> {
                    // `class A : B()` is recorded at the supertype reference; explicit
                    // `this(...)` / `super(...)` calls name the constructor.
                    val src = element.calleeReference.source
                    (element.calleeReference as? org.jetbrains.kotlin.fir.references.FirNamedReference)?.let { if (real(src)) refAt(src!!, it) }
                    element.argumentList.acceptChildren(this)
                    return
                }
                is FirResolvedQualifier -> {
                    qualifier(element)
                    element.typeArguments.forEach { it.accept(this) }
                    return
                }
                is FirVariableAssignment -> {
                    val prev = inAssignmentLhs
                    inAssignmentLhs = true
                    element.lValue.accept(this)
                    inAssignmentLhs = prev
                    element.rValue.accept(this)
                    return
                }
                is FirResolvedNamedReference, is FirErrorNamedReference -> {
                    val src = element.source
                    // A simple name (`x`, `foo()`) is a qualified access whose callee
                    // reference carries this fake kind over the name's own source range.
                    if (real(src) || src?.kind == KtFakeSourceElementKind.ReferenceInAtomicQualifiedAccess) refAt(src!!, element as org.jetbrains.kotlin.fir.references.FirNamedReference)
                    else if (src != null) synchronized(Collector) { Collector.implicitRefs++ }
                }
                is FirDeclaration -> declare(element)
                else -> {}
            }
            element.acceptChildren(this)
        }

        private fun refAt(src: KtSourceElement, ref: org.jetbrains.kotlin.fir.references.FirNamedReference) {
            val (start, len) = nameRange(src)
            var target: FirBasedSymbol<*>? = (ref as? FirResolvedNamedReference)?.resolvedSymbol
            if (ref is FirErrorNamedReference) target = null
            if (target is FirSyntheticPropertySymbol && inAssignmentLhs) {
                target = target.syntheticProperty.setter?.delegate?.symbol ?: target
            }
            // A SAM constructor `Runnable { }` names the interface.
            if (target is FirNamedFunctionSymbol && target.origin == FirDeclarationOrigin.SamConstructor) {
                val cls = target.resolvedReturnType.let { classifierSymbol(it) }
                if (cls != null) target = cls
            }
            record(start, len, target, ref.name.asString())
        }

        private fun qualifier(q: FirResolvedQualifier) {
            val src = q.source ?: return
            if (!real(src)) return
            val sym = q.symbol ?: run { synchronized(Collector) { Collector.packageRefs++ }; return }
            val psi = (src as? KtPsiSourceElement)?.psi
            val leaf = when (psi) {
                is KtDotQualifiedExpression -> (psi.selectorExpression as? KtNameReferenceExpression)?.getReferencedNameElement()
                is KtNameReferenceExpression -> psi.getReferencedNameElement()
                else -> null
            } ?: return
            record(leaf.textRange.startOffset, leaf.textRange.length, sym, leaf.text)
            q.explicitParent?.let { qualifier(it) }
        }

        private fun declare(d: FirDeclaration) {
            val src = d.source ?: return
            if (!real(src)) return
            document(d, src)
            when (d) {
                is FirValueParameter, is FirTypeParameter -> localDecls.putIfAbsent(d.symbol, declAt(d.symbol) ?: return)
                is FirProperty -> if (d.isLocal) localDecls.putIfAbsent(d.symbol, declAt(d.symbol) ?: return)
                is FirVariable -> localDecls.putIfAbsent(d.symbol, declAt(d.symbol) ?: return)
                else -> {}
            }
        }
    }
}

private val FirResolvedQualifier.symbol: FirClassLikeSymbol<*>? get() = this.qualifierSymbol
