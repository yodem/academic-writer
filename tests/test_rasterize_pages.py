"""src/scripts/ocr/rasterize_pages.py finds the page images whatever number of digits pdftoppm used."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "src" / "scripts" / "ocr" / "rasterize_pages.py"


def blank_pdf(path: Path, pages: int) -> Path:
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Count %d /Kids [%s] >>" % (pages, " ".join("%d 0 R" % (i + 3) for i in range(pages)))]
    objs += ["<< /Type /Page /Parent 2 0 R /MediaBox [0 0 36 36] >>"] * pages
    out, offsets = b"%PDF-1.4\n", []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += ("%d 0 obj\n%s\nendobj\n" % (i, obj)).encode()
    xref = len(out)
    out += ("xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)).encode() + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    path.write_bytes(out + ("trailer << /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, xref)).encode())
    return path


@pytest.mark.skipif(shutil.which("pdftoppm") is None, reason="needs poppler")
@pytest.mark.parametrize("count, spec, expected", [(120, "5", [5]), (120, "99-101", [99, 100, 101]), (12, "1-2,12", [1, 2, 12]), (3, "2", [2])])
def test_pages_of_a_long_and_a_short_pdf_are_found(tmp_path, count, spec, expected):
    pdf = blank_pdf(tmp_path / "x.pdf", count)
    run = subprocess.run([sys.executable, str(SCRIPT), str(pdf), "--pages", spec, "--dpi", "20"], capture_output=True, text=True)
    out = json.loads(run.stdout)
    assert run.returncode == 0, out
    assert [p["page_number"] for p in out["pages"]] == expected
    assert all(Path(p["png_path"]).exists() for p in out["pages"])
    shutil.rmtree(out["temp_dir"])
