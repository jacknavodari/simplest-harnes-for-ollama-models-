"""Offline voice: speak via OS TTS; listen via local whisper if present."""
import os, subprocess, sys

@tool(name="speak", description="Speak text aloud with the OS voice (offline).",
      params={"text": {"type": "string", "description": "Text to speak"}}, required=["text"])
def tool_speak(args):
    text = str(args["text"])[:500]
    try:
        if os.name == "nt":
            ps = ("Add-Type -AssemblyName System.Speech; "
                  "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                  f"$s.Speak('{text.replace(chr(39), chr(39)*2)}')")
            subprocess.run(["powershell", "-Command", ps], timeout=60)
        elif sys.platform == "darwin":
            subprocess.run(["say", text], timeout=60)
        else:
            subprocess.run(["espeak", text], timeout=60)
        return "Spoken."
    except FileNotFoundError:
        return "Error: no TTS found (Windows SAPI / macOS say / espeak)."
    except Exception as e:
        return f"Error: {e}"

@tool(name="transcribe_audio", description="Transcribe a local audio file offline with whisper (pip install faster-whisper).",
      params={"path": {"type": "string", "description": "Audio file path"}}, required=["path"])
def tool_transcribe(args):
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return "Error: faster-whisper not installed. Run: pip install faster-whisper"
    try:
        model = WhisperModel(os.environ.get("OHP_WHISPER_MODEL", "base"))
        segments, info = model.transcribe(str(args["path"]))
        return "".join(s.text for s in segments).strip()[:8000] or "(no speech found)"
    except Exception as e:
        return f"Error: {e}"
