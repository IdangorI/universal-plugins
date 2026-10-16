package dev.universalplugins.agent

import org.bukkit.Bukkit
import java.lang.reflect.Array as JArray
import java.lang.reflect.Field
import java.lang.reflect.Method
import java.lang.reflect.Modifier
import java.util.Optional

object Inspector {
    private class Static(val type: Class<*>)

    private const val MAX_ITEMS = 30
    private const val MAX_TEXT = 300

    fun inspect(target: String, path: String?, depth: Int, assign: String?): Map<String, Any?> {
        var current: Any? = root(target)
        val segments = parse(path ?: "")
        val walked = mutableListOf<String>()
        segments.forEachIndexed { i, seg ->
            if (assign != null && i == segments.lastIndex && !seg.startsWith("[")) {
                return set(current, seg, assign, (listOf(target) + walked + seg).joinToString("."))
            }
            current = step(current, seg, (listOf(target) + walked).joinToString("."))
            walked += seg
        }
        if (assign != null) throw IllegalArgumentException("--set needs a path ending in a field name")
        return linkedMapOf("path" to (listOf(target) + walked).joinToString("."), "value" to render(current, depth.coerceIn(0, 3)))
    }

    private fun root(target: String): Any? {
        val (kind, name) = if (":" in target) target.substringBefore(":") to target.substringAfter(":") else "" to target
        return when (kind) {
            "server" -> Bukkit.getServer()
            "plugin" -> plugin(name)
            "player" -> Bukkit.getPlayerExact(name) ?: throw IllegalArgumentException("player $name is not online")
            "class" -> Static(loadClass(name))
            "" -> if (target == "server") Bukkit.getServer() else Bukkit.getPluginManager().getPlugin(target)
                ?: runCatching { Static(loadClass(target)) }.getOrNull()
                ?: throw IllegalArgumentException("no plugin or class named $target")
            else -> throw IllegalArgumentException("unknown root $kind: (use plugin:, player:, class: or server)")
        }
    }

    fun plugin(name: String) = Bukkit.getPluginManager().plugins.firstOrNull { it.name.equals(name, ignoreCase = true) }
        ?: throw IllegalArgumentException("no plugin $name; loaded: ${Bukkit.getPluginManager().plugins.joinToString { it.name }}")

    private fun loadClass(name: String): Class<*> {
        val loaders = Bukkit.getPluginManager().plugins.map { it.javaClass.classLoader } + Bukkit::class.java.classLoader
        for (loader in loaders.distinct()) {
            try {
                return Class.forName(name, false, loader)
            } catch (e: ClassNotFoundException) {
                continue
            } catch (e: LinkageError) {
                continue
            }
        }
        throw IllegalArgumentException("class $name not found in any plugin")
    }

    private fun parse(path: String): List<String> =
        Regex("""\[([^\]]*)]|([^.\[\]]+)""").findAll(path).map { m -> m.groups[1]?.let { "[${it.value}]" } ?: m.value }.toList()

    private fun step(value: Any?, segment: String, where: String): Any? {
        if (value == null) throw IllegalArgumentException("$where is null")
        if (segment.startsWith("[")) return index(value, segment.substring(1, segment.length - 1), where)
        val name = segment.removeSuffix("()")
        val methodOnly = segment.endsWith("()")
        val (type, receiver) = if (value is Static) value.type to null else value.javaClass to value
        if (!methodOnly) field(type, name, receiver == null)?.let { return access(it).get(receiver) }
        val candidates = listOf(name, "get" + name.replaceFirstChar { it.uppercase() }, "is" + name.replaceFirstChar { it.uppercase() })
        for (candidate in candidates) {
            method(type, candidate, receiver == null)?.let { return access(it).invoke(receiver) }
        }
        val known = members(type, receiver == null)
        throw IllegalArgumentException("$where (${type.name}) has no field or no-argument method '$name'; members: ${known.take(40).joinToString()}")
    }

    private fun index(value: Any, key: String, where: String): Any? {
        val number = key.trim().toIntOrNull()
        return when {
            value is Map<*, *> -> value.entries.firstOrNull { it.key.toString() == key }?.value
                ?: value.entries.firstOrNull { it.key.toString().equals(key, ignoreCase = true) }?.value
                ?: throw IllegalArgumentException("$where has no key '$key'; keys: ${value.keys.take(MAX_ITEMS).joinToString { short(it) }}")
            value is List<*> && number != null -> value.getOrNull(number) ?: throw IllegalArgumentException("$where has ${value.size} items")
            value.javaClass.isArray && number != null -> JArray.get(value, number)
            value is Iterable<*> && number != null -> value.drop(number).firstOrNull()
            value is Optional<*> -> value.orElse(null)
            else -> throw IllegalArgumentException("$where (${value.javaClass.name}) cannot be indexed with [$key]")
        }
    }

    private fun hierarchy(type: Class<*>): Sequence<Class<*>> = generateSequence(type) { it.superclass }

    private fun field(type: Class<*>, name: String, static: Boolean): Field? = hierarchy(type).mapNotNull { c ->
        Describe.safe { c.getDeclaredField(name) }
    }.firstOrNull { Modifier.isStatic(it.modifiers) == static || !static }

    private fun method(type: Class<*>, name: String, static: Boolean): Method? = hierarchy(type).mapNotNull { c ->
        Describe.safe { c.getDeclaredMethod(name) }
    }.firstOrNull { !static || Modifier.isStatic(it.modifiers) } ?: if (!static) Describe.safe { type.getMethod(name) } else null

    private fun members(type: Class<*>, static: Boolean): List<String> = hierarchy(type).takeWhile { it != Any::class.java }.flatMap { c ->
        val fields = (Describe.safe { c.declaredFields.toList() } ?: emptyList()).filter { !static || Modifier.isStatic(it.modifiers) }.map { it.name }
        val methods = (Describe.safe { c.declaredMethods.toList() } ?: emptyList())
            .filter { it.parameterCount == 0 && (!static || Modifier.isStatic(it.modifiers)) && !it.isSynthetic }.map { it.name + "()" }
        (fields + methods).asSequence()
    }.distinct().filter { !it.contains('$') }.toList()

    private fun <T : java.lang.reflect.AccessibleObject> access(member: T): T {
        try {
            member.isAccessible = true
        } catch (e: RuntimeException) {
            throw IllegalArgumentException("${member} is not accessible (${e.javaClass.simpleName})")
        }
        return member
    }

    private fun set(owner: Any?, name: String, raw: String, where: String): Map<String, Any?> {
        if (owner == null) throw IllegalArgumentException("cannot set $name on null")
        val (type, receiver) = if (owner is Static) owner.type to null else owner.javaClass to owner
        val field = field(type, name, receiver == null) ?: throw IllegalArgumentException("${type.name} has no field $name")
        if (Modifier.isFinal(field.modifiers)) throw IllegalArgumentException("$where is final; change it through the plugin's own API")
        val value: Any? = convert(raw, field.type)
        val before = access(field).get(receiver)
        field.set(receiver, value)
        return linkedMapOf("path" to where, "before" to render(before, 0), "after" to render(field.get(receiver), 0))
    }

    @Suppress("UNCHECKED_CAST")
    private fun convert(raw: String, type: Class<*>): Any? = when {
        raw == "null" && !type.isPrimitive -> null
        type == String::class.java -> raw
        type == Int::class.javaPrimitiveType || type == Int::class.javaObjectType -> raw.toInt()
        type == Long::class.javaPrimitiveType || type == Long::class.javaObjectType -> raw.toLong()
        type == Double::class.javaPrimitiveType || type == Double::class.javaObjectType -> raw.toDouble()
        type == Float::class.javaPrimitiveType || type == Float::class.javaObjectType -> raw.toFloat()
        type == Boolean::class.javaPrimitiveType || type == Boolean::class.javaObjectType -> raw.toBooleanStrict()
        type == Short::class.javaPrimitiveType || type == Short::class.javaObjectType -> raw.toShort()
        type == Byte::class.javaPrimitiveType || type == Byte::class.javaObjectType -> raw.toByte()
        type.isEnum -> type.enumConstants.firstOrNull { (it as Enum<*>).name.equals(raw, ignoreCase = true) }
            ?: throw IllegalArgumentException("${type.simpleName} has no constant $raw")
        else -> throw IllegalArgumentException("only strings, numbers, booleans and enums can be set (field is ${type.name})")
    }

    fun short(value: Any?): String = when (value) {
        null -> "null"
        is String -> if (value.length > MAX_TEXT) "\"${value.take(MAX_TEXT)}…\"" else "\"$value\""
        is Number, is Boolean, is Char, is java.util.UUID -> value.toString()
        is Enum<*> -> value.name
        is Static -> "class ${value.type.name}"
        is Collection<*> -> "${value.javaClass.simpleName}(size=${value.size})"
        is Map<*, *> -> "${value.javaClass.simpleName}(size=${value.size})"
        else -> if (value.javaClass.isArray) "${value.javaClass.componentType.simpleName}[${JArray.getLength(value)}]" else {
            val text = if (overridesToString(value.javaClass)) Describe.safe { value.toString() } else null
            val label = value.javaClass.name
            if (text != null) "$label: ${text.take(MAX_TEXT)}" else "$label@${Integer.toHexString(System.identityHashCode(value))}"
        }
    }

    private fun overridesToString(type: Class<*>): Boolean =
        Describe.safe { type.getMethod("toString").declaringClass != Any::class.java } ?: false

    fun render(value: Any?, depth: Int): Any? {
        if (value == null || value is String || value is Number || value is Boolean || value is Char || value is Enum<*> || value is java.util.UUID) {
            return short(value)
        }
        if (value is Map<*, *>) {
            return linkedMapOf("type" to value.javaClass.name, "size" to value.size, "entries" to value.entries.take(MAX_ITEMS).associate {
                short(it.key) to (if (depth > 0) render(it.value, depth - 1) else short(it.value))
            })
        }
        if (value is Collection<*> || value.javaClass.isArray) {
            val items = if (value is Collection<*>) value.toList() else (0 until JArray.getLength(value)).map { JArray.get(value, it) }
            return linkedMapOf("type" to value.javaClass.name, "size" to items.size,
                "items" to items.take(MAX_ITEMS).map { if (depth > 0) render(it, depth - 1) else short(it) })
        }
        if (depth <= 0) return short(value)
        val type = if (value is Static) value.type else value.javaClass
        val receiver = if (value is Static) null else value
        val fields = hierarchy(type).takeWhile { it != Any::class.java }.flatMap { c ->
            (Describe.safe { c.declaredFields.toList() } ?: emptyList()).asSequence()
        }.filter { (receiver == null) == Modifier.isStatic(it.modifiers) && !it.isSynthetic && !it.name.contains('$') }.take(60).toList()
        val out = linkedMapOf<String, Any?>("type" to type.name)
        if (receiver != null && overridesToString(type)) out["toString"] = Describe.safe { receiver.toString().take(MAX_TEXT) }
        out["fields"] = fields.associate { f ->
            f.name to (try {
                val v = access(f).get(receiver)
                if (depth > 1) render(v, depth - 1) else short(v)
            } catch (t: Throwable) {
                "<${t.javaClass.simpleName}>"
            })
        }
        return out
    }
}
