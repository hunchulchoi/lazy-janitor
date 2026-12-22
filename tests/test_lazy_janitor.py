import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import lazy_janitor as org


def make(path: Path, age_days: float, content: str = "x" * 100):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".app":
        (path / "Contents").mkdir(parents=True, exist_ok=True)
        (path / "Contents" / "bin").write_text(content)
    else:
        path.write_text(content)
    t = time.time() - age_days * 86400
    os.utime(path, (t, t))
    return path


def test_scan_and_apply(tmp_path):
    root = tmp_path / "Downloads"; root.mkdir()
    trash = tmp_path / "Trash"; trash.mkdir()
    history = tmp_path / "history.json"
    make(root / "보고서.pdf", 30)
    make(root / "old.dmg", 45)       # 오래된 설치파일 -> 휴지통
    make(root / "new.dmg", 10)       # 설치파일 폴더로
    make(root / "OldApp.app", 60)    # 오래된 앱 번들 -> 휴지통
    make(root / "recent.txt", 1)     # 최근 7일 제외
    make(root / "down.crdownload", 60)  # 다운로드 중 제외
    (root / "폴더").mkdir()

    items = org.scan(root, exclude_recent_days=7, trash_installer_days=30)
    got = {i["path"].name: i["action"] for i in items}
    assert got == {
        "보고서.pdf": "move",
        "old.dmg": "trash",
        "new.dmg": "move",
        "OldApp.app": "trash",
    }

    moved, failed = org.apply_plan(root, items, history_path=history,
                                   trash_dir=trash)
    assert len(moved) == 4 and not failed
    assert (trash / "old.dmg").exists()
    assert (trash / "OldApp.app").exists()
    assert (root / "_정리" / "설치파일" / "new.dmg").exists()
    assert (root / "recent.txt").exists()


def test_name_collision_and_undo(tmp_path):
    root = tmp_path / "Downloads"; root.mkdir()
    trash = tmp_path / "Trash"; trash.mkdir()
    history = tmp_path / "history.json"
    make(root / "보고서.pdf", 30)
    dest = root / "_정리" / "문서"; dest.mkdir(parents=True)
    (dest / "보고서.pdf").write_text("existing")

    items = org.scan(root, exclude_recent_days=7)
    moved, failed = org.apply_plan(root, items, history_path=history,
                                   trash_dir=trash)
    assert len(moved) == 1 and not failed
    assert (dest / "보고서 (1).pdf").exists()
    assert (dest / "보고서.pdf").read_text() == "existing"

    restored, failed = org.undo_last(history_path=history)
    assert restored == 1 and not failed
    assert (root / "보고서.pdf").exists()


def test_trash_management(tmp_path):
    trash = tmp_path / "Trash"; trash.mkdir()
    make(trash / "ancient.bin", 90)
    make(trash / "fresh.bin", 1)

    items = org.list_trash(trash)
    assert len(items) == 2

    deleted, freed, failed = org.empty_trash(trash, older_than_days=30)
    assert deleted == 1 and not failed
    assert not (trash / "ancient.bin").exists()
    assert (trash / "fresh.bin").exists()


def test_apps(tmp_path):
    apps_dir = tmp_path / "Applications"; apps_dir.mkdir()
    trash = tmp_path / "Trash"; trash.mkdir()
    history = tmp_path / "history.json"
    make(apps_dir / "Big.app", 5, "x" * 5000)
    make(apps_dir / "Small.app", 5, "x" * 10)

    apps = org.list_apps([apps_dir])
    assert [a["name"] for a in apps] == ["Big", "Small"]

    moved, failed = org.move_to_trash([apps[0]["path"]],
                                      history_path=history, trash_dir=trash)
    assert len(moved) == 1 and not failed
    assert (trash / "Big.app").exists()

    restored, failed = org.undo_last(history_path=history)
    assert restored == 1 and not failed
    assert (apps_dir / "Big.app").exists()


def test_update_check(tmp_path):
    assert org.extract_version('version = "1.5.0"') == "1.5.0"
    assert org.extract_version("no version here") is None
    newer = org.check_for_update(fetcher=lambda: 'version = "99.0.0"')
    assert newer == "99.0.0"
    same = org.check_for_update(
        fetcher=lambda: f'version = "{org.VERSION}"')
    assert same is None
    broken = org.check_for_update(
        fetcher=lambda: (_ for _ in ()).throw(OSError("offline")))
    assert broken is None
