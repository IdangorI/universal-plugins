package dev.universalplugins.agent

import org.bukkit.entity.Entity
import org.bukkit.event.Cancellable
import org.bukkit.event.Event
import org.bukkit.event.EventHandler
import org.bukkit.event.EventPriority
import org.bukkit.event.HandlerList
import org.bukkit.event.block.BlockEvent
import org.bukkit.event.entity.EntityEvent
import org.bukkit.event.inventory.InventoryInteractEvent
import org.bukkit.event.player.PlayerEvent
import org.bukkit.plugin.EventExecutor
import org.bukkit.plugin.RegisteredListener
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.LongAdder

class Tracer(private val agent: UplAgent, private val recorder: Recorder, enabled: Boolean) {
    @Volatile
    var enabled: Boolean = enabled
        private set
    @Volatile
    var slowNanos: Long = 20_000_000L

    class Stat(val plugin: String, val listener: String, val event: String) {
        val calls = LongAdder()
        val nanos = LongAdder()
        val max = AtomicLong()
        val cancels = LongAdder()
    }

    val stats = ConcurrentHashMap<String, Stat>()
    private val methods = ConcurrentHashMap<String, String>()

    private class Traced(val inner: RegisteredListener, private val tracer: Tracer) :
        RegisteredListener(inner.listener, NOOP, inner.priority, inner.plugin, inner.isIgnoringCancelled) {
        override fun callEvent(event: Event) {
            val before = cancelledOf(event)
            val start = System.nanoTime()
            try {
                inner.callEvent(event)
            } finally {
                tracer.after(this, event, before, cancelledOf(event), System.nanoTime() - start)
            }
        }
    }

    fun toggle(value: Boolean) {
        enabled = value
        if (value) wrapAll() else unwrapAll()
    }

    fun wrapAll() {
        if (!enabled) return
        for (list in HandlerList.getHandlerLists()) {
            synchronized(list) {
                val current = list.registeredListeners
                if (current.none { it !is Traced && it.plugin !== agent }) return@synchronized
                current.forEach { list.unregister(it) }
                current.forEach { list.register(if (it is Traced || it.plugin === agent) it else Traced(it, this)) }
            }
        }
    }

    fun unwrapAll() {
        for (list in HandlerList.getHandlerLists()) {
            synchronized(list) {
                val current = list.registeredListeners
                if (current.none { it is Traced }) return@synchronized
                current.forEach { list.unregister(it) }
                current.forEach { list.register(if (it is Traced) it.inner else it) }
            }
        }
    }

    private fun after(listener: Traced, event: Event, before: Boolean, after: Boolean, nanos: Long) {
        val plugin = listener.plugin.name
        val type = listener.listener.javaClass.name
        val stat = stats.computeIfAbsent("$plugin|$type|${event.eventName}") { Stat(plugin, type, event.eventName) }
        stat.calls.increment()
        stat.nanos.add(nanos)
        stat.max.accumulateAndGet(nanos, ::maxOf)
        if (before != after) {
            if (after) stat.cancels.increment()
            recorder.add(if (after) "cancelled" else "uncancelled", linkedMapOf(
                "event" to event.eventName, "by" to plugin, "listener" to describe(listener, event),
                "priority" to listener.priority.name.lowercase(), "subject" to subject(event)))
        }
        if (nanos >= slowNanos) {
            recorder.add("slow-listener", linkedMapOf("event" to event.eventName, "by" to plugin, "listener" to describe(listener, event),
                "ms" to Describe.num(nanos / 1e6), "thread" to Thread.currentThread().name))
        }
    }

    private fun describe(listener: RegisteredListener, event: Event): String {
        val type = listener.listener.javaClass
        val key = "${type.name}|${event.javaClass.name}|${listener.priority}"
        return methods.computeIfAbsent(key) { handlerMethods(type, event.javaClass, listener.priority)?.let { "${type.name}#$it" } ?: type.name }
    }

    private fun handlerMethods(type: Class<*>, eventType: Class<*>, priority: EventPriority): String? {
        val names = generateSequence(type) { it.superclass }.takeWhile { it != Any::class.java }.flatMap { c ->
            Describe.safe { c.declaredMethods.toList() } ?: emptyList()
        }.filter { m ->
            val annotation = m.getAnnotation(EventHandler::class.java)
            annotation != null && annotation.priority == priority && m.parameterCount == 1 && m.parameterTypes[0].isAssignableFrom(eventType)
        }.map { it.name }.distinct().toList()
        return names.takeIf { it.isNotEmpty() }?.joinToString("|")
    }

    companion object {
        private val NOOP = EventExecutor { _, _ -> }

        fun cancelledOf(event: Event): Boolean = try {
            (event as? Cancellable)?.isCancelled ?: false
        } catch (t: Throwable) {
            false
        }

        fun subject(event: Event): String? = Describe.safe {
            when (event) {
                is PlayerEvent -> event.player.name
                is InventoryInteractEvent -> event.whoClicked.name
                is EntityEvent -> entityName(event.entity)
                is BlockEvent -> "${event.block.type.name.lowercase()} @ ${Describe.blockPos(event.block)}"
                else -> null
            }
        }

        private fun entityName(entity: Entity): String =
            if (entity is org.bukkit.entity.Player) entity.name else "${entity.type.name.lowercase()}#${entity.entityId}"
    }
}
