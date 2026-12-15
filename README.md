# srw

**SMPL RAWcooked Workflow** — v1.7.0 · December 2026

`srw` is a batch preservation transcoding tool for digitized motion picture film scans. It takes folders of DPX image sequences (with optional WAV audio) and packages them into lossless FFv1/Matroska (MKV) files for long-term preservation in an OAIS digital repository, with MD5 verification, MediaConch policy validation, embedded metadata tagging, an H.264 review derivative, and a MediaInfo technical metadata dump — all tracked through a resumable, timestamped per-sequence log. Runs on Ubuntu 24.04.

---

## Ten-step workflow

Each sequence folder under `--source-dir` is run through a Step 0 pre-flight check followed by ten numbered steps. Every step writes a `SUCCESS` marker to its process log; if the tool is interrupted or a step fails, re-running `srw` skips everything already completed and resumes from the failure point. `--start-step`/`--end-step` can also run a specific step range on demand — see below.

| Step | Name | Output |
|------|------|--------|
| 0 | Pre-flight Check | Audio Y/N, DPX frame-gap scan, sidecar `.md5` coverage (report only); halts on missing metadata XML, missing MediaConch policy, or insufficient disk space on `--output-dir` |
| 1 | Inventory Generation | `{docs-dir}/{sequence}_inventory.csv` |
| 2 | Checksum Verification | Verifies sidecar `.md5` files, relocates them out of the source folder |
| 3 | MediaConch DPX Validation | Validates every `.dpx` against your DPX policy (one file per `mediaconch` call, many in parallel, with a progress line) |
| 4 | MediaConch WAV Validation | Validates any `.wav` against your WAV policy (skipped if picture-only) |
| 5 | Manifest Generation | `{source}/{sequence}/{sequence}.md5` (embedded into the MKV by RAWcooked) |
| 6 | RAWcooked Transcode | `{output-dir}/{sequence}.mkv` + `.log` (GPU encode with `--gpu`) |
| 7 | Embed Metadata Tags | Tags MKV from `{docs-dir}/{sequence}.xml` via `mkvpropedit` |
| 8 | Generate Review Derivative | `{output-dir}/{sequence}_rawcooked_review.mp4` (GPU with `--gpu`) |
| 9 | MediaInfo Technical Metadata | `{docs-dir}/{sequence}_mediainfo.txt` (`mediainfo -f -i`, for QC/database use) |
| 10 | Final Deliverable Hashes | `.mkv.md5` and `.log.md5` |

See [MANUAL.md](MANUAL.md) for full details on each step, the resume system, `--start-step`/`--end-step`, and key design decisions.

---

## Skipping steps (`SKIP_STEPS`)

Skipping a step is not a normal operation, so there is intentionally **no CLI flag** for it. To bypass specific steps, edit the `SKIP_STEPS` list at the very top of the `run_srw.py` launcher in that batch folder (e.g. `SKIP_STEPS = [3]`) — so a skip applies only to runs started from that folder, and `srw` prints a yellow warning at startup while one is active. Each skipped step writes a `>>> SKIPPED BY USER: Step N` marker to the process log (and a yellow box on the terminal), and the resume system will not retry it unless you remove the number and delete or rename the process log. Skipping Step 2 leaves sidecar `.md5` files in the source folder (which breaks Step 6), and skipping Step 5 leaves the MKV without its conformance manifest — see [MANUAL.md](MANUAL.md#skipping-steps-skip_steps) before using it. Revert `SKIP_STEPS` to `[]` afterward.

---

## Quick start

`srw` runs straight from a clone of this repo (no pip/pipx install). Copy `templates/run_srw.py` into a batch folder (the one containing `Source/`, `Documents/`, `MediaConch/`) and run it from there. In the examples below, `srw` stands for that launcher (`./run_srw.py`) or `~/srw/bin/srw`.

```bash
cd "/media/smpl-5220r/RAID 1/RAWcooked_1/batch_1"
./run_srw.py run --output-dir /media/smpl-5220r/A/MKV
```

For several jobs at once, open one terminal per batch folder and run the same command in each.

By default `srw run` reads sequences from `./Source`, writes logs/CSVs/XML metadata to `./Documents`, and reads MediaConch policies from `./MediaConch`. Override any of these:

```bash
srw run \
  --source-dir /path/to/Source \
  --output-dir /media/smpl-5220r/A/MKV \
  --docs-dir /path/to/Documents \
  --mediaconch-dir /path/to/MediaConch \
  --attachment-size 5000000
```

See `srw run --help` for the full flag reference.

### MediaConch validation speed (`--mediaconch-workers`)

Steps 3–4 run many `mediaconch` processes at once, one file each (`--mediaconch-workers`, default half the CPU threads: 48 on the Xeon, 16 on the Threadripper). MediaConch spends about 0.5 s per DPX frame mostly waiting, so on the Xeon this took Step 3 for a 12,183-frame reel from 1 h 47 min to 4 min. When several batches run at the same time, each runs its own pool, so lower `--mediaconch-workers` (or `mediaconch_workers` in `srw batch`) for each one. One file per call is also needed for correct results: MediaConch's multi-file output reports every file's overall result as the first file's, so v1.2.0–v1.6.1 effectively checked only the first frame of each 2000-frame batch. Details: [MANUAL.md](MANUAL.md#mediaconch-multi-file-results-copy-the-first-files-outcome).

### GPU encoding (`--gpu`)

On a workstation with a supported GPU, add `--gpu` to encode Step 6 on the GPU (RAWcooked `-c:v ffv1_vulkan`) instead of the CPU, and to make Step 8's review MP4 on the GPU as well:

```bash
./run_srw.py run --output-dir /mnt/threadripper_raid/MKV --gpu
```

It needs MediaArea's `ffmpeg-ma` 9.1 or later (installed alongside the system `ffmpeg`, not replacing it) and a RAWcooked license that includes hardware acceleration. The reversibility check still runs and still has to pass. Setup and tested numbers: [INSTALL_UBUNTU.md](INSTALL_UBUNTU.md#optional-gpu-encoding---gpu) and [MANUAL.md](MANUAL.md#gpu-encoding---gpu).

---

## Batch mode — multiple source/output pairs at once

If DPX sequences are staged across several source locations at once (e.g. multiple batch folders spread across separate RAID volumes, each writing to its own destination drive), `srw batch` launches one `srw run` per batch folder in parallel from a single TOML config, instead of invoking `srw run` by hand for each one:

```bash
srw batch --config batches.toml
```

```toml
# batches.toml
[[batch]]
batch_dir = "/mnt/raid1/batch1"    # expects Source/, Documents/, MediaConch/ inside
output_dir = "/mnt/nvme_a/mkv"

[[batch]]
batch_dir = "/mnt/raid1/batch2"
output_dir = "/mnt/nvme_a/mkv"

[[batch]]
batch_dir = "/mnt/raid2/batch1"
output_dir = "/mnt/nvme_b/mkv"
```

There's no built-in concurrency cap — every configured batch launches at once by default, since the real per-machine ceiling is I/O-bound and worth measuring (`iostat`/`iotop` against the actual RAID/NVMe devices) rather than assuming. Throttle with `--max-parallel N` once you've established one. See [MANUAL.md](MANUAL.md#batch-mode) for the full config reference.

---

## Installation

No install: clone the repo and copy `templates/run_srw.py` into each batch folder. See [INSTALL_UBUNTU.md](INSTALL_UBUNTU.md).

## Documentation

See [MANUAL.md](MANUAL.md) for the full workflow reference, directory layout, resume system, and known issues.

---

## Dependencies

- Python 3.11+ (stdlib only — no third-party packages required)
- `rawcooked` — lossless DPX-to-FFv1/MKV encoding with reversibility
- `mediaconch` — policy-based validation of DPX and WAV files
- `mkvtoolnix` (`mkvpropedit`) — MKV metadata tagging
- `ffmpeg` — H.264 review derivative generation
- `mediainfo` — technical metadata dump for QC/database use
- `ffmpeg-ma` 9.1+ — only for `--gpu` (MediaArea's FFmpeg build, with Vulkan)

```bash
sudo apt install rawcooked mediaconch mkvtoolnix ffmpeg mediainfo
```

Only the tools needed by the steps in your `--start-step`/`--end-step` range are checked — e.g. `--start-step 3 --end-step 4` (MediaConch validation only) doesn't require `rawcooked` or `mediainfo` to be installed.

## Required inputs per sequence

- A source folder under `--source-dir` containing the DPX sequence (and optional WAV), each file with a sidecar `.md5` checksum
- `{docs-dir}/{sequence_name}.xml` — custom Matroska metadata tags, required before step 7
- MediaConch policy XML files in `--mediaconch-dir` (see [MANUAL.md](MANUAL.md#mediaconch-policies))

## License

MIT
