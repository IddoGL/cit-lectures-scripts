#!/usr/bin/env python3
"""
Post-process Audio folder: trim prolonged silence, resolve duplicates (keep more complete
and clearer). Use --folder to target any lecture subfolder. All local — no external APIs.
Order: 1) Trim silence (in place), 2) Dedup same-date/group (delete shorter/lower-volume).
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from lecture_audio_utils import get_ffmpeg, same_date_group

# Audio extensions we consider in the Audio/ folder (from convert_to_audio output)
AUDIO_EXT = (".mp3", ".m4a", ".wav")


def get_duration_seconds(ffmpeg_exe: str, path: Path) -> float:
    """Get duration in seconds via ffprobe, or ffmpeg -i as fallback."""
    ffprobe = Path(ffmpeg_exe).parent / ("ffprobe.exe" if sys.platform == "win32" else "ffprobe")
    if ffprobe.exists():
        out = subprocess.run(
            [str(ffprobe), "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if out.returncode == 0 and out.stdout.strip():
            try:
                return float(out.stdout.strip())
            except ValueError:
                pass
    # Fallback: parse "Duration: 01:23:45.67" from ffmpeg -i
    out = subprocess.run([ffmpeg_exe, "-i", str(path)], capture_output=True, text=True, timeout=30)
    for line in (out.stderr or "").splitlines():
        if "Duration:" in line:
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+)[.,](\d+)", line)
            if m:
                h, m_, s, cs = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
                return h * 3600 + m_ * 60 + s + cs / 100.0
    return 0.0


def get_mean_volume_db(ffmpeg_exe: str, path: Path) -> float:
    """Get mean volume in dB via ffmpeg volumedetect (higher = louder/clearer)."""
    out = subprocess.run(
        [ffmpeg_exe, "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    for line in (out.stderr or "").splitlines():
        if "mean_volume:" in line:
            try:
                return float(line.split("mean_volume:")[1].strip().replace(" dB", ""))
            except (IndexError, ValueError):
                pass
    return -100.0


def trim_silence_ffmpeg(ffmpeg_exe: str, path: Path, out_path: Path) -> bool:
    """Trim leading and trailing silence. Output is always MP3. Returns True if successful."""
    filt = (
        "silenceremove=start_periods=1:start_duration=1:start_threshold=-50dB:detection=peak,"
        "areverse,silenceremove=start_periods=1:start_duration=1:start_threshold=-50dB:detection=peak,areverse"
    )
    cmd = [ffmpeg_exe, "-y", "-i", str(path), "-af", filt, "-acodec", "libmp3lame", "-q:a", "2", str(out_path)]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    return result.returncode == 0 and out_path.exists()


def main() -> None:
    parser = argparse.ArgumentParser(description="Post-process Audio: trim silence, resolve duplicates. Use --folder for a lecture subfolder.")
    parser.add_argument("--prefix", default="lecture", help="Filename prefix used by convert_to_audio (default: lecture)")
    parser.add_argument("--audio-dir", default=None, help="Path to Audio folder (default: <folder>/Audio)")
    parser.add_argument("--folder", default=None, help="Project root (default: script dir). Use e.g. Eschatology for a subfolder.")
    parser.add_argument("--no-trim", action="store_true", help="Skip silence trimming")
    parser.add_argument("--no-dedup", action="store_true", help="Skip duplicate resolution (no files deleted)")
    parser.add_argument("--dry-run", action="store_true", help="Only print what would be done; no changes")
    parser.add_argument("--log", default=None, help="Log file path (default: Audio/postprocess_YYYYMMDD_HHMMSS.log)")
    args = parser.parse_args()

    script_dir = Path(__file__).resolve().parent
    folder = (script_dir / args.folder).resolve() if args.folder else script_dir
    audio_dir = folder / "Audio" if args.audio_dir is None else Path(args.audio_dir).resolve()
    if not audio_dir.is_dir():
        print("Audio folder not found:", audio_dir)
        return

    # Collect all audio files (mp3, m4a, wav)
    all_audio: list[Path] = []
    for ext in AUDIO_EXT:
        all_audio.extend(audio_dir.glob(f"*{ext}"))
    mp3s = sorted(all_audio)
    if not mp3s:
        print("No audio files (.mp3, .m4a, .wav) in Audio folder.")
        return

    prefix = (args.prefix or "lecture").strip() or "lecture"
    ffmpeg_exe = get_ffmpeg()
    log_lines: list[str] = []
    log_path = Path(args.log) if args.log else audio_dir / f"postprocess_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

    def log(msg: str) -> None:
        log_lines.append(msg)

    log(f"Postprocess started at {datetime.now().isoformat()}")
    log(f"Audio dir: {audio_dir}")
    log(f"Options: no_trim={args.no_trim}, no_dedup={args.no_dedup}, dry_run={args.dry_run}")

    print("=" * 60)
    print("Post-processing Audio (no external APIs, ffmpeg only)")
    print("=" * 60)

    # ---- 1) Trim prolonged silence (leading + trailing) ----
    if not args.no_trim:
        print("\n[1/2] Trimming prolonged silence (start and end)...")
        for i, path in enumerate(mp3s, 1):
            print(f"  Processing ({i}/{len(mp3s)}): {path.name} ...")
            try:
                orig_dur = get_duration_seconds(ffmpeg_exe, path)
                if orig_dur <= 0:
                    print(f"    [Skip] Could not get duration.")
                    continue
                if args.dry_run:
                    print(f"    [Dry-run] Would trim leading/trailing silence (duration now {orig_dur:.1f}s).")
                    log(f"[DRY-RUN] Would trim: {path.name}")
                    continue
                # Trim outputs MP3; if source was m4a we replace with trimmed mp3
                out_ext = ".mp3"
                tmp = path.parent / (path.stem + "_trimmed" + out_ext)
                if trim_silence_ffmpeg(ffmpeg_exe, path, tmp):
                    new_dur = get_duration_seconds(ffmpeg_exe, tmp)
                    if new_dur > 0 and new_dur < orig_dur:
                        path.unlink()
                        dest = path.with_suffix(out_ext)
                        if dest.exists():
                            dest.unlink()
                        tmp.rename(dest)
                        saved = orig_dur - new_dur
                        print(f"    Trimmed {saved:.1f}s silence.")
                        log(f"TRIMMED: {path.name} — removed {saved:.1f}s leading/trailing silence (before: {orig_dur:.1f}s, after: {new_dur:.1f}s).")
                    else:
                        tmp.unlink(missing_ok=True)
                        print(f"    No significant silence trimmed; file unchanged.")
                        log(f"UNCHANGED: {path.name} — no significant silence trimmed (duration: {orig_dur:.1f}s).")
                else:
                    tmp.unlink(missing_ok=True)
                    print(f"    [Error] Trim failed; file unchanged.")
                    log(f"ERROR: {path.name} — trim failed; file unchanged (duration: {orig_dur:.1f}s).")
            except Exception as e:
                print(f"    [Error] {e}")
                log(f"ERROR: {path.name} — {e}")
                continue
        print("  Silence trimming done.")
    else:
        print("\n[1/2] Silence trimming skipped (--no-trim).")

    # Re-glob after trim (names may have changed if m4a -> mp3)
    all_audio = []
    for ext in AUDIO_EXT:
        all_audio.extend(audio_dir.glob(f"*{ext}"))
    mp3s = sorted(all_audio)

    # ---- 2) Resolve duplicates: keep more complete & clearer ----
    if not args.no_dedup:
        print("\n[2/2] Resolving duplicates (keeping more complete and clearer)...")
        by_date: dict[str, list[Path]] = {}
        for path in mp3s:
            key = same_date_group(path.name, prefix)
            if key:
                by_date.setdefault(key, []).append(path)
        duplicates = {k: v for k, v in by_date.items() if len(v) > 1}
        if not duplicates:
            print("  No duplicate groups found.")
            log("No duplicate groups found. No files removed.")
        else:
            for date_key, paths in duplicates.items():
                print(f"  Comparing same-date group [{date_key}]: {[p.name for p in paths]}")
                metrics = []
                for p in paths:
                    try:
                        dur = get_duration_seconds(ffmpeg_exe, p)
                        vol = get_mean_volume_db(ffmpeg_exe, p)
                        metrics.append((p, dur, vol))
                    except Exception as e:
                        print(f"    [Error reading {p.name}] {e}")
                        metrics.append((p, 0.0, -100.0))
                metrics.sort(key=lambda x: (x[1], x[2]), reverse=True)
                keep = metrics[0]
                remove = metrics[1:]
                keep_name, keep_dur, keep_vol = keep[0].name, keep[1], keep[2]
                print(f"    Keeping: {keep_name} (duration={keep_dur:.1f}s, mean_volume={keep_vol:.1f} dB)")
                log(f"DEDUP group [{date_key}]:")
                log(f"  KEPT: {keep_name} (duration={keep_dur:.1f}s, mean_volume={keep_vol:.1f} dB) — chosen as longer and/or clearer.")
                for r in remove:
                    r_name, r_dur, r_vol = r[0].name, r[1], r[2]
                    print(f"    Removing (less complete or lower clarity): {r_name}")
                    log(f"  REMOVED: {r_name} (duration={r_dur:.1f}s, mean_volume={r_vol:.1f} dB) — duplicate of same date; kept {keep_name} (longer and/or clearer).")
                    if not args.dry_run:
                        r[0].unlink()
                    else:
                        log(f"    [DRY-RUN] Would delete {r_name} (not deleted).")
            if args.dry_run and duplicates:
                log("  [DRY-RUN] No files were deleted.")
            print("  Duplicate resolution done.")
    else:
        print("\n[2/2] Duplicate resolution skipped (--no-dedup).")
        log("Duplicate resolution skipped (--no-dedup). No files deleted.")

    log(f"Postprocess finished at {datetime.now().isoformat()}")
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("\n".join(log_lines), encoding="utf-8")
        print(f"\nLog written to: {log_path}")
    except Exception as e:
        print(f"\n[Warning] Could not write log: {e}")

    print("\n" + "=" * 60)
    print("Post-processing finished.")
    print("=" * 60)
    print("\a", end="", flush=True)
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_OK)
    except Exception:
        pass


if __name__ == "__main__":
    main()
