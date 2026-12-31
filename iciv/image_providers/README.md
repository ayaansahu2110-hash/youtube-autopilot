# Scene and thumbnail artwork

From the repository root, prepare a storyboard's queues and wait for artwork with

```powershell
.\.venv\Scripts\python.exe -m iciv.pipeline --stage images --run-id my_run --image-provider batch_drop --grid-mode auto --watch-inbox
```

Use `--upload --privacy unlisted --post-comment` on that command to continue through upload and the first comment. Without `--upload`, the watcher stops after packaging. A prior upload receipt prevents duplicate uploads.

1. Open `runs/my_run/pending_prompts.md`. Attach `assets/character_sheet.png` in a fresh chat for each prompt. Save each full-size result in `runs/my_run/inbox/` using the listed stem. PNG, JPG, JPEG and WebP are accepted. Leave each grid intact.
2. Scene 1 and the text-free 16:9 `thumbnail_raw` are individual jobs. Both `auto` and `2x2` group unfinished scenes in fours, in reading order. Only assigned panels are imported. Use `1x1` to request individual images. Existing approved scenes are preserved.
3. A failed scene gets its own corrective prompt. Supply the requested retry filename or a newly delivered `scene_XX.png`. Thumbnail corrections use `thumbnail_retry`. The watcher checks files have stopped changing and decode successfully before continuing.
4. For manual checkpoints omit `--watch-inbox` and rerun each stage with the same run ID as files arrive. Use `--stage package --dry-run --image-provider batch_drop` to prepare thumbnail metadata before rendering.

## Providers

- `auto` resumes pending manual jobs. New jobs use `gemini_api` when configured, then `batch_drop` on quota exhaustion or missing credentials.
- `batch_drop` ingests local files. Text metadata and Vision QC still use Gemini. The CLI does not automate browser sign-in.
- `gemini_api` uses the configured API. HTTP 429 or a zero image quota queues manual delivery. For Vertex AI set `GOOGLE_GENAI_USE_VERTEXAI=true`, `GOOGLE_CLOUD_PROJECT`, and `GOOGLE_CLOUD_LOCATION` and configure Application Default Credentials. Verify project billing and quotas before using it.
- `clipflow` is unavailable until the service exposes a reference-image generation contract.

The environment defaults are `ICIV_IMAGE_PROVIDER=auto` and `ICIV_GRID_MODE=auto`.
