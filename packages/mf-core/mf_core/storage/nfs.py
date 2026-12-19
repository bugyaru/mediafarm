"""NFS-бэкенд поверх libnfs (ctypes-привязка). NFSv3 и v4, авто-выбор версии.

Пути внутри экспорта — абсолютные ("/a/b"), как требует libnfs; self.prefix
из URI подставляется в начало. Отсутствующий в образе libnfs виден при
подключении как StorageError с текстом (registry регистрирует бэкенд всегда —
KeyError больше невозможен).
"""
from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import threading
from collections.abc import AsyncIterator

from mf_core.errors import SourceInvalidError, StorageError
from mf_core.storage.base import Backend, Entry
from mf_core.storage.libnfs_ctypes import (
    NF3DIR,
    DirEntry,
    NfsClient,
    NfsStat64,
    connect_auto,
)

# Кэш клиентов: (host, export, versions) -> NfsClient (одно TCP-соединение на шару)
_CLIENTS: dict[tuple[str, str, tuple[int, ...]], NfsClient] = {}
_LOCK = threading.Lock()

_S_IFDIR = 0o040000
_S_IFMT = 0o170000


def _is_dir_mode(mode: int) -> bool:
    return mode & _S_IFMT == _S_IFDIR


def _is_stale(e: OSError) -> bool:
    """ESTALE — filehandle протух (ребут/смена fsid на сервере). Лечится remount."""
    return getattr(e, "errno", None) == errno.ESTALE


class NfsBackend(Backend):
    kind = "nfs"

    def __init__(self, row, creds=None):
        super().__init__(row, creds)
        from urllib.parse import unquote, urlsplit
        u = urlsplit(row.base_uri)
        self.host = u.hostname or ""
        full = unquote(u.path).strip("/")
        # экспорт по умолчанию — весь путь URI (NFSv3 MOUNT требует точного
        # пути экспорта); подпапку внутри экспорта задают опцией "export"
        exp = str(self.options.get("export", "")).strip("/")
        if exp:
            if not (full == exp or full.startswith(exp + "/")):
                raise StorageError(
                    f"NFS export {exp!r} не является префиксом пути {full!r}")
            self.export = "/" + exp
            self.prefix = full[len(exp):].strip("/")
        else:
            self.export = "/" + full if full else "/"
            self.prefix = ""
        if not self.host or self.export == "/":
            raise StorageError(f"некорректный NFS URI: {row.base_uri}")
        self._versions = self._parse_vers(self.options.get("vers", "auto"))
        self._timeout_ms = int(float(self.options.get("timeout_s", 30)) * 1000)
        self._key = (self.host, self.export, self._versions)

    @staticmethod
    def _parse_vers(value) -> tuple[int, ...]:
        v = str(value).lower().strip()
        if v in ("auto", "3/4", "4/3", ""):
            return (4, 3)
        if v in ("4", "v4", "4.0"):
            return (4,)
        if v in ("3", "v3"):
            return (3,)
        raise StorageError(f"NFS vers={value!r}: ожидалось auto|3|4")

    # ---------- клиент + ESTALE-повтор ----------

    def _get_client(self) -> NfsClient:
        with _LOCK:
            client = _CLIENTS.get(self._key)
            if client is None:
                client = connect_auto(
                    self.host, self.export,
                    versions=self._versions, timeout_ms=self._timeout_ms)
                _CLIENTS[self._key] = client
            return client

    def _run(self, fn, *args):
        """Поточное тело: один remount+retry на протухший filehandle."""
        client = self._get_client()
        try:
            return fn(client, *args)
        except OSError as e:
            if not _is_stale(e):
                raise
            client.remount()
            return fn(client, *args)

    # ---------- пути (абсолютные внутри экспорта, как требует libnfs) ----------

    def _path(self, path: str) -> str:
        rel = str(path).strip("/")
        full = "/".join(p for p in (self.prefix, rel) if p)
        return "/" + full

    def _rel(self, full_path: str) -> str:
        p = full_path.lstrip("/")
        if self.prefix and p.startswith(self.prefix + "/"):
            return p[len(self.prefix) + 1:]
        return p

    # ---------- Entry ----------

    def _mk_stat(self, full_path: str, st: NfsStat64) -> Entry:
        rel = self._rel(full_path)
        return Entry(
            path=rel, uri=self.uri(rel), size=int(st.size),
            mtime=float(st.mtime) + float(st.mtime_nsec) / 1e9,
            is_dir=_is_dir_mode(int(st.mode)),
            extra={"inode": int(st.ino), "mode": int(st.mode)},
        )

    def _mk_dirent(self, full_dir: str, d: DirEntry) -> Entry:
        full = f"{full_dir}/{d.name}"
        rel = self._rel(full)
        return Entry(
            path=rel, uri=self.uri(rel), size=d.size, mtime=d.mtime,
            is_dir=(d.type == NF3DIR),
            extra={"inode": d.inode},
        )

    # ---------- Backend API ----------

    async def stat(self, path: str) -> Entry:
        full = self._path(path)
        try:
            st = await asyncio.to_thread(self._run, _stat, full)
        except FileNotFoundError as e:
            raise SourceInvalidError(f"не найдено: {self.uri(path)}") from e
        except OSError as e:
            raise StorageError(f"NFS stat {path}: {e}") from e
        return self._mk_stat(full, st)

    async def list(self, path: str = "", recursive: bool = False) -> AsyncIterator[Entry]:
        def _scan() -> list[Entry]:
            out: list[Entry] = []
            stack = [self._path(path)]
            while stack:
                cur = stack.pop()
                try:
                    entries = self._run(_listdir, cur)
                except OSError:
                    continue  # пропал каталог гонки — как в старой версии
                for d in entries:
                    if d.type == NF3DIR:
                        if recursive:
                            stack.append(f"{cur}/{d.name}")
                        continue
                    e = self._mk_dirent(cur, d)
                    if e.size == 0 and e.mtime == 0:
                        # v3 без READDIRPLUS / v4 без атрибутов в каталоге:
                        # уточняем дешёвым stat'ом
                        with contextlib.suppress(OSError):
                            e = self._mk_stat(
                                f"{cur}/{d.name}",
                                self._run(_stat, f"{cur}/{d.name}"))
                    out.append(e)
            return out

        for e in await asyncio.to_thread(_scan):
            yield e

    async def exists(self, path: str) -> bool:
        def _do(c: NfsClient, full: str) -> bool:
            try:
                c.stat(full)
                return True
            except FileNotFoundError:
                return False
        return bool(await asyncio.to_thread(self._run, _do, self._path(path)))

    async def _reader(self, path: str, offset: int) -> AsyncIterator[bytes]:
        fh = await asyncio.to_thread(self._run, _open_read, self._path(path))
        pos = offset
        try:
            while True:
                data = await asyncio.to_thread(
                    self._run, _pread, fh, pos, self.chunk)
                if not data:
                    break
                pos += len(data)
                yield data
        finally:
            await asyncio.to_thread(self._run, _close, fh)

    async def _writer(self, path: str, chunks: AsyncIterator[bytes],
                      size: int | None) -> None:
        fh = await asyncio.to_thread(self._run, _open_write, self._path(path))
        pos = 0
        try:
            async for c in chunks:
                await asyncio.to_thread(self._run, _pwrite, fh, pos, c)
                pos += len(c)
            await asyncio.to_thread(self._run, _fsync, fh)
        finally:
            await asyncio.to_thread(self._run, _close, fh)

    async def _publish(self, tmp: str, final: str, overwrite: bool) -> None:
        def _do(c: NfsClient, src: str, dst: str, ow: bool) -> None:
            if ow:
                with contextlib.suppress(FileNotFoundError):
                    c.unlink(dst)
            c.rename(src, dst)
        await asyncio.to_thread(
            self._run, _do, self._path(tmp), self._path(final), overwrite)

    async def delete(self, path: str) -> None:
        def _do(c: NfsClient, full: str) -> None:
            st = c.stat(full)
            if _is_dir_mode(int(st.mode)):
                c.rmdir(full)
            else:
                c.unlink(full)
        await asyncio.to_thread(self._run, _do, self._path(path))

    async def mkdirs(self, path: str) -> None:
        await asyncio.to_thread(self._run, _mkdirs, self._path(path))

    async def move(self, src: str, dst: str) -> None:
        self._guard_write()

        def _do(c: NfsClient, s: str, d: str) -> None:
            parent = "/".join(d.split("/")[:-1]) or "/"
            if parent != "/":
                _mkdirs(c, parent)
            c.rename(s, d)
        await asyncio.to_thread(self._run, _do, self._path(src), self._path(dst))

    async def close(self) -> None:
        with _LOCK:
            client = _CLIENTS.pop(self._key, None)
        if client is not None:
            client.close()


# ---------- потоковые помощники: первый аргумент — NfsClient ----------

def _stat(c: NfsClient, path: str):
    return c.stat(path)


def _listdir(c: NfsClient, path: str):
    return c.listdir(path)


def _open_read(c: NfsClient, path: str):
    return c.open(path, os.O_RDONLY)


def _open_write(c: NfsClient, path: str):
    return c.open_write(path, truncate=True)


def _pread(c: NfsClient, fh, off: int, n: int):
    return c.pread(fh, off, n)


def _pwrite(c: NfsClient, fh, off: int, data: bytes):
    return c.pwrite(fh, off, data)


def _fsync(c: NfsClient, fh):
    return c.fsync(fh)


def _close(c: NfsClient, fh):
    return c.close_file(fh)


def _mkdirs(c: NfsClient, full_path: str) -> None:
    """Итеративный mkdir -p по абсолютному пути внутри экспорта."""
    cur = ""
    for part in full_path.strip("/").split("/"):
        if not part:
            continue
        cur = f"{cur}/{part}"
        try:
            c.stat(cur)
        except FileNotFoundError:
            with contextlib.suppress(FileExistsError):
                c.mkdir(cur)
