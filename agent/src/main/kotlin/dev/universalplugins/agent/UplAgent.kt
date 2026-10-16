package dev.universalplugins.agent

import com.google.gson.GsonBuilder
import org.bukkit.permissions.PermissionAttachment
import org.bukkit.plugin.java.JavaPlugin
import java.io.File
import java.security.SecureRandom
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap

class UplAgent : JavaPlugin() {
    lateinit var recorder: Recorder
        private set
    lateinit var tracer: Tracer
        private set
    lateinit var logTap: LogTap
        private set
    val attachments = ConcurrentHashMap<UUID, PermissionAttachment>()
    private var bridge: Bridge? = null
    private val endpoint get() = File(dataFolder, "agent.json")

    override fun onEnable() {
        recorder = Recorder(capacity = 4000)
        logTap = LogTap(recorder).also { it.install() }
        tracer = Tracer(this, recorder, enabled = System.getProperty("upl.agent.trace", "on") != "off")
        server.pluginManager.registerEvents(Watch(this, recorder), this)
        ChannelSpy(this, recorder).register(listOf("BungeeCord"))
        Sync.repeat(this, 100L) { tracer.wrapAll() }

        val token = System.getProperty("upl.agent.token")?.takeIf { it.length >= 16 } ?: randomToken()
        val port = System.getProperty("upl.agent.port")?.toIntOrNull() ?: 0
        val started = Bridge(this, port, token)
        started.start()
        bridge = started
        dataFolder.mkdirs()
        val info = mapOf("port" to started.port, "token" to token, "version" to description.version,
            "started" to System.currentTimeMillis(), "folia" to Sync.folia)
        endpoint.writeText(GsonBuilder().setPrettyPrinting().create().toJson(info))
        logger.info("Listening on 127.0.0.1:${started.port} for the upl CLI (folia=${Sync.folia}, trace=${tracer.enabled})")
    }

    override fun onDisable() {
        bridge?.close()
        bridge = null
        runCatching { tracer.unwrapAll() }
        runCatching { logTap.uninstall() }
        attachments.values.forEach { runCatching { it.remove() } }
        attachments.clear()
        endpoint.delete()
    }

    private fun randomToken(): String {
        val bytes = ByteArray(24)
        SecureRandom().nextBytes(bytes)
        return bytes.joinToString("") { "%02x".format(it) }
    }
}
