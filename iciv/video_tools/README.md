# ICIV video stage

From the checkout root, install the extra with `.\.venv\Scripts\python.exe -m pip install -e ".[iciv]"`. FFmpeg with libx264 and FFprobe must be on PATH.

```powershell
.\.venv\Scripts\python.exe -m iciv.pipeline --stage video --run-id my_run --dry-run
.\.venv\Scripts\python.exe -m iciv.pipeline --stage video --run-id my_run --preview --keep-temp
.\.venv\Scripts\python.exe -m iciv.pipeline --stage video --run-id my_run
```

Use a run containing a valid Stage 2 storyboard and the corresponding Stage 3 PNGs. The renderer orders image records by scene ID and falls back to `scenes/scene_XX.png`. It uses the storyboard's format. An optional `scene_01_video.mp4` provides the opening visuals. Its audio is ignored. Short hooks loop and long hooks are cut to the first line's duration. A first-scene still, if available, serves as a color reference.

Both preview and full renders replace the run's `final.mp4` after the new file passes media validation. Preview uses 540×960 or 960×540 with the veryfast preset. Full output uses 1080×1920 or 1920×1080 with the fast preset. Both default to 30 fps, H.264 CRF 18, BT.709 and stereo AAC at 48 kHz. Dry runs write the prepared manifest without contacting the voice service.

## Configuration

| Environment variable | Default | Purpose |
| --- | --- | --- |
| ICIV_TTS_VOICE | en-US-AndrewNeural | Edge voice name |
| ICIV_TTS_RATE | +8% | Signed rate change |
| ICIV_WHISPER_MODEL | base.en | Cached model name such as tiny.en or local CTranslate2 path |
| ICIV_CAPTION_FONT | Automatic | Path to a heavy TrueType font |
| ICIV_CAPTION_COLOR | cyan | cyan or gold |
| ICIV_MUSIC | Automatic | Use the first audio file in assets/music sorted by filename. Set off to disable, or bgm to also allow the legacy assets/bgm folder as a fallback |
| TEMP_WORK_DIR | .temp_work | Scratch root on the repository drive |

Edge TTS sends each spoken line to Microsoft's online service. No paid API fallback is used. Whisper runs locally on CPU in int8 mode. If weights are missing, the first run downloads them to the shared `TEMP_WORK_DIR/iciv/models` cache.

Put your own cleared WAVs in `assets/sfx` using the cue names whoosh, pop, bass_drop, riser and ding. Missing effects are synthesized and cached there. The none cue stays silent. Music gain reaches −22 dB during speech before the master is normalized to a target of −14 LUFS. The manifest reports integrated loudness measured from the encoded MP4.

## Timing and checks

The timeline uses 48 kHz samples from trimmed narration. Rounding cumulative cuts to the nearest frame bounds the error to half a frame. The manifest records individual durations in milliseconds. With `--keep-temp`, inspect `narration.wav`, `master.wav`, and `words.json` under `TEMP_WORK_DIR/iciv/<run_id>`. Words use global seconds. Interpolated or adjusted timings are marked estimated. Default renders clean up their own scratch directory.

To include live Edge synthesis and Whisper in the tests, run the following in PowerShell.

```powershell
$env:ICIV_LIVE_TEST = "1"
.\.venv\Scripts\python.exe -m pytest -q -s tests/test_iciv_video.py
```

The live smoke test reads three lines from `runs/dryrun_verify_01/storyboard.json`, generates colored PNGs in a unique verification run and decodes the entire resulting preview. It leaves the verification run available for inspection.
