// Template; see ReminderScheduler.kt.
//
// The alarm for one reminder has gone off: take it out of the store (so it
// shows once) and show it. A reminder that is no longer there -- shown already,
// or the store was cleared -- does nothing.
package com.example.pulse_client.reminders

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

class ReminderReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val id = intent.getIntExtra(ReminderScheduler.EXTRA_ID, -1)
        if (id < 0) return
        val entry = ReminderScheduler.take(context, id) ?: return
        ReminderNotifier.show(context, entry)
    }
}
