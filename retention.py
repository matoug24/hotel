"""Owner-only estimate. This module does not remove, move or change any files."""

import os
from datetime import datetime, timezone
from pathlib import Path

from dateutil.relativedelta import relativedelta

import models as m
from dates import get_current_time


def old_archives(folder, cutoff):
    try:
        if not folder.is_dir():
            return None
        total = 0
        for entry in folder.iterdir():
            if (
                entry.is_symlink()
                or not entry.is_dir()
                or not (entry / "manifest.json").is_file()
            ):
                continue
            try:
                created = datetime.strptime(entry.name, "%Y%m%dT%H%M%S.%fZ").replace(
                    tzinfo=timezone.utc
                )
            except ValueError:
                continue
            total += int(created < cutoff)
        return total
    except OSError:
        return None


def estimate(db):
    cutoff = get_current_time() - relativedelta(months=3)
    proofs = db.query(m.GuestAction).filter(
        m.GuestAction.created < cutoff, m.GuestAction.image.is_not(None)
    )
    messages = (
        db.query(m.Outbound)
        .join(m.Notice, m.Notice.id == m.Outbound.notice_id)
        .filter(m.Notice.created < cutoff)
    )
    audits = db.query(m.AuditLog).filter(
        m.AuditLog.timestamp < cutoff.replace(tzinfo=None)
    )
    referenced = {
        Path(url).name
        for model in (m.HeroImage, m.RoomImage)
        for (url,) in db.query(model.image_url)
        if url
    }
    referenced.update(Path(url).name for (url,) in db.query(m.SiteConfig.logo_url) if url)
    referenced.update(f"{name}.{width}.webp" for name in list(referenced) for width in (480, 960))
    photos = 0
    try:
        for file in Path("static/uploads").iterdir():
            if (
                file.is_symlink()
                or not file.is_file()
                or file.name in referenced
                or "_logo." in file.name
            ):
                continue
            if (
                file.suffix.lower() in (".jpg", ".jpeg", ".webp", ".png")
                and file.stat().st_mtime < cutoff.timestamp()
            ):
                photos += 1
    except OSError:
        photos = None
    return dict(
        cutoff=cutoff.date(),
        proofs=proofs.count(),
        messages=messages.count(),
        audits=audits.count(),
        photos=photos,
        backups=old_archives(
            Path(os.environ.get("BACKUP_DIRECTORY", "/var/backups/libyanbooking")),
            cutoff,
        ),
    )
