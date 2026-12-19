"""NFS-бэкенд: проверка логики поверх фейкового libnfs-клиента."""
from __future__ import annotations

import errno
import uuid

import pytest
from mf_core.errors import ConfigInvalidError, SourceInvalidError, StorageError
from mf_core.storage import nfs as nfsmod
from mf_core.storage.base import StorageRow
from mf_core.storage.libnfs_ctypes import (
    DirEntry,
    NfsError,
    NfsStat64,
    _raise,
    load_lib,
)
from mf_core.storage.nfs import NfsBackend

FILE_T, DIR_T = 1, 2


def _mk_stat(size=0, mtime=100.0, is_dir=False, ino=7) -> NfsStat64:
    st = NfsStat64()
    st.size, st.ino = size, ino
    st.mode = 0o040755 if is_dir else 0o100644
    st.mtime = int(mtime)
    st.mtime_nsec = int((mtime - int(mtime)) * 1e9)
    return st


class FakeClient:
    """Мини-ФС: paths абсолютные ('/...'), fh == path."""

    def __init__(self):
        self.files: dict[str, bytearray] = {}
        self.dirs = {"/", "/data"}
        self.mtimes: dict[str, float] = {}
        self.remounts = 0
        self.closed = False
        self.creat_calls: list[str] = []
        self._stale_once = False

    # libnfs-подобное API
    def stat(self, path):
        if self._stale_once:
            self._stale_once = False
            raise FileNotFoundError(errno.ESTALE, "stale filehandle")
        if path in self.dirs:
            return _mk_stat(is_dir=True)
        if path in self.files:
            return _mk_stat(size=len(self.files[path]),
                            mtime=self.mtimes.get(path, 100.0))
        raise FileNotFoundError(errno.ENOENT, "no such file")

    def listdir(self, path):
        if path not in self.dirs:
            raise FileNotFoundError(errno.ENOENT, "no such dir")
        pfx = path.rstrip("/") + "/"
        out = []
        for f, data in self.files.items():
            if f.startswith(pfx) and "/" not in f[len(pfx):]:
                out.append(DirEntry(name=f[len(pfx):], type=FILE_T,
                                    size=len(data),
                                    mtime=self.mtimes.get(f, 100.0), inode=1))
        for d in self.dirs:
            if d.startswith(pfx) and d != path and "/" not in d[len(pfx):]:
                out.append(DirEntry(name=d[len(pfx):], type=DIR_T,
                                    size=0, mtime=100.0, inode=2))
        return out

    def open(self, path, flags):
        if path not in self.files:
            raise FileNotFoundError(errno.ENOENT, "no such file")
        return path

    def open_write(self, path, truncate=True):
        self.creat_calls.append(path)
        if truncate or path not in self.files:
            self.files[path] = bytearray()
        parent = "/" + path.strip("/").rsplit("/", 1)[0]
        if parent != "/" and parent not in self.dirs:
            raise FileNotFoundError(errno.ENOENT, "no parent dir")
        return path

    def pread(self, fh, off, count):
        return bytes(self.files[fh][off:off + count])

    def pwrite(self, fh, off, data):
        buf = self.files[fh]
        end = off + len(data)
        if len(buf) < end:
            buf.extend(b"\0" * (end - len(buf)))
        buf[off:end] = data
        return len(data)

    def fsync(self, fh):
        return 0

    def close_file(self, fh):
        return 0

    def unlink(self, path):
        if path not in self.files:
            raise FileNotFoundError(errno.ENOENT, "no such file")
        del self.files[path]

    def rmdir(self, path):
        if path not in self.dirs:
            raise NotADirectoryError(errno.ENOTDIR, "no such dir")
        if any(x.startswith(path.rstrip("/") + "/")
               for x in self.dirs | set(self.files)):
            raise OSError(errno.ENOTEMPTY, "not empty")
        self.dirs.discard(path)

    def mkdir(self, path):
        if path in self.dirs:
            raise FileExistsError(errno.EEXIST, "exists")
        parent = "/" + path.strip("/").rsplit("/", 1)[0]
        if parent not in self.dirs:
            raise FileNotFoundError(errno.ENOENT, "no parent")
        self.dirs.add(path)

    def rename(self, src, dst):
        if src in self.files:
            self.files[dst] = self.files.pop(src)
        elif src in self.dirs:
            self.dirs.discard(src)
            self.dirs.add(dst)
            for p in [x for x in self.dirs if x.startswith(dst + "/")]:
                self.dirs.discard(p)
                self.dirs.add(dst + p[len(dst):])
            for p in [x for x in self.files if x.startswith(dst + "/")]:
                self.files[dst + p[len(dst):]] = self.files.pop(p)
        else:
            raise FileNotFoundError(errno.ENOENT, "no such")

    def remount(self):
        self.remounts += 1

    def close(self):
        self.closed = True


@pytest.fixture
def fake(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(nfsmod, "_CLIENTS", {})

    def make(options=None, base=None, read_only=False):
        if base is None:
            # классика: export=share, внутри него рабочая папка data
            base, options = "nfs://nas1/share/data", {"export": "share",
                                                      **(options or {})}
        row = StorageRow(id=uuid.uuid4(), name="nfs-test", kind="nfs",
                         base_uri=base, options=options or {},
                         read_only=read_only)
        be = NfsBackend(row)
        nfsmod._CLIENTS[be._key] = client
        return be
    make.client = client
    return make


# ---------- URI/опции ----------

def test_vers_options(fake):
    assert fake()._versions == (4, 3)
    assert fake({"vers": "3"})._versions == (3,)
    assert fake({"vers": "4"})._versions == (4,)
    with pytest.raises(StorageError):
        fake({"vers": "5"})


def test_export_default_is_whole_path(fake):
    be = fake(base="nfs://nas1/volume3/k8s-vlm")
    assert be.export == "/volume3/k8s-vlm" and be.prefix == ""
    # внутри экспорта пути абсолютные от его корня: имя экспорта не дублируется
    assert be._path("f.bin") == "/f.bin"


def test_export_option_splits_prefix(fake):
    be = fake({"export": "volume3/k8s-vlm"},
              base="nfs://nas1/volume3/k8s-vlm/team-a")
    assert be.export == "/volume3/k8s-vlm"
    assert be.prefix == "team-a"
    assert be._path("x/f") == "/team-a/x/f"


def test_export_option_must_be_prefix(fake):
    with pytest.raises(StorageError):
        fake({"export": "other"}, base="nfs://nas1/volume3/k8s")


def test_bad_uri(fake):
    with pytest.raises(StorageError):
        fake(base="nfs:///onlypath")


# ---------- пути ----------

async def test_paths_prefixed(fake):
    be = fake()
    assert be._path("sub/f.bin") == "/data/sub/f.bin"
    assert be._path("/f") == "/data/f"
    assert be._rel("/data/sub/f.bin") == "sub/f.bin"
    assert be._rel("/data") == "data"


# ---------- stat / exists ----------

async def test_stat_and_uri(fake):
    be = fake()
    fake.client.files["/data/a.mkv"] = bytearray(b"x" * 10)
    fake.client.mtimes["/data/a.mkv"] = 123.5
    e = await be.stat("a.mkv")
    assert (e.size, e.is_dir) == (10, False)
    assert e.mtime == pytest.approx(123.5)
    assert e.uri == "nfs://nas1/share/data/a.mkv"
    assert e.path == "a.mkv"
    assert e.extra["mode"] == 0o100644


async def test_stat_missing_raises_source_invalid(fake):
    be = fake()
    with pytest.raises(SourceInvalidError):
        await be.stat("gone.bin")


async def test_exists(fake):
    be = fake()
    assert await be.exists("none") is False
    fake.client.files["/data/x"] = bytearray(b"1")
    assert await be.exists("x") is True
    assert await be.exists("/") is True  # корень префикса


# ---------- list ----------

async def test_list_flat_and_recursive(fake):
    be = fake()
    c = fake.client
    c.files["/data/f1"] = bytearray(b"a")
    c.files["/data/sub/f2"] = bytearray(b"bb")
    c.dirs.add("/data/sub")
    got = [e async for e in be.list("")]
    assert [e.path for e in got] == ["f1"]  # каталоги не отдаём
    got = [e.path async for e in be.list("", recursive=True)]
    assert sorted(got) == ["f1", "sub/f2"]


async def test_list_no_attrs_falls_back_to_stat(fake):
    be = fake()
    c = fake.client
    c.files["/data/f"] = bytearray(b"abc")
    c.mtimes["/data/f"] = 55.0
    orig = c.listdir
    def bare(p):
        return [DirEntry(name=e.name, type=e.type, size=0, mtime=0,
                         inode=e.inode) for e in orig(p)]
    c.listdir = bare  # сервер без атрибутов READDIR
    got = [e async for e in be.list("")]
    assert got[0].size == 3 and got[0].mtime == pytest.approx(55.0)


async def test_list_broken_dir_skipped(fake):
    be = fake()
    fake.client.files["/data/f"] = bytearray(b"a")
    got = [e.path async for e in be.list("ghost-dir")]
    assert got == []


# ---------- reader / writer ----------

async def test_reader_chunks_and_resume(fake):
    be = fake()
    fake.client.files["/data/f"] = bytearray(b"0123456789")
    data = b"".join([c async for c in be._reader("f", 3)])
    assert data == b"3456789"


async def test_writer_truncates_existing(fake):
    be = fake()
    fake.client.files["/data/t"] = bytearray(b"OLD-DATA")

    async def chunks():
        yield b"ab"
        yield b"cd"
    await be._writer("t", chunks(), None)
    assert fake.client.files["/data/t"] == bytearray(b"abcd")


# ---------- publish / delete / mkdirs / move ----------

async def test_publish_overwrite_unlinks_first(fake):
    be = fake()
    c = fake.client
    c.files["/data/final"] = bytearray(b"old")
    c.files["/data/tmp"] = bytearray(b"new")
    await be._publish("tmp", "final", overwrite=True)
    assert c.files["/data/final"] == bytearray(b"new")
    assert "/data/tmp" not in c.files


async def test_publish_no_overwrite_renames_once(fake):
    # контракт exists-check живёт в base.upload(); бэкенд при overwrite=False
    # просто не трогает целевой файл до rename
    be = fake()
    c = fake.client
    c.files["/data/final"] = bytearray(b"old")
    c.files["/data/tmp"] = bytearray(b"new")
    await be._publish("tmp", "final", overwrite=False)
    assert c.files["/data/final"] == bytearray(b"new")  # POSIX rename поверх
    assert "/data/tmp" not in c.files


async def test_delete_file_dir(fake):
    be = fake()
    c = fake.client
    c.files["/data/f"] = bytearray(b"a")
    c.dirs.add("/data/d")
    await be.delete("f")
    assert "/data/f" not in c.files
    await be.delete("d")
    assert "/data/d" not in c.dirs
    with pytest.raises(FileNotFoundError):
        await be.delete("nope")


async def test_mkdirs_idempotent_nested(fake):
    be = fake()
    await be.mkdirs("a/b/c")
    await be.mkdirs("a/b/c")
    assert {"/data/a", "/data/a/b", "/data/a/b/c"} <= fake.client.dirs


async def test_move_missing_src_raises(fake):
    be = fake()
    with pytest.raises(FileNotFoundError):
        await be.move("nope", "sub/deep/dst.bin")


async def test_move_ok(fake):
    be = fake()
    c = fake.client
    c.files["/data/src"] = bytearray(b"payload")
    await be.move("src", "out/nested/dst")
    assert c.files["/data/out/nested/dst"] == bytearray(b"payload")
    assert "/data/src" not in c.files


async def test_move_read_only_blocked(fake):
    be = NfsBackend(StorageRow(
        id=__import__("uuid").uuid4(), name="ro", kind="nfs",
        base_uri="nfs://nas/share", read_only=True))
    with pytest.raises(StorageError):
        await be.move("a", "b")


# ---------- ESTALE + close ----------

async def test_estale_remount_retry(fake):
    be = fake()
    c = fake.client
    c.files["/data/f"] = bytearray(b"a")
    c._stale_once = True
    e = await be.stat("f")  # первая попытка ESTALE → remount → успех
    assert e.size == 1 and c.remounts == 1


async def test_close_evicts_client(fake):
    be = fake()
    await be.close()
    assert fake.client.closed is True
    assert not nfsmod._CLIENTS


# ---------- реестр и привязка ----------

def test_get_backend_unknown_kind():
    from mf_core.storage.registry import BUILDERS, get_backend
    assert BUILDERS["nfs"] is NfsBackend  # nfs всегда зарегистрирован
    with pytest.raises(ConfigInvalidError):
        get_backend("webdav")


def test_raise_errno_mapping():
    with pytest.raises(FileNotFoundError):
        _raise(-errno.ENOENT, None, "stat", "/x")
    with pytest.raises(FileExistsError):
        _raise(-errno.EEXIST, None, "mkdir", "/x")
    with pytest.raises(NfsError):
        _raise(-errno.EIO, None, "stat", "/x")


async def test_connect_auto_v4_to_v3(monkeypatch):
    import mf_core.storage.libnfs_ctypes as lb
    tried = []

    class FailingV4:
        def __init__(self, host, export, version=4, timeout_ms=30_000):
            tried.append(version)
            if version == 4:
                raise lb.NfsError(errno.ECONNREFUSED, "no v4")
            self.version = version

    monkeypatch.setattr(lb, "NfsClient", FailingV4)
    c = lb.connect_auto("h", "/e", versions=(4, 3))
    assert tried == [4, 3] and c.version == 3


async def test_load_lib_missing_raises(monkeypatch):
    import ctypes as _ct

    import mf_core.storage.libnfs_ctypes as lb
    monkeypatch.setattr(lb, "_lib", None)
    def boom(name):
        raise OSError(f"no {name}")
    monkeypatch.setattr(_ct, "CDLL", boom)
    with pytest.raises(StorageError):
        load_lib()
