package dev.universalplugins.agent

import net.kyori.adventure.text.Component
import net.kyori.adventure.text.serializer.plain.PlainTextComponentSerializer
import org.bukkit.Keyed
import org.bukkit.Location
import org.bukkit.Nameable
import org.bukkit.block.Block
import org.bukkit.block.Container
import org.bukkit.block.Sign
import org.bukkit.block.TileState
import org.bukkit.entity.Entity
import org.bukkit.entity.HumanEntity
import org.bukkit.entity.LivingEntity
import org.bukkit.entity.Mob
import org.bukkit.entity.Player
import org.bukkit.inventory.Inventory
import org.bukkit.inventory.ItemStack
import org.bukkit.inventory.meta.Damageable
import org.bukkit.persistence.PersistentDataContainer
import org.bukkit.persistence.PersistentDataHolder
import org.bukkit.persistence.PersistentDataType
import org.bukkit.scoreboard.DisplaySlot

object Describe {
    private val plain = PlainTextComponentSerializer.plainText()

    inline fun <T> safe(body: () -> T): T? = try {
        body()
    } catch (t: Throwable) {
        null
    }

    fun text(component: Component?): String? = component?.let { safe { plain.serialize(it) } }

    fun num(value: Double): Double = Math.round(value * 100.0) / 100.0

    fun location(loc: Location?): String? = loc?.let {
        "${it.world?.name ?: "?"} ${num(it.x)} ${num(it.y)} ${num(it.z)}" +
            if (it.yaw != 0f || it.pitch != 0f) " yaw ${num(it.yaw.toDouble())} pitch ${num(it.pitch.toDouble())}" else ""
    }

    fun blockPos(block: Block?): String? = block?.let { "${it.world.name} ${it.x} ${it.y} ${it.z}" }

    fun key(value: Any?): String? = when (value) {
        null -> null
        is Keyed -> safe { value.key.toString() } ?: value.toString()
        is Enum<*> -> value.name.lowercase()
        else -> value.toString()
    }

    fun item(stack: ItemStack?): Map<String, Any?>? {
        if (stack == null || stack.type.isAir || stack.amount <= 0) return null
        val out = linkedMapOf<String, Any?>("type" to stack.type.name.lowercase(), "amount" to stack.amount)
        val meta = safe { if (stack.hasItemMeta()) stack.itemMeta else null } ?: return out
        out["name"] = safe { if (meta.hasDisplayName()) text(meta.displayName()) else null }
        out["lore"] = safe { meta.lore()?.mapNotNull { text(it) }?.takeIf { it.isNotEmpty() } }
        out["enchants"] = safe { meta.enchants.entries.associate { (k, v) -> (key(k) ?: "?") to v }.takeIf { it.isNotEmpty() } }
        out["model"] = safe { if (meta.hasCustomModelData()) meta.customModelData else null }
        out["damage"] = safe { (meta as? Damageable)?.takeIf { it.hasDamage() }?.damage }
        out["unbreakable"] = safe { if (meta.isUnbreakable) true else null }
        out["pdc"] = pdc(meta.persistentDataContainer)
        return out.filterValues { it != null }
    }

    private val PDC_TYPES: List<Pair<String, PersistentDataType<*, *>>> = listOf(
        "string" to PersistentDataType.STRING, "int" to PersistentDataType.INTEGER, "long" to PersistentDataType.LONG,
        "double" to PersistentDataType.DOUBLE, "float" to PersistentDataType.FLOAT, "short" to PersistentDataType.SHORT,
        "byte" to PersistentDataType.BYTE, "bytes" to PersistentDataType.BYTE_ARRAY, "ints" to PersistentDataType.INTEGER_ARRAY,
        "longs" to PersistentDataType.LONG_ARRAY, "container" to PersistentDataType.TAG_CONTAINER,
    )

    fun pdc(container: PersistentDataContainer?, depth: Int = 0): Map<String, Any?>? {
        val keys = safe { container?.keys } ?: return null
        if (keys.isEmpty()) return null
        val out = linkedMapOf<String, Any?>()
        for (k in keys) {
            out[k.toString()] = PDC_TYPES.firstNotNullOfOrNull { (label, type) ->
                safe { container!!.get(k, type) }?.let { value ->
                    when (value) {
                        is ByteArray -> "bytes[${value.size}]"
                        is IntArray -> value.toList()
                        is LongArray -> value.toList()
                        is PersistentDataContainer -> if (depth < 2) pdc(value, depth + 1) else "container"
                        else -> if (label == "string") value else "$value ($label)"
                    }
                }
            } ?: "?"
        }
        return out
    }

    fun inventory(inventory: Inventory?, limit: Int = 60): List<Map<String, Any?>> {
        val contents = safe { inventory?.contents } ?: return emptyList()
        return contents.withIndex().mapNotNull { (slot, stack) -> item(stack)?.let { mapOf("slot" to slot) + it } }.take(limit)
    }

    fun holder(inventory: Inventory?): String? = safe {
        val holder = try {
            inventory?.getHolder(false)
        } catch (e: NoSuchMethodError) {
            inventory?.holder
        }
        holder?.javaClass?.name
    }

    fun openView(player: HumanEntity): Map<String, Any?>? {
        val view = safe { player.openInventory } ?: return null
        val type = Views.type(view)
        if (type == null || type == "crafting" || type == "creative") return null
        val top = Views.top(view)
        return linkedMapOf(
            "title" to Views.title(view),
            "type" to type,
            "size" to safe { top?.size },
            "holder" to holder(top),
            "slots" to inventory(top, 120),
            "cursor" to item(safe { player.itemOnCursor }),
        ).filterValues { it != null }
    }

    fun entity(entity: Entity, brief: Boolean = false): Map<String, Any?> {
        val out = linkedMapOf<String, Any?>(
            "type" to entity.type.name.lowercase(),
            "name" to safe { entity.name },
            "id" to entity.entityId,
            "at" to location(entity.location),
        )
        out["custom_name"] = safe { text(entity.customName()) }
        if (entity is LivingEntity) out["health"] = safe { "${num(entity.health)}/${num(maxHealth(entity))}" }
        if (brief) return out.filterValues { it != null }
        out["uuid"] = entity.uniqueId.toString()
        out["tags"] = safe { entity.scoreboardTags.takeIf { it.isNotEmpty() }?.toList() }
        out["ai"] = safe { (entity as? Mob)?.takeIf { !it.hasAI() }?.let { false } }
        out["invulnerable"] = safe { if (entity.isInvulnerable) true else null }
        out["silent"] = safe { if (entity.isSilent) true else null }
        out["passengers"] = safe { entity.passengers.map { it.type.name.lowercase() }.takeIf { it.isNotEmpty() } }
        out["vehicle"] = safe { entity.vehicle?.type?.name?.lowercase() }
        out["pdc"] = pdc(entity.persistentDataContainer)
        if (entity is LivingEntity) {
            out["equipment"] = safe {
                entity.equipment?.let { eq ->
                    mapOf("hand" to item(eq.itemInMainHand), "offhand" to item(eq.itemInOffHand), "head" to item(eq.helmet),
                        "chest" to item(eq.chestplate), "legs" to item(eq.leggings), "feet" to item(eq.boots)).filterValues { it != null }
                }?.takeIf { it.isNotEmpty() }
            }
            out["effects"] = safe { entity.activePotionEffects.map { "${key(it.type)}:${it.amplifier} ${it.duration}t" }.takeIf { it.isNotEmpty() } }
        }
        return out.filterValues { it != null }
    }

    @Suppress("DEPRECATION")
    fun maxHealth(entity: LivingEntity): Double = entity.maxHealth

    fun player(p: Player): Map<String, Any?> {
        val out = linkedMapOf<String, Any?>(
            "name" to p.name,
            "uuid" to p.uniqueId.toString(),
            "at" to location(p.location),
            "gamemode" to p.gameMode.name.lowercase(),
            "op" to p.isOp,
            "health" to safe { "${num(p.health)}/${num(maxHealth(p))}" },
            "food" to safe { "${p.foodLevel} sat ${num(p.saturation.toDouble())}" },
            "level" to safe { "${p.level} (${num(p.exp.toDouble() * 100)}%)" },
            "flying" to safe { if (p.isFlying) true else null },
            "ping" to safe { p.ping },
            "locale" to safe { p.locale().toString() },
            "brand" to safe { p.clientBrandName },
            "protocol" to safe { p.protocolVersion },
            "held_slot" to safe { p.inventory.heldItemSlot },
        )
        out["effects"] = safe { p.activePotionEffects.map { "${key(it.type)}:${it.amplifier} ${it.duration}t" }.takeIf { it.isNotEmpty() } }
        out["inventory"] = inventory(p.inventory, 41)
        out["gui"] = openView(p)
        out["cursor"] = if (out["gui"] == null) item(safe { p.itemOnCursor }) else null
        out["target_block"] = safe { p.getTargetBlockExact(6)?.let { "${it.type.name.lowercase()} @ ${blockPos(it)}" } }
        out["target_entity"] = safe { p.getTargetEntity(6)?.let { entity(it, brief = true) } }
        out["vehicle"] = safe { p.vehicle?.type?.name?.lowercase() }
        out["scoreboard"] = scoreboard(p)
        out["permissions"] = safe {
            p.effectivePermissions.filter { it.value && it.permission.substringBefore('.') !in setOf("minecraft", "bukkit", "craftbukkit") }
                .map { it.permission }.sorted().take(80).takeIf { it.isNotEmpty() }
        }
        out["pdc"] = pdc(p.persistentDataContainer)
        return out.filterValues { it != null }
    }

    private fun scoreboard(p: Player): Map<String, Any?>? = safe {
        val board = p.scoreboard
        val sidebar = board.getObjective(DisplaySlot.SIDEBAR)
        val out = linkedMapOf<String, Any?>()
        if (sidebar != null) {
            out["sidebar_title"] = text(sidebar.displayName())
            out["sidebar"] = board.entries.mapNotNull { entry ->
                val score = sidebar.getScore(entry)
                if (!score.isScoreSet) return@mapNotNull null
                val team = board.getEntryTeam(entry)
                val line = if (team != null) (text(team.prefix()) ?: "") + entry + (text(team.suffix()) ?: "") else entry
                score.score to line
            }.sortedByDescending { it.first }.map { "${it.first}: ${it.second}" }
        }
        val below = board.getObjective(DisplaySlot.BELOW_NAME)
        if (below != null) out["below_name"] = text(below.displayName())
        out["objectives"] = board.objectives.size
        out["teams"] = board.teams.size
        out.takeIf { sidebar != null || board.objectives.isNotEmpty() || board.teams.isNotEmpty() }
    }

    fun block(block: Block): Map<String, Any?> {
        val out = linkedMapOf<String, Any?>(
            "at" to blockPos(block),
            "type" to block.type.name.lowercase(),
            "data" to safe { block.blockData.asString },
            "light" to safe { block.lightLevel.toInt() },
        )
        val state = safe { block.state }
        if (state is TileState) {
            out["tile"] = state.javaClass.simpleName.removePrefix("Craft")
            out["pdc"] = pdc(state.persistentDataContainer)
        }
        if (state is Nameable) out["custom_name"] = safe { text(state.customName()) }
        if (state is Container) out["contents"] = inventory(state.snapshotInventory)
        if (state is Sign) out["lines"] = safe { signLines(state) }
        return out.filterValues { it != null }
    }

    private fun signLines(sign: Sign): List<String> = try {
        sign.getSide(org.bukkit.block.sign.Side.FRONT).lines().map { text(it) ?: "" }
    } catch (e: Throwable) {
        sign.lines().map { text(it) ?: "" }
    }
}

object Views {
    private val viewClass: Class<*>? = runCatching { Class.forName("org.bukkit.inventory.InventoryView") }.getOrNull()

    private fun call(view: Any?, name: String, vararg args: Any): Any? {
        if (view == null || viewClass == null) return null
        return try {
            val types = args.map { if (it is Int) Int::class.javaPrimitiveType!! else it.javaClass }.toTypedArray()
            viewClass.getMethod(name, *types).invoke(view, *args)
        } catch (t: Throwable) {
            null
        }
    }

    fun top(view: Any?): Inventory? = call(view, "getTopInventory") as Inventory?
    fun bottom(view: Any?): Inventory? = call(view, "getBottomInventory") as Inventory?
    fun title(view: Any?): String? = call(view, "getTitle") as String?
    fun type(view: Any?): String? = (call(view, "getType") as Enum<*>?)?.name?.lowercase()
    fun slotType(view: Any?, rawSlot: Int): Any? = call(view, "getSlotType", rawSlot)
    fun item(view: Any?, rawSlot: Int): ItemStack? = call(view, "getItem", rawSlot) as ItemStack?
}
