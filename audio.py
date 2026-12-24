#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#   "yt-dlp[default]>=2026.12.12", "imageio-ffmpeg==0.8.2",
#   "coremltools==9.0; sys_platform == 'darwin'", "numpy==2.5.5", "onnxruntime==1.32.0",
# ]
# ///
"""Extract one spoken recording and optionally restore it with Sidon."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory, NamedTemporaryFile
from urllib.parse import urlsplit

import imageio_ffmpeg
import numpy as np

HERE = Path(__file__).resolve().parent
CACHE = Path(os.getenv("MODEL_DIR", HERE / ".models"))
BACKEND = os.getenv("SIDON_BACKEND", "coreml" if sys.platform == "darwin" else "onnx")
ONNX_URL = "https://huggingface.co/TigreGotico/audiosronnx-sidon/resolve/289a72a48d9e39c4efc3cf79fb3cd05178090292/"
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
SR = 16000
WINDOW = 10 * SR
HF = "https://huggingface.co/aufklarer/Sidon-CoreML/resolve/2114fb771ebce9ae929b8cb93c08e75b7d149901/int8/"
RAW = "https://raw.githubusercontent.com/"
CHECKS = {
    "feature_extractor.int8.onnx": (ONNX_URL+"feature_extractor.int8.onnx",
        "98f14aef3405ecd76da41e639be297e6162d2cba108fa56aa1a6d8008a5d01e2"),
    "decoder.onnx": (ONNX_URL+"decoder.onnx",
        "6521283b3de97d44d2526247594951ff718a111fd0682242426f307ccc813c02"),
    "vad.onnx": (RAW + "snakers4/silero-vad/446da2ad95fc90d67a3b12e12ea3f5410b9b3ec4/src/silero_vad/data/silero_vad.onnx",
                 "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31"),
    "dnsmos.onnx": (RAW + "microsoft/DNS-Challenge/785ab12275d5cf9341c5e946b0eee9f8825ece3b/DNSMOS/DNSMOS/sig_bak_ovr.onnx",
                    "269fbebdb513aa23cddfbb593542ecc540284a91849ac50516870e1ac78f6edd"),
}
PACKAGES = {
    "Predictor": ("f2e37ab5f369000a069c16e686624621b519840695b147af0dd28d2cac8debeb",
                  "b445bce0306ba322e84e130ff2c91eea8765ae95c5af26272c6e26e6a7bb4300",
                  "1cd544698e71d13d29701ee2ce8a61a85f19797081e16184c5ae27a04bea9f17"),
    "Vocoder": ("523ea654bb5dd2dc61120c8fa18d135473bf32fc2f991f97f340d9076acd85a1",
                "a124270a84d3570575e43d66260600526f92b8a80f49eead3e8053e4a6ec407d",
                "90bb3483aa8fec62a366eac787936b7699f31d13b3a629b6ec1b84bd678c4f25"),
}


def log(*items):
    print(*items, file=sys.stderr, flush=True)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def asset(name, url, checksum):
    target = CACHE / name
    if target.is_file() and digest(target) == checksum:
        return target
    target.parent.mkdir(exist_ok=True, parents=True)
    log("Downloading", name)
    with NamedTemporaryFile(dir=target.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        subprocess.run(["curl", "-q", "-fsSL", "--retry", "3", "--connect-timeout", "20",
                        "--max-time", "1200", "-o", str(tmp), url], check=True)
        if digest(tmp) != checksum:
            raise RuntimeError(f"Checksum mismatch for {name}")
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def load_coreml(name, units):
    import coremltools as ct
    base = f"Sidon-{name}.mlpackage"
    files = ["Manifest.json", "Data/com.apple.CoreML/model.mlmodel",
             "Data/com.apple.CoreML/weights/weight.bin"]
    for file, checksum in zip(files, PACKAGES[name]):
        key = f"{base}/{file}"
        asset(key, HF + key, checksum)
    return ct.models.MLModel(str(CACHE / base), compute_units=units)


class Sidon:
    def __init__(self):
        log(f"Loading Sidon ({BACKEND})…")
        if BACKEND == "coreml":
            import coremltools as ct
            self.predictor = load_coreml("Predictor", ct.ComputeUnit.ALL)
            self.vocoder = load_coreml("Vocoder", ct.ComputeUnit.CPU_AND_GPU)
        elif BACKEND == "onnx":
            self.predictor = session("feature_extractor.int8.onnx", 4)
            self.vocoder = session("decoder.onnx", 4)
        else:
            raise ValueError("SIDON_BACKEND must be coreml or onnx")
        # SeamlessM4T front end. Triangular filters are spaced in Kaldi mel units.
        bins = np.log1p(np.fft.rfftfreq(512, 1 / SR) / 700)
        edges = np.linspace(np.log1p(20 / 700), np.log1p(8000 / 700), 82)
        distance = (bins[:, None] - edges[None, 1:-1]) / (edges[1] - edges[0])
        self.filters = np.maximum(0, 1 - abs(distance))
        self.window = np.hanning(400) ** 0.85

    def features(self, data):
        frames = np.lib.stride_tricks.sliding_window_view(data, 400)[::160]
        x = frames.astype(np.float64) * 32768
        x -= x.mean(axis=1, keepdims=True)
        x[:, 1:] -= 0.97 * x[:, :-1]
        x[:, 0] *= 0.03
        power = abs(np.fft.rfft(x * self.window, n=512)) ** 2
        mel = np.log(np.maximum(power @ self.filters, np.finfo(np.float32).eps))
        norm = (mel - mel.mean(axis=0)) / np.sqrt(mel.var(axis=0, ddof=1) + 1e-7)
        return norm.reshape(1, 499, 160).astype(np.float32)

    def predict(self, data):
        if np.max(abs(data)) < 1e-5:
            return np.zeros(479014, np.float32)
        feed = {"input_features": self.features(data)}
        if BACKEND == "coreml":
            clean = self.predictor.predict(feed)
            audio = self.vocoder.predict({"features": clean["features"]})["audio"].ravel()
        else:
            clean = self.predictor.run(None, feed)[0]
            audio = self.vocoder.run(None, {"features": clean.transpose(0, 2, 1)})[0].ravel()
        if len(audio) < 470000 or not np.isfinite(audio).all():
            raise RuntimeError("Invalid Sidon output")
        return audio

    def restore(self, samples, target, report=log):
        # Render the middle 8 s, leaving context on both sides. Align each
        # window on the original clock because the decoder emits just under 10 s.
        step, context, overlap = 8 * SR, SR, 640
        fade = np.linspace(0, 1, 3 * overlap, dtype=np.float32)
        tail = None
        with target.open("wb") as stream:
            for i, start in enumerate(range(0, len(samples), step)):
                length = min(step, len(samples) - start)
                if i % 10 == 0:
                    report(f"Restoring {start / SR:.0f} / {len(samples) / SR:.1f} seconds")
                data = np.zeros(WINDOW, np.float32)
                a = max(0, start - context)
                b = min(len(samples), start - context + WINDOW)
                offset = a - start + context
                data[offset:offset + b - a] = samples[a:b]
                out = self.predict(data)[3 * context:]
                block = out[:3 * length].copy()
                if tail is not None:
                    k = min(len(block), len(fade))
                    block[:k] = tail[:k] * (1 - fade[:k]) + block[:k] * fade[:k]
                block.tofile(stream)
                tail = out[3 * step:3 * step + len(fade)].copy()
        if target.stat().st_size != len(samples) * 12:
            raise RuntimeError("Unexpected restored duration")


def session(name, threads=1):
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    return ort.InferenceSession(str(asset(name, *CHECKS[name])), opts,
                                providers=["CPUExecutionProvider"])


def voice_fraction(vad, x):
    # Silero v6 uses a recurrent state and 64 samples of preceding context.
    state = np.zeros((2, 1, 128), np.float32)
    padded = np.pad(x, (64, 0))
    active = 0
    n = len(x) // 512
    for j in range(n):
        data = padded[None, 512*j:512*j + 576]
        p, state = vad.run(None, {"input": data, "state": state, "sr": np.array(SR, np.int64)})
        active += float(p.item()) >= 0.5
    return active / max(n, 1)


def scores(model, x):
    # Standard (non-personalized) P.835 calibration from Microsoft DNSMOS.
    segment = np.resize(x, 144160)[None].astype(np.float32)
    sig, bak, overall = model.run(None, {"input_1": segment})[0][0]
    return np.array([np.polyval([-.08397278, 1.22083953, .0052439], sig),
                     np.polyval([-.13166888, 1.60915514, -.39604546], bak),
                     np.polyval([-.06766283, 1.11546468, .04602535], overall)])


def auto_select(samples):
    if len(samples) < 2 * SR:
        log("Under two seconds. Keeping the source.")
        return None
    vad = session("vad.onnx")
    count = min(5, max(1, len(samples) // WINDOW))
    starts = np.linspace(0, max(0, len(samples)-WINDOW), count, dtype=int)
    if count == 1:
        starts[0] = max(0, (len(samples)-WINDOW)//2)
    clips = [samples[i:i+WINDOW] for i in starts]
    voiced = [x for x in clips if voice_fraction(vad, x) >= 0.35]
    log(f"Speech in {len(voiced)} of {len(clips)} sampled windows.")
    if len(voiced) <= count // 2:
        return None
    mos = session("dnsmos.onnx")
    before = np.median([scores(mos, x) for x in voiced], axis=0)
    log(f"Source quality {before[2]:.2f}/5, background {before[1]:.2f}/5.")
    if before[2] >= 3.2 and before[1] >= 3.6:
        return None
    engine = Sidon()
    results = []
    for x in voiced:
        restored = engine.predict(np.pad(x, (0, WINDOW - len(x))))
        # Resample the preview with FFmpeg for the same 16 kHz scoring input.
        raw = ffmpeg(["-f", "f32le", "-ar", "48000", "-ac", "1", "-i", "pipe:0",
                      "-ar", "16000", "-f", "f32le", "pipe:1"], restored.tobytes())
        preview = np.frombuffer(raw, dtype="<f4")[:len(x)]
        results.append(scores(mos, preview))
    after = np.median(results, axis=0)
    log(f"Sidon preview quality {after[2]:.2f}/5.")
    if after[2] >= before[2] + 0.15 and after[0] >= before[0] - 0.10:
        return engine
    return None


def ffmpeg(args, data=None):
    return subprocess.run([FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error",
                           "-xerror", *args], input=data, check=True, stdout=subprocess.PIPE).stdout


def download(url, folder):
    host = urlsplit(url).hostname or ""
    if host not in ("youtube.com", "youtu.be", "www.youtu.be") and not host.endswith(".youtube.com"):
        raise ValueError("Paste a single youtube.com or youtu.be video link.")
    if not shutil.which("node") and not shutil.which("deno"):
        raise RuntimeError("Install Node.js or Deno for yt-dlp.")
    log("Downloading the audio stream…")
    cmd = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist",
           "--no-cache-dir", "--no-simulate", "--no-progress", "--js-runtimes", "node",
           "--match-filter", "!is_live", "--playlist-items", "1",
           "--abort-on-unavailable-fragments", "--fixup", "never",
           "-f", "bestaudio", "-o", "source.%(ext)s",
           "--print-to-file", "after_move:%(title)s [%(id)s]", "title.txt", "--", url]
    proc = subprocess.run(cmd, cwd=folder, stdout=sys.stderr)
    files = list(folder.glob("source.*"))
    title = folder / "title.txt"
    if proc.returncode != 0 or len(files) != 1 or not title.is_file():
        raise RuntimeError("No complete audio stream. Check the link and yt-dlp message above.")
    return files[0], title.read_text().strip()


def save_unique(source, directory, stem):
    # All temporary files are on the destination volume. Publish only complete files.
    stem = re.sub(r'[/\\:\x00-\x1f]', '_', stem).strip(" .") or "Audio"
    stem = stem.encode()[:210].decode(errors="ignore")
    for n in range(1, 10001):
        suffix = "" if n == 1 else f" ({n})"
        path = directory / f"{stem}{suffix}{source.suffix}"
        try:
            os.link(source, path)
            return path
        except FileExistsError:
            continue
    raise RuntimeError("Too many files with this name.")


def process(source, mode, fmt, folder, report=log, web=False):
    inputs = ["-i", str(source)]
    restored = False
    if mode != "off":
        pcm = folder / "input.f32"
        ffmpeg([*inputs, "-map", "0:a:0", "-ac", "1", "-ar", str(SR),
                "-f", "f32le", str(pcm)])
        if not pcm.stat().st_size:
            raise ValueError("The input has no audio samples.")
        samples = np.memmap(pcm, dtype="<f4", mode="r")
        try:
            report("Checking speech quality" if mode == "auto" else "Loading Sidon")
            engine = Sidon() if mode == "on" else auto_select(samples)
            if engine:
                raw = folder / "restored.f32"
                engine.restore(samples, raw, report)
                inputs = ["-f", "f32le", "-ar", "48000", "-ac", "1", "-i", str(raw)]
                restored = True
        except Exception as exc:
            if mode == "on":
                raise
            log(f"Automatic cleanup unavailable ({exc}). Exporting the original audio.")
            report("Cleanup unavailable. Keeping original audio.")
    log("Using Sidon." if restored else "Using the original audio.")
    output = folder / f"export.{fmt}"
    codec = {"mp3": ["-c:a", "libmp3lame", "-q:a", "2"],
             "wav": ["-c:a", "pcm_s24le", "-rf64", "auto"],
             "flac": ["-c:a", "flac", "-sample_fmt", "s32"]}[fmt]
    if web:
        report(f"Encoding {fmt.upper()}")
        codec = ["-ar", "48000", "-ac", "1", *(
            ["-c:a", "libmp3lame", "-b:a", "160k"] if fmt == "mp3" else ["-c:a", "pcm_s16le"]
        )]
    ffmpeg([*inputs, "-map", "0:a:0", "-map_metadata", "-1", *codec, str(output)])
    if output.stat().st_size == 0:
        raise ValueError("The export is empty.")
    return output, restored


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="YouTube video URL or local recording")
    parser.add_argument("--sidon", choices=["auto", "on", "off"], default="auto",
                        help="compare samples automatically (default), force cleanup or skip it")
    parser.add_argument("--format", choices=["mp3", "wav", "flac"], default="mp3")
    parser.add_argument("-o", "--output-dir", type=Path, default=HERE / "Audio")
    parser.add_argument("--keep-source", action="store_true", help="save the untouched YouTube stream too")
    args = parser.parse_args()
    directory = args.output_dir.expanduser().resolve()
    directory.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=directory, prefix=".processing-") as tmp:
        folder = Path(tmp)
        if args.input.startswith(("http://", "https://")):
            source, name = download(args.input, folder)
            if args.keep_source:
                log("Original saved at", save_unique(source, directory, name + " - source"))
        else:
            source = Path(args.input).expanduser().resolve()
            if not source.is_file():
                raise ValueError("File not found. Paste a full YouTube link or a local file path.")
            name = source.stem
        output, restored = process(source, args.sidon, args.format, folder)
        print(save_unique(output, directory, name + (" - Sidon" if restored else "")))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(f"Audio export failed. {error}")
    except KeyboardInterrupt:
        sys.exit("Cancelled.")
