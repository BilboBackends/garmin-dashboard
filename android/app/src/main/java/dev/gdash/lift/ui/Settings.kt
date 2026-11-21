package dev.gdash.lift.ui

import android.text.format.DateUtils
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.unit.dp
import dev.gdash.lift.Repo
import dev.gdash.lift.Sync
import dev.gdash.lift.Units
import kotlinx.coroutines.launch

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsScreen(onBack: () -> Unit) {
    val status by Repo.status.collectAsState()
    val units by Repo.units.collectAsState()
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var code by remember { mutableStateOf("") }
    var host by remember { mutableStateOf(status.manualHost ?: "") }

    Scaffold(topBar = {
        TopAppBar(title = { Text("Settings") }, navigationIcon = {
            IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") }
        })
    }) { pad ->
        Column(
            Modifier.fillMaxSize().padding(pad).padding(16.dp).verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            Card {
                Column(Modifier.padding(16.dp).fillMaxWidth()) {
                    Text("Weight unit", style = MaterialTheme.typography.titleSmall)
                    Text("One-rep maxes and workout summaries are shown in this unit. When logging, each exercise is typed in the unit its machine shows (tap lb / kg on it); lat pulldown and ab crunch start in kg.",
                        style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    Row {
                        Units.entries.forEach { u ->
                            FilterChip(selected = units == u, onClick = { Repo.setUnits(u) }, label = { Text(u.label) })
                            Spacer(Modifier.width(8.dp))
                        }
                    }
                }
            }
            Card {
                Column(Modifier.padding(16.dp).fillMaxWidth()) {
                    Text("Sync with your PC", style = MaterialTheme.typography.titleSmall)
                    Spacer(Modifier.height(4.dp))
                    if (status.paired) {
                        Text("Paired with ${status.pcName ?: "your PC"}", fontWeight = FontWeight.Medium)
                        val last = if (status.lastSyncAt > 0) "Last synced " + DateUtils.getRelativeTimeSpanString(status.lastSyncAt) else "Not synced yet"
                        Text(last, style = MaterialTheme.typography.bodySmall)
                        status.lastHost?.let { Text("Address $it", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                        status.message?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                        Spacer(Modifier.height(10.dp))
                        Row {
                            Button(onClick = { scope.launch { Sync.syncNow(ctx) } }, enabled = !status.running) { Text(if (status.running) "Syncing…" else "Sync now") }
                            Spacer(Modifier.width(8.dp))
                            OutlinedButton(onClick = { Sync.unpair() }) { Text("Forget this PC") }
                        }
                        Spacer(Modifier.height(6.dp))
                        Text("Syncs by itself on Wi-Fi about every 15 minutes and shortly after you save, whenever the dashboard is running on the PC.",
                            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    } else {
                        Text("On the PC, open the dashboard's Strength tab and press 'Pair a phone'. Enter the code it shows while this phone is on the same Wi-Fi.",
                            style = MaterialTheme.typography.bodyMedium)
                        Spacer(Modifier.height(10.dp))
                        OutlinedTextField(value = code, onValueChange = { code = it.uppercase().take(9) }, label = { Text("Pairing code") },
                            singleLine = true, keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Characters), modifier = Modifier.fillMaxWidth())
                        Spacer(Modifier.height(6.dp))
                        OutlinedTextField(value = host, onValueChange = { host = it.trim() }, label = { Text("PC address (optional)") },
                            supportingText = { Text("Leave blank to find the PC automatically. Otherwise e.g. 192.168.1.20") },
                            singleLine = true, modifier = Modifier.fillMaxWidth())
                        Spacer(Modifier.height(6.dp))
                        Button(onClick = { scope.launch { Sync.pair(ctx, code, host) } }, enabled = code.replace("-", "").length >= 8 && !status.running) {
                            Text(if (status.running) "Pairing…" else "Pair")
                        }
                        status.message?.let {
                            Spacer(Modifier.height(6.dp))
                            Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
                        }
                    }
                }
            }
            Text("Lift Log keeps every workout on this phone and sends it to your Garmin dashboard over your home Wi-Fi. Nothing goes to the internet.",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}
