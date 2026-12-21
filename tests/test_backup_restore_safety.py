"""Restoring a backup must stay inside this install, and a backup made on one
path must restore into another."""

import json
import shutil
import zipfile
from pathlib import Path

import pytest

from helpers.backup import BackupService


class Upload:
    def __init__(self, path: Path):
        self.path = path

    def save(self, target: str) -> None:
        shutil.copyfile(self.path, target)


def _service(root: Path) -> BackupService:
    service = BackupService()
    service.agent_zero_root = root.as_posix()
    service.base_paths = {service.agent_zero_root: service.agent_zero_root}
    return service


def _archive(path: Path, members: dict[str, str], old_root: str = "/old-a0") -> Path:
    metadata = {
        "environment_info": {"agent_zero_root": old_root},
        "include_patterns": [f"{old_root}/usr/**"],
        "exclude_patterns": [],
        "include_hidden": True,
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("metadata.json", json.dumps(metadata))
        for name, content in members.items():
            archive.writestr(name, content)
    return path


async def _restore(service, archive, **kwargs):
    return await service.restore_backup(
        backup_file=Upload(archive),
        restore_include_patterns=[],
        restore_exclude_patterns=[],
        overwrite_policy="overwrite",
        **kwargs,
    )


@pytest.mark.asyncio
async def test_a_backup_made_here_restores_into_another_install(tmp_path):
    source = tmp_path / "src" / "a0"
    (source / "usr" / "sub").mkdir(parents=True)
    (source / "usr" / "a.txt").write_text("A", encoding="utf-8")
    (source / "usr" / "sub" / "b.txt").write_text("B", encoding="utf-8")
    original = _service(source)
    archive = await original.create_backup(
        include_patterns=[f"{original.agent_zero_root}/usr/**"],
        exclude_patterns=[],
        include_hidden=True,
        backup_name="roundtrip",
    )

    target = tmp_path / "dst" / "a0"
    target.mkdir(parents=True)
    result = await _restore(_service(target), Path(archive))

    assert result["errors"] == []
    assert (target / "usr" / "a.txt").read_text(encoding="utf-8") == "A"
    assert (target / "usr" / "sub" / "b.txt").read_text(encoding="utf-8") == "B"
    assert not (source / "usr" / "restored.txt").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "evil",
    ["old-a0/../../outside.txt", "old-a0/usr/../../../outside.txt", "../outside.txt", "other-drive-or-root/outside.txt"],
)
async def test_an_entry_that_leaves_the_install_stops_the_whole_restore(tmp_path, evil):
    root = tmp_path / "install" / "a0"
    root.mkdir(parents=True)
    archive = _archive(tmp_path / "evil.zip", {"old-a0/usr/ok.txt": "fine", evil: "escaped"})

    with pytest.raises(Exception, match="escapes the restore root"):
        await _restore(_service(root), archive)

    written = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()}
    assert written == {"evil.zip"}  # not even the harmless entry


@pytest.mark.asyncio
async def test_the_preview_marks_an_unsafe_entry_instead_of_failing(tmp_path):
    root = tmp_path / "install" / "a0"
    root.mkdir(parents=True)
    archive = _archive(tmp_path / "evil.zip", {"old-a0/usr/ok.txt": "fine", "old-a0/../../outside.txt": "x"})

    preview = await _service(root).preview_restore(
        backup_file=Upload(archive), restore_include_patterns=[], restore_exclude_patterns=[], overwrite_policy="overwrite"
    )

    assert [f["archive_path"] for f in preview["skipped_files"]] == ["old-a0/../../outside.txt"]
    assert preview["skipped_files"][0]["reason"] == "unsafe_path"
