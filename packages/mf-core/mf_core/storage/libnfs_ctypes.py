"""ctypes-привязка к libnfs (синхронный C API). NFS v3 и v4.

libnfs ~4.0 экспортирует синхронные обёртки (nfs_stat64, nfs_pread, ...):
никаких колбэков и pump-циклов — вызов блокирует до RPC-ответа.
Один контекст = один TCP-сокет к (server, export); libnfs не thread-safe
на контексте, поэтому каждый NfsClient сериализует вызовы своим Lock.

Отсутствующий в системе libnfs.so определяется при mount() — ImportError-подобная
ошибка превращается в StorageError с понятным текстом.
"""
from __future__ import annotations

import contextlib
import ctypes
import errno
import os
import threading
from dataclasses import dataclass
from typing import Any

from mf_core.errors import StorageError

# nfs3 ftype3-константы (libnfs нормализует v4 типы к тем же значениям)
NF3REG, NF3DIR = 1, 2

_V3, _V4 = 3, 4

_LIB_NAMES = (
    "libnfs.so.13",   # debian 12 (bookworm), soname 13
    "libnfs.so.12",   # debian 11
    "libnfs.so",
    "libnfs.dylib",   # macOS/brew
)

_lib_lock = threading.Lock()
_lib: ctypes.CDLL | None = None


def load_lib() -> ctypes.CDLL:
    """Ленивая загрузка libnfs; кеш на процесс."""
    global _lib
    if _lib is not None:
        return _lib
    with _lib_lock:
        if _lib is not None:
            return _lib
        last: OSError | None = None
        for name in _LIB_NAMES:
            try:
                lib = ctypes.CDLL(name)
            except OSError as e:
                last = e
                continue
            _decline(lib)
            _lib = lib
            return lib
        raise StorageError(
            "libnfs не найден в системе "
            f"(искали {', '.join(_LIB_NAMES)}): {last}"
        ) from last


PTR = ctypes.c_void_p
I32 = ctypes.c_int
I64 = ctypes.c_int64
U64 = ctypes.c_uint64
CHARP = ctypes.c_char_p


def _sig(lib: ctypes.CDLL, name: str, restype: Any, argtypes: list) -> None:
    fn = getattr(lib, name, None)
    if fn is None:
        raise StorageError(f"libnfs: отсутствует символ {name} (слишком старая версия?)")
    fn.restype = restype
    fn.argtypes = argtypes


def _decline(lib: ctypes.CDLL) -> None:
    _sig(lib, "nfs_init_context", PTR, [])
    _sig(lib, "nfs_destroy_context", None, [PTR])
    _sig(lib, "nfs_set_version", I32, [PTR, I32])
    _sig(lib, "nfs_set_timeout", None, [PTR, I32])
    _sig(lib, "nfs_set_autoreconnect", None, [PTR, I32])
    _sig(lib, "nfs_mount", I32, [PTR, CHARP, CHARP])
    _sig(lib, "nfs_umount", I32, [PTR])
    _sig(lib, "nfs_get_error", CHARP, [PTR])
    _sig(lib, "nfs_stat64", I32, [PTR, CHARP, PTR])
    _sig(lib, "nfs_opendir", I32, [PTR, CHARP, PTR])
    _sig(lib, "nfs_readdir", PTR, [PTR, PTR])
    _sig(lib, "nfs_closedir", None, [PTR, PTR])
    _sig(lib, "nfs_open", I32, [PTR, CHARP, I32, PTR])
    _sig(lib, "nfs_creat", I32, [PTR, CHARP, I32, PTR])
    _sig(lib, "nfs_close", I32, [PTR, PTR])
    _sig(lib, "nfs_pread", I32, [PTR, PTR, U64, U64, PTR])
    _sig(lib, "nfs_pwrite", I32, [PTR, PTR, U64, U64, CHARP])
    _sig(lib, "nfs_fsync", I32, [PTR, PTR])
    _sig(lib, "nfs_ftruncate", I32, [PTR, PTR, U64])
    _sig(lib, "nfs_unlink", I32, [PTR, CHARP])
    _sig(lib, "nfs_rename", I32, [PTR, CHARP, CHARP])
    _sig(lib, "nfs_mkdir", I32, [PTR, CHARP])
    _sig(lib, "nfs_rmdir", I32, [PTR, CHARP])


class NfsDirent(ctypes.Structure):
    """struct nfsdirent (layout libnfs 4.x, LP64)."""
    _fields_ = [
        ("next", ctypes.c_void_p),
        ("name", ctypes.c_char_p),
        ("inode", U64),
        ("type", ctypes.c_uint32),
        ("mode", ctypes.c_uint32),
        ("size", U64),
        ("atime_sec", ctypes.c_long), ("atime_usec", ctypes.c_long),
        ("mtime_sec", ctypes.c_long), ("mtime_usec", ctypes.c_long),
        ("ctime_sec", ctypes.c_long), ("ctime_usec", ctypes.c_long),
        ("uid", ctypes.c_uint32), ("gid", ctypes.c_uint32),
        ("nlink", ctypes.c_uint32),
        ("dev", U64), ("rdev", U64), ("blksize", U64), ("blocks", U64),
        ("used", U64),
        ("atime_nsec", ctypes.c_uint32),
        ("mtime_nsec", ctypes.c_uint32),
        ("ctime_nsec", ctypes.c_uint32),
    ]


class NfsStat64(ctypes.Structure):
    """struct nfs_stat_64: все поля фиксированно uint64, ABI-стабильно."""
    _fields_ = [
        ("dev", U64), ("ino", U64), ("mode", U64), ("nlink", U64),
        ("uid", U64), ("gid", U64), ("rdev", U64), ("size", U64),
        ("blksize", U64), ("blocks", U64),
        ("atime", U64), ("mtime", U64), ("ctime", U64),
        ("atime_nsec", U64), ("mtime_nsec", U64), ("ctime_nsec", U64),
        ("used", U64),
    ]


@dataclass(frozen=True, slots=True)
class DirEntry:
    name: str
    type: int      # NF3REG / NF3DIR / ...
    size: int
    mtime: float
    inode: int


def _err_str(ctx: ctypes.c_void_p | None) -> str:
    if ctx is None:
        return ""
    lib = _lib if _lib is not None else load_lib()
    raw = lib.nfs_get_error(ctx)
    return (raw or b"").decode("utf-8", "replace")


def _raise(rc: int, ctx: ctypes.c_void_p | None, op: str, path: str = "") -> None:
    """rc<0 → FileNotFoundError/FileExistsError для ходовых кодов, иначе NfsError."""
    code = -rc
    where = f"{op} {path!r}" if path else op
    detail = _err_str(ctx)
    if code in (errno.ENOENT, errno.ENOTDIR, errno.ESTALE):
        raise FileNotFoundError(code, f"{where}: {detail}")
    if code == errno.EEXIST:
        raise FileExistsError(code, f"{where}: {detail}")
    if code == errno.ENOTEMPTY:
        raise OSError(code, f"{where}: {detail}")
    raise NfsError(code, f"{where}: {detail}")


class NfsError(StorageError):
    def __init__(self, errno_code: int, message: str):
        super().__init__(message)
        self.errno_code = errno_code


class NfsClient:
    """Один примонтированный контекст libnfs (v3 или v4). Тредобезопасен."""

    def __init__(self, host: str, export: str, version: int = 4,
                 timeout_ms: int = 30_000):
        if version not in (_V3, _V4):
            raise StorageError(f"NFS version {version} не поддерживается (3/4)")
        self.host, self.export, self.version = host, export, version
        self._timeout_ms = timeout_ms
        self._lock = threading.RLock()
        self._ctx: ctypes.c_void_p | None = None
        self.mount()

    # ---------- lifecycle ----------

    def mount(self) -> None:
        with self._lock:
            if self._ctx is not None:
                self._unmount_locked()
            lib = load_lib()
            ctx = lib.nfs_init_context()
            if not ctx:
                raise StorageError("NFS: nfs_init_context вернул NULL")
            c = ctypes.c_void_p(ctx)
            lib.nfs_set_timeout(c, self._timeout_ms)
            lib.nfs_set_autoreconnect(c, 3)
            rc = lib.nfs_set_version(c, self.version)
            if rc < 0:
                lib.nfs_destroy_context(c)
                _raise(rc, c, "nfs_set_version")
            rcb = self.export.encode("utf-8", "surrogateescape")
            rc = lib.nfs_mount(c, self.host.encode("ascii"), rcb)
            if rc < 0:
                err = NfsError(-rc, f"NFS mount {self.host}:{self.export} v{self.version}: "
                                    f"{_err_str(c)}")
                lib.nfs_destroy_context(c)
                raise err
            self._ctx = c

    def remount(self) -> None:
        self.mount()  # mount() идемпотентен: старый контекст будет уничтожен

    def close(self) -> None:
        with self._lock:
            if self._ctx is not None:
                self._unmount_locked()

    def _unmount_locked(self) -> None:
        lib = load_lib()
        try:
            lib.nfs_umount(self._ctx)
        finally:
            lib.nfs_destroy_context(self._ctx)
            self._ctx = None

    def _fn(self, name: str):
        return getattr(load_lib(), name)

    # ---------- primitives (все под self._lock) ----------

    def stat(self, path: str) -> NfsStat64:
        st = NfsStat64()
        with self._lock:
            rc = self._fn("nfs_stat64")(self._ctx, self._b(path), ctypes.byref(st))
            if rc < 0:
                _raise(rc, self._ctx, "stat", path)
        return st

    def listdir(self, path: str) -> list[DirEntry]:
        out: list[DirEntry] = []
        with self._lock:
            handle = ctypes.c_void_p()
            rc = self._fn("nfs_opendir")(self._ctx, self._b(path), ctypes.byref(handle))
            if rc < 0:
                _raise(rc, self._ctx, "opendir", path)
            try:
                readdir = self._fn("nfs_readdir")
                while True:
                    p = readdir(self._ctx, handle)
                    if not p:
                        break
                    d = ctypes.cast(p, ctypes.POINTER(NfsDirent)).contents
                    if not d.name:
                        continue
                    name = d.name.decode("utf-8", "surrogateescape")
                    if name in (".", ".."):
                        continue
                    out.append(DirEntry(
                        name=name, type=int(d.type), size=int(d.size),
                        mtime=float(d.mtime_sec) + float(d.mtime_nsec) / 1e9,
                        inode=int(d.inode),
                    ))
            finally:
                self._fn("nfs_closedir")(self._ctx, handle)
        return out

    # --- файлы ---

    def open(self, path: str, flags: int) -> ctypes.c_void_p:
        fh = ctypes.c_void_p()
        with self._lock:
            rc = self._fn("nfs_open")(self._ctx, self._b(path),
                                      ctypes.c_int(flags), ctypes.byref(fh))
            if rc < 0:
                _raise(rc, self._ctx, "open", path)
            return fh

    def creat(self, path: str, mode: int = 0o644) -> ctypes.c_void_p:
        fh = ctypes.c_void_p()
        with self._lock:
            rc = self._fn("nfs_creat")(self._ctx, self._b(path),
                                       ctypes.c_int(mode), ctypes.byref(fh))
            if rc < 0:
                _raise(rc, self._ctx, "creat", path)
            return fh

    def open_write(self, path: str, truncate: bool = True) -> ctypes.c_void_p:
        """O_WRONLY|O_CREAT для записи с нуля.

        v3-OPEN без CREATE/TRUNCATE в протоколе, поэтому после открытия
        безусловно усекаем до 0 — остатки от упавшей предыдущей передачи
        опаснее лишнего RPC.
        """
        with self._lock:
            try:
                fh = self.open(path, os.O_WRONLY | os.O_CREAT)
            except FileNotFoundError:
                fh = self.creat(path)
            if truncate:
                with contextlib.suppress(NfsError):
                    # сервер не даёт SETATTR size — пишем поверх
                    self.ftruncate(fh, 0)
            return fh

    def close_file(self, fh: ctypes.c_void_p) -> None:
        with self._lock:
            if self._ctx is None:
                return
            self._fn("nfs_close")(self._ctx, fh)

    def pread(self, fh: ctypes.c_void_p, offset: int, count: int) -> bytes:
        buf = ctypes.create_string_buffer(count)
        with self._lock:
            rc = self._fn("nfs_pread")(self._ctx, fh,
                                       ctypes.c_ulonglong(offset),
                                       ctypes.c_ulonglong(count), buf)
            if rc < 0:
                _raise(rc, self._ctx, "pread")
            return buf.raw[:rc]

    def pwrite(self, fh: ctypes.c_void_p, offset: int, data: bytes) -> int:
        with self._lock:
            rc = self._fn("nfs_pwrite")(self._ctx, fh,
                                        ctypes.c_ulonglong(offset),
                                        ctypes.c_ulonglong(len(data)), data)
            if rc < 0:
                _raise(rc, self._ctx, "pwrite")
            return rc

    def fsync(self, fh: ctypes.c_void_p) -> None:
        with self._lock:
            rc = self._fn("nfs_fsync")(self._ctx, fh)
            if rc < 0:
                _raise(rc, self._ctx, "fsync")

    def ftruncate(self, fh: ctypes.c_void_p, size: int) -> None:
        with self._lock:
            rc = self._fn("nfs_ftruncate")(self._ctx, fh, ctypes.c_ulonglong(size))
            if rc < 0:
                _raise(rc, self._ctx, "ftruncate")

    # --- операции с путями ---

    def mkdir(self, path: str) -> None:
        self._pathop("nfs_mkdir", path, mkdir=True)

    def rmdir(self, path: str) -> None:
        self._pathop("nfs_rmdir", path)

    def unlink(self, path: str) -> None:
        self._pathop("nfs_unlink", path)

    def rename(self, src: str, dst: str) -> None:
        with self._lock:
            rc = self._fn("nfs_rename")(self._ctx, self._b(src), self._b(dst))
            if rc < 0:
                _raise(rc, self._ctx, "rename", f"{src}->{dst}")

    def _pathop(self, fn: str, path: str, mkdir: bool = False) -> None:
        with self._lock:
            rc = self._fn(fn)(self._ctx, self._b(path))
            if rc < 0:
                _raise(rc, self._ctx, fn[5:], path)

    @staticmethod
    def _b(path: str) -> bytes:
        return path.encode("utf-8", "surrogateescape")


def connect_auto(host: str, export: str, *, versions: tuple[int, ...] = (4, 3),
                 timeout_ms: int = 30_000) -> NfsClient:
    """v4, при неудаче v3. Возвращает первый удачно примонтированный клиент."""
    last: Exception | None = None
    for ver in versions:
        try:
            return NfsClient(host, export, version=ver, timeout_ms=timeout_ms)
        except (NfsError, StorageError) as e:
            last = e
            # mount-ошибки сети не переживаем, если это не отказ версии:
            # пробуем следующую версию
            continue
    raise last or StorageError(f"NFS {host}:{export}: не удалось подключиться")
