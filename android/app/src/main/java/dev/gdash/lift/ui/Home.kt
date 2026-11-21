package dev.gdash.lift.ui

import android.text.format.DateUtils
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import dev.gdash.lift.PLANNED_DAYS
import dev.gdash.lift.Repo
import dev.gdash.lift.Sync
import dev.gdash.lift.Units
import dev.gdash.lift.Workout
import dev.gdash.lift.bestE1rm
import dev.gdash.lift.summary
import dev.gdash.lift.template
import kotlinx.coroutines.launch
import java.time.LocalDate
import java.time.format.DateTimeFormatter
import java.time.format.TextStyle
import java.util.Locale

private val DAY_FMT = DateTimeFormatter.ofPattern("EEE d MMM")

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HomeScreen(onEdit: (String?, LocalDate) -> Unit, onSettings: () -> Unit) {
    val workouts by Repo.workouts.collectAsState()
    val status by Repo.status.collectAsState()
    val units by Repo.units.collectAsState()
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val today = LocalDate.now()
    val draft = Repo.loadDraft()

    Scaffold(topBar = {
        TopAppBar(title = { Text("Lift Log") }, actions = {
            IconButton(onClick = onSettings) { Icon(Icons.Default.Settings, contentDescription = "Settings") }
        })
    }) { pad ->
        LazyColumn(
            contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = pad.calculateTopPadding() + 4.dp, bottom = pad.calculateBottomPadding() + 24.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            item {
                SyncCard(status.paired, status.running, status.lastSyncAt, status.message, Repo.pending().size,
                    onSync = { scope.launch { Sync.syncNow(ctx) } }, onSetup = onSettings)
            }
            if (draft != null) {
                item {
                    Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.tertiaryContainer)) {
                        Row(Modifier.padding(16.dp).fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) {
                                Text("Workout in progress", fontWeight = FontWeight.SemiBold)
                                Text("Saved automatically. Pick up where you left off.", style = MaterialTheme.typography.bodySmall)
                            }
                            Button(onClick = { onEdit(draft.optString("uuid").ifEmpty { null }, LocalDate.parse(draft.optString("date", today.toString()))) }) { Text("Resume") }
                        }
                    }
                }
            }
            item { TodayCard(today, workouts, units, draft == null, onEdit) }
            item { LiftsCard(workouts, units, today) }
            item {
                Text("Recent workouts", style = MaterialTheme.typography.titleMedium, modifier = Modifier.padding(top = 8.dp))
            }
            if (workouts.isEmpty()) {
                item { Text("Nothing logged yet.", color = MaterialTheme.colorScheme.onSurfaceVariant) }
            }
            items(workouts.take(60), key = { it.uuid }) { w -> WorkoutRow(w, units) { onEdit(w.uuid, w.date) } }
            item {
                OutlinedButton(onClick = { onEdit(null, today) }, modifier = Modifier.fillMaxWidth()) { Text("Log a different workout") }
            }
        }
    }
}

@Composable
private fun SyncCard(paired: Boolean, running: Boolean, lastSyncAt: Long, message: String?, waiting: Int, onSync: () -> Unit, onSetup: () -> Unit) {
    Card {
        Row(Modifier.padding(horizontal = 16.dp, vertical = 10.dp).fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                val head = when {
                    !paired -> "Not connected to your PC"
                    waiting > 0 -> "$waiting waiting to sync"
                    lastSyncAt > 0 -> "Synced " + DateUtils.getRelativeTimeSpanString(lastSyncAt, System.currentTimeMillis(), DateUtils.MINUTE_IN_MILLIS)
                    else -> "Not synced yet"
                }
                Text(head, fontWeight = FontWeight.Medium)
                val sub = message ?: if (!paired) "Pair once to send workouts to the dashboard automatically." else null
                sub?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
            }
            when {
                running -> CircularProgressIndicator(Modifier.size(22.dp), strokeWidth = 2.dp)
                !paired -> TextButton(onClick = onSetup) { Text("Set up") }
                else -> TextButton(onClick = onSync) { Text("Sync now") }
            }
        }
    }
}

@Composable
private fun TodayCard(today: LocalDate, workouts: List<Workout>, units: Units, canStart: Boolean, onEdit: (String?, LocalDate) -> Unit) {
    val done = workouts.firstOrNull { it.date == today }
    val dayName = today.dayOfWeek.getDisplayName(TextStyle.FULL, Locale.getDefault())
    val planned = today.dayOfWeek in PLANNED_DAYS
    val plan = template(workouts, today)
    Card(colors = CardDefaults.cardColors(containerColor = if (planned && done == null) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surfaceVariant)) {
        Column(Modifier.padding(16.dp).fillMaxWidth()) {
            Text(dayName, style = MaterialTheme.typography.labelLarge)
            when {
                done != null -> {
                    Text("Done today", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)
                    Text(done.summary(units), style = MaterialTheme.typography.bodyMedium)
                    Spacer(Modifier.size(8.dp))
                    OutlinedButton(onClick = { onEdit(done.uuid, done.date) }) { Text("Edit") }
                }
                planned -> {
                    val legs = plan.firstOrNull()?.name ?: "Lifting"
                    Text("$legs day", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)
                    Text(plan.joinToString(" · ") { it.name }, style = MaterialTheme.typography.bodyMedium)
                    Spacer(Modifier.size(10.dp))
                    if (canStart) Button(onClick = { onEdit(null, today) }, modifier = Modifier.fillMaxWidth()) { Text("Start workout") }
                }
                else -> {
                    Text("Rest day from lifting", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)
                    Text("Your lifting days are Tuesday, Thursday and Saturday.", style = MaterialTheme.typography.bodyMedium)
                }
            }
        }
    }
}

@Composable
private fun LiftsCard(workouts: List<Workout>, units: Units, today: LocalDate) {
    val lifts = listOf("Squat", "Deadlift", "Bench press", "Lat pulldown")
    val rows = lifts.mapNotNull { name ->
        val hist = workouts.filter { w -> w.exercises.any { it.name == name } }
        if (hist.isEmpty()) return@mapNotNull null
        val best = { from: LocalDate, to: LocalDate ->
            hist.filter { it.date > from && it.date <= to }.mapNotNull { w -> w.exercises.filter { it.name == name }.mapNotNull(::bestE1rm).maxOrNull() }.maxOrNull()
        }
        val now = best(today.minusDays(28), today) ?: hist.mapNotNull { w -> w.exercises.filter { it.name == name }.mapNotNull(::bestE1rm).maxOrNull() }.maxOrNull()
        val then = best(today.minusDays(84), today.minusDays(56))
        Triple(name, now, then)
    }
    val unitOf = { name: String -> dev.gdash.lift.liftUnit(workouts, name, units) }
    if (rows.isEmpty()) return
    Card {
        Column(Modifier.padding(16.dp).fillMaxWidth()) {
            Text("Estimated one-rep max", style = MaterialTheme.typography.titleSmall)
            Text("Best set of the last four weeks", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            Spacer(Modifier.size(6.dp))
            rows.forEach { (name, now, then) ->
                Row(Modifier.fillMaxWidth().padding(vertical = 3.dp)) {
                    Text(name, Modifier.weight(1f))
                    Text(now?.let { val u = unitOf(name); "${u.format(it)} ${u.label}" } ?: "–", fontWeight = FontWeight.SemiBold)
                    if (now != null && then != null) {
                        val pct = (now / then - 1) * 100
                        Spacer(Modifier.width(8.dp))
                        Text(String.format(Locale.US, "%+.1f%% / 8 wk", pct), style = MaterialTheme.typography.bodySmall,
                            color = if (pct >= 0) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error)
                    }
                }
            }
        }
    }
}

@Composable
private fun WorkoutRow(w: Workout, units: Units, onClick: () -> Unit) {
    Card(Modifier.fillMaxWidth().clickable(onClick = onClick)) {
        Column(Modifier.padding(horizontal = 16.dp, vertical = 12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(w.date.format(DAY_FMT), fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
                when {
                    w.error != null -> Text("Refused by PC", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.error)
                    w.pending -> Text("Not synced", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.tertiary)
                }
            }
            Text(w.summary(units), style = MaterialTheme.typography.bodyMedium)
            w.error?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error) }
        }
    }
}
