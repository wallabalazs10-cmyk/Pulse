// Template; see ReminderScheduler.kt.
//
// Puts a due reminder on the screen. On the lock screen only "Pulse reminder"
// shows -- the text is the person's own business until they unlock -- and a tap
// opens Pulse. Without the notification permission (Android 13+) the system
// drops the notification; that permission is asked for when the reminder is set.
package com.example.pulse_client.reminders

import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.os.Build

object ReminderNotifier {
    fun show(context: Context, entry: ReminderScheduler.Entry) {
        try {
            ReminderScheduler.ensureChannel(context)
            val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

            val launch = context.packageManager.getLaunchIntentForPackage(context.packageName)
            val tapIntent = launch?.let {
                PendingIntent.getActivity(
                    context,
                    entry.id,
                    it,
                    PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
                )
            }

            val lockScreen = builder(context)
                .setSmallIcon(android.R.drawable.ic_popup_reminder)
                .setContentTitle("Pulse reminder")
                .build()
            val notification = builder(context)
                .setSmallIcon(android.R.drawable.ic_popup_reminder)
                .setContentTitle(entry.title)
                .setContentText("Pulse reminder")
                .setAutoCancel(true)
                .setVisibility(Notification.VISIBILITY_PRIVATE)
                .setPublicVersion(lockScreen)
                .apply { tapIntent?.let { setContentIntent(it) } }
                .build()
            manager.notify(entry.id, notification)
        } catch (e: SecurityException) {
            // No permission to notify: nothing to show, and nothing to crash over.
        }
    }

    @Suppress("DEPRECATION")
    private fun builder(context: Context): Notification.Builder =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(context, ReminderScheduler.CHANNEL_ID)
        } else {
            Notification.Builder(context).setPriority(Notification.PRIORITY_HIGH)
        }
}
