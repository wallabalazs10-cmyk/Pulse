// Template. scripts/bootstrap_client.sh replaces the generated MainActivity.kt
// (android/app/src/main/kotlin/com/example/pulse_client/MainActivity.kt) with
// this one; edit it here, never in the generated tree.
//
// Adds one thing to the stock Flutter activity: it knows when it was opened by
// the assistant session (M12.1) and tells Dart over the `pulse/assist` channel.
//
//   consumeLaunchReason  Dart asks once at start-up. Answers "assist" exactly
//                        once when the launch came from the assistant, null
//                        otherwise -- so a later restart never replays it.
//   assistRequested      Pushed to Dart when the assistant is invoked while the
//                        app is already running (onNewIntent).
//
// And one more for M12.2, on the `pulse/device` channel:
//
//   openApp(name)        Opens the launchable app whose label matches `name`
//                        (exact, then prefix, then substring, case-insensitive)
//                        and answers with its label, or null when none does.
//                        Needs the <queries> declaration the bootstrap adds;
//                        without it the launcher list is empty on Android 11+.
package com.example.pulse_client

import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel

class MainActivity : FlutterActivity() {
    private var pendingAssist = false
    private var channel: MethodChannel? = null
    private var deviceChannel: MethodChannel? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        pendingAssist = isAssistIntent(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        if (!isAssistIntent(intent)) return
        val live = channel
        if (live == null) {
            pendingAssist = true
        } else {
            live.invokeMethod(METHOD_ASSIST_REQUESTED, null)
        }
    }

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        channel = MethodChannel(flutterEngine.dartExecutor.binaryMessenger, CHANNEL).also {
            it.setMethodCallHandler { call, result ->
                when (call.method) {
                    METHOD_CONSUME_LAUNCH_REASON -> {
                        val reason = if (pendingAssist) REASON_ASSIST else null
                        pendingAssist = false
                        result.success(reason)
                    }
                    else -> result.notImplemented()
                }
            }
        }
        deviceChannel = MethodChannel(flutterEngine.dartExecutor.binaryMessenger, DEVICE_CHANNEL).also {
            it.setMethodCallHandler { call, result ->
                when (call.method) {
                    METHOD_OPEN_APP -> result.success(openApp(call.argument<String>("name")))
                    else -> result.notImplemented()
                }
            }
        }
    }

    override fun onDestroy() {
        channel?.setMethodCallHandler(null)
        channel = null
        deviceChannel?.setMethodCallHandler(null)
        deviceChannel = null
        super.onDestroy()
    }

    /** Launch the app whose label matches [name]; its label, or null. */
    private fun openApp(name: String?): String? {
        val wanted = name?.trim()?.lowercase() ?: return null
        if (wanted.isEmpty()) return null
        val pm = packageManager
        val launcher = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val candidates = pm.queryIntentActivities(launcher, PackageManager.MATCH_ALL)
            .map { it.activityInfo.packageName to it.loadLabel(pm).toString() }
            .filter { it.first != packageName }
        val match = candidates.firstOrNull { it.second.lowercase() == wanted }
            ?: candidates.firstOrNull { it.second.lowercase().startsWith(wanted) }
            ?: candidates.firstOrNull { it.second.lowercase().contains(wanted) }
            ?: return null
        val launch = pm.getLaunchIntentForPackage(match.first) ?: return null
        launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        return try {
            startActivity(launch)
            match.second
        } catch (e: Exception) {
            null
        }
    }

    private fun isAssistIntent(intent: Intent?): Boolean =
        intent != null &&
            (intent.getBooleanExtra(EXTRA_ASSIST, false) || intent.action == Intent.ACTION_ASSIST)

    companion object {
        const val EXTRA_ASSIST = "pulse.assist"
        const val CHANNEL = "pulse/assist"
        const val METHOD_CONSUME_LAUNCH_REASON = "consumeLaunchReason"
        const val METHOD_ASSIST_REQUESTED = "assistRequested"
        const val REASON_ASSIST = "assist"
        const val DEVICE_CHANNEL = "pulse/device"
        const val METHOD_OPEN_APP = "openApp"
    }
}
