package dev.gdash.lift

import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import dev.gdash.lift.ui.DashboardScreen
import dev.gdash.lift.ui.EditorScreen
import dev.gdash.lift.ui.HomeScreen
import dev.gdash.lift.ui.SettingsScreen
import java.time.LocalDate

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Repo.init(applicationContext)
        SyncWorker.schedule(applicationContext)
        enableEdgeToEdge()
        setContent { LiftTheme { App() } }
    }

    override fun onResume() {
        super.onResume()
        SyncWorker.soon(applicationContext)
    }
}

/** Screens are kept as a small back stack of strings: "home", "settings", "dashboard", "edit:<uuid>|<date>". */
@Composable
fun App() {
    var stack by rememberSaveable { mutableStateOf(listOf("home")) }
    val push = { s: String -> stack = stack + s }
    val pop = { if (stack.size > 1) stack = stack.dropLast(1) }
    BackHandler(enabled = stack.size > 1 && !stack.last().startsWith("edit:") && stack.last() != "dashboard") { pop() }
    val top = stack.last()
    when {
        top == "settings" -> SettingsScreen(onBack = pop)
        top == "dashboard" -> Sync.dashboardUrl()?.let { DashboardScreen(it, isSystemInDarkTheme(), onBack = pop) } ?: pop()
        top.startsWith("edit:") -> {
            val (uuid, date) = top.removePrefix("edit:").split("|")
            EditorScreen(uuid = uuid.ifEmpty { null }, startDate = LocalDate.parse(date), onDone = pop)
        }
        else -> HomeScreen(
            onEdit = { uuid, date -> push("edit:${uuid ?: ""}|$date") },
            onSettings = { push("settings") },
            onDashboard = { push("dashboard") },
        )
    }
}

@Composable
fun LiftTheme(content: @Composable () -> Unit) {
    val dark = isSystemInDarkTheme()
    val ctx = LocalContext.current
    val scheme = when {
        Build.VERSION.SDK_INT >= Build.VERSION_CODES.S -> if (dark) dynamicDarkColorScheme(ctx) else dynamicLightColorScheme(ctx)
        dark -> darkColorScheme(primary = Color(0xFF3987E5))
        else -> lightColorScheme(primary = Color(0xFF2A78D6))
    }
    MaterialTheme(colorScheme = scheme, content = content)
}
