"""Local offline STT + TTS engine powered by sherpa-onnx (no API key, CPU-only)."""
import os
import time
import traceback


class LocalVoiceEngine:
    def __init__(self, root_dir, log):
        self.root_dir = root_dir
        self.log = log
        self.stt = None
        self.tts = None
        self.tts_sr = 22050
        self._tts_cache = {}
        self._init_models()

    def _init_models(self):
        import sherpa_onnx

        stt_dir = os.path.join(self.root_dir, "models", "stt_indicconformer_hi")
        stt_model = os.path.join(stt_dir, "model.int8-matmul.onnx")
        stt_tokens = os.path.join(stt_dir, "tokens.txt")
        if os.path.isfile(stt_model) and os.path.isfile(stt_tokens):
            t0 = time.monotonic()
            self.stt = sherpa_onnx.OfflineRecognizer.from_nemo_ctc(
                model=stt_model,
                tokens=stt_tokens,
                num_threads=4,
                provider="cpu",
            )
            # Warm-up STT
            ws = self.stt.create_stream()
            ws.accept_waveform(16000, [0.0] * 4000)
            self.stt.decode_stream(ws)
            self.log.info(f"Local STT ready (IndicConformer-hi-int8) in {int((time.monotonic() - t0) * 1000)}ms")
        else:
            self.log.error(f"Local STT model missing in {stt_dir}. Run setup_models.py.")

        tts_dir = os.path.join(self.root_dir, "models", "tts_hi_priyamvada")
        tts_model = os.path.join(tts_dir, "hi_IN-priyamvada-medium.onnx")
        tts_tokens = os.path.join(tts_dir, "tokens.txt")
        tts_data = os.path.join(tts_dir, "espeak-ng-data")
        if os.path.isfile(tts_model) and os.path.isfile(tts_tokens):
            t1 = time.monotonic()
            cfg = sherpa_onnx.OfflineTtsConfig(
                model=sherpa_onnx.OfflineTtsModelConfig(
                    vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                        model=tts_model,
                        tokens=tts_tokens,
                        data_dir=tts_data if os.path.isdir(tts_data) else "",
                    ),
                    num_threads=4,
                    provider="cpu",
                )
            )
            self.tts = sherpa_onnx.OfflineTts(cfg)
            self.tts_sr = int(getattr(self.tts, "sample_rate", 22050) or 22050)
            # Warm-up TTS
            _ = self.tts.generate("नमस्ते", sid=0, speed=1.05)
            self.log.info(f"Local TTS ready (hi_IN-priyamvada-medium, sr={self.tts_sr}) in {int((time.monotonic() - t1) * 1000)}ms")
        else:
            self.log.error(f"Local TTS model missing in {tts_dir}. Run setup_models.py.")

    def transcribe(self, audio_float32, sample_rate=16000):
        if self.stt is None:
            raise RuntimeError("Local STT model is not loaded")
        t0 = time.monotonic()
        s = self.stt.create_stream()
        s.accept_waveform(sample_rate, audio_float32.tolist() if hasattr(audio_float32, "tolist") else list(audio_float32))
        self.stt.decode_stream(s)
        txt = (s.result.text or "").strip()
        stt_ms = int((time.monotonic() - t0) * 1000)
        return txt, stt_ms

    def synthesize(self, text, speed=1.05):
        if self.tts is None:
            raise RuntimeError("Local TTS model is not loaded")
        clean = str(text or "").strip()
        if not clean:
            return None, self.tts_sr, 0
        if clean in self._tts_cache:
            samples, sr = self._tts_cache[clean]
            return samples, sr, 0
        t0 = time.monotonic()
        import numpy as np
        audio = self.tts.generate(clean, sid=0, speed=speed)
        samples = np.asarray(audio.samples, dtype=np.float32)
        sr = int(getattr(audio, "sample_rate", self.tts_sr) or self.tts_sr)
        ms = int((time.monotonic() - t0) * 1000)
        if len(samples) > 0 and len(clean) <= 60:
            if len(self._tts_cache) >= 32:
                self._tts_cache.pop(next(iter(self._tts_cache)))
            self._tts_cache[clean] = (samples, sr)
        return samples, sr, ms
