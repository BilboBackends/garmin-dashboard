package dev.gdash.lift

import android.content.Context
import android.content.SharedPreferences
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.time.LocalDate
import kotlin.math.roundToInt

/**
 * Local store. Every workout lives in workouts.json in the app's private files, including
 * deletions that have not reached the PC yet (kept as tombstones until the PC confirms them).
 * A workout being edited is autosaved as a draft so it survives the app being closed mid-session.
 */
object Repo {
    private lateinit var file: File
    private lateinit var draftFile: File
    private lateinit var daysFile: File
    private var dayMap: Map<LocalDate, DayLog> = emptyMap()
    private val _days = MutableStateFlow<Map<LocalDate, DayLog>>(emptyMap())
    /** Daily log (nights out, body weight) by date. */
    val days: StateFlow<Map<LocalDate, DayLog>> = _days.asStateFlow()
    lateinit var prefs: SharedPreferences
        private set
    private val lock = Any()
    private var all: List<Workout> = emptyList()

    private val _workouts = MutableStateFlow<List<Workout>>(emptyList())
    /** Visible workouts, newest first. */
    val workouts: StateFlow<List<Workout>> = _workouts.asStateFlow()

    private val _status = MutableStateFlow(SyncStatus())
    val status: StateFlow<SyncStatus> = _status.asStateFlow()

    private val _units = MutableStateFlow(Units.LB)
    val units: StateFlow<Units> = _units.asStateFlow()

    private var ready = false

    fun init(context: Context) = synchronized(lock) {
        if (ready) return
        file = File(context.filesDir, "workouts.json")
        draftFile = File(context.filesDir, "draft.json")
        daysFile = File(context.filesDir, "days.json")
        dayMap = runCatching {
            val arr = JSONArray(daysFile.readText())
            (0 until arr.length()).map { DayLog.fromJson(arr.getJSONObject(it)) }.associateBy { it.date }
        }.getOrDefault(emptyMap())
        _days.value = dayMap
        prefs = context.getSharedPreferences("liftlog", Context.MODE_PRIVATE)
        all = runCatching {
            val arr = JSONArray(file.readText())
            (0 until arr.length()).map { Workout.fromJson(arr.getJSONObject(it)) }
        }.getOrDefault(emptyList())
        _units.value = if (prefs.getString("units", "lb") == "kg") Units.KG else Units.LB
        migrateUnits()
        _status.value = SyncStatus.fromPrefs(prefs)
        publish()
        ready = true
    }

    /**
     * One-time fix when per-exercise units arrived: lat pulldown and ab crunch had been typed in kg
     * (what the machines show) but saved as the app-wide unit. Re-read those numbers as kg and queue
     * the corrected workouts for the PC.
     */
    private fun migrateUnits() {
        if (prefs.getBoolean("units_v2", false)) return
        val now = System.currentTimeMillis()
        all = all.map { w ->
            if (w.deleted || w.exercises.none { it.unit == null && DEFAULT_UNITS[it.name] != null }) return@map w
            w.copy(
                exercises = w.exercises.map { e ->
                    val u = DEFAULT_UNITS[e.name]
                    if (e.unit != null || u == null) e
                    else e.copy(unit = u, sets = e.sets.map { s ->
                        s.copy(weightKg = s.weightKg?.let { kg -> (u.toKg(_units.value.fromKg(kg)) * 1000).roundToInt() / 1000.0 })
                    })
                },
                updatedAt = maxOf(now, w.updatedAt + 1), pending = true, error = null,
            )
        }
        persist()
        prefs.edit().putBoolean("units_v2", true).apply()
    }

    private fun publish() {
        _workouts.value = all.filter { !it.deleted }.sortedWith(compareByDescending<Workout> { it.date }.thenByDescending { it.updatedAt })
    }

    private fun persist() {
        val arr = JSONArray()
        all.forEach { arr.put(it.toLocal()) }
        val tmp = File(file.parentFile, "workouts.json.tmp")
        tmp.writeText(arr.toString())
        tmp.renameTo(file)
    }

    fun snapshot(): List<Workout> = synchronized(lock) { all.toList() }

    fun get(uuid: String): Workout? = synchronized(lock) { all.firstOrNull { it.uuid == uuid && !it.deleted } }

    /** Save a workout edited on this phone; it is queued for the PC. */
    fun save(w: Workout) = synchronized(lock) {
        val fresh = w.copy(updatedAt = maxOf(System.currentTimeMillis(), (all.firstOrNull { it.uuid == w.uuid }?.updatedAt ?: 0) + 1),
            pending = true, error = null, deleted = false)
        all = all.filter { it.uuid != w.uuid } + fresh
        persist(); publish()
    }

    fun delete(uuid: String) = synchronized(lock) {
        val old = all.firstOrNull { it.uuid == uuid } ?: return
        all = all.filter { it.uuid != uuid } + old.copy(deleted = true, pending = true, error = null,
            updatedAt = maxOf(System.currentTimeMillis(), old.updatedAt + 1))
        persist(); publish()
    }

    fun pending(): List<Workout> = synchronized(lock) { all.filter { it.pending } }

    /** Workouts and daily-log days not yet confirmed by the PC. */
    fun pendingCount(): Int = synchronized(lock) { all.count { it.pending } + dayMap.values.count { it.pending } }

    // ---- daily log ----
    private fun persistDays() {
        val arr = JSONArray()
        dayMap.values.sortedBy { it.date }.forEach { arr.put(it.toLocal()) }
        val tmp = File(daysFile.parentFile, "days.json.tmp")
        tmp.writeText(arr.toString())
        tmp.renameTo(daysFile)
        _days.value = dayMap
    }

    fun saveDay(d: DayLog) = synchronized(lock) {
        val old = dayMap[d.date]
        dayMap = dayMap + (d.date to d.copy(updatedAt = maxOf(System.currentTimeMillis(), (old?.updatedAt ?: 0) + 1), pending = true))
        persistDays()
    }

    fun pendingDays(): List<DayLog> = synchronized(lock) { dayMap.values.filter { it.pending } }

    fun applyDaySync(sent: Map<LocalDate, Long>, incoming: List<DayLog>) = synchronized(lock) {
        val m = dayMap.toMutableMap()
        for ((d, at) in sent) m[d]?.let { if (it.updatedAt == at) m[d] = it.copy(pending = false) }
        for (x in incoming) {
            val cur = m[x.date]
            if (cur != null && cur.pending && cur.updatedAt > x.updatedAt) continue
            m[x.date] = x.copy(pending = false)
        }
        dayMap = m
        persistDays()
    }

    /**
     * Apply a sync response. [sent] is what was pushed (uuid to updatedAt) so a workout edited again
     * while the request was in flight stays pending.
     */
    fun applySync(sent: Map<String, Long>, incoming: List<Workout>, rejected: Map<String, String>) = synchronized(lock) {
        val byId = all.associateBy { it.uuid }.toMutableMap()
        for ((uid, at) in sent) {
            val cur = byId[uid] ?: continue
            if (cur.updatedAt != at) continue
            val err = rejected[uid]
            byId[uid] = cur.copy(pending = false, error = err)
            if (cur.deleted && err == null) byId.remove(uid)       // the PC has the deletion: drop the tombstone
        }
        for (w in incoming) {
            val cur = byId[w.uuid]
            if (cur != null && cur.pending && cur.updatedAt > w.updatedAt) continue   // ours is newer; it goes next time
            if (w.deleted) byId.remove(w.uuid) else byId[w.uuid] = w.copy(pending = false, error = null)
        }
        all = byId.values.toList()
        persist(); publish()
    }

    // ---- draft of the workout being edited ----
    fun saveDraft(json: JSONObject) {
        runCatching { draftFile.writeText(json.toString()) }
    }

    fun loadDraft(): JSONObject? = runCatching { JSONObject(draftFile.readText()) }.getOrNull()

    fun clearDraft() {
        draftFile.delete()
    }

    // ---- settings ----
    fun setUnits(u: Units) {
        prefs.edit().putString("units", if (u == Units.KG) "kg" else "lb").apply()
        _units.value = u
    }

    fun knownExercises(): List<String> {
        val fromPc = prefs.getStringSet("known_exercises", emptySet()) ?: emptySet()
        val local = snapshot().flatMap { w -> w.exercises.map { it.name } }
        return (REGIONS.keys + fromPc + local).toSortedSet().toList()
    }

    fun updateStatus(block: (SyncStatus) -> SyncStatus) {
        val s = block(_status.value)
        s.save(prefs)
        _status.value = s
    }
}

/** What the app knows about the connection to the PC. */
data class SyncStatus(
    val token: String? = null,
    val pcName: String? = null,
    val manualHost: String? = null,
    val lastHost: String? = null,
    val since: Long = 0,
    val lastSyncAt: Long = 0,
    val lastAttemptAt: Long = 0,
    val message: String? = null,
    val running: Boolean = false,
) {
    val paired: Boolean get() = token != null

    fun save(p: SharedPreferences) {
        p.edit().putString("token", token).putString("pc_name", pcName).putString("manual_host", manualHost)
            .putString("last_host", lastHost).putLong("since", since).putLong("last_sync_at", lastSyncAt)
            .putLong("last_attempt_at", lastAttemptAt).putString("message", message).apply()
    }

    companion object {
        fun fromPrefs(p: SharedPreferences) = SyncStatus(
            token = p.getString("token", null), pcName = p.getString("pc_name", null),
            manualHost = p.getString("manual_host", null), lastHost = p.getString("last_host", null),
            since = p.getLong("since", 0), lastSyncAt = p.getLong("last_sync_at", 0),
            lastAttemptAt = p.getLong("last_attempt_at", 0), message = p.getString("message", null),
        )
    }
}
