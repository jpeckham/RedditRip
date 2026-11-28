"""Tests for per-subreddit download archive, deduplication, and partial-album resume."""

import json
from pathlib import Path

import pytest

from redditrip.archive import ARCHIVE_FILENAME, DownloadArchive, PostArchiveEntry


def test_archive_records_single_and_persists_atomically(tmp_path: Path):
    arc = DownloadArchive(tmp_path)
    assert not arc.is_post_complete("p1")
    (tmp_path / "2026-11-15 - Clip [p1].mp4").write_bytes(b"mp4")
    arc.record_item("p1", "https://redgifs.com/watch/x", "0", "2026-11-15 - Clip [p1].mp4", complete=True)

    reloaded = DownloadArchive(tmp_path)
    assert reloaded.is_post_complete("p1")
    assert (tmp_path / ARCHIVE_FILENAME).exists()
    assert not (tmp_path / f"{ARCHIVE_FILENAME}.tmp").exists()


def test_archive_detects_existing_single_video_on_disk_without_json(tmp_path: Path):
    (tmp_path / "2026-11-15 - Old [p2].mp4").write_bytes(b"mp4")
    arc = DownloadArchive(tmp_path)
    assert arc.is_post_complete("p2")
    # Ensure glob wildcard characters don't cause false positives for unrelated filenames
    (tmp_path / "2026-11-15 - False p.mp4").write_bytes(b"mp4")
    assert not arc.is_post_complete("p9")


def test_archive_partial_album_resume_verifies_files_on_disk(tmp_path: Path):
    arc = DownloadArchive(tmp_path)
    f1 = "2026-11-15 - Alb [p3 - 01].mp4"
    f2 = "2026-11-15 - Alb [p3 - 02].mp4"
    (tmp_path / f1).write_bytes(b"v1")
    arc.record_item("p3", "https://erome.com/a/1", "1", f1, complete=False)
    assert not arc.is_post_complete("p3")
    assert arc.completed_item_keys("p3") == {"1"}

    # If user deletes f1 from disk, resume must not treat key "1" as already completed
    (tmp_path / f1).unlink()
    assert arc.completed_item_keys("p3") == set()

    (tmp_path / f1).write_bytes(b"v1")
    (tmp_path / f2).write_bytes(b"v2")
    arc.record_item("p3", "https://erome.com/a/1", "1", f1, complete=False)
    arc.record_item("p3", "https://erome.com/a/1", "2", f2, complete=True)
    reloaded = DownloadArchive(tmp_path)
    assert reloaded.is_post_complete("p3")
    assert reloaded.completed_item_keys("p3") == {"1", "2"}


def test_archive_handles_corrupted_json_gracefully(tmp_path: Path):
    corrupt_payload = "{corrupt json"
    (tmp_path / ARCHIVE_FILENAME).write_text(corrupt_payload, encoding="utf-8")
    arc = DownloadArchive(tmp_path)
    assert not arc.is_post_complete("p1")
    assert len(arc.warnings) == 1

    # Next write backs up the corrupt file to .bak before replacing the archive
    (tmp_path / "2026-11-15 - Clip [p1].mp4").write_bytes(b"mp4")
    arc.record_item("p1", "https://redgifs.com/watch/x", "0", "2026-11-15 - Clip [p1].mp4", complete=True)
    bak_path = tmp_path / f"{ARCHIVE_FILENAME}.bak"
    assert bak_path.exists()
    assert bak_path.read_text(encoding="utf-8") == corrupt_payload
    assert DownloadArchive(tmp_path).is_post_complete("p1")


def test_archive_handles_invalid_schema_gracefully(tmp_path: Path):
    invalid_payload = json.dumps({"version": 1, "posts": {"p1": {"status": "unknown", "items": []}}})
    (tmp_path / ARCHIVE_FILENAME).write_text(invalid_payload, encoding="utf-8")
    arc = DownloadArchive(tmp_path)
    assert not arc.is_post_complete("p1")
    assert arc.completed_item_keys("p1") == set()
    assert len(arc.warnings) == 1

    arc.mark_complete("p1", "https://redgifs.com/watch/x")
    assert (tmp_path / f"{ARCHIVE_FILENAME}.bak").read_text(encoding="utf-8") == invalid_payload
    assert DownloadArchive(tmp_path).is_post_complete("p1")


def test_archive_mark_complete_preserves_recorded_items(tmp_path: Path):
    arc = DownloadArchive(tmp_path)
    f1 = "2026-11-15 - Alb [p4 - 01].mp4"
    (tmp_path / f1).write_bytes(b"v1")
    arc.record_item("p4", "https://erome.com/a/4", "1", f1, complete=False)
    assert not arc.is_post_complete("p4")

    arc.mark_complete("p4", "https://erome.com/a/4")
    reloaded = DownloadArchive(tmp_path)
    assert reloaded.is_post_complete("p4")
    assert reloaded.completed_item_keys("p4") == {"1"}


def test_archive_creates_missing_subreddit_directory_on_write(tmp_path: Path):
    sub_dir = tmp_path / "nested" / "subreddit"
    arc = DownloadArchive(sub_dir)
    assert not arc.is_post_complete("p5")
    assert arc.completed_item_keys("p5") == set()

    arc.mark_complete("p5", "https://redgifs.com/watch/p5")
    assert (sub_dir / ARCHIVE_FILENAME).exists()
    assert DownloadArchive(sub_dir).is_post_complete("p5")


def test_post_archive_entry_dataclass_fields():
    entry = PostArchiveEntry(
        post_id="p1",
        status="complete",
        source_url="https://redgifs.com/watch/x",
        items={"0": "clip.mp4"},
        updated_at="2026-11-28T00:00:00+00:00",
    )
    assert entry.post_id == "p1"
    assert entry.status == "complete"
    assert entry.items == {"0": "clip.mp4"}


def test_archive_save_keyboard_interrupt_unlinks_tmp_and_defers_bak_until_clean_write(tmp_path: Path, monkeypatch):
    corrupt_payload = "{corrupt"
    archive_file = tmp_path / ARCHIVE_FILENAME
    bak_file = tmp_path / f"{ARCHIVE_FILENAME}.bak"
    tmp_file = tmp_path / f"{ARCHIVE_FILENAME}.tmp"
    archive_file.write_text(corrupt_payload, encoding="utf-8")

    arc = DownloadArchive(tmp_path)

    def interrupt_dump(payload, fh, **kwargs):
        fh.write("{partial")
        raise KeyboardInterrupt()

    monkeypatch.setattr("redditrip.archive.json.dump", interrupt_dump)
    with pytest.raises(KeyboardInterrupt):
        arc.mark_complete("p1", "https://redgifs.com/watch/x")

    assert not tmp_file.exists()
    assert archive_file.read_text(encoding="utf-8") == corrupt_payload
    assert not bak_file.exists()

    monkeypatch.undo()
    arc.mark_complete("p1", "https://redgifs.com/watch/x")
    assert bak_file.read_text(encoding="utf-8") == corrupt_payload
    assert DownloadArchive(tmp_path).is_post_complete("p1")
