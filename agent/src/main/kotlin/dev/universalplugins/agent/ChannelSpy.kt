package dev.universalplugins.agent

import org.bukkit.entity.Player
import org.bukkit.plugin.messaging.PluginMessageListener
import java.io.ByteArrayInputStream
import java.io.DataInputStream

class ChannelSpy(private val agent: UplAgent, private val recorder: Recorder) : PluginMessageListener {

    fun register(channels: Collection<String>) {
        val messenger = agent.server.messenger
        for (channel in channels.distinct()) {
            Describe.safe {
                if (!messenger.isIncomingChannelRegistered(agent, channel)) messenger.registerIncomingPluginChannel(agent, channel, this)
            }
        }
    }

    override fun onPluginMessageReceived(channel: String, player: Player, message: ByteArray) {
        val fields = linkedMapOf<String, Any?>("channel" to channel, "player" to player.name, "bytes" to message.size)
        if (channel == "BungeeCord" || channel == "bungeecord:main") {
            fields["subchannel"] = Describe.safe { DataInputStream(ByteArrayInputStream(message)).readUTF() }
        }
        fields["preview"] = preview(message)
        recorder.add("plugin-message", fields)
    }

    private fun preview(data: ByteArray): String =
        data.take(64).joinToString("") { b -> val c = b.toInt() and 0xff; if (c in 32..126) c.toChar().toString() else "." } +
            if (data.size > 64) "…" else ""
}
