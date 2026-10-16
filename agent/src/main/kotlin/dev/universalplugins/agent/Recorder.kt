package dev.universalplugins.agent

class Recorder(private val capacity: Int) {
    private val lock = Object()
    private val records = ArrayDeque<MutableMap<String, Any?>>()
    private var lastId = 0L
    val epoch: Long = System.currentTimeMillis()

    fun add(type: String, fields: Map<String, Any?>) {
        val now = System.currentTimeMillis()
        val key = type + fields.toString()
        synchronized(lock) {
            val last = records.lastOrNull()
            val record = if (last != null && last["_key"] == key && now - (last["t"] as Long) < 30_000) {
                records.removeLast()
                last.also { it["n"] = ((it["n"] as Int?) ?: 1) + 1 }
            } else {
                LinkedHashMap<String, Any?>().apply {
                    put("type", type)
                    putAll(fields.filterValues { it != null })
                    put("_key", key)
                }
            }
            record["id"] = ++lastId
            record["t"] = now
            records.addLast(record)
            while (records.size > capacity) records.removeFirst()
            lock.notifyAll()
        }
    }

    val latest: Long get() = synchronized(lock) { lastId }

    fun since(after: Long, limit: Int, match: (Map<String, Any?>) -> Boolean): Pair<List<Map<String, Any?>>, Long> {
        synchronized(lock) {
            val found = records.filter { (it["id"] as Long) > after && match(it) }
            return found.takeLast(limit).map(::public) to lastId
        }
    }

    fun await(after: Long, timeoutMs: Long, match: (Map<String, Any?>) -> Boolean): Map<String, Any?>? {
        val deadline = System.currentTimeMillis() + timeoutMs
        var cursor = after
        synchronized(lock) {
            while (true) {
                val hit = records.firstOrNull { (it["id"] as Long) > cursor && match(it) }
                if (hit != null) return public(hit)
                cursor = lastId
                val left = deadline - System.currentTimeMillis()
                if (left <= 0) return null
                lock.wait(left)
            }
        }
    }

    fun oldest(): Long = synchronized(lock) { (records.firstOrNull()?.get("id") as Long?) ?: 0L }

    private fun public(record: Map<String, Any?>): Map<String, Any?> = record.filterKeys { it != "_key" }
}
