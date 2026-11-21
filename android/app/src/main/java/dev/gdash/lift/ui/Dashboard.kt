package dev.gdash.lift.ui

import android.annotation.SuppressLint
import android.graphics.Bitmap
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView

/**
 * The full Garmin dashboard from the PC, shown inside the app. It is the same page the PC's
 * browser shows (with a phone layout), reached over Tailscale, so it works away from home too.
 */
@SuppressLint("SetJavaScriptEnabled")
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DashboardScreen(url: String, dark: Boolean, onBack: () -> Unit) {
    val ctx = LocalContext.current
    var loading by remember { mutableStateOf(true) }
    var failed by remember { mutableStateOf<String?>(null) }
    val start = remember(url, dark) { url.trimEnd('/') + "/?theme=" + (if (dark) "dark" else "light") }
    val web = remember {
        WebView(ctx).apply {
            settings.javaScriptEnabled = true      // the dashboard is a JavaScript page
            settings.domStorageEnabled = true       // remembers tab, range and units
            settings.builtInZoomControls = false
            setBackgroundColor(if (dark) 0xFF0D0D0D.toInt() else 0xFFF9F9F7.toInt())
        }
    }
    web.webViewClient = object : WebViewClient() {
        override fun onPageStarted(view: WebView, u: String?, favicon: Bitmap?) { loading = true; failed = null }
        override fun onPageFinished(view: WebView, u: String?) { loading = false }
        override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
            if (request.isForMainFrame) { failed = error.description?.toString() ?: "error"; loading = false }
        }
        // stay on the dashboard; nothing else should open inside the app
        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean =
            request.url.host != android.net.Uri.parse(url).host
    }
    DisposableEffect(Unit) {
        web.loadUrl(start)
        onDispose { web.stopLoading(); web.destroy() }
    }
    BackHandler { if (web.canGoBack()) web.goBack() else onBack() }

    Scaffold(topBar = {
        TopAppBar(
            title = { Text("Dashboard") },
            navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") } },
            actions = { IconButton(onClick = { failed = null; web.reload() }) { Icon(Icons.Default.Refresh, contentDescription = "Reload") } },
        )
    }) { pad ->
        Box(Modifier.fillMaxSize().padding(pad)) {
            AndroidView(factory = { web }, modifier = Modifier.fillMaxSize())
            if (loading && failed == null) LinearProgressIndicator(Modifier.fillMaxWidth().align(Alignment.TopCenter))
            failed?.let { msg ->
                Column(
                    Modifier.fillMaxSize().padding(24.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp, Alignment.CenterVertically),
                    horizontalAlignment = Alignment.CenterHorizontally,
                ) {
                    Text("Can't reach your PC", style = MaterialTheme.typography.titleMedium)
                    Text("Check that Tailscale is connected on this phone and the PC is on.\n($msg)",
                        textAlign = TextAlign.Center, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    Button(onClick = { failed = null; web.loadUrl(start) }) { Text("Try again") }
                }
            }
        }
    }
}
