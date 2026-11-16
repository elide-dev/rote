package fx

typealias Handler<T> = (T) -> Unit
typealias Names = List<String>

/** Two colors. */
enum class Color { RED, GREEN }

open class Base<T>(val value: T) {
    open fun get(): T = value
    fun <R> map(f: (T) -> R): R = f(value)
    suspend fun load(block: suspend () -> T): T = block()
    inner class Inner(val x: Int)
    class Nested { fun n(): Int = 1 }
    companion object {
        const val K = 3
        fun make(s: String): Base<String> = Base(s)
    }
}

data class Point(val x: Int, val y: Int?)

class Derived : Base<String>("d"), Comparable<Derived> {
    override fun get(): String = "x"
    override fun compareTo(other: Derived): Int = 0
    var count: Int = 0
}

interface Shape { fun area(): Double }
object Registry { val shapes = mutableListOf<Shape>(); fun add(s: Shape) { shapes.add(s) } }

fun String.shout(times: Int = 1): String = this.uppercase().repeat(times)
val String.size2: Int get() = length * 2
fun handle(h: Handler<Int>, names: Names, vararg extra: Long, arr: Array<out CharSequence>?) {}
fun <T : Comparable<T>> maxOf2(a: T, b: T): T = if (a > b) a else b
fun withLambda(block: String.() -> Int): Int = "a".block()

/** The platform's name. */
expect fun platformName(): String
