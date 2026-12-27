# core/transcribe_subprocess.py
import sys
import json
import os
import io
import time
import wave

# Forza codifica UTF-8 per la comunicazione console su Windows
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

# Variabili d'ambiente di sicurezza applicate al sottoprocesso
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"
os.environ["CT2_USE_EXPERIMENTAL_PACKED_GEMM"] = "0"


GEMINI_LANGUAGE_CODES = {
    "it": "it-IT",
    "en": "en-US",
    "fr": "fr-FR",
    "pt": "pt-PT",
    "es": "es-ES",
}


def _emit(msg_dict):
    """Invia un messaggio JSON al processo padre e svuota il buffer."""
    print(json.dumps(msg_dict, ensure_ascii=False), flush=True)


def _get_wav_duration(audio_path, default=0.0):
    """Restituisce la durata in secondi di un file WAV, o default in caso di errore."""
    try:
        with wave.open(audio_path, "rb") as wf:
            rate = wf.getframerate()
            if rate > 0:
                return wf.getnframes() / float(rate)
    except Exception:
        pass
    return default


def _run_whisper(cfg):
    audio_path = cfg["audio_path"]
    model_dir = cfg["model_dir"]
    model_name = cfg["model_name"]
    language = cfg.get("language")
    custom_words = cfg.get("custom_words", [])
    output_file = cfg["output_file"]
    device_pref = cfg.get("device", "auto")

    initial_prompt = ", ".join(custom_words) if custom_words else None

    cuda_available = False
    try:
        import ctranslate2
        cuda_available = ctranslate2.get_cuda_device_count() > 0
    except Exception:
        cuda_available = False

    from faster_whisper import WhisperModel
    model_path = os.path.join(model_dir, model_name)
    model = None

    use_cuda = (device_pref == "cuda") or (device_pref == "auto" and cuda_available)
    if use_cuda:
        compute_type = "float32"
        try:
            supported = ctranslate2.get_supported_compute_types("cuda")
            compute_type = "int8" if "int8" in supported else "float32"
        except Exception:
            compute_type = "float32"

        _emit({"type": "status", "msg": f"Caricamento modello {model_name} su GPU (CUDA, {compute_type})..."})
        try:
            model = WhisperModel(
                model_path,
                device="cuda",
                compute_type=compute_type,
                download_root=model_dir,
            )
        except Exception as e:
            if device_pref == "auto":
                _emit({"type": "status", "msg": f"Fallback su CPU dopo errore CUDA: {e}"})
            else:
                raise

    if model is None:
        _emit({"type": "status", "msg": f"Caricamento modello {model_name} in memoria isolata..."})
        model = WhisperModel(
            model_path,
            device="cpu",
            compute_type="int8",
            cpu_threads=2,  # Sicuro su CPU Xeon
            download_root=model_dir,
        )

    _emit({"type": "progress", "val": 20})
    _emit({"type": "status", "msg": "Modello caricato. Inizio trascrizione..."})

    segments_iter, info = model.transcribe(
        audio_path,
        language=language if language and language != "auto" else None,
        initial_prompt=initial_prompt,
        beam_size=5,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
    )

    duration = info.duration if info.duration else 1.0
    final_segments = []

    for seg in segments_iter:
        pct = min(95, 20 + int((seg.end / duration) * 75))
        _emit({
            "type": "segment",
            "text": seg.text,
            "start": seg.start,
            "end": seg.end,
            "pct": pct,
        })
        final_segments.append({"text": seg.text, "start": seg.start, "end": seg.end})

    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(final_segments, f, ensure_ascii=False)

    _emit({"type": "done"})


def _run_parakeet(cfg):
    audio_path = cfg["audio_path"]
    model_dir = cfg["model_dir"]
    output_file = cfg["output_file"]

    # Imposta la cache HuggingFace su model_dir prima dell'import di onnx_asr
    hf_cache = os.path.join(model_dir, "hf_cache")
    os.makedirs(hf_cache, exist_ok=True)
    os.environ["HF_HUB_CACHE"] = hf_cache
    os.environ["HUGGINGFACE_HUB_CACHE"] = hf_cache

    _emit({"type": "status", "msg": "Caricamento Parakeet TDT 0.6B v3 (ONNX int8 CPU)..."})
    _emit({"type": "progress", "val": 10})

    import onnx_asr

    vad = onnx_asr.load_vad("silero")
    model = (
        onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", quantization="int8")
        .with_timestamps()
        .with_vad(vad)
    )

    duration = _get_wav_duration(audio_path, default=1.0) or 1.0

    _emit({"type": "progress", "val": 25})
    _emit({"type": "status", "msg": "Trascrizione con Parakeet v3 in corso..."})

    final_segments = []
    for seg in model.recognize(audio_path):
        text = (seg.text or "").strip()
        if not text:
            continue
        start = float(getattr(seg, "start", 0.0))
        end = float(getattr(seg, "end", start))
        pct = min(95, 25 + int((end / duration) * 70))
        _emit({
            "type": "segment",
            "text": text,
            "start": start,
            "end": end,
            "pct": pct,
        })
        final_segments.append({"text": text, "start": start, "end": end})

    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(final_segments, f, ensure_ascii=False)

    _emit({"type": "done"})


def _run_gemini(cfg):
    audio_path = cfg["audio_path"]
    language = cfg.get("language")
    custom_words = cfg.get("custom_words", [])
    output_file = cfg["output_file"]
    mode_pref = cfg.get("gemini_mode", "smart")

    api_key = (cfg.get("gemini_api_key") or os.environ.get("GEMINI_API_KEY") or "").strip()
    if not api_key:
        _emit({
            "type": "error",
            "msg": "Chiave API Gemini mancante. Configurala in Impostazioni o nella variabile GEMINI_API_KEY.",
        })
        sys.exit(1)

    from google import genai

    client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})

    _emit({"type": "status", "msg": "Caricamento file audio su Gemini API..."})
    _emit({"type": "progress", "val": 15})

    audio_file = client.files.upload(file=audio_path)
    try:
        transcription_config = {
            "mode": "smart" if mode_pref == "smart" else {"type": "verbatim"},
        }
        if custom_words:
            transcription_config["custom_vocabulary"] = custom_words[:1000]
        if language and language != "auto":
            bcp47 = GEMINI_LANGUAGE_CODES.get(language, language)
            transcription_config["language_codes"] = [bcp47]

        duration = _get_wav_duration(audio_path, default=0.0)

        _emit({"type": "progress", "val": 40})
        _emit({"type": "status", "msg": "Trascrizione con Gemini Transcribe 1 in corso..."})

        create_kwargs = dict(
            model="gemini-transcribe-1",
            input=[{
                "type": "audio",
                "uri": audio_file.uri,
                "mime_type": audio_file.mime_type,
            }],
            generation_config={"transcription_config": transcription_config},
        )

        if duration > 2700:
            interaction = client.interactions.create(**create_kwargs, background=True)
            while interaction.status != "completed":
                if interaction.status in ("failed", "cancelled"):
                    raise RuntimeError(f"Trascrizione Gemini terminata con stato: {interaction.status}")
                time.sleep(3)
                interaction = client.interactions.get(interaction.id)
        else:
            interaction = client.interactions.create(**create_kwargs)

        text = (interaction.output_text or "").strip()
        final_segments = [{"text": text, "start": 0.0, "end": duration}]

        _emit({
            "type": "segment",
            "text": text,
            "start": 0.0,
            "end": duration,
            "pct": 95,
        })

        with open(output_file, "w", encoding="utf-8") as f:
            json.dump(final_segments, f, ensure_ascii=False)

        _emit({"type": "done"})
    finally:
        try:
            client.files.delete(name=audio_file.name)
        except Exception:
            pass


def main():
    try:
        config_path = sys.argv[1]
        with open(config_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)

        engine = cfg.get("engine", "faster-whisper")
        if engine == "parakeet-v3":
            _run_parakeet(cfg)
        elif engine == "gemini-transcribe":
            _run_gemini(cfg)
        else:
            _run_whisper(cfg)

    except Exception as e:
        _emit({"type": "error", "msg": str(e)})
        sys.exit(1)


if __name__ == "__main__":
    main()
