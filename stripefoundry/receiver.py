"""接收端门面：顺序接收 SFARC 归档、校验恢复并提交到检查点位置。

格式编解码见 :mod:`stripefoundry.archive`，原子位置替换见
:mod:`stripefoundry.checkpoint`。
"""

from .archive import (
    ArchiveError,
    VerifyReport,
    diagnose_archive,
    open_archive,
    receive_archive,
    recover_archive,
    verify_archive,
)
from .checkpoint import (
    CheckpointReader,
    open_checkpoint,
    publish_checkpoint,
    receive_checkpoint,
    try_publish_checkpoint,
)

__all__ = [
    "ArchiveError",
    "VerifyReport",
    "diagnose_archive",
    "open_archive",
    "receive_archive",
    "recover_archive",
    "verify_archive",
    "CheckpointReader",
    "open_checkpoint",
    "publish_checkpoint",
    "receive_checkpoint",
    "try_publish_checkpoint",
]
