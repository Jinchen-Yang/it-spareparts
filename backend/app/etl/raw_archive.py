"""按内容摘要归档和核验上传原件，供通用导入、批量传输及返件导入共用。"""

import hashlib
import logging
import os
import re
import stat
import tempfile
from contextlib import contextmanager

from app.config import get_settings

_ARCHIVE_HASH_RE = re.compile(r"[0-9a-f]{64}")
_ARCHIVE_ERROR_MESSAGE = "原始文件归档失败"
# 归档暂存文件统一用可辨认的名字：进程在暂存→原子替换之间死掉留下的残片，
# 由 raw_archive_gc 按 mtime 超过一天回收（正式归档是 {sha256}.xlsx，永不冲突）。
ARCHIVE_STAGING_PREFIX = "staging-"
ARCHIVE_STAGING_SUFFIX = ".part"
_log = logging.getLogger(__name__)


class ArchiveError(RuntimeError):
    """原始文件无法安全归档。"""

    def __init__(self):
        super().__init__(_ARCHIVE_ERROR_MESSAGE)


class _ArchiveDestinationChanged(Exception):
    pass


def _archive_digest(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        while chunk := source.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _open_archive_temp(fd: int):
    return os.fdopen(fd, "wb")


def _close_archive_fd(fd: int) -> None:
    os.close(fd)


@contextmanager
def _archive_temp_writer(fd: int):
    """接管 mkstemp 的描述符。清理失败时保留首次打开、写入或关闭错误。"""
    try:
        handle = _open_archive_temp(fd)
    except BaseException:
        try:
            _close_archive_fd(fd)
        except Exception:
            _log.warning("archive temporary fd close failed")
        raise
    try:
        yield handle
        handle.close()
    except BaseException:
        try:
            handle.close()
        except Exception:
            _log.warning("archive temporary file close failed")
        raise


def _archive_lstat(path: str) -> os.stat_result:
    return os.lstat(path)


def _archive_digest_regular(path: str, expected_stat: os.stat_result) -> str:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        opened_stat = os.fstat(fd)
        if not stat.S_ISREG(opened_stat.st_mode):
            raise ArchiveError()
        if (opened_stat.st_dev, opened_stat.st_ino) != (
            expected_stat.st_dev,
            expected_stat.st_ino,
        ):
            raise _ArchiveDestinationChanged()
        digest = hashlib.sha256()
        while chunk := os.read(fd, 1 << 20):
            digest.update(chunk)
        try:
            current_stat = _archive_lstat(path)
        except FileNotFoundError:
            raise _ArchiveDestinationChanged()
        if not stat.S_ISREG(current_stat.st_mode):
            raise ArchiveError()
        if (current_stat.st_dev, current_stat.st_ino) != (
            opened_stat.st_dev,
            opened_stat.st_ino,
        ):
            raise _ArchiveDestinationChanged()
    except Exception:
        try:
            _close_archive_fd(fd)
        except Exception:
            _log.warning("archive destination fd close failed", exc_info=True)
        raise
    _close_archive_fd(fd)
    return digest.hexdigest()


def _copy_archive_chunks(source_path: str, temp_file) -> str:
    digest = hashlib.sha256()
    with open(source_path, "rb") as source:
        while chunk := source.read(1 << 20):
            temp_file.write(chunk)
            digest.update(chunk)
    return digest.hexdigest()


def _flush_archive_temp(temp_file) -> None:
    temp_file.flush()


def _fsync_archive_temp(temp_file) -> None:
    os.fsync(temp_file.fileno())


def _replace_archive_temp(temp_path: str, dest_path: str) -> None:
    os.replace(temp_path, dest_path)


def _remove_archive_temp(temp_path: str) -> None:
    os.remove(temp_path)


def _archive(src_path: str, file_hash: str) -> str:
    if _ARCHIVE_HASH_RE.fullmatch(file_hash) is None:
        raise ArchiveError()

    settings = get_settings()
    dest = os.path.join(settings.raw_file_dir, f"{file_hash}.xlsx")
    try:
        if _archive_digest(src_path) != file_hash:
            raise ArchiveError()
        os.makedirs(settings.raw_file_dir, exist_ok=True)
        for _ in range(4):
            try:
                destination_stat = _archive_lstat(dest)
            except FileNotFoundError:
                break
            if not stat.S_ISREG(destination_stat.st_mode):
                raise ArchiveError()
            try:
                destination_hash = _archive_digest_regular(dest, destination_stat)
            except _ArchiveDestinationChanged:
                continue
            if destination_hash == file_hash:
                # 复用即重新引用：刷新 mtime 让这个 blob 重新进入 GC 宽限期，否则
                # 只预览未应用留下的旧孤儿会在预览→应用窗口里被当孤儿回收。
                os.utime(dest, follow_symlinks=False)
                return dest
            _log.warning("corrupt raw archive will be repaired")
            break
        else:
            raise ArchiveError()
    except ArchiveError:
        raise
    except Exception as exc:
        raise ArchiveError() from exc

    temp_path: str | None = None
    try:
        fd, temp_path = tempfile.mkstemp(
            dir=settings.raw_file_dir,
            prefix=ARCHIVE_STAGING_PREFIX,
            suffix=ARCHIVE_STAGING_SUFFIX,
        )
        with _archive_temp_writer(fd) as temp_file:
            copied_hash = _copy_archive_chunks(src_path, temp_file)
            if copied_hash != file_hash:
                raise ArchiveError()
            _flush_archive_temp(temp_file)
            _fsync_archive_temp(temp_file)
        _replace_archive_temp(temp_path, dest)
        temp_path = None
        return dest
    except Exception as exc:
        if temp_path is not None:
            try:
                _remove_archive_temp(temp_path)
            except FileNotFoundError:
                pass
            except Exception:
                _log.warning("archive temporary file cleanup failed", exc_info=True)
        if isinstance(exc, ArchiveError):
            raise
        raise ArchiveError() from exc


def archive_bytes(data: bytes, file_hash: str) -> str:
    """内存中的上传原件按内容寻址归档，返回存储路径。

    与 ``run_import`` 走同一个 ``_archive``（临时文件 → 校验 sha256 → fsync →
    原子替换 → 已存在同 hash 文件即复用），供只读字节、不落临时上传文件的
    网关（全项目批量传输预览）复用，不另抄一份归档逻辑。
    """

    settings = get_settings()
    temp_path: str | None = None
    try:
        os.makedirs(settings.raw_file_dir, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(
            dir=settings.raw_file_dir,
            prefix=ARCHIVE_STAGING_PREFIX,
            suffix=ARCHIVE_STAGING_SUFFIX,
        )
        with _archive_temp_writer(fd) as handle:
            handle.write(data)
    except OSError as exc:
        raise ArchiveError() from exc
    else:
        return _archive(temp_path, file_hash)
    finally:
        if temp_path is not None:
            try:
                os.remove(temp_path)
            except FileNotFoundError:
                pass
            except Exception:
                _log.warning("archive upload temporary cleanup failed")


def verify_archive(storage_path: str, file_hash: str) -> None:
    """核验已归档原件仍是 sha256 与 ``file_hash`` 相符的普通文件，否则 ``ArchiveError``。

    供把 ``storage_path`` 钉进 ``sys_raw_file`` 的写入方在同一事务里调用：预览到
    应用之间原件若被回收 / 换成软链 / 改写，登记行宁可不落。
    """

    if _ARCHIVE_HASH_RE.fullmatch(file_hash) is None or not storage_path:
        raise ArchiveError()
    try:
        current_stat = _archive_lstat(storage_path)
        if not stat.S_ISREG(current_stat.st_mode):
            raise ArchiveError()
        digest = _archive_digest_regular(storage_path, current_stat)
    except ArchiveError:
        raise
    except Exception as exc:
        raise ArchiveError() from exc
    if digest != file_hash:
        raise ArchiveError()
