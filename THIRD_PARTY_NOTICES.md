# Third-party notices

This project depends on third-party software and downloads model assets.

- **Kokoro-82M model weights** — Copyright their respective authors, licensed under Apache License 2.0. Official model card and training attribution: <https://huggingface.co/hexgrad/Kokoro-82M>
- **kokoro-onnx** — Copyright kokoro-onnx contributors, licensed under the MIT License: <https://github.com/thewh1teagle/kokoro-onnx>
- **ONNX model exports and voice bundle** — Downloaded from the `model-files-v1.0` release: <https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0>
- **imageio-ffmpeg** — Copyright imageio-ffmpeg contributors, licensed under the BSD 2-Clause License. Its platform wheels include an FFmpeg executable: <https://github.com/imageio/imageio-ffmpeg>
- **FFmpeg** — The executable bundled by imageio-ffmpeg is licensed under GNU GPL version 2 or later. License and source information: <https://ffmpeg.org/legal.html>
- **miniaudio Python bindings** — Copyright Irmen de Jong and contributors, licensed under the MIT License: <https://github.com/irmen/pyminiaudio>

## Optional private voice pilot

- [Gradium Phonon 31M](https://huggingface.co/gradium/phonon-31m-en) and [Gradium voice catalog](https://huggingface.co/gradium/phonon-voices) use Apache-2.0.
- [Supertonic 3 by Supertone](https://huggingface.co/Supertone/supertonic-3) and the [int8 conversion by askurios8](https://huggingface.co/askurios8/supertonic-3-int8) carry OpenRAIL-M use restrictions.
- [Piper Hebrew Noa by thewh1teagle](https://huggingface.co/thewh1teagle/piper-he-noa) and [ReNikud](https://huggingface.co/renikud/renikud) use [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The pilot synthesizes new speech, resamples it, changes tempo and can join it with English passages.
- [num2words](https://github.com/savoirfairelinux/num2words) is an optional LGPL dependency for Hebrew number expansion.
