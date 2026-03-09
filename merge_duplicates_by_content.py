#!/usr/bin/env python3
"""
Content-aware merge of duplicate/same-content recordings. Use --folder to target any
lecture subfolder. Groups by date (prefix_DD_MM_YYYY), by event/speaker (--group-by event),
or by explicit list (--group-file). Supports N files per group (merge in chain). Uses
faster-whisper to transcribe, aligns by text, exports one merged MP3 per group.
Originals are never deleted.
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

from lecture_audio_utils import (
    get_ffmpeg,
    same_date_group,
    event_speaker_group_key,
)

# Audio extensions to consider in Audio folder
AUDIO_EXT = (".mp3", ".m4a", ".wav")


def get_duration_seconds(ffmpeg_exe: str, path: Path) -> float:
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
    out = subprocess.run([ffmpeg_exe, "-i", str(path)], capture_output=True, text=True, timeout=30)
    for line in (out.stderr or "").splitlines():
        if "Duration:" in line:
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+)[.,](\d+)", line)
            if m:
                h, m_, s, cs = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
                return h * 3600 + m_ * 60 + s + cs / 100.0
    return 0.0


def _norm_text(s: str) -> str:
    return " ".join(re.findall(r"\w+", s.lower())) if s else ""


def _word_overlap_sim(a: str, b: str) -> float:
    wa, wb = set(_norm_text(a).split()), set(_norm_text(b).split())
    if not wa and not wb:
        return 1.0
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / max(len(wa), len(wb))


def transcribe_file(model, path: Path, language: str | None) -> list[tuple[float, float, str]]:
    """Return list of (start_sec, end_sec, text). language=None for auto-detect."""
    segments, _ = model.transcribe(str(path), language=language, word_timestamps=False)
    return [(s.start, s.end, (s.text or "").strip()) for s in segments if (s.text or "").strip()]


def align_segments(
    segs_a: list[tuple[float, float, str]],
    segs_b: list[tuple[float, float, str]],
    sim_threshold: float = 0.5,
) -> list[tuple[str, float, float, int]]:
    """Return list of (source "a"|"b", start_sec, end_sec, path_index)."""
    if not segs_a and not segs_b:
        return []
    if not segs_a:
        return [("b", segs_b[i][0], segs_b[i][1], 1) for i in range(len(segs_b))]
    if not segs_b:
        return [("a", segs_a[i][0], segs_a[i][1], 0) for i in range(len(segs_a))]

    pairs: list[tuple[int, int]] = []
    j_min = 0
    for i in range(len(segs_a)):
        best_j, best_sim = -1, sim_threshold
        for j in range(j_min, len(segs_b)):
            sim = _word_overlap_sim(segs_a[i][2], segs_b[j][2])
            if sim > best_sim:
                best_sim = sim
                best_j = j
        if best_j >= 0:
            pairs.append((i, best_j))
            j_min = best_j + 1

    def _duration(segs: list, lo: int, hi: int) -> float:
        if hi <= lo:
            return 0.0
        return sum(segs[k][1] - segs[k][0] for k in range(lo, hi))

    blocks: list[tuple[str, float, float, int]] = []
    prev_i, prev_j = -1, -1

    for i, j in pairs:
        dur_a = _duration(segs_a, prev_i + 1, i)
        dur_b = _duration(segs_b, prev_j + 1, j)
        if dur_a >= dur_b and dur_a > 0:
            for k in range(prev_i + 1, i):
                blocks.append(("a", segs_a[k][0], segs_a[k][1], 0))
        elif dur_b > 0:
            for k in range(prev_j + 1, j):
                blocks.append(("b", segs_b[k][0], segs_b[k][1], 1))
        da = segs_a[i][1] - segs_a[i][0]
        db = segs_b[j][1] - segs_b[j][0]
        if da >= db:
            blocks.append(("a", segs_a[i][0], segs_a[i][1], 0))
        else:
            blocks.append(("b", segs_b[j][0], segs_b[j][1], 1))
        prev_i, prev_j = i, j

    dur_a = _duration(segs_a, prev_i + 1, len(segs_a))
    dur_b = _duration(segs_b, prev_j + 1, len(segs_b))
    if dur_a >= dur_b and dur_a > 0:
        for k in range(prev_i + 1, len(segs_a)):
            blocks.append(("a", segs_a[k][0], segs_a[k][1], 0))
    elif dur_b > 0:
        for k in range(prev_j + 1, len(segs_b)):
            blocks.append(("b", segs_b[k][0], segs_b[k][1], 1))

    return blocks


def extract_segment_ffmpeg(ffmpeg_exe: str, path: Path, start_sec: float, end_sec: float, out_path: Path) -> bool:
    duration = end_sec - start_sec
    if duration <= 0:
        return False
    if path.suffix.lower() == ".mp3":
        cmd = [
            ffmpeg_exe, "-y", "-ss", str(start_sec), "-i", str(path), "-t", str(duration),
            "-acodec", "copy", str(out_path),
        ]
    else:
        cmd = [
            ffmpeg_exe, "-y", "-ss", str(start_sec), "-i", str(path), "-t", str(duration),
            "-vn", "-acodec", "libmp3lame", "-q:a", "2", str(out_path),
        ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    return r.returncode == 0 and out_path.exists()


def _segment_text_for(segs: list[tuple[float, float, str]], start: float, end: float) -> str:
    for s_start, s_end, text in segs:
        if abs(s_start - start) < 0.01 and abs(s_end - end) < 0.01:
            return text or ""
    return ""


def _format_ts(sec: float) -> str:
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def write_transcript_txt(path: Path, segments: list[tuple[float, float, str]], title: str = "") -> None:
    lines = []
    if title:
        lines.append(title)
        lines.append("")
    for start, end, text in segments:
        if not text.strip():
            continue
        lines.append(f"[{_format_ts(start)} - {_format_ts(end)}] {text}")
    path.write_text("\n".join(lines), encoding="utf-8")


def build_merged_transcript_segments(
    blocks: list[tuple[str, float, float, int]],
    segs_a: list[tuple[float, float, str]],
    segs_b: list[tuple[float, float, str]],
) -> list[tuple[float, float, str]]:
    result: list[tuple[float, float, str]] = []
    t = 0.0
    for src, start, end, _ in blocks:
        dur = end - start
        if dur <= 0:
            continue
        segs = segs_a if src == "a" else segs_b
        text = _segment_text_for(segs, start, end)
        result.append((t, t + dur, text))
        t += dur
    return result


def concat_mp3_ffmpeg(ffmpeg_exe: str, segment_paths: list[Path], out_path: Path) -> bool:
    if not segment_paths:
        return False
    if len(segment_paths) == 1:
        shutil.copy2(segment_paths[0], out_path)
        return True
    list_file = out_path.parent / "concat_list.txt"
    lines = ["file '" + str(p.resolve()).replace("'", "'\\''") + "'" for p in segment_paths]
    list_file.write_text("\n".join(lines), encoding="utf-8")
    cmd = [ffmpeg_exe, "-y", "-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy", str(out_path)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    list_file.unlink(missing_ok=True)
    return r.returncode == 0 and out_path.exists()


def merge_two(
    ffmpeg_exe: str,
    model,
    path_a: Path,
    path_b: Path,
    out_path: Path,
    language: str | None,
    tmp_dir: Path,
    save_transcript: bool,
    transcript_dir: Path,
    group_key: str,
    prefix: str,
    log_lines: list[str],
    log: callable,
) -> Path | None:
    """Merge two files; return path to merged file (or None on failure)."""
    segs_a = transcribe_file(model, path_a, language)
    segs_b = transcribe_file(model, path_b, language)
    blocks = align_segments(segs_a, segs_b, sim_threshold=0.45)
    segment_files = []
    for idx, (src, start, end, _) in enumerate(blocks):
        src_path = path_a if src == "a" else path_b
        seg_path = tmp_dir / f"seg_{idx:04d}.mp3"
        if extract_segment_ffmpeg(ffmpeg_exe, src_path, start, end, seg_path):
            segment_files.append(seg_path)
    if not segment_files:
        return None
    if not concat_mp3_ffmpeg(ffmpeg_exe, segment_files, out_path):
        return None
    if save_transcript:
        merged_segs = build_merged_transcript_segments(blocks, segs_a, segs_b)
        transcript_path = transcript_dir / f"{prefix}_{group_key}_transcript.txt"
        write_transcript_txt(transcript_path, merged_segs, title=f"Merged: {path_a.name} + {path_b.name}")
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Content-aware merge of same-content recordings. Use --folder for a lecture subfolder; --group-by event for event/speaker naming."
    )
    parser.add_argument("--prefix", default="lecture", help="Output filename prefix (default: lecture)")
    parser.add_argument("--audio-dir", default=None, help="Audio folder (default: <folder>/Audio)")
    parser.add_argument("--folder", default=None, help="Project root (default: script dir). Use e.g. Eschatology for a subfolder.")
    parser.add_argument("--group-file", default=None, help="Path to file listing groups. Each line: key: path1, path2, ... (paths relative to audio dir)")
    parser.add_argument("--group-by", choices=["date", "event"], default="date", help="Group by date (prefix_DD_MM_YYYY) or event (event/speaker from filename)")
    parser.add_argument("--model", default="small", choices=["tiny", "base", "small", "medium", "large-v2", "large-v3"], help="Whisper model size")
    parser.add_argument("--language", default=None, help="Language code (default: auto-detect)")
    parser.add_argument("--dry-run", action="store_true", help="Only print what would be done; no changes")
    parser.add_argument("--cpu", action="store_true", help="Use CPU only (no CUDA)")
    parser.add_argument("--output-dir", default="Merged", help="Subfolder for merged output (default: Merged under Audio)")
    parser.add_argument("--transcript-dir", default="Transcripts", help="Subfolder for transcript .txt under merge output")
    parser.add_argument("--no-save-transcript", action="store_true", help="Do not save transcript .txt files")
    parser.add_argument("--log", default=None, help="Log file path")
    args = parser.parse_args()

    script_dir = Path(__file__).resolve().parent
    folder = (script_dir / args.folder).resolve() if args.folder else script_dir
    audio_dir = folder / "Audio" if args.audio_dir is None else Path(args.audio_dir).resolve()
    if not audio_dir.is_dir():
        print("Audio folder not found:", audio_dir)
        return

    prefix = (args.prefix or "lecture").strip() or "lecture"
    out_dir = audio_dir / args.output_dir if not Path(args.output_dir).is_absolute() else Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    transcript_dir = out_dir / args.transcript_dir if not Path(args.transcript_dir).is_absolute() else Path(args.transcript_dir)

    log_lines: list[str] = []
    log_path = Path(args.log) if args.log else audio_dir / f"merge_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

    def log(msg: str) -> None:
        log_lines.append(msg)

    log(f"Merge (content-aware) started at {datetime.now().isoformat()}")
    log(f"Audio dir: {audio_dir}")
    log(f"Output dir: {out_dir}")
    log(f"Group by: {args.group_by}" + (f", group-file: {args.group_file}" if args.group_file else ""))

    # Build duplicate/group map
    duplicates: dict[str, list[Path]] = {}

    if args.group_file:
        group_file = Path(args.group_file).resolve()
        if not group_file.is_file():
            print("Group file not found:", group_file)
            return
        for line in group_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if ":" not in line:
                continue
            key, rest = line.split(":", 1)
            key = key.strip()
            paths = [audio_dir / p.strip() for p in rest.split(",") if p.strip()]
            paths = [p for p in paths if p.exists()]
            if len(paths) > 1:
                duplicates[key] = sorted(paths)
    elif args.group_by == "event":
        all_audio: list[Path] = []
        for ext in AUDIO_EXT:
            all_audio.extend(audio_dir.glob(f"*{ext}"))
        by_key: dict[str, list[Path]] = {}
        for path in all_audio:
            key = event_speaker_group_key(path.name)
            if key:
                by_key.setdefault(key, []).append(path)
        duplicates = {k: sorted(v) for k, v in by_key.items() if len(v) > 1}
    else:
        all_audio = []
        for ext in AUDIO_EXT:
            all_audio.extend(audio_dir.glob(f"*{ext}"))
        by_date: dict[str, list[Path]] = {}
        for path in all_audio:
            key = same_date_group(path.name, prefix)
            if key:
                by_date.setdefault(key, []).append(path)
        duplicates = {k: sorted(v) for k, v in by_date.items() if len(v) > 1}

    if not duplicates:
        print("No duplicate/same-content groups found.")
        log("No groups to merge.")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("\n".join(log_lines), encoding="utf-8")
        print(f"Log written to: {log_path}")
        return

    try:
        from faster_whisper import WhisperModel
    except ImportError:
        print("Install faster-whisper: pip install faster-whisper", file=sys.stderr)
        sys.exit(1)

    ffmpeg_exe = get_ffmpeg()
    device = "cpu" if args.cpu else "cuda"
    compute_type = "int8" if device == "cpu" else "float16"
    print("=" * 60)
    print("Content-aware merge (faster-whisper)")
    print("=" * 60)
    print(f"Merged output: {out_dir} (originals kept)")

    if not args.cpu:
        try:
            model = WhisperModel(args.model, device="cuda", compute_type="float16")
            log("Using device: CUDA (GPU)")
        except Exception as e:
            err_msg = str(e).lower()
            if "cublas" in err_msg or "cuda" in err_msg or "dll" in err_msg or "load" in err_msg:
                print("GPU not available. Falling back to CPU...")
                log(f"CUDA failed: {e}; falling back to CPU")
                device, compute_type = "cpu", "int8"
                model = WhisperModel(args.model, device="cpu", compute_type="int8")
                log("Using device: CPU")
            else:
                raise
    else:
        model = WhisperModel(args.model, device="cpu", compute_type="int8")
        log("Using device: CPU (--cpu)")

    for group_key, paths in duplicates.items():
        safe_key = re.sub(r"[^\w\-]", "_", group_key)
        out_name = f"{prefix}_{safe_key}.mp3"
        out_path = out_dir / out_name

        print(f"\n--- Group [{group_key}] ({len(paths)} files) ---")
        for i, p in enumerate(paths, 1):
            print(f"  File {i}: {p.name}")
        print(f"  Output: {out_dir.name}/{out_name}")

        if args.dry_run:
            log(f"[DRY-RUN] Would merge [{group_key}]: {len(paths)} files -> {out_name}")
            continue

        tmp_dir = Path(tempfile.mkdtemp(prefix="merge_"))
        try:
            current: Path = paths[0]
            for i in range(1, len(paths)):
                next_path = paths[i]
                is_last = i == len(paths) - 1
                out_target = out_path if is_last else (tmp_dir / f"chain_{i}.mp3")
                result = merge_two(
                    ffmpeg_exe, model, current, next_path, out_target,
                    args.language, tmp_dir, not args.no_save_transcript and is_last,
                    transcript_dir, safe_key, prefix, log_lines, log,
                )
                if result is None:
                    print(f"  [Error] Merge step {i} failed.")
                    log(f"  ERROR: Merge step failed for {current.name} + {next_path.name}")
                    break
                current = result
            else:
                if out_path.exists():
                    log(f"CREATED: {out_dir.name}/{out_name} (from {len(paths)} sources); originals kept")
                    print(f"  Done -> {out_path.name}")
                else:
                    print("  [Error] Merge failed.")
                    log(f"  ERROR: Merge failed for [{group_key}]")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    log(f"Merge finished at {datetime.now().isoformat()}")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("\n".join(log_lines), encoding="utf-8")
    print(f"\nLog written to: {log_path}")
    print("\a", end="", flush=True)
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_OK)
    except Exception:
        pass


if __name__ == "__main__":
    main()
