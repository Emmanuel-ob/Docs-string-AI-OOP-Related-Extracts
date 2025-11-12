import re
from difflib import SequenceMatcher

from unstructured.documents.elements import Element

from abstracted.ingestion.files import FileObj

from abstracted.docx import get_obj_type
from abstracted.log import log
from abstracted.toc import TocStylesMap

# CONSTANTS

FOOTER_TITLE_PATTERN = re.compile(r"^(.+ 20[2-3][0-9])([ \t]+\d{1,3})?[ ]*$")

DOC_SUFFIX_PATTERN = re.compile(r"\.docx?$", re.IGNORECASE)
PDF_SUFFIX_PATTERN = re.compile(r"\.pdf$", re.IGNORECASE)
FINAL_PUBLISHED_PATTERN = re.compile(r"FINAL PUBLISHED", re.IGNORECASE)

STRIP_START_PATTERN = re.compile(r"^[ \t-]+")
STRIP_END_PATTERN = re.compile(r"[ \t-]+$")

# HELPERS


def filter_out_toc_sections(
    docs: list[Element],
    toc_styles: TocStylesMap,
) -> list[Element]:
    """
    Filter out table of contents sections.
    """
    return [
        doc
        for doc in docs
        if getattr(doc.metadata, "orig_style", None) not in toc_styles
    ]


def most_common_substr(strings: list[str], min_length=5, verbose=True) -> str | None:
    """
    Find the most common substring in a list of strings.
    """
    if len(strings) < 2:
        if verbose:
            log.debug("most_common_substr: Not enough strings to compare, skipping")
        return None
    counts = {}
    for i in range(0, len(strings)):
        for j in range(i + 1, len(strings)):
            string1, string2 = strings[i], strings[j]
            matcher = SequenceMatcher(None, string1, string2)
            match = matcher.find_longest_match(0, len(string1), 0, len(string2))
            matching_substring = string1[match.a : match.a + match.size]
            counts[matching_substring] = counts.get(matching_substring, 0) + 1

    # counts = {k: v for k, v in counts.items() if not k.strip().startswith("– ")}
    largest = max(counts.items(), key=lambda item: item[1])
    largest = (largest[0] or "").strip()
    return largest if len(largest) >= min_length else None


def clean_head_foot_text(text: str) -> str:
    """
    Clean header/footer text.
    """
    return (
        # common unicode chars to ascii equivalents, and remove some boilerplate
        text.replace("–", "-")
        .replace("’", "'")
        .replace("“", '"')
        .replace("”", '"')
        .replace("…", "...")
        .replace("—", "-")
        .replace("•", "-")
        .replace("allenovery.com", "")
        .replace("© Allen & Overy LLP", "")
    )


def infer_title_from_repeating_header_footer_text(
    docs: list[Element],
    min_length=7,
    verbose=True,
) -> str | None:
    """
    Infer the title from repeating header/footer text.
    """
    doc_types = ("Header", "Footer")
    heads_foots = [
        clean_head_foot_text(doc.text)
        for doc in docs
        if get_obj_type(doc) in doc_types
        and len(doc.text) < 100
        and "This Memorandum has been prepared" not in doc.text
        and "Country" not in doc.text
    ]
    heads_foots = [hf for hf in heads_foots if len(hf.split(" ")) > 1]

    retval = most_common_substr(heads_foots, min_length=min_length)
    if retval:
        if re.match(FOOTER_TITLE_PATTERN, retval):
            retval = re.sub(FOOTER_TITLE_PATTERN, r"\1", retval).strip()
    else:
        if verbose:
            log.info("Could not infer document title from headers/footers")
    return retval


def infer_title_from_primary_footer(
    docs: list[Element],
    min_length=7,
    verbose=True,
) -> str | None:
    """
    Infer the title from the primary footer.
    """
    primary_foots = [
        doc
        for doc in docs
        if get_obj_type(doc) == "Footer"
        and getattr(doc.metadata, "header_footer_type", None) == "primary"
        and "country" not in doc.text.lower()
    ]

    if len(primary_foots) == 0 and verbose:
        log.info("Could not infer document title from primary footer")
        return None

    if len(primary_foots) > 1:
        log.warning("WARNING: Found more than one primary footer, using the first one.")

    foot_doc = next(iter(primary_foots))
    if foot_doc and re.match(FOOTER_TITLE_PATTERN, foot_doc.text):
        retval = re.sub(FOOTER_TITLE_PATTERN, r"\1", foot_doc.text).strip()
        if len(retval) >= min_length:
            return retval

    if verbose:
        log.info("Could not infer document title from primary footer")

    return None


# SERVICES


def infer_title_from_docs(
    docs: list[Element],
    min_length=8,
    verbose=True,
) -> str | None:
    """
    Infer the title from a list of documents.
    """
    source = "No matches"
    doc_title = infer_title_from_repeating_header_footer_text(docs, min_length, verbose)

    if doc_title:
        source = "repeating header/footer text"
    else:
        doc_title = infer_title_from_primary_footer(docs, min_length, verbose)
        if doc_title:
            source = "primary footer"

    # TODO try metadata field 'title' (from doc properties) if still None

    if doc_title:
        doc_title = re.sub(STRIP_START_PATTERN, "", doc_title)
        doc_title = re.sub(STRIP_END_PATTERN, "", doc_title)

    if verbose:
        log.info(f"Document title inferred: '{doc_title}' (source: {source})")

    return doc_title


def infer_title_from_file(file: FileObj, verbose=True) -> str:
    """
    Infer the title from a file.
    """
    retval = file.name
    retval = re.sub(DOC_SUFFIX_PATTERN, "", retval)
    # retval = re.sub(PDF_SUFFIX_PATTERN, "", retval)
    retval = re.sub(FINAL_PUBLISHED_PATTERN, "", retval)
    retval = re.sub(STRIP_START_PATTERN, "", retval)
    retval = re.sub(STRIP_END_PATTERN, "", retval)
    if verbose:
        log.info(f"Inferring title from filename: '{file.name}' -> '{retval}'")
    return retval
