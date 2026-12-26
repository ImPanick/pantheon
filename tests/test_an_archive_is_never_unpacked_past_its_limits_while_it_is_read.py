# SPDX-License-Identifier: AGPL-3.0-or-later
"""An archive brought into the Code page is held to its limits from the first
byte: what its entries say they weigh is checked before the bytes before the
next entry are unpacked, and an entry that only describes another is never read
into memory when it is larger than any real one."""
from __future__ import annotations

import io
import lzma
import tarfile
import tracemalloc

import pytest

from src import code_archive as CA

MB = 1 << 20


def _tar_xz(path, *entries):
    """`entries`: (name, type, size of zeros)."""
    with lzma.open(path, "wb", preset=0) as out:
        for name, kind, size in entries:
            info = tarfile.TarInfo(name)
            info.type, info.size = kind, size
            out.write(info.tobuf(format=tarfile.USTAR_FORMAT))
            left = size + (-size % 512)
            while left:
                n = min(left, MB)
                out.write(bytes(n))
                left -= n
        out.write(bytes(1024))
    return str(path)


@pytest.mark.parametrize("kind", [tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.GNUTYPE_LONGNAME,
                                  tarfile.GNUTYPE_LONGLINK])
@pytest.mark.parametrize("first", [True, False])
def test_an_entry_that_only_describes_another_is_not_read_into_memory(tmp_path, kind, first):
    entries = [("details", kind, 48 * MB), ("a.txt", tarfile.REGTYPE, 0)]
    if not first:
        entries.insert(0, ("b.txt", tarfile.REGTYPE, 0))
    src = _tar_xz(tmp_path / "p.tar.xz", *entries)
    tracemalloc.start()
    try:
        with pytest.raises(CA.ArchiveError) as refused:
            CA.repack(src, io.BytesIO())
        _now, most = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert refused.value.status == 413
    assert most < 24 * MB, f"{most >> 20} MB were held to read it"


def test_what_the_entries_claim_is_refused_before_it_is_unpacked(tmp_path, monkeypatch):
    src = _tar_xz(tmp_path / "p.tar.xz", ("big.bin", tarfile.REGTYPE, 96 * MB),
                  ("a.txt", tarfile.REGTYPE, 0))
    unpacked = 0
    read = lzma.LZMAFile.read

    def counted(self, size=-1):
        nonlocal unpacked
        got = read(self, size)
        unpacked += len(got)
        return got

    monkeypatch.setattr(lzma.LZMAFile, "read", counted)
    with pytest.raises(CA.ArchiveError) as refused:
        CA.repack(src, io.BytesIO())
    assert refused.value.status == 413 and "zip bomb" in refused.value.message
    assert unpacked < 8 * MB


def test_a_download_is_read_under_the_same_limit(tmp_path):
    """The workstation packs it, and the person may run what they like there."""
    import gzip
    raw = lzma.open(_tar_xz(tmp_path / "p.tar.xz", ("details", tarfile.XHDTYPE, 8 * MB),
                            ("a.txt", tarfile.REGTYPE, 0))).read()
    with pytest.raises(CA.ArchiveError):
        CA.convert(io.BytesIO(gzip.compress(raw)), io.BytesIO(), "zip")


def test_long_names_and_details_of_a_real_project_still_come_in(tmp_path):
    long = "src/" + "/".join(["a-rather-long-folder-name"] * 12) + "/módulo.py"
    for fmt in (tarfile.GNU_FORMAT, tarfile.PAX_FORMAT):
        p = tmp_path / "real.tar.xz"
        with tarfile.open(p, "w:xz", format=fmt) as tf:
            info = tarfile.TarInfo("app/" + long)
            info.size = 5
            tf.addfile(info, io.BytesIO(b"hello"))
        out = io.BytesIO()
        got = CA.repack(str(p), out)
        assert got.files == 1 and got.top == "app"
        out.seek(0)
        with tarfile.open(fileobj=out) as tf:
            assert tf.extractfile(long).read() == b"hello"
