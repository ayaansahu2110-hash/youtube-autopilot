# CurioAxiom Flow Autopilot Runbook (Unattended `/automation` — 10:00 AM IST Slot)

**Pinned Flow Project (ZERO OS File Uploads!):**
`https://flow.google.com/project/8128e694-7d9e-49e3-bd12-1bf8ddf92310`
*(Permanent `character_sheet.png` is ALREADY uploaded inside this project's **Ingredients** Library.)*

**Settings:** **`Veo 3.1 - Lite`** · **`9:16 portrait`** · **`720p · 8s`** · **`x1`** · **`10 credits/clip`** (**50 credits/Short**) + **free `1080p` upscale (0 credits on Pro)**
**Publish Target:** Next **`10:00 AM IST`** (`04:30:00Z`, rolls to tomorrow if past `9:45 AM IST`) + deferred pinned comment posted automatically at `10:05 AM` / `10:15 AM` via `CurioAxiom-Post-Scheduled-Comment`.

---

## 0. Daily Idempotency Guard (NEVER Double-Burn Credits)
Run this first before prepping or spending Flow credits:

```powershell
.venv\Scripts\python.exe -c "import json; from datetime import datetime; from zoneinfo import ZoneInfo; from pathlib import Path; ist=ZoneInfo('Asia/Kolkata'); today=datetime.now(ist).date().isoformat(); d=json.loads(Path('state/curioaxiom/history.json').read_text(encoding='utf-8')); hits=[v.get('video_id') for v in d.get('videos',[]) if str(v.get('publish_at','')) and datetime.fromisoformat(str(v['publish_at']).replace('Z','+00:00')).astimezone(ist).date().isoformat()==today]; print('ALREADY_SCHEDULED_TODAY:' + ','.join(hits) if hits else 'SLOT_OPEN')"
```
- If output starts with `ALREADY_SCHEDULED_TODAY:`, **exit cleanly** without generating Flow clips!

---

## 1. Prep Run (Live Analytics + Stage 2 Fact Sync + 5 Flow Prompts)
```powershell
powershell -ExecutionPolicy Bypass -File scripts/run_curioaxiom_iciv.ps1 -VideoMode flow_continuous -PublishAtIST "10:00" -PostComment
```
Read `runs/<run_id>/autopilot_handover.json` → capture `run_id` and `clips[0..4].prompt`.
*(Stage 2 automatically fact-checks exact numbers/units and syncs verified corrections back into `idea.json` before Stage 5 runs.)*

---

## 2. Generate Clips 01 → 05 in Google Flow (ZERO OS File Upload Dialogs!)
> **HARD RULE:** **NEVER** click "Upload media" or trigger any OS file upload dialog. Reuse the already-uploaded `character_sheet.png` and Flow's native **`Save frame`**!

Open **`https://flow.google.com/project/8128e694-7d9e-49e3-bd12-1bf8ddf92310`** in the signed-in Chrome browser and keep the tab open for all 5 clips.

### Clip 01 — `Video → Ingredients`
1. Select **`Video → Ingredients`**, **`9:16 portrait`**, **`720p · 8s`**, **`x1`**, **`Veo 3.1 - Lite` (10 credits)**.
2. Pick the **existing `character_sheet.png`** directly from the project's **Ingredients / Uploads** panel.
3. Paste `clips[0].prompt` verbatim → **Generate** → **free `1080p` upscale (0 credits)** → **Download MP4**.
4. Record exact `Content-Length` bytes (and CDN `_upsampled` URL in case Chrome UI `fetch()` throws `net::ERR_FAILED`).

### Clips 02 → 05 — `Video → Frames` (Native Last-Frame Chaining)
Repeat sequentially inside the **exact same Flow project**:
1. Open previous clip (`clip_0N`) → click Flow's native **`Save frame` at `00:08:00`**.
2. Switch to **`Video → Frames`**, select that saved frame as the **`Start`** frame *(keep `9:16 · 720p · 8s · x1 · Veo 3.1 - Lite`)*.
3. Paste `clips[i].prompt` verbatim → **Generate** → **free `1080p` upscale (0 credits)** → **Download MP4**.
4. Record exact `Content-Length` bytes (and signed CDN `_upsampled` URL if UI fetch fails).

*(Skip generating a separate thumbnail — Stage 5 auto-extracts the sharpest hero frame from `clip_01.mp4` at 0 credits!)*

---

## 3. Copy Downloaded MP4s Into `runs/<run_id>/flow_clips/`
Match each MP4 in `C:\Users\ayaan\Downloads\` by exact byte size (or fetch from signed CDN `_upsampled` URL if CORS blocked UI download) and save as:
- `runs/<run_id>/flow_clips/clip_01.mp4` .. `clip_05.mp4`

Verify all 5 are `1080x1920`, `h264`, `aac`, `~8.0s` via `ffprobe`.

---

## 4. Stitch, Caption, Master (`-14 LUFS`), Package & Schedule for `10:00 AM IST`
```powershell
powershell -ExecutionPolicy Bypass -File scripts/run_curioaxiom_iciv.ps1 -ResumeRunId <run_id> -VideoMode flow_continuous -PublishAtIST "10:00" -PostComment
```
*(Uploads as `private` + `publishAt` = next `10:00 AM IST` / `04:30:00Z`, and queues `pinned_comment` into `state/curioaxiom/pending_comments.json` for automatic posting at `10:05 AM` / `10:15 AM IST`.)*

Verify and report:
- `runs/<run_id>/upload_receipt.json` (`video_url`, `privacy_status`, `publish_at_utc`, `thumbnail_applied`, `comment_note`)
- `runs/<run_id>/render_manifest.json` (`duration_sec`, `loudness_lufs`)
- `runs/<run_id>/packaging.json` (`selected_title`, `thumbnail_qc_score`, `thumbnail_fact_accuracy`)
- `state/curioaxiom/pending_comments.json` (deferred comment queued)
- Remaining Google Flow credits
