#!/usr/bin/env python3
"""
Convert lecture/series videos to MP3 (originals kept). Audio-only sources can be
copied as-is (no re-encode) with --passthrough-audio. Use --folder to target any
lecture subfolder (e.g. Eschatology). Groups "Part 1", "Part 2", ... into single
combined audio per date. Output names: {prefix}_{day:02d}_{month:02d}_{year}.mp3
(prefix and year configurable).
"""
from __future__ import annotations

import argparse
import datetime
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from lecture_audio_utils import (
    MEDIA_EXT,
    default_year,
    get_date_from_file_metadata,
    get_ffmpeg,
    has_video_stream,
    output_basename,
    parse_date_from_filename,
)


# Patterns that identify a file as part N of a partitioned recording (must match at end of filename stem).
_PART_PATTERNS: list[tuple[str, str]] = [
    (r"\bpart\s*(\d+)\s*$", r"\s*part\s*\d+\s*$"),           # Part 1, Part 2, part 3, PART 4
    (r"\bep(?:isode)?\.?\s*(\d+)\s*$", r"\s*ep(?:isode)?\.?\s*\d+\s*$"),  # Episode 1, Ep 2, Ep. 3
    (r"\s*\((\d+)\)\s*$", r"\s*\(\d+\)\s*$"),                 # Something (1), Something (2)
    (r"(?<!\d)\s*-\s*(\d+)\s*$", r"\s*-\s*\d+\s*$"),          # Something - 1 (not 2026-02-13)
]


def part_info(name: str) -> tuple[bool, int | None, str]:
    """Returns (is_part, part_number or None, base_name_for_grouping)."""
    base = Path(name).stem
    for pattern, remove_pattern in _PART_PATTERNS:
        m = re.search(pattern, base, re.IGNORECASE)
        if m:
            part_num = int(m.group(1))
            base_trimmed = re.sub(remove_pattern, "", base, flags=re.IGNORECASE).strip()
            base_trimmed = re.sub(r"\s+\d{2}-\d{2}-\d{2}\s+", " ", base_trimmed).strip()
            return (True, part_num, base_trimmed)
    return (False, None, base)


def convert_to_mp3(ffmpeg_exe: str, src: Path, dst: Path) -> bool:
    """Convert to MP3. If source is already .mp3, copy. Returns True on success."""
    if src.suffix.lower() == ".mp3":
        shutil.copy2(src, dst)
        return True
    result = subprocess.run(
        [ffmpeg_exe, "-i", str(src), "-vn", "-acodec", "libmp3lame", "-q:a", "2", "-y", str(dst)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        err = (result.stderr or "") + (result.stdout or "")
        if "does not contain any stream" in err or "Output file does not contain" in err:
            return False
        raise RuntimeError(f"Conversion failed for {src}: {err[:500]}")
    if not dst.exists():
        return False
    return True


def copy_audio_passthrough(src: Path, dst: Path) -> bool:
    """Copy audio-only file as-is (no re-encode). Returns True on success."""
    try:
        shutil.copy2(src, dst)
        return dst.exists()
    except OSError:
        return False


def merge_mp3(ffmpeg_exe: str, paths: list[Path], out: Path) -> None:
    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
        for p in paths:
            line = "file '" + str(p).replace("'", "'\\''") + "'"
            f.write(line + "\n")
        list_path = f.name
    try:
        subprocess.run(
            [ffmpeg_exe, "-f", "concat", "-safe", "0", "-i", list_path, "-c", "copy", "-y", str(out)],
            check=True,
            capture_output=True,
        )
        if not out.exists():
            raise RuntimeError(f"Merge failed: {out}")
    finally:
        Path(list_path).unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Convert lecture/series videos to MP3. Use --folder to target a lecture subfolder (e.g. Eschatology)."
    )
    parser.add_argument("--what-if", action="store_true", help="Only print planned conversions")
    parser.add_argument("--prefix", default="lecture", help="Output filename prefix (default: lecture)")
    parser.add_argument("--year", type=int, default=None, help="Default year when not in filename (default: current year)")
    parser.add_argument("--use-file-date", action="store_true", help="If filename has no date, use file/modification or media creation time from metadata (no prompt)")
    parser.add_argument("--no-prompt", action="store_true", help="Do not ask to use file date when date is missing; use default 01_01_<year> instead")
    parser.add_argument("--output-dir", default="Audio", help="Output subfolder for MP3s")
    parser.add_argument("--source-dir", default="Source", help="Folder containing source videos (default: Source)")
    parser.add_argument("--folder", default=None, help="Project root: folder containing Source/ and Audio/. Default: directory of this script. Use e.g. Eschatology for a subfolder.")
    parser.add_argument("--passthrough-audio", action="store_true", help="For audio-only sources (no video), copy as-is to Audio/ without re-encoding to MP3.")
    args = parser.parse_args()

    script_dir = Path(__file__).resolve().parent
    folder = (script_dir / args.folder).resolve() if args.folder else script_dir
    source_dir = folder / args.source_dir
    out_dir = folder / args.output_dir
    what_if = args.what_if
    use_file_date = args.use_file_date
    no_prompt = args.no_prompt
    prefix = args.prefix.strip() or "lecture"
    default_yr = args.year if args.year is not None else default_year()
    passthrough_audio = args.passthrough_audio

    if not what_if:
        ffmpeg_exe = get_ffmpeg()
    else:
        ffmpeg_exe = "ffmpeg"

    if not source_dir.is_dir():
        print("Source folder not found:", source_dir)
        return
    media = [f for f in source_dir.iterdir() if f.is_file() and f.suffix.lower() in MEDIA_EXT and not f.name.startswith(".")]
    if not media:
        print("No video/audio files found.")
        return

    part_groups: dict[str, dict[int, Path]] = {}
    standalone: list[Path] = []

    for f in media:
        is_part, part_num, base = part_info(f.name)
        if is_part and part_num is not None:
            key = base.lower().replace(" ", "_")
            key = re.sub(r"[^\w\-.]", "", key).strip("_")
            if key not in part_groups:
                part_groups[key] = {}
            part_groups[key][part_num] = f
        else:
            standalone.append(f)

    out_dir.mkdir(parents=True, exist_ok=True)

    # Count how many outputs would have no date (so we can optionally prompt)
    no_date_count = 0
    for key, group in part_groups.items():
        files_ordered = [group[n] for n in sorted(group.keys())]
        if not parse_date_from_filename(files_ordered[0].stem, default_yr):
            no_date_count += 1
    for f in standalone:
        if not parse_date_from_filename(f.stem, default_yr):
            no_date_count += 1

    if no_date_count > 0 and not use_file_date and not no_prompt and not what_if and sys.stdin.isatty():
        try:
            reply = input(
                f"{no_date_count} file(s)/group(s) have no date in filename. "
                "Use file/metadata date for them? [y/N]: "
            ).strip().lower()
            if reply in ("y", "yes"):
                use_file_date = True
                print("Using file/metadata date for files without date in filename.")
        except (EOFError, KeyboardInterrupt):
            print("\nUsing default date (01_01) for files without date.")

    print(f"Output folder: {out_dir} (prefix={prefix}, default_year={default_yr}, passthrough_audio={passthrough_audio})")

    temp_dir = Path(tempfile.mkdtemp(prefix=f"{prefix}_audio_"))
    used_outputs: set[str] = set()
    try:
        for key, group in part_groups.items():
            part_nums = sorted(group.keys())
            files_ordered = [group[n] for n in part_nums]
            first_name = files_ordered[0].stem
            first_path = files_ordered[0]
            parsed = parse_date_from_filename(first_name, default_yr)
            if not parsed and use_file_date:
                parsed = get_date_from_file_metadata(first_path, ffmpeg_exe if not what_if else None)
            if not parsed:
                out_name = f"{prefix}_01_01_{default_yr}.mp3"
            else:
                day, month, year = parsed
                out_name = output_basename(prefix, day, month, year) + ".mp3"

            # If passthrough and all parts are audio-only, use first part's extension for output
            if passthrough_audio and not what_if:
                all_audio_only = all(not has_video_stream(ffmpeg_exe, p) for p in files_ordered)
                if all_audio_only and len(files_ordered) == 1:
                    out_name = output_basename(prefix, *((1, 1, default_yr) if not parsed else (parsed[0], parsed[1], parsed[2]))) + first_path.suffix.lower()
                elif all_audio_only:
                    # Multiple audio-only parts: still merge to MP3 (we have to combine somehow)
                    pass

            out_path = out_dir / out_name
            print(f"Group [{key}]: Parts {part_nums} -> {out_name}")
            if what_if:
                continue
            temp_mp3s = []
            for i, pf in enumerate(files_ordered):
                is_audio_only = not has_video_stream(ffmpeg_exe, pf)
                if passthrough_audio and is_audio_only and len(files_ordered) == 1:
                    if pf.suffix.lower() == ".mp3":
                        shutil.copy2(pf, out_path)
                    else:
                        copy_audio_passthrough(pf, out_path)
                    print(f"  -> {out_path} (passthrough)")
                    used_outputs.add(out_name)
                    break
                t = temp_dir / f"part_{i}.mp3"
                if not convert_to_mp3(ffmpeg_exe, pf, t):
                    print(f"  [Skip] No audio stream: {pf.name}")
                    continue
                temp_mp3s.append(t)
            else:
                if not temp_mp3s:
                    print(f"  [Skip] No parts with audio for this group.")
                    continue
                if len(temp_mp3s) == 1:
                    shutil.copy2(temp_mp3s[0], out_path)
                else:
                    merge_mp3(ffmpeg_exe, temp_mp3s, out_path)
                print(f"  -> {out_path}")
                used_outputs.add(out_name)

        for f in standalone:
            parsed = parse_date_from_filename(f.stem, default_yr)
            if not parsed and use_file_date:
                parsed = get_date_from_file_metadata(f, ffmpeg_exe if not what_if else None)
            if parsed:
                day, month, year = parsed
                out_base = output_basename(prefix, day, month, year)
            else:
                out_base = f"{prefix}_01_01_{default_yr}"

            is_audio_only = not what_if and not has_video_stream(ffmpeg_exe, f)
            if passthrough_audio and is_audio_only:
                ext = f.suffix.lower()
                out_name = out_base + ext
            else:
                out_name = out_base + ".mp3"

            if out_name in used_outputs:
                suffix = 2
                while out_name in used_outputs:
                    base = Path(out_name).stem
                    ext = Path(out_name).suffix
                    out_name = f"{base}_{suffix}{ext}"
                    suffix += 1
            used_outputs.add(out_name)
            out_path = out_dir / out_name
            print(f"Standalone: {f.name} -> {out_name}")
            if what_if:
                continue
            if passthrough_audio and is_audio_only:
                if copy_audio_passthrough(f, out_path):
                    print(f"  -> {out_path} (passthrough)")
                else:
                    print(f"  [Skip] Copy failed: {f.name}")
            elif not convert_to_mp3(ffmpeg_exe, f, out_path):
                print(f"  [Skip] No audio stream: {f.name}")
            else:
                print(f"  -> {out_path}")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    done_msg = f"""
================================================================================
  DONE - Conversion finished at {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
  Original files were not modified. Check the Audio folder for output.
================================================================================
"""
    print(done_msg)
    print("\a", end="", flush=True)
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_OK)
    except Exception:
        pass


if __name__ == "__main__":
    main()
