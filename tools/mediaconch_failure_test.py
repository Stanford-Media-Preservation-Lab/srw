#!/usr/bin/env python3
"""MediaConch failure-injection test for srw Step 3.

Makes a copy of a real DPX reel, damages a few randomly chosen frames in ways
the lab DPX policy (MediaConch/DPX_SMPTE-CORE.xml) must reject, and writes an
answer key. Then checks that:

  * srw's Step 3 halts at the earliest damaged frame, and
  * the MANUAL's by-hand whole-sequence command reports exactly the damaged
    frames: every one of them, and nothing else.

The first frame is never damaged, so a run that checks several files per
mediaconch call would also be put to the test (see MANUAL.md, Known issues:
multi-file results can be wrong with some policies; the lab DPX policy wasn't
affected in testing).

Usage:
  mediaconch_failure_test.py make  --source REEL_FOLDER --dest TEST_FOLDER [--count 14] [--seed 1]
  mediaconch_failure_test.py check --dest TEST_FOLDER --report report.txt [--srw-log PROCESS_LOG]

`make` copies the reel's .dpx and .wav files (not the .md5 sidecars) into
TEST_FOLDER/Source/<reel name>/ with `cp --reflink=always`, which on XFS (like
the Xeon's /mnt/staging) is instant and uses no extra space: only the damaged
frames' changed blocks take new space. On a filesystem without reflink support,
add --full-copy to make a real copy (needs the reel's full size free).

Damage kinds, each verified against the lab policy with MediaConch 23.07:
  project_missing     Project name field blanked        -> "Project value present"
  creator_missing     Creator field blanked             -> "Creator value present"
  orientation_2       Image orientation set to 2        -> "Image orientation (0)"
  data_sign_signed    Element 0 data sign set to 1      -> "Data sign is unsigned (0)"
  bit_depth_8         Element 0 bit depth set to 8      -> "BitDepth / colorspace / endianess for preservation"
  border_validity_7   XL border validity set to 7       -> "Border validity present as '0' or '65535'"
  not_dpx_png         Frame replaced by a small PNG     -> "Format is DPX" (and most other checks)

Not used, because the lab policy does not catch them: a frame truncated to its
header (Step 2's checksums catch that), and an "undefined" (all-0xFF) frame
position field, which MediaInfo still reports as present.
"""

import argparse
import csv
import glob
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import zlib

HEADER_EDITS = {
    # kind: (offset, function(endian) -> bytes to write, expected failing check)
    "project_missing": (260, lambda e: b"\x00" * 200, "Project value present"),
    "creator_missing": (160, lambda e: b"\x00" * 100, "Creator value present"),
    "orientation_2": (768, lambda e: struct.pack(e + "H", 2), "Image orientation (0)"),
    "data_sign_signed": (780, lambda e: struct.pack(e + "I", 1), "Data sign is unsigned (0)"),
    "bit_depth_8": (803, lambda e: bytes([8]), "BitDepth / colorspace / endianess for preservation"),
    "border_validity_7": (1620, lambda e: struct.pack(e + "H", 7), "Border validity present as '0' or '65535'"),
}
KINDS = list(HEADER_EDITS) + ["not_dpx_png"]
EXPECTED = {k: v[2] for k, v in HEADER_EDITS.items()}
EXPECTED["not_dpx_png"] = "Format is DPX"
KEY_NAME = "answer_key.csv"
REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
DEFAULT_POLICY = os.path.join(REPO, "MediaConch", "DPX_SMPTE-CORE.xml")


def small_png():
    raw = b"".join(b"\x00" + b"\x80" * 3 * 64 for _ in range(64))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def damage(path, kind):
    if kind == "not_dpx_png":
        # Write a new file rather than editing in place, so a reflinked copy
        # stops sharing blocks with the original and the original is untouched.
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(small_png())
        os.replace(tmp, path)
        return
    with open(path, "r+b") as f:
        magic = f.read(4)
        if magic == b"SDPX":
            endian = ">"
        elif magic == b"XPDS":
            endian = "<"
        else:
            raise SystemExit(f"{path}: not a DPX file (magic {magic!r}); refusing to edit it")
        offset, make_bytes, _ = HEADER_EDITS[kind]
        f.seek(offset)
        f.write(make_bytes(endian))


def copy_reel(source, target, full_copy):
    files = sorted(glob.glob(os.path.join(source, "*.dpx")) + glob.glob(os.path.join(source, "*.wav")))
    if not files:
        raise SystemExit(f"No .dpx or .wav files in {source}")
    os.makedirs(target)
    reflink = "--reflink=auto" if full_copy else "--reflink=always"
    for i in range(0, len(files), 500):
        result = subprocess.run(["cp", reflink, "-t", target] + files[i:i + 500], capture_output=True, text=True)
        if result.returncode != 0:
            shutil.rmtree(target)  # remove the partial copy, so a retry can start cleanly
            hint = "" if full_copy else (" This filesystem may not support reflinks; use --full-copy "
                                         "(needs the reel's full size free) or run this on an XFS volume.")
            raise SystemExit(f"cp failed: {result.stderr.strip()}.{hint}")
    return len(files)


def cmd_make(args):
    source = os.path.abspath(args.source.rstrip("/"))
    reel = os.path.basename(source)
    dest = os.path.abspath(args.dest)
    target = os.path.join(dest, "Source", reel)
    if os.path.exists(target):
        raise SystemExit(f"{target} already exists. Delete {dest} first, or choose another --dest.")

    print(f"Copying {reel} to {target} ({'full copy' if args.full_copy else 'reflink copy'}) ...")
    n = copy_reel(source, target, args.full_copy)
    frames = sorted(glob.glob(os.path.join(target, "*.dpx")))
    print(f"  {n} files copied ({len(frames)} DPX frames); .md5 sidecars and manifests left out.")

    if len(frames) < args.count + 1:
        raise SystemExit(f"Need at least {args.count + 1} frames to damage {args.count}.")
    rng = random.Random(args.seed)
    chosen = sorted(rng.sample(frames[1:], args.count))  # never the first frame
    kinds = [KINDS[i % len(KINDS)] for i in range(args.count)]
    rng.shuffle(kinds)

    rows = []
    for path, kind in zip(chosen, kinds):
        damage(path, kind)
        rows.append({"frame": os.path.basename(path), "position": frames.index(path) + 1,
                     "kind": kind, "expected_failing_check": EXPECTED[kind]})

    key_path = os.path.join(dest, KEY_NAME)
    with open(key_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["frame", "position", "kind", "expected_failing_check"])
        w.writeheader()
        w.writerows(rows)

    print(f"\nDamaged {len(rows)} of {len(frames)} frames (seed {args.seed}); answer key: {key_path}")
    for r in rows:
        print(f"  frame {r['position']:>6}  {r['frame']:<32} {r['kind']}")
    policy = args.policy
    srw = os.path.join(REPO, "bin", "srw")
    me = os.path.abspath(__file__)
    print(f"""
Next:
  1. srw Step 3 (expect a halt at frame {rows[0]['position']}, {rows[0]['frame']}):
       mkdir -p {dest}/Documents
       {srw} run --source-dir {dest}/Source --docs-dir {dest}/Documents --output-dir /tmp \\
         --start-step 3 --end-step 3 --skip-preflight
  2. Whole-sequence check (expect exactly {len(rows)} failures; silent while it runs, about 10 min per
     12,000 frames; `ls {dest}/results | wc -l` in another terminal shows progress):
       cd {target}
       mkdir -p {dest}/results
       find . -maxdepth 1 -iname '*.dpx' -print0 | sort -z | R={dest}/results \\
         xargs -0 -r -n 1 -P 16 sh -c 'HOME=$(mktemp -d); mediaconch -p {policy} -fs "$1" > "$R/${{1##*/}}.txt"; rm -rf "$HOME"' _
       find {dest}/results -name '*.txt' | sort | xargs cat > {dest}/report.txt
  3. Compare both with the answer key:
       python3 {me} check --dest {dest} --report {dest}/report.txt --srw-log {dest}/Documents/{reel}_process.log
""")


def cmd_check(args):
    dest = os.path.abspath(args.dest)
    with open(os.path.join(dest, KEY_NAME), newline="") as f:
        key = list(csv.DictReader(f))
    expected = {r["frame"]: r for r in key}
    ok = True

    if args.report:
        outcome = {}
        for line in open(args.report, errors="replace"):
            m = re.match(r"^(pass|fail)! (.+?)\s*$", line)
            if m:
                outcome[os.path.basename(m.group(2))] = m.group(1)
        failed = {f for f, o in outcome.items() if o == "fail"}
        reel_frames = glob.glob(os.path.join(dest, "Source", "*", "*.dpx"))
        print(f"Whole-sequence report: {len(outcome)} frames checked, {len(failed)} failed "
              f"(answer key: {len(expected)} damaged).")
        if len(outcome) != len(reel_frames):
            print(f"  PROBLEM: the report covers {len(outcome)} frames, but the copy has {len(reel_frames)}.")
            ok = False
        missed = sorted(set(expected) - failed)
        extra = sorted(failed - set(expected))
        for frame in missed:
            print(f"  MISSED: {frame} ({expected[frame]['kind']}) was reported as passing")
        for frame in extra:
            print(f"  UNEXPECTED: {frame} failed but wasn't damaged")
        if missed or extra:
            ok = False
        else:
            print("  OK: every damaged frame failed, and no other frame did.")

    if args.srw_log:
        text = open(args.srw_log, errors="replace").read()
        first_expected = min(key, key=lambda r: int(r["position"]))
        m = re.search(r"\[INVALID\] (\S+)", text)
        if not m:
            print("srw log: PROBLEM: no [INVALID] line; Step 3 did not halt.")
            ok = False
        elif m.group(1) != first_expected["frame"]:
            print(f"srw log: PROBLEM: halted at {m.group(1)}, expected {first_expected['frame']}.")
            ok = False
        else:
            check = first_expected["expected_failing_check"]
            detail_ok = f"fail:{check}" in text
            print(f"srw log: OK: halted at the first damaged frame, {m.group(1)} "
                  f"(frame {first_expected['position']}, {first_expected['kind']}).")
            if detail_ok:
                print(f"  OK: the logged MediaConch detail names the expected check ({check}).")
            else:
                print(f"  PROBLEM: the logged detail doesn't mention '{check}'.")
                ok = False
            later = re.findall(r"\[VALID\] (\S+)", text[m.end():])
            if later:
                print(f"  PROBLEM: {len(later)} frames were logged as VALID after the halt.")
                ok = False

    print("\nRESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("make", help="copy a reel and damage random frames")
    m.add_argument("--source", required=True, help="reel folder containing the DPX frames")
    m.add_argument("--dest", required=True, help="new test folder (the copy goes in DEST/Source/<reel>)")
    m.add_argument("--count", type=int, default=14, help="frames to damage (default 14, two of each kind)")
    m.add_argument("--seed", type=int, default=1, help="random seed, for a repeatable test (default 1)")
    m.add_argument("--full-copy", action="store_true", help="make a real copy if reflinks aren't supported")
    m.add_argument("--policy", default=DEFAULT_POLICY,
                   help="DPX policy used in the printed whole-sequence command (default: this repo's lab policy)")
    c = sub.add_parser("check", help="compare results with the answer key")
    c.add_argument("--dest", required=True)
    c.add_argument("--report", help="output of the whole-sequence command (pass!/fail! lines)")
    c.add_argument("--srw-log", help="the srw process log from the Step 3 run")
    args = p.parse_args()
    sys.exit(cmd_make(args) if args.cmd == "make" else cmd_check(args))


if __name__ == "__main__":
    main()
