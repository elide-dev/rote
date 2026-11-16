package fx

actual fun platformName(): String = "jvm"

inline fun <reified T> typeName(): String = T::class.java.name

@JvmName("jvmOnly")
fun onJvm(x: Int): Int = x
