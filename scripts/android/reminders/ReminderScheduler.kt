// Template. scripts/bootstrap_client.sh copies this folder into the generated
// android/ tree (android/app/src/main/kotlin/com/example/pulse_client/reminders/);
// edit it here, never in the generated tree.
//
// Pulse's own reminders (Step 3). The phone holds them and the phone rings
// them: nothing about a reminder -- not its text, not its time -- is kept on
// the server. An entry is a title and a moment, in the app's private
// SharedPreferences, and an alarm that wakes ReminderReceiver at that moment.
//
// The alarm is exact when the phone allows it (canScheduleExactAlarms) and
// approximate otherwise: setAndAllowWhileIdle, which may be a few minutes late
// but needs no special permission. An exact request the phone then refuses
// (SecurityException) falls back to the approximate one rather than failing.
//
// Alarms do not survive a reboot or an app update, so BootReceiver calls
// [rescheduleAll]; a reminder that came due while the phone was off is shown at
// once, late, instead of being lost.
package com.example.pulse_client.reminders

import android.app.AlarmManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import org.json.JSONArray
import org.json.JSONObject

object ReminderScheduler {
    const val EXTRA_ID = "pulse.reminder.id"
    const val CHANNEL_ID = "pulse_reminders"

    /** At most this many reminders wait at once, so the store cannot grow without bound. */
    const val MAX_PENDING = 50
    const val MAX_TITLE = 200

    /** A little over a year ahead; the server's own dates never reach further. */
    const val MAX_AHEAD_MILLIS = 366L * 24 * 60 * 60 * 1000

    private const val PREFS = "pulse_reminders"
    private const val KEY_PENDING = "pending"
    private const val KEY_NEXT_ID = "next_id"

    data class Entry(val id: Int, val title: String, val at: Long)

    /**
     * Keep a reminder and set its alarm. Answers {status: "ok", exact: Boolean},
     * or {status: "unavailable"} for a title that is empty, a moment that is
     * past or too far away, or a full store.
     */
    @Synchronized
    fun schedule(context: Context, rawTitle: String?, at: Long?, now: Long = System.currentTimeMillis()): Map<String, Any?> {
        val title = (rawTitle ?: "").replace(Regex("\\s+"), " ").trim().take(MAX_TITLE)
        if (title.isEmpty() || at == null || at <= now || at - now > MAX_AHEAD_MILLIS) {
            return mapOf("status" to "unavailable")
        }
        val entries = load(context)
        if (entries.size >= MAX_PENDING) return mapOf("status" to "unavailable")
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val id = prefs.getInt(KEY_NEXT_ID, 1)
        val entry = Entry(id, title, at)
        entries.add(entry)
        prefs.edit().putInt(KEY_NEXT_ID, if (id == Int.MAX_VALUE) 1 else id + 1).apply()
        save(context, entries)
        val exact = setAlarm(context, entry)
        return mapOf("status" to "ok", "exact" to exact)
    }

    /** The reminder [id], removed from the store; null when it is not there. */
    @Synchronized
    fun take(context: Context, id: Int): Entry? {
        val entries = load(context)
        val found = entries.firstOrNull { it.id == id } ?: return null
        entries.remove(found)
        save(context, entries)
        return found
    }

    /** After a reboot or an update: alarms again for what is waiting, and what came due now. */
    @Synchronized
    fun rescheduleAll(context: Context, now: Long = System.currentTimeMillis()) {
        val entries = load(context)
        val due = entries.filter { it.at <= now }
        val waiting = entries.filter { it.at > now }
        save(context, waiting.toMutableList())
        waiting.forEach { setAlarm(context, it) }
        due.forEach { ReminderNotifier.show(context, it) }
    }

    /** Sets the alarm for [entry]; true when it is an exact one. */
    private fun setAlarm(context: Context, entry: Entry): Boolean {
        val alarms = context.getSystemService(Context.ALARM_SERVICE) as AlarmManager
        val intent = Intent(context, ReminderReceiver::class.java).putExtra(EXTRA_ID, entry.id)
        val pending = PendingIntent.getBroadcast(
            context,
            entry.id,
            intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val mayBeExact = Build.VERSION.SDK_INT < Build.VERSION_CODES.S || alarms.canScheduleExactAlarms()
        if (mayBeExact) {
            try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                    alarms.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, entry.at, pending)
                } else {
                    alarms.setExact(AlarmManager.RTC_WAKEUP, entry.at, pending)
                }
                return true
            } catch (e: SecurityException) {
                // The phone said no after all; approximate is better than nothing.
            }
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            alarms.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, entry.at, pending)
        } else {
            alarms.set(AlarmManager.RTC_WAKEUP, entry.at, pending)
        }
        return false
    }

    fun ensureChannel(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (manager.getNotificationChannel(CHANNEL_ID) != null) return
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, "Reminders", NotificationManager.IMPORTANCE_HIGH)
        )
    }

    private fun load(context: Context): MutableList<Entry> {
        val raw = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY_PENDING, null)
            ?: return mutableListOf()
        val entries = mutableListOf<Entry>()
        try {
            val array = JSONArray(raw)
            for (index in 0 until array.length()) {
                val item = array.optJSONObject(index) ?: continue
                val title = item.optString("title", "")
                if (title.isEmpty()) continue
                entries.add(Entry(item.optInt("id"), title, item.optLong("at")))
            }
        } catch (e: Exception) {
            // A store that cannot be read is treated as empty, not as a crash on boot.
        }
        return entries
    }

    private fun save(context: Context, entries: List<Entry>) {
        val array = JSONArray()
        entries.forEach {
            array.put(JSONObject().put("id", it.id).put("title", it.title).put("at", it.at))
        }
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit().putString(KEY_PENDING, array.toString()).apply()
    }
}
