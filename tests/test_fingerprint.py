"""Tests for relay_core/fingerprint.py: the same code gives the same fingerprint, any change a new one."""

from relay_core import fingerprint as fp


def test_short_and_steady():
    first = fp.fingerprint()
    assert len(first) == 12 and int(first, 16) >= 0
    fp.fingerprint.cache_clear()
    assert fp.fingerprint() == first


def test_line_ends_and_caches_dont_count(tmp_path, monkeypatch):
    for name, text in (("unix", b"a = 1\nb = 2\n"), ("windows", b"a = 1\r\nb = 2\r\n")):
        pkg = tmp_path / name / "relay_cli"
        pkg.mkdir(parents=True)
        (pkg / "x.py").write_bytes(text)
        (pkg / "__pycache__").mkdir()
        (pkg / "__pycache__" / "x.cpython-312.pyc").write_bytes(name.encode())
    seen = []
    for name in ("unix", "windows"):
        monkeypatch.setattr(fp, "_folder", lambda package, n=name: tmp_path / n / package if package == "relay_cli" else None)
        fp.fingerprint.cache_clear()
        seen.append(fp.fingerprint())
    assert seen[0] == seen[1]
    fp.fingerprint.cache_clear()


def test_any_change_gives_a_new_fingerprint(tmp_path, monkeypatch):
    pkg = tmp_path / "relay_cli"
    pkg.mkdir()
    page = pkg / "app_page"
    page.mkdir()
    (pkg / "x.py").write_text("a = 1\n")
    (page / "index.html").write_text("<p>hi</p>")
    monkeypatch.setattr(fp, "_folder", lambda package: pkg if package == "relay_cli" else None)
    seen = set()
    for change in (lambda: None, lambda: (pkg / "x.py").write_text("a = 2\n"),
                   lambda: (page / "index.html").write_text("<p>hey</p>"), lambda: (pkg / "y.py").write_text("")):
        change()
        fp.fingerprint.cache_clear()
        seen.add(fp.fingerprint())
    assert len(seen) == 4
    fp.fingerprint.cache_clear()
