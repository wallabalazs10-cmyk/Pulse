// Template, see PulseVoiceInteractionService.kt.
//
// A <voice-interaction-service> must name a RecognitionService. Pulse does its
// own transcription through the API's voice socket, so this one only exists to
// satisfy the declaration: any client that binds to it is told, honestly, that
// no recognition is available here.
package com.example.pulse_client.assist

import android.content.Intent
import android.speech.RecognitionService
import android.speech.SpeechRecognizer

class PulseRecognitionService : RecognitionService() {
    override fun onStartListening(recognizerIntent: Intent?, listener: Callback?) {
        listener?.error(SpeechRecognizer.ERROR_CLIENT)
    }

    override fun onCancel(listener: Callback?) = Unit

    override fun onStopListening(listener: Callback?) = Unit
}
