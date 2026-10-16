package dev.universalplugins.agent

import org.apache.logging.log4j.Level
import org.apache.logging.log4j.LogManager
import org.apache.logging.log4j.core.LogEvent
import org.apache.logging.log4j.core.Logger
import org.apache.logging.log4j.core.appender.AbstractAppender
import org.apache.logging.log4j.core.config.Property
import org.bukkit.Bukkit
import java.util.Collections
import java.util.IdentityHashMap

class LogTap(private val recorder: Recorder) {
    private var appender: AbstractAppender? = null
    private val seen: MutableMap<Throwable, Boolean> = Collections.synchronizedMap(object : IdentityHashMap<Throwable, Boolean>() {})
    private val order = ArrayDeque<Throwable>()

    fun remember(error: Throwable) {
        val root = root(error)
        synchronized(order) {
            seen[root] = true
            order.addLast(root)
            while (order.size > 64) seen.remove(order.removeFirst())
        }
    }

    fun install(): Boolean = try {
        val tap = object : AbstractAppender("UplAgentTap", null, null, true, Property.EMPTY_ARRAY) {
            override fun append(event: LogEvent) {
                try {
                    record(event)
                } catch (ignored: Throwable) {
                }
            }
        }
        tap.start()
        (LogManager.getRootLogger() as Logger).addAppender(tap)
        appender = tap
        true
    } catch (t: Throwable) {
        false
    }

    fun uninstall() {
        val tap = appender ?: return
        runCatching { (LogManager.getRootLogger() as Logger).removeAppender(tap) }
        runCatching { tap.stop() }
        appender = null
    }

    private fun record(event: LogEvent) {
        val thrown = event.thrown
        if (thrown == null && !event.level.isMoreSpecificThan(Level.ERROR)) return
        if (thrown != null && !event.level.isMoreSpecificThan(Level.WARN)) return
        val message = event.message?.formattedMessage ?: ""
        if (message.startsWith("[UplAgent]")) return
        if (thrown == null) {
            recorder.add("error", linkedMapOf("logger" to event.loggerName?.substringAfterLast('.'), "message" to message.take(500),
                "plugin" to pluginFromMessage(message)))
            return
        }
        val root = root(thrown)
        if (seen.containsKey(root)) return
        remember(thrown)
        recorder.add("exception", linkedMapOf(
            "plugin" to (pluginOf(thrown) ?: pluginFromMessage(message)),
            "where" to "log",
            "message" to message.take(300),
            "error" to "${root.javaClass.name}: ${root.message ?: ""}",
            "trace" to Watch.trace(thrown),
        ))
    }

    private fun root(error: Throwable): Throwable {
        var current = error
        val visited = HashSet<Throwable>()
        while (current.cause != null && visited.add(current)) current = current.cause!!
        return current
    }

    private fun pluginFromMessage(message: String): String? {
        val tag = Regex("""^\[([\w-]+)]""").find(message)?.groupValues?.get(1) ?: return null
        return Bukkit.getPluginManager().getPlugin(tag)?.name
    }

    private fun pluginOf(error: Throwable): String? {
        val packages = Bukkit.getPluginManager().plugins.filter { it.name != "UplAgent" }.mapNotNull { p ->
            p.description.main.substringBeforeLast('.', "").takeIf { it.count { c -> c == '.' } >= 1 }?.let { it to p.name }
        }
        val chain = generateSequence(error) { it.cause }.take(10).toList().reversed()
        for (t in chain) {
            for (frame in t.stackTrace) {
                packages.firstOrNull { frame.className.startsWith(it.first + ".") }?.let { return it.second }
            }
        }
        return null
    }
}
