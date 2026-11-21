package dev.gdash.lift

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.os.Build
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resume

/**
 * Talks to the dashboard's phone-sync service (gdash/phone.py) on the home network.
 * The PC announces itself as _gdash._tcp; the app remembers the last address that worked and
 * falls back to discovery, or to an address typed in Settings.
 */
object Sync {
    private const val SERVICE_TYPE = "_gdash._tcp."
    private const val PORT = 8766
    private val mutex = Mutex()

    sealed interface Result {
        data object Ok : Result
        data object NotPaired : Result
        data class Failed(val message: String) : Result
    }

    private class HttpReply(val code: Int, val body: JSONObject)

    private fun http(url: String, body: JSONObject?, token: String?, timeoutMs: Int = 8000): HttpReply {
        val conn = URL(url).openConnection() as HttpURLConnection
        try {
            conn.connectTimeout = minOf(timeoutMs, 3000)
            conn.readTimeout = timeoutMs
            conn.setRequestProperty("Accept", "application/json")
            token?.let { conn.setRequestProperty("Authorization", "Bearer $it") }
            if (body != null) {
                conn.requestMethod = "POST"
                conn.doOutput = true
                conn.setRequestProperty("Content-Type", "application/json")
                conn.outputStream.use { it.write(body.toString().toByteArray()) }
            }
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader()?.use { it.readText() } ?: "{}"
            return HttpReply(code, runCatching { JSONObject(text) }.getOrDefault(JSONObject()))
        } finally {
            conn.disconnect()
        }
    }

    private fun normalise(host: String): String {
        val h = host.trim().removePrefix("http://").trimEnd('/')
        return if (":" in h) h else "$h:$PORT"
    }

    private fun isDashboard(host: String): Boolean = runCatching {
        http("http://$host/phone/hello", null, null, 2500).let { it.code == 200 && it.body.optString("app") == "gdash" }
    }.getOrDefault(false)

    /**
     * Find the PC: typed address, then the last address that worked, then the other addresses the
     * PC reported (home network and Tailscale, so it is found away from home), then discovery.
     */
    private suspend fun findPc(context: Context): String? = withContext(Dispatchers.IO) {
        val s = Repo.status.value
        s.manualHost?.takeIf { it.isNotBlank() }?.let { return@withContext normalise(it).takeIf(::isDashboard) }
        s.lastHost?.let { if (isDashboard(it)) return@withContext it }
        knownAddresses().filter { it != s.lastHost }.firstOrNull(::isDashboard)?.let { return@withContext it }
        discover(context)?.takeIf(::isDashboard)
    }

    private fun knownAddresses(): List<String> =
        (Repo.prefs.getString("pc_addresses", "") ?: "").split(",").filter { it.isNotBlank() }.map(::normalise)

    /** The full dashboard over Tailscale, when the PC has reported one. */
    fun dashboardUrl(): String? = Repo.prefs.getString("dashboard_url", null)

    private suspend fun discover(context: Context): String? {
        val nsd = context.getSystemService(Context.NSD_SERVICE) as NsdManager
        val service = withTimeoutOrNull(6000) {
            suspendCancellableCoroutine<NsdServiceInfo?> { cont ->
                val listener = object : NsdManager.DiscoveryListener {
                    override fun onServiceFound(info: NsdServiceInfo) {
                        if (cont.isActive) {
                            cont.resume(info)
                            runCatching { nsd.stopServiceDiscovery(this) }
                        }
                    }
                    override fun onStartDiscoveryFailed(type: String, code: Int) { if (cont.isActive) cont.resume(null) }
                    override fun onStopDiscoveryFailed(type: String, code: Int) {}
                    override fun onDiscoveryStarted(type: String) {}
                    override fun onDiscoveryStopped(type: String) {}
                    override fun onServiceLost(info: NsdServiceInfo) {}
                }
                nsd.discoverServices(SERVICE_TYPE, NsdManager.PROTOCOL_DNS_SD, listener)
                cont.invokeOnCancellation { runCatching { nsd.stopServiceDiscovery(listener) } }
            }
        } ?: return null
        val resolved = withTimeoutOrNull(5000) {
            suspendCancellableCoroutine<NsdServiceInfo?> { cont ->
                @Suppress("DEPRECATION")
                nsd.resolveService(service, object : NsdManager.ResolveListener {
                    override fun onResolveFailed(info: NsdServiceInfo, code: Int) { if (cont.isActive) cont.resume(null) }
                    override fun onServiceResolved(info: NsdServiceInfo) { if (cont.isActive) cont.resume(info) }
                })
            }
        } ?: return null
        @Suppress("DEPRECATION")
        val addr = resolved.host?.hostAddress ?: return null
        return if (":" in addr) null else "$addr:${resolved.port}"      // IPv4 only, like the PC side
    }

    suspend fun pair(context: Context, code: String, manualHost: String?): Result {
        val result = mutex.withLock { withContext(Dispatchers.IO) { pairLocked(context, code, manualHost) } }
        if (result == Result.Ok) syncNow(context)      // outside the lock: syncNow takes it too
        return result
    }

    private suspend fun pairLocked(context: Context, code: String, manualHost: String?): Result {
        return run {
            Repo.updateStatus { it.copy(manualHost = manualHost?.trim()?.ifEmpty { null }, running = true) }
            val host = findPc(context)
            if (host == null) {
                Repo.updateStatus { it.copy(running = false, message = "Could not find the PC on this Wi-Fi. Check the dashboard is running, or type its address.") }
                return Result.Failed("PC not found")
            }
            val reply = runCatching {
                http("http://$host/phone/pair", JSONObject().put("code", code).put("device", "${Build.MANUFACTURER} ${Build.MODEL}"), null)
            }.getOrElse { e ->
                Repo.updateStatus { it.copy(running = false, message = "Pairing failed: ${e.message}") }
                return Result.Failed(e.message ?: "error")
            }
            if (reply.code != 200) {
                val msg = reply.body.optString("error", "Pairing failed (HTTP ${reply.code})")
                Repo.updateStatus { it.copy(running = false, message = msg) }
                return Result.Failed(msg)
            }
            Repo.updateStatus {
                it.copy(token = reply.body.getString("token"), pcName = reply.body.optString("name"), lastHost = host,
                    since = 0, running = false, message = "Paired with ${reply.body.optString("name")}")
            }
            Result.Ok
        }
    }

    fun unpair() {
        Repo.updateStatus { it.copy(token = null, pcName = null, lastHost = null, since = 0, message = "Not paired") }
    }

    suspend fun syncNow(context: Context): Result = mutex.withLock {
        withContext(Dispatchers.IO) { doSync(context) }
    }

    private suspend fun doSync(context: Context): Result {
        val token = Repo.status.value.token ?: return Result.NotPaired
        Repo.updateStatus { it.copy(running = true, lastAttemptAt = System.currentTimeMillis()) }
        val host = findPc(context)
        if (host == null) {
            val waiting = Repo.pendingCount()
            Repo.updateStatus {
                it.copy(running = false, message = if (waiting > 0) "PC not reachable. $waiting waiting; will retry on Wi-Fi." else "PC not reachable right now.")
            }
            return Result.Failed("unreachable")
        }
        val pending = Repo.pending()
        val sent = pending.associate { it.uuid to it.updatedAt }
        val pendingDays = Repo.pendingDays()
        val sentDays = pendingDays.associate { it.date to it.updatedAt }
        val body = JSONObject().put("since", Repo.status.value.since).put("changes", JSONArray().apply { pending.forEach { put(it.toWire()) } })
            .put("days", JSONArray().apply { pendingDays.forEach { put(it.toWire()) } })
        val reply = runCatching { http("http://$host/phone/sync", body, token, 15000) }.getOrElse { e ->
            Repo.updateStatus { it.copy(running = false, message = "Sync failed: ${e.message}") }
            return Result.Failed(e.message ?: "error")
        }
        if (reply.code == 401) {
            Repo.updateStatus { it.copy(token = null, running = false, message = reply.body.optString("error", "This phone is no longer paired.")) }
            return Result.NotPaired
        }
        if (reply.code != 200) {
            val msg = reply.body.optString("error", "Sync failed (HTTP ${reply.code})")
            Repo.updateStatus { it.copy(running = false, message = msg) }
            return Result.Failed(msg)
        }
        val changes = reply.body.optJSONArray("changes") ?: JSONArray()
        val incoming = (0 until changes.length()).map { Workout.fromJson(changes.getJSONObject(it), pending = false) }
        val rej = reply.body.optJSONArray("rejected") ?: JSONArray()
        val rejected = (0 until rej.length()).associate { rej.getJSONObject(it).let { r -> r.optString("uuid") to r.optString("error") } }
        Repo.applySync(sent, incoming, rejected)
        val dayChanges = reply.body.optJSONArray("day_changes") ?: JSONArray()
        Repo.applyDaySync(sentDays, (0 until dayChanges.length()).map { DayLog.fromJson(dayChanges.getJSONObject(it), pending = false) })
        reply.body.optJSONArray("addresses")?.let { arr ->
            Repo.prefs.edit().putString("pc_addresses", (0 until arr.length()).joinToString(",") { arr.getString(it) }).apply()
        }
        Repo.prefs.edit().putString("dashboard_url", reply.body.optString("dashboard_url").takeIf { it.startsWith("http") }).apply()
        reply.body.optJSONArray("known_exercises")?.let { arr ->
            Repo.prefs.edit().putStringSet("known_exercises", (0 until arr.length()).map { arr.getString(it) }.toSet()).apply()
        }
        Repo.updateStatus {
            it.copy(since = reply.body.optLong("server_time", it.since), lastHost = host, lastSyncAt = System.currentTimeMillis(), running = false,
                message = if (rejected.isEmpty()) null else "${rejected.size} workout(s) were refused by the PC; open them to fix.")
        }
        return Result.Ok
    }
}

/** Background sync: every 15 minutes on Wi-Fi, and soon after any change. */
class SyncWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): androidx.work.ListenableWorker.Result {
        Repo.init(applicationContext)
        return when (Sync.syncNow(applicationContext)) {
            Sync.Result.Ok, Sync.Result.NotPaired -> androidx.work.ListenableWorker.Result.success()
            is Sync.Result.Failed -> if (Repo.pendingCount() > 0 && runAttemptCount < 5)
                androidx.work.ListenableWorker.Result.retry() else androidx.work.ListenableWorker.Result.success()
        }
    }

    companion object {
        private val wifi = Constraints.Builder().setRequiredNetworkType(NetworkType.UNMETERED).build()

        fun schedule(context: Context) {
            WorkManager.getInstance(context).enqueueUniquePeriodicWork(
                "periodic-sync", ExistingPeriodicWorkPolicy.KEEP,
                PeriodicWorkRequestBuilder<SyncWorker>(15, TimeUnit.MINUTES).setConstraints(wifi).build(),
            )
        }

        fun soon(context: Context) {
            WorkManager.getInstance(context).enqueueUniqueWork(
                "sync-soon", ExistingWorkPolicy.REPLACE,
                OneTimeWorkRequestBuilder<SyncWorker>().setConstraints(wifi).build(),
            )
        }
    }
}
