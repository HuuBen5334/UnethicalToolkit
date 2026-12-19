"""Small pure functions: chunking, folder ranges, file names, data folder."""
from pathlib import Path

import pytest

from app import extract, sysutil
from app.index import folder_bounds
from conftest import SAMPLES


def test_extract_samples():
    for p in sorted(SAMPLES.iterdir()):
        chunks = extract.extract_chunks(p)
        assert chunks, p.name
        assert all(20 <= len(c.text) <= extract.CHUNK_CHARS for c in chunks)
    pdf = extract.extract_chunks(SAMPLES / "Apartment-lease.pdf")
    assert pdf[0].page == 1


def test_split_long_text_overlaps():
    text = " ".join(f"Sentence number {i} is here." for i in range(400))
    parts = extract._split(text)
    assert len(parts) > 3 and all(len(p) <= extract.CHUNK_CHARS for p in parts)
    assert parts[0][-50:].split()[-1] in parts[1]                 # overlap carries context


@pytest.mark.parametrize("sep,folder,inside,outside", [
    ("/", "/home/a/Docs", "/home/a/Docs/x/y.md", "/home/a/Docs2/z.md"),
    ("/", "/home/a/Docs/", "/home/a/Docs/y.md", "/home/a/Docsy.md"),
    ("\\", "C:\\Users\\a\\Docs", "C:\\Users\\a\\Docs\\x\\y.md", "C:\\Users\\a\\Docs2\\z.md"),
    ("\\", "D:\\", "D:\\a.md", "E:\\a.md"),
])
def test_folder_bounds(sep, folder, inside, outside):
    lo, hi = folder_bounds(folder, sep)
    assert lo <= inside < hi
    assert not (lo <= outside < hi)


@pytest.mark.parametrize("raw,want", [
    ("report.pdf", "report.pdf"),
    ("a:b*c?.md", "a_b_c_.md"),
    ("CON.md", "_CON.md"),
    ("lpt1", "_lpt1"),
    ("  .hidden. ", "hidden"),
    ("", "document"),
])
def test_safe_filename(raw, want):
    assert sysutil.safe_filename(raw) == want


def test_long_filename_keeps_extension():
    n = sysutil.safe_filename("x" * 300 + ".docx")
    assert len(n) == 200 and n.endswith(".docx")


def test_data_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKBENCH_DATA_DIR", str(tmp_path / "wb"))
    assert sysutil.data_dir() == tmp_path / "wb"
    monkeypatch.delenv("WORKBENCH_DATA_DIR")
    monkeypatch.delenv("DATA_DIR", raising=False)
    d = sysutil.data_dir()
    assert d.parts[-2:] == ("data", "doc-chat") and d.is_absolute()
    monkeypatch.setattr(sysutil, "IS_MAC", False)
    monkeypatch.setattr(sysutil, "IS_WIN", True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    assert sysutil.data_dir() == Path(tmp_path / "Local" / "Workbench" / "data" / "doc-chat")
