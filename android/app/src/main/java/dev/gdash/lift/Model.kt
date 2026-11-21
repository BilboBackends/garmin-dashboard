package dev.gdash.lift

import org.json.JSONArray
import org.json.JSONObject
import java.time.DayOfWeek
import java.time.LocalDate
import java.util.UUID
import kotlin.math.roundToInt

const val KG_PER_LB = 0.45359237

data class LiftSet(val weightKg: Double?, val reps: Int?)

/** [unit] is the unit this exercise was entered in (null = the app setting). Weights are always kg. */
data class Exercise(val name: String, val sets: List<LiftSet>, val unit: Units? = null)

/** One training session. Same fields as the dashboard's strength.json, plus local sync state. */
data class Workout(
    val uuid: String = UUID.randomUUID().toString(),
    val date: LocalDate,
    val exercises: List<Exercise>,
    val rpe: Double? = null,
    val durationMin: Double? = null,
    val notes: String = "",
    val updatedAt: Long = System.currentTimeMillis(),
    val deleted: Boolean = false,
    /** Changed on this phone and not yet confirmed by the PC. */
    val pending: Boolean = true,
    /** Set when the PC refused this version (shown in the list until it is edited again). */
    val error: String? = null,
) {
    val volumeKg: Double get() = exercises.sumOf { e -> e.sets.sumOf { (it.weightKg ?: 0.0) * (it.reps ?: 0) } }
    val hasLegs: Boolean get() = exercises.any { region(it.name) == "lower" }

    fun toWire(): JSONObject = JSONObject().apply {
        put("uuid", uuid)
        put("updated_at", updatedAt)
        if (deleted) {
            put("deleted", true)
            return@apply
        }
        put("date", date.toString())
        put("exercises", JSONArray().apply {
            exercises.forEach { e ->
                put(JSONObject().apply {
                    put("name", e.name)
                    e.unit?.let { put("unit", it.label) }
                    put("sets", JSONArray().apply {
                        e.sets.forEach { s ->
                            put(JSONObject().apply {
                                put("weight_kg", s.weightKg ?: 0.0)
                                put("reps", s.reps ?: 0)
                            })
                        }
                    })
                })
            }
        })
        put("rpe", rpe ?: JSONObject.NULL)
        put("duration_min", durationMin ?: JSONObject.NULL)
        put("notes", notes)
    }

    fun toLocal(): JSONObject = toWire().apply {
        put("pending", pending)
        put("error", error ?: JSONObject.NULL)
        if (deleted) {
            put("date", date.toString())
        }
    }

    companion object {
        fun fromJson(o: JSONObject, pending: Boolean = o.optBoolean("pending", false)): Workout {
            val ex = o.optJSONArray("exercises") ?: JSONArray()
            return Workout(
                uuid = o.getString("uuid"),
                date = LocalDate.parse(o.optString("date", LocalDate.now().toString())),
                exercises = (0 until ex.length()).map { i ->
                    val e = ex.getJSONObject(i)
                    val sets = e.optJSONArray("sets") ?: JSONArray()
                    Exercise(e.getString("name"), (0 until sets.length()).map { j ->
                        val s = sets.getJSONObject(j)
                        LiftSet(s.optDoubleOrNull("weight_kg"), s.optIntOrNull("reps"))
                    }, Units.parse(e.optString("unit")))
                },
                rpe = o.optDoubleOrNull("rpe"),
                durationMin = o.optDoubleOrNull("duration_min"),
                notes = o.optString("notes", ""),
                updatedAt = o.optLong("updated_at", System.currentTimeMillis()),
                deleted = o.optBoolean("deleted", false),
                pending = pending,
                error = if (o.isNull("error")) null else o.optString("error", "").ifEmpty { null },
            )
        }
    }
}

/** One day of the daily log: a night out (tagged on the evening it happened) and body weight. */
data class DayLog(
    val date: LocalDate,
    val nightOut: Boolean = false,
    val weightKg: Double? = null,
    val updatedAt: Long = System.currentTimeMillis(),
    val pending: Boolean = true,
) {
    fun toWire(): JSONObject = JSONObject().put("date", date.toString()).put("night_out", nightOut)
        .put("weight_kg", weightKg ?: JSONObject.NULL).put("updated_at", updatedAt)

    fun toLocal(): JSONObject = toWire().put("pending", pending)

    companion object {
        fun fromJson(o: JSONObject, pending: Boolean = o.optBoolean("pending", false)) = DayLog(
            LocalDate.parse(o.getString("date")), o.optBoolean("night_out", false), o.optDoubleOrNull("weight_kg"),
            o.optLong("updated_at", 0), pending,
        )
    }
}

/** Body weight to one decimal in the chosen unit. */
fun Units.formatBody(kg: Double?): String =
    if (kg == null) "" else String.format(java.util.Locale.US, "%.1f", fromKg(kg)).removeSuffix(".0")

fun JSONObject.optDoubleOrNull(key: String): Double? =
    if (!has(key) || isNull(key)) null else optDouble(key).takeUnless { it.isNaN() }

fun JSONObject.optIntOrNull(key: String): Int? =
    if (!has(key) || isNull(key)) null else optDouble(key).takeUnless { it.isNaN() }?.roundToInt()

// ---- routine and lift maths (kept in step with gdash/strength.py) ----

val REGIONS = mapOf(
    "Squat" to "lower", "Deadlift" to "lower", "Bench press" to "push",
    "Lat pulldown" to "pull", "Ab crunch" to "core",
)

fun region(name: String): String = REGIONS[name] ?: "other"

/** Tuesday swaps squat for deadlift; Thursday and Saturday are the same. */
val DEFAULT_ROUTINES: Map<DayOfWeek, List<String>> = mapOf(
    DayOfWeek.TUESDAY to listOf("Deadlift", "Bench press", "Lat pulldown", "Ab crunch"),
    DayOfWeek.THURSDAY to listOf("Squat", "Bench press", "Lat pulldown", "Ab crunch"),
    DayOfWeek.SATURDAY to listOf("Squat", "Bench press", "Lat pulldown", "Ab crunch"),
)
val PLANNED_DAYS = DEFAULT_ROUTINES.keys

/** Exercises entered in kg unless changed (this gym's cable machines). Same as DEFAULT_UNITS on the PC. */
val DEFAULT_UNITS: Map<String, Units> = mapOf("Lat pulldown" to Units.KG, "Ab crunch" to Units.KG)

/** The unit [name] was last entered in, else its default, else the app setting. */
fun liftUnit(history: List<Workout>, name: String, global: Units): Units =
    history.filter { !it.deleted }.sortedBy { it.date }.flatMap { it.exercises }.lastOrNull { it.name == name && it.unit != null }?.unit
        ?: DEFAULT_UNITS[name] ?: global

fun Exercise.displayUnit(global: Units): Units = unit ?: DEFAULT_UNITS[name] ?: global

/** Estimated one-rep max (Epley) for sets of 1-12 reps. */
fun e1rm(weightKg: Double?, reps: Int?): Double? {
    if (weightKg == null || weightKg <= 0 || reps == null || reps !in 1..12) return null
    return if (reps == 1) weightKg else weightKg * (1 + reps / 30.0)
}

fun bestE1rm(e: Exercise): Double? = e.sets.mapNotNull { e1rm(it.weightKg, it.reps) }.maxOrNull()

/**
 * Starting point for a new workout on [day]: the exercises of the latest workout on the same
 * weekday (so routine changes carry forward), else the default routine; each exercise pre-filled
 * with the sets from the last time it was done.
 */
fun template(history: List<Workout>, day: LocalDate): List<Exercise> {
    val past = history.filter { !it.deleted }.sortedBy { it.date }
    val sameDay = past.lastOrNull { it.date.dayOfWeek == day.dayOfWeek }
    val names = sameDay?.exercises?.map { it.name }
        ?: DEFAULT_ROUTINES[day.dayOfWeek] ?: DEFAULT_ROUTINES.getValue(DayOfWeek.THURSDAY)
    val lastSets = mutableMapOf<String, List<LiftSet>>()
    past.forEach { w -> w.exercises.forEach { lastSets[it.name] = it.sets } }
    val units = DEFAULT_UNITS.toMutableMap()
    past.forEach { w -> w.exercises.forEach { e -> e.unit?.let { units[e.name] = it } } }
    return names.map { n -> Exercise(n, lastSets[n] ?: List(3) { LiftSet(null, null) }, units[n]) }
}

// ---- units ----

enum class Units(val label: String, val step: Double) {
    LB("lb", 5.0), KG("kg", 2.5);

    fun fromKg(kg: Double): Double = if (this == KG) kg else kg / KG_PER_LB
    fun toKg(v: Double): Double = if (this == KG) v else v * KG_PER_LB

    /** Display value rounded to 0.5 lb or 0.25 kg, without trailing zeros. */
    companion object {
        fun parse(s: String?): Units? = entries.firstOrNull { it.label == s }
    }

    fun format(kg: Double?): String {
        if (kg == null) return ""
        val q = if (this == KG) 0.25 else 0.5
        val v = (fromKg(kg) / q).roundToInt() * q
        return if (v % 1.0 == 0.0) v.toInt().toString() else v.toString()
    }
}

fun Workout.summary(units: Units): String = exercises.joinToString(" · ") { e ->
    val top = e.sets.maxByOrNull { it.weightKg ?: 0.0 }
    val reps = e.sets.mapNotNull { it.reps }
    val repTxt = if (reps.isNotEmpty() && reps.all { it == reps[0] }) "${e.sets.size}×${reps[0]}" else "${e.sets.size} sets"
    val w = top?.weightKg?.takeIf { it > 0 }?.let { " @ ${units.format(it)} ${units.label}" } ?: ""
    "${e.name} $repTxt$w"
}
