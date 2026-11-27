"""End-to-end checks using generated pages only (no downloads)."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
CLI = HERE / "document_ocr.py"


class SyntheticOCR(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = tempfile.TemporaryDirectory(prefix=".synthetic-", dir=HERE)
        cls.addClassCleanup(root.cleanup)
        cls.root = Path(root.name)
        font = ImageFont.truetype(os.environ.get("OCR_TEST_FONT", "DejaVuSans.ttf"), 54)
        cls.pages = []
        for line in ("ПРИМЕР ПЕРВОЙ СТРАНИЦЫ", "ПРОВЕРКА ВТОРОЙ СТРАНИЦЫ", ""):
            page = Image.new("RGB", (1654, 1100), "white")
            ImageDraw.Draw(page).text((100, 150), line, font=font, fill="black")
            cls.pages.append(page)
        cls.image = cls.root / "пример A.png"
        cls.pages[0].save(cls.image, dpi=(200, 200))
        Image.init()  # Register JPEG before Pillow's PDF writer asks for its encoder.
        cls.scan = cls.root / "скан Б.pdf"
        cls.pages[0].save(cls.scan, resolution=200, save_all=True, append_images=[cls.pages[1]])
        cls.blank = cls.root / "пустая.png"
        cls.pages[2].save(cls.blank, dpi=(200, 200))
        cls.mixed = cls.root / "скан с пустой страницей.pdf"
        cls.pages[0].save(cls.mixed, resolution=200, save_all=True, append_images=[cls.pages[2]])

    def run_cli(self, source, out, *options):
        self.assertTrue(CLI.is_file(), "document_ocr.py is not implemented yet")
        launcher = os.environ.get("OCR_TEST_LAUNCHER")
        command = ["sh", launcher, "ocr"] if launcher else [sys.executable, "-B", str(CLI)]
        return subprocess.run([*command, str(source), "--out-dir", str(out), *options],
                              capture_output=True, text=True, timeout=90, cwd=self.root)

    def extract(self, path):
        return subprocess.check_output(["pdftotext", "-enc", "UTF-8", str(path), "-"],
                                       encoding="utf-8", timeout=30)

    def test_image_to_markdown_and_searchable_pdf(self):
        out = self.root / "image-out"
        original = hashlib.sha256(self.image.read_bytes()).digest()
        result = self.run_cli(self.image, out, "--pdf")
        self.assertEqual(result.returncode, 0, result.stderr)
        md = (out / "document.md").read_text(encoding="utf-8")
        self.assertIn("НЕДОВЕРЕННЫЕ ДАННЫЕ", md)
        self.assertIn("## Страница 1\n", md)
        self.assertIn("    ПРИМЕР ПЕРВОЙ СТРАНИЦЫ", md)
        pdf = out / "document.pdf"
        self.assertIn("ПРИМЕР ПЕРВОЙ СТРАНИЦЫ", self.extract(pdf))
        native = self.root / "native-out"
        result = self.run_cli(pdf, native, "--lang", "no_such_model")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("текстовый слой PDF", (native / "document.md").read_text(encoding="utf-8"))
        self.assertEqual(hashlib.sha256(self.image.read_bytes()).digest(), original)

    def test_scanned_pdf_preserves_order_and_original(self):
        self.assertFalse(self.extract(self.scan).strip())
        out = self.root / "scan-out"
        original = hashlib.sha256(self.scan.read_bytes()).digest()
        result = self.run_cli(self.scan, out, "--pdf")
        self.assertEqual(result.returncode, 0, result.stderr)
        md = (out / "document.md").read_text(encoding="utf-8")
        self.assertEqual(md.count("## Страница "), 2)
        first, second = "ПРИМЕР ПЕРВОЙ СТРАНИЦЫ", "ПРОВЕРКА ВТОРОЙ СТРАНИЦЫ"
        self.assertLess(md.index(first), md.index("## Страница 2"))
        self.assertGreater(md.index(second), md.index("## Страница 2"))
        extracted = self.extract(out / "document.pdf").split("\f")
        self.assertIn(first, extracted[0])
        self.assertIn(second, extracted[1])
        self.assertEqual(len(extracted), 3)
        self.assertEqual(hashlib.sha256(self.scan.read_bytes()).digest(), original)

    def test_blank_image_keeps_review_markdown_but_no_pdf(self):
        out = self.root / "blank-out"
        result = self.run_cli(self.blank, out, "--pdf")
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("Текст не получен", (out / "document.md").read_text(encoding="utf-8"))
        self.assertFalse((out / "document.pdf").exists())

    def test_mixed_scan_keeps_blank_page_and_reports_partial_result(self):
        out = self.root / "mixed-out"
        result = self.run_cli(self.mixed, out, "--pdf")
        self.assertEqual(result.returncode, 3, result.stderr)
        md = (out / "document.md").read_text(encoding="utf-8")
        self.assertIn("## Страница 2\n", md)
        self.assertIn("Текст не получен", md)
        first, second, end = self.extract(out / "document.pdf").split("\f")
        self.assertIn("ПРИМЕР ПЕРВОЙ СТРАНИЦЫ", first)
        self.assertFalse(second.strip() or end)

    def test_missing_model_does_not_publish(self):
        out = self.root / "bad-model-out"
        result = self.run_cli(self.image, out, "--lang", "no_such_model")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("no_such_model", result.stderr)
        self.assertFalse(out.exists())

    def test_existing_output_directory_is_not_reused(self):
        out = self.root / "existing-out"
        out.mkdir()
        sentinel = out / "document.md"
        sentinel.write_text("sentinel", encoding="utf-8")
        result = self.run_cli(self.image, out)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "sentinel")
        self.assertFalse((out / "document.pdf").exists())

    def test_pdf_metadata_cannot_override_page_count(self):
        scan = self.root / "metadata.pdf"
        self.pages[0].save(scan, resolution=200, save_all=True, append_images=[self.pages[1]],
                           title="Synthetic title\nPages: 1")
        out = self.root / "metadata-out"
        result = self.run_cli(scan, out)
        self.assertEqual(result.returncode, 0, result.stderr)
        md = (out / "document.md").read_text(encoding="utf-8")
        self.assertIn("## Страница 2\n", md)
        self.assertIn("ПРОВЕРКА ВТОРОЙ СТРАНИЦЫ", md)

    def test_jpeg_to_markdown_without_pdf(self):
        jpeg = self.root / "фото.jpeg"
        self.pages[0].save(jpeg, dpi=(200, 200))
        out = self.root / "jpeg-out"
        result = self.run_cli(jpeg, out, "--lang", "rus")
        self.assertEqual(result.returncode, 0, result.stderr)
        markdown = (out / "document.md").read_text(encoding="utf-8")
        self.assertIn("ПРИМЕР ПЕРВОЙ СТРАНИЦЫ", markdown)
        self.assertFalse((out / "document.pdf").exists())

    def test_broken_pdf_does_not_publish(self):
        broken = self.root / "broken.pdf"
        broken.write_bytes(b"%PDF-1.5\nsynthetic invalid file\n")
        out = self.root / "bad-pdf-out"
        result = self.run_cli(broken, out)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertFalse(out.exists())

    def test_apng_is_rejected_without_publishing(self):
        apng = self.root / "animated.png"
        self.pages[0].save(apng, save_all=True, append_images=[self.pages[1]], duration=100, loop=0)
        out = self.root / "apng-out"
        result = self.run_cli(apng, out)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("APNG", result.stderr)
        self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
