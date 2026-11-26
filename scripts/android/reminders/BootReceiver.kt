// Template; see ReminderScheduler.kt.
//
// Alarms are forgotten when the phone restarts or the app is updated. This puts
// the waiting reminders back and shows any that came due in the meantime.
package com.example.pulse_client.reminders

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        when (intent.action) {
            Intent.ACTION_BOOT_COMPLETED, Intent.ACTION_MY_PACKAGE_REPLACED ->
                ReminderScheduler.rescheduleAll(context)
        }
    }
}
