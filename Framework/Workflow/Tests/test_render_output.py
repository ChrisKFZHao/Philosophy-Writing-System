from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock


WORKFLOW_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = WORKFLOW_ROOT / "Scripts"
SCRIPT = SCRIPTS / "render-output.py"


def load_script(name: str):
    path = SCRIPTS / name
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def run_cli(*args: object, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *(str(arg) for arg in args)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONUTF8": "1", **(env or {})},
    )


RENDER = load_script("render-output.py")
PANDOC = RENDER.find_pandoc()
BROWSER = RENDER.find_browser()

INDEX_TEXT = """# Bibliography Index

## Reference Inventory

| KEY | Author | Title | PDF | Zotero | Analysis Level | Topics | Used By |
|-----|--------|-------|-----|--------|----------------|--------|---------|
| RAWLS-POLITICAL-LIBERALISM | Rawls, John | "Political Liberalism" | PDF/Rawls_2005_Political-Liberalism.pdf | — | Level 0.5 | x | — |
| SCHUSTER-MORAL-DISAGREEMENT | Schuster, Nick & Kilov, Daniel | "Moral disagreement and the limits" | PDF/Schuster_2025_Moral-Disagreement.pdf | — | Level 0.5 | x | — |
| BAI-CONSTITUTIONAL-AI | Bai, Yuntao et al. (Anthropic) | "Constitutional AI: Harmlessness" | PDF/Bai_2022_Constitutional-AI.pdf | — | Level 0.5 | x | — |
| NODATE-KEY | Noone, Nemo | "Undated Work" | — | — | Level 0.5 | x | — |
"""

REFS_TEXT = """# refs

| KEY | 角色 | 状态 | 备注 |
|-----|------|------|------|
| RAWLS-POLITICAL-LIBERALISM | core | cited | x |
| SCHUSTER-MORAL-DISAGREEMENT | core | cited | x |
| BAI-CONSTITUTIONAL-AI | core | cited | x |
| NODATE-KEY | core | cited | x |
"""


def row(key: str, author: str, title: str, pdf: str | None) -> dict:
    pdfs = [pdf] if pdf else []
    return {
        "key": key,
        "cells": [key, author, title, f"PDF/{pdf}" if pdf else "—", "", "Level 0.5", "", ""],
        "pdfs": pdfs,
    }


class HeaderTests(unittest.TestCase):
    def test_split_header_reads_simple_values(self):
        text = ("---\nkind: handout\ntitle: 测试 讲义   # note\nauthor: \"A B\"\n"
                "event: \"A # B\"\n---\n\nbody\n")
        meta, header, body = RENDER.split_header(text)
        self.assertEqual(meta["kind"], "handout")
        self.assertEqual(meta["title"], "测试 讲义")
        self.assertEqual(meta["author"], "A B")
        self.assertEqual(meta["event"], "A # B")
        self.assertTrue(header.startswith("---"))
        self.assertTrue(header.endswith("---"))
        self.assertEqual(body.strip(), "body")

    def test_missing_kind_is_an_error(self):
        self.assertIn("missing-kind", RENDER.header_errors({}))
        self.assertIn("missing-title", RENDER.header_errors({}))
        self.assertIn("invalid-kind:talk", RENDER.header_errors({"kind": "talk", "title": "T"}))
        self.assertEqual(RENDER.header_errors({"kind": "slides", "title": "T"}), [])


class CitationTests(unittest.TestCase):
    def replace(self, text: str, refs: set[str], rows: dict[str, dict]):
        return RENDER.replace_citations(text, refs, rows)

    def test_one_author(self):
        rows = {"K": row("K", "Rawls, John", '"Political Liberalism"', "Rawls_2005_Political-Liberalism.pdf")}
        body, errors, order = self.replace("见 [@K]", {"K"}, rows)
        self.assertEqual(body, "见（Rawls，2005）")
        moved, _, _ = self.replace("错误由谁纠正。[@K]\n下一条。 [@K, 12]", {"K"}, rows)
        self.assertEqual(moved, "错误由谁纠正（Rawls，2005）。\n下一条（Rawls，2005：12）。")
        self.assertEqual(errors, [])
        self.assertEqual(order, ["K"])

    def test_two_authors(self):
        rows = {"K": row("K", "Schuster, Nick & Kilov, Daniel", '"T"', "Schuster_2025_T.pdf")}
        body, _, _ = self.replace("[@K]", {"K"}, rows)
        self.assertEqual(body, "（Schuster & Kilov，2025）")

    def test_three_authors(self):
        rows = {"K": row("K", "Bai, Yuntao; Chen, Chen; Diaz, Dana", '"T"', "Bai_2022_T.pdf")}
        body, _, _ = self.replace("[@K]", {"K"}, rows)
        self.assertEqual(body, "（Bai 等，2022）")

    def test_et_al_is_rendered_with_deng(self):
        rows = {"K": row("K", "Bai, Yuntao et al. (Anthropic)", '"T"', "Bai_2022_T.pdf")}
        body, _, _ = self.replace("[@K]", {"K"}, rows)
        self.assertEqual(body, "（Bai 等，2022）")

    def test_locator(self):
        rows = {"K": row("K", "Rawls, John", '"T"', "Rawls_2005_T.pdf")}
        body, _, _ = self.replace("[@K, 137]", {"K"}, rows)
        self.assertEqual(body, "（Rawls，2005：137）")

    def test_undated_year(self):
        rows = {"K": row("K", "Noone, Nemo", '"T"', None)}
        body, _, _ = self.replace("[@K]", {"K"}, rows)
        self.assertEqual(body, "（Noone，n.d.）")

    def test_unknown_key(self):
        body, errors, order = self.replace("[@NOPE]", set(), {})
        self.assertEqual(body, "[citation needed]")
        self.assertIn("unknown-key:NOPE", errors)
        self.assertEqual(order, [])

    def test_key_missing_from_index(self):
        body, errors, _ = self.replace("[@ONLYREFS]", {"ONLYREFS"}, {})
        self.assertEqual(body, "[citation needed]")
        self.assertIn("key-not-in-index:ONLYREFS", errors)


class ReferenceListTests(unittest.TestCase):
    def rows(self) -> dict[str, dict]:
        return {
            "RAWLS-POLITICAL-LIBERALISM": row(
                "RAWLS-POLITICAL-LIBERALISM", "Rawls, John", '"Political Liberalism"',
                "Rawls_2005_Political-Liberalism.pdf"),
            "BAI-CONSTITUTIONAL-AI": row(
                "BAI-CONSTITUTIONAL-AI", "Bai, Yuntao et al. (Anthropic)",
                '"Constitutional AI: Harmlessness from AI Feedback"', "Bai_2022_Constitutional-AI.pdf"),
        }

    def test_handout_gets_references_in_first_citation_order(self):
        body = "先 [@BAI-CONSTITUTIONAL-AI]，再 [@RAWLS-POLITICAL-LIBERALISM]，又 [@BAI-CONSTITUTIONAL-AI]"
        result, errors, order = RENDER.preprocess_body(
            "handout", body, set(self.rows()), self.rows())
        self.assertEqual(errors, [])
        self.assertEqual(order, ["BAI-CONSTITUTIONAL-AI", "RAWLS-POLITICAL-LIBERALISM"])
        self.assertIn("# 参考文献", result)
        self.assertEqual(result.count("Constitutional AI: Harmlessness from AI Feedback"), 1)
        first = result.index("Constitutional AI")
        second = result.index("Political Liberalism")
        self.assertLess(first, second)

    def test_slides_do_not_get_references(self):
        body = "[@RAWLS-POLITICAL-LIBERALISM]"
        result, _, _ = RENDER.preprocess_body("slides", body, set(self.rows()), self.rows())
        self.assertNotIn("参考文献", result)


class QuotationTests(unittest.TestCase):
    def collect(self, body: str, sources: list[Path], root: Path, rows=None):
        return RENDER.collect_quotations(body, rows or {}, sources, root)

    def test_verified_against_quote_source(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.txt"
            source.write_text("自由是重要的。", encoding="utf-8")
            quotations, warnings = self.collect("> 自由是重要的。", [source], Path(temp))
        self.assertEqual(len(quotations), 1)
        self.assertTrue(quotations[0]["verified"])
        self.assertEqual(warnings, [])

    def test_unverified_is_a_warning(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.txt"
            source.write_text("完全不同的一段话。", encoding="utf-8")
            quotations, warnings = self.collect("> 自由是重要的。", [source], Path(temp))
        self.assertFalse(quotations[0]["verified"])
        self.assertEqual(len(warnings), 1)

    def test_whitespace_is_ignored(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.txt"
            source.write_text("自 由\n是 重 要 的 。", encoding="utf-8")
            quotations, _ = self.collect("> 自由是重要的。", [source], Path(temp))
        self.assertTrue(quotations[0]["verified"])

    def test_curly_quotes_are_stripped(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.txt"
            source.write_text("自由是重要的。", encoding="utf-8")
            quotations, _ = self.collect("> “自由是重要的。”", [source], Path(temp))
        self.assertTrue(quotations[0]["verified"])

    def test_trailing_citation_is_dropped(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.txt"
            source.write_text("自由是重要的。", encoding="utf-8")
            body = "> 自由是重要的。[@RAWLS-POLITICAL-LIBERALISM, 12]"
            quotations, _ = self.collect(body, [source], Path(temp))
        self.assertTrue(quotations[0]["verified"])
        self.assertNotIn("RAWLS", quotations[0]["text"])


class SlideTests(unittest.TestCase):
    def test_too_many_items(self):
        body = "# Slide\n" + "\n".join(f"- item {number}" for number in range(6)) + "\n"
        warnings, metrics = RENDER.analyze_slides(body, None)
        self.assertIn("too-many-items:1", warnings)
        self.assertEqual(metrics["slide_count"], 2)

    def test_long_item(self):
        body = "# Slide\n- " + "汉" * 30 + "\n"
        warnings, _ = RENDER.analyze_slides(body, None)
        self.assertTrue(any(warning.startswith("long-item:1:") for warning in warnings))

    def test_missing_notes_on_middle_slide(self):
        body = "\n".join([
            "# One", "- a", "::: notes", "note one", ":::",
            "# Two", "- b",
            "# Three", "- c", "::: notes", "note three", ":::",
        ]) + "\n"
        warnings, _ = RENDER.analyze_slides(body, None)
        self.assertIn("no-notes:2", warnings)
        self.assertNotIn("no-notes:1", warnings)
        self.assertNotIn("no-notes:3", warnings)

    def test_slide_count_warning(self):
        body = "# One\n- a\n# Two\n- b\n"
        warnings, metrics = RENDER.analyze_slides(body, 20)
        self.assertEqual(metrics["slide_count"], 3)
        self.assertIn("slide-count:3 for 20 min", warnings)

    def test_notes_and_fences_are_not_counted_as_items(self):
        body = "# One\n```\n- not an item\n```\n::: notes\n- note text\n:::\n"
        _, metrics = RENDER.analyze_slides(body, None)
        self.assertEqual(metrics["slide_count"], 2)


class ToolDiscoveryTests(unittest.TestCase):
    def test_pandoc_honours_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            fake = Path(temp) / "pandoc.exe"
            fake.write_text("", encoding="utf-8")
            with mock.patch.dict(os.environ, {"PANDOC": str(fake)}):
                self.assertEqual(RENDER.find_pandoc(), fake)


@unittest.skipUnless(PANDOC, "pandoc not found")
class IntegrationTests(unittest.TestCase):
    def fixture(self, temp: Path, kind: str) -> tuple[Path, Path, Path]:
        index = temp / "INDEX.md"
        refs = temp / "refs.md"
        index.write_text(INDEX_TEXT, encoding="utf-8")
        refs.write_text(REFS_TEXT, encoding="utf-8")
        content = temp / f"content-{kind}.md"
        return content, refs, index

    def handout(self) -> str:
        return "\n".join([
            "---", "kind: handout", "title: 测试讲义", "---", "",
            "::: thesis", "这是唯一的论点。", ":::", "",
            "- 前提一 [@RAWLS-POLITICAL-LIBERALISM]", "",
        ])

    def slides(self) -> str:
        return "\n".join([
            "---", "kind: slides", "title: 测试幻灯片", "minutes: 20", "---", "",
            "# 第一页", "- 要点", "", "::: notes", "讲第一页。", ":::", "",
            "# 第二页", "- 要点二", "", "::: notes", "讲第二页。", ":::", "",
        ])

    def test_handout_to_html(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            content, refs, index = self.fixture(directory, "handout")
            content.write_text(self.handout(), encoding="utf-8")
            completed = run_cli("render", content, "--to", "html", "--refs", refs, "--index", index)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            html = content.with_suffix(".html")
            self.assertTrue(html.is_file())
            text = html.read_text(encoding="utf-8")
            self.assertIn('class="thesis"', text)
            self.assertIn("参考文献", text)
            self.assertTrue(content.with_suffix(".html.check.json").is_file())

    def test_slides_to_pptx(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            content, refs, index = self.fixture(directory, "slides")
            content.write_text(self.slides(), encoding="utf-8")
            completed = run_cli("render", content, "--to", "pptx", "--refs", refs, "--index", index)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            deck = content.with_suffix(".pptx")
            self.assertTrue(deck.is_file())
            with zipfile.ZipFile(deck) as archive:
                names = archive.namelist()
            slides = [name for name in names if name.startswith("ppt/slides/slide")
                      and name.endswith(".xml")]
            notes = [name for name in names if name.startswith("ppt/notesSlides/notesSlide")
                     and name.endswith(".xml")]
            self.assertGreaterEqual(len(slides), 1)
            self.assertGreaterEqual(len(notes), 1)

    def test_slides_image_relative_to_content(self):
        """Pandoc runs on a temporary copy; images beside the content file must still load."""
        import base64
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
            "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            content, refs, index = self.fixture(directory, "slides")
            (content.parent / "figure.png").write_bytes(png)
            content.write_text(self.slides() + "\n# 图\n\n![](figure.png)\n", encoding="utf-8")
            completed = run_cli("render", content, "--to", "pptx", "--refs", refs, "--index", index)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            with zipfile.ZipFile(content.with_suffix(".pptx")) as archive:
                media = [name for name in archive.namelist() if name.startswith("ppt/media/")]
            self.assertTrue(media)

    @unittest.skipUnless(
        os.environ.get("PHIL_TEST_BROWSER") == "1" and BROWSER,
        "set PHIL_TEST_BROWSER=1 to exercise the browser",
    )
    def test_handout_to_pdf(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            content, refs, index = self.fixture(directory, "handout")
            content.write_text(self.handout(), encoding="utf-8")
            completed = run_cli("render", content, "--to", "pdf", "--refs", refs, "--index", index)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            pdf = content.with_suffix(".pdf")
            self.assertTrue(pdf.is_file())
            self.assertGreater(pdf.stat().st_size, 0)
            report = json.loads(content.with_suffix(".pdf.check.json").read_text(encoding="utf-8"))
            self.assertEqual(report["to"], "pdf")


DRETSKE_TITLE = '"Laws of Nature" (Philosophy of Science 44(2), Jun. 1977, 248–268; JSTOR 187350)'


class ApaTests(unittest.TestCase):
    def rows(self) -> dict[str, dict]:
        return {"K": row("K", "Dretske, Fred I.", DRETSKE_TITLE, "Dretske_1977_Laws-of-Nature.pdf")}

    def test_in_text_label_keeps_spacing_and_marks_pages(self):
        body, errors, order = RENDER.replace_citations(
            "> A law. [@K, 250]\n见 [@K, 250-251]。[@K]", {"K"}, self.rows(), "apa")
        self.assertEqual(body, "> A law. (Dretske, 1977, p. 250)\n"
                               "见 (Dretske, 1977, pp. 250–251)。(Dretske, 1977)")
        self.assertEqual(errors, [])
        self.assertEqual(order, ["K"])

    def test_et_al_in_apa(self):
        rows = {"K": row("K", "Bai, Yuntao et al. (Anthropic)", '"T"', "Bai_2022_T.pdf")}
        body, _, _ = RENDER.replace_citations("[@K]", {"K"}, rows, "apa")
        self.assertEqual(body, "(Bai et al., 2022)")

    def test_reference_entry_parses_journal_venue(self):
        entry = RENDER.apa_reference(self.rows()["K"])
        self.assertEqual(entry, "Dretske, F. I. (1977). Laws of Nature. "
                                "*Philosophy of Science*, *44*(2), 248–268.")

    def test_reference_entry_without_venue_italicises_title(self):
        rows = {"K": row("K", "Schuster, Nick & Kilov, Daniel", '"Moral disagreement"',
                         "Schuster_2025_T.pdf")}
        self.assertEqual(RENDER.apa_reference(rows["K"]),
                         "Schuster, N., & Kilov, D. (2025). *Moral disagreement*.")

    def test_handout_reference_list_uses_apa(self):
        body, _, _ = RENDER.preprocess_body("handout", "x [@K]", {"K"}, self.rows(), "apa")
        self.assertIn("- Dretske, F. I. (1977). Laws of Nature.", body)


class TemplateAndLimitTests(unittest.TestCase):
    def test_header_limits_override_defaults(self):
        limits = RENDER.header_limits({"max-item-length": "60", "max-pages": "5 # four pages"})
        self.assertEqual(limits["max-item-length"], 60)
        self.assertEqual(limits["max-pages"], 5)
        self.assertEqual(limits["max-items"], RENDER.LIMIT_DEFAULTS["max-items"])

    def test_slide_limits_follow_header(self):
        body = "# Slide\n- " + "汉" * 30 + "\n"
        warnings, _ = RENDER.analyze_slides(body, None, RENDER.header_limits({"max-item-length": "40"}))
        self.assertFalse(any(warning.startswith("long-item") for warning in warnings))

    def test_template_resolution_and_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Shared/Format/serif").mkdir(parents=True)
            (root / "Shared/Format/serif/handout.css").write_text("x", encoding="utf-8")
            warnings: list[str] = []
            self.assertEqual(RENDER.format_file(root, "serif", "handout.css", warnings),
                             root / "Shared/Format/serif/handout.css")
            self.assertEqual(RENDER.format_file(root, "serif", "reference.pptx", warnings),
                             root / "Shared/Format/reference.pptx")
            self.assertEqual(warnings, ["template-file-missing:serif/reference.pptx"])
            self.assertEqual(RENDER.template_errors("serif", root), [])
            self.assertEqual(RENDER.template_errors("nope", root), ["unknown-template:nope"])
            self.assertEqual(RENDER.template_errors("default", root), [])

    def test_template_name_prefers_command_line(self):
        self.assertEqual(RENDER.template_name({"template": "serif"}), "serif")
        self.assertEqual(RENDER.template_name({"template": "serif"}, "default"), "default")
        self.assertEqual(RENDER.template_name({}), "default")

    def test_ocr_symbols_match_extraction(self):
        self.assertTrue(RENDER.quotation_matches("(x)(Fx⊃Gx)", "(x)(Fx D Gx) is true"))
        self.assertFalse(RENDER.quotation_matches("(x)(Fx⊃Hx)", "(x)(Fx D Gx) is true"))

    def test_reference_themes_patch_fonts(self):
        theme_xml = ('<a:majorFont><a:latin typeface="Calibri"/><a:ea typeface=""/></a:majorFont>'
                     '<a:accent1><a:srgbClr val="4472C4"/></a:accent1>').encode("utf-8")
        serif = RENDER.patch_pptx_theme(theme_xml, RENDER.REFERENCE_THEMES["serif"]).decode("utf-8")
        self.assertIn('<a:latin typeface="Garamond"/>', serif)
        self.assertIn('<a:ea typeface="SimSun"/>', serif)
        self.assertIn('val="000000"', serif)
        default = RENDER.patch_pptx_theme(theme_xml).decode("utf-8")
        self.assertIn('<a:latin typeface="Microsoft YaHei"/>', default)
        self.assertIn('val="1F3A5F"', default)

    def test_trailing_apa_label_is_dropped_before_matching(self):
        self.assertEqual(RENDER.drop_trailing_citation("A law. (Dretske, 1977, p. 250)"), "A law.")



class OfficeLayoutTests(unittest.TestCase):
    def test_scale_drawing_scales_geometry_indents_and_sizes(self):
        xml = ('<a:off x="457200" y="205979"/><a:ext cx="8229600" cy="857250"/>'
               '<a:lvl1pPr marL="342900" indent="-342900"><a:defRPr sz="3300"/></a:lvl1pPr>'
               '<p:ph type="dt" sz="half" idx="2"/>')
        scaled = RENDER.scale_drawing(xml)
        self.assertIn('<a:off x="609600" y="274639"/>', scaled)
        self.assertIn('<a:ext cx="10972800" cy="1143000"/>', scaled)
        self.assertIn('marL="457200" indent="-457200"', scaled)
        self.assertIn('sz="4400"', scaled)
        self.assertIn('sz="half"', scaled)

    def test_master_takes_office_geometry_and_text_styles(self):
        master = ('<p:sldMaster><p:spTree>'
                  '<p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
                  '<p:spPr><a:xfrm><a:off x="457200" y="205979"/><a:ext cx="8229600" cy="857250"/></a:xfrm></p:spPr></p:sp>'
                  '</p:spTree><p:txStyles><p:titleStyle><a:lvl1pPr algn="ctr"/></p:titleStyle>'
                  '<p:bodyStyle><a:lvl1pPr/></p:bodyStyle><p:otherStyle/></p:txStyles></p:sldMaster>')
        patched = RENDER.office_master(master)
        self.assertIn('<a:off x="838200" y="365125"/><a:ext cx="10515600" cy="1325563"/>', patched)
        self.assertIn('<a:lvl1pPr algn="l"', patched)
        self.assertIn('sz="4400"', patched)
        self.assertIn('<a:buChar char="•"/>', patched)
        self.assertIn('sz="2800"', patched)
        self.assertIn('<a:spcPts val="1000"/>', patched)
        self.assertEqual(patched.count("<a:buChar"), 9)

    def test_presentation_becomes_widescreen(self):
        xml = '<p:presentation><p:sldSz cx="9144000" cy="5143500" type="screen16x9"/></p:presentation>'
        self.assertIn('<p:sldSz cx="12192000" cy="6858000"/>', RENDER.office_presentation(xml))

    def test_title_slide_centres_a_60pt_title_at_the_bottom_of_its_box(self):
        layout = ('<p:sldLayout><p:cSld name="Title Slide"><p:spTree>'
                  '<p:sp><p:nvSpPr><p:nvPr><p:ph type="ctrTitle"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm>'
                  '<a:off x="685800" y="1597819"/><a:ext cx="7772400" cy="1102519"/></a:xfrm></p:spPr>'
                  '<p:txBody><a:bodyPr/><a:lstStyle/></p:txBody></p:sp>'
                  '<p:sp><p:nvSpPr><p:nvPr><p:ph type="subTitle" idx="1"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm>'
                  '<a:off x="1371600" y="2914650"/><a:ext cx="6400800" cy="1314450"/></a:xfrm></p:spPr>'
                  '<p:txBody><a:bodyPr/><a:lstStyle><a:lvl1pPr marL="0" indent="0" algn="ctr"><a:buNone/>'
                  '<a:defRPr><a:solidFill/></a:defRPr></a:lvl1pPr></a:lstStyle></p:txBody></p:sp>'
                  '</p:spTree></p:cSld></p:sldLayout>')
        patched = RENDER.office_layout(layout)
        self.assertIn('<a:off x="1524000" y="1122363"/><a:ext cx="9144000" cy="2387600"/>', patched)
        self.assertIn('<a:bodyPr anchor="b"/>', patched)
        self.assertIn('<a:defRPr sz="6000"/>', patched)
        self.assertIn('<a:defRPr sz="2400">', patched)

    def test_only_serif_uses_the_office_layout(self):
        names = ["ppt/theme/theme1.xml", "ppt/presentation.xml",
                 "ppt/slideMasters/slideMaster1.xml", "ppt/slideLayouts/slideLayout1.xml"]
        serif = RENDER.pptx_reference_patchers(names, RENDER.REFERENCE_THEMES["serif"])
        default = RENDER.pptx_reference_patchers(names, RENDER.REFERENCE_THEMES["default"])
        self.assertEqual(set(serif), set(names))
        self.assertEqual(set(default), {"ppt/theme/theme1.xml"})


class AutofitTests(unittest.TestCase):
    METRICS = {"width": 813.6, "height": 335.4,
               "levels": [{"margin": 18.0, "size": 28.0, "line": 0.9, "before_points": 10.0, "before_lines": 0.0},
                          {"margin": 54.0, "size": 24.0, "line": 0.9, "before_points": 5.0, "before_lines": 0.0}]}

    def test_glyph_widths(self):
        self.assertEqual(RENDER.glyph_em("律"), 1.0)
        self.assertEqual(RENDER.glyph_em(" "), 0.25)
        self.assertLess(RENDER.glyph_em("a"), RENDER.glyph_em("M"))

    def test_short_slide_keeps_full_size(self):
        paragraphs = [(0, None, None, "一条定律和一句碰巧永远为真的全称陈述，差在哪里？"),
                      (1, None, None, "所有金属都导电。")]
        self.assertEqual(RENDER.autofit_scale(paragraphs, self.METRICS), 100000)

    def test_crowded_slide_shrinks(self):
        paragraphs = [(0, None, None, "定律" * 60), (1, None, None, "an English quotation " * 20)] * 2
        self.assertLess(RENDER.autofit_scale(paragraphs, self.METRICS), 100000)

    def test_slide_paragraphs_read_level_size_and_text(self):
        shape = ('<p:txBody><a:p><a:pPr lvl="1" /><a:r><a:rPr sz="2000" /><a:t>A &amp; B</a:t></a:r></a:p>'
                 '<a:p><a:r><a:rPr /><a:t>律</a:t></a:r></a:p></p:txBody>')
        self.assertEqual(RENDER.slide_paragraphs(shape), [(1, None, 20.0, "A & B"), (0, None, None, "律")])

    def test_optional_template_file_falls_back_quietly(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            base = root / RENDER.FORMAT_DIR
            (base / "serif").mkdir(parents=True)
            self.assertIsNone(RENDER.optional_format_file(root, "serif", "slides.lua"))
            (base / "slides.lua").write_text("-- default", encoding="utf-8")
            self.assertEqual(RENDER.optional_format_file(root, "serif", "slides.lua"), base / "slides.lua")
            (base / "serif" / "slides.lua").write_text("-- serif", encoding="utf-8")
            self.assertEqual(RENDER.optional_format_file(root, "serif", "slides.lua"),
                             base / "serif" / "slides.lua")


@unittest.skipUnless(PANDOC, "pandoc not found")
class SerifSlideFilterTests(unittest.TestCase):
    FILTER = WORKFLOW_ROOT.parent.parent / "Shared/Format/serif/slides.lua"

    def run_filter(self, markdown: str, to: str) -> str:
        completed = subprocess.run([str(PANDOC), "-f", "markdown", "-t", to, "--lua-filter", str(self.FILTER)],
                                   input=markdown, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return completed.stdout

    def test_quotation_becomes_a_second_level_item(self):
        native = self.run_filter('# S\n\n- Claim:\n\n    > "Quoted." (A, 1977, p. 1)\n', "native")
        self.assertNotIn("BlockQuote", native)
        self.assertIn('"quote"', native)
        self.assertEqual(native.count("BulletList"), 2)

    def test_html_wraps_each_slide_body(self):
        html = self.run_filter("# One\n\n- a\n\n# Two\n\nb\n", "html")
        self.assertEqual(html.count('<div class="body">'), 2)

    def test_nowrap_spaces_become_no_break_spaces_outside_html(self):
        markdown = "# S\n\n[(x)(Fx ⊃ Gx)]{.nowrap}\n"
        self.assertIn(" ", self.run_filter(markdown, "plain"))
        self.assertNotIn(" ", self.run_filter(markdown, "html"))

    def test_nowrap_formula_glues_adjacent_parentheses_outside_html(self):
        markdown = "# S\n\n[(x)(Kx ⊃ Gx)]{.nowrap}\n"
        self.assertIn("(x)⁠(Kx", self.run_filter(markdown, "plain"))

    def test_citation_stays_on_one_line_in_both_outputs(self):
        markdown = '# S\n\n- "Quoted." (Dretske, 1977, p. 252)\n'
        for to in ("plain", "html"):
            out = self.run_filter(markdown, to).replace("&nbsp;", " ")
            self.assertIn("(Dretske, 1977, p. 252)", out)

    def test_parentheses_without_a_year_are_left_alone(self):
        out = self.run_filter("# S\n\n(have been and will be) and (1977).\n", "plain")
        self.assertIn("(have been and will be)", out)
        self.assertNotIn(" ", out)

    def test_numeric_range_does_not_break_at_the_dash(self):
        out = self.run_filter("# S\n\n44(2), 248–268.\n", "html")
        self.assertIn("248⁠–⁠268", out)

    def test_chinese_paragraph_glues_its_last_four_characters_outside_html(self):
        markdown = "# S\n\n- 高确证度、广泛接受、预测用途。\n- 失败：\n"
        plain = self.run_filter(markdown, "plain")
        self.assertIn("预测⁠用⁠途⁠。", plain)
        self.assertIn("失败：", plain.replace("⁠", ""))
        self.assertNotIn("⁠", self.run_filter(markdown, "html"))



if __name__ == "__main__":
    unittest.main()
