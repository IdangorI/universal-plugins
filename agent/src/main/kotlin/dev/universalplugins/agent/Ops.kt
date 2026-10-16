package dev.universalplugins.agent

import com.google.gson.JsonElement
import com.google.gson.JsonObject
import dev.universalplugins.agent.Describe.location
import dev.universalplugins.agent.Describe.num
import dev.universalplugins.agent.Describe.safe
import org.bukkit.Bukkit
import org.bukkit.GameRule
import org.bukkit.Location
import org.bukkit.World
import org.bukkit.command.PluginIdentifiableCommand
import org.bukkit.configuration.ConfigurationSection
import org.bukkit.entity.Player
import org.bukkit.event.EventHandler
import org.bukkit.event.HandlerList
import org.bukkit.event.block.Action
import org.bukkit.event.inventory.ClickType
import org.bukkit.event.inventory.InventoryAction
import org.bukkit.event.inventory.InventoryClickEvent
import org.bukkit.event.inventory.InventoryType
import org.bukkit.event.player.PlayerInteractEvent
import org.bukkit.inventory.EquipmentSlot
import org.bukkit.plugin.Plugin
import java.io.File
import java.lang.management.ManagementFactory

class Ops(private val agent: UplAgent) {
    private val recorder get() = agent.recorder

    fun handle(op: String, a: JsonObject): Any? = when (op) {
        "ping" -> mapOf("agent" to agent.description.version, "server" to Bukkit.getName(), "version" to Bukkit.getVersion(),
            "folia" to Sync.folia, "events" to recorder.latest, "epoch" to recorder.epoch)
        "status" -> main { status() }
        "players" -> main { Bukkit.getOnlinePlayers().map { playerLine(it) } }
        "player" -> player(a).let { p -> Sync.call(agent, entity = p) { Describe.player(p) } }
        "gui" -> player(a).let { p -> Sync.call(agent, entity = p) { Describe.openView(p) ?: mapOf("open" to "none (only the player's own inventory)") } }
        "look" -> player(a).let { p -> Sync.call(agent, entity = p) { look(p) } }
        "block" -> block(a)
        "entities" -> entities(a)
        "world" -> main { world(a) }
        "plugins" -> main { Bukkit.getPluginManager().plugins.sortedBy { it.name.lowercase() }.map { pluginLine(it) } }
        "plugin" -> main { plugin(Inspector.plugin(a.str("name") ?: throw IllegalArgumentException("name required"))) }
        "config" -> main { config(a) }
        "files" -> files(a)
        "inspect" -> main {
            Inspector.inspect(a.str("target") ?: throw IllegalArgumentException("target required"), a.str("path"), a.int("depth") ?: 1, a.str("set"))
        }
        "events" -> events(a)
        "wait" -> waitFor(a)
        "perf" -> perf(a)
        "threads" -> threads(a)
        "trace" -> trace(a)
        "sudo" -> sudo(a)
        "click" -> click(a)
        "interact" -> interact(a)
        "perm" -> perm(a)
        else -> throw IllegalArgumentException("unknown op '$op'")
    }

    private fun <T> main(body: () -> T): T = Sync.call(agent, body = body)

    private fun JsonObject.value(key: String): JsonElement? = get(key)?.takeUnless { it.isJsonNull }
    private fun JsonObject.str(key: String): String? = value(key)?.asString
    private fun JsonObject.int(key: String): Int? = value(key)?.asInt
    private fun JsonObject.long(key: String): Long? = value(key)?.asLong
    private fun JsonObject.double(key: String): Double? = value(key)?.asDouble
    private fun JsonObject.bool(key: String): Boolean? = value(key)?.asBoolean
    private fun JsonObject.list(key: String): List<String> = value(key)?.let { v ->
        if (v.isJsonArray) v.asJsonArray.map { it.asString } else v.asString.split(',')
    }?.map { it.trim() }?.filter { it.isNotEmpty() } ?: emptyList()

    private fun player(a: JsonObject): Player {
        val name = a.str("name") ?: throw IllegalArgumentException("player name required")
        return Bukkit.getPlayerExact(name) ?: Bukkit.getOnlinePlayers().firstOrNull { it.name.equals(name, ignoreCase = true) }
            ?: throw IllegalArgumentException("player $name is not online (online: ${Bukkit.getOnlinePlayers().joinToString { it.name }.ifEmpty { "nobody" }})")
    }

    private fun playerLine(p: Player): Map<String, Any?> = linkedMapOf(
        "name" to p.name, "at" to location(p.location), "gamemode" to p.gameMode.name.lowercase(), "op" to p.isOp,
        "gui" to safe { Describe.openView(p)?.get("title") },
    ).filterValues { it != null }

    private fun pluginLine(p: Plugin): Map<String, Any?> = linkedMapOf(
        "name" to p.name, "version" to p.description.version, "enabled" to p.isEnabled,
        "depend" to p.description.depend.takeIf { it.isNotEmpty() }, "softdepend" to p.description.softDepend.takeIf { it.isNotEmpty() },
    ).filterValues { it != null }

    private fun status(): Map<String, Any?> {
        val runtime = Runtime.getRuntime()
        val plugins = Bukkit.getPluginManager().plugins
        return linkedMapOf(
            "server" to "${Bukkit.getName()} ${Bukkit.getVersion()}",
            "tps" to safe { Bukkit.getTPS().map { num(it) } },
            "mspt" to safe { num(Bukkit.getAverageTickTime()) },
            "memory_mb" to "${(runtime.totalMemory() - runtime.freeMemory()) shr 20}/${runtime.maxMemory() shr 20}",
            "uptime_s" to ManagementFactory.getRuntimeMXBean().uptime / 1000,
            "players" to Bukkit.getOnlinePlayers().map { it.name },
            "worlds" to Bukkit.getWorlds().map { w ->
                listOfNotNull(w.name, w.environment.name.lowercase(), safe { "entities=${w.entityCount}" }, safe { "chunks=${w.loadedChunks.size}" },
                    "players=${w.players.size}").joinToString(" ")
            },
            "plugins" to plugins.map { if (it.isEnabled) "${it.name} ${it.description.version}" else "${it.name} ${it.description.version} (DISABLED)" },
            "disabled" to plugins.filter { !it.isEnabled }.map { it.name }.takeIf { it.isNotEmpty() },
            "tasks" to safe { Bukkit.getScheduler().pendingTasks.groupingBy { it.owner.name }.eachCount() },
            "trace" to agent.tracer.enabled,
            "events" to recorder.latest,
        ).filterValues { it != null }
    }

    private fun look(p: Player): Map<String, Any?> = linkedMapOf(
        "player" to p.name, "eyes" to location(p.eyeLocation),
        "block" to safe { p.getTargetBlockExact(6)?.let { Describe.block(it) } },
        "face" to safe { p.getTargetBlockFace(6)?.name?.lowercase() },
        "entity" to safe { p.getTargetEntity(6)?.let { Describe.entity(it) } },
    ).filterValues { it != null }

    private fun at(a: JsonObject): Location? {
        val x = a.double("x") ?: return null
        val world = a.str("world")?.let { Bukkit.getWorld(it) ?: throw IllegalArgumentException("no world $it") } ?: Bukkit.getWorlds().first()
        return Location(world, x, a.double("y") ?: 64.0, a.double("z") ?: 0.0)
    }

    private fun block(a: JsonObject): Any? {
        val loc = at(a)
        if (loc != null) return Sync.call(agent, location = loc) { Describe.block(loc.block) }
        val p = player(a)
        return Sync.call(agent, entity = p) {
            val target = p.getTargetBlockExact(6) ?: throw IllegalArgumentException("${p.name} is not looking at a block within 6 blocks")
            Describe.block(target)
        }
    }

    private fun entities(a: JsonObject): Any? {
        val radius = (a.double("radius") ?: 16.0).coerceIn(1.0, 128.0)
        val limit = (a.int("limit") ?: 30).coerceIn(1, 200)
        val type = a.str("type")?.lowercase()
        val loc = at(a)
        val center = loc ?: player(a).location
        val near = a.str("name")?.takeIf { loc == null }?.let { player(a) }
        return Sync.call(agent, entity = near, location = if (near == null) center else null) {
            center.world.getNearbyEntities(center, radius, radius, radius)
                .filter { it != near && (type == null || it.type.name.lowercase() == type) }
                .sortedBy { it.location.distanceSquared(center) }
                .take(limit)
                .map { linkedMapOf<String, Any?>("distance" to num(it.location.distance(center))) + Describe.entity(it, brief = limit > 10) }
        }
    }

    @Suppress("UNCHECKED_CAST")
    private fun world(a: JsonObject): Map<String, Any?> {
        val world: World = a.str("world")?.let { Bukkit.getWorld(it) ?: throw IllegalArgumentException("no world $it") }
            ?: a.str("name")?.let { Bukkit.getPlayerExact(it)?.world } ?: Bukkit.getWorlds().first()
        val rules = world.gameRules.mapNotNull { name ->
            val rule = GameRule.getByName(name) as GameRule<Any>? ?: return@mapNotNull null
            val value = world.getGameRuleValue(rule)
            if (value != world.getGameRuleDefault(rule)) "$name=$value" else null
        }
        return linkedMapOf(
            "name" to world.name, "environment" to world.environment.name.lowercase(), "time" to world.time, "full_time" to world.fullTime,
            "weather" to if (world.isThundering) "thunder" else if (world.hasStorm()) "rain" else "clear",
            "difficulty" to world.difficulty.name.lowercase(), "pvp" to world.pvp, "spawn" to location(world.spawnLocation),
            "border" to safe { "${num(world.worldBorder.size)} around ${location(world.worldBorder.center)}" },
            "changed_gamerules" to rules, "players" to world.players.map { it.name },
            "entities" to safe { world.entityCount }, "chunks" to safe { world.loadedChunks.size },
        ).filterValues { it != null }
    }

    private fun plugin(p: Plugin): Map<String, Any?> {
        val d = p.description
        val listeners = HandlerList.getRegisteredListeners(p).groupBy { it.listener.javaClass }.map { (type, regs) ->
            val handlers = generateSequence(type as Class<*>) { it.superclass }.takeWhile { it != Any::class.java }
                .flatMap { c -> (safe { c.declaredMethods.toList() } ?: emptyList()).asSequence() }
                .mapNotNull { m ->
                    val h = m.getAnnotation(EventHandler::class.java) ?: return@mapNotNull null
                    val event = m.parameterTypes.firstOrNull()?.simpleName ?: "?"
                    "$event@${h.priority.name.lowercase()}${if (h.ignoreCancelled) "+ignoreCancelled" else ""} ${m.name}()"
                }.toList()
            linkedMapOf("class" to type.name, "handlers" to handlers.ifEmpty { listOf("${regs.size} registrations (custom executors)") })
        }
        val commands = safe {
            Bukkit.getServer().commandMap.knownCommands.values.distinct().filter { (it as? PluginIdentifiableCommand)?.plugin === p }.map { c ->
                listOfNotNull("/${c.name}", c.aliases.takeIf { it.isNotEmpty() }?.let { "aliases ${it.joinToString()}" },
                    c.permission?.let { "perm $it" }, c.usage.takeIf { it.isNotBlank() && it != "/<command>" }?.let { "usage $it" }).joinToString(" · ")
            }.sorted()
        }
        val perf = agent.tracer.stats.values.filter { it.plugin == p.name }.sortedByDescending { it.nanos.sum() }.take(8).map { s ->
            "${s.event} in ${s.listener.substringAfterLast('.')}: ${s.calls.sum()} calls, ${num(s.nanos.sum() / 1e6)} ms total, max ${num(s.max.get() / 1e6)} ms" +
                if (s.cancels.sum() > 0) ", cancelled ${s.cancels.sum()}×" else ""
        }
        return linkedMapOf(
            "name" to p.name, "version" to d.version, "enabled" to p.isEnabled, "main" to d.main, "api_version" to d.apiVersion,
            "authors" to d.authors.takeIf { it.isNotEmpty() }, "depend" to d.depend.takeIf { it.isNotEmpty() },
            "softdepend" to d.softDepend.takeIf { it.isNotEmpty() }, "folder" to p.dataFolder.path,
            "commands" to commands?.takeIf { it.isNotEmpty() }, "listeners" to listeners.takeIf { it.isNotEmpty() },
            "listener_time" to perf.takeIf { it.isNotEmpty() },
            "tasks" to safe { Bukkit.getScheduler().pendingTasks.filter { it.owner === p }.map { "#${it.taskId} ${if (it.isSync) "sync" else "async"}" } }
                ?.takeIf { it.isNotEmpty() },
            "services" to Bukkit.getServicesManager().getRegistrations(p).map { "${it.service.name} (${it.priority.name.lowercase()})" }.takeIf { it.isNotEmpty() },
            "permissions" to d.permissions.map { it.name }.takeIf { it.isNotEmpty() },
            "channels_in" to Bukkit.getMessenger().getIncomingChannels(p).toList().takeIf { it.isNotEmpty() },
            "channels_out" to Bukkit.getMessenger().getOutgoingChannels(p).toList().takeIf { it.isNotEmpty() },
            "files" to listing(p.dataFolder, p.dataFolder, 2, 40).takeIf { it.isNotEmpty() },
        ).filterValues { it != null }
    }

    private fun config(a: JsonObject): Map<String, Any?> {
        val p = Inspector.plugin(a.str("plugin") ?: throw IllegalArgumentException("plugin required"))
        val config = p.config
        val path = a.str("path")
        val value: Any? = if (path.isNullOrBlank()) config.saveToString() else when (val v = config.get(path)) {
            is ConfigurationSection -> v.getValues(true).mapValues { Inspector.short(it.value) }
            null -> throw IllegalArgumentException("${p.name} config has no '$path'; top-level keys: ${config.getKeys(false).joinToString()}")
            else -> Inspector.render(v, 1)
        }
        return linkedMapOf("plugin" to p.name, "path" to (path ?: ""), "note" to "in-memory getConfig(); may differ from the file on disk",
            "value" to if (value is String && value.length > 20_000) value.take(20_000) + "\n… truncated" else value)
    }

    private fun files(a: JsonObject): Map<String, Any?> {
        val p = Inspector.plugin(a.str("plugin") ?: throw IllegalArgumentException("plugin required"))
        val base = p.dataFolder.canonicalFile
        val target = File(base, a.str("path") ?: "").canonicalFile
        if (!target.path.startsWith(base.path)) throw IllegalArgumentException("path leaves the plugin folder")
        if (!target.exists()) throw IllegalArgumentException("${target.path} does not exist")
        if (target.isDirectory) return mapOf("dir" to target.path, "files" to listing(base, target, 3, 300))
        val bytes = target.readBytes()
        val text = String(bytes.copyOf(minOf(bytes.size, 64 * 1024)), Charsets.UTF_8)
        return mapOf("file" to target.path, "size" to bytes.size, "content" to text + if (bytes.size > 64 * 1024) "\n… truncated" else "")
    }

    private fun listing(base: File, dir: File, depth: Int, limit: Int): List<String> =
        dir.walkTopDown().maxDepth(depth).filter { it != dir }.take(limit).map { f ->
            val rel = f.relativeTo(base).invariantSeparatorsPath
            if (f.isDirectory) "$rel/" else "$rel (${f.length()} B)"
        }.toList()

    private fun matcher(a: JsonObject): (Map<String, Any?>) -> Boolean {
        val types = a.list("types").toSet()
        val grep = a.str("grep")?.let { Regex(it, RegexOption.IGNORE_CASE) }
        val player = a.str("player")?.lowercase()
        return { r ->
            (types.isEmpty() || r["type"] in types) && (player == null || r.values.any { it is String && it.lowercase().startsWith(player) }) &&
                (grep == null || grep.containsMatchIn(Bridge.GSON.toJson(r)))
        }
    }

    private fun events(a: JsonObject): Map<String, Any?> {
        val since = a.long("since") ?: 0L
        val (records, last) = recorder.since(since, (a.int("limit") ?: 100).coerceIn(1, 2000), matcher(a))
        return linkedMapOf("epoch" to recorder.epoch, "next" to last, "oldest" to recorder.oldest(), "events" to records)
    }

    private fun waitFor(a: JsonObject): Map<String, Any?> {
        val since = a.long("since") ?: recorder.latest
        val timeout = (a.long("timeout_ms") ?: 30_000L).coerceIn(100L, 120_000L)
        val hit = recorder.await(since, timeout, matcher(a))
        return linkedMapOf("epoch" to recorder.epoch, "next" to recorder.latest, "event" to hit, "timeout" to (hit == null))
    }

    private fun perf(a: JsonObject): Map<String, Any?> {
        if (a.bool("reset") == true) agent.tracer.stats.clear()
        val top = agent.tracer.stats.values.sortedByDescending { it.nanos.sum() }.take((a.int("limit") ?: 15).coerceIn(1, 100)).map { s ->
            linkedMapOf("plugin" to s.plugin, "listener" to s.listener, "event" to s.event, "calls" to s.calls.sum(),
                "total_ms" to num(s.nanos.sum() / 1e6), "avg_us" to num(s.nanos.sum() / 1e3 / maxOf(1, s.calls.sum())),
                "max_ms" to num(s.max.get() / 1e6), "cancels" to s.cancels.sum())
        }
        return linkedMapOf("tps" to safe { Bukkit.getTPS().map { num(it) } }, "mspt" to safe { num(Bukkit.getAverageTickTime()) },
            "trace" to agent.tracer.enabled, "listeners" to top).filterValues { it != null }
    }

    private fun threads(a: JsonObject): Map<String, Any?> {
        val bean = ManagementFactory.getThreadMXBean()
        val filter = a.str("filter")?.lowercase()
        val deadlocked = bean.findDeadlockedThreads()?.toSet() ?: emptySet()
        val infos = bean.dumpAllThreads(true, true).filter { info ->
            val name = info.threadName.lowercase()
            info.threadId in deadlocked || when (filter) {
                null, "" -> name == "server thread" || name.startsWith("region scheduler") || name.contains("watchdog")
                "all" -> true
                else -> name.contains(filter)
            }
        }
        val limit = (a.int("frames") ?: 30).coerceIn(1, 200)
        return linkedMapOf("deadlocked" to deadlocked.size, "threads" to infos.map { info ->
            linkedMapOf("name" to info.threadName, "state" to info.threadState.name.lowercase(),
                "waiting_on" to info.lockName?.let { lock -> lock + (info.lockOwnerName?.let { " held by $it" } ?: "") },
                "deadlocked" to (info.threadId in deadlocked).takeIf { it },
                "frames" to info.stackTrace.take(limit).map { it.toString() }).filterValues { it != null }
        })
    }

    private fun trace(a: JsonObject): Map<String, Any?> {
        a.bool("on")?.let { on -> main { agent.tracer.toggle(on) } }
        a.double("slow_ms")?.let { agent.tracer.slowNanos = (it * 1e6).toLong() }
        return mapOf("trace" to agent.tracer.enabled, "slow_ms" to num(agent.tracer.slowNanos / 1e6))
    }

    private fun sudo(a: JsonObject): Map<String, Any?> {
        val p = player(a)
        val text = a.str("text") ?: throw IllegalArgumentException("text required")
        val before = recorder.latest
        Sync.call(agent, entity = p) { p.chat(text) }
        return mapOf("player" to p.name, "sent" to text, "since" to before)
    }

    private fun click(a: JsonObject): Map<String, Any?> {
        val p = player(a)
        val slot = a.int("slot") ?: throw IllegalArgumentException("slot required")
        val click = runCatching { ClickType.valueOf((a.str("click") ?: "left").uppercase()) }.getOrElse {
            throw IllegalArgumentException("click must be one of ${ClickType.values().joinToString { it.name.lowercase() }}")
        }
        val key = a.int("key") ?: -1
        return Sync.call(agent, entity = p) {
            val view = p.openInventory
            val type = Views.slotType(view, slot) as InventoryType.SlotType?
                ?: throw IllegalArgumentException("slot $slot is outside the open view")
            val current = Views.item(view, slot)
            val cursor = p.itemOnCursor
            val action = when (click) {
                ClickType.LEFT -> if (current != null && !current.type.isAir) InventoryAction.PICKUP_ALL else if (!cursor.type.isAir) InventoryAction.PLACE_ALL else InventoryAction.NOTHING
                ClickType.RIGHT -> if (current != null && !current.type.isAir) InventoryAction.PICKUP_HALF else if (!cursor.type.isAir) InventoryAction.PLACE_ONE else InventoryAction.NOTHING
                ClickType.SHIFT_LEFT, ClickType.SHIFT_RIGHT -> InventoryAction.MOVE_TO_OTHER_INVENTORY
                ClickType.DROP -> InventoryAction.DROP_ONE_SLOT
                ClickType.CONTROL_DROP -> InventoryAction.DROP_ALL_SLOT
                ClickType.DOUBLE_CLICK -> InventoryAction.COLLECT_TO_CURSOR
                ClickType.NUMBER_KEY -> InventoryAction.HOTBAR_SWAP
                ClickType.MIDDLE -> InventoryAction.CLONE_STACK
                else -> InventoryAction.UNKNOWN
            }
            val event = if (click == ClickType.NUMBER_KEY) InventoryClickEvent(view, type, slot, click, action, key.coerceIn(0, 8))
            else InventoryClickEvent(view, type, slot, click, action)
            Bukkit.getPluginManager().callEvent(event)
            linkedMapOf("simulated" to true, "slot" to slot, "click" to click.name.lowercase(), "action" to action.name.lowercase(),
                "item" to Describe.item(current), "cancelled" to event.isCancelled, "result" to event.result.name.lowercase(),
                "gui_after" to (Describe.openView(p)?.get("title") ?: "closed"),
                "note" to "plugin listeners ran on a synthetic InventoryClickEvent; vanilla did not move items (use the game client or a bot for real clicks)")
        }
    }

    private fun interact(a: JsonObject): Map<String, Any?> {
        val p = player(a)
        val left = a.str("action")?.lowercase()?.startsWith("l") == true
        val hand = if (a.str("hand")?.lowercase()?.startsWith("off") == true) EquipmentSlot.OFF_HAND else EquipmentSlot.HAND
        return Sync.call(agent, entity = p) {
            val block = if (a.bool("air") == true) null else p.getTargetBlockExact(5)
            val action = when {
                block != null && left -> Action.LEFT_CLICK_BLOCK
                block != null -> Action.RIGHT_CLICK_BLOCK
                left -> Action.LEFT_CLICK_AIR
                else -> Action.RIGHT_CLICK_AIR
            }
            val item = if (hand == EquipmentSlot.HAND) p.inventory.itemInMainHand else p.inventory.itemInOffHand
            val event = PlayerInteractEvent(p, action, item.takeUnless { it.type.isAir }, block, block?.let { safe { p.getTargetBlockFace(5) } } ?: org.bukkit.block.BlockFace.SELF, hand)
            Bukkit.getPluginManager().callEvent(event)
            linkedMapOf("simulated" to true, "action" to action.name.lowercase(), "block" to block?.let { "${it.type.name.lowercase()} @ ${Describe.blockPos(it)}" },
                "item" to Describe.item(item), "block_use" to event.useInteractedBlock().name.lowercase(), "item_use" to event.useItemInHand().name.lowercase(),
                "note" to "plugin listeners ran on a synthetic PlayerInteractEvent; vanilla behaviour was not applied").filterValues { it != null }
        }
    }

    private fun perm(a: JsonObject): Map<String, Any?> {
        val p = player(a)
        val node = a.str("permission") ?: throw IllegalArgumentException("permission required")
        val value = a.str("value")?.lowercase() ?: "true"
        return Sync.call(agent, entity = p) {
            val attachment = agent.attachments.getOrPut(p.uniqueId) { p.addAttachment(agent) }
            when (value) {
                "unset", "default", "remove" -> attachment.unsetPermission(node)
                "true", "false" -> attachment.setPermission(node, value == "true")
                else -> throw IllegalArgumentException("value must be true, false or unset")
            }
            p.recalculatePermissions()
            p.updateCommands()
            mapOf("player" to p.name, "permission" to node, "set" to value, "has_now" to p.hasPermission(node),
                "note" to "set through a permission attachment; a permissions plugin may still override it")
        }
    }
}
