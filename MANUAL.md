# srw Manual

**SMPL RAWcooked Workflow** — Stanford Media Preservation Lab

Version 1.7.0 · December 2026

---

## Overview

`srw` batch-processes folders of DPX image sequences (with optional WAV audio) into lossless FFv1/Matroska (MKV) files for long-term preservation in an OAIS digital repository. Each sequence is run through a Step 0 pre-flight check followed by ten numbered steps, every step is logged with a resumable success marker, and the tool can be safely re-run after any failure or interruption. `--start-step`/`--end-step` can also target a specific range on demand — see [Running a specific step range](#running-a-specific-step-range-start-step--end-step).

---

## Directory structure

```
project-directory/
├── Source/
│   └── sequence_name/
│       ├── sequence_name_00001_pm.dpx
│       ├── sequence_name_00001_pm.dpx.md5    # Sidecar checksums (relocated after verification, step 2)
│       ├── ...
│       └── sequence_name_pm.wav              # Optional audio
├── Documents/
│   ├── sequence_name.xml                     # Required: custom Matroska metadata tags
│   ├── sequence_name_process.log             # Generated: timestamped workflow log
│   ├── sequence_name_inventory.csv           # Generated: file inventory
│   └── sequence_name_source_md5_sidecars/    # Generated: original sidecar .md5s, relocated (not deleted) in step 2
└── MediaConch/
    ├── DPX_SMPTE-CORE.xml                    # Required: DPX validation policy
    └── WAV_policy.xml                        # Required: WAV validation policy
```

`srw` does not derive these paths from where its own code lives — each is a CLI flag (see below) whose default is relative to the directory you run it from, so one clone of the repo can be pointed at any batch folder or drive. `srw` is not installed as a package: each batch folder holds a small `run_srw.py` launcher (template in [`templates/run_srw.py`](templates/run_srw.py)) that runs it from the clone — see [INSTALL_UBUNTU.md](INSTALL_UBUNTU.md). `srw run` processes one such directory set; `srw batch` (see [below](#batch-mode)) launches several at once.

---

## CLI flags (`srw run`)

| Flag | Default | Purpose |
|------|---------|---------|
| `--source-dir` | `./Source` | Parent directory containing one subfolder per DPX sequence |
| `--output-dir` | *(required)* | Destination for MKV, RAWcooked log, checksum, and MP4 review files — typically an external or secondary drive |
| `--docs-dir` | `./Documents` | Per-sequence process logs, inventory CSVs, and required XML metadata |
| `--mediaconch-dir` | `./MediaConch` | Directory containing MediaConch policy XML files |
| `--dpx-policy` | `<mediaconch-dir>/DPX_SMPTE-CORE.xml` | DPX MediaConch policy path |
| `--wav-policy` | `<mediaconch-dir>/WAV_policy.xml` | WAV MediaConch policy path |
| `--attachment-size` | `5000000` (5 MB) | RAWcooked attachment size limit in bytes, passed as `-s` |
| `--mediaconch-workers` | half the CPU threads | MediaConch processes run in parallel in steps 3–4 (48 on the Xeon, 16 on the Threadripper); `1` = one at a time (see [Step 3](#step-3-mediaconch-dpx-validation)) |
| `--mediaconch-batch-size` | `1` | Files per MediaConch invocation (steps 3–4). **Keep at 1**: MediaConch's multi-file results can be wrong (see [Known issues](#mediaconch-multi-file-results-can-be-wrong)) |
| `--start-step` | `1` | Skip steps before this one, treating them as already complete (see [below](#running-a-specific-step-range-start-step--end-step)) |
| `--end-step` | `10` | Stop after this step instead of continuing to the end (see [below](#running-a-specific-step-range-start-step--end-step)) |
| `--skip-preflight` | *(off)* | Skip the Step 0 pre-flight check |
| `--gpu` | *(off)* | Step 6 encodes on the GPU (RAWcooked `-c:v ffv1_vulkan`) instead of the CPU — see [GPU encoding](#gpu-encoding---gpu) |
| `--disk-space-margin` | *(estimated)* | Required free space on `--output-dir` as a multiple of total source size — overrides the default estimate if set (see [Disk space check](#disk-space-check---disk-space-margin)) |

`--output-dir` is the flag that typically changes between runs/deployments — point it at whichever drive is receiving that batch's output.

---

## Step 0: Pre-flight Check

Runs before Step 1 (unless `--skip-preflight` is set) and reports on sequence composition without modifying anything:

- **DPX frame count** and a **best-effort frame-numbering gap scan** — takes the last run of digits in each `.dpx` filename as its frame number and reports any integers missing from the min–max range. This is a heuristic (it assumes the frame number is the last numeric run in the filename) and is logged as a warning only; it doesn't halt the run.
- **Audio presence (Y/N)** — whether any `.wav` files exist in the source folder, and how many.
- **Disk space on `--output-dir`** — **halts the run** if there isn't enough free space. See [Disk space check](#disk-space-check---disk-space-margin) below.
- **Sidecar `.md5` coverage** — counts source files missing a sidecar checksum and logs a warning if any are found. This is informational only; Step 2 still halts with full per-file detail if a sidecar is actually missing when it runs.
- **Metadata XML presence** (`{docs-dir}/{sequence_name}.xml`) — **halts the run** if missing. This file isn't otherwise required until Step 7, by which point Step 6's RAWcooked transcode (often the most time-consuming step) has already completed; checking for it here surfaces the problem before that time is spent.
- **MediaConch policy file presence** (`--dpx-policy`, and `--wav-policy` if audio was detected) — **halts the run** if the configured policy path doesn't exist. Previously this only surfaced as a `mediaconch` invocation failing against a nonexistent path in Steps 3/4.

Pre-flight failures return the same halt-and-resume behavior as any other step: fix the issue and re-run.

### Disk space check (`--disk-space-margin`)

Before any processing starts, `srw` checks free space on the filesystem containing `--output-dir` against the sequence's total source (DPX+WAV) size. FFv1 lossless compression isn't predictable upfront from a fixed ratio — a clean B&W scan can end up well under 50% of its DPX size, while a grainy color negative might barely compress at all — so instead of assuming one number for all content, `srw` **estimates the required margin from this deployment's own history**:

- It looks at every sequence in the same `--docs-dir` that fully completed (reached Step 10), reads the source size it recorded at Step 1 and the actual finished `.mkv` size, and computes the ratio actually achieved.
- It uses the **worst** (least-compressed) ratio seen so far, plus a small safety pad (5%), as the required-space multiplier for the sequence about to run.
- If there's no completed sequence yet in this `--docs-dir` — a fresh deployment, or the very first reel — it falls back to an assumed ~1:1 ratio (a 10% pad on top of the full source size) as a conservative starting point, since there's no real data yet to estimate from.

In practice this means the check gets *less* conservative over time as it learns your actual footage's compression behavior, rather than staying pinned to a one-size-fits-all guess: after your first B&W reel finishes, later pre-flight checks in that same deployment will require space closer to the real ~40–50% ratio instead of assuming worst case. The pre-flight log line shows which basis was used, e.g.:

```
Output drive free space: 1.8 TB (need ~450.3 GB at 0.45x source size, estimated from prior sequences in this deployment)
```

Running out of disk space partway through Step 6 — often the most time-consuming step, potentially hours into an encode — is a worse failure than a false-positive halt here, so a fresh deployment's fallback errs toward flagging early rather than assuming compression it hasn't observed yet. Set `--disk-space-margin` explicitly to bypass estimation entirely and use a fixed value instead:

```bash
srw run --output-dir /media/smpl-5220r/A/MKV --disk-space-margin 0.6
```

---

## Running a specific step range (`--start-step` / `--end-step`)

By default `srw run` executes the full pre-flight-through-Step-10 workflow. `--start-step N` and `--end-step N` (both `1`–`10`, default `1` and `10`) narrow this to a specific range for two situations:

**Resuming without a process log.** The normal resume system reads `>>> SUCCESS: Step N` markers from the process log to know what's already done. If that log is unavailable — lost to a drive failure, or the job ran to a certain point on a different machine — but you're already certain earlier steps passed (e.g. you've independently confirmed the MD5s and MediaConch validation), `--start-step N` marks steps `1` through `N-1` complete without re-verifying them, so the run picks up at step `N`.

```bash
srw run --output-dir /media/smpl-5220r/A/MKV --start-step 6   # skip 1-5, start at RAWcooked transcode
```

> **Warning:** Step 2 relocates each source file's sidecar `.md5` out of the source folder before Step 6 runs (see [below](#why-sidecar-md5s-are-relocated-not-deleted)) — RAWcooked's `--all` flag embeds any stray file it finds in the source folder as an MKV attachment. Skipping Step 2 via `--start-step` does **not** perform that relocation. If you use `--start-step` to jump past Step 2, make sure the source folder is already clear of sidecars (or is fine having them embedded) before Step 6 runs.

**Running an isolated step, or a few, on their own.** `--start-step` and `--end-step` combined run just that range and stop — useful for validating a sequence against a MediaConch policy without doing anything else:

```bash
srw run --output-dir /media/smpl-5220r/A/MKV --start-step 3 --end-step 4   # MediaConch validation only
```

Only the external tools actually used within the given range are required to be on `PATH` — running steps 3–4 alone doesn't require `rawcooked`, `mkvpropedit`, `ffmpeg`, or `mediainfo` to be installed. When `--end-step` stops a run short, `srw` reports it as a successful invocation of the requested range (not a failure) — the sequence isn't marked fully processed, and a later run with a wider (or default) range picks up wherever the log's markers leave off.

---

## Skipping steps (`SKIP_STEPS`)

Skipping a workflow step is **not a normal operation**, and `srw` is deliberately built so it doesn't become one. There is no CLI flag for it. Instead, each batch folder has its own small launcher script, `run_srw.py` (template: [`templates/run_srw.py`](templates/run_srw.py)), with a `SKIP_STEPS` list at the very top. Editing that list is the only way to skip a step, so it can't happen through a typo, shell history, or a copied command — and because the launcher lives in the batch folder, a skip applies **only to runs started from that folder**, never to your other batches or terminals.

```python
# top of run_srw.py, in the batch folder
SRW_REPO = os.path.expanduser("~/srw")   # where the srw repo is cloned
SKIP_STEPS = []                          # normal operation
SKIP_STEPS = [3]                         # e.g. skip Step 3 (vendor scan fails the "Project value present" DPX check)
```

While `SKIP_STEPS` is set, `srw` prints a yellow warning at startup listing the active skips. The launcher also refuses to run `srw batch` with a skip set, because batch jobs would not receive it. When a listed step is reached, `srw`:

- prints a yellow `STEP N. <name> - SKIPPED BY USER` box on the terminal (colour is terminal-only, never written to the log)
- writes a plain-text `>>> SKIPPED BY USER: Step N` marker, with timestamp, to the process log
- treats that marker like a completion marker on later runs: a resumed run will **not** re-attempt the step, and the process summary shows the original skip timestamp

To run a skipped step later, remove its number from `SKIP_STEPS` **and** delete or rename that sequence's process log (the marker is what prevents the retry). Set `SKIP_STEPS` back to `[]` when you're done so the next run isn't affected.

> **Warning — Step 2:** skipping it leaves each source file's sidecar `.md5` in the source folder. `rawcooked --all` (Step 6) will try to embed each one as its own MKV attachment, breaking the encode. Make sure the source folder is free of stray `.md5` files before Step 6. (`--start-step` has the same caveat.)
>
> **Warning — Step 5:** the `.md5` manifest written by Step 5 is what RAWcooked embeds in the MKV. Skipping it means the MKV has no conformance manifest attached.

`SKIP_STEPS` is separate from `--start-step`/`--end-step` ([above](#running-a-specific-step-range-start-step--end-step)), which select a contiguous range; `SKIP_STEPS` can omit individual steps anywhere in the workflow.

---

## Ten-step workflow

### Step 1: Inventory Generation
Walks the source directory and writes a CSV listing all non-hidden files with path, filename, extension, and size. Per-file sizes in the CSV are always in MB; the summary line logged for the step switches from MB to GB once the sequence's total size reaches 1 GiB (e.g. `Inventory complete. Found 28114 DPX files. Total: 1025.7 GB`), since large sequences reported in MB are unreadable.
- **Output:** `{docs-dir}/{sequence_name}_inventory.csv`

### Step 2: Checksum Verification
Verifies each source file against its sidecar `.md5` checksum file. Halts immediately on mismatch. Once verified, each sidecar is *relocated* (not deleted) to `{docs-dir}/{sequence_name}_source_md5_sidecars/`, preserving the source folder's relative layout — see [Why sidecar MD5s are relocated, not deleted](#why-sidecar-md5s-are-relocated-not-deleted) below. If interrupted partway through, re-running this step skips files whose sidecar has already been relocated rather than reporting them as missing.
- **Output:** `{docs-dir}/{sequence_name}_source_md5_sidecars/` (relocated originals)

### Step 3: MediaConch DPX Validation
Validates every `.dpx` file against the DPX policy. Checks format, magic number, bit depth, endianness, compression, color space, and the SMPTE ST 268 header fields (see [DPX policy](#dpx-policy) for exactly what the lab policy covers). Halts on first invalid file (in original sorted order) and logs its full policy output.

Each file is validated by its own `mediaconch` call (`--mediaconch-batch-size 1`), with many calls running at once (`--mediaconch-workers`, default half the machine's CPU threads). MediaConch spends about 0.5 s per DPX frame mostly waiting, with almost no CPU or disk activity, so a single process takes about 1 h 45 min for 12,000 frames on any machine; parallel processes overlap that waiting. Results are still handled strictly in the original file order, so the first invalid file reported is the same one a sequential run would find. When it is found, queued calls are cancelled, that file is re-run on its own to log MediaConch's full policy detail, and the step halts.

One file per call is also the safe choice for correctness: with several files in one call, MediaConch can give some files the wrong result, depending on the policy. See [MediaConch multi-file results](#mediaconch-multi-file-results-can-be-wrong).

A progress line is logged every 250 files, for example `Progress: 1,250 of 12,183 files (10.3%), 22.4 files/s, about 8 min remaining`.

**Measured speed.** The same reel, 12,183 frames of 3824×2560 10-bit DPX, on both workstations, December 2026 (cold file cache except where noted):

| Machine | `--mediaconch-workers` | Files/s | Step 3 time |
|---|---|---|---|
| Xeon (96 threads, 4-drive RAID 0 staging) | v1.6.1 (2000 files per call, one process) | 1.9 | 1 h 47 min |
| | 16 | 19.6 | 10 min 20 s (file cache partly warm) |
| | 32 | 36.4 | 5 min 35 s |
| | 48 (default) | 51.0 | 4 min 00 s |
| Threadripper (32 threads, NVMe RAID) | v1.6.1 | about 1.9 | about 1 h 46 min |
| | 16 (default) | 15.6 | about 13 min |
| | 32 | 22.3 | about 9 min |

On the Xeon, speed rises almost in step with the number of workers; CPU use stayed around 20–30% per thread at 48 workers, and memory use didn't change. The Threadripper gains less above its default, because 32 workers fill all 32 of its threads and each `mediaconch` call needs a little CPU to start. MediaConch reads only each frame's header (about 2.5 MB/s of disk reads in total), so storage speed hardly matters for this step.

**Choosing `--mediaconch-workers`.** The default, half the CPU threads, gives 48 on the Xeon and 16 on the Threadripper; use the flag to override it. Each `mediaconch` process is mostly waiting, so more workers cost little, but the extra time saved is small: on a 12,000-frame reel, 32 → 48 saved about 1½ minutes on the Xeon, and 16 → 32 about 4 minutes on the Threadripper. Half the threads leaves the rest of the CPU free for other work running at the same time, such as a CPU encode in another batch; when nothing else is running, all the threads (`--mediaconch-workers 32` on the Threadripper) is a little faster.

**When several batches run at once, lower it per batch.** Every `srw run` has its own pool of workers, so three batches validating at the same time on the Xeon would run 3 × 48 = 144 `mediaconch` processes. In `srw batch`, set `mediaconch_workers` on each `[[batch]]` entry (for example `mediaconch_workers = 16` for three batches); for separate terminals, pass `--mediaconch-workers 16` to each `run_srw.py run`. Roughly, divide the default by the number of batches you run together.

### Step 4: MediaConch WAV Validation
Validates any `.wav` files against the WAV policy (same mechanism as step 3, though it rarely matters here since sequences typically have only one or a few WAV files). If no WAV files are found, logs "No .wav files found (picture only)" and marks the step complete. Halts on invalid audio.

### Step 5: Manifest Generation
Creates an MD5 checksum manifest of all source files. **Critically, this is written into the source DPX folder** (not `--docs-dir`), named after the expected MKV output (e.g., `sequence_name.md5`). This placement causes RAWcooked to embed it natively as an attachment during encoding via `--all`.
- **Output:** `{source-dir}/{sequence_name}/{sequence_name}.md5`

### Step 6: RAWcooked Transcode
Encodes the DPX sequence (and WAV if present) to FFv1/MKV. After encoding, RAWcooked performs an automatic reversibility check.

```bash
rawcooked -y --all -s {attachment-size} --log-name '{rc_log_path}' '{source_folder_path}' -o '{mkv_path}'
```

The tool tracks three phases in the log: DPX File Analysis, Lossless Encoding, and Reversibility Check. Once RAWcooked finishes, `srw` prepends a short identifying header to the top of the `.log` file itself:

```
============================================================
Stanford Media Preservation Lab
RAWcooked processing completed 26/07/15, 03:45 PM
============================================================

<RAWcooked's own log output follows>
```

This only happens the first time Step 6 actually completes — re-running an already-completed sequence (resume, or a later re-scan for bypassed prompts) doesn't prepend the header again. After completion, `srw` also scans the RAWcooked log for warnings about bypassed prompts or reversibility failures.
- **Output:** `{output-dir}/{sequence_name}.mkv`, `{output-dir}/{sequence_name}.log`

#### GPU encoding (`--gpu`)

With `--gpu`, Step 6 adds `-c:v ffv1_vulkan`, so RAWcooked encodes with FFmpeg's Vulkan FFV1 encoder on the GPU:

```bash
rawcooked -y --all -c:v ffv1_vulkan -s {attachment-size} --log-name '{rc_log_path}' '{source_folder_path}' -o '{mkv_path}'
```

Step 8's review derivative also moves to the GPU (see [Step 8](#step-8-generate-review-derivative)). Nothing else in the workflow changes. `--all` still runs the full reversibility check, and RAWcooked picks the check's decoders itself (its default after a GPU encode: the CPU and GPU decoding frames in parallel). `srw` deliberately does not pass `--decoder`; that default is the combination tested on the lab's Threadripper. If the GPU decoder fails on a frame, RAWcooked re-decodes that frame on the CPU and stops using the failing decoder (confirmed on a RAWcooked 26.11 snapshot in Dec 2026), so a GPU problem shows up as a slower check or a failed Step 6, never as a bad MKV that passes.

The output MKV is the same lossless FFV1 as a CPU encode, so a GPU-encoded file decodes and verifies on any machine, GPU or not.

**Requirements** (setup in [INSTALL_UBUNTU.md](INSTALL_UBUNTU.md#optional-gpu-encoding---gpu)):
- MediaArea's `ffmpeg-ma` **9.1 or later**. RAWcooked finds it on its own and uses its libraries for GPU decoding. `ffmpeg-ma` 9.0.1 produced bad reversibility checks after GPU encodes on the Threadripper (RTX 3080 Ti); 9.1 fixed it.
- A working Vulkan driver (NVIDIA's proprietary driver, or Mesa for AMD/Intel).
- A RAWcooked license with **Hardware acceleration: Yes** (`rawcooked --show-license`). On macOS with Apple silicon, GPU use doesn't need the license option.

`srw` checks that `ffmpeg-ma` is on `PATH` at startup (only when the step range includes Step 6), prints the encoder in the run banner, and logs the encoder and the `ffmpeg-ma` version in Step 0 and before Step 6. It does not check the version number itself; the reversibility check is the safety net.

**Measured on the Threadripper (RTX 3080 Ti, RAWcooked 26.11, `ffmpeg-ma` 9.1), 3824×2560 RGB 10-bit DPX, 10,868 frames:** encode 1.49x realtime, reversibility check 1.68x, against roughly 0.5x for a CPU-only encode on the same machine. At these speeds storage becomes the limit: source and output were on the same local NVMe RAID. Stage deliveries on fast local storage before a `--gpu` run.

**One GPU job at a time.** A single GPU encode keeps the card around 90% busy, so several `--gpu` jobs in parallel mostly share the same GPU rather than adding throughput. Run `--gpu` batches one after another, or run extra batches without `--gpu` on the CPU alongside.

### Step 7: Embed Metadata Tags
Embeds custom Matroska tags from the XML file into the MKV using `mkvpropedit`:

```bash
mkvpropedit '{mkv_path}' --tags all:'{custom_xml}'
```
- **Requires:** `{docs-dir}/{sequence_name}.xml`

### Step 8: Generate Review Derivative
Creates a 720p H.264/MP4 proxy for visual QC, made from the finished MKV:

```bash
ffmpeg -i '{mkv_path}' -crf 18 -vf 'scale=-2:720' -pix_fmt yuv420p -c:a aac -b:a 320k '{mp4_out}'
```

Audio is AAC at 320 kb/s (since v1.6.1, previously FFmpeg's 128 kb/s default) so damaged optical soundtracks, with their whine and whistle artifacts, survive well enough to judge.

With `--gpu`, Step 8 runs on the GPU instead, with MediaArea's `ffmpeg-ma` (Vulkan FFV1 decode, H.264 encode with `h264_vulkan`):

```bash
ffmpeg-ma -init_hw_device vulkan=vk -filter_hw_device vk -hwaccel vulkan -hwaccel_device vk -i '{mkv_path}' \
  -vf 'scale=-2:720,format=nv12,hwupload' \
  -c:v h264_vulkan -rc_mode cqp -qp 20 -tune hq -usage transcode -profile high \
  -c:a aac -b:a 320k '{mp4_out}'
```

What limited this step was decoding the full-resolution FFV1 MKV, not the 720p encode: Ubuntu's FFmpeg 6.1 decodes 3824×2560 10-bit FFV1 at about 0.5x realtime on the Threadripper, while Vulkan decoding runs at about 2.6x. On an 8.5-minute 4K sequence that took Step 8 from 17 minutes to roughly 3.5. QP 20 looked the same as x264 CRF 18 for QC, at about twice the bitrate (around 18 Mb/s instead of 10).
- **Output:** `{output-dir}/{sequence_name}_rawcooked_review.mp4`

### Step 9: MediaInfo Technical Metadata
Runs `mediainfo -f -i` against the finished MKV and writes the full technical metadata dump to a text file in `--docs-dir`, for QC review and database ingest. The same output is also appended to the process log.

```bash
mediainfo -f -i '{mkv_path}'
```
- **Output:** `{docs-dir}/{sequence_name}_mediainfo.txt`

### Step 10: Final Deliverable Hashes
Generates MD5 checksums for both the MKV and the RAWcooked log file.
- **Output:** `{output-dir}/{sequence_name}.mkv.md5`, `{output-dir}/{sequence_name}.log.md5`

---

## Process log

Each sequence produces a detailed timestamped log at `{docs-dir}/{sequence_name}_process.log`:

- Every step writes a `>>> SUCCESS: Step N completed successfully.` marker (used by the resume system)
- Each step is separated by a blank line for readability
- A process summary block is written between steps 9 and 10, showing each step's name with its **original** completion timestamp (not the current time)
- On resumed runs, skipped steps pull their original timestamps from the log
- If the tool is re-run after a failure, a `SCRIPT RESUMED` header is appended
- A step bypassed via [`SKIP_STEPS`](#skipping-steps-skip_steps) writes a `>>> SKIPPED BY USER: Step N` marker instead, which the resume system also honors
- The log's header banner records the `srw` version and release date (v1.7.0, December 2026)

### Example process summary block

```
[2026-04-13 12:23:00]
============================================================
[2026-04-13 12:23:00]  PROCESS SUMMARY
[2026-04-13 12:23:00] ============================================================
[2026-04-13 11:54:14]  STEP: 1. INVENTORY GENERATION - completed successfully
[2026-04-13 11:54:42]  STEP: 2. CHECKSUM VERIFICATION - completed successfully
[2026-04-13 11:58:20]  STEP: 3. MEDIACONCH DPX VALIDATION - completed successfully
[2026-04-13 11:58:21]  STEP: 4. MEDIACONCH WAV VALIDATION - completed successfully
[2026-04-13 12:14:14]  STEP: 5. MANIFEST GENERATION (.md5) - completed successfully
[2026-04-13 12:15:03]  STEP: 6. RAWCOOKED TRANSCODE - completed successfully
[2026-04-13 12:20:18]  STEP: 7. EMBED METADATA TAGS - completed successfully
[2026-04-13 12:22:50]  STEP: 8. GENERATE REVIEW DERIVATIVE - completed successfully
[2026-04-13 12:22:58]  STEP: 9. MEDIAINFO TECHNICAL METADATA - completed successfully
[2026-04-13 12:23:00] ** All processes completed successfully **
[2026-04-13 12:23:00] ** Starting md5 checksum generation **
[2026-04-13 12:23:00] ============================================================
```

---

## Resume system

`srw` is fully resumable. If any step fails or the process is interrupted:

1. Re-run `srw` with the same flags
2. It reads the process log for `>>> SUCCESS: Step N` markers
3. Completed steps (and steps marked `>>> SKIPPED BY USER` via [`SKIP_STEPS`](#skipping-steps-skip_steps)) are skipped; processing resumes from the failure point

Batch processing itself is sequential: `srw` halts at the first sequence that errors rather than continuing on to the next one, so a single bad sequence doesn't leave later ones silently unprocessed. Re-running after fixing the issue picks up where it left off.

---

## MediaConch policies

`--mediaconch-dir` must contain the two policy files referenced by `--dpx-policy`/`--wav-policy` (`DPX_SMPTE-CORE.xml` and `WAV_policy.xml` by default). The repo's `MediaConch/` directory holds SMPL's reference copies of both. They are lab-specific: another deployment should replace or adapt them (for example by exporting a policy from the MediaConch GUI) and commit its own versions to its `MediaConch/` directory.

MediaConch validates file *contents*, not extensions — a JPEG renamed with a `.dpx` extension fails validation with detailed policy output logged. Files missing from the source directory simply don't appear in the validation log (glob won't find what isn't there) — the Step 0 pre-flight check's best-effort frame-numbering gap scan (see [above](#step-0-pre-flight-check)) is a separate, earlier check for exactly this.

WAV validation is optional by design: many film scans are picture-only. If no `.wav` files are present, step 4 logs "No .wav files found (picture only)" and marks the step complete.

### DPX policy

`MediaConch/DPX_SMPTE-CORE.xml` is the lab's DPX conformance policy. **Current version: v1.1 (hero), 2026-10-06** (git tag `policy-v1.1`). The version and date are recorded in the policy's `<description>` element. The filename itself never carries the version, because `srw` looks for `DPX_SMPTE-CORE.xml` by name.

**What it checks.** Every rule is a pass/fail check, and one failed rule fails the frame. Rules fall into two groups:

- **SMPTE ST 268 core fields (required by the DPX standard):** magic number (`SDPX` or `XPDS`, which also fixes the byte order), offset to image data, version number of header format (V1.0 or V2.0), total image file size, image orientation, number of image elements (greater than 0), pixels per line and lines per image element (both greater than 0), data sign (unsigned), descriptor, transfer characteristic, colorimetric specification, bit depth, packing, encoding, and offset to data.
- **Enhanced SMPL checks (beyond the standard):**
  - Metadata that the FADGI 2019 DPX embedded-metadata guideline strongly recommends (file name, creator, project name) or recommends (input device name, input device serial number, frame position in sequence, sequence length).
  - Other SMPL preservation requirements: frame rate present, border validity set to a valid value, description of image element present, file is DPX with a `.dpx` extension, width at least 2048 and height at least 1280 or 1536, uncompressed (raw, lossless), square pixels (aspect ratio 1.000), no alpha channel, a file creation date, and only these bit depth / descriptor / byte order combinations: 8-, 10-, 12- and 16-bit RGB, and 10-, 12- and 16-bit luma.

**Not checked on purpose:** the formatting of date fields (FADGI recommends ISO 8601, but SMPTE ST 268 does not require it), the copyright field, and the source image date.

**Limits to know about.**
- Several rules (file name, creator, project name, input device fields, frame position, sequence length) test only that the field is *present and non-empty*, not that its contents are sensible. A field that holds garbled text still passes.
- A field whose first byte is a null reads as empty, so such a frame fails the "present" rule for that field.
- The "Frame rate of original" rule cannot match as written. The "Frame rate present" group still passes through the other two rules in the group.

**Version history.**
- **v1.0** — the lab's original policy, with these fixes: corrected the ABGR typo, corrected the "unsigned (0)" label on the data sign rule, and recorded the version and date in the description.
- **v1.1 (hero)** — added checks for SMPTE core fields 2 (offset to image data: present) and 18 (number of image elements: present and greater than 0).

**Checking a whole sequence by hand.** `srw` stops at the first invalid frame, so it does not show how many frames fail or which rules they fail. To see that, run MediaConch directly from inside the sequence folder and save the report:

```bash
R=$(mktemp -d)
find . -maxdepth 1 -iname '*.dpx' -print0 | sort -z | R="$R" \
  xargs -0 -r -n 1 -P 16 sh -c 'HOME=$(mktemp -d); mediaconch -p /path/to/MediaConch/DPX_SMPTE-CORE.xml -fs "$1" > "$R/${1##*/}.txt"; rm -rf "$HOME"' _
find "$R" -name '*.txt' | sort | xargs cat > report.txt; rm -rf "$R"
grep -c '^pass!' report.txt; grep '^fail!' report.txt
grep -- '--   \[fail:' report.txt | sort | uniq -c
```

`-n 1` (one file per `mediaconch` call) matters: with several files per call, MediaConch can report the wrong result for some files (see [Known issues](#mediaconch-multi-file-results-can-be-wrong)). `-P 16` runs 16 calls at once, and the temporary `HOME` keeps MediaConch from reusing cached results. Each call writes its result to its own small file, which are then joined in frame order: writing all 16 calls straight into one file can interleave their output (in testing, a passing frame's line landed in the middle of a failing frame's multi-line report and was lost). Each frame gets a `pass!` or `fail!` line; failing frames are followed by the rules they fail, which the last command counts. The terminal stays silent while it runs; `ls "$R" | wc -l` in a second terminal shows how many frames are done.

**Testing validation with planted failures.** `tools/mediaconch_failure_test.py` checks that Step 3 and the by-hand command really catch bad frames. `make` copies a reel (with `cp --reflink`, which on an XFS volume such as the Xeon's `/mnt/staging` is instant and takes no extra space), damages randomly chosen frames in ways the lab policy must reject, and writes an answer key; `check` then confirms that srw halted at the first damaged frame with the right reason, and that the by-hand report lists exactly the damaged frames. `make` prints the commands to run in between.

```bash
python3 ~/srw/tools/mediaconch_failure_test.py make --source /mnt/staging/RAWcooked_1/batch_1/Source/ys057gz3885_pm --dest /mnt/staging/mc_failtest
```

The seven kinds of damage (blank Project or Creator field, image orientation 2, signed data, 8-bit depth, bad border validity, and a PNG renamed `.dpx`) were each confirmed to fail the lab policy. Two kinds the lab policy does **not** catch, so they aren't planted: a frame cut down to its header (Step 2's checksums catch that) and a frame position field set to the DPX "undefined" value (all 0xFF bytes), which MediaInfo still reports as present.

---

## Key design decisions

### Why the MD5 manifest goes in the source folder (step 5)
So that `rawcooked --all` picks it up and embeds it natively as a Matroska attachment — this is the correct way to include the manifest inside the MKV, with RAWcooked handling the attachment itself.

### Why there is no post-encode attachment step
An earlier design embedded the RAWcooked `.log` and `.md5` manifest into the MKV after encoding via `mkvpropedit --add-attachment`. This was removed for two reasons:

1. **It broke RAWcooked reversibility.** Adding attachments via `mkvpropedit` after the encode places them before the reversibility data in the attachment block. RAWcooked expects its reversibility data to be in the **last** attachment position — once other attachments are appended after it, `rawcooked --all` on the MKV returns "No reversibility data found."
2. **Archival clarity.** A human-readable `.log` file visible as a sidecar is more accessible over a multi-decade horizon than something embedded in the container — no specialized tooling is needed to confirm RAWcooked was used.

This RAWcooked attachment-position dependency has been reported to MediaArea via GitHub.

### Why the RAWcooked log goes to `--output-dir`
The `.log` file is generated by RAWcooked during encoding (`--log-name`), so it doesn't exist until the encode completes — it can't be pre-placed in the source directory for native embedding. It's output as a sidecar alongside the MKV, and its MD5 checksum is generated in step 9.

### The `--attachment-size` flag
RAWcooked's own default attachment size limit is 1 MB. The MD5 manifest for a long DPX sequence can exceed this — roughly 65 bytes per line, so a 44,420-frame sequence produces a manifest of ~2.6 MB. `srw` defaults `--attachment-size` to 5,000,000 (5 MB), accommodating sequences up to roughly 77,000 frames; raise it further for longer sequences.

### Why sidecar MD5s are relocated, not deleted
An earlier version deleted each source file's sidecar `.md5` immediately after step 2 verified it. That deletion was actually necessary for something else: `rawcooked --all` in step 6 embeds *any* stray files it finds in the source folder as MKV attachments (the same mechanism that embeds step 5's manifest) — if the original per-file sidecars were still present, RAWcooked would try to embed each one individually, potentially hundreds of thousands of tiny attachments, likely breaking the "reversibility data must be the last attachment" constraint (see [below](#rawcooked-reversibility-data-must-be-the-last-attachment)).

But deleting them outright also throws away the only baseline for re-verifying the original transfer's integrity later — if the tool is interrupted or halted anywhere in steps 3-9 and re-run from scratch, or if someone wants to confirm months later that the DPX files haven't silently changed since ingest, there's nothing left to check against. So step 2 now *relocates* each sidecar out of the source folder (satisfying RAWcooked's constraint) into `{docs-dir}/{sequence_name}_source_md5_sidecars/` instead of deleting it, and keeps it there permanently — the storage cost is negligible (tens of bytes per file) next to the actual DPX/MKV data.

### Why MediaConch validation runs one file per call, in parallel
An early version ran `mediaconch` once per DPX file through a `HOME=$(mktemp -d) mediaconch ...` shell string: a bash shell and a `mktemp` process for every file, and a temporary directory that was never cleaned up. v1.2.0 replaced that with batches of 2000 files per call, read through MediaConch's CSV output (`-fc`).

v1.7.0 goes back to one file per call, for two reasons found while measuring Step 3:

1. **Correctness.** MediaConch's multi-file output can give some files the wrong overall outcome, depending on the policy (see [Known issues](#mediaconch-multi-file-results-can-be-wrong)). The lab DPX policy wasn't affected in testing, but one file per call doesn't depend on that.
2. **Speed.** Each file costs MediaConch about 0.5 s, almost all of it waiting rather than working (16 frames: 8.3 s elapsed, 0.3 s of CPU). Batching saved only process start-up time, about 0.2 s per file. Running single-file calls in parallel overlaps the waiting: on the Xeon, Step 3 for a 12,183-frame reel went from 1 h 47 min to 4 min with 48 workers (see [Step 3](#step-3-mediaconch-dpx-validation)).

The shell-free design from v1.2.0 stays: each call gets its own temporary `HOME` (so MediaConch doesn't reuse cached results, and concurrent jobs don't collide), created and removed in Python. Calls run from a thread pool with a bounded queue, and results are consumed in file order, so the halt-at-first-invalid-file behavior and the logged policy detail are the same as before.

---

## Known issues and investigations

### RAWcooked segfault on some AMD platforms (return code -11)

**Symptom:** RAWcooked can crash with return code -11 (SIGSEGV) during the reversibility check phase, both during encoding and during reversal. Observed occurring immediately at the start of the reversibility check (`Time=00:00:00`, 0%), after the encode itself completes successfully. Passes on retry.

**Investigation notes from an AMD Threadripper Pro 3955WX / Zen 2 system:**
- Thermals, ECC errors, and BIOS/memory settings were ruled out
- Peak RAM per RAWcooked job was well under available memory — memory pressure ruled out
- Valgrind showed zero memory errors but repeated large-region `mmap`/`munmap` cycles during the reversibility check, once per frame — the segfault did not reproduce under Valgrind, which serializes memory operations and may mask a race condition
- Not observed on a comparable Intel Xeon system running the same workload

**Current hypothesis:** a race condition or memory-mapping behavior in RAWcooked's reversibility check that manifests on some platforms but not others.

**Practical workaround:** `srw`'s resume system handles intermittent failures automatically — just re-run. If a given machine reproduces this reliably, prefer a different machine for reversal-heavy work until upstream resolves it.

**Update (Nov 2026):** not reproduced on the Threadripper with RAWcooked 26.11, which rewrote file reading, hashing and decoding. Full-length `--all` runs, CPU and `--gpu`, have passed there since.

### MediaConch multi-file results can be wrong

**Symptom:** when one `mediaconch` call checks several files (`mediaconch -p policy -fc f1 f2 ...`, and the same with `-ft` or `-fs`), some files can get the wrong overall outcome, in either direction. With MediaConch 23.07 (Ubuntu 24.04's `mediaconch` package), synthetic 3824×2560 DPX frames and small test policies:

- a policy of only "Format is DPX" (or only a width rule): a bad frame checked after a good one was reported as **passing**;
- the same policy plus "Project value present": a good frame checked with a bad one was reported as **failing**.

Each file checked on its own was always reported correctly.

**With the lab DPX policy:** batched results matched single-file results in every case tried: seven kinds of header damage, a PNG renamed `.dpx`, and a frame failing only the width check, over repeated runs. So `srw` v1.2.0–v1.6.1, which validated 2000 files per call with this policy, very likely gave correct results in practice.

**Status:** the cause isn't known, so it could surface after a policy change. v1.7.0 validates one file per call, which is always correct and, run in parallel, much faster. Setting `--mediaconch-batch-size` above 1 logs a warning. Not yet reported to MediaArea; worth checking against newer MediaConch releases.

### Step 3 progress output (resolved in v1.7.0)

Before v1.7.0, results were logged only after each 2000-file batch returned, so Step 3 could show nothing for about 17 minutes at a time. It now logs a progress line every 250 files, with the rate and an estimate of the time remaining.

### RAWcooked reversibility data must be the last attachment
See [Key design decisions](#why-there-is-no-post-encode-attachment-step) above. Confirmed by extracting and re-attaching the reversibility data in last position, which restored reversal functionality.

---

## Output files summary

For a sequence named `sequence_name`, after successful processing:

### In `--output-dir`
| File | Description |
|------|-------------|
| `sequence_name.mkv` | Lossless FFv1/Matroska with embedded reversibility data and MD5 manifest |
| `sequence_name.mkv.md5` | MD5 checksum of the MKV |
| `sequence_name.log` | RAWcooked process log (sidecar) |
| `sequence_name.log.md5` | MD5 checksum of the RAWcooked log |
| `sequence_name_rawcooked_review.mp4` | H.264 proxy (720p, CRF 18) |

### In `--docs-dir`
| File | Description |
|------|-------------|
| `sequence_name_process.log` | Timestamped srw workflow log |
| `sequence_name_inventory.csv` | Source file inventory with sizes |
| `sequence_name_source_md5_sidecars/` | Original per-file sidecar `.md5`s, relocated (not deleted) here in step 2 |
| `sequence_name_mediainfo.txt` | `mediainfo -f -i` technical metadata dump, for QC/database use (step 9) |

### Embedded in MKV
| Attachment | Description |
|------------|-------------|
| Reversibility data | Enables lossless reversal back to DPX via `rawcooked --all` |
| MD5 manifest | Checksum manifest of all source DPX/WAV files |

---

## Parallel processing notes

The usual way to run jobs in parallel is one terminal per batch folder: `cd` into each batch folder and run `./run_srw.py run --output-dir …` in each. Each batch folder has its own `Documents/`, so process logs and resume state never overlap.

`srw run` processes sequences sequentially within a single invocation. For parallel processing, run separate invocations against separate `--source-dir`/`--docs-dir` pairs — see [Batch mode](#batch-mode) below for a way to launch several at once from one command. RAWcooked's reversibility check is I/O- and CPU-intensive; test how many concurrent jobs your storage and platform can sustain before scaling up — low CPU/RAM usage in `htop` doesn't rule out an I/O ceiling, since RAWcooked work is typically bottlenecked on storage throughput rather than compute. Watch `iostat -x 1` or `iotop` against the actual RAID/NVMe devices while increasing concurrency, and stop once a device's `%util` saturates or errors start appearing — an unstable platform may also show the [segfault above](#rawcooked-segfault-on-some-amd-platforms-return-code--11) under load that a single job does not.

---

## Batch mode

`srw batch` launches several `srw run` invocations in parallel from one command, for deployments where multiple DPX batches are staged at once — for example, several batch folders spread across multiple RAID volumes, each writing its own output to a separate destination drive.

### Config format

```toml
# batches.toml
[[batch]]
batch_dir = "/mnt/raid1/batch1"
output_dir = "/mnt/nvme_a/mkv"

[[batch]]
batch_dir = "/mnt/raid1/batch2"
output_dir = "/mnt/nvme_a/mkv"

[[batch]]
batch_dir = "/mnt/raid1/batch3"
output_dir = "/mnt/nvme_a/mkv"

[[batch]]
batch_dir = "/mnt/raid2/batch1"
output_dir = "/mnt/nvme_b/mkv"

[[batch]]
batch_dir = "/mnt/raid2/batch2"
output_dir = "/mnt/nvme_b/mkv"

[[batch]]
batch_dir = "/mnt/raid2/batch3"
output_dir = "/mnt/nvme_b/mkv"
```

Each `[[batch]]` entry needs at minimum `batch_dir` and `output_dir`. `source_dir`/`docs_dir`/`mediaconch_dir` default to `{batch_dir}/Source`, `{batch_dir}/Documents`, `{batch_dir}/MediaConch` — override any of them individually if a deployment's layout differs:

```toml
[[batch]]
batch_dir = "/mnt/raid1/batch1"
source_dir = "/mnt/raid1/batch1/CustomSource"   # overrides the Source/ default
output_dir = "/mnt/nvme_a/mkv"
attachment_size = 8000000                        # overrides the srw run default for this batch only
start_step = 3                                   # forwarded as --start-step to this batch's srw run
end_step = 4                                      # forwarded as --end-step
skip_preflight = true                            # forwarded as --skip-preflight
gpu = true                                       # forwarded as --gpu (GPU encode in Steps 6 and 8)
mediaconch_workers = 16                          # forwarded as --mediaconch-workers; lower it when several batches validate at once
```

With `gpu = true` on several entries, keep `--max-parallel` low: parallel GPU encodes share one card (see [GPU encoding](#gpu-encoding---gpu)).

An optional `name` sets the label used for that job's log file and console output; if omitted, it's derived from `batch_dir`'s parent and basename (e.g. `/mnt/raid1/batch1` → `raid1_batch1`) — using the basename alone would collide whenever the same `batch1`/`batch2`/`batch3` naming repeats across multiple RAID volumes, which is the expected layout here. Names must be unique across the config; a collision (e.g. two entries both resolving to the same explicit `name`) is rejected before anything launches.

### Running it

```bash
srw batch --config batches.toml
```

| Flag | Default | Purpose |
|------|---------|---------|
| `--config` | *(required)* | Path to the TOML config |
| `--log-dir` | `./srw-batch-logs` | Directory to receive each job's full `srw run` output, one `{name}.log` file per batch |
| `--max-parallel` | *(all configured batches at once)* | Cap on concurrent jobs |

There's no built-in default concurrency cap — every batch entry launches at once unless `--max-parallel` says otherwise. The real per-machine ceiling for parallel RAWcooked jobs is I/O-bound and platform-specific (see [Parallel processing notes](#parallel-processing-notes)); measure it empirically rather than assuming a number from CPU core count.

### Output and failure handling

Each job's full console output (identical to what `srw run` would print directly) is captured to `{log-dir}/{name}.log`; the orchestrator's own terminal output is just a concise per-job status line plus a final summary. If a job fails, `srw batch` reports it in the summary and exits non-zero, but does **not** stop the other jobs — each one runs to completion or failure independently. Fix the underlying issue and re-run `srw batch` with the same config: `srw run`'s own step-level resume system means already-completed steps within each job are skipped, exactly as if you'd re-run that one job by hand.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| `FATAL ERROR: mkvpropedit not installed` | `mkvtoolnix` missing | `sudo apt install mkvtoolnix` |
| `FATAL ERROR: rawcooked not installed` | `rawcooked` missing | `sudo apt install rawcooked` |
| `FATAL ERROR: mediaconch not installed` | `mediaconch` missing | `sudo apt install mediaconch` |
| `FATAL ERROR: mediainfo not installed` | `mediainfo` missing | `sudo apt install mediainfo` |
| Pre-flight: `MISSING: metadata XML not found` | No metadata XML in `--docs-dir` | Add `{docs-dir}/{sequence_name}.xml` before re-running |
| Pre-flight: `MISSING: DPX/WAV MediaConch policy not found` | Configured policy path doesn't exist | Check `--dpx-policy`/`--wav-policy` (or `--mediaconch-dir`) point at real files |
| Pre-flight: `INSUFFICIENT DISK SPACE` | Not enough free space on `--output-dir` for the source size times the (estimated or explicit) margin | Free up space, point `--output-dir` at a drive with more room, or set `--disk-space-margin` explicitly if the estimate is a false positive |
| `CRITICAL ERROR: Missing MD5 for {file}` | Sidecar `.md5` missing for a source file | Add the missing sidecar checksum before re-running |
| `[INVALID] {file}` in step 3/4 | File fails MediaConch policy | Check the logged policy output; the file's actual content (not its extension) failed a rule |
| Step 3 stops at the first invalid frame but you need to know how many frames fail, and which rules | Step 3 halts on the first invalid file by design | Run MediaConch over the whole sequence by hand; see [DPX policy](#dpx-policy) |
| Step 3 prints nothing for many minutes | Running v1.6.1 or earlier, which logs only after each 2000-file batch | Update to v1.7.0, which logs progress every 250 files. Meanwhile `pgrep -a mediaconch` confirms it is running |
| `CRITICAL: Missing '{sequence_name}.xml'` | No metadata XML in `--docs-dir` | Add `{docs-dir}/{sequence_name}.xml` before re-running (pre-flight normally catches this first) |
| Return code -11 during step 6 | See [Known issues](#known-issues-and-investigations) | Re-run; the resume system will retry step 6 |
