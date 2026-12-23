"""Голосовые вопросы: речь -> текст локально, через faster-whisper. Аудио никуда не отправляется.

Модель скачивается один раз при первом запуске (small ≈ 480 МБ, в ~/.cache/huggingface).
Модель можно поменять в .env: WHISPER_MODEL=base (быстрее, хуже) или medium (лучше, медленнее).
"""

from __future__ import annotations

import os
import threading
import time

LANGS = ("ru", "kk", "en")
MAX_SECONDS = 60

PROMPT = "Kaspi Gold, выписка, тенге, такси, подписки, переводы, метка, прогноз."


class SpeechToText:
    def __init__(self, model: str | None = None):
        self.model_name = model or os.environ.get("WHISPER_MODEL", "small")
        self._model = None
        self._lock = threading.Lock()

    @staticmethod
    def available() -> bool:
        try:
            import faster_whisper
            return True
        except ImportError:
            return False

    def load(self) -> float:
        """Загружает модель (при первом запуске — скачивает). -> сколько секунд заняло."""
        t = time.time()
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel
                self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
        return time.time() - t

    def transcribe(self, path: str) -> tuple[str, str]:
        """Файл (ogg/opus из Telegram, mp3, m4a, …) -> (текст, язык ru|kk|en)."""
        from faster_whisper.audio import decode_audio

        self.load()
        audio = decode_audio(path)
        with self._lock:
            _, _, probs = self._model.detect_language(audio)
            probs = dict(probs)
            lang = max(LANGS, key=lambda x: probs.get(x, 0.0))
            segments, _ = self._model.transcribe(audio, language=lang, beam_size=5, vad_filter=True,
                                                 condition_on_previous_text=False,
                                                 initial_prompt=PROMPT if lang == "ru" else None)
            text = " ".join(s.text.strip() for s in segments).strip()
        return text, lang
