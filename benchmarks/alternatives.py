"""Lightweight ONNX harnesses for evaluating small local TTS alternatives.

These run on the existing Agent Voice dependency set (onnxruntime,
espeakng-loader, phonemizer, numpy) with zero additional package installs.
Every downloaded file is verified against a pinned byte size and SHA-256 digest.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import unicodedata
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np
import onnxruntime as ort
from numpy.typing import NDArray


@dataclass(frozen=True)
class PinnedAsset:
    relative_path: str
    url: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class AlternativeSpec:
    model_id: str
    display_name: str
    license_evidence: str
    sample_rate: int
    default_voice: str
    files: tuple[PinnedAsset, ...]
    notes: str


ALTERNATIVES: tuple[AlternativeSpec, ...] = (
    AlternativeSpec(
        model_id="kitten-tts-nano-0.2",
        display_name="KittenTTS Nano v0.2 (15M int8 ONNX)",
        license_evidence="HuggingFace model card declares license: apache-2.0.",
        sample_rate=24_000,
        default_voice="expr-voice-2-f",
        files=(
            PinnedAsset(
                "kitten_v0_2/config.json",
                "https://huggingface.co/KittenML/kitten-tts-nano-0.2/resolve/main/config.json",
                177,
                "010e4433f375686c65b6bff1469ab51e9ee0f77a3f4af1aa89079200126b21ba",
            ),
            PinnedAsset(
                "kitten_v0_2/kitten_tts_nano_v0_2.onnx",
                "https://huggingface.co/KittenML/kitten-tts-nano-0.2/resolve/main/kitten_tts_nano_v0_2.onnx",
                23_804_156,
                "42fa8809db319cd7c4c83b3c501e2313bf90edf610235291cad605e4adcb242d",
            ),
            PinnedAsset(
                "kitten_v0_2/voices.npz",
                "https://huggingface.co/KittenML/kitten-tts-nano-0.2/resolve/main/voices.npz",
                10_294,
                "77258f1fa40dc0801ce69acda1e9d7461c4bcec5af28e73c1880f0fb4e91882e",
            ),
        ),
        notes=(
            "23.8 MB int8 ONNX (8 English voices, 24 kHz). Raw output duration "
            "was slower/longer than Kokoro without model-specific trimming."
        ),
    ),
    AlternativeSpec(
        model_id="piper-ljspeech-medium",
        display_name="Piper VITS en_US-ljspeech-medium",
        license_evidence=(
            "MODEL_CARD lists dataset https://keithito.com/LJ-Speech-Dataset/ "
            "with 'License: public domain'. Verify upstream repository terms before bundling."
        ),
        sample_rate=22_050,
        default_voice="ljspeech",
        files=(
            PinnedAsset(
                "piper_ljspeech_medium/MODEL_CARD",
                "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ljspeech/medium/MODEL_CARD",
                517,
                "fbee1529c89d36b3fe76d7e9f3f832dce17f44900a52d76a9bda735654766b4d",
            ),
            PinnedAsset(
                "piper_ljspeech_medium/en_US-ljspeech-medium.onnx.json",
                "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ljspeech/medium/en_US-ljspeech-medium.onnx.json",
                4_972,
                "141d612cc0a95ed7efc1ca936b845c2364967f2e9217c5dbfcf69fc4d6c65860",
            ),
            PinnedAsset(
                "piper_ljspeech_medium/en_US-ljspeech-medium.onnx",
                "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ljspeech/medium/en_US-ljspeech-medium.onnx",
                63_531_379,
                "6f52a751e2349abe7a76735eb09dc1875298c77ea2342ffd2fef79ff81b87f22",
            ),
        ),
        notes=(
            "63.5 MB single-speaker English VITS ONNX (22.05 kHz; requires "
            "resampling to 24 kHz for Agent Voice's streaming playback rate)."
        ),
    ),
    AlternativeSpec(
        model_id="piper-amy-low",
        display_name="Piper VITS en_US-amy-low",
        license_evidence=(
            "MODEL_CARD states 'Finetuned from U.S. English Ryan voice (low quality)' "
            "and does not state a standalone license; check upstream rhasspy/piper-voices "
            "and dataset licensing before any distribution."
        ),
        sample_rate=16_000,
        default_voice="amy",
        files=(
            PinnedAsset(
                "piper_amy_low/MODEL_CARD",
                "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/low/MODEL_CARD",
                273,
                "71b07ded301a96346096a71d8f0d64cbb5f49d5d51004dce28bbb7504e3f65f0",
            ),
            PinnedAsset(
                "piper_amy_low/en_US-amy-low.onnx.json",
                "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/low/en_US-amy-low.onnx.json",
                4_164,
                "2250a9a605b8dc35a116717fadc5056695dd809e34a15d02f72a0f52d53d3ebb",
            ),
            PinnedAsset(
                "piper_amy_low/en_US-amy-low.onnx",
                "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/low/en_US-amy-low.onnx",
                63_104_526,
                "a5a91abb7de0f104358a25aded480ddacf1ff0762886325886ec406a2e86aab3",
            ),
        ),
        notes="63.1 MB single-speaker English 16 kHz VITS ONNX (lower audio bandwidth).",
    ),
)

ALTERNATIVE_BY_ID = {spec.model_id: spec for spec in ALTERNATIVES}

_KITTEN_SYMBOLS = (
    ["$"]
    + list(';:,.!?¡¿—…"«»“” ')
    + list("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")
    + list(
        "ɑɐɒæɓʙβɔɕçɗɖðʤəɘɚɛɜɝɞɟʄɡɠɢʛɦɧħɥʜɨɪʝɭɬɫɮʟɱɯɰŋɳɲɴøɵɸθœɶʘɹɺɾɻʀʁɽʂʃʈʧʉʊʋⱱʌɣɤʍχʎʏʑʐʒʔʡʕʢǀǁǂǃˈˌːˑʼʴʰʱʲʷˠˤ˞↓↑→↗↘'̩'ᵻ"
    )
)
_KITTEN_VOCAB = {ch: idx for idx, ch in enumerate(_KITTEN_SYMBOLS)}
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _verified(path: Path, asset: PinnedAsset) -> bool:
    return (
        path.is_file()
        and path.stat().st_size == asset.size_bytes
        and _sha256(path) == asset.sha256
    )


def ensure_alternative_cached(spec: AlternativeSpec, cache_dir: Path) -> Path:
    """Download and verify pinned alternative assets in the benchmark cache."""
    alt_root = cache_dir / "alternatives"
    alt_root.mkdir(parents=True, exist_ok=True)
    for asset in spec.files:
        dst = alt_root / asset.relative_path
        if _verified(dst, asset):
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        fd, part_name = tempfile.mkstemp(
            prefix=f".{dst.name}.", suffix=".part", dir=dst.parent
        )
        os.close(fd)
        part = Path(part_name)
        try:
            req = urllib.request.Request(
                asset.url, headers={"User-Agent": "agent-voice-bench/0.1"}
            )
            with (
                urllib.request.urlopen(req, timeout=60) as resp,
                part.open("wb") as out,
            ):
                while chunk := resp.read(1024 * 1024):
                    out.write(chunk)
            actual_size = part.stat().st_size
            if actual_size != asset.size_bytes:
                raise RuntimeError(
                    f"Size mismatch for {asset.relative_path}: "
                    f"got {actual_size}, expected {asset.size_bytes}"
                )
            actual_sha = _sha256(part)
            if actual_sha != asset.sha256:
                raise RuntimeError(
                    f"SHA-256 mismatch for {asset.relative_path}: "
                    f"got {actual_sha}, expected {asset.sha256}"
                )
            part.replace(dst)
        finally:
            part.unlink(missing_ok=True)
    return alt_root


def alternative_disk_bytes(spec: AlternativeSpec, cache_dir: Path) -> int:
    alt_root = cache_dir / "alternatives"
    total = 0
    for asset in spec.files:
        p = alt_root / asset.relative_path
        if p.is_file():
            total += p.stat().st_size
    return total


def _session_options(threads: int | None = None) -> ort.SessionOptions:
    so = ort.SessionOptions()
    cpu_count = os.cpu_count() or 4
    so.intra_op_num_threads = threads or (
        min(8, cpu_count - 2) if cpu_count >= 8 else max(1, cpu_count)
    )
    so.inter_op_num_threads = 1
    so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    so.enable_mem_pattern = True
    so.enable_cpu_mem_arena = True
    so.add_session_config_entry("session.set_denormal_as_zero", "1")
    so.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return so


def _setup_espeak() -> None:
    import espeakng_loader
    from phonemizer.backend.espeak.wrapper import EspeakWrapper

    from agent_voice.pronunciation import espeak_options

    EspeakWrapper.set_library(espeakng_loader.get_library_path())
    opts = espeak_options()
    data_path = (
        opts["espeak_config"].data_path
        if "espeak_config" in opts and opts["espeak_config"].data_path
        else espeakng_loader.get_data_path()
    )
    EspeakWrapper.set_data_path(data_path)


def load_alternative_runner(
    model_id: str, cache_dir: Path, *, threads: int | None = None
) -> tuple[AlternativeSpec, Callable[[str], tuple[NDArray[np.float32], int]]]:
    """Load an alternative ONNX engine and return (spec, synthesize_natural_fn)."""
    spec = ALTERNATIVE_BY_ID[model_id]
    alt_root = cache_dir / "alternatives"
    _setup_espeak()
    from phonemizer.backend import EspeakBackend

    backend = EspeakBackend(
        language="en-us", preserve_punctuation=True, with_stress=True
    )

    if model_id == "kitten-tts-nano-0.2":
        model_path = alt_root / "kitten_v0_2/kitten_tts_nano_v0_2.onnx"
        voices_path = alt_root / "kitten_v0_2/voices.npz"
        sess = ort.InferenceSession(
            str(model_path),
            sess_options=_session_options(threads),
            providers=["CPUExecutionProvider"],
        )
        voices = np.load(voices_path)
        style = np.asarray(voices[spec.default_voice], dtype=np.float32)

        def synth_kitten(text: str) -> tuple[NDArray[np.float32], int]:
            sentences = [
                s.strip() for s in _SENTENCE_SPLIT.split(text.strip()) if s.strip()
            ]
            parts: list[NDArray[np.float32]] = []
            for sentence in sentences:
                ph = backend.phonemize([sentence], strip=True)[0]
                token_ids = (
                    [0] + [_KITTEN_VOCAB[c] for c in ph if c in _KITTEN_VOCAB] + [10, 0]
                )
                inputs = {
                    "input_ids": np.array([token_ids], dtype=np.int64),
                    "style": style,
                    "speed": np.array([1.0], dtype=np.float32),
                }
                wav = sess.run(None, inputs)[0]
                parts.append(np.asarray(wav, dtype=np.float32).reshape(-1))
            audio = np.concatenate(parts) if len(parts) > 1 else parts[0]
            return audio, spec.sample_rate

        return spec, synth_kitten

    if model_id in ("piper-ljspeech-medium", "piper-amy-low"):
        if model_id == "piper-ljspeech-medium":
            model_path = alt_root / "piper_ljspeech_medium/en_US-ljspeech-medium.onnx"
            cfg_path = (
                alt_root / "piper_ljspeech_medium/en_US-ljspeech-medium.onnx.json"
            )
        else:
            model_path = alt_root / "piper_amy_low/en_US-amy-low.onnx"
            cfg_path = alt_root / "piper_amy_low/en_US-amy-low.onnx.json"

        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        id_map: dict[str, list[int]] = cfg["phoneme_id_map"]
        inf = cfg.get("inference", {})
        scales = np.array(
            [
                float(inf.get("noise_scale", 0.667)),
                float(inf.get("length_scale", 1.0)),
                float(inf.get("noise_w", 0.8)),
            ],
            dtype=np.float32,
        )
        bos = id_map.get("^", [1])
        eos = id_map.get("$", [2])
        pad = id_map.get("_", [0])
        sess = ort.InferenceSession(
            str(model_path),
            sess_options=_session_options(threads),
            providers=["CPUExecutionProvider"],
        )

        def synth_piper(text: str) -> tuple[NDArray[np.float32], int]:
            sentences = [
                s.strip() for s in _SENTENCE_SPLIT.split(text.strip()) if s.strip()
            ]
            parts: list[NDArray[np.float32]] = []
            for sentence in sentences:
                ph = unicodedata.normalize(
                    "NFD", backend.phonemize([sentence], strip=True)[0]
                )
                ids: list[int] = list(bos)
                for ch in ph:
                    mapped = id_map.get(ch)
                    if mapped is not None:
                        ids.extend(mapped)
                        ids.extend(pad)
                ids.extend(eos)
                inp = np.array([ids], dtype=np.int64)
                lengths = np.array([len(ids)], dtype=np.int64)
                wav = sess.run(
                    None, {"input": inp, "input_lengths": lengths, "scales": scales}
                )[0]
                parts.append(np.asarray(wav, dtype=np.float32).reshape(-1))
            audio = np.concatenate(parts) if len(parts) > 1 else parts[0]
            return audio, spec.sample_rate

        return spec, synth_piper

    raise ValueError(f"Unknown alternative model_id: {model_id}")
