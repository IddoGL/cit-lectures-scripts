# CIT Lectures – Recording scripts

Scripts to convert, trim, and merge lecture recordings. They work for **any** lecture subfolder (e.g. Eschatology): use `--folder` to point at a subfolder that has `Source/` and `Audio/`.

- **Audio-only sources** are not re-encoded when you use `--passthrough-audio` (they are copied as-is).
- **Event/speaker naming**: recordings named by event and speaker (not by date) can be grouped and merged with `--group-by event` or with a `--group-file`.
- **Multiple sources of the same content** (incomplete or overlapping) can be merged into one file per group (content-aware, Whisper).

The **Eschatology** folder keeps its own copy of these scripts and its GitHub repo unchanged; this root copy is the shared, flexible version for all lectures.

---

## Folder layout (per lecture)

Use one subfolder per lecture (e.g. `Eschatology/`). Each can have:

```
LectureName/
├── Source/          ← Put all video/audio files here
├── Audio/           ← Converted output (+ logs, Merged/, Transcripts/)
├── (scripts can live here or at repo root)
```

Run from **repo root** and pass the lecture folder:

```bash
python convert_to_audio.py --folder Eschatology --prefix eskatologi
python postprocess_audio.py --folder Eschatology --prefix eskatologi
python merge_duplicates_by_content.py --folder Eschatology --prefix eskatologi
```

If you run from inside a lecture folder (e.g. `cd Eschatology`), you can omit `--folder` and the script directory is used as the project root.

---

## 1. Convert to audio (`convert_to_audio.py`)

Reads from `Source/`, writes to `Audio/`.

- **Video** → extract audio to MP3.
- **Audio-only** (no video stream): with `--passthrough-audio`, files are **copied as-is** (no re-encode). Without it, they are still converted to MP3.
- **Partitioned files** (Part 1, Part 2, Ep 1, etc.) are merged in order into one file per date/group.
- Output names: `{prefix}_{DD}_{MM}_{YYYY}.mp3` (or same extension for passthrough).

| Option | Default | Description |
|--------|---------|-------------|
| `--folder` | script dir | Project root (e.g. `Eschatology` for a subfolder). |
| `--prefix` | `lecture` | Output filename prefix. |
| `--source-dir` | `Source` | Folder with source files. |
| `--output-dir` | `Audio` | Output folder. |
| `--passthrough-audio` | off | Copy audio-only sources as-is (no re-encode to MP3). |
| `--use-file-date` | off | Use file/metadata date when filename has no date. |
| `--what-if` | off | Preview only. |

Examples:

```bash
# Eschatology (from repo root)
python convert_to_audio.py --folder Eschatology --prefix eskatologi --what-if
python convert_to_audio.py --folder Eschatology --prefix eskatologi --passthrough-audio

# Another lecture
python convert_to_audio.py --folder "Physics 101" --prefix physics_101
```

---

## 2. Post-process (`postprocess_audio.py`)

Trim silence and optionally resolve duplicates (keep longer/clearer file per group).

1. **Trim** leading/trailing silence (in place).
2. **Dedup** same-date/group: keep one file (longer + clearer), remove the rest.

| Option | Default | Description |
|--------|---------|-------------|
| `--folder` | script dir | Project root. |
| `--prefix` | `lecture` | Must match convert script for duplicate grouping. |
| `--no-trim` | off | Skip trimming. |
| `--no-dedup` | off | Skip duplicate removal (e.g. if you want to run merge first). |
| `--dry-run` | off | Print only; no changes. |

---

## 3. Content-aware merge (`merge_duplicates_by_content.py`)

Merges multiple recordings of the **same content** (e.g. incomplete or overlapping sources) into one file per group using Whisper (GPU or CPU). Originals are never deleted; output goes to `Audio/Merged/` by default.

**Grouping:**

- **By date** (default): same prefix + date in name → one group (e.g. `lecture_21_02_2026.mp3` and `lecture_21_02_2026_2.mp3`).
- **By event/speaker**: `--group-by event` groups by a key derived from the filename (event/speaker style, no dates).
- **By list**: `--group-file path/to/file.txt` — each line: `group_key: path1, path2, ...` (paths relative to Audio dir).

Supports **more than two files** per group (merge in chain: 1+2 → temp, temp+3 → … → final).

| Option | Default | Description |
|--------|---------|-------------|
| `--folder` | script dir | Project root. |
| `--prefix` | `lecture` | Output filename prefix. |
| `--group-by` | `date` | `date` or `event`. |
| `--group-file` | — | Path to file listing groups (one per line: `key: path1, path2, ...`). |
| `--model` | `small` | Whisper model size. |
| `--cpu` | off | Use CPU only (no CUDA). |
| `--dry-run` | off | Print only. |

Examples:

```bash
# Merge same-date duplicates (e.g. Eschatology)
python merge_duplicates_by_content.py --folder Eschatology --prefix eskatologi --dry-run
python merge_duplicates_by_content.py --folder Eschatology --prefix eskatologi

# Merge by event/speaker when names are not date-based
python merge_duplicates_by_content.py --folder "MyLectures" --prefix my --group-by event

# Merge using an explicit group file (e.g. groups.txt):
#   event_a: rec1.m4a, rec2.mp3
#   event_b: other1.mp3, other2.mp3
python merge_duplicates_by_content.py --folder "MyLectures" --group-file "MyLectures/Audio/groups.txt"
```

---

## Requirements

- Python 3.8+
- `pip install -r requirements.txt` (imageio-ffmpeg, faster-whisper for merge)
- FFmpeg on PATH or via imageio-ffmpeg
- For content-aware merge with GPU: NVIDIA GPU + CUDA (or use `--cpu`)

---

## Suggested workflows

| Goal | Steps |
|------|--------|
| One series, quick | `convert_to_audio.py --folder X --prefix p` → `postprocess_audio.py --folder X --prefix p` |
| Audio-only, no re-encode | `convert_to_audio.py --folder X --passthrough-audio` |
| Same content, multiple sources (event/speaker names) | Convert (or copy) into Audio → `merge_duplicates_by_content.py --folder X --group-by event` (or `--group-file`) |
| Same content, date-based duplicates | Convert → `merge_duplicates_by_content.py --folder X` → `postprocess_audio.py --folder X --no-dedup` |

Logs are written under `Audio/` (e.g. `postprocess_*.log`, `merge_*.log`).
