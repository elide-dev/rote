package u

import fx.Base
import fx.Color
import fx.Derived
import fx.Handler
import fx.Point
import fx.Registry
import fx.Shape
import fx.handle
import fx.maxOf2
import fx.platformName
import fx.shout
import fx.size2
import fx.typeName
import fx.withLambda
import java.util.concurrent.atomic.AtomicInteger

class Sq(private val s: Double) : Shape {
    override fun area(): Double = s * s
}

suspend fun demo(d: Derived, b: Base<Int>, h: Handler<Int>): String {
    val p = Point(1, null)
    val c = Color.RED
    val v = d.get() + b.get() + Base.K + Base.make("q").value
    val inner = b.Inner(3)
    d.count = d.count + 1
    Registry.add(Sq(2.0))
    val s = "hi".shout(2) + "x".size2
    handle(h, listOf("a"), 1L, 2L, arr = null)
    val m = maxOf2(1, 2)
    val t = typeName<Derived>()
    val w = withLambda { length }
    val ai = AtomicInteger(5)
    ai.incrementAndGet()
    val th = Thread { println(ai.get()) }
    th.name = "t"
    val r = b.load { 4 }
    val q = J.twice(Color.valueOf("GREEN").ordinal)
    return v + s + m + t + w + th.name + r + inner.x + p.copy(x = 2).x + c + platformName() + q
}
