"""Fully local speech-to-text + translation on your GPU.

  Whisper large-v3-turbo (faster-whisper / CTranslate2, float16)  -> transcript + language
  NLLB-200 distilled 600M (CTranslate2, int8/float16)             -> translation

Both stay loaded in VRAM (~2.5 GB). Typical times on a modern NVIDIA GPU: ~100-200 ms
for a sentence of speech, ~20-60 ms for its translation.
"""

from __future__ import annotations

import glob
import os
import re
import site
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WHISPER = ROOT / "models" / "whisper-large-v3-turbo"
DEFAULT_NLLB = ROOT / "models" / "nllb-200-600M"


def _add_cuda_dlls() -> None:
    """Make the pip-installed NVIDIA libraries (cuBLAS, cuDNN) visible on Windows."""
    if sys.platform != "win32":
        return
    roots = {Path(p) for p in site.getsitepackages()} | {Path(sys.prefix) / "Lib" / "site-packages"}
    for root in roots:
        for d in glob.glob(str(root / "nvidia" / "*" / "bin")):
            os.add_dll_directory(d)
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")


_add_cuda_dlls()

import ctranslate2  # noqa: E402
import sentencepiece as spm  # noqa: E402
from faster_whisper import WhisperModel  # noqa: E402

# ISO 639-1 (what Whisper reports) -> (English name, NLLB/FLORES-200 code, flag)
LANGS: dict[str, tuple[str, str, str]] = {
    "en": ("English", "eng_Latn", "🇬🇧"), "es": ("Spanish", "spa_Latn", "🇪🇸"), "pt": ("Portuguese", "por_Latn", "🇧🇷"),
    "fr": ("French", "fra_Latn", "🇫🇷"), "de": ("German", "deu_Latn", "🇩🇪"), "it": ("Italian", "ita_Latn", "🇮🇹"),
    "ru": ("Russian", "rus_Cyrl", "🇷🇺"), "uk": ("Ukrainian", "ukr_Cyrl", "🇺🇦"), "pl": ("Polish", "pol_Latn", "🇵🇱"),
    "tr": ("Turkish", "tur_Latn", "🇹🇷"), "ar": ("Arabic", "arb_Arab", "🇸🇦"), "fa": ("Persian", "pes_Arab", "🇮🇷"),
    "hi": ("Hindi", "hin_Deva", "🇮🇳"), "bn": ("Bengali", "ben_Beng", "🇧🇩"), "ur": ("Urdu", "urd_Arab", "🇵🇰"),
    "ta": ("Tamil", "tam_Taml", "🇮🇳"), "te": ("Telugu", "tel_Telu", "🇮🇳"), "mr": ("Marathi", "mar_Deva", "🇮🇳"),
    "ja": ("Japanese", "jpn_Jpan", "🇯🇵"), "ko": ("Korean", "kor_Hang", "🇰🇷"), "zh": ("Chinese", "zho_Hans", "🇨🇳"),
    "vi": ("Vietnamese", "vie_Latn", "🇻🇳"), "th": ("Thai", "tha_Thai", "🇹🇭"), "id": ("Indonesian", "ind_Latn", "🇮🇩"),
    "ms": ("Malay", "zsm_Latn", "🇲🇾"), "tl": ("Tagalog", "tgl_Latn", "🇵🇭"), "nl": ("Dutch", "nld_Latn", "🇳🇱"),
    "sv": ("Swedish", "swe_Latn", "🇸🇪"), "no": ("Norwegian", "nob_Latn", "🇳🇴"), "da": ("Danish", "dan_Latn", "🇩🇰"),
    "fi": ("Finnish", "fin_Latn", "🇫🇮"), "cs": ("Czech", "ces_Latn", "🇨🇿"), "sk": ("Slovak", "slk_Latn", "🇸🇰"),
    "hu": ("Hungarian", "hun_Latn", "🇭🇺"), "ro": ("Romanian", "ron_Latn", "🇷🇴"), "bg": ("Bulgarian", "bul_Cyrl", "🇧🇬"),
    "sr": ("Serbian", "srp_Cyrl", "🇷🇸"), "hr": ("Croatian", "hrv_Latn", "🇭🇷"), "el": ("Greek", "ell_Grek", "🇬🇷"),
    "he": ("Hebrew", "heb_Hebr", "🇮🇱"), "kk": ("Kazakh", "kaz_Cyrl", "🇰🇿"), "lt": ("Lithuanian", "lit_Latn", "🇱🇹"),
    "lv": ("Latvian", "lvs_Latn", "🇱🇻"), "et": ("Estonian", "est_Latn", "🇪🇪"), "sw": ("Swahili", "swh_Latn", "🇰🇪"),
}
NAME_TO_CODE = {v[0].lower(): k for k, v in LANGS.items()}


def to_code(lang: str) -> str:
    """'Russian' / 'ru' / '' -> 'ru' / '' (empty = auto-detect)."""
    lang = (lang or "").strip().lower()
    if not lang or lang == "auto":
        return ""
    return lang if lang in LANGS else NAME_TO_CODE.get(lang, "")


@dataclass
class LocalResult:
    heard: str
    language_code: str
    language: str
    flag: str
    translation: str
    stt_ms: int
    mt_ms: int


class LocalEngine:
    def __init__(
        self,
        whisper_path: str | Path = DEFAULT_WHISPER,
        nllb_path: str | Path = DEFAULT_NLLB,
        source_language: str = "",
        user_language: str = "English",
        device: str = "auto",
        game: str = "",
    ):
        if device == "auto":
            device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
        self.device = device
        gpu = device == "cuda"
        for p in (whisper_path, nllb_path):
            if not (Path(p) / "model.bin").exists():
                raise FileNotFoundError(f"Model not found in {p}. Run: python -m live_translate --download-models")
        self.whisper = WhisperModel(str(whisper_path), device=device,
                                    compute_type="float16" if gpu else "int8")
        self.mt = ctranslate2.Translator(str(nllb_path), device=device,
                                         compute_type="float16" if gpu else "int8")
        self.sp = spm.SentencePieceProcessor(model_file=str(Path(nllb_path) / "sentencepiece.bpe.model"))
        self.source = to_code(source_language)
        tgt = to_code(user_language) or "en"
        self.target_code = tgt
        self.target_flores = LANGS[tgt][1]
        # Whisper's prompt nudges spelling of game words / callouts.
        self.prompt = f"Voice chat while playing {game}." if game else "Voice chat in an online video game."
        self.lock = threading.Lock()  # one GPU job at a time; finals wait, partials skip

    # ------------------------------------------------------------------
    def transcribe(self, audio: np.ndarray, final: bool) -> tuple[str, str, float]:
        segments, info = self.whisper.transcribe(
            audio,
            language=self.source or None,
            beam_size=3 if final else 1,
            best_of=1,
            temperature=0.0,
            condition_on_previous_text=False,
            without_timestamps=True,
            vad_filter=False,  # we already cut speech ourselves
            initial_prompt=self.prompt,
            no_speech_threshold=0.6,
            log_prob_threshold=-1.0,
        )
        parts = [s.text.strip() for s in segments if s.no_speech_prob < 0.6]
        return " ".join(parts).strip(), info.language, info.language_probability

    @staticmethod
    def _chunks(text: str) -> list[str]:
        """Split into sentences, and long sentences at commas, so they translate in parallel."""
        sentences = [x.strip() for x in re.split(r"(?<=[.!?。！？])\s+", text) if x.strip()]
        out: list[str] = []
        for sent in sentences:
            if len(sent.split()) <= 12:
                out.append(sent)
                continue
            buf = ""
            for part in re.split(r"(?<=[,،、，;])\s+", sent):
                buf = f"{buf} {part}".strip()
                if len(buf.split()) >= 5:
                    out.append(buf)
                    buf = ""
            if buf:
                if out:
                    out[-1] = f"{out[-1]} {buf}"
                else:
                    out.append(buf)
        return out or [text]

    def translate(self, text: str, src_code: str, final: bool = True, tgt_code: str | None = None) -> str:
        tgt_code = tgt_code or self.target_code
        if not text or src_code == tgt_code or tgt_code not in LANGS:
            return text
        tgt_flores = LANGS[tgt_code][1]
        src_flores = LANGS.get(src_code, (None, None))[1]
        if not src_flores:
            return text  # no NLLB mapping for this language here; show the original
        pieces = self._chunks(text)
        batch = [[src_flores] + self.sp.encode(p, out_type=str) + ["</s>"] for p in pieces]
        res = self.mt.translate_batch(batch, target_prefix=[[tgt_flores]] * len(batch),
                                      beam_size=2 if final else 1, max_decoding_length=200)
        outs = []
        for src, r in zip(pieces, res):
            toks = r.hypotheses[0]
            if toks and toks[0] == tgt_flores:
                toks = toks[1:]
            t = self.sp.decode(toks)
            if outs and src[:1].islower() and t[:1].isupper():
                t = t[0].lower() + t[1:]  # a clause continuing a sentence stays lowercase
            outs.append(t)
        return " ".join(outs)

    def process(self, audio: np.ndarray, final: bool) -> LocalResult | None:
        """Run STT + MT. Partials return None immediately if the GPU is busy."""
        if not self.lock.acquire(blocking=final):
            return None
        try:
            t0 = time.perf_counter()
            text, code, _prob = self.transcribe(audio, final)
            t1 = time.perf_counter()
            if len(text) < 2:
                return None
            translation = self.translate(text, code, final)
            t2 = time.perf_counter()
        finally:
            self.lock.release()
        name, _, flag = LANGS.get(code, (code, None, "🏳️"))
        return LocalResult(text, code, name, flag, translation, int((t1 - t0) * 1000), int((t2 - t1) * 1000))

    def warm_up(self) -> None:
        """First CUDA run compiles kernels; do it before anyone speaks."""
        self.process(np.zeros(16000, dtype=np.float32) + 1e-4, final=True)
        self.translate("hola", "es")


def download_models() -> None:
    from huggingface_hub import snapshot_download

    for repo, d in [("dropbox-dash/faster-whisper-large-v3-turbo", DEFAULT_WHISPER),
                    ("JustFrederik/nllb-200-distilled-600M-ct2-int8", DEFAULT_NLLB)]:
        print(f"Downloading {repo} -> {d}")
        snapshot_download(repo, local_dir=str(d))
    print("Done.")
