"""
Validator for PowerPoint presentation XML files against XSD schemas.
"""

import re
from pathlib import Path

from helpers import opc_target, rels_source_part, safe_extract

from .base import BaseSchemaValidator


class PPTXSchemaValidator(BaseSchemaValidator):

    PRESENTATIONML_NAMESPACE = (
        "http://schemas.openxmlformats.org/presentationml/2006/main"
    )
    DRAWINGML_NAMESPACE = "http://schemas.openxmlformats.org/drawingml/2006/main"
    SLIDE_OBJECT_TYPES = {
        "spTree": "shape tree",
        "sp": "shape",
        "pic": "picture",
        "cxnSp": "connector",
        "grpSp": "group",
        "graphicFrame": "graphic frame",
        "contentPart": "content part",
    }

    ELEMENT_RELATIONSHIP_TYPES = {
        "sldid": "slide",
        "sldmasterid": "slidemaster",
        "notesmasterid": "notesmaster",
        "sldlayoutid": "slidelayout",
        "themeid": "theme",
        "tablestyleid": "tablestyles",
    }

    def validate(self):
        if not self.validate_xml():
            return False

        all_valid = True
        if not self.validate_namespaces():
            all_valid = False

        if not self.validate_unique_ids():
            all_valid = False

        if not self.validate_slide_shape_ids():
            all_valid = False

        if not self.validate_text_format_singletons():
            all_valid = False

        if not self.validate_text_run_properties():
            all_valid = False

        if not self.validate_non_negative_extents():
            all_valid = False

        if not self.validate_uuid_ids():
            all_valid = False

        if not self.validate_file_references():
            all_valid = False

        if not self.validate_slide_layout_ids():
            all_valid = False

        if not self.validate_content_types():
            all_valid = False

        if not self.validate_against_xsd():
            all_valid = False

        if not self.validate_notes_slide_references():
            all_valid = False

        if not self.validate_all_relationship_ids():
            all_valid = False

        if not self.validate_no_duplicate_slide_layouts():
            all_valid = False

        if not self.validate_master_theme_uniqueness():
            all_valid = False

        if not self.validate_charts():
            all_valid = False

        if not self.validate_slides():
            all_valid = False

        return all_valid

    @staticmethod
    def _local_name(tag) -> str:
        if not isinstance(tag, str):
            return ""
        return tag.rsplit("}", 1)[-1]

    def validate_text_format_singletons(self):
        """Reject repeated direct text-format children, independent of XSD baselines.

        Inspect raw package XML (including chart, layout, master and notes text).
        Schema filtering and --original must never suppress these structural defects.
        This method is read-only; it deliberately does not choose a format to keep.
        """
        import lxml.etree

        ns = f"{{{self.DRAWINGML_NAMESPACE}}}"
        allowed = {
            "p": ("pPr", "endParaRPr"),
            "r": ("rPr",),
            "br": ("rPr",),
            "fld": ("rPr", "pPr"),
            **{name: ("defRPr",) for name in (
                "pPr", "defPPr", *(f"lvl{i}pPr" for i in range(1, 10))
            )},
        }
        parents = {ns + name: children for name, children in allowed.items()}
        problems = []
        for part in sorted((self.unpacked_dir / "ppt").rglob("*.xml")):
            relative = part.relative_to(self.unpacked_dir).as_posix()
            try:
                tree = lxml.etree.parse(str(part))
            except (lxml.etree.XMLSyntaxError, OSError) as exc:
                problems.append(f"{relative}: could not inspect text formats: {exc}")
                continue
            for parent in tree.iter():
                for name in parents.get(parent.tag, ()):
                    children = parent.findall(ns + name)
                    if len(children) > 1:
                        locations = ", ".join(tree.getpath(child) for child in children)
                        problems.append(
                            f"{relative}: duplicate a:{name} ({len(children)} direct "
                            f"children; maximum 1); XPath: {locations}"
                        )
        if problems:
            print(f"FAILED - Found {len(problems)} duplicate text-format problem(s):")
            for problem in problems:
                print(f"  {problem}")
            return False
        if self.verbose:
            print("PASSED - Text-format singleton children are unique")
        return True

    # ISO/IEC 29500 CT_TextCharacterProperties child sequence (each slot maxOccurs=1).
    TEXT_CHAR_PROP_SLOTS = {
        "ln": (0, "line"),
        "noFill": (1, "fill"),
        "solidFill": (1, "fill"),
        "gradFill": (1, "fill"),
        "blipFill": (1, "fill"),
        "pattFill": (1, "fill"),
        "grpFill": (1, "fill"),
        "effectLst": (2, "effect"),
        "effectDag": (2, "effect"),
        "highlight": (3, "highlight"),
        "uLnTx": (4, "underline-line"),
        "uLn": (4, "underline-line"),
        "uFillTx": (5, "underline-fill"),
        "uFill": (5, "underline-fill"),
        "latin": (6, "latin"),
        "ea": (7, "ea"),
        "cs": (8, "cs"),
        "sym": (9, "sym"),
        "hlinkClick": (10, "hlinkClick"),
        "hlinkMouseOver": (11, "hlinkMouseOver"),
        "rtl": (12, "rtl"),
        "extLst": (13, "extLst"),
    }

    def validate_text_run_properties(self):
        """Enforce CT_TextCharacterProperties slot uniqueness and child order.

        PowerPoint Desktop triggers repair/data loss when a:rPr, a:endParaRPr, or
        a:defRPr holds duplicate fills (e.g. a:gradFill + a:solidFill) or places
        DrawingML children out of ISO-29500 sequence (e.g. a:solidFill after
        a:effectLst, a:uLnTx, or a:latin). Checked unconditionally on raw XML.
        """
        import lxml.etree

        ns = f"{{{self.DRAWINGML_NAMESPACE}}}"
        targets = {ns + "rPr", ns + "endParaRPr", ns + "defRPr"}
        problems = []
        for part in sorted((self.unpacked_dir / "ppt").rglob("*.xml")):
            relative = part.relative_to(self.unpacked_dir).as_posix()
            try:
                tree = lxml.etree.parse(str(part))
            except (lxml.etree.XMLSyntaxError, OSError) as exc:
                problems.append(f"{relative}: could not inspect run properties: {exc}")
                continue
            for parent in tree.iter():
                if parent.tag not in targets:
                    continue
                parent_local = parent.tag[len(ns):]
                seen_slots = {}
                max_slot = -1
                max_entry = None
                for child in parent:
                    if not isinstance(child.tag, str) or not child.tag.startswith(ns):
                        continue
                    local = child.tag[len(ns):]
                    child_path = tree.getpath(child)
                    entry = self.TEXT_CHAR_PROP_SLOTS.get(local)
                    if entry is None:
                        problems.append(
                            f"{relative}: unexpected a:{local} inside a:{parent_local}; "
                            f"XPath: {child_path}"
                        )
                        continue
                    slot, group = entry
                    if slot in seen_slots:
                        prev_local, prev_path = seen_slots[slot]
                        problems.append(
                            f"{relative}: duplicate {group} child in a:{parent_local} "
                            f"(a:{prev_local} and a:{local}; maximum 1); "
                            f"XPath: {prev_path}, {child_path}"
                        )
                        continue
                    if slot < max_slot and max_entry is not None:
                        prev_local, _ = max_entry
                        problems.append(
                            f"{relative}: out-of-order child in a:{parent_local} "
                            f"(a:{local} must precede a:{prev_local}); "
                            f"XPath: {child_path}"
                        )
                    seen_slots[slot] = (local, child_path)
                    if slot > max_slot:
                        max_slot = slot
                        max_entry = (local, child_path)
        if problems:
            print(
                f"FAILED - Found {len(problems)} invalid text-run property problem(s) "
                "PowerPoint rejects:"
            )
            for problem in problems:
                print(f"  {problem}")
            print(
                "  Fix: keep at most one fill/effect/underline/font child per a:rPr, "
                "a:endParaRPr, or a:defRPr and place children in ISO-29500 order "
                "(ln, fill, effect, highlight, underline, latin/ea/cs/sym, hlink, rtl, extLst)."
            )
            return False
        if self.verbose:
            print("PASSED - Text-run properties satisfy slot uniqueness and schema order")
        return True

    def _slide_object_type(self, non_visual_property) -> str:
        owner = next(
            (
                ancestor
                for ancestor in non_visual_property.iterancestors()
                if self._local_name(ancestor.tag) in self.SLIDE_OBJECT_TYPES
            ),
            None,
        )
        if owner is None:
            return "object"

        owner_name = self._local_name(owner.tag)
        if owner_name != "graphicFrame":
            return self.SLIDE_OBJECT_TYPES[owner_name]

        graphic_data = owner.find(f".//{{{self.DRAWINGML_NAMESPACE}}}graphicData")
        uri = graphic_data.get("uri", "") if graphic_data is not None else ""
        if uri.endswith("/table"):
            return "table"
        if uri.endswith("/chart"):
            return "chart"
        return self.SLIDE_OBJECT_TYPES[owner_name]

    def validate_slide_shape_ids(self):
        """Require every p:cNvPr ID to be unique within its slide shape tree."""

        import lxml.etree

        problems = []
        namespace = {"p": self.PRESENTATIONML_NAMESPACE}

        for slide in sorted(self.unpacked_dir.glob("ppt/slides/slide*.xml")):
            relative = slide.relative_to(self.unpacked_dir).as_posix()
            try:
                root = lxml.etree.parse(str(slide)).getroot()
            except (lxml.etree.XMLSyntaxError, OSError) as exc:
                problems.append(f"{relative}: could not inspect p:cNvPr IDs: {exc}")
                continue

            shape_tree = root.find(
                f"{{{self.PRESENTATIONML_NAMESPACE}}}cSld/"
                f"{{{self.PRESENTATIONML_NAMESPACE}}}spTree"
            )
            if shape_tree is None:
                continue

            by_id = {}
            for non_visual_property in shape_tree.xpath(
                ".//p:cNvPr", namespaces=namespace
            ):
                shape_id = non_visual_property.get("id")
                if shape_id is None:
                    continue
                by_id.setdefault(shape_id, []).append(
                    {
                        "type": self._slide_object_type(non_visual_property),
                        "name": non_visual_property.get("name", ""),
                        "line": non_visual_property.sourceline,
                    }
                )

            for shape_id, objects in by_id.items():
                if len(objects) < 2:
                    continue
                descriptions = "; ".join(
                    f"{obj['type']} name={obj['name']!r} line={obj['line'] or '?'}"
                    for obj in objects
                )
                problems.append(
                    f"{relative}: duplicate p:cNvPr id={shape_id!r}: {descriptions}"
                )

        if problems:
            print(
                "FAILED - Found "
                f"{len(problems)} duplicate slide shape ID problem(s) PowerPoint rejects:"
            )
            for problem in problems:
                print(f"  {problem}")
            print(
                "  Fix: assign every p:cNvPr on the same slide a unique numeric ID. "
                "objectName/name labels the object but does not reserve or replace its ID."
            )
            return False

        if self.verbose:
            print("PASSED - Every slide has unique p:cNvPr shape IDs")
        return True

    def validate_non_negative_extents(self):
        """Reject negative DrawingML extents that PowerPoint cannot open."""

        import lxml.etree

        problems = []
        extent_tags = {
            f"{{{self.DRAWINGML_NAMESPACE}}}ext",
            f"{{{self.DRAWINGML_NAMESPACE}}}chExt",
        }

        for xml_file in sorted(self.unpacked_dir.glob("ppt/slides/slide*.xml")):
            relative = xml_file.relative_to(self.unpacked_dir).as_posix()
            try:
                root = lxml.etree.parse(str(xml_file)).getroot()
            except (lxml.etree.XMLSyntaxError, OSError) as exc:
                problems.append(f"{relative}: could not inspect extents: {exc}")
                continue

            for element in root.iter():
                if element.tag not in extent_tags:
                    continue
                for attribute in ("cx", "cy"):
                    raw_value = element.get(attribute)
                    if raw_value is None:
                        continue
                    try:
                        value = int(raw_value)
                    except ValueError:
                        problems.append(
                            f"{relative}: invalid {attribute}={raw_value!r} "
                            "on DrawingML extent"
                        )
                        continue
                    if value < 0:
                        problems.append(
                            f"{relative}: negative DrawingML extent "
                            f"{attribute}={value}; normalize shape/line endpoints "
                            "so cx/cy are non-negative"
                        )

        if problems:
            print(
                "FAILED - Found "
                f"{len(problems)} negative or invalid DrawingML extent problem(s) "
                "PowerPoint rejects:"
            )
            for problem in problems:
                print(f"  {problem}")
            return False

        if self.verbose:
            print("PASSED - All slide DrawingML extents are non-negative")
        return True

    def _package_map(self) -> dict:
        wanted = []
        wanted += list(self.unpacked_dir.glob("[[]Content_Types[]].xml"))
        wanted += list(self.unpacked_dir.glob("ppt/presentation.xml"))
        wanted += list(self.unpacked_dir.glob("ppt/theme/*.xml"))
        wanted += list(self.unpacked_dir.glob("ppt/theme/_rels/*.rels"))
        wanted += list(self.unpacked_dir.glob("ppt/charts/chart*.xml"))
        for group in ("slideMasters", "notesMasters", "handoutMasters"):
            wanted += list(self.unpacked_dir.glob(f"ppt/{group}/*.xml"))
            wanted += list(self.unpacked_dir.glob(f"ppt/{group}/_rels/*.rels"))
        return {
            p.relative_to(self.unpacked_dir).as_posix(): p.read_bytes()
            for p in wanted
            if p.is_file()
        }

    def validate_master_theme_uniqueness(self):
        from helpers.pptx_theme import _NOTES_MASTERS, live_shared_master_themes

        shared = live_shared_master_themes(self._package_map())
        if shared:
            print(f"FAILED - Found {len(shared)} master(s) sharing a theme part:")
            for message in shared:
                print(f"  {message}")
            if any(m.startswith(_NOTES_MASTERS) for m in shared):
                print("  Fix: in ppt/presentation.xml, move <p:notesMasterIdLst> back to "
                      "directly after <p:sldIdLst>. PowerPoint reads that happily.")
            else:
                print("  Fix: give each master its own theme part.")
            return False

        if self.verbose:
            print("PASSED - No master shares a theme part in a way PowerPoint refuses")
        return True

    def validate_charts(self):
        from helpers.pptx_chart import find_chart_problems

        problems = find_chart_problems(self._package_map())
        if problems:
            print(f"FAILED - Found {len(problems)} chart problem(s) PowerPoint rejects:")
            for message in problems:
                print(f"  {message}")
            return False

        if self.verbose:
            print("PASSED - Charts satisfy the constraints PowerPoint enforces")
        return True

    def _original_slide_defects(self, schema) -> set[str]:
        import tempfile
        import zipfile

        from helpers.pptx_slide import SLIDE_PART_RE, fatal_slide_errors

        if self.original_file is None:
            return set()

        found: set[str] = set()
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            try:
                with zipfile.ZipFile(self.original_file, "r") as zf:
                    safe_extract(zf, temp_path)
            except (zipfile.BadZipFile, ValueError, OSError):
                return set()  

            for part in sorted(temp_path.rglob("*.xml")):
                relative = part.relative_to(temp_path).as_posix()
                if not SLIDE_PART_RE.fullmatch(relative):
                    continue
                ok, errors = self._validate_single_file_xsd(
                    part.resolve(), temp_path.resolve(), schema_path=schema
                )
                if ok is None or ok or not errors:
                    continue
                found |= set(fatal_slide_errors(set(errors)))
        return found

    def validate_slides(self):
        from helpers.pptx_slide import (
            SLIDE_PART_RE,
            fatal_slide_errors,
            is_schema_verdict,
        )

        schema = self.schemas_dir / self.SCHEMA_MAPPINGS["ppt"]
        inherited = self._original_slide_defects(schema)
        problems: list[str] = []
        broken: list[str] = []

        for xml_file in self.xml_files:
            relative = xml_file.relative_to(self.unpacked_dir).as_posix()
            if not SLIDE_PART_RE.fullmatch(relative):
                continue
            ok, errors = self._validate_single_file_xsd(
                xml_file.resolve(), self.unpacked_dir.resolve(), schema_path=schema
            )
            if ok is None or not errors:
                continue

            unreadable = [f"{relative}: {e}" for e in errors if not is_schema_verdict(e)]
            if unreadable:
                broken.extend(unreadable)
                continue
            if ok:
                continue

            for message in fatal_slide_errors(set(errors)):
                if message in inherited:
                    continue  
                problems.append(f"{relative}: {message}")

        if broken:
            print(f"FAILED - Could not check {len(broken)} slide part(s):")
            for message in sorted(broken):
                print(f"  {message[:240]}")

        if problems:
            print(f"FAILED - Found {len(problems)} slide problem(s) PowerPoint rejects:")
            for message in sorted(problems):
                print(f"  {message[:240]}")

        if broken or problems:
            return False

        if self.verbose:
            print("PASSED - Slide XML has none of the defects PowerPoint refuses")
        return True

    def _get_schema_path(self, xml_file):
        if xml_file.parent.name == "charts" and xml_file.name.startswith("chart"):
            return None
        return super()._get_schema_path(xml_file)

    def _preprocess_for_schema(self, xml_doc, relative_path):
        if relative_path.as_posix() != "ppt/presentation.xml":
            return xml_doc

        root = xml_doc.getroot()
        ns = f"{{{self.PRESENTATIONML_NAMESPACE}}}"
        notes = root.find(f"{ns}notesMasterIdLst")
        slides = root.find(f"{ns}sldIdLst")
        if notes is None or slides is None:
            return xml_doc

        children = list(root)
        if children.index(notes) < children.index(slides):
            return xml_doc  

        root.remove(notes)
        root.insert(list(root).index(slides), notes)
        return xml_doc

    def validate_uuid_ids(self):
        import lxml.etree

        errors = []
        uuid_pattern = re.compile(
            r"^[\{\(]?[0-9A-Fa-f]{8}-?[0-9A-Fa-f]{4}-?[0-9A-Fa-f]{4}-?[0-9A-Fa-f]{4}-?[0-9A-Fa-f]{12}[\}\)]?$"
        )

        for xml_file in self.xml_files:
            try:
                root = lxml.etree.parse(str(xml_file)).getroot()

                for elem in root.iter():
                    for attr, value in elem.attrib.items():
                        attr_name = attr.split("}")[-1].lower()
                        if attr_name == "id" or attr_name.endswith("id"):
                            if self._looks_like_uuid(value):
                                if not uuid_pattern.match(value):
                                    errors.append(
                                        f"  {xml_file.relative_to(self.unpacked_dir)}: "
                                        f"Line {elem.sourceline}: ID '{value}' appears to be a UUID but contains invalid hex characters"
                                    )

            except (lxml.etree.XMLSyntaxError, Exception) as e:
                errors.append(
                    f"  {xml_file.relative_to(self.unpacked_dir)}: Error: {e}"
                )

        if errors:
            print(f"FAILED - Found {len(errors)} UUID ID validation errors:")
            for error in errors:
                print(error)
            return False
        else:
            if self.verbose:
                print("PASSED - All UUID-like IDs contain valid hex values")
            return True

    def _looks_like_uuid(self, value):
        clean_value = value.strip("{}()").replace("-", "")
        return len(clean_value) == 32 and all(c.isalnum() for c in clean_value)

    def validate_slide_layout_ids(self):
        import lxml.etree

        errors = []

        slide_masters = list(self.unpacked_dir.glob("ppt/slideMasters/*.xml"))

        if not slide_masters:
            if self.verbose:
                print("PASSED - No slide masters found")
            return True

        for slide_master in slide_masters:
            try:
                root = lxml.etree.parse(str(slide_master)).getroot()

                rels_file = slide_master.parent / "_rels" / f"{slide_master.name}.rels"

                if not rels_file.exists():
                    errors.append(
                        f"  {slide_master.relative_to(self.unpacked_dir)}: "
                        f"Missing relationships file: {rels_file.relative_to(self.unpacked_dir)}"
                    )
                    continue

                rels_root = lxml.etree.parse(str(rels_file)).getroot()

                valid_layout_rids = set()
                for rel in rels_root.findall(
                    f".//{{{self.PACKAGE_RELATIONSHIPS_NAMESPACE}}}Relationship"
                ):
                    rel_type = rel.get("Type", "")
                    if "slideLayout" in rel_type:
                        valid_layout_rids.add(rel.get("Id"))

                for sld_layout_id in root.findall(
                    f".//{{{self.PRESENTATIONML_NAMESPACE}}}sldLayoutId"
                ):
                    r_id = sld_layout_id.get(
                        f"{{{self.OFFICE_RELATIONSHIPS_NAMESPACE}}}id"
                    )
                    layout_id = sld_layout_id.get("id")

                    if r_id and r_id not in valid_layout_rids:
                        errors.append(
                            f"  {slide_master.relative_to(self.unpacked_dir)}: "
                            f"Line {sld_layout_id.sourceline}: sldLayoutId with id='{layout_id}' "
                            f"references r:id='{r_id}' which is not found in slide layout relationships"
                        )

            except (lxml.etree.XMLSyntaxError, Exception) as e:
                errors.append(
                    f"  {slide_master.relative_to(self.unpacked_dir)}: Error: {e}"
                )

        if errors:
            print(f"FAILED - Found {len(errors)} slide layout ID validation errors:")
            for error in errors:
                print(error)
            print(
                "Remove invalid references or add missing slide layouts to the relationships file."
            )
            return False
        else:
            if self.verbose:
                print("PASSED - All slide layout IDs reference valid slide layouts")
            return True

    def validate_no_duplicate_slide_layouts(self):
        import lxml.etree

        errors = []
        slide_rels_files = list(self.unpacked_dir.glob("ppt/slides/_rels/*.xml.rels"))

        for rels_file in slide_rels_files:
            try:
                root = lxml.etree.parse(str(rels_file)).getroot()

                layout_rels = [
                    rel
                    for rel in root.findall(
                        f".//{{{self.PACKAGE_RELATIONSHIPS_NAMESPACE}}}Relationship"
                    )
                    if "slideLayout" in rel.get("Type", "")
                ]

                if len(layout_rels) > 1:
                    errors.append(
                        f"  {rels_file.relative_to(self.unpacked_dir)}: has {len(layout_rels)} slideLayout references"
                    )

            except Exception as e:
                errors.append(
                    f"  {rels_file.relative_to(self.unpacked_dir)}: Error: {e}"
                )

        if errors:
            print("FAILED - Found slides with duplicate slideLayout references:")
            for error in errors:
                print(error)
            return False
        else:
            if self.verbose:
                print("PASSED - All slides have exactly one slideLayout reference")
            return True

    def validate_notes_slide_references(self):
        import lxml.etree

        errors = []
        notes_slide_references = {}  

        slide_rels_files = list(self.unpacked_dir.glob("ppt/slides/_rels/*.xml.rels"))

        if not slide_rels_files:
            if self.verbose:
                print("PASSED - No slide relationship files found")
            return True

        for rels_file in slide_rels_files:
            try:
                root = lxml.etree.parse(str(rels_file)).getroot()

                for rel in root.findall(
                    f".//{{{self.PACKAGE_RELATIONSHIPS_NAMESPACE}}}Relationship"
                ):
                    rel_type = rel.get("Type", "")
                    if "notesSlide" in rel_type:
                        part = opc_target(
                            rel.get("Target", ""),
                            rels_source_part(rels_file, self.unpacked_dir),
                            rel.get("TargetMode", ""),
                        )
                        if part:
                            slide_name = rels_file.stem.replace(
                                ".xml", ""
                            )  

                            notes_slide_references.setdefault(part, []).append(
                                (slide_name, rels_file)
                            )

            except (lxml.etree.XMLSyntaxError, Exception) as e:
                errors.append(
                    f"  {rels_file.relative_to(self.unpacked_dir)}: Error: {e}"
                )

        for target, references in notes_slide_references.items():
            if len(references) > 1:
                slide_names = [ref[0] for ref in references]
                errors.append(
                    f"  Notes slide '{target}' is referenced by multiple slides: {', '.join(slide_names)}"
                )
                for slide_name, rels_file in references:
                    errors.append(f"    - {rels_file.relative_to(self.unpacked_dir)}")

        if errors:
            print(
                f"FAILED - Found {len([e for e in errors if not e.startswith('    ')])} notes slide reference validation errors:"
            )
            for error in errors:
                print(error)
            print("Each slide may optionally have its own slide file.")
            return False
        else:
            if self.verbose:
                print("PASSED - All notes slide references are unique")
            return True


if __name__ == "__main__":
    raise RuntimeError("This module should not be run directly.")
