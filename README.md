# Clipwave

A self-hosted YouTube trimmer for spoken recordings. Paste a link, choose the part you want, then preview and download an MP3 or WAV. Only use material you have permission to download and process.

## Try it

Run from this folder with Docker Compose.

```sh
docker compose up --build -d
```

Open [Clipwave](http://127.0.0.1:8000). Stop it with `docker compose down`. The named volume preserves cached models.

1. Paste a public YouTube video link. The app looks up its title and duration.
2. Set **Start time** and **Clip length**, enter an **End time**, or drag the selection handles. Type seconds, `mm:ss` or `hh:mm:ss` for start and end. Length accepts seconds or decimal minutes and rounds to the nearest second.
3. For a 30-minute talk, starting at `04:30` with a length of `2.5` minutes selects `04:30–07:00`. The estimate is 3.00 MB for MP3 or 14.40 MB for WAV.
4. Pick a format and speech setting. Select **Create clip**, listen to the result and download it within 15 minutes. Adjusting the selection clears the previous preview.

Both web formats use mono audio at 48 kHz. MP3 uses 160 kbps. WAV uses 16-bit PCM. The file size estimate excludes container overhead. A video's reported duration may differ slightly from the last audio timestamp.

## Host from GitHub

Upload this folder's contents to the root of a GitHub repository, including the hidden ignore files. Keep the Dockerfile, requirements.txt, server.py, audio.py and static directory together. Do not commit model weights, recordings, cookies or secrets.

Use a Docker web service with a persistent process. GitHub Pages only serves static files and cannot run this backend.

- Connect the repository and select Dockerfile deployment. The container reads `PORT` and defaults to `8000`. Use `/health` for its health check.
- Set `APP_PASSWORD` in the hosting provider's secrets panel **before public exposure**. Sign in with username `clip` and your password. An unset or empty password disables authentication. Use HTTPS and rate limiting at the reverse proxy. This is a small private service with a shared login.
- Mount a writable volume at `/models` for user ID 10001 to keep downloaded models across restarts. Use one replica and one Uvicorn worker. Jobs and signed media URLs live in memory.
- Start with 2 CPU cores, 4 GB RAM and several GB of free temporary storage. These are planning estimates. Longer jobs and speech restoration need more resources. A GPU is optional. Ensure the service stays awake during exports and allows outbound HTTPS.
- Alternatively, clone the repo on a VPS, set the password in a private `.env` file, run the Compose command above and reverse proxy HTTPS to `127.0.0.1:8000`. Compose binds only to loopback.
- `MAX_CLIP_SECONDS` defaults to 3600. A longer video can still be used as the source. One export runs at a time, with up to three more waiting. Completed files expire after 15 minutes and are removed on a 30-second sweep. Restarting the process drops pending jobs.

YouTube can restrict access from some hosting providers. Test a public spoken recording from the deployment network. Live broadcasts, sign-in-only videos, playlists without a video ID and videos without a direct HTTPS audio stream are unsupported. If YouTube changes its extractor requirements, update yt-dlp and rebuild.

## Speech processing

The server uses [yt-dlp](https://github.com/yt-dlp/yt-dlp) to locate the audio stream. FFmpeg seeks and decodes the selected interval. Network buffering may fetch additional data. Only the clip is passed to [Sidon](https://github.com/sarulab-speech/Sidon). Audio processing runs on your server. The browser requests the thumbnail from YouTube.

| Mode | Behavior |
| --- | --- |
| Auto | Checks up to five windows with [Silero VAD](https://github.com/snakers4/silero-vad) and [DNSMOS](https://github.com/microsoft/DNS-Challenge/tree/master/DNSMOS). When speech dominates and quality is low, it compares restored previews. Keeps the source if improvement is small or cleanup fails. |
| On | Always runs Sidon. The job reports a failure if the model cannot run. |
| Off | Skips model downloads and speech processing. Trimming, mono conversion and encoding still apply. |

Auto uses estimated quality scores, so listen to the preview. Sidon resynthesizes speech and may alter voice details, multiple speakers or background sounds. Auto skips clips shorter than two seconds. Its thresholds in audio.py are heuristics.

Linux uses the [ONNX CPU export](https://huggingface.co/TigreGotico/audiosronnx-sidon) with about 410 MB of weights. Native macOS defaults to the [Core ML int8 export](https://huggingface.co/aufklarer/Sidon-CoreML) with about 426 MB. The two small quality models add about 3.4 MB. Model files download on demand and are checked against SHA-256 digests. Set `MODEL_DIR` to change the cache and `SIDON_BACKEND=onnx` to use ONNX on macOS. Review the upstream licenses before distribution.

## Develop locally

Use Python 3.12, uv, curl and a recent Node.js runtime (tested with Node 26). FFmpeg is bundled through imageio-ffmpeg. On a Mac with uv and Node installed, double-click **Start Clipwave.command** or run the following commands from this folder.

```sh
uv run --python 3.12 --with-requirements requirements.txt uvicorn server:app --host 127.0.0.1 --port 8000 --no-access-log
```

To run the offline tests, use a separate terminal.

```sh
uv run --python 3.12 --with-requirements requirements.txt --with pytest --with httpx2 python -m pytest -q
```

The optional command line interface processes an entire recording. It accepts a local file or a single video link and writes to Audio/ by default.

```sh
uv run --script audio.py ./talk.wav --sidon auto --format flac
```
