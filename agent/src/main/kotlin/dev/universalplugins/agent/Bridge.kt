package dev.universalplugins.agent

import com.google.gson.Gson
import com.google.gson.GsonBuilder
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.io.BufferedReader
import java.io.IOException
import java.io.InputStreamReader
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.security.MessageDigest
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

class Bridge(private val agent: UplAgent, port: Int, private val token: String) {
    private val socket = ServerSocket(port, 50, InetAddress.getLoopbackAddress())
    private val pool: ExecutorService = Executors.newCachedThreadPool { r -> Thread(r, "UplAgent-request").apply { isDaemon = true } }
    private val ops = Ops(agent)
    @Volatile
    private var running = true
    val port: Int get() = socket.localPort

    fun start() {
        Thread({ acceptLoop() }, "UplAgent-accept").apply { isDaemon = true }.start()
    }

    fun close() {
        running = false
        runCatching { socket.close() }
        pool.shutdownNow()
    }

    private fun acceptLoop() {
        while (running) {
            val client = try {
                socket.accept()
            } catch (e: IOException) {
                if (!running) return else continue
            }
            pool.execute { handle(client) }
        }
    }

    private fun handle(client: Socket) {
        client.use { s ->
            s.soTimeout = 15_000
            val line = try {
                BufferedReader(InputStreamReader(s.getInputStream(), Charsets.UTF_8)).readLine()
            } catch (e: IOException) {
                null
            } ?: return
            val reply = JsonObject()
            try {
                val request = JsonParser.parseString(line).asJsonObject
                val given = request.get("token")?.asString ?: ""
                if (!MessageDigest.isEqual(given.toByteArray(), token.toByteArray())) throw SecurityException("bad token")
                val op = request.get("op")?.asString ?: throw IllegalArgumentException("missing op")
                reply.addProperty("ok", true)
                reply.add("result", GSON.toJsonTree(ops.handle(op, request)))
            } catch (t: Throwable) {
                reply.addProperty("ok", false)
                reply.addProperty("error", describe(t))
            }
            runCatching {
                s.getOutputStream().apply {
                    write((GSON.toJson(reply) + "\n").toByteArray(Charsets.UTF_8))
                    flush()
                }
            }
        }
    }

    private fun describe(t: Throwable): String {
        val root = generateSequence(t) { it.cause }.last()
        val name = root.javaClass.simpleName
        return if (root.message.isNullOrBlank()) name else if (root is IllegalArgumentException || root is IllegalStateException) root.message!! else "$name: ${root.message}"
    }

    companion object {
        val GSON: Gson = GsonBuilder().disableHtmlEscaping().create()
    }
}
