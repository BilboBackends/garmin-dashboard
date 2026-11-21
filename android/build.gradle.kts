plugins {
    id("com.android.application") version "8.7.3" apply false
    id("org.jetbrains.kotlin.android") version "2.0.21" apply false
    id("org.jetbrains.kotlin.plugin.compose") version "2.0.21" apply false
}

// Build outside OneDrive: its sync locks files in build/ mid-build. The APK ends up in
// %LOCALAPPDATA%\GarminDash-build\app\outputs\apk\release (or android/build-out elsewhere).
val outRoot = System.getenv("LOCALAPPDATA")?.let { File(it, "GarminDash-build") } ?: rootDir.resolve("build-out")
allprojects {
    layout.buildDirectory.set(outRoot.resolve(project.name))
}
