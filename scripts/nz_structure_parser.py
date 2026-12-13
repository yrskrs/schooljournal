"""
Privacy-safe structural parser for nz.ua HTML pages and comparator with local SchoolJournal.

Extracts ONLY structural UI/DOM metadata (table headers, column captions/badges,
mark picker definitions, lesson types, homework table columns, toolbar/modal controls)
and NEVER extracts, stores, or outputs student names or individual grades.

Works with Python standard library (zero external dependencies).
"""
from __future__ import annotations

import argparse
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any


ROOT_DIR = Path(__file__).resolve().parent.parent


class _DOMNode:
    def __init__(self, tag: str, attrs: dict[str, str]):
        self.tag = tag.lower()
        self.attrs = attrs
        self.children: list[_DOMNode] = []
        self.text_parts: list[str] = []
        self.parent: _DOMNode | None = None

    @property
    def classes(self) -> list[str]:
        return [c for c in self.attrs.get("class", "").split() if c]

    def has_class(self, cls: str) -> bool:
        return cls in self.classes

    def get_text(self, sep: str = " ", strip: bool = True) -> str:
        parts: list[str] = []
        for child_or_text in self._iter_text():
            parts.append(child_or_text)
        joined = sep.join(p for p in parts if p)
        return re.sub(r"\s+", " ", joined).strip() if strip else joined

    def _iter_text(self):
        # Simple pre-order traversal preserving inline parts
        if self.text_parts and not self.children:
            yield "".join(self.text_parts).strip()
            return
        for t in self.text_parts:
            if t.strip():
                yield t.strip()
        for child in self.children:
            yield from child._iter_text()

    def iter_descendants(self):
        for child in self.children:
            yield child
            yield from child.iter_descendants()

    def find_all(self, tag: str | None = None, cls: str | None = None) -> list[_DOMNode]:
        res = []
        for node in self.iter_descendants():
            if tag and node.tag != tag:
                continue
            if cls and not node.has_class(cls):
                continue
            res.append(node)
        return res

    def find_first(self, tag: str | None = None, cls: str | None = None, elem_id: str | None = None) -> _DOMNode | None:
        for node in self.iter_descendants():
            if tag and node.tag != tag:
                continue
            if cls and not node.has_class(cls):
                continue
            if elem_id and node.attrs.get("id") != elem_id:
                continue
            return node
        return None


class _TreeBuilder(HTMLParser):
    VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _DOMNode("document", {})
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        tag_l = tag.lower()
        attr_dict = {k.lower(): (v if v is not None else "") for k, v in attrs}
        node = _DOMNode(tag_l, attr_dict)
        node.parent = self.stack[-1]
        self.stack[-1].children.append(node)
        if tag_l not in self.VOID_TAGS:
            self.stack.append(node)

    def handle_endtag(self, tag: str):
        tag_l = tag.lower()
        for idx in range(len(self.stack) - 1, 0, -1):
            if self.stack[idx].tag == tag_l:
                del self.stack[idx:]
                break

    def handle_data(self, data: str):
        if self.stack:
            self.stack[-1].text_parts.append(data)


def parse_html_tree(html: str) -> _DOMNode:
    builder = _TreeBuilder()
    builder.feed(html)
    builder.close()
    return builder.root


def _normalize_nz_href(href: str) -> str:
    """Strip numeric IDs from query params so no journal/student/schedule IDs leak."""
    if not href:
        return ""
    path, _, query = href.partition("?")
    if not query:
        return path
    keys = []
    for pair in query.split("&"):
        k = pair.split("=", 1)[0]
        if k:
            keys.append(f"{k}=<id>")
    return f"{path}?{'&'.join(keys)}"


def parse_nz_journal_structure(html: str) -> dict[str, Any]:
    """Extract structural schema from an nz.ua journal/modal HTML document."""
    doc = parse_html_tree(html)

    # 1. Gradebook table structure
    point_table = doc.find_first(tag="table", cls="point-table")
    table_schema: dict[str, Any] = {
        "present": point_table is not None,
        "classes": point_table.classes if point_table else [],
        "colgroup_cols": 0,
        "thead_rows": 0,
        "columns": [],
        "caption_badge_classes": [],
        "body_cell_classes": [],
        "has_mark_popup_toggle": False,
        "has_mark_input": False,
    }

    if point_table:
        colgroup = point_table.find_first(tag="colgroup")
        if colgroup:
            table_schema["colgroup_cols"] = len(colgroup.find_all(tag="col"))

        thead = point_table.find_first(tag="thead")
        badge_classes = set()
        if thead:
            tr_list = thead.find_all(tag="tr")
            table_schema["thead_rows"] = len(tr_list)
            if tr_list:
                header_cells = [c for c in tr_list[0].children if c.tag in ("td", "th")]
                for idx, cell in enumerate(header_cells):
                    month_el = cell.find_first(tag="span", cls="pt-month")
                    head_badges = []
                    for sp in cell.find_all(tag="span"):
                        for c in sp.classes:
                            if c != "pt-month" and (c.startswith("pt-") or "head" in c):
                                badge_classes.add(c)
                                head_badges.append({"class": c, "text": sp.get_text()})
                    link = cell.find_first(tag="a")
                    link_text = link.get_text() if link else ""
                    href = _normalize_nz_href(link.attrs.get("href", "")) if link else ""
                    tooltip = link.attrs.get("title", "") if link else cell.attrs.get("title", "")
                    if idx == 0 and cell.get_text() in ("#", "№", ""):
                        col_role = "index"
                    elif cell.has_class("pt-theme"):
                        col_role = "student_name"
                    elif cell.has_class("pt-point"):
                        col_role = "lesson_column"
                    else:
                        col_role = "summary_or_extra"
                    table_schema["columns"].append({
                        "index": idx,
                        "tag": cell.tag,
                        "role": col_role,
                        "classes": cell.classes,
                        "month_label": month_el.get_text() if month_el else "",
                        "caption_badges": head_badges,
                        "link_label": link_text if not link_text.isdigit() else "<day>",
                        "href_pattern": href,
                        "tooltip": tooltip,
                    })
        table_schema["caption_badge_classes"] = sorted(badge_classes)

        tbody = point_table.find_first(tag="tbody")
        if tbody:
            first_row = tbody.find_first(tag="tr")
            if first_row:
                body_classes = set()
                for td in first_row.children:
                    if td.tag == "td":
                        body_classes.update(td.classes)
                        if td.find_first(cls="mark-value-sel"):
                            table_schema["has_mark_popup_toggle"] = True
                        if td.find_first(tag="input", cls="mark-cell"):
                            table_schema["has_mark_input"] = True
                table_schema["body_cell_classes"] = sorted(body_classes)

    # 2. Quick-picker (#mark-select)
    mark_select = doc.find_first(elem_id="mark-select")
    mark_codes = []
    if mark_select:
        for item in mark_select.find_all(cls="set-mark"):
            mark_codes.append({
                "id": item.attrs.get("data-mark-id", ""),
                "value": item.attrs.get("data-mark-value", "") or item.get_text(),
                "title": item.attrs.get("title", ""),
            })

    # 3. Homework / calendar plan section
    hw_header = doc.find_first(cls="homework-row--header") or doc.find_first(cls="homework-row")
    hw_columns = []
    if hw_header:
        for item in hw_header.find_all(cls="homework__item"):
            hw_columns.append(item.get_text())
        if not hw_columns:
            for cell in hw_header.children:
                if cell.tag in ("td", "th", "div"):
                    hw_columns.append(cell.get_text())

    # 4. Select options (lesson types, NUS indices, etc.)
    select_schemas = {}
    for sel in doc.find_all(tag="select"):
        sel_name = sel.attrs.get("name") or sel.attrs.get("id") or ""
        if not sel_name or any(s in sel_name.lower() for s in ("student", "personal")):
            continue
        opts = []
        for opt in sel.find_all(tag="option"):
            val = opt.attrs.get("value", "")
            txt = opt.get_text()
            if txt:
                opts.append({"value": val, "label": txt})
        if opts:
            select_schemas[sel_name] = opts

    # 5. Toolbar / dropdown action links (normalized)
    action_links = []
    seen_links = set()
    for a in doc.find_all(tag="a"):
        href = a.attrs.get("href", "")
        if not href or href == "#" or "/student" in href or "/user" in href:
            continue
        if any(k in href for k in ("/journal/", "/hometask/", "/reports/", "/schedule/")):
            norm = _normalize_nz_href(href)
            label = a.get_text()
            if label.isdigit():
                continue
            key = (norm, label)
            if key not in seen_links:
                seen_links.add(key)
                action_links.append({"label": label, "href": norm})

    return {
        "gradebook_table": table_schema,
        "mark_picker_codes": mark_codes,
        "homework_columns": hw_columns,
        "select_schemas": select_schemas,
        "action_links": action_links,
    }


def inspect_local_project() -> dict[str, Any]:
    """Read local SchoolJournal definitions for structural comparison."""
    models_text = (ROOT_DIR / "apps/journals/models.py").read_text(encoding="utf-8")
    nz_service_text = (ROOT_DIR / "apps/journals/services/nz_service.py").read_text(encoding="utf-8")
    detail_html = (ROOT_DIR / "templates/portal/journal/detail.html").read_text(encoding="utf-8")

    # LessonType choices
    lt_block = re.search(r"class LessonType\(models\.TextChoices\):(.*?)(?:\nclass |\Z)", models_text, re.S)
    lesson_types = re.findall(r"^\s+([A-Z0-9_]+)\s*=\s*'[^']+'\s*,\s*'([^']+)'", lt_block.group(1), re.M) if lt_block else []

    # SPECIAL_GRADE_VALUES
    sg_match = re.search(r"SPECIAL_GRADE_VALUES\s*=\s*\(([^)]+)\)", models_text)
    special_grades = re.findall(r"'([^']+)'", sg_match.group(1)) if sg_match else []

    # Badges rendered in detail.html thead (either inline conditionals or Lesson.get_column_caption / COLUMN_CAPTIONS)
    thead_match = re.search(r"<tr class=\"lesson-header-row\">(.*?)</tr>", detail_html, re.S)
    thead_html = thead_match.group(1) if thead_match else ""
    if "get_column_caption" in thead_html:
        cap_block = re.search(r"COLUMN_CAPTIONS\s*=\s*\{(.*?)\}", models_text, re.S)
        rendered_types = re.findall(r"LessonType\.([A-Z0-9_]+)\s*:", cap_block.group(1)) if cap_block else []
    else:
        rendered_types = re.findall(r"l\.lesson_type == '([A-Z0-9_]+)'", thead_html)

    # Quick picker values in detail.html
    qp_match = re.search(r"id=\"journalQuickPicker\"(.*?)<!-- Рівень 3", detail_html, re.S)
    qp_end = re.search(r"id=\"journalQuickPicker\"(.*?)</div>\s*\{% endif %\}", detail_html, re.S)
    qp_values = re.findall(r'data-value="([^"]*)"', qp_end.group(1)) if qp_end else []

    # _column_type parser patterns in nz_service.py
    col_fn_match = re.search(r"def _column_type\(.*?\n(.*?)(?:\n    @|\n    def |\Z)", nz_service_text, re.S)
    col_fn_body = col_fn_match.group(1) if col_fn_match else ""

    return {
        "lesson_types": [{"code": c, "label": lbl} for c, lbl in lesson_types],
        "rendered_thead_types": rendered_types,
        "missing_thead_types": [c for c, _ in lesson_types if c != "ORDINARY" and c not in rendered_types],
        "special_grade_values": special_grades,
        "quick_picker_values": qp_values,
        "nz_column_type_detects_sr": ("с/р" in col_fn_body.lower() or "pt-sem-head" in col_fn_body),
        "nz_column_type_detects_kr": ("к/р" in col_fn_body.lower() or "pt-kr-head" in col_fn_body),
        "nz_column_type_detects_tem_abbr": ("'тем'" in col_fn_body.lower() or "pt-tr-head" in col_fn_body),
    }


def compare_nz_vs_local(nz_data: dict[str, Any], local_data: dict[str, Any]) -> dict[str, Any]:
    """Compare parsed nz.ua structure against local SchoolJournal capabilities."""
    gaps: list[dict[str, str]] = []

    nz_badges = nz_data["gradebook_table"].get("caption_badge_classes", [])
    if "pt-sem-head" in nz_badges and not local_data["nz_column_type_detects_sr"]:
        gaps.append({
            "area": "Підписи стовпчиків (С/р)",
            "detail": "nz.ua використовує <span class='pt-sem-head'>С/р</span>, але _column_type() у nz_service.py не розпізнає 'С/р' або 'pt-sem-head'.",
        })
    if "pt-kr-head" in nz_badges and not local_data["nz_column_type_detects_kr"]:
        gaps.append({
            "area": "Підписи стовпчиків (К/р)",
            "detail": "nz.ua використовує <span class='pt-kr-head'>К/р</span>, але _column_type() у nz_service.py не розпізнає 'К/р' або 'pt-kr-head'.",
        })
    if "pt-tr-head" in nz_badges and not local_data["nz_column_type_detects_tem_abbr"]:
        gaps.append({
            "area": "Підписи стовпчиків (Тем)",
            "detail": "nz.ua використовує <span class='pt-tr-head'>Тем</span> (скорочення), але _column_type() шукає лише 'темат' і пропускає 'Тем'.",
        })
    if local_data["missing_thead_types"]:
        gaps.append({
            "area": "Відображення типів колонок у detail.html",
            "detail": f"У моделі LessonType є типи {local_data['missing_thead_types']}, але в <thead> таблиці журналу для них відсутні бейджі.",
        })

    local_qp = set(local_data["quick_picker_values"])
    nz_marks = [m["value"] for m in nz_data.get("mark_picker_codes", []) if m.get("value")]
    missing_in_qp = [v for v in nz_marks if v.upper() not in {x.upper() for x in local_qp}]
    if missing_in_qp:
        gaps.append({
            "area": "Швидкий вибір оцінок / позначок",
            "detail": f"У #mark-select на nz.ua є позначки, відсутні в локальному #journalQuickPicker: {missing_in_qp}.",
        })

    return {"nz_summary": nz_data, "local_summary": local_data, "gaps": gaps}


def main():
    parser = argparse.ArgumentParser(description="Parse nz.ua journal HTML structure (privacy-safe) and compare with local project.")
    parser.add_argument("html_file", nargs="?", help="Path to saved nz.ua HTML file (optional)")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    args = parser.parse_args()

    if args.html_file:
        html = Path(args.html_file).read_text(encoding="utf-8", errors="replace")
    else:
        fixture = ROOT_DIR / "tests/fixtures/nz_journal_synthetic.html"
        html = fixture.read_text(encoding="utf-8") if fixture.exists() else ""

    nz_data = parse_nz_journal_structure(html)
    local_data = inspect_local_project()
    report = compare_nz_vs_local(nz_data, local_data)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"Table present: {nz_data['gradebook_table']['present']}")
        print(f"Thead columns: {len(nz_data['gradebook_table']['columns'])}")
        print(f"Caption badges: {nz_data['gradebook_table']['caption_badge_classes']}")
        print(f"Homework columns: {nz_data['homework_columns']}")
        print(f"Local LessonTypes: {len(local_data['lesson_types'])}, missing in thead: {local_data['missing_thead_types']}")
        print(f"Detected gaps: {len(report['gaps'])}")
        for g in report["gaps"]:
            print(f" - [{g['area']}] {g['detail']}")


if __name__ == "__main__":
    main()
