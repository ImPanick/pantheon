# SPDX-License-Identifier: AGPL-3.0-or-later
"""A project in and out of the Code page as one archive, with no git host:
`code-ide` (`B2545`).

The owner (2026-12-12): *"Need an import/export project that doesnt involve
github/gitlab/forgejo etc... bring a zip/tarball/etc - extract and work...
then re-zip/barbell etc, and download.."*

**Import.** An archive the person uploads is never unpacked as it came. It is
read here, member by member, and written again as a plain tar that holds only
what is safe to unpack: regular files and folders, each under a clean relative
name, with its permission bits and nothing else. That tar is what reaches the
workstation, where the account's own `tar` unpacks it into a new folder of
their projects folder. So the checks are in one place and the workstation's
`tar` is never handed a name, a link or a mode it should not see:

  * a name that is absolute, has a drive letter, climbs out with `..`, holds a
    control character, or is too long is left out (zip-slip, tar traversal);
  * symbolic links, hard links, devices and pipes are left out, so nothing
    the archive makes can point out of the project or be written through;
  * a name that appears twice, or is both a file and a folder, keeps its
    first and leaves the rest out;
  * the file count, the bytes unpacked and the ratio of unpacked bytes to the
    archive's size are capped, counted from what is actually read rather than
    what the archive says (a zip bomb lies in its headers);
  * setuid, setgid and sticky bits are dropped; the rest of the mode is kept,
    so a script stays executable. The workstation's own umask still applies
    when it is unpacked (`B1424`: what an account makes is its own and its
    group's).

Everything left out is listed back with the reason, so the person sees what
did not come in. When every member sits under one top folder, as
`project-1.0/…` does, that folder is the project's name and is not repeated
inside it.

**Export.** The workstation packs the project with its own `tar` (gzip), and
it is turned into what the person picked here: `.zip` (modes kept in the
entries' Unix attributes, links as links), `.tar.gz`, `.tar.xz` or `.tar`.
Dependency and cache folders (`node_modules`, `.venv`, `__pycache__` …) are
left out unless asked for, since an install makes them again.

Formats in: `.zip`, `.tar`, `.tar.gz`/`.tgz`, `.tar.bz2`/`.tbz2`,
`.tar.xz`/`.txz`. A `.7z` or `.rar` is refused in words: no library for them
ships here and the workstation has no `7z`.
"""
from __future__ import annotations

import os
import posixpath
import re
import stat
import tarfile
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from typing import BinaryIO, Dict, Iterator, List, Optional, Tuple

#: The most an uploaded archive may weigh.
MAX_ARCHIVE_BYTES = 1 << 30           # 1 GiB
#: The most its files may add up to, unpacked.
MAX_UNPACKED_BYTES = 4 << 30          # 4 GiB
#: The most files and folders one import may make.
MAX_MEMBERS = 50_000
#: Unpacked bytes past this many times the archive's size are a bomb...
MAX_RATIO = 200
#: ...once they are past this much: a small archive of text compresses well.
RATIO_FLOOR = 64 << 20                # 64 MiB
#: Longest relative name, and longest single part of one.
MAX_NAME = 1024
MAX_PART = 255
#: The most a tar entry that only describes the next one (a long name, extra
#: details) may weigh. `tarfile` reads such an entry whole into memory.
MAX_DESCRIBING = 1 << 20              # 1 MiB
#: How many left-out members are listed back by name.
LIST_SKIPPED = 50

#: The folders an export leaves out unless asked: an install or a run makes them again.
DEPENDENCY_DIRS = ("node_modules", ".venv", "venv", "__pycache__", ".pytest_cache",
                   ".mypy_cache", ".ruff_cache", ".gradle", ".next", ".nuxt", ".turbo",
                   ".parcel-cache", "bower_components")

EXPORT_FORMATS = ("zip", "tar.gz", "tar.xz", "tar")
_MEDIA = {"zip": "application/zip", "tar.gz": "application/gzip",
          "tar.xz": "application/x-xz", "tar": "application/x-tar"}

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_DRIVE = re.compile(r"^[A-Za-z]:")
_UNSUPPORTED = {".7z": "7z", ".rar": "RAR", ".zst": "Zstandard", ".tzst": "Zstandard",
                ".lz4": "LZ4", ".cab": "CAB", ".iso": "ISO"}
SUPPORTED_TEXT = ".zip, .tar, .tar.gz (.tgz), .tar.bz2 (.tbz2) or .tar.xz (.txz)"


_BOMB = ("The archive unpacks to far more than its own size, the way a zip bomb does, so it was not "
         "imported.")


class ArchiveError(Exception):
    """An archive refused, with the sentence the person reads."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass
class Repacked:
    """What `repack` wrote: counts, the name the archive's own top folder
    gives the project (or ""), and what was left out with why."""
    files: int = 0
    dirs: int = 0
    bytes: int = 0
    top: str = ""
    skipped: List[Tuple[str, str]] = field(default_factory=list)

    def summary(self) -> Dict:
        return {"files": self.files, "folders": self.dirs, "bytes": self.bytes,
                "skipped_count": len(self.skipped),
                "skipped": [{"name": n, "why": w} for n, w in self.skipped[:LIST_SKIPPED]]}


# ── names ────────────────────────────────────────────────────────────────────

def clean_name(raw: str) -> Tuple[Optional[str], str]:
    """A member's name as a safe relative path, or `(None, why)`.

    Backslashes are read as separators (a zip made on Windows), `./` and
    empty parts are dropped. Anything that would land outside the folder it
    is unpacked into is refused rather than rewritten: a name that tried to
    climb out is not one the person meant to keep."""
    name = str(raw or "")
    if _CONTROL.search(name):
        return None, "its name holds a control character"
    name = name.replace("\\", "/")
    if name.startswith("/") or _DRIVE.match(name):
        return None, "its name is absolute"
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return None, "its name climbs out of the project (..)"
    if not parts:
        return None, "it has no name"
    if any(len(p.encode("utf-8", "surrogateescape")) > MAX_PART for p in parts):
        return None, "a part of its name is too long"
    joined = "/".join(parts)
    if len(joined.encode("utf-8", "surrogateescape")) > MAX_NAME:
        return None, "its name is too long"
    return joined, ""


def project_name(raw: str) -> str:
    """A folder name for the project from what the person typed, the archive's
    top folder or its file name: no separators, no leading dot, no control
    characters, at most 80 characters. "" when nothing usable is left."""
    name = _CONTROL.sub("", str(raw or "")).replace("\\", "/").split("/")[-1].strip()
    for ext in (".tar.gz", ".tar.bz2", ".tar.xz", ".tgz", ".tbz2", ".txz", ".tar", ".zip"):
        if name.lower().endswith(ext):
            name = name[: -len(ext)]
            break
    name = re.sub(r"[<>:\"|?*]", "-", name).strip(" .")
    while name.startswith("."):
        name = name[1:]
    return name[:80].strip(" .")


# ── reading what came in ─────────────────────────────────────────────────────

def kind_of(path: str, filename: str = "") -> str:
    """`"zip"` or `"tar"` by what the file is, not what it is called. A
    format this cannot read is refused in words."""
    low = (filename or "").lower()
    for ext, label in _UNSUPPORTED.items():
        if low.endswith(ext):
            raise ArchiveError(f"A {label} archive can’t be imported here. Pack it as {SUPPORTED_TEXT}.")
    if zipfile.is_zipfile(path):
        return "zip"
    try:
        with tarfile.open(path, "r:*", tarinfo=_TarInfo):
            return "tar"
    except (OSError, EOFError, tarfile.TarError):
        pass  # unreadable as a tar too: the refusal below says so in words
    raise ArchiveError(f"That file isn’t an archive this can read. Use {SUPPORTED_TEXT}.")


@dataclass
class _Member:
    name: str          # as the archive has it
    kind: str          # "file" | "dir" | "link" | "other"
    mode: int
    mtime: float
    size: int          # as the archive claims; never trusted for the cap
    opener: object     # () -> BinaryIO, for a file


def _zip_members(zf: zipfile.ZipFile) -> Iterator[_Member]:
    for info in zf.infolist():
        unix = (info.external_attr >> 16) & 0xFFFF if info.create_system == 3 else 0
        if info.is_dir():
            kind = "dir"
        elif unix and stat.S_ISLNK(unix):
            kind = "link"
        elif unix and not stat.S_ISREG(unix) and stat.S_IFMT(unix):
            kind = "other"
        else:
            kind = "file"
        mode = stat.S_IMODE(unix) if unix else (0o755 if kind == "dir" else 0o644)
        try:
            mtime = time.mktime(info.date_time + (0, 0, -1))
        except (OverflowError, ValueError):
            mtime = time.time()
        yield _Member(info.filename, kind, mode, mtime, info.file_size,
                      (lambda i=info: zf.open(i, "r")))


class _TarInfo(tarfile.TarInfo):
    """`tarfile`'s own reading, except that an entry describing another is
    refused before it is read when it is larger than any real one."""

    _DESCRIBING = (tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.SOLARIS_XHDTYPE,
                   tarfile.GNUTYPE_LONGNAME, tarfile.GNUTYPE_LONGLINK)

    def _proc_member(self, tar):
        if self.type in self._DESCRIBING and self.size > MAX_DESCRIBING:
            raise ArchiveError("The archive describes a file with more than a megabyte of details, "
                               "which no real one does, so it was not read.", 413)
        return super()._proc_member(tar)


def _tar_members(tf: tarfile.TarFile, archive_size: int) -> Iterator[_Member]:
    claimed = 0
    ratio_cap = max(RATIO_FLOOR, archive_size * MAX_RATIO)
    for info in tf:
        # The next header is reached by unpacking everything before it, so what
        # the entries claim is held to the caps here, before that is done.
        claimed += max(0, int(info.size or 0))
        if claimed > MAX_UNPACKED_BYTES:
            raise ArchiveError(f"The archive unpacks to more than {MAX_UNPACKED_BYTES >> 30} GB.", 413)
        if claimed > ratio_cap:
            raise ArchiveError(_BOMB, 413)
        if info.isdir():
            kind = "dir"
        elif info.isreg():
            kind = "file"
        elif info.issym() or info.islnk():
            kind = "link"
        else:
            kind = "other"
        yield _Member(info.name, kind, stat.S_IMODE(info.mode), float(info.mtime or 0),
                      int(info.size or 0), (lambda i=info: tf.extractfile(i)))


_WHY_KIND = {"link": "links are left out, so nothing can point out of the project",
             "other": "devices and pipes are left out"}


def repack(src_path: str, out: BinaryIO, *, filename: str = "",
           archive_bytes: Optional[int] = None) -> Repacked:
    """Read the archive at `src_path` and write a plain tar of what is safe
    to unpack to `out`. Raises `ArchiveError` for an archive refused whole
    (not one, too many files, too big, a bomb); members refused one by one
    are in the answer's `skipped`."""
    size = archive_bytes if archive_bytes is not None else os.path.getsize(src_path)
    if size > MAX_ARCHIVE_BYTES:
        raise ArchiveError(f"The archive is over {MAX_ARCHIVE_BYTES >> 20:,} MB.", 413)
    kind = kind_of(src_path, filename)
    if kind == "zip":
        with zipfile.ZipFile(src_path) as zf:
            return _repack_members(_zip_members(zf), out, size)
    try:
        with tarfile.open(src_path, "r:*", tarinfo=_TarInfo) as tf:
            return _repack_members(_tar_members(tf, size), out, size)
    except tarfile.TarError as e:
        raise ArchiveError(f"The archive could not be read: {e}.") from e


def _repack_members(members: Iterator[_Member], out: BinaryIO, archive_size: int) -> Repacked:
    got = Repacked()
    kept: List[Tuple[str, str]] = []     # (clean name, kind), in order
    files: Dict[str, str] = {}           # clean name -> kind, for clashes
    inside: set = set()                  # every folder a kept name sits in
    seen = 0
    # First pass: names, kinds and clashes. The data is read in the second,
    # once the shape of what will be written is known.
    plan: List[Tuple[_Member, str]] = []
    for m in members:
        seen += 1
        if seen > MAX_MEMBERS * 2:
            raise ArchiveError(f"The archive holds more than {MAX_MEMBERS:,} files and folders.", 413)
        name, why = clean_name(m.name)
        if name is None:
            if m.kind == "dir" and why == "it has no name":
                continue   # "./", the archive's own top
            got.skipped.append((str(m.name)[:300], why))
            continue
        if name == "__MACOSX" or name.startswith("__MACOSX/"):
            got.skipped.append((name, "macOS's copy of file details, not part of the project"))
            continue
        if m.kind in _WHY_KIND:
            got.skipped.append((name, _WHY_KIND[m.kind]))
            continue
        if name in files:
            if files[name] == "dir" and m.kind == "dir":
                continue   # a folder named twice is one folder
            got.skipped.append((name, "the archive names it twice; the first was kept"))
            continue
        # A file where a folder above it should be, or the other way round.
        parts = name.split("/")
        above = next(("/".join(parts[:i]) for i in range(1, len(parts))
                      if files.get("/".join(parts[:i])) == "file"), None)
        if above is not None:
            got.skipped.append((name, f"{above} is a file, so nothing can be inside it"))
            continue
        if m.kind == "file" and name in inside:
            got.skipped.append((name, "a folder of that name is already in the archive"))
            continue
        files[name] = m.kind
        for i in range(1, len(parts)):
            inside.add("/".join(parts[:i]))
        kept.append((name, m.kind))
        plan.append((m, name))
    if len(plan) > MAX_MEMBERS:
        raise ArchiveError(f"The archive holds more than {MAX_MEMBERS:,} files and folders.", 413)

    # One top folder holding everything is the project's own name.
    tops = {n.split("/", 1)[0] for n, _ in kept}
    strip = ""
    if len(tops) == 1:
        (top,) = tops
        if top in inside:
            strip = top
    got.top = strip

    made_dirs = set()
    with tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as tw:
        def ensure_parents(rel: str) -> None:
            parts = rel.split("/")[:-1]
            for i in range(1, len(parts) + 1):
                d = "/".join(parts[:i])
                if d and d not in made_dirs:
                    made_dirs.add(d)
                    tw.addfile(_info(d, tarfile.DIRTYPE, 0o755, time.time()))
                    got.dirs += 1

        for m, name in plan:
            rel = name[len(strip) + 1:] if strip else name
            if not rel:
                continue   # the top folder itself
            if m.kind == "dir":
                if rel in made_dirs:
                    continue
                ensure_parents(rel)
                made_dirs.add(rel)
                tw.addfile(_info(rel, tarfile.DIRTYPE, (m.mode & 0o777) | 0o700, m.mtime))
                got.dirs += 1
                continue
            ensure_parents(rel)
            with tempfile.SpooledTemporaryFile(max_size=8 << 20) as spool:
                size = _read_capped(m, got, archive_size, spool)
                spool.seek(0)
                info = _info(rel, tarfile.REGTYPE, (m.mode & 0o777) | 0o600, m.mtime)
                info.size = size
                tw.addfile(info, spool)
            got.files += 1
    return got


_CHUNK = 1 << 20


def _read_capped(m: _Member, got: Repacked, archive_size: int, sink: BinaryIO) -> int:
    """A file's bytes, counted as they are read against the caps. A member
    whose bytes would pass them stops the whole import: an archive that does
    that is not one to keep half of."""
    budget = MAX_UNPACKED_BYTES - got.bytes
    ratio_cap = max(RATIO_FLOOR, archive_size * MAX_RATIO)
    n = 0
    try:
        fh = m.opener()
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError) as e:
        raise ArchiveError(f"{m.name} could not be read from the archive ({e}).") from e
    if fh is None:
        return 0
    with fh:
        while True:
            try:
                chunk = fh.read(_CHUNK)
            except (zipfile.BadZipFile, EOFError, OSError, ValueError) as e:
                raise ArchiveError(f"{m.name} is damaged in the archive ({e}).") from e
            if not chunk:
                break
            n += len(chunk)
            sink.write(chunk)
            total = got.bytes + n
            if n > budget:
                raise ArchiveError(f"The archive unpacks to more than {MAX_UNPACKED_BYTES >> 30} GB.", 413)
            if total > ratio_cap:
                raise ArchiveError(_BOMB, 413)
    got.bytes += n
    return n


def _info(name: str, kind: bytes, mode: int, mtime: float) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.mode = mode & 0o777       # never setuid, setgid or sticky
    info.mtime = max(0, int(mtime or 0))
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info


# ── export ───────────────────────────────────────────────────────────────────

def export_format(value: str) -> str:
    v = str(value or "zip").lower().lstrip(".")
    v = {"tgz": "tar.gz", "txz": "tar.xz", "gz": "tar.gz", "xz": "tar.xz"}.get(v, v)
    if v not in EXPORT_FORMATS:
        raise ArchiveError(f"Pick one of {', '.join('.' + f for f in EXPORT_FORMATS)}.")
    return v


def media_type(fmt: str) -> str:
    return _MEDIA[fmt]


def pack_command(parent: str, name: str, out: str, *, deps: bool) -> str:
    """The shell command the workstation runs to pack `parent/name` into the
    gzip tar `out`, the project's folder its one top folder."""
    import shlex
    excludes = [] if deps else [f"--exclude={shlex.quote(d)}" for d in DEPENDENCY_DIRS]
    return " ".join(["tar", "-czf", shlex.quote(out), *excludes, "-C", shlex.quote(parent),
                     "--", shlex.quote(name)])


def convert(tgz: BinaryIO, out: BinaryIO, fmt: str) -> None:
    """The workstation's gzip tar in `tgz` written to `out` as `fmt`."""
    if fmt == "tar.gz":
        while True:
            chunk = tgz.read(_CHUNK)
            if not chunk:
                return
            out.write(chunk)
    if fmt in ("tar", "tar.xz"):
        import gzip
        import lzma
        src = gzip.GzipFile(fileobj=tgz, mode="rb")
        sink = lzma.LZMAFile(out, "wb", preset=6) if fmt == "tar.xz" else out
        try:
            while True:
                chunk = src.read(_CHUNK)
                if not chunk:
                    break
                sink.write(chunk)
        finally:
            if sink is not out:
                sink.close()
        return
    with tarfile.open(fileobj=tgz, mode="r|gz", tarinfo=_TarInfo) as tf, \
            zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for info in tf:
            name = info.name.rstrip("/")
            if not name:
                continue
            zi = zipfile.ZipInfo(name + ("/" if info.isdir() else ""),
                                 date_time=_zip_time(info.mtime))
            zi.create_system = 3
            if info.isdir():
                zi.external_attr = ((stat.S_IFDIR | stat.S_IMODE(info.mode)) << 16) | 0x10
                zf.writestr(zi, b"")
            elif info.issym():
                zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(zi, info.linkname.encode("utf-8", "surrogateescape"))
            elif info.isreg():
                zi.external_attr = (stat.S_IFREG | stat.S_IMODE(info.mode)) << 16
                zi.compress_type = zipfile.ZIP_DEFLATED
                fh = tf.extractfile(info)
                with zf.open(zi, "w", force_zip64=info.size > 0x7FFFFFFF) as w:
                    while fh is not None:
                        chunk = fh.read(_CHUNK)
                        if not chunk:
                            break
                        w.write(chunk)
            # hard links, devices and pipes have no place in a zip


def _zip_time(mtime: float) -> Tuple[int, int, int, int, int, int]:
    t = time.localtime(max(315532800, int(mtime or 0)))   # a zip starts at 1980
    return (max(1980, t.tm_year), t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec - t.tm_sec % 2)


# ── the workstation side ─────────────────────────────────────────────────────

#: The most an export may weigh before it is turned into the picked format.
MAX_EXPORT_BYTES = 4 << 30            # 4 GiB, as packed by the workstation
#: How long the workstation's `tar` may take either way.
TAR_TIMEOUT_S = 1800.0


def _unique(name: str, taken: set) -> str:
    if name not in taken:
        return name
    for i in range(2, 1000):
        cand = f"{name}-{i}"
        if cand not in taken:
            return cand
    raise ArchiveError("Too many projects already have that name; give it another.", 409)


async def import_into(client, account: str, root: str, repacked_path: str, *,
                      name: str) -> str:
    """Unpack the safe tar at `repacked_path` (from `repack`) into a new
    folder `name` in `root`, the person's projects folder, as the account.
    A name already taken gets `-2`, `-3` …; nothing that is there is ever
    written into. Returns the new project's path."""
    import secrets
    import shlex
    from src.workstation_client import WorkstationError
    from workstation import protocol as P
    try:
        listing = await client.list(account, root)
    except WorkstationError as e:
        if e.code != "not_found":
            raise
        # `~/projects` before the first project: made, as the account.
        await client.exec(account, f"mkdir -p -- {shlex.quote(root)}", timeout_s=60)
        listing = await client.list(account, root)
    taken = {str(e.get("path") or "") for e in listing.get("entries") or ()}
    base = str(listing.get("path") or root)
    dest = posixpath.join(base, _unique(name, taken))
    staged = posixpath.join(base, f".pantheon-import-{secrets.token_hex(8)}.tar")
    try:
        with open(repacked_path, "rb") as fh:
            first = True
            while True:
                chunk = fh.read(P.MAX_FILE_BYTES)
                if not chunk and not first:
                    break
                await client.write(account, staged, chunk, append=not first, make_dirs=False)
                first = False
                if not chunk:
                    break
        # `mkdir` without -p: a folder that appeared since the listing is
        # never unpacked into. GNU tar as the account: owners are the
        # account's, and the umask applies to the modes the tar carries.
        d, t = shlex.quote(dest), shlex.quote(staged)
        cmd = (f"mkdir -- {d} && {{ tar -xf {t} -C {d} --no-same-owner --delay-directory-restore"
               f" || {{ rc=$?; rm -rf -- {d}; exit $rc; }}; }}")
        ran = await client.exec(account, cmd, timeout_s=TAR_TIMEOUT_S)
    finally:
        try:
            await client.exec(account, f"rm -f -- {shlex.quote(staged)}", timeout_s=60)
        except Exception:  # noqa: BLE001 — a staged file left behind is a dotfile, not a failure
            pass
    if int(ran.get("exit_code", 1) or 0) != 0:
        why = str(ran.get("stderr") or ran.get("stdout") or "").strip().splitlines()
        raise ArchiveError("The workstation could not unpack it"
                           + (f": {why[-1][:200]}" if why else "") + ".", 502)
    return dest


async def export_from(client, account: str, home: str, project: str, sink: BinaryIO, *,
                      deps: bool = False) -> None:
    """Pack `project` in the workstation (gzip tar, its folder the top) and
    copy the result into `sink`."""
    import secrets
    import shlex
    from workstation import protocol as P
    project = project.rstrip("/")
    parent, name = posixpath.split(project)
    work = posixpath.join(home, ".cache", "pantheon")
    out = posixpath.join(work, f"export-{secrets.token_hex(8)}.tar.gz")
    try:
        ran = await client.exec(account, f"mkdir -p -- {shlex.quote(work)} && "
                                + pack_command(parent, name, out, deps=deps),
                                timeout_s=TAR_TIMEOUT_S)
        # 1 is GNU tar's "a file changed while it was read": packed all the same.
        if int(ran.get("exit_code", 2) or 0) not in (0, 1):
            why = str(ran.get("stderr") or "").strip().splitlines()
            raise ArchiveError("The workstation could not pack the project"
                               + (f": {why[-1][:200]}" if why else "") + ".", 502)
        offset = 0
        while True:
            got = await client.read(account, out, offset=offset, max_bytes=P.MAX_FILE_BYTES)
            data = got.get("data") or b""
            if offset == 0 and int(got.get("size") or 0) > MAX_EXPORT_BYTES:
                raise ArchiveError(f"The packed project is over {MAX_EXPORT_BYTES >> 30} GB. Leave out "
                                   "what an install or a build makes again and try again.", 413)
            if not data:
                break
            sink.write(data)
            offset += len(data)
            if offset >= int(got.get("size") or 0):
                break
    finally:
        try:
            await client.exec(account, f"rm -f -- {shlex.quote(out)}", timeout_s=60)
        except Exception:  # noqa: BLE001 — a cache file left behind is not a failure
            pass


__all__ = ["ArchiveError", "DEPENDENCY_DIRS", "EXPORT_FORMATS", "MAX_ARCHIVE_BYTES",
           "MAX_MEMBERS", "MAX_UNPACKED_BYTES", "Repacked", "SUPPORTED_TEXT", "clean_name",
           "convert", "export_from", "export_format", "import_into", "kind_of", "media_type", "pack_command",
           "project_name", "repack"]
