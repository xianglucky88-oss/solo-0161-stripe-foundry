"""清单与槽移交 -> 自包含归档的交接门面。

归档格式实现见 :mod:`stripefoundry.archive`，同位置原子替换见
:mod:`stripefoundry.checkpoint`。
"""

from .archive import (
    MAGIC,
    ARCHIVE_VERSION,
    Archive,
    ArchiveDecoder,
    ArchiveWriter,
    build_archive,
    diagnose_archive,
    parse_archive,
    recover_archive,
    verify_archive,
    write_archive,
)
from .checkpoint import open_checkpoint, publish_checkpoint

__all__ = [
    "MAGIC",
    "ARCHIVE_VERSION",
    "Archive",
    "ArchiveDecoder",
    "ArchiveWriter",
    "build_archive",
    "diagnose_archive",
    "parse_archive",
    "recover_archive",
    "verify_archive",
    "write_archive",
    "open_checkpoint",
    "publish_checkpoint",
]
