import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.core.management.base import CommandError


def digest(path):
    value = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def database_options():
    database = settings.DATABASES["default"]
    engine = database["ENGINE"].rsplit(".", 1)[-1]
    if engine not in {"sqlite3", "postgresql"}:
        raise CommandError("Backup supports SQLite and PostgreSQL only.")
    return engine, database


def pg_command(program, database_name, *args):
    if not shutil.which(program):
        raise CommandError(f"Install PostgreSQL client tools ({program}) matching your server major version.")
    _engine, config = database_options()
    environment = os.environ.copy()
    environment["PGPASSWORD"] = str(config.get("PASSWORD", ""))
    environment["PGCONNECT_TIMEOUT"] = "10"
    command = [program, "--no-password", "--dbname", str(database_name)]
    for key, option in (("HOST", "--host"), ("PORT", "--port"), ("USER", "--username")):
        if config.get(key):
            command.extend([option, str(config[key])])
    try:
        subprocess.run([*command, *map(str, args)], env=environment, check=True, capture_output=True, timeout=1800)
    except subprocess.CalledProcessError as exc:
        raise CommandError(f"{program} failed. Check the target, client version and database permissions (exit {exc.returncode}).") from exc
    except subprocess.TimeoutExpired as exc:
        raise CommandError(f"{program} exceeded the 30-minute backup/restore timeout.") from exc


def create_backup(output, database_name=None, media_root=None):
    output = Path(output).expanduser().resolve()
    if output.exists():
        raise CommandError("The output already exists. Choose a new backup filename.")
    output.parent.mkdir(parents=True, exist_ok=True)
    engine, config = database_options()
    database_name = database_name or config["NAME"]
    media_root = Path(media_root or settings.MEDIA_ROOT).resolve()
    with tempfile.TemporaryDirectory(prefix="folio-backup-") as directory:
        staging = Path(directory)
        db_file = staging / ("database.sqlite3" if engine == "sqlite3" else "database.dump")
        if engine == "sqlite3":
            db_path = Path(database_name).resolve()
            if not db_path.is_file():
                raise CommandError("The SQLite database does not exist.")
            with sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True) as source, sqlite3.connect(db_file) as target:
                source.backup(target)
        else:
            pg_command("pg_dump", database_name, "--format=custom", "--no-owner", "--no-acl", "--file", db_file)
        files = {db_file.name: db_file}
        if media_root.exists():
            for path in sorted(media_root.rglob("*")):
                if path.is_symlink():
                    raise CommandError("Media contains a symbolic link; replace it with a regular file before backup.")
                if path.is_file():
                    relative = Path("media") / path.relative_to(media_root)
                    destination = staging / relative
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, destination)
                    files[relative.as_posix()] = destination
        manifest = {
            "format": "folio-backup", "version": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "engine": engine, "database_file": db_file.name,
            "files": {name: {"sha256": digest(path), "bytes": path.stat().st_size} for name, path in files.items()},
        }
        temporary = output.with_name(output.name + "." + uuid4().hex + ".tmp")
        try:
            temporary.touch(mode=0o600, exist_ok=False)
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("manifest.json", json.dumps(manifest, indent=2))
                for name, path in files.items():
                    archive.write(path, name)
            temporary.chmod(0o600)
            os.replace(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)
    return manifest


def unpack_verified(archive_path, target):
    target = Path(target).resolve()
    try:
        with zipfile.ZipFile(archive_path) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)) or "manifest.json" not in names:
                raise CommandError("Invalid backup inventory.")
            manifest = json.loads(archive.read("manifest.json"))
            if manifest.get("format") != "folio-backup" or manifest.get("version") != 1:
                raise CommandError("Unsupported backup format.")
            expected = set(manifest["files"]) | {"manifest.json"}
            if set(names) != expected or manifest["database_file"] not in manifest["files"]:
                raise CommandError("Backup contents do not match the manifest.")
            for name in names:
                destination = (target / name).resolve()
                if not destination.is_relative_to(target) or Path(name).is_absolute() or "\\" in name:
                    raise CommandError("Unsafe path in backup.")
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as source, destination.open("wb") as output:
                    shutil.copyfileobj(source, output)
            for name, entry in manifest["files"].items():
                path = target / name
                if path.stat().st_size != entry["bytes"] or digest(path) != entry["sha256"]:
                    raise CommandError(f"Checksum mismatch: {name}")
            return manifest
    except (OSError, zipfile.BadZipFile, KeyError, TypeError, ValueError) as exc:
        raise CommandError("The backup is unreadable or has an invalid manifest.") from exc


def restore_backup(archive_path, target_db, target_media, safety_dir, allow_current=False):
    engine, config = database_options()
    target_media = Path(target_media).expanduser().resolve()
    safety_dir = Path(safety_dir).expanduser().resolve()
    if target_media == target_media.parent:
        raise CommandError("The media target cannot be a filesystem root.")
    current = str(Path(config["NAME"]).resolve()) if engine == "sqlite3" else str(config["NAME"])
    normalized_target = str(Path(target_db).expanduser().resolve()) if engine == "sqlite3" else str(target_db)
    protected = [Path(archive_path).expanduser().resolve(), safety_dir, Path(settings.BASE_DIR).resolve()]
    if engine == "sqlite3":
        protected.append(Path(normalized_target))
    if any(path == target_media or path.is_relative_to(target_media) for path in protected):
        raise CommandError("The media target must not contain the project, database, source archive or safety backups.")
    if not allow_current and (normalized_target == current or target_media == Path(settings.MEDIA_ROOT).resolve()):
        raise CommandError("Use an isolated target. Restoring the configured database/media requires --allow-current and maintenance mode.")
    with tempfile.TemporaryDirectory(prefix="folio-restore-") as directory:
        staging = Path(directory)
        manifest = unpack_verified(archive_path, staging)
        if manifest["engine"] != engine:
            raise CommandError("The backup database engine differs from the configured engine.")
        db_file = staging / manifest["database_file"]
        if engine == "sqlite3":
            with sqlite3.connect(db_file) as restored:
                if restored.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise CommandError("SQLite integrity check failed.")
        target_exists = Path(normalized_target).exists() if engine == "sqlite3" else True
        safety_dir.mkdir(parents=True, exist_ok=True)
        safety = safety_dir / f"before-restore-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid4().hex[:8]}.zip"
        if target_exists:
            create_backup(safety, normalized_target, target_media)
        elif target_media.exists() and any(target_media.iterdir()):
            raise CommandError("A new database target requires an empty media target; use a new directory.")
        target_media.parent.mkdir(parents=True, exist_ok=True)
        prepared_media = target_media.with_name(target_media.name + ".restoring-" + uuid4().hex)
        shutil.copytree(staging / "media", prepared_media) if (staging / "media").exists() else prepared_media.mkdir()
        old_media = target_media.with_name(target_media.name + ".previous-" + uuid4().hex)
        try:
            if engine == "sqlite3":
                target_path = Path(normalized_target)
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.touch(mode=0o600, exist_ok=True)
                with sqlite3.connect(db_file) as source, sqlite3.connect(target_path) as destination:
                    source.backup(destination)
                target_path.chmod(0o600)
            else:
                pg_command("pg_restore", normalized_target, "--clean", "--if-exists", "--no-owner", "--no-acl", "--exit-on-error", "--single-transaction", db_file)
            if target_media.exists():
                os.replace(target_media, old_media)
            os.replace(prepared_media, target_media)
        finally:
            if prepared_media.exists():
                shutil.rmtree(prepared_media)
        if old_media.exists():
            shutil.rmtree(old_media)
        return safety if target_exists else None
