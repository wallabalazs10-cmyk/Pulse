// Template, see PulseVoiceInteractionService.kt. Hands out one session per
// assistant invocation.
package com.example.pulse_client.assist

import android.os.Bundle
import android.service.voice.VoiceInteractionSession
import android.service.voice.VoiceInteractionSessionService

class PulseVoiceInteractionSessionService : VoiceInteractionSessionService() {
    override fun onNewSession(args: Bundle?): VoiceInteractionSession =
        PulseVoiceInteractionSession(this)
}
