package dev.universalplugins.agent

import org.bukkit.Bukkit
import org.bukkit.Location
import org.bukkit.entity.Entity
import org.bukkit.plugin.Plugin
import java.util.concurrent.CompletableFuture
import java.util.concurrent.ExecutionException
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException

object Sync {
    val folia: Boolean = runCatching { Class.forName("io.papermc.paper.threadedregions.RegionizedServer") }.isSuccess

    fun <T> call(plugin: Plugin, entity: Entity? = null, location: Location? = null, timeoutMs: Long = 10_000, body: () -> T): T {
        if (!folia && Bukkit.isPrimaryThread()) return body()
        val future = CompletableFuture<T>()
        val task = Runnable {
            try {
                future.complete(body())
            } catch (t: Throwable) {
                future.completeExceptionally(t)
            }
        }
        if (folia) Folia.run(plugin, entity, location, task, future) else Bukkit.getScheduler().runTask(plugin, task)
        try {
            return future.get(timeoutMs, TimeUnit.MILLISECONDS)
        } catch (e: ExecutionException) {
            throw e.cause ?: e
        } catch (e: TimeoutException) {
            throw IllegalStateException("the server thread did not answer within ${timeoutMs} ms; it is lagging or frozen " +
                "(`upl agent threads` shows what it is doing)")
        }
    }

    fun repeat(plugin: Plugin, periodTicks: Long, body: () -> Unit) {
        val task = Runnable { runCatching(body) }
        if (folia) Folia.repeat(plugin, periodTicks, task) else Bukkit.getScheduler().runTaskTimer(plugin, task, periodTicks, periodTicks)
    }

    private object Folia {
        fun <T> run(plugin: Plugin, entity: Entity?, location: Location?, task: Runnable, future: CompletableFuture<T>) {
            when {
                entity != null -> {
                    val retired = Runnable { future.completeExceptionally(IllegalStateException("entity was removed")) }
                    if (!entity.scheduler.execute(plugin, task, retired, 1L)) {
                        future.completeExceptionally(IllegalStateException("entity is no longer valid"))
                    }
                }
                location != null -> Bukkit.getRegionScheduler().execute(plugin, location, task)
                else -> Bukkit.getGlobalRegionScheduler().execute(plugin, task)
            }
        }

        fun repeat(plugin: Plugin, periodTicks: Long, task: Runnable) {
            Bukkit.getGlobalRegionScheduler().runAtFixedRate(plugin, { task.run() }, periodTicks, periodTicks)
        }
    }
}
