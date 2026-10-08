// Template, see PulseVoiceInteractionService.kt.
//
// The assistant entry point. Pulse does not draw an overlay of its own: when
// the system shows the session, it opens the Flutter activity straight into
// the voice screen and hides itself. One tap less than opening the app, and the
// whole Brain, permission gate and voice session stay exactly where they are.
//
// startAssistantActivity() is the sanctioned way for a session to open an
// activity from the background (API 26+; Pulse targets Android 12+).
package com.example.pulse_client.assist

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.service.voice.VoiceInteractionSession
import com.example.pulse_client.MainActivity

class PulseVoiceInteractionSession(context: Context) : VoiceInteractionSession(context) {
    override fun onShow(args: Bundle?, showFlags: Int) {
        super.onShow(args, showFlags)
        val intent = Intent(context, MainActivity::class.java).apply {
            action = Intent.ACTION_ASSIST
            addFlags(
                Intent.FLAG_ACTIVITY_NEW_TASK or
                    Intent.FLAG_ACTIVITY_SINGLE_TOP or
                    Intent.FLAG_ACTIVITY_CLEAR_TOP
            )
            putExtra(MainActivity.EXTRA_ASSIST, true)
        }
        startAssistantActivity(intent)
        hide()
    }
}
