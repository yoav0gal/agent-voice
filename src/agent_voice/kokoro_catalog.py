"""Static model identifiers and pinned assets, usable without a local audio runtime."""

KOKORO_MODEL_ID = "kokoro"
KOKORO_DISPLAY_NAME = "Kokoro-82M"
DEFAULT_KOKORO_VARIANT = "int8"
RELEASE_BASE = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
)

_MODEL_ASSETS = {
    "int8": (
        "kokoro-v1.0.int8.onnx",
        92_361_271,
        "6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb",
    ),
    "fp16": (
        "kokoro-v1.0.fp16.onnx",
        177_464_787,
        "c1610a859f3bdea01107e73e50100685af38fff88f5cd8e5c56df109ec880204",
    ),
    "full": (
        "kokoro-v1.0.onnx",
        325_532_387,
        "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
    ),
}
_VOICES_ASSET = (
    "voices-v1.0.bin",
    28_214_398,
    "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
)
KOKORO_VARIANTS = tuple(_MODEL_ASSETS)
