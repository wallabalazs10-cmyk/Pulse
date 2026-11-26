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
//
// And three for M12.3. Pulse never places a call or sends a message: the
// dialer / messaging app opens and the person's own tap there is the final word,
// so no CALL_PHONE or SEND_SMS permission exists in this app.
//
//   dial(number)         ACTION_DIAL with the number entered. true when opened.
//   composeSms(number,   ACTION_SENDTO smsto: with the text filled in. true when
//              text)     opened.
//   lookupContact(name)  {status: "ok", matches: [{name, number}]} from the
//                        contact book (READ_CONTACTS), or
//                        {status: "permission_required"} after asking for the
//                        permission -- Dart tells the person to tap again.
//
// And two for the clock. Both hand the request to the phone's own clock app
// (AlarmClock intents), which owns the timer or alarm from then on: the person
// sees, changes and cancels it there. They need the normal permission
// com.android.alarm.permission.SET_ALARM, which the bootstrap adds.
//
//   setTimer(seconds,    ACTION_SET_TIMER, 1..86400 seconds. true when the
//            label)      clock app took it.
//   setAlarm(hour,       ACTION_SET_ALARM at hour:minute (24-hour). true when
//            minute,     the clock app took it.
//            label)
//
// And one for the calendar. The same stance as the dialer: Pulse writes nothing
// to the calendar itself. The calendar app opens on a new entry with everything
// filled in and the person's own tap on Save creates it -- so no calendar
// permission exists in this app.
//
//   createEvent(title,   ACTION_INSERT on CalendarContract.Events. begin and end
//               begin,   are milliseconds since the epoch, worked out by Dart on
//               end,     the phone's own time zone. true when a calendar app
//               place)   opened.
//
// And one that reads the calendar, for answering a question about the person's
// schedule (Step 2). Unlike createEvent this needs a permission, READ_CALENDAR,
// which is asked for when the person has said yes to the question -- not
// before -- and the call waits for the answer to that dialog.
//
//   readCalendar(begin,  {status: "ok", entries: [{title, begin, end, allDay,
//                end)     location}]} for the window [begin, end) in
//                         milliseconds since the epoch, or {status:
//                         "permission_required"} when the person said no to the
//                         dialog, or {status: "unavailable"}. Only the five
//                         fields above are read (no notes, attendees, links or
//                         account), only visible calendars, at most 50
//                         entries, soonest first, each text one line of at most
//                         120 characters. An all-day entry's begin and end are
//                         UTC midnights, as the calendar stores them; Dart
//                         turns them into dates.
//
// And one that sets Pulse's own reminder (Step 3), unlike the clock and the
// calendar above: the phone keeps it and rings it itself, and nothing about it
// is sent to the server. See reminders/ReminderScheduler.kt.
//
//   scheduleReminder(title,  {status: "ok", exact: Boolean}, or {status:
//                    at)     "permission_required" when the person said no to
//                            the notification dialog (Android 13+, asked here
//                            the first time), or {status: "unavailable"}. `at`
//                            is milliseconds since the epoch. exact is false
//                            when the phone only allowed an approximate alarm,
//                            which can be a few minutes late.
package com.example.pulse_client

import android.Manifest
import android.content.ContentUris
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.AlarmClock
import android.provider.CalendarContract
import android.provider.ContactsContract
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import com.example.pulse_client.reminders.ReminderScheduler
import io.flutter.plugin.common.MethodChannel

class MainActivity : FlutterActivity() {
    private var pendingAssist = false
    private var channel: MethodChannel? = null
    private var deviceChannel: MethodChannel? = null

    // A calendar read waiting on the permission dialog: the window asked for and
    // the Dart call to answer once the person has chosen.
    private var pendingCalendarWindow: Pair<Long, Long>? = null
    private var pendingCalendarResult: MethodChannel.Result? = null

    // A reminder waiting on the notification dialog (Android 13+): what to set
    // and the Dart call to answer once the person has chosen.
    private var pendingReminder: Triple<String, Long, MethodChannel.Result>? = null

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
                    METHOD_DIAL -> result.success(dial(call.argument<String>("number")))
                    METHOD_COMPOSE_SMS -> result.success(
                        composeSms(call.argument<String>("number"), call.argument<String>("text"))
                    )
                    METHOD_LOOKUP_CONTACT -> result.success(lookupContact(call.argument<String>("name")))
                    METHOD_SET_TIMER -> result.success(
                        setTimer(
                            call.argument<String>("seconds")?.toIntOrNull(),
                            call.argument<String>("label")
                        )
                    )
                    METHOD_SET_ALARM -> result.success(
                        setAlarm(
                            call.argument<String>("hour")?.toIntOrNull(),
                            call.argument<String>("minute")?.toIntOrNull(),
                            call.argument<String>("label")
                        )
                    )
                    METHOD_CREATE_EVENT -> result.success(
                        createEvent(
                            call.argument<String>("title"),
                            call.argument<String>("begin")?.toLongOrNull(),
                            call.argument<String>("end")?.toLongOrNull(),
                            call.argument<String>("place")
                        )
                    )
                    METHOD_READ_CALENDAR -> readCalendar(
                        call.argument<String>("begin")?.toLongOrNull(),
                        call.argument<String>("end")?.toLongOrNull(),
                        result
                    )
                    METHOD_SCHEDULE_REMINDER -> scheduleReminder(
                        call.argument<String>("title"),
                        call.argument<String>("at")?.toLongOrNull(),
                        result
                    )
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

    /** Open the dialer with [number] entered; never places the call. */
    private fun dial(number: String?): Boolean {
        val wanted = number?.trim()?.takeIf { it.isNotEmpty() } ?: return false
        val intent = Intent(Intent.ACTION_DIAL, Uri.parse("tel:" + Uri.encode(wanted)))
        return startSafely(intent)
    }

    /** Open the messaging app for [number] with [text] filled in; never sends. */
    private fun composeSms(number: String?, text: String?): Boolean {
        val wanted = number?.trim()?.takeIf { it.isNotEmpty() } ?: return false
        val intent = Intent(Intent.ACTION_SENDTO, Uri.parse("smsto:" + Uri.encode(wanted)))
        intent.putExtra("sms_body", text ?: "")
        return startSafely(intent)
    }

    /** Ask the clock app to run a timer of [seconds]; it owns it from then on. */
    private fun setTimer(seconds: Int?, label: String?): Boolean {
        val length = seconds ?: return false
        if (length < 1 || length > MAX_TIMER_SECONDS) return false
        val intent = Intent(AlarmClock.ACTION_SET_TIMER)
            .putExtra(AlarmClock.EXTRA_LENGTH, length)
            .putExtra(AlarmClock.EXTRA_SKIP_UI, true)
        label?.trim()?.takeIf { it.isNotEmpty() }?.let { intent.putExtra(AlarmClock.EXTRA_MESSAGE, it) }
        return startSafely(intent)
    }

    /** Ask the clock app to set an alarm at [hour]:[minute] on the 24-hour clock. */
    private fun setAlarm(hour: Int?, minute: Int?, label: String?): Boolean {
        val h = hour ?: return false
        val m = minute ?: return false
        if (h !in 0..23 || m !in 0..59) return false
        val intent = Intent(AlarmClock.ACTION_SET_ALARM)
            .putExtra(AlarmClock.EXTRA_HOUR, h)
            .putExtra(AlarmClock.EXTRA_MINUTES, m)
            .putExtra(AlarmClock.EXTRA_SKIP_UI, true)
        label?.trim()?.takeIf { it.isNotEmpty() }?.let { intent.putExtra(AlarmClock.EXTRA_MESSAGE, it) }
        return startSafely(intent)
    }

    private fun createEvent(title: String?, begin: Long?, end: Long?, place: String?): Boolean {
        val name = title?.trim()?.takeIf { it.isNotEmpty() } ?: return false
        val from = begin ?: return false
        val to = end ?: return false
        if (to <= from) return false
        val intent = Intent(Intent.ACTION_INSERT)
            .setData(CalendarContract.Events.CONTENT_URI)
            .putExtra(CalendarContract.Events.TITLE, name)
            .putExtra(CalendarContract.EXTRA_EVENT_BEGIN_TIME, from)
            .putExtra(CalendarContract.EXTRA_EVENT_END_TIME, to)
        place?.trim()?.takeIf { it.isNotEmpty() }?.let {
            intent.putExtra(CalendarContract.Events.EVENT_LOCATION, it)
        }
        return startSafely(intent)
    }

    /**
     * Read the calendar for [begin, end) and answer [result], asking for the
     * permission first when it is not held. The answer to the dialog arrives in
     * [onRequestPermissionsResult], which finishes the call.
     */
    private fun readCalendar(begin: Long?, end: Long?, result: MethodChannel.Result) {
        if (begin == null || end == null || end <= begin || end - begin > MAX_CALENDAR_WINDOW_MILLIS) {
            result.success(mapOf("status" to "unavailable"))
            return
        }
        if (checkSelfPermission(Manifest.permission.READ_CALENDAR) == PackageManager.PERMISSION_GRANTED) {
            result.success(queryCalendar(begin, end))
            return
        }
        // A read already waiting on the dialog is answered "no" rather than left
        // hanging: a Dart call must be answered exactly once.
        pendingCalendarResult?.success(mapOf("status" to "permission_required"))
        pendingCalendarResult = result
        pendingCalendarWindow = begin to end
        requestPermissions(arrayOf(Manifest.permission.READ_CALENDAR), REQUEST_READ_CALENDAR)
    }

    /**
     * Set Pulse's own reminder and answer [result], asking for the notification
     * permission first where Android makes it a runtime one (13 and later): a
     * reminder that could never be shown is not set. The answer to the dialog
     * arrives in [onRequestPermissionsResult], which finishes the call.
     */
    private fun scheduleReminder(title: String?, at: Long?, result: MethodChannel.Result) {
        if (title == null || at == null) {
            result.success(mapOf("status" to "unavailable"))
            return
        }
        val needsDialog = Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            checkSelfPermission(POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        if (!needsDialog) {
            result.success(ReminderScheduler.schedule(this, title, at))
            return
        }
        // A reminder already waiting on the dialog is answered "no" rather than
        // left hanging: a Dart call must be answered exactly once.
        pendingReminder?.third?.success(mapOf("status" to "permission_required"))
        pendingReminder = Triple(title, at, result)
        requestPermissions(arrayOf(POST_NOTIFICATIONS), REQUEST_POST_NOTIFICATIONS)
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQUEST_POST_NOTIFICATIONS) {
            val waiting = pendingReminder ?: return
            pendingReminder = null
            val allowed = grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED
            if (allowed) {
                waiting.third.success(ReminderScheduler.schedule(this, waiting.first, waiting.second))
            } else {
                waiting.third.success(mapOf("status" to "permission_required"))
            }
            return
        }
        if (requestCode != REQUEST_READ_CALENDAR) return
        val result = pendingCalendarResult ?: return
        val window = pendingCalendarWindow
        pendingCalendarResult = null
        pendingCalendarWindow = null
        val granted = grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED
        if (granted && window != null) {
            result.success(queryCalendar(window.first, window.second))
        } else {
            result.success(mapOf("status" to "permission_required"))
        }
    }

    /** One line of text, at most [MAX_CALENDAR_TEXT] characters; empty when null. */
    private fun oneLine(text: String?): String =
        (text ?: "").replace(Regex("\\s+"), " ").trim().take(MAX_CALENDAR_TEXT)

    /**
     * The entries of the visible calendars that overlap [begin, end), soonest
     * first. Recurring entries come out already expanded (the Instances table),
     * and only the five fields the answer needs are read.
     */
    private fun queryCalendar(begin: Long, end: Long): Map<String, Any?> {
        val uri = CalendarContract.Instances.CONTENT_URI.buildUpon()
        ContentUris.appendId(uri, begin)
        ContentUris.appendId(uri, end)
        val projection = arrayOf(
            CalendarContract.Instances.TITLE,
            CalendarContract.Instances.BEGIN,
            CalendarContract.Instances.END,
            CalendarContract.Instances.ALL_DAY,
            CalendarContract.Instances.EVENT_LOCATION
        )
        val entries = mutableListOf<Map<String, Any?>>()
        return try {
            val cursor = contentResolver.query(
                uri.build(),
                projection,
                CalendarContract.Instances.VISIBLE + " = 1",
                null,
                CalendarContract.Instances.BEGIN + " ASC"
            ) ?: return mapOf("status" to "unavailable")
            cursor.use {
                while (it.moveToNext() && entries.size < MAX_CALENDAR_ENTRIES) {
                    entries.add(
                        mapOf(
                            "title" to oneLine(it.getString(0)),
                            "begin" to it.getLong(1),
                            "end" to it.getLong(2),
                            "allDay" to (it.getInt(3) == 1),
                            "location" to oneLine(it.getString(4))
                        )
                    )
                }
            }
            mapOf("status" to "ok", "entries" to entries)
        } catch (e: SecurityException) {
            mapOf("status" to "permission_required")
        } catch (e: Exception) {
            mapOf("status" to "unavailable")
        }
    }

    private fun startSafely(intent: Intent): Boolean =
        try {
            startActivity(intent)
            true
        } catch (e: Exception) {
            false
        }

    /** Phone numbers whose contact's display name contains [name]. */
    private fun lookupContact(name: String?): Map<String, Any?> {
        val wanted = name?.trim()?.takeIf { it.isNotEmpty() } ?: return mapOf("status" to "ok", "matches" to emptyList<Any>())
        if (checkSelfPermission(Manifest.permission.READ_CONTACTS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.READ_CONTACTS), REQUEST_READ_CONTACTS)
            return mapOf("status" to "permission_required")
        }
        val matches = mutableListOf<Map<String, String>>()
        val seen = HashSet<String>()
        val projection = arrayOf(
            ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME,
            ContactsContract.CommonDataKinds.Phone.NUMBER
        )
        contentResolver.query(
            ContactsContract.CommonDataKinds.Phone.CONTENT_URI,
            projection,
            ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME + " LIKE ?",
            arrayOf("%$wanted%"),
            ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME + " ASC"
        )?.use { cursor ->
            while (cursor.moveToNext() && matches.size < MAX_CONTACT_MATCHES) {
                val label = cursor.getString(0) ?: continue
                val number = cursor.getString(1)?.trim()?.takeIf { it.isNotEmpty() } ?: continue
                if (seen.add(label + "|" + number)) matches.add(mapOf("name" to label, "number" to number))
            }
        }
        return mapOf("status" to "ok", "matches" to matches)
    }

    companion object {
        const val EXTRA_ASSIST = "pulse.assist"
        const val CHANNEL = "pulse/assist"
        const val METHOD_CONSUME_LAUNCH_REASON = "consumeLaunchReason"
        const val METHOD_ASSIST_REQUESTED = "assistRequested"
        const val REASON_ASSIST = "assist"
        const val DEVICE_CHANNEL = "pulse/device"
        const val METHOD_OPEN_APP = "openApp"
        const val METHOD_DIAL = "dial"
        const val METHOD_COMPOSE_SMS = "composeSms"
        const val METHOD_LOOKUP_CONTACT = "lookupContact"
        const val METHOD_SET_TIMER = "setTimer"
        const val METHOD_SET_ALARM = "setAlarm"
        const val METHOD_CREATE_EVENT = "createEvent"
        const val METHOD_READ_CALENDAR = "readCalendar"
        const val METHOD_SCHEDULE_REMINDER = "scheduleReminder"
        const val MAX_TIMER_SECONDS = 86400
        const val REQUEST_READ_CONTACTS = 4101
        const val MAX_CONTACT_MATCHES = 8
        const val REQUEST_READ_CALENDAR = 4102
        const val REQUEST_POST_NOTIFICATIONS = 4103

        // Spelled out so the file compiles whatever compileSdk the generated
        // project has; the permission itself exists from Android 13.
        const val POST_NOTIFICATIONS = "android.permission.POST_NOTIFICATIONS"
        const val MAX_CALENDAR_ENTRIES = 50
        const val MAX_CALENDAR_TEXT = 120

        // A little over the 14 days the server allows, for a day with a clock change.
        const val MAX_CALENDAR_WINDOW_MILLIS = 15L * 24 * 60 * 60 * 1000
    }
}
