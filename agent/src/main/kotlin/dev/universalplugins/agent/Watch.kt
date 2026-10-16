package dev.universalplugins.agent

import com.destroystokyo.paper.event.server.ServerExceptionEvent
import com.destroystokyo.paper.exception.ServerCommandException
import com.destroystokyo.paper.exception.ServerEventException
import com.destroystokyo.paper.exception.ServerPluginException
import com.destroystokyo.paper.exception.ServerSchedulerException
import dev.universalplugins.agent.Describe.blockPos
import dev.universalplugins.agent.Describe.item
import dev.universalplugins.agent.Describe.location
import dev.universalplugins.agent.Describe.num
import dev.universalplugins.agent.Describe.safe
import dev.universalplugins.agent.Describe.text
import io.papermc.paper.event.player.AsyncChatEvent
import org.bukkit.command.RemoteConsoleCommandSender
import org.bukkit.entity.Player
import org.bukkit.event.Event
import org.bukkit.event.EventHandler
import org.bukkit.event.EventPriority
import org.bukkit.event.Listener
import org.bukkit.event.block.Action
import org.bukkit.event.block.BlockBreakEvent
import org.bukkit.event.block.BlockPlaceEvent
import org.bukkit.event.entity.EntityDamageByEntityEvent
import org.bukkit.event.entity.EntityDamageEvent
import org.bukkit.event.entity.PlayerDeathEvent
import org.bukkit.event.inventory.InventoryClickEvent
import org.bukkit.event.inventory.InventoryCloseEvent
import org.bukkit.event.inventory.InventoryDragEvent
import org.bukkit.event.inventory.InventoryOpenEvent
import org.bukkit.event.player.AsyncPlayerPreLoginEvent
import org.bukkit.event.player.PlayerChangedWorldEvent
import org.bukkit.event.player.PlayerCommandPreprocessEvent
import org.bukkit.event.player.PlayerDropItemEvent
import org.bukkit.event.player.PlayerGameModeChangeEvent
import org.bukkit.event.player.PlayerInteractEntityEvent
import org.bukkit.event.player.PlayerInteractEvent
import org.bukkit.event.player.PlayerJoinEvent
import org.bukkit.event.player.PlayerKickEvent
import org.bukkit.event.player.PlayerQuitEvent
import org.bukkit.event.player.PlayerRespawnEvent
import org.bukkit.event.player.PlayerTeleportEvent
import org.bukkit.event.server.PluginDisableEvent
import org.bukkit.event.server.PluginEnableEvent
import org.bukkit.event.server.ServerCommandEvent
import org.bukkit.event.server.ServerLoadEvent

class Watch(private val agent: UplAgent, private val recorder: Recorder) : Listener {

    private fun add(type: String, vararg fields: Pair<String, Any?>) = recorder.add(type, linkedMapOf(*fields))

    private fun cancelled(event: Event): Boolean? = (event as? org.bukkit.event.Cancellable)?.isCancelled?.takeIf { it }

    @EventHandler(priority = EventPriority.MONITOR)
    fun onLoad(event: ServerLoadEvent) {
        add("server", "what" to "loaded (${event.type.name.lowercase()})")
        agent.tracer.wrapAll()
        ChannelSpy(agent, recorder).register(agent.server.messenger.incomingChannels.toList())
    }

    @EventHandler(priority = EventPriority.MONITOR)
    fun onPluginEnable(event: PluginEnableEvent) {
        if (event.plugin !== agent) add("plugin", "plugin" to event.plugin.name, "what" to "enabled")
    }

    @EventHandler(priority = EventPriority.MONITOR)
    fun onPluginDisable(event: PluginDisableEvent) {
        if (event.plugin !== agent) add("plugin", "plugin" to event.plugin.name, "what" to "disabled")
    }

    @EventHandler(priority = EventPriority.MONITOR)
    fun onException(event: ServerExceptionEvent) {
        safe {
            val ex = event.exception
            val cause = ex.cause ?: ex
            agent.logTap.remember(ex)
            val fields = linkedMapOf<String, Any?>(
                "plugin" to (ex as? ServerPluginException)?.responsiblePlugin?.name,
                "where" to ex.javaClass.simpleName.removePrefix("Server").removeSuffix("Exception").lowercase(),
                "message" to (ex.message ?: ""),
                "error" to "${cause.javaClass.name}: ${cause.message ?: ""}",
                "trace" to trace(cause),
            )
            when (ex) {
                is ServerEventException -> {
                    fields["event"] = ex.event.eventName
                    fields["listener"] = ex.listener.javaClass.name
                }
                is ServerCommandException -> {
                    fields["command"] = "/${ex.command.name} ${ex.arguments.joinToString(" ")}".trim()
                    fields["sender"] = ex.commandSender.name
                }
                is ServerSchedulerException -> fields["task"] = "#${ex.task.taskId}"
            }
            recorder.add("exception", fields)
        }
    }

    @EventHandler(priority = EventPriority.MONITOR)
    fun onPreLogin(event: AsyncPlayerPreLoginEvent) {
        if (event.loginResult != AsyncPlayerPreLoginEvent.Result.ALLOWED) {
            add("login", "player" to event.name, "result" to event.loginResult.name.lowercase(), "message" to text(event.kickMessage()))
        }
    }

    @EventHandler(priority = EventPriority.MONITOR)
    fun onJoin(event: PlayerJoinEvent) = add("join", "player" to event.player.name, "at" to location(event.player.location))

    @EventHandler(priority = EventPriority.MONITOR)
    fun onQuit(event: PlayerQuitEvent) {
        agent.attachments.remove(event.player.uniqueId)
        add("quit", "player" to event.player.name, "reason" to safe { event.reason.name.lowercase() })
    }

    @EventHandler(priority = EventPriority.MONITOR)
    fun onKick(event: PlayerKickEvent) = add("kick", "player" to event.player.name, "reason" to text(event.reason()),
        "cause" to safe { event.cause.name.lowercase() }, "cancelled" to cancelled(event))

    @EventHandler(priority = EventPriority.MONITOR)
    fun onCommand(event: PlayerCommandPreprocessEvent) =
        add("command", "player" to event.player.name, "text" to event.message, "cancelled" to cancelled(event))

    @EventHandler(priority = EventPriority.MONITOR)
    fun onConsoleCommand(event: ServerCommandEvent) {
        if (event.sender !is RemoteConsoleCommandSender) add("command", "player" to "console", "text" to "/" + event.command,
            "cancelled" to cancelled(event))
    }

    @EventHandler(priority = EventPriority.MONITOR)
    fun onChat(event: AsyncChatEvent) =
        add("chat", "player" to event.player.name, "text" to text(event.message()), "cancelled" to cancelled(event))

    @EventHandler(priority = EventPriority.MONITOR)
    fun onOpen(event: InventoryOpenEvent) = add("gui-open", "player" to event.player.name, "title" to Views.title(event.view),
        "inventory" to event.inventory.type.name.lowercase(), "size" to event.inventory.size, "holder" to Describe.holder(event.inventory),
        "cancelled" to cancelled(event))

    @EventHandler(priority = EventPriority.MONITOR)
    fun onClose(event: InventoryCloseEvent) {
        if (event.inventory.type.name == "CRAFTING") return
        add("gui-close", "player" to event.player.name, "title" to Views.title(event.view), "reason" to safe { event.reason.name.lowercase() })
    }

    @EventHandler(priority = EventPriority.MONITOR)
    fun onClick(event: InventoryClickEvent) = add("gui-click", "player" to event.whoClicked.name, "title" to Views.title(event.view),
        "slot" to event.rawSlot, "click" to event.click.name.lowercase(), "action" to event.action.name.lowercase(),
        "item" to item(event.currentItem), "cursor" to item(safe { event.cursor }), "holder" to Describe.holder(event.inventory),
        "cancelled" to cancelled(event))

    @EventHandler(priority = EventPriority.MONITOR)
    fun onDrag(event: InventoryDragEvent) = add("gui-drag", "player" to event.whoClicked.name, "title" to Views.title(event.view),
        "slots" to event.rawSlots.sorted(), "cancelled" to cancelled(event))

    @EventHandler(priority = EventPriority.MONITOR)
    fun onInteract(event: PlayerInteractEvent) {
        val block = event.clickedBlock
        val stack = event.item
        if (block == null && (stack == null || stack.type.isAir) && event.action == Action.LEFT_CLICK_AIR) return
        add("interact", "player" to event.player.name, "action" to event.action.name.lowercase(), "hand" to event.hand?.name?.lowercase(),
            "block" to block?.let { "${it.type.name.lowercase()} @ ${blockPos(it)}" }, "item" to item(stack),
            "block_use" to event.useInteractedBlock().name.lowercase().takeIf { it == "deny" },
            "item_use" to event.useItemInHand().name.lowercase().takeIf { it == "deny" })
    }

    @EventHandler(priority = EventPriority.MONITOR)
    fun onInteractEntity(event: PlayerInteractEntityEvent) = add("interact-entity", "player" to event.player.name,
        "entity" to "${event.rightClicked.type.name.lowercase()} ${safe { event.rightClicked.name } ?: ""}".trim(),
        "hand" to event.hand.name.lowercase(), "cancelled" to cancelled(event))

    @EventHandler(priority = EventPriority.MONITOR)
    fun onBreak(event: BlockBreakEvent) = add("block-break", "player" to event.player.name,
        "block" to "${event.block.type.name.lowercase()} @ ${blockPos(event.block)}", "cancelled" to cancelled(event))

    @EventHandler(priority = EventPriority.MONITOR)
    fun onPlace(event: BlockPlaceEvent) = add("block-place", "player" to event.player.name,
        "block" to "${event.blockPlaced.type.name.lowercase()} @ ${blockPos(event.blockPlaced)}",
        "cancelled" to (cancelled(event) ?: if (!event.canBuild()) true else null))

    @EventHandler(priority = EventPriority.MONITOR)
    fun onDamage(event: EntityDamageEvent) {
        val damager = (event as? EntityDamageByEntityEvent)?.damager
        if (event.entity !is Player && damager !is Player) return
        add("damage", "target" to "${event.entity.type.name.lowercase()} ${event.entity.name}", "cause" to event.cause.name.lowercase(),
            "by" to damager?.let { "${it.type.name.lowercase()} ${it.name}" }, "damage" to num(event.damage),
            "final" to num(event.finalDamage), "cancelled" to cancelled(event))
    }

    @EventHandler(priority = EventPriority.MONITOR)
    fun onDeath(event: PlayerDeathEvent) =
        add("death", "player" to event.entity.name, "message" to text(event.deathMessage()), "drops" to event.drops.size)

    @EventHandler(priority = EventPriority.MONITOR)
    fun onRespawn(event: PlayerRespawnEvent) = add("respawn", "player" to event.player.name, "at" to location(event.respawnLocation))

    @EventHandler(priority = EventPriority.MONITOR)
    fun onTeleport(event: PlayerTeleportEvent) = add("teleport", "player" to event.player.name, "from" to location(event.from),
        "to" to location(event.to), "cause" to event.cause.name.lowercase(), "cancelled" to cancelled(event))

    @EventHandler(priority = EventPriority.MONITOR)
    fun onWorld(event: PlayerChangedWorldEvent) =
        add("world", "player" to event.player.name, "from" to event.from.name, "to" to event.player.world.name)

    @EventHandler(priority = EventPriority.MONITOR)
    fun onGameMode(event: PlayerGameModeChangeEvent) = add("gamemode", "player" to event.player.name,
        "to" to event.newGameMode.name.lowercase(), "cancelled" to cancelled(event))

    @EventHandler(priority = EventPriority.MONITOR)
    fun onDrop(event: PlayerDropItemEvent) =
        add("drop", "player" to event.player.name, "item" to item(event.itemDrop.itemStack), "cancelled" to cancelled(event))

    companion object {
        fun trace(error: Throwable, limit: Int = 12): List<String> {
            val out = mutableListOf<String>()
            var current: Throwable? = error
            var first = true
            val seen = HashSet<Throwable>()
            while (current != null && seen.add(current) && out.size < 80) {
                if (!first) out += "Caused by: ${current.javaClass.name}: ${current.message ?: ""}"
                current.stackTrace.take(limit).forEach { out += "at $it" }
                if (current.stackTrace.size > limit) out += "... ${current.stackTrace.size - limit} more"
                first = false
                current = current.cause
            }
            return out
        }
    }
}
