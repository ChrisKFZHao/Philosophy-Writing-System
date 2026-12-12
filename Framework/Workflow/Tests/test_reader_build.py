"""Tests for reader-build.py."""

from __future__ import annotations

import http.client
import importlib.util
import io
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "Scripts" / "reader-build.py"
SERVE_SCRIPT = Path(__file__).resolve().parents[1] / "Scripts" / "reader-serve.py"
REPO_ROOT = Path(__file__).resolve().parents[3]
STEM = "Author_2019_Title"
REAL_STEM = "Srinivasan_2018_The-Aptness-of-Anger"
REAL_READER = REPO_ROOT / "Private/Bibliography/Reader" / REAL_STEM
REAL_BLOCKS = REPO_ROOT / "Private/Bibliography/Extract" / REAL_STEM / "blocks.jsonl"


def load_build_module():
    spec = importlib.util.spec_from_file_location("reader_build", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_serve_module():
    spec = importlib.util.spec_from_file_location("reader_serve_for_tests", SERVE_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BUILD = load_build_module()
SERVE = load_serve_module()


def make_unit(unit_id, text, sha="hash", kind="body", page="10", breaks=None):
    layout = {"kind": kind}
    if breaks:
        layout["page_breaks"] = breaks
    return {"unit_id": unit_id, "text_span": text, "unit_sha256": sha,
            "locator": {"kind": "page", "value": page}, "layout": layout}


def make_translation(unit_id, zh, sha="hash"):
    return {"unit_id": unit_id, "unit_sha256": sha, "zh": zh,
            "model": "test-model", "glossary": "test-glossary"}


class ReaderBuildTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        template = self.root / "Framework/Workflow/Templates/Reader/reader.html"
        template.parent.mkdir(parents=True)
        template.write_text("__READER_DATA__", encoding="utf-8")
        self.bibliography = self.root / "Private/Bibliography"
        self.extract = self.bibliography / "Extract" / STEM
        self.reader = self.bibliography / "Reader" / STEM
        self.extract.mkdir(parents=True)
        self.reader.mkdir(parents=True)
        self.out = self.root / "out/reader.html"

    def write_blocks(self, *records):
        lines = [json.dumps(record, ensure_ascii=False) for record in records]
        (self.extract / "blocks.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def write_translations(self, *records, name="translation-part1.jsonl"):
        lines = [json.dumps(record, ensure_ascii=False) for record in records]
        (self.reader / name).write_text("\n".join(lines) + "\n", encoding="utf-8")

    def write_json(self, name, value):
        (self.reader / name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def run_build(self, stem=STEM):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = BUILD.main([stem, "--root", str(self.root), "--out", str(self.out)])
        text = stdout.getvalue()
        return code, (json.loads(text) if text.strip() else None)

    def data(self):
        return json.loads(self.out.read_text(encoding="utf-8"))

    def test_unit_selection_and_order(self):
        self.write_blocks(make_unit("u1", "one"), make_unit("u2", "two"),
                          make_unit("u3", "three"))
        self.write_translations(make_translation("u3", "三"), make_translation("u1", "一"))
        code, report = self.run_build()
        self.assertEqual(code, 0)
        self.assertEqual([unit["id"] for unit in self.data()["units"]], ["u1", "u3"])
        self.assertEqual(report["units"], 2)
        self.assertTrue((self.out.parent / "reader.check.json").is_file())

    def test_footnotes_split_out(self):
        self.write_blocks(make_unit("u1", "body"), make_unit("u2", "note", kind="footnote"))
        self.write_translations(make_translation("u1", "正文"), make_translation("u2", "脚注"))
        code, report = self.run_build()
        self.assertEqual(code, 0)
        data = self.data()
        self.assertEqual([unit["id"] for unit in data["units"]], ["u1"])
        self.assertEqual([note["id"] for note in data["footnotes"]], ["u2"])
        self.assertEqual(report["footnotes"], 1)

    def test_footnote_notes_split_and_pair(self):
        self.write_blocks(make_unit("u1", "body"),
                          make_unit("f1", "1One note. 2Second note.", kind="footnote"))
        self.write_translations(make_translation("u1", "正文"),
                                make_translation("f1", "1 第一注。2 第二注。"))
        code, report = self.run_build()
        self.assertEqual(code, 0)
        notes = self.data()["footnote_notes"]
        self.assertEqual([note["n"] for note in notes], ["1", "2"])
        self.assertEqual([note["en"] for note in notes], ["One note.", "Second note."])
        self.assertEqual([note["zh"] for note in notes], ["第一注。", "第二注。"])
        self.assertEqual([note["page"] for note in notes], ["10", "10"])
        self.assertEqual([note["unit"] for note in notes], ["f1", "f1"])
        self.assertEqual(report["footnote_notes"], 2)

    def test_footnote_notes_number_sequence_across_units(self):
        self.write_blocks(
            make_unit("f1", "1First note 2001. 2Second note.", kind="footnote", page="1"),
            make_unit("f2", "3Third note. 2005 is a year, not a note.",
                      kind="footnote", page="2"))
        self.write_translations(make_translation("f1", "一"), make_translation("f2", "二"))
        code, _ = self.run_build()
        self.assertEqual(code, 0)
        notes = self.data()["footnote_notes"]
        self.assertEqual([note["n"] for note in notes], ["1", "2", "3"])
        self.assertEqual(notes[0]["en"], "First note 2001.")
        self.assertEqual(notes[2]["en"], "Third note. 2005 is a year, not a note.")

    def test_footnote_notes_null_entries(self):
        self.write_blocks(
            make_unit("f1", "*For invaluable discussion, my thanks to Jane.", kind="footnote"),
            make_unit("f2", "VC 2017 John Wiley & Sons Ltd", kind="footnote", page="11"))
        self.write_translations(make_translation("f1", "*感谢宝贵讨论。"),
                                make_translation("f2", "版权信息"))
        code, _ = self.run_build()
        self.assertEqual(code, 0)
        notes = self.data()["footnote_notes"]
        self.assertIsNone(notes[0]["n"])
        self.assertEqual(notes[0]["kind"], "acknowledgement")
        self.assertEqual(notes[0]["en"], "*For invaluable discussion, my thanks to Jane.")
        self.assertEqual(notes[0]["zh"], "*感谢宝贵讨论。")
        self.assertIsNone(notes[1]["n"])
        self.assertEqual(notes[1]["kind"], "other")

    def test_footnote_notes_pair_missing_translation_side(self):
        self.write_blocks(make_unit("f1", "1Only English. 2Also English.", kind="footnote"))
        self.write_translations(make_translation("f1", "1 只有第一条。"))
        code, _ = self.run_build()
        self.assertEqual(code, 0)
        notes = self.data()["footnote_notes"]
        self.assertEqual([note["n"] for note in notes], ["1", "2"])
        self.assertEqual(notes[0]["zh"], "只有第一条。")
        self.assertEqual(notes[1]["zh"], "")

    def test_classify_note_kinds(self):
        cases = [
            ("All quotations from The Riverbends Channel 2012.", "citation"),
            ("A phrase Buckley borrows from Oakeshott.", "substantive"),
            ("Seneca 1928, I.1, emphasis added.", "citation"),
            ("Pettigrove 2012; Nussbaum 2016.", "citation"),
            ("King 1998, ch. 25.", "citation"),
            ("Bell 2009; Callard forthcoming.", "citation"),
            ("While the ancient Greeks disagreed about whether (free) men should get angry, "
             "there was consensus that anger was impermissible in women (and slaves). "
             "For discussion see Harris 2002 and Burkert 1985.", "substantive"),
            ("For further discussion of this point, see Jones 2001.", "citation"),
            ("See also Smith 2000.", "citation"),
        ]
        for text, expected in cases:
            kind, applied = BUILD.classify_note(text, 1, {})
            self.assertEqual(kind, expected, text)
            self.assertFalse(applied)
        kind, applied = BUILD.classify_note(
            "*For invaluable discussion of these issues, my thanks to Stephen Darwall.",
            None, {})
        self.assertEqual(kind, "acknowledgement")
        self.assertFalse(applied)

    def test_footnote_notes_override(self):
        self.write_blocks(make_unit("f1", "1Seneca 1928, I.1, emphasis added.",
                                    kind="footnote"))
        self.write_translations(make_translation("f1", "1 Seneca 1928, I.1，着重号。"))
        self.write_json("reader.json", {"footnote_kinds": {"1": "substantive"}})
        code, _ = self.run_build()
        self.assertEqual(code, 0)
        note = self.data()["footnote_notes"][0]
        self.assertEqual(note["kind"], "substantive")
        self.assertTrue(note["override"])

    def test_page_markers_inserted_at_offsets(self):
        breaks = [{"offset": 2, "page_label": "12"}, {"offset": 4, "page_label": "13"}]
        self.write_blocks(make_unit("u1", "abcdef", breaks=breaks))
        self.write_translations(make_translation("u1", "ab⟦p12⟧cd⟦p13⟧ef"))
        code, _ = self.run_build()
        self.assertEqual(code, 0)
        self.assertEqual(self.data()["units"][0]["en"], "ab⟦p12⟧cd⟦p13⟧ef")

    def test_stale_translation_is_an_error_and_excluded(self):
        self.write_blocks(make_unit("u1", "one", sha="current"),
                          make_unit("u2", "two", sha="hash"))
        self.write_translations(make_translation("u1", "一", sha="old"),
                                make_translation("u2", "二"))
        code, report = self.run_build()
        self.assertEqual(code, 1)
        self.assertIn("stale:u1", report["errors"])
        self.assertEqual([unit["id"] for unit in self.data()["units"]], ["u2"])

    def test_later_translation_line_wins(self):
        self.write_blocks(make_unit("u1", "one"))
        self.write_translations(make_translation("u1", "旧"))
        self.write_translations(make_translation("u1", "新"), name="translation-part2.jsonl")
        code, _ = self.run_build()
        self.assertEqual(code, 0)
        self.assertEqual(self.data()["units"][0]["zh"], "新")

    def test_page_marker_mismatch_is_an_error(self):
        self.write_blocks(make_unit("u1", "abcd",
                                    breaks=[{"offset": 2, "page_label": "9"}]))
        self.write_translations(make_translation("u1", "译文"))
        code, report = self.run_build()
        self.assertEqual(code, 1)
        self.assertIn("page-markers:u1", report["errors"])

    def test_anchor_warnings(self):
        self.write_blocks(make_unit("u1", "source text"), make_unit("u2", "two"))
        self.write_translations(make_translation("u1", "翻译文字"))
        self.write_json("agent-notes.json", {"notes": [
            {"id": "n1", "unit_id": "u1", "kind": "term",
             "anchor_en": "missing", "anchor_zh": "翻译", "title": "t", "body": "b"},
            {"id": "n2", "unit_id": "u1", "kind": "term",
             "anchor_en": "source", "anchor_zh": "不存在", "title": "t", "body": "b"},
            {"id": "n3", "unit_id": "u2", "kind": "context",
             "anchor_en": "two", "title": "t", "body": "b"},
        ]})
        code, report = self.run_build()
        self.assertEqual(code, 0)
        self.assertIn("anchor-en:n1", report["warnings"])
        self.assertNotIn("anchor-zh:n1", report["warnings"])
        self.assertIn("anchor-zh:n2", report["warnings"])
        self.assertNotIn("anchor-en:n2", report["warnings"])
        self.assertIn("note-unit:n3", report["warnings"])

    def test_reader_json_overrides_and_epigraph(self):
        self.write_blocks(make_unit("u1", "one"), make_unit("u2", "two"))
        self.write_translations(make_translation("u1", "一"), make_translation("u2", "二"))
        self.write_json("reader.json", {
            "key": "KEY-1", "title_zh": "中文题", "author_zh": "作者",
            "venue": "期刊", "section_label": "第一节",
            "epigraph": ["u2"], "footer": "页脚",
        })
        code, _ = self.run_build()
        self.assertEqual(code, 0)
        data = self.data()
        self.assertEqual(data["meta"]["key"], "KEY-1")
        self.assertEqual(data["meta"]["title_zh"], "中文题")
        self.assertEqual(data["meta"]["author_zh"], "作者")
        self.assertEqual(data["meta"]["venue"], "期刊")
        self.assertEqual(data["meta"]["section_label"], "第一节")
        self.assertEqual(data["meta"]["footer"], "页脚")
        self.assertFalse(data["units"][0]["epigraph"])
        self.assertTrue(data["units"][1]["epigraph"])

    def test_reader_json_skip_removes_units_and_warns_unknown(self):
        self.write_blocks(make_unit("u1", "one"), make_unit("u2", "two"),
                          make_unit("u3", "three"))
        self.write_translations(make_translation("u1", "一"), make_translation("u2", "二"),
                                make_translation("u3", "三"))
        self.write_json("reader.json", {"skip": ["u2", "ghost"]})
        code, report = self.run_build()
        self.assertEqual(code, 0)
        self.assertEqual([unit["id"] for unit in self.data()["units"]], ["u1", "u3"])
        self.assertEqual(report["units"], 2)
        self.assertIn("skip-unknown:ghost", report["warnings"])
        self.assertNotIn("skip-unknown:u2", report["warnings"])

    def test_reader_json_en_overrides_replace_text_and_warn_unknown(self):
        self.write_blocks(make_unit("u1", "(cid:1) broken source"),
                          make_unit("u2", "untouched source"))
        self.write_translations(make_translation("u1", "一"), make_translation("u2", "二"))
        self.write_json("reader.json", {"en_overrides": {
            "u1": "Corrected source text.", "ghost": "ignored"}})
        code, report = self.run_build()
        self.assertEqual(code, 0)
        units = {unit["id"]: unit for unit in self.data()["units"]}
        self.assertEqual(units["u1"]["en"], "Corrected source text.")
        self.assertEqual(units["u2"]["en"], "untouched source")
        self.assertIn("en-override-unknown:ghost", report["warnings"])
        self.assertNotIn("cid-glyphs:u1", report["warnings"])

    def test_en_overrides_keep_page_markers(self):
        breaks = [{"offset": 2, "page_label": "12"}]
        self.write_blocks(make_unit("u1", "abcdef", breaks=breaks))
        self.write_translations(make_translation("u1", "ab⟦p12⟧cd"))
        self.write_json("reader.json", {"en_overrides": {"u1": "uvwxyz"}})
        code, report = self.run_build()
        self.assertEqual(code, 0)
        self.assertEqual(self.data()["units"][0]["en"], "uv⟦p12⟧wxyz")

    def test_page_labels_kind_override_and_unknown_warning(self):
        self.write_blocks(
            make_unit("u1", "one", page="image 2"),
            make_unit("u2", "two", page="image 2-image 3"),
            make_unit("u3", "quote", page="image 3", kind="blockquote"))
        self.write_translations(make_translation("u1", "一"), make_translation("u2", "二"),
                                make_translation("u3", "三"))
        self.write_json("reader.json", {
            "page_labels": {"image 2": "248", "image 3": "249", "image 99": "999"},
            "kinds": {"u3": "body", "ghost": "body"},
        })
        code, report = self.run_build()
        self.assertEqual(code, 0)
        data = self.data()
        self.assertEqual([unit["page"] for unit in data["units"]], ["248", "248-249", "249"])
        self.assertEqual([unit["kind"] for unit in data["units"]], ["body", "body", "body"])
        self.assertIn("kind-unknown:ghost", report["warnings"])
        self.assertIn("page-label-unknown:image 99", report["warnings"])

    def test_flow_auto_is_on_by_default(self):
        self.write_blocks(
            make_unit("u1", "First sentence"),
            make_unit("u2", "continued in lower case."))
        self.write_translations(make_translation("u1", "一"), make_translation("u2", "二"))
        code, _ = self.run_build()
        self.assertEqual(code, 0)
        self.assertEqual([unit["flow"] for unit in self.data()["units"]], [False, True])

    def test_flow_auto_and_overrides(self):
        self.write_blocks(
            make_unit("u1", "First sentence"),
            make_unit("u2", "continued in lower case."),
            make_unit("u3", "Third paragraph."))
        self.write_translations(make_translation("u1", "一"), make_translation("u2", "二"),
                                make_translation("u3", "三"))
        self.write_json("reader.json", {"flow": {"auto": True}})
        code, report = self.run_build()
        self.assertEqual(code, 0)
        self.assertEqual([unit["flow"] for unit in self.data()["units"]],
                         [False, True, False])
        self.assertEqual(report["flow_units"], 1)
        self.write_json("reader.json", {"flow": {"auto": True, "off": ["u2"], "on": ["u3"]}})
        code, report = self.run_build()
        self.assertEqual(code, 0)
        self.assertEqual([unit["flow"] for unit in self.data()["units"]],
                         [False, False, True])
        self.write_json("reader.json", {"flow": {"on": ["u9"]}})
        code, report = self.run_build()
        self.assertEqual(code, 0)
        self.assertIn("flow-unknown:u9", report["warnings"])

    def test_flow_stops_at_closed_paragraph_and_non_body(self):
        self.write_blocks(
            make_unit("u1", "A complete sentence."),
            make_unit("u2", "lower case after a full stop."),
            make_unit("h1", "Heading", kind="heading"),
            make_unit("u3", "lower case after a heading."))
        self.write_translations(make_translation("u1", "一"), make_translation("u2", "二"),
                                make_translation("h1", "标题"), make_translation("u3", "三"))
        self.write_json("reader.json", {"flow": {"auto": True}})
        code, _ = self.run_build()
        self.assertEqual(code, 0)
        self.assertEqual([unit["flow"] for unit in self.data()["units"]],
                         [False, False, False, False])

    def test_colophon_keeps_labelled_page_numbers(self):
        self.write_blocks(make_unit("u1", "one", page="p. 848"))
        self.write_translations(make_translation("u1", "一"))
        code, _ = self.run_build()
        self.assertEqual(code, 0)
        self.assertIn("848", self.data()["meta"]["colophon"])

    def test_index_author_title_and_year(self):
        index = "\n".join([
            "# Index",
            "## Reference Inventory",
            "| KEY | Author | Title | PDF | Zotero | Analysis Level | Topics | Used By |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
            '| TEST-KEY | Srinivasan, Amia & Smith, John | "The Aptness of Anger" (2018) '
            "| PDF/Author_2019_Title.pdf | Z | Level 3 | anger | x |",
        ])
        (self.bibliography / "INDEX.md").write_text(index, encoding="utf-8")
        self.write_blocks(make_unit("u1", "one"))
        self.write_translations(make_translation("u1", "一"))
        code, _ = self.run_build()
        self.assertEqual(code, 0)
        meta = self.data()["meta"]
        self.assertEqual(meta["key"], "TEST-KEY")
        self.assertEqual(meta["author"], "Amia Srinivasan & John Smith")
        self.assertEqual(meta["title"], "The Aptness of Anger")
        self.assertEqual(meta["year"], "2019")

    def test_script_close_is_escaped(self):
        self.write_blocks(make_unit("u1", "one"))
        self.write_translations(make_translation("u1", "危险 </script> 文字"))
        code, _ = self.run_build()
        self.assertEqual(code, 0)
        html = self.out.read_text(encoding="utf-8")
        self.assertIn("<\\/script>", html)
        self.assertNotIn("</script>", html)

    def test_figures_payload_and_validation(self):
        self.write_blocks(make_unit("u1", "Caption text."))
        self.write_translations(make_translation("u1", "图注"))
        assets = self.reader / "assets"
        assets.mkdir()
        (assets / "fig-1.png").write_bytes(b"\x89PNG\r\n\x1a\nfake-image")
        self.write_json("figures.json", [{
            "id": "fig-1",
            "after_unit": "u1",
            "src": "assets/fig-1.png",
            "caption_en": "Figure 1: A caption.",
            "caption_zh": "图 1：图注。",
        }])
        code, report = self.run_build()
        self.assertEqual(code, 0)
        self.assertEqual(report["figures"], 1)
        figures = self.data()["figures"]
        self.assertEqual(figures[0]["id"], "fig-1")
        self.assertEqual(figures[0]["after_unit"], "u1")
        self.assertEqual(figures[0]["src"], "assets/fig-1.png")
        self.assertEqual(figures[0]["caption_zh"], "图 1：图注。")
        self.assertEqual(figures[0]["position"], "before")
        self.assertEqual(figures[0]["kind"], "figure")

        (assets / "missing-reference.png").unlink(missing_ok=True)
        outside = self.reader.parent / "outside.png"
        outside.write_bytes(b"outside-asset")
        self.write_json("figures.json", [
            {"id": "g1", "after_unit": "u1", "src": "assets/nope.png"},
            {"id": "g2", "after_unit": "u1", "src": "../outside.png"},
        ])
        code, report = self.run_build()
        self.assertEqual(code, 1)
        self.assertEqual(report["figures"], 0)
        self.assertIn("figure-src-missing:g1", report["errors"])
        self.assertIn("figure-src-invalid:g2", report["errors"])
        self.assertEqual(self.data()["figures"], [])

    def test_figures_template_renders_lazy_paper_plate_figure(self):
        actual = REPO_ROOT / "Framework/Workflow/Templates/Reader/reader.html"
        template_text = actual.read_text(encoding="utf-8")
        for marker in (
            "doc-figure",
            'loading="lazy"',
            "figcaption",
            "data.figures",
            "body.night .doc-figure img",
            "background: #fbf8f0",
        ):
            self.assertIn(marker, template_text)
        target = self.root / "Framework/Workflow/Templates/Reader/reader.html"
        target.write_text(template_text, encoding="utf-8")
        self.write_blocks(make_unit("u1", "Caption text."))
        self.write_translations(make_translation("u1", "图注"))
        assets = self.reader / "assets"
        assets.mkdir()
        (assets / "fig-1.png").write_bytes(b"image-bytes")
        self.write_json("figures.json", [{
            "id": "fig-1", "after_unit": "u1", "position": "after",
            "src": "assets/fig-1.png", "caption_en": "Figure 1",
            "caption_zh": "图 1", "kind": "equation",
        }])
        code, report = self.run_build()
        self.assertEqual(code, 0)
        html = self.out.read_text(encoding="utf-8")
        self.assertIn("assets/fig-1.png", html)
        self.assertIn('"figures"', html)
        self.assertNotIn("__READER_DATA__", html)

    def test_latex_equation_entry_without_src_passes(self):
        self.write_blocks(make_unit("u1", "Equation follows."))
        self.write_translations(make_translation("u1", "公式如下。"))
        latex = r"\int_0^1 x^2\,\mathrm{d}x = \frac{1}{3}"
        self.write_json("figures.json", [{
            "id": "eq-1",
            "after_unit": "u1",
            "kind": "equation",
            "latex": latex,
            "number": "(3.1)",
            "caption_en": "Equation caption.",
            "caption_zh": "公式说明。",
        }])
        code, report = self.run_build()
        self.assertEqual(code, 0)
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["figures"], 1)
        figure = self.data()["figures"][0]
        self.assertEqual(figure["id"], "eq-1")
        self.assertEqual(figure["kind"], "equation")
        self.assertEqual(figure["latex"], latex)
        self.assertEqual(figure["number"], "(3.1)")
        self.assertNotIn("src", figure)
        self.assertEqual(figure["caption_en"], "Equation caption.")

    def test_latex_equation_defaults_kind_and_keeps_fallback_src(self):
        self.write_blocks(make_unit("u1", "Equation follows."))
        self.write_translations(make_translation("u1", "公式如下。"))
        assets = self.reader / "assets"
        assets.mkdir()
        (assets / "eq-1.png").write_bytes(b"fallback-image")
        self.write_json("figures.json", [
            {"id": "eq-1", "after_unit": "u1", "latex": "a^2 + b^2 = c^2",
             "src": "assets/eq-1.png"},
            {"id": "bad", "after_unit": "u1", "latex": "   ",
             "src": "assets/missing.png"},
        ])
        code, report = self.run_build()
        self.assertEqual(code, 1)
        figures = self.data()["figures"]
        self.assertEqual(len(figures), 1)
        self.assertEqual(figures[0]["kind"], "equation")
        self.assertEqual(figures[0]["latex"], "a^2 + b^2 = c^2")
        self.assertEqual(figures[0]["src"], "assets/eq-1.png")
        self.assertIn("figure-src-missing:bad", report["errors"])

    def test_template_has_local_katex_mount_and_equation_styles(self):
        actual = REPO_ROOT / "Framework/Workflow/Templates/Reader/reader.html"
        template_text = actual.read_text(encoding="utf-8")
        for marker in (
            "/vendor/katex/",
            "../../../../Framework/Workflow/Templates/Reader/vendor/katex/",
            'location.protocol === "file:"',
            "katex.min.css",
            "katex.min.js",
            "doc-equation",
            "eq-katex",
            "data-latex",
            "eq-number",
            "katex.render(fig.latex",
            "displayMode: true",
            "throwOnError: false",
            'strict: "ignore"',
            "overflow-x: auto",
            "color: var(--ink)",
            "background: transparent",
        ):
            self.assertIn(marker, template_text)
        # Vendored runtime assets are present and non-empty.
        vendor = REPO_ROOT / "Framework/Workflow/Templates/Reader/vendor/katex"
        for name in ("katex.min.js", "katex.min.css",
                     "fonts/KaTeX_Main-Regular.woff2"):
            path = vendor / name
            self.assertTrue(path.is_file(), name)
            self.assertGreater(path.stat().st_size, 0, name)

    def test_template_paragraph_english_contract(self):
        """The reader template renders Chinese per unit and English per paragraph."""
        actual = REPO_ROOT / "Framework/Workflow/Templates/Reader/reader.html"
        text = actual.read_text(encoding="utf-8")
        markers = (
            # Paragraph-level DOM and join helper.
            "function joinEnglish(parts)",
            'paraZh = document.createElement("div");',
            'paraZh.className = "para-zh";',
            'paraEn = document.createElement("div");',
            'paraEn.className = "para-en";',
            'paraEn.lang = "en";',
            'para.className = "para kind-" + u.kind + (u.epigraph ? " epigraph" : "");',
            'el.innerHTML = `<span class="zh" lang="zh-CN">${zh}</span>`;',
            "paraZh.appendChild(el);",
            'enParts.push(typeof u.en === "string" ? u.en : "");',
            'inline(joinEnglish(enParts), "en")',
            # Default single-column CSS.
            ".para-zh { display: block; }",
            ".para-zh > .unit { display: inline; }",
            ".para-en { display: none; margin: .55em 0 .5em; padding-left: 1.1em; "
            "border-left: 1px solid var(--hair); font: .84em/1.75 var(--latin); "
            "color: var(--soft); text-align: left; hyphens: auto; }",
            ".para.open .para-en { display: block; animation: fade .3s ease-out; }",
            ".para-en .pb::after { display: none; }",
            ".fns .unit .en",
            ".fns .unit.open .en",
            # Special paragraph kinds and parallel mode.
            ".para.kind-blockquote .para-zh, .para.kind-blockquote .para-en "
            "{ margin-left: 2em; font-size: .92em; color: var(--soft); }",
            ".para.kind-heading .para-zh { font-weight: 600; text-align: center; "
            "letter-spacing: .15em; }",
            ".para.kind-heading .para-en { text-align: center; border-left: 0; "
            "padding-left: 0; font-style: italic; }",
            ".para.epigraph .para-zh, .para.epigraph .para-en { text-align: right; "
            "font-size: .92em; color: var(--soft); letter-spacing: .05em; }",
            "body.parallel .para { display: grid; grid-template-columns: 1fr 1fr; "
            "column-gap: 2.2rem; align-items: start; }",
            "body.parallel .para .para-en { display: block; margin: 0; animation: none; }",
            "body.parallel .para .unit .zh { cursor: text; }",
            "body.parallel .para > .note { grid-column: 1 / -1; }",
            "body.parallel .fns .unit { display: grid; grid-template-columns: 1fr 1fr; "
            "column-gap: 2.2rem; align-items: start; }",
            "body.parallel .fns .unit .en { display: block; margin: 0; animation: none; }",
            # Interactions.
            'const paraEl = zh.closest(".para");',
            '(paraEl || zh.parentElement).classList.toggle("open");',
            'document.querySelectorAll(".para, .fns .unit").forEach(el => '
            'el.classList.add("open"));',
        )
        for marker in markers:
            self.assertIn(marker, text)
        # The old per-unit English wrapper and grid rows must be gone.
        self.assertNotIn('<span class="en" lang="en">${inline(u.en, "en")}</span>', text)
        self.assertNotIn("body.parallel .unit { display: grid;", text)
        self.assertNotIn('document.querySelectorAll(".unit").forEach', text)

    @unittest.skipUnless(shutil.which("node"), "node is unavailable")
    def test_join_english_helper_with_node(self):
        template = (REPO_ROOT / "Framework/Workflow/Templates/Reader/reader.html")
        text = template.read_text(encoding="utf-8")
        start = text.index("  function joinEnglish(parts) {")
        end = text.index("\n  function renderZh(raw, anchors) {", start)
        function_source = text[start:end]
        cases = [
            (["pro-", "posals"], "proposals"),
            (["phi-", "losophers"], "philosophers"),
            (["arith-", "meticizing"], "arithmeticizing"),
            (["spatiotem-", "poral"], "spatiotemporal"),
            (["pointil-", "lisme"], "pointillisme"),
            (["un-", "less"], "unless"),
            (["instan-", "taneous"], "instantaneous"),
            (["pre-", "ferred"], "preferred"),
            (["sub-", "tle"], "subtle"),
            (["state-", "ment"], "statement"),
            (["meta-", "physical"], "metaphysical"),
            (["tem-", "porally"], "temporally"),
            (["at-", "at theory."], "at-at theory."),
            (["at-", "tempt"], "attempt"),
            (["anti-", "pointillisme,"], "anti-pointillisme,"),
            (["non-", "standard analysis"], "non-standard analysis"),
            (["self-", "evident"], "self-evident"),
            (["well-", "defined"], "well-defined"),
            (["first-", "order"], "first-order"),
            (["co-", "obtainable facts"], "co-obtainable facts"),
            (["intrinsic-", "extrinsic distinction"], "intrinsic-extrinsic distinction"),
            (["time-", "derivative"], "time-derivative"),
            (["time-deriv-", "ative"], "time-derivative"),
            (["random-tra-", "jectory"], "random-trajectory"),
            (["point-by-", "point facts."], "point-by-point facts."),
            (["action-at-", "a-distance"], "action-at-a-distance"),
            (["derivative-from-", "below"], "derivative-from-below"),
            (["How-", "ever,"], "However,"),
            (["Too-", "ley's;"], "Tooley's;"),
            (["A fact.", ", next"], "A fact., next"),
            (["See", "(note)."], "See (note)."),
            (["text", "; more"], "text; more"),
            (["decisive -", "the objection"], "decisive - the objection"),
            (["ab⟦p12⟧", "cd"], "ab⟦p12⟧ cd"),
            (["pro-", "⟦p3⟧posals"], "pro⟦p3⟧posals"),
        ]
        script = (
            function_source
            + "\nconst cases = " + json.dumps([[c[0], c[1]] for c in cases], ensure_ascii=False) + ";\n"
            + "const got = cases.map(c => joinEnglish(c[0]));\n"
            + "console.log(JSON.stringify(got));\n"
        )
        path = self.root / "join_english_test.js"
        path.write_text(script, encoding="utf-8")
        result = subprocess.run(
            [shutil.which("node"), str(path)], capture_output=True, text=True,
            encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        got = json.loads(result.stdout)
        self.assertEqual(got, [expected for _, expected in cases])

    def test_missing_inputs_exit_2(self):
        self.write_translations(make_translation("u1", "一"))
        code, report = self.run_build()
        self.assertEqual(code, 2)
        self.assertIsNone(report)

        self.write_blocks(make_unit("u1", "one"))
        (self.reader / "translation-part1.jsonl").unlink()
        code, report = self.run_build()
        self.assertEqual(code, 2)
        self.assertIsNone(report)

    @unittest.skipUnless(REAL_BLOCKS.is_file() and REAL_READER.is_dir(),
                         "real Srinivasan files are absent")
    def test_real_srinivasan_build(self):
        out = self.root / "real/reader.html"
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = BUILD.main([REAL_STEM, "--root", str(REPO_ROOT), "--out", str(out)])
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["errors"], [])
        self.assertGreater(report["units"], 10)
        self.assertEqual(code, 0)
        self.assertTrue(out.is_file())



    def test_footnote_markers_always_visible_and_clickable(self):
        """Chinese footnote call marks must render as superscripts, never hidden."""
        actual = REPO_ROOT / "Framework/Workflow/Templates/Reader/reader.html"
        text = actual.read_text(encoding="utf-8")
        self.assertIn(r"const PB = /⟦p([^⟧]+)⟧/g, FN = /\[(\d{1,3})\]/g;", text)
        self.assertIn('<sup class="fn" data-n="${n}">${n}</sup>', text)
        self.assertIn("sup.fn {", text)
        # Call marks stay visible by default; only citation-only endnote entries fold.
        self.assertNotIn("sup.fn.fn-cite { display: none", text)
        self.assertIn("body:not(.show-cites) .fns .fn-minor", text)
        self.assertIn('fn.classList.contains("fn-cite") && !prefs.cites', text)
        self.assertIn("entry.unit}:n${entry.n}", text)


    def test_template_renders_inline_math_delimiters(self):
        actual = REPO_ROOT / "Framework/Workflow/Templates/Reader/reader.html"
        text = actual.read_text(encoding="utf-8")
        for marker in (
            "function plainText(",
            "function inline(",
            "math-inline",
            "data-latex",
            "function renderInlineMath(",
            "function renderAllMath(",
            "renderInlineMath(tip)",
            ".math-inline .katex",
            'displayMode: false',
        ):
            self.assertIn(marker, text)

    def test_raw_inline_math_is_a_build_error(self):
        self.write_blocks(make_unit("u1", "Let x_t hold."))
        self.write_translations(make_translation(
            "u1", "令 $x_t$ 成立，且 y_i 不成立。"))
        code, report = self.run_build()
        self.assertEqual(code, 1)
        self.assertIn("raw-inline-math:u1", report["errors"])

    def test_delimited_inline_math_passes_build(self):
        self.write_blocks(make_unit("u1", "Let x_t hold."))
        self.write_translations(make_translation(
            "u1", "令 $x_t$ 与 \\(y^2\\) 成立。"))
        code, report = self.run_build()
        self.assertEqual(code, 0)
        self.assertEqual(report["errors"], [])
        self.assertEqual(self.data()["units"][0]["zh"], "令 $x_t$ 与 \\(y^2\\) 成立。")


class ReaderServePortalTests(unittest.TestCase):
    STEM = "Author_2019_Title"
    OTHER = "Other_2020_Text"
    LOOSE = "Loose_2021_Thing"
    FRESH = "Fresh_2024_New-Paper"

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        template = self.root / "Framework/Workflow/Templates/Reader/reader.html"
        template.parent.mkdir(parents=True)
        template.write_text(
            '<!doctype html><meta charset="utf-8"><title>t</title>'
            'PORTAL-READER-OK<script id="reader-data" type="application/json">'
            '__READER_DATA__</script>', encoding="utf-8")
        self.bibliography = self.root / "Private/Bibliography"
        self.bibliography.mkdir(parents=True)
        self.index_rows = [
            self.index_row("TEST-ANGER", "Srinivasan, Amia",
                           '"The Aptness of Anger" (2018)', self.STEM,
                           "instantaneous-velocity"),
            self.index_row("TEST-OTHER", "Doe, Jane", '"Other Text" (2020)',
                           self.OTHER, "dretske-laws-of-nature"),
            self.index_row("TEST-LOOSE", "Roe, Mary", '"Loose Work" (2021)',
                           self.LOOSE, "—"),
        ]
        self.write_index(self.index_rows)
        self.make_reader(self.STEM, key="TEST-ANGER", title_zh="愤怒的合适性",
                         author_zh="阿米娅·斯里尼瓦桑", notes=2, figures=3,
                         analysis=True)
        self.make_reader(self.OTHER, key="TEST-OTHER", title_zh="另一文本",
                         author_zh="简·多伊")
        self.make_reader(self.LOOSE, key="TEST-LOOSE", title_zh="散篇")
        self.make_project("instantaneous-velocity", ["TEST-ANGER"], reading=True)
        self.make_project("dretske-laws-of-nature", ["TEST-OTHER"], reading=False)

    # -- fixtures ----------------------------------------------------------
    def index_row(self, key, author, title, stem, used="—"):
        return (f"| {key} | {author} | {title} | PDF/{stem}.pdf | Z |"
                f" Level 2 | topic | {used} |")

    def write_index(self, rows=None):
        rows = rows or []
        text = "\n".join([
            "# Index", "",
            "## Reference Inventory", "",
            "| KEY | Author | Title | PDF | Zotero | Analysis Level | Topics | Used By |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
            *rows, "",
        ])
        (self.bibliography / "INDEX.md").write_text(text, encoding="utf-8")

    def append_index_row(self, row):
        path = self.bibliography / "INDEX.md"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(row + "\n")

    def make_reader(self, stem, *, key=None, title_zh=None, author_zh=None,
                    notes=0, figures=0, analysis=False):
        extract = self.bibliography / "Extract" / stem
        reader = self.bibliography / "Reader" / stem
        extract.mkdir(parents=True)
        reader.mkdir(parents=True)
        block = {"unit_id": "u1", "text_span": "one", "unit_sha256": "hash",
                 "locator": {"kind": "page", "value": "1"},
                 "layout": {"kind": "body"}}
        (extract / "blocks.jsonl").write_text(
            json.dumps(block, ensure_ascii=False) + "\n", encoding="utf-8")
        translation = {"unit_id": "u1", "unit_sha256": "hash", "zh": "一",
                       "model": "m", "glossary": "g"}
        (reader / "translation-part1.jsonl").write_text(
            json.dumps(translation, ensure_ascii=False) + "\n", encoding="utf-8")
        overrides = {}
        if key:
            overrides["key"] = key
        if title_zh:
            overrides["title_zh"] = title_zh
        if author_zh:
            overrides["author_zh"] = author_zh
        if overrides:
            (reader / "reader.json").write_text(
                json.dumps(overrides, ensure_ascii=False), encoding="utf-8")
        if notes:
            items = [{"type": "Annotation", "id": f"urn:uuid:{stem}:{number}",
                      "target": {"source": "u1"}} for number in range(notes)]
            (reader / "user-notes.json").write_text(json.dumps(
                {"type": "AnnotationCollection", "items": items},
                ensure_ascii=False), encoding="utf-8")
        if figures:
            payload = [{"id": f"fig-{number}", "src": f"assets/fig-{number}.png"}
                       for number in range(figures)]
            (reader / "figures.json").write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        if analysis:
            analysis_dir = self.bibliography / "Analysis"
            analysis_dir.mkdir(parents=True, exist_ok=True)
            (analysis_dir / f"{stem}.analysis.md").write_text(
                "# Analysis\n", encoding="utf-8")

    def make_project(self, topic, keys, *, reading=False):
        project = self.root / "Private/Projects" / topic
        project.mkdir(parents=True)
        lines = ["# 文献清单", "",
                 "| KEY | 角色 | 状态 | 备注 |",
                 "| --- | --- | --- | --- |"]
        lines.extend(f"| {key} | core-target | candidate | note |" for key in keys)
        (project / "refs.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        (project / "PROJECT.md").write_text(
            "# Project\n\nPROJECT-MARKDOWN\n", encoding="utf-8")
        if reading:
            reading_dir = project / "reading"
            reading_dir.mkdir()
            (reading_dir / "index.html").write_text(
                '<!doctype html><meta charset="utf-8"><title>导航</title>'
                '<link rel="stylesheet" href="style.css">'
                '<h1>项目阅读导航</h1>'
                '<a href="http://127.0.0.1:8412/Author_2019_Title/">批注阅读</a>'
                '<script src="app.js"></script>', encoding="utf-8")
            (reading_dir / "style.css").write_text(
                "body { color: #1e1d1b; }", encoding="utf-8")
            (reading_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
            (reading_dir / "icon.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg"></svg>', encoding="utf-8")
            (reading_dir / "pixel.png").write_bytes(b"\x89PNG\r\n\x1a\nportal")
            (reading_dir / "secret.txt").write_text("TOP-SECRET", encoding="utf-8")

    # -- server helpers ----------------------------------------------------
    def start_server(self, stems, dynamic=False):
        sessions = {}
        for stem in stems:
            reader = self.bibliography / "Reader" / stem
            sessions[stem] = SERVE.ReaderSession(
                stem, reader / "reader.html", reader / "user-notes.json")
        first = stems[0]
        server = SERVE.ReaderServer(
            ("127.0.0.1", 0), self.root, first, BUILD,
            sessions[first].out_path, sessions[first].notes_path,
            sessions=sessions, dynamic=dynamic)
        thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def request(self, server, path):
        conn = http.client.HTTPConnection(
            "127.0.0.1", server.server_port, timeout=5)
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    # -- portal tests ------------------------------------------------------
    def test_portal_root_utf8_metadata_and_navigation(self):
        server = self.start_server([self.STEM, self.OTHER, self.LOOSE])
        status, headers, body = self.request(server, "/")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "text/html; charset=utf-8")
        text = body.decode("utf-8")
        self.assertNotIn("\ufffd", text)
        self.assertIn('<meta charset="utf-8">', text)
        self.assertIn("文献阅读书架 · Philosophical Writing", text)
        self.assertIn("#fcfbf8", text)
        self.assertIn("#161514", text)
        self.assertIn("#8c5a43", text)
        self.assertIn("Noto Serif SC", text)
        self.assertIn("Georgia", text)
        # INDEX metadata plus reader.json Chinese overrides.
        self.assertIn("愤怒的合适性", text)
        self.assertIn("阿米娅·斯里尼瓦桑", text)
        self.assertIn("The Aptness of Anger", text)
        self.assertIn("TEST-ANGER", text)
        self.assertIn("2019", text)
        self.assertIn('href="/Author_2019_Title/"', text)
        self.assertIn('<span class="tag">instantaneous-velocity</span>', text)
        self.assertIn("其他 / 共享库", text)
        self.assertIn('data-project="other"', text)
        # Counts: 2 annotation items, 3 figure entries, one analysis file.
        self.assertIn("批注 <b>2</b>", text)
        self.assertIn("插图 <b>3</b>", text)
        self.assertIn("分析", text)
        self.assertIn('id="stat-documents">3</b>', text)
        # Project pills and reading-guide route.
        self.assertIn('data-project="all"', text)
        self.assertIn("全部文献", text)
        self.assertIn('data-project="instantaneous-velocity"', text)
        self.assertIn("dretske-laws-of-nature", text)
        self.assertIn("/projects/instantaneous-velocity/reading/", text)
        self.assertIn("/projects/instantaneous-velocity/reading/index.html", text)
        # Controls and persisted filter hash.
        self.assertIn('id="search"', text)
        self.assertIn("搜索标题、作者、年份或 KEY", text)
        self.assertIn('id="sort"', text)
        self.assertIn("按年份", text)
        self.assertIn("按作者", text)
        self.assertIn("按批注数", text)
        self.assertIn('id="theme-toggle"', text)
        self.assertIn("#project=", text)

    def test_portal_root_with_single_stem_is_still_portal(self):
        server = self.start_server([self.STEM])
        status, headers, body = self.request(server, "/")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "text/html; charset=utf-8")
        text = body.decode("utf-8")
        self.assertIn("文献阅读书架 · Philosophical Writing", text)
        self.assertNotIn("PORTAL-READER-OK", text)

    def test_reader_html_alias_route_serves_page(self):
        server = self.start_server([self.STEM, self.OTHER])
        for path in (f"/{self.STEM}/", f"/{self.STEM}/reader.html",
                     f"/{self.OTHER}/", f"/{self.OTHER}/reader.html"):
            status, headers, body = self.request(server, path)
            self.assertEqual(status, 200, path)
            self.assertEqual(headers.get("Content-Type"), "text/html; charset=utf-8", path)
            self.assertIn(b"PORTAL-READER-OK", body, path)

    def test_project_reading_routes_and_traversal(self):
        server = self.start_server([self.STEM, self.OTHER])
        port = server.server_port
        status, headers, body = self.request(
            server, "/projects/instantaneous-velocity/reading/")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "text/html; charset=utf-8")
        text = body.decode("utf-8")
        self.assertIn("项目阅读导航", text)
        self.assertIn(f"http://127.0.0.1:{port}/Author_2019_Title/", text)
        self.assertNotIn("http://127.0.0.1:8412", text)
        for path, content_type in (
            ("/projects/instantaneous-velocity/reading/index.html",
             "text/html; charset=utf-8"),
            ("/projects/instantaneous-velocity/reading/style.css",
             "text/css; charset=utf-8"),
            ("/projects/instantaneous-velocity/reading/app.js",
             "application/javascript; charset=utf-8"),
            ("/projects/instantaneous-velocity/reading/icon.svg", "image/svg+xml"),
            ("/projects/instantaneous-velocity/reading/pixel.png", "image/png"),
        ):
            status, headers, _ = self.request(server, path)
            self.assertEqual(status, 200, path)
            self.assertEqual(headers.get("Content-Type"), content_type, path)
        status, headers, body = self.request(
            server, "/projects/instantaneous-velocity/PROJECT.md")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "text/plain; charset=utf-8")
        self.assertIn(b"PROJECT-MARKDOWN", body)
        status, headers, _ = self.request(
            server, "/projects/instantaneous-velocity/reading")
        self.assertEqual(status, 302)
        self.assertEqual(headers.get("Location"),
                         "/projects/instantaneous-velocity/reading/")
        for path in (
            "/projects/instantaneous-velocity/reading/../../Private/Bibliography/INDEX.md",
            "/projects/instantaneous-velocity/reading/%2e%2e/%2e%2e/"
            "Private/Bibliography/INDEX.md",
            "/projects/instantaneous-velocity/reading/..%2f..%2fINDEX.md",
            "/projects/instantaneous-velocity/reading/%5c..%5cindex.html",
            "/projects/instantaneous-velocity/reading/secret.txt",
            "/projects/instantaneous-velocity/other.html",
            "/projects/instantaneous-velocity/notes/guide.md",
            "/projects/instantaneous-velocity/../dretske-laws-of-nature/PROJECT.md",
            "/projects/missing-topic/reading/",
        ):
            status, _, _ = self.request(server, path)
            self.assertEqual(status, 404, path)

    def make_katex_vendor(self):
        vendor = (
            self.root / "Framework/Workflow/Templates/Reader/vendor/katex")
        (vendor / "fonts").mkdir(parents=True, exist_ok=True)
        (vendor / "katex.min.js").write_bytes(b"window.katex={render:function(){}};")
        (vendor / "katex.min.css").write_bytes(b".katex{color:inherit;}")
        (vendor / "fonts/KaTeX_Main-Regular.woff2").write_bytes(b"wOF2-font")
        (vendor / "fonts/KaTeX_Main-Regular.woff").write_bytes(b"wOFF-font")
        (vendor / "fonts/KaTeX_Main-Regular.ttf").write_bytes(b"ttf-font")
        (vendor / "secret.txt").write_bytes(b"TOP-SECRET")
        (vendor / "evil.exe").write_bytes(b"BINARY")
        return vendor

    def test_vendor_katex_routes_and_mime_cache(self):
        self.make_katex_vendor()
        server = self.start_server([self.STEM])
        cases = (
            ("/vendor/katex/katex.min.js",
             "application/javascript; charset=utf-8",
             b"window.katex"),
            ("/vendor/katex/katex.min.css",
             "text/css; charset=utf-8", b".katex"),
            ("/vendor/katex/fonts/KaTeX_Main-Regular.woff2",
             "font/woff2", b"wOF2-font"),
            ("/vendor/katex/fonts/KaTeX_Main-Regular.woff",
             "font/woff", b"wOFF-font"),
            ("/vendor/katex/fonts/KaTeX_Main-Regular.ttf",
             "font/ttf", b"ttf-font"),
        )
        for path, content_type, prefix in cases:
            status, headers, body = self.request(server, path)
            self.assertEqual(status, 200, path)
            self.assertEqual(headers.get("Content-Type"), content_type, path)
            self.assertEqual(headers.get("Cache-Control"),
                             "public, max-age=86400", path)
            self.assertTrue(body.startswith(prefix), path)

    def test_vendor_katex_route_traversal_and_extension_guard(self):
        self.make_katex_vendor()
        server = self.start_server([self.STEM])
        for path in (
            "/vendor/katex/",
            "/vendor/katex",
            "/vendor/katex/../katex.min.js",
            "/vendor/katex/fonts/../../katex.min.js",
            "/vendor/katex/%2e%2e/%2e%2e/Private/Bibliography/INDEX.md",
            "/vendor/katex/..%2f..%2f..%2fPrivate%2fBibliography%2fINDEX.md",
            "/vendor/katex/fonts/%2e%2e/%2e%2e/katex.min.css",
            "/vendor/katex/%5c..%5ckatex.min.js",
            "/vendor/katex/..\\..\\katex.min.js",
            "/vendor/katex/../../Framework/Workflow/Templates/Reader/reader.html",
            "/vendor/katex/secret.txt",
            "/vendor/katex/evil.exe",
            "/vendor/katex/katex.min.js/extra",
            "/vendor/katex/missing.woff2",
        ):
            status, headers, _ = self.request(server, path)
            self.assertEqual(status, 404, path)
            self.assertNotEqual(headers.get("Content-Type"),
                                "application/javascript; charset=utf-8", path)

    def test_all_mode_discovers_new_reader_and_refreshes_metadata(self):
        server = self.start_server([self.STEM], dynamic=True)
        status, _, body = self.request(server, "/")
        self.assertEqual(status, 200)
        self.assertNotIn(self.FRESH.encode(), body)

        self.make_reader(self.FRESH, key="TEST-FRESH", title_zh="新近文献",
                         notes=1)
        self.append_index_row(self.index_row(
            "TEST-FRESH", "New, Author", '"Fresh Work" (2024)', self.FRESH,
            "fresh-project"))
        self.make_project("fresh-project", ["TEST-FRESH"], reading=True)
        # Change an existing metadata override without restarting.
        reader_json = self.bibliography / "Reader" / self.STEM / "reader.json"
        reader_json.write_text(json.dumps(
            {"key": "TEST-ANGER", "title_zh": "更新后的标题"},
            ensure_ascii=False), encoding="utf-8")

        status, _, body = self.request(server, "/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn(self.FRESH, text)
        self.assertIn("新近文献", text)
        self.assertIn("fresh-project", text)
        self.assertIn("/projects/fresh-project/reading/", text)
        self.assertIn("更新后的标题", text)
        self.assertIn("批注 <b>1</b>", text)

        status, headers, body = self.request(server, f"/{self.FRESH}/")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "text/html; charset=utf-8")
        self.assertIn(b"PORTAL-READER-OK", body)
        status, headers, body = self.request(
            server, "/projects/fresh-project/reading/")
        self.assertEqual(status, 200)
        self.assertIn("项目阅读导航".encode("utf-8"), body)


if __name__ == "__main__":
    unittest.main()
