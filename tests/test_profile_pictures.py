import io
import zipfile

from commands.profile_pictures import build_zips, unique_filenames


def test_unique_filenames_sanitizes_and_deduplicates():
    files = unique_filenames([("a.b", "png", b"1"), ("a_b", "gif", b"2"), ("", "png", b"3")])
    assert [name for name, _ in files] == ["a_b.png", "a_b_2.gif", "membre.png"]


def test_build_zips_splits_under_limit():
    files = [(f"m{i}.png", b"x" * 1000) for i in range(10)]
    zips = build_zips(files, max_size=3500)
    assert len(zips) > 1
    names = []
    for buffer in zips:
        assert len(buffer.getvalue()) <= 3500 + 1000
        names += zipfile.ZipFile(io.BytesIO(buffer.getvalue())).namelist()
    assert names == [name for name, _ in files]
