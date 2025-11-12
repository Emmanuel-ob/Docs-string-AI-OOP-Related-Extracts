import asyncio
import re
import sys
from collections import defaultdict
from pathlib import Path

from docx import Document
from docx.document import Document as DocumentObject
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from lxml import etree
from unstructured.documents.elements import Element

from abstracted.graph.graph import Graph
from abstracted.graph.graph_doc import add_to_graph_from_toc
from abstracted.graph.graph_softlinks import add_softlinks_to_graph
from abstracted.graph.low_level.backend_type import GraphBackendType
from abstracted.graph.nodes_and_rels import NodeType, RelType
from abstracted.ingestion.documents.docs import filter_out_toc_sections
from abstracted.ingestion.documents.docx import partition_docx
from abstracted.ingestion.documents.format_parse.survey_doc import (
    STYLE_TO_CATEGORY_DEPTH_MAP,
    STYLE_TO_ELEMENT_MAP,
    TOC_STYLES,
)
from abstracted.ingestion.documents.softlinks_per_key import find_soft_links_per_key
from abstracted.ingestion.documents.toc import Toc, create_toc_processor, get_prefix_from_key

ENGLISH = "eng"


def build_text_bookmark_mapping(docs: list[Element], mapping: list[dict]) -> list[dict]:
    """
    Updates an existing mapping list with bookmark names from unstructured elements.
    Each mapping should have: {"text": ..., "replacement": ..., "heading": ...}
    Returns the updated mapping with {"text", "replacement", "heading", "bookmark"}.
    """

    print(f"docs has {len(docs)} elements.")

    # Update mappings with bookmarks
    for m in mapping:
        title = m["replacement_heading"].strip()
        for el in docs:
            if title in el.text.strip():
                bookmarks = getattr(el.metadata, "bookmarks", None)
                if bookmarks and len(bookmarks) > 0:
                    bookmark_name = bookmarks[0].get("text")
                    m["bookmark"] = bookmark_name
                    print(f"🔍 Found bookmark '{bookmark_name}' for text '{title}'")
                    break

    print(
        f"✅ Updated mapping with {sum(1 for m in mapping if m.get('bookmark', None))} bookmarks found."
    )
    return mapping


def create_internal_hyperlink(run, bookmark_name, display_text, text_to_find):
    """
    Replaces a numeric reference (e.g. '3.5') inside run.text with an internal hyperlink (e.g. 'A3.5').
    Keeps other text normal, and makes the hyperlink text bold and non-underlined.
    """
    parent = run._element
    text = run.text

    # Find numeric pattern (like '3.5')
    pat = re.compile(
        r"(?<![A-Za-z0-9.])" + re.escape(text_to_find) + r"(?:\.\d+)*(?![%\w])"
    )
    match = pat.search(run.text)
    if not match:
        return  # nothing to replace

    # Split text into parts
    before = text[: match.start()]
    after = text[match.end() :]

    # Replace the current run text with the "before" part
    run.text = before

    # --- Create hyperlink element ---
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("w:anchor"), bookmark_name)
    hyperlink.set(qn("w:history"), "1")

    # Create new run (the linked text)
    new_run = OxmlElement("w:r")
    rPr = OxmlElement("w:rPr")

    # Bold formatting
    bold = OxmlElement("w:b")
    rPr.append(bold)

    # Black text, no underline
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "000000")
    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "none")

    rPr.append(color)
    rPr.append(underline)
    new_run.append(rPr)

    # Add hyperlink display text
    text_elem = OxmlElement("w:t")
    text_elem.text = display_text
    new_run.append(text_elem)

    hyperlink.append(new_run)

    # Insert hyperlink after the current run
    parent.addnext(hyperlink)

    # Add the remaining text (after part)
    if after:
        # If after-text starts immediately (like 'below'), ensure a space is preserved
        if not after.startswith(" "):
            after = " " + after

        after_run = OxmlElement("w:r")
        t = OxmlElement("w:t")
        t.set(qn("xml:space"), "preserve")  # Preserve leading/trailing spaces
        t.text = after
        after_run.append(t)
        hyperlink.addnext(after_run)


def get_heading_index(heading_text: str, prefix: str, doc: DocumentObject) -> int:
    """
    Returns the index of the paragraph with the given heading text.
    """
    for i, p in enumerate(doc.paragraphs):
        if p.text.strip() == heading_text.strip():
            print(f"🔍 Found heading '{prefix} {heading_text}' at paragraph index {i}")
            return i
    return -1


def replace_text_with_bookmark_links(
    doc_path: str, mapping: list[dict], output_path: str
):
    """
    Replaces multiple texts in a Word document with hyperlinks to bookmarks.
    """
    doc = Document(doc_path)

    for m in mapping:
        text_to_find = m["text"]
        display_text = m["replacement"]
        bookmark_name = m.get("bookmark")
        section_heading = m.get("heading", None)
        if not section_heading:
            continue  # skip if no heading provided

        if not bookmark_name:
            print(f"⚠️ Skipping '{text_to_find}' (no bookmark found)")
            continue

        replaced = False

        heading_idx = get_heading_index(section_heading, m.get("prefix", None), doc)
        if heading_idx == -1:
            print(f"⚠️ Skipping, heading not found: '{section_heading}'")
            continue

        for idx, p in enumerate(doc.paragraphs):
            # ✅ Skip Table of Contents paragraphs
            if p.style and p.style.name.startswith("TOC"):
                continue

            if text_to_find in p.text:
                for run in p.runs:
                    if text_to_find in run.text:
                        index_check = idx >= heading_idx
                        if not index_check:
                            print(
                                f"⚠️ Skipping '{text_to_find}' found before heading '{section_heading}'"
                            )
                            continue
                        input_prompt = (
                            f"🔍 Found '{text_to_find}' in paragraph: '{p.text}'.\n"
                            f"Replace '{text_to_find}' with '{display_text}'?\n"
                            "1: Yes, replace\n"
                            "2: Do not\n"
                            "Input 1 or 2 and Press Enter: "
                        )
                        response = input(input_prompt)
                        if response == "1":
                            create_internal_hyperlink(
                                run, bookmark_name, display_text, text_to_find
                            )
                            print(
                                f"🔗 Replaced '{text_to_find}' with link to '{bookmark_name}'"
                            )
                        replaced = True
                        break
            if replaced:
                break  # breaks out of paragraph loop too

    doc.save(output_path)
    print(f"✅ Updated document saved as: {output_path}")


def extract_headings_with_bookmarks(docs, sections_map):
    """
    Extract headings that have bookmarks and are within the specified styles.

    Returns a list of dicts with:
    - heading (first 20 chars of text)
    - bookmark
    - category_depth
    - orig_style
    """
    heading_with_bookmark = []

    for doc in docs:
        bookmarks = getattr(doc.metadata, "bookmarks", None)
        if bookmarks and len(bookmarks) > 0:
            bookmark_name = bookmarks[0].get("text")
            if (
                bookmark_name
                and doc.metadata.category_depth > 0
                and doc.metadata.orig_style in sections_map
            ):
                heading_with_bookmark.append(
                    {
                        "heading": doc.text,
                        "bookmark": bookmark_name,
                        "category_depth": doc.metadata.category_depth,
                        "orig_style": doc.metadata.orig_style,
                    }
                )

    return heading_with_bookmark


def generate_heading_prefixes(headings):
    """
    Generates hierarchical prefixes (e.g. A, A1, A1.1) for a list of heading dicts.

    Prints each heading with its prefix.
    """
    counters = defaultdict(int)

    updated_headings = []
    for heading in headings:
        level = heading["category_depth"]

        # Step 1: Increment current level
        counters[level] += 1

        # Step 2: Reset all deeper levels
        for d in range(level + 1, 10):
            counters[d] = 0

        # Step 3: Build prefix
        if level == 1:
            prefix = chr(64 + counters[1])  # A, B, C...
        else:
            prefix = chr(64 + counters[1])
            number_parts = [str(counters[d]) for d in range(2, level + 1)]
            if number_parts:
                prefix += number_parts[0]
                if len(number_parts) > 1:
                    prefix += "".join(["." + part for part in number_parts[1:]])

        updated_headings.append(
            {
                "KEY": prefix,
                "title": heading["heading"],
                "level": level,
                # "bookmark": heading["bookmark"],
                "page": None,
            }
        )

        # print(f"{prefix} — {heading['heading']} (level: {level}, style: {heading['orig_style']})")
    return updated_headings


def create_graph(file_name: str, docs: list[Element], toc: Toc):
    graph = Graph(
        id_prefix="",
        description="Temp in memeory graph",
        backend_type=GraphBackendType.IN_MEMORY,
    )

    asyncio.run(
        add_to_graph_from_toc(
            graph,
            toc,
            file_name,
            docs,
        )
    )

    asyncio.run(
        add_softlinks_to_graph(
            graph,
            find_soft_links_per_key(docs=docs, toc=toc, use_toc_prefix=True),
            verbose=True,
        )
    )
    return graph


async def get_false_positives(graph):
    nodes = await graph.afind_all_matching_nodes({"node_type": NodeType.doc_section})
    node_ids = [node.element_id for node in nodes]

    rels = await graph.aget_all_relationships()
    node_rels_dict = {node_id: [] for node_id in node_ids}
    for rel in rels:
        if rel.from_node in node_ids and rel.rel_type == RelType.refers_to:
            node_rels_dict[rel.from_node].append(rel.to_node)
    node_rels_dict = {k: v for k, v in node_rels_dict.items() if v}

    node_rels_soflink_key_dict = {}
    for k, v in node_rels_dict.items():
        to_node_keys = []
        for node_id in v:
            node = await graph.aget_node(node_id)
            if node and node.soft_link_key:
                _softlink_key = node.soft_link_key.split()[0]
                # join everything except first word
                _text = " ".join(node.soft_link_key.split()[1:])
                to_node_keys.append((_softlink_key, _text))
        node_rels_soflink_key_dict[k] = to_node_keys

    nodes_count = len(nodes)
    false_p_count = 0
    false_p_ls = []
    for node in nodes:
        to_node_softlink_keys = node_rels_soflink_key_dict.get(node.element_id, [])
        if to_node_softlink_keys:
            node_softlink_key = node.soft_link_key.split()[0]
            node_text = " ".join(node.soft_link_key.split()[1:])
            for softlink_key, text in to_node_softlink_keys:
                if softlink_key not in node.content[
                    "direct"
                ] and not softlink_key.startswith("footnote"):
                    map = {
                        "text": get_prefix_from_key(softlink_key),
                        "replacement": softlink_key,
                        "replacement_heading": text,
                        "prefix": node_softlink_key,
                        "heading": node_text,
                    }
                    false_p_ls.append(map)
                    false_p_count += 1

    return {
        "nodes_count": nodes_count,
        "false_positives": false_p_ls,
        "false_positives_percent": false_p_count / nodes_count * 100
        if nodes_count > 0
        else 0,
    }


# ------------------------
# 🔧 Example usage
# ------------------------
if __name__ == "__main__":
    # Step 1: Define your known mappings
    if len(sys.argv) != 2:
        raise ValueError("Please provide a filepath for the word document to process")
    filepath = Path(sys.argv[1]).resolve()

    

    # Parse the document with unstructured
    docs = partition_docx(
        filename=filepath.as_posix(),
        languages=[ENGLISH],
        style_to_element_mapping=STYLE_TO_ELEMENT_MAP,
        style_category_depth_mapping=STYLE_TO_CATEGORY_DEPTH_MAP,
        unique_element_ids=True,
    )
    
    docs = filter_out_toc_sections(docs, TOC_STYLES)

    # Helpful debug to see all headings with bookmarks
    Sections_map = {"DPSectionHead": 1, "DPNum1": 2, "DPNum2": 3, "DPNum3": 4}
    # Step 1: Extract filtered headings
    heading_with_bookmark = extract_headings_with_bookmarks(docs, Sections_map)

    # Step 2: Generate and print prefixes
    json_toc = generate_heading_prefixes(heading_with_bookmark)

    processor = create_toc_processor()
    toc = processor.create_from_json(json_toc, docs, TOC_STYLES)

    graph = create_graph(filepath.name, docs, toc)

    response = asyncio.run(get_false_positives(graph))

    # Step 3: Enrich mapping with bookmarks
    mapping = build_text_bookmark_mapping(docs, response.get("false_positives", {}))

    # Step 4: Replace in Word and save
    output_filename = f"{filepath.stem}_updated.docx"
    output_filepath = filepath.parent / output_filename
    replace_text_with_bookmark_links(
        filepath.as_posix(), mapping, output_filepath.as_posix()
    )
