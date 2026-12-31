# CurioAxiom ICIV — Zero-Manual Codex Autopilot Runbook

When told **"Run `iciv/CODEX_AUTOPILOT_RUNBOOK.md` for CurioAxiom"**, execute the exact sequence below end-to-end inside `E:\youtube-autopilot`.

> **Safety defaults:** Upload privacy defaults to `public` (override with `-Privacy unlisted` or `-Privacy private` for manual tests). Never touch `src/autopilot/` or commit secrets.

---

## Step 1 — Prep Analytics, Idea, Storyboard & Image Queue
Run the launcher script:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/run_curioaxiom_iciv.ps1 -Privacy public -Format shorts -ImageProvider batch_drop
```
*(Swap `-Privacy public` or `-Format long` only if the user asked for it.)*

This command automatically:
1. Refreshes `state/curioaxiom/learning.json` (`--sync-analytics`) and updates `learning_context`.
2. Runs **Stage 1** (`idea.json`) biased toward CurioAxiom's proven top performers & away from underperformers.
3. Runs **Stage 2** (`storyboard.json`) with proven 2-second hook phrasing patterns.
4. Queues **Scene 1**, all **2×2 grids**, and **Stage 5 `thumbnail_raw.png`** into `runs/<run_id>/pending_prompts.md`.
5. Prints and writes **`runs/<run_id>/autopilot_handover.json`**.

Capture `run_id`, `reference_image` (`assets/character_sheet.png`), `inbox_dir`, and the `jobs` array from `autopilot_handover.json`.

---

## Step 2 — Generate Every Required Image in Gemini Web (Computer Use)
For **each** object in `autopilot_handover.json -> jobs`:
1. Open a **fresh chat** in the user's regular signed-in Gemini Web browser (e.g. `gemini.google.com`).
2. Attach `reference_image` (`E:\youtube-autopilot\assets\character_sheet.png`).
3. Paste `job.prompt` verbatim and generate the image.
4. Download the **full-resolution** generated image (leave 2×2 grids completely intact — do NOT crop manually).
5. Save/move it to the exact path: `runs/<run_id>/inbox/<job.filename>` (PNG, JPG, JPEG, or WebP accepted).

Confirm every expected file exists and is non-empty before moving on.

---

## Step 3 — Resume Through QC, 2.5D Video Render, Packaging & Upload
Run:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/run_curioaxiom_iciv.ps1 -ResumeRunId <run_id> -Format shorts -Privacy public -ImageProvider batch_drop -PostComment
```

### Handling Automatic QC Retries
If `Stage 3b` Vision QC (`runs/<run_id>/qc_report.json`) or thumbnail QC scores `< 7`:
1. The watcher/pipeline appends corrective retry prompts (`scene_XX_retry_*.png` or `thumbnail_retry.png`) into `runs/<run_id>/pending_prompts.md`.
2. Generate each retry prompt in a **fresh** Gemini Web chat with `assets/character_sheet.png` attached.
3. Save each retry image into `runs/<run_id>/inbox/<retry_filename>`.
4. The pipeline automatically imports it, re-scores QC, renders `runs/<run_id>/final.mp4` (`-14 LUFS`, Whisper-synced captions, 2.5D camera motion), composites `thumbnail_16x9.jpg` (`< 1.8 MB`), and uploads to YouTube.

---

## Step 4 — Verify & Report
Read and summarize:
- `runs/<run_id>/idea.json` (topic + score + `learning_context` used)
- `runs/<run_id>/qc_report.json` (per-scene Vision QC scores + retries)
- `runs/<run_id>/render_manifest.json` (duration, resolution, `loudness_lufs` vs `-14.0 LUFS`)
- `runs/<run_id>/packaging.json` (selected title ≤ 55 chars, hook text, thumbnail QC score)
- `runs/<run_id>/upload_receipt.json` (`video_url`, `privacy_status`, `thumbnail_applied`, `comment_posted`, `synced_histories`)
