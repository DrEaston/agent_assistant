"""Tests for multi-tab Excel (.xlsx), CSV, Word (.docx), text, and scanned PDF recipe imports."""

import io
import json
import os
import secrets
import sys
import tempfile
import unittest
import warnings
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from apps.kitchen.import_documents import (
    UnsupportedRecipeDocument,
    extract_recipe_documents,
    is_recipe_document,
)
from core import ai_usage
from database import Database, reset_current_user_id, set_current_user_id
from recipe_ocr_service import RecipeOCRService


def _build_xlsx(sheets):
    """Build a minimal valid multi-tab .xlsx workbook in memory.

    sheets: list of (sheet_name, rows) where each row is a list of strings/numbers.
    """
    shared = []
    shared_index = {}

    def s_idx(text):
        if text not in shared_index:
            shared_index[text] = len(shared)
            shared.append(text)
        return shared_index[text]

    wb_sheets_xml = []
    rels_xml = []
    sheet_files = {}
    for i, (name, rows) in enumerate(sheets, start=1):
        rid = f"rId{i}"
        wb_sheets_xml.append(f'<sheet name="{name}" sheetId="{i}" r:id="{rid}"/>')
        rels_xml.append(
            f'<Relationship Id="{rid}" '
            f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>'
        )
        row_xml = []
        for r_i, row in enumerate(rows, start=1):
            cell_xml = []
            for c_i, val in enumerate(row):
                if val is None or val == "":
                    continue
                col_letter = chr(ord("A") + c_i)
                ref = f"{col_letter}{r_i}"
                if isinstance(val, (int, float)):
                    cell_xml.append(f'<c r="{ref}"><v>{val}</v></c>')
                else:
                    cell_xml.append(f'<c r="{ref}" t="s"><v>{s_idx(str(val))}</v></c>')
            if cell_xml:
                row_xml.append(f'<row r="{r_i}">{"".join(cell_xml)}</row>')
        sheet_files[f"xl/worksheets/sheet{i}.xml"] = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetData>{"".join(row_xml)}</sheetData></worksheet>'
        )

    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + "".join(f"<si><t>{s}</t></si>" for s in shared)
        + "</sst>"
    )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets>{"".join(wb_sheets_xml)}</sheets></workbook>'
    )
    rels_doc = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(rels_xml)
        + "</Relationships>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_doc)
        zf.writestr("xl/sharedStrings.xml", shared_xml)
        for path, xml_text in sheet_files.items():
            zf.writestr(path, xml_text)
    return buf.getvalue()


def _build_docx(paragraphs, table_rows=()):
    p_xml = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    tbl_xml = ""
    if table_rows:
        tr_xml = "".join(
            "<w:tr>"
            + "".join(f"<w:tc><w:p><w:r><w:t>{c}</w:t></w:r></w:p></w:tc>" for c in row)
            + "</w:tr>"
            for row in table_rows
        )
        tbl_xml = f"<w:tbl>{tr_xml}</w:tbl>"
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{p_xml}{tbl_xml}</w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()


class RecipeDocumentImportTests(unittest.TestCase):
    def test_multi_tab_xlsx_extracts_each_non_empty_tab_separately(self):
        xlsx = _build_xlsx([
            ("Grandma Chili", [
                ["Amount", "Unit", "Ingredient"],
                [1, "lb", "ground beef"],
                [0.5, "tsp", "cumin"],
                ["Instructions", "Brown beef and simmer with cumin for 30 minutes."],
            ]),
            ("Blank Notes", [[""]]),
            ("Banana Bread", [
                ["3 ripe bananas"],
                ["1.5 cups all-purpose flour"],
                ["Bake at 350 F for 55 minutes."],
            ]),
        ])
        self.assertTrue(is_recipe_document("family_recipes.xlsx"))
        docs = extract_recipe_documents(xlsx, "family_recipes.xlsx")
        self.assertEqual(2, len(docs))
        self.assertEqual("Grandma Chili", docs[0][0])
        self.assertEqual("spreadsheet", docs[0][2])
        self.assertIn("1 | lb | ground beef", docs[0][1])
        self.assertIn("0.5 | tsp | cumin", docs[0][1])
        self.assertEqual("Banana Bread", docs[1][0])
        self.assertIn("3 ripe bananas", docs[1][1])

    def test_docx_csv_txt_and_legacy_xls_handling(self):
        docx = _build_docx(
            ["Weeknight Pasta", "Boil pasta and toss with garlic butter."],
            table_rows=[["8 oz", "spaghetti"], ["2 tbsp", "butter"]],
        )
        docs = extract_recipe_documents(docx, "pasta.docx")
        self.assertEqual(1, len(docs))
        self.assertEqual(("pasta", "document"), (docs[0][0], docs[0][2]))
        self.assertIn("Weeknight Pasta", docs[0][1])
        self.assertIn("8 oz | spaghetti", docs[0][1])

        csv_docs = extract_recipe_documents(b"Qty,Item\n2 cups,oats\n1 cup,milk\nSimmer 5 min.\n", "oats.csv")
        self.assertEqual("spreadsheet", csv_docs[0][2])
        self.assertIn("2 cups | oats", csv_docs[0][1])

        txt_docs = extract_recipe_documents(b"Garlic Toast\n2 slices bread\n1 clove garlic\nToast until crisp.\n", "toast.txt")
        self.assertEqual("document", txt_docs[0][2])

        with self.assertRaisesRegex(UnsupportedRecipeDocument, r"\.xlsx"):
            extract_recipe_documents(b"\xd0\xcf\x11\xe0", "old_recipes.xls")

    def test_scanned_image_only_pdf_renders_pages_for_high_detail_vision(self):
        import fitz
        from PIL import Image, ImageDraw

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            img_path = tmp_path / "card.png"
            img = Image.new("RGB", (600, 400), "white")
            ImageDraw.Draw(img).text((20, 20), "Handwritten Chili\n1 lb beef", fill="black")
            img.save(img_path)

            pdf_path = tmp_path / "scanned.pdf"
            doc = fitz.open()
            page = doc.new_page(width=600, height=400)
            page.insert_image(page.rect, filename=str(img_path))
            doc.save(str(pdf_path))
            doc.close()

            self.assertEqual("", RecipeOCRService._pdf_text(pdf_path))
            seen = []

            class FakeCompletions:
                def create(self, **kwargs):
                    seen.append(kwargs)
                    content = json.dumps({
                        "title": "Handwritten Chili",
                        "ingredients_text": "1 lb beef",
                        "instructions_text": "Cook until browned.",
                        "sections": [],
                        "details": {},
                    })
                    return SimpleNamespace(
                        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                        usage=SimpleNamespace(prompt_tokens=1200, completion_tokens=200),
                    )

            fake_openai = SimpleNamespace(OpenAI=lambda **kw: SimpleNamespace(
                chat=SimpleNamespace(completions=FakeCompletions())))
            with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), \
                    patch.dict(sys.modules, {"openai": fake_openai}):
                svc = RecipeOCRService(tmp_path)
                out = svc.extract_group({
                    "id": 1,
                    "label": "Scanned Chili",
                    "layout": "pdf",
                    "images": [{"filename": "scanned.pdf", "side": "pdf",
                                "content_type": "application/pdf", "original_filename": "scanned.pdf"}],
                })
            self.assertEqual("extracted", out["status"])
            parts = seen[0]["messages"][1]["content"]
            image_parts = [p for p in parts if p.get("type") == "image_url"]
            self.assertEqual(1, len(image_parts))
            self.assertEqual("high", image_parts[0]["image_url"]["detail"])

    def test_upload_multi_tab_excel_creates_one_group_per_tab_and_skips_text_thumbnails(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Database(db_path=str(Path(tmp.name) / "test.db"))
        self.addCleanup(db.connect().close)
        db.init()
        old_db = api.db
        old_uploads = api.recipe_uploads_dir
        old_cloud = api.cloud_persistence
        api.db = db
        api.recipe_uploads_dir = Path(tmp.name) / "recipe_images"
        api.recipe_uploads_dir.mkdir(parents=True, exist_ok=True)
        api.cloud_persistence = SimpleNamespace(enabled=False, sync_upload_file=lambda p: False, ensure_upload_local=lambda p: None)
        ai_usage.configure(db)
        self.addCleanup(lambda: (
            setattr(api, "db", old_db),
            setattr(api, "recipe_uploads_dir", old_uploads),
            setattr(api, "cloud_persistence", old_cloud),
            ai_usage.configure(None),
        ))

        uid = db.create_user("excel-owner@example.com", "Owner", "x", "admin")
        db.connect().execute("UPDATE users SET status='active' WHERE id=?", (uid,))
        db.connect().commit()
        session = secrets.token_urlsafe(16)
        db.create_session(uid, api.hash_session_token(session), (datetime.utcnow() + timedelta(days=1)).isoformat())

        ctx = set_current_user_id(uid)
        try:
            recipe_app = api.get_recipe_app_context(include_library=False, run_maintenance=False)
        finally:
            reset_current_user_id(ctx)

        client = TestClient(api.app, follow_redirects=False)
        client.cookies.set(api.SESSION_COOKIE_NAME, session)
        xlsx = _build_xlsx([
            ("Taco Seasoning", [["2 tbsp", "chili powder"], ["1 tbsp", "cumin"], ["Mix together."]]),
            ("Salsa Verde", [["1 lb", "tomatillos"], ["2", "jalapenos"], ["Roast and blend."]]),
        ])
        resp = client.post(
            "/apps/recipes/import/upload",
            data={
                "project_id": str(recipe_app["project"]["id"]),
                "action_id": str(recipe_app["import_action"]["id"]),
                "import_mode": "single",
                "source_attribution": "Friend's Excel",
            },
            files=[("files", ("recipes.xlsx", xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))],
        )
        self.assertEqual(303, resp.status_code, resp.text)

        ctx = set_current_user_id(uid)
        try:
            groups = db.get_recipe_image_groups(recipe_app["import_action"]["id"])
        finally:
            reset_current_user_id(ctx)
        self.assertEqual({"Taco Seasoning", "Salsa Verde"}, {g["label"] for g in groups})
        self.assertEqual(2, len(groups))
        self.assertTrue(all(g["layout"] == "spreadsheet" for g in groups))
        self.assertIsNone(api._recipe_thumbnail_details({"thumbnail_filename": "recipe_images/abc.txt", "thumbnail_candidates": "recipe_images/abc.txt"}))


if __name__ == "__main__":
    unittest.main()
