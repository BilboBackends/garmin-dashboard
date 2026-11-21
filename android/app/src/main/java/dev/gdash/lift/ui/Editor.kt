package dev.gdash.lift.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.DatePicker
import androidx.compose.material3.DatePickerDialog
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.rememberDatePickerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import dev.gdash.lift.DEFAULT_UNITS
import dev.gdash.lift.Exercise
import dev.gdash.lift.displayUnit
import dev.gdash.lift.liftUnit
import dev.gdash.lift.LiftSet
import dev.gdash.lift.Repo
import dev.gdash.lift.SyncWorker
import dev.gdash.lift.Units
import dev.gdash.lift.Workout
import dev.gdash.lift.template
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.debounce
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.util.Locale
import kotlin.math.roundToInt

// ---- editable state (text fields hold display units; converted on save) ----
class EditSet(weight: String, reps: String) {
    var weight by mutableStateOf(weight)
    var reps by mutableStateOf(reps)
}

class EditExercise(name: String, sets: List<EditSet>, unit: Units) {
    var name by mutableStateOf(name)
    /** Unit of the numbers in the weight boxes. Switching it keeps the numbers (it says what they mean). */
    var unit by mutableStateOf(unit)
    val sets = mutableStateListOf<EditSet>().apply { addAll(sets) }
}

class EditState(val uuid: String?, date: LocalDate, val startedAt: Long) {
    var date by mutableStateOf(date)
    val exercises = mutableStateListOf<EditExercise>()
    var rpe by mutableStateOf(0f)
    var duration by mutableStateOf("")
    var notes by mutableStateOf("")
    var dirty by mutableStateOf(false)

    fun load(list: List<Exercise>, units: Units) {
        exercises.clear()
        list.forEach { e ->
            val u = e.displayUnit(units)
            exercises.add(EditExercise(e.name, e.sets.map { s -> EditSet(u.format(s.weightKg), s.reps?.toString() ?: "") }, u))
        }
    }

    fun toDraft(): JSONObject = JSONObject().apply {
        put("uuid", uuid ?: "")
        put("date", date.toString())
        put("started_at", startedAt)
        put("rpe", rpe.toDouble())
        put("duration", duration)
        put("notes", notes)
        put("exercises", JSONArray().apply {
            exercises.forEach { e ->
                put(JSONObject().put("name", e.name).put("unit", e.unit.label).put("sets", JSONArray().apply {
                    e.sets.forEach { s -> put(JSONObject().put("w", s.weight).put("r", s.reps)) }
                }))
            }
        })
    }

    /** Validated workout, or an error message. Mirrors the PC's checks so nothing is refused later. */
    fun toWorkout(units: Units, base: Workout?): Pair<Workout?, String?> {
        if (date.isAfter(LocalDate.now())) return null to "That date is in the future."
        val out = mutableListOf<Exercise>()
        for (e in exercises) {
            val name = e.name.trim().replace(Regex("\\s+"), " ")
            val sets = mutableListOf<LiftSet>()
            for (s in e.sets) {
                if (s.weight.isBlank() && s.reps.isBlank()) continue
                val w = s.weight.replace(',', '.').toDoubleOrNull() ?: if (s.weight.isBlank()) 0.0 else return null to "${name.ifEmpty { "An exercise" }}: '${s.weight}' is not a weight."
                val r = s.reps.toDoubleOrNull()?.roundToInt() ?: if (s.reps.isBlank()) 0 else return null to "${name.ifEmpty { "An exercise" }}: '${s.reps}' is not a number of reps."
                val kg = e.unit.toKg(w)
                if (kg !in 0.0..1000.0 || r !in 0..100) return null to "$name: weight must be 0-1000 kg and reps 0-100."
                sets.add(LiftSet((kg * 1000).roundToInt() / 1000.0, r))
            }
            if (sets.isEmpty()) continue
            if (name.isEmpty()) return null to "Every exercise needs a name."
            out.add(Exercise(name.take(60), sets, e.unit))
        }
        if (out.isEmpty()) return null to "Enter at least one set with reps."
        val mins = duration.toDoubleOrNull()
        if (duration.isNotBlank() && (mins == null || mins !in 1.0..600.0)) return null to "Duration must be 1-600 minutes."
        val w = Workout(
            uuid = uuid ?: java.util.UUID.randomUUID().toString(), date = date, exercises = out,
            rpe = if (rpe >= 1f) rpe.roundToInt().toDouble() else null, durationMin = mins, notes = notes.trim().take(500),
        )
        return (base?.let { w.copy(updatedAt = it.updatedAt) } ?: w) to null
    }

    companion object {
        fun fromDraft(o: JSONObject, units: Units): EditState {
            val s = EditState(o.optString("uuid").ifEmpty { null }, LocalDate.parse(o.getString("date")), o.optLong("started_at", System.currentTimeMillis()))
            s.rpe = o.optDouble("rpe", 0.0).toFloat()
            s.duration = o.optString("duration", "")
            s.notes = o.optString("notes", "")
            val ex = o.optJSONArray("exercises") ?: JSONArray()
            for (i in 0 until ex.length()) {
                val e = ex.getJSONObject(i)
                val sets = e.optJSONArray("sets") ?: JSONArray()
                s.exercises.add(EditExercise(e.optString("name"), (0 until sets.length()).map { j ->
                    sets.getJSONObject(j).let { EditSet(it.optString("w"), it.optString("r")) }
                }, Units.parse(e.optString("unit")) ?: DEFAULT_UNITS[e.optString("name")] ?: units))
            }
            s.dirty = true
            return s
        }
    }
}

private val TITLE_FMT = DateTimeFormatter.ofPattern("EEEE d MMM")
private val CLOCK_FMT = DateTimeFormatter.ofPattern("h:mm a")

@OptIn(ExperimentalMaterial3Api::class, kotlinx.coroutines.FlowPreview::class)
@Composable
fun EditorScreen(uuid: String?, startDate: LocalDate, onDone: () -> Unit) {
    val ctx = LocalContext.current
    val units by Repo.units.collectAsState()
    val existing = remember(uuid) { uuid?.let { Repo.get(it) } }
    val state = remember(uuid) {
        val draft = Repo.loadDraft()
        if (draft != null && draft.optString("uuid") == (uuid ?: "")) EditState.fromDraft(draft, units)
        else EditState(uuid, existing?.date ?: startDate, System.currentTimeMillis()).apply {
            if (existing != null) {
                load(existing.exercises, units)
                rpe = existing.rpe?.toFloat() ?: 0f
                duration = existing.durationMin?.let { if (it % 1.0 == 0.0) it.toInt().toString() else it.toString() } ?: ""
                notes = existing.notes
            } else {
                load(template(Repo.snapshot(), date), units)
            }
        }
    }
    val snackbar = remember { SnackbarHostState() }
    val scope = rememberCoroutineScope()
    var askLeave by remember { mutableStateOf(false) }
    var askDelete by remember { mutableStateOf(false) }
    var pickDate by remember { mutableStateOf(false) }
    var addExercise by remember { mutableStateOf<Int?>(null) }   // index to rename, or -1 for a new exercise
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }

    LaunchedEffect(Unit) { while (true) { delay(30_000); now = System.currentTimeMillis() } }
    // Autosave a draft as soon as anything changes, so closing the app mid-workout loses nothing.
    LaunchedEffect(state) {
        snapshotFlow { state.toDraft().toString() to state.dirty }.debounce(500).collect { (json, dirty) ->
            if (dirty) Repo.saveDraft(JSONObject(json))
        }
    }

    fun save() {
        if (existing == null && state.duration.isBlank()) {
            val mins = ((System.currentTimeMillis() - state.startedAt) / 60_000.0).roundToInt()
            if (mins in 5..240) state.duration = mins.toString()
        }
        val (w, err) = state.toWorkout(units, existing)
        if (err != null) { scope.launch { snackbar.showSnackbar(err) }; return }
        Repo.save(w!!)
        Repo.clearDraft()
        SyncWorker.soon(ctx)
        onDone()
    }

    BackHandler { if (state.dirty) askLeave = true else { Repo.clearDraft(); onDone() } }
    val touch = { state.dirty = true }

    Scaffold(
        topBar = {
            TopAppBar(
                navigationIcon = {
                    IconButton(onClick = { if (state.dirty) askLeave = true else onDone() }) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                    }
                },
                title = {
                    Column(Modifier.clickable { pickDate = true }) {
                        Text(state.date.format(TITLE_FMT), style = MaterialTheme.typography.titleMedium)
                        Text(if (existing == null) "Started ${Instant.ofEpochMilli(state.startedAt).atZone(java.time.ZoneId.systemDefault()).format(CLOCK_FMT)} · ${(now - state.startedAt) / 60_000} min · tap to change date" else "Tap to change date",
                            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                },
                actions = {
                    if (existing != null) IconButton(onClick = { askDelete = true }) { Icon(Icons.Default.Delete, contentDescription = "Delete workout") }
                    TextButton(onClick = ::save) { Text("Save", fontWeight = FontWeight.SemiBold) }
                },
            )
        },
        snackbarHost = { SnackbarHost(snackbar) },
    ) { pad ->
        LazyColumn(
            Modifier.imePadding(),
            contentPadding = PaddingValues(start = 12.dp, end = 12.dp, top = pad.calculateTopPadding() + 4.dp, bottom = pad.calculateBottomPadding() + 32.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            itemsIndexed(state.exercises, key = { i, e -> "${i}-${System.identityHashCode(e)}" }) { i, ex ->
                ExerciseCard(ex, onRename = { addExercise = i }, onRemove = { state.exercises.removeAt(i); touch() }, touch = touch)
            }
            item {
                OutlinedButton(onClick = { addExercise = -1 }, modifier = Modifier.fillMaxWidth()) { Text("+ Add exercise") }
            }
            item {
                Card {
                    Column(Modifier.padding(16.dp)) {
                        Text(if (state.rpe >= 1f) "How hard was it: ${state.rpe.roundToInt()} / 10" else "How hard was it: not set", style = MaterialTheme.typography.titleSmall)
                        Slider(value = state.rpe, onValueChange = { state.rpe = it.roundToInt().toFloat(); touch() }, valueRange = 0f..10f, steps = 9)
                        OutlinedTextField(value = state.duration, onValueChange = { state.duration = it.filter { c -> c.isDigit() || c == '.' }; touch() },
                            label = { Text(if (existing == null) "Duration (min) – filled from the timer if blank" else "Duration (min)") },
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number), singleLine = true, modifier = Modifier.fillMaxWidth())
                        Spacer(Modifier.height(8.dp))
                        OutlinedTextField(value = state.notes, onValueChange = { state.notes = it.take(500); touch() }, label = { Text("Notes") },
                            modifier = Modifier.fillMaxWidth(), minLines = 2)
                    }
                }
            }
        }
    }

    if (askLeave) {
        AlertDialog(
            onDismissRequest = { askLeave = false },
            title = { Text("Save this workout?") },
            text = { Text("You have changes that are not saved.") },
            confirmButton = { TextButton(onClick = { askLeave = false; save() }) { Text("Save") } },
            dismissButton = {
                Row {
                    TextButton(onClick = { askLeave = false }) { Text("Keep editing") }
                    TextButton(onClick = { askLeave = false; Repo.clearDraft(); onDone() }) { Text("Discard") }
                }
            },
        )
    }
    if (askDelete && existing != null) {
        AlertDialog(
            onDismissRequest = { askDelete = false },
            title = { Text("Delete this workout?") },
            text = { Text("It is also removed from the dashboard at the next sync.") },
            confirmButton = { TextButton(onClick = { Repo.delete(existing.uuid); Repo.clearDraft(); SyncWorker.soon(ctx); onDone() }) { Text("Delete") } },
            dismissButton = { TextButton(onClick = { askDelete = false }) { Text("Cancel") } },
        )
    }
    if (pickDate) {
        val picker = rememberDatePickerState(initialSelectedDateMillis = state.date.atStartOfDay(ZoneOffset.UTC).toInstant().toEpochMilli())
        DatePickerDialog(
            onDismissRequest = { pickDate = false },
            confirmButton = {
                TextButton(onClick = {
                    picker.selectedDateMillis?.let { ms ->
                        val d = Instant.ofEpochMilli(ms).atZone(ZoneOffset.UTC).toLocalDate()
                        if (d != state.date) {
                            val reload = existing == null && !state.dirty
                            state.date = d
                            if (reload) state.load(template(Repo.snapshot(), d), units)     // that weekday's routine
                            touch()
                        }
                    }
                    pickDate = false
                }) { Text("OK") }
            },
            dismissButton = { TextButton(onClick = { pickDate = false }) { Text("Cancel") } },
        ) { DatePicker(state = picker) }
    }
    addExercise?.let { idx ->
        ExerciseNameDialog(
            initial = if (idx >= 0) state.exercises[idx].name else "",
            onDismiss = { addExercise = null },
            onPick = { name ->
                val history = Repo.snapshot()
                val u = liftUnit(history, name, units)
                if (idx >= 0) state.exercises[idx].let { it.name = name; it.unit = u }
                else {
                    val last = history.filter { !it.deleted }.sortedBy { it.date }.flatMap { it.exercises }.lastOrNull { it.name == name }
                    state.exercises.add(EditExercise(name, last?.sets?.map { EditSet(u.format(it.weightKg), it.reps?.toString() ?: "") }
                        ?: List(3) { EditSet("", "") }, u))
                }
                touch()
                addExercise = null
            },
        )
    }
}

@Composable
private fun ExerciseCard(ex: EditExercise, onRename: () -> Unit, onRemove: () -> Unit, touch: () -> Unit) {
    Card {
        Column(Modifier.padding(start = 12.dp, end = 4.dp, top = 6.dp, bottom = 8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(ex.name.ifEmpty { "Choose exercise" }, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.weight(1f).clickable(onClick = onRename).padding(vertical = 8.dp))
                IconButton(onClick = onRemove) { Icon(Icons.Default.Close, contentDescription = "Remove ${ex.name}") }
            }
            Row(Modifier.padding(end = 40.dp), verticalAlignment = Alignment.CenterVertically) {
                Spacer(Modifier.width(26.dp))
                Row(Modifier.weight(1.25f), horizontalArrangement = Arrangement.Center, verticalAlignment = Alignment.CenterVertically) {
                    Text("Weight", style = MaterialTheme.typography.labelSmall)
                    Spacer(Modifier.width(6.dp))
                    // Tap to switch this exercise between lb and kg (e.g. a machine with a kg stack).
                    Units.entries.forEach { u ->
                        val on = ex.unit == u
                        Surface(shape = RoundedCornerShape(6.dp), color = if (on) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.surface,
                            border = BorderStroke(1.dp, MaterialTheme.colorScheme.primary),
                            modifier = Modifier.padding(horizontal = 2.dp).clickable { if (!on) { ex.unit = u; touch() } }) {
                            Text(u.label, Modifier.padding(horizontal = 10.dp, vertical = 4.dp), style = MaterialTheme.typography.labelMedium,
                                color = if (on) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.primary)
                        }
                    }
                }
                Text("Reps", Modifier.weight(1f), style = MaterialTheme.typography.labelSmall, textAlign = TextAlign.Center)
            }
            ex.sets.forEachIndexed { si, s ->
                Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(vertical = 2.dp)) {
                    Text("${si + 1}", Modifier.width(26.dp), color = MaterialTheme.colorScheme.onSurfaceVariant)
                    Stepper(s.weight, { s.weight = it; touch() }, ex.unit.step, decimals = true, Modifier.weight(1.25f))
                    Stepper(s.reps, { s.reps = it; touch() }, 1.0, decimals = false, Modifier.weight(1f))
                    IconButton(onClick = { ex.sets.removeAt(si); touch() }, modifier = Modifier.size(40.dp)) {
                        Icon(Icons.Default.Close, contentDescription = "Remove set ${si + 1}", modifier = Modifier.size(18.dp), tint = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
            TextButton(onClick = {
                val last = ex.sets.lastOrNull()
                ex.sets.add(EditSet(last?.weight ?: "", last?.reps ?: "")); touch()
            }) { Text("+ Add set") }
        }
    }
}

/** A number with big − / + buttons either side, for one-handed use between sets. */
@Composable
private fun Stepper(value: String, onChange: (String) -> Unit, step: Double, decimals: Boolean, modifier: Modifier) {
    fun bump(dir: Int) {
        val cur = value.replace(',', '.').toDoubleOrNull() ?: 0.0
        val next = maxOf(0.0, cur + dir * step)
        onChange(if (!decimals || next % 1.0 == 0.0) next.roundToInt().toString() else String.format(Locale.US, "%.2f", next).trimEnd('0').trimEnd('.'))
    }
    Row(modifier, verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.Center) {
        StepButton("−") { bump(-1) }
        Surface(shape = RoundedCornerShape(8.dp), border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
            modifier = Modifier.weight(1f).heightIn(min = 44.dp)) {
            Box(contentAlignment = Alignment.Center) {
                BasicTextField(
                    value = value,
                    onValueChange = { t -> onChange(t.filter { it.isDigit() || (decimals && (it == '.' || it == ',')) }.take(6)) },
                    singleLine = true,
                    textStyle = TextStyle(fontSize = 18.sp, fontWeight = FontWeight.SemiBold, textAlign = TextAlign.Center, color = MaterialTheme.colorScheme.onSurface),
                    keyboardOptions = KeyboardOptions(keyboardType = if (decimals) KeyboardType.Decimal else KeyboardType.Number),
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 4.dp, vertical = 10.dp),
                    cursorBrush = androidx.compose.ui.graphics.SolidColor(MaterialTheme.colorScheme.primary),
                )
            }
        }
        StepButton("+") { bump(1) }
    }
}

@Composable
private fun StepButton(label: String, onClick: () -> Unit) {
    Box(Modifier.size(width = 38.dp, height = 44.dp).clickable(onClick = onClick), contentAlignment = Alignment.Center) {
        Text(label, fontSize = 22.sp, color = MaterialTheme.colorScheme.primary)
    }
}

@Composable
private fun ExerciseNameDialog(initial: String, onDismiss: () -> Unit, onPick: (String) -> Unit) {
    var text by remember { mutableStateOf(initial) }
    val known = remember { Repo.knownExercises() }
    val matches = known.filter { text.isBlank() || it.contains(text.trim(), ignoreCase = true) }.take(8)
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(if (initial.isEmpty()) "Add exercise" else "Rename exercise") },
        text = {
            Column {
                OutlinedTextField(value = text, onValueChange = { text = it.take(60) }, singleLine = true, label = { Text("Name") }, modifier = Modifier.fillMaxWidth())
                Spacer(Modifier.height(6.dp))
                matches.forEach { m ->
                    Text(m, Modifier.fillMaxWidth().clickable { onPick(m) }.padding(vertical = 10.dp))
                    HorizontalDivider()
                }
            }
        },
        confirmButton = { TextButton(onClick = { if (text.isNotBlank()) onPick(text.trim()) }, enabled = text.isNotBlank()) { Text("OK") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}
