import re

from unstructured.documents.elements import Element

from abstracted.jurisdictions import Jurisdiction

from abstracted.docx import TableExtnded

# GLOBALS

# FIXME shouldn't this be a function in the jurisdictions module?
JUR_NAMES_PATTERNS = {
    j: re.compile(rf"\b{re.escape(j.value)}\b", re.IGNORECASE)
    for j in Jurisdiction
    if j != Jurisdiction.MULTIPLE
}

# HELPERS


def add_juridiction_to_doc_title(
    doc_title: str,
    jurisdiction: Jurisdiction,
) -> str:
    """
    Modifies document title string
    """
    file_name = doc_title.rpartition(".")[0]
    return f"{file_name} ({jurisdiction.value})"


def infer_jurisdictions_from_docx_elements(
    docs_elements: list[Element],
) -> list[Jurisdiction]:
    """
    Infer jurisdictions from a list of docx elements.
    """
    found = {j: False for j in Jurisdiction if j != Jurisdiction.MULTIPLE}

    # FIXME why not use jurisdiction.infer ?
    def check_text(text):
        for jur, regex in JUR_NAMES_PATTERNS.items():
            if found.get(jur):
                continue
            if regex.match(text):
                found[jur] = True

    for elem in docs_elements:
        if isinstance(elem, TableExtnded):
            table = elem.metadata.docx_table
            if not table:
                continue
            for row in table.rows:
                check_text(row.cells[0].text)
        else:
            check_text(elem.text)
    return [item for item in found if found[item]]


def infer_jurisdictions_from_text(text: str) -> list[Jurisdiction]:
    """
    Infer jurisdictions from text.
    """
    if not text:
        raise ValueError("No jurisdiction: No/empty text provided")

    found = {j: False for j in Jurisdiction if j != Jurisdiction.MULTIPLE}

    for line in text.strip().splitlines():
        text = line.strip()

        # FIXME consolidate this with check_text above
        for jur, regex in JUR_NAMES_PATTERNS.items():
            if found[jur]:
                continue
            if regex.search(text):
                found[jur] = True

    return [item for item in found if found[item]]


def extract_location_paragraph(text: str, doc_jurisdiction: Jurisdiction):
    """
    Extracts the paragraph for the selected jurisdiction from the text.
    """
    if not text:
        return text
    known_locations = infer_jurisdictions_from_text(
        text
    )
    if not known_locations:
        return text
    selected_location = doc_jurisdiction.value

    lines = text.strip().splitlines()
    result = []
    current_location = None
    current_location_line = None
    current_paragraph = []
    pre_location_text = []

    for line in lines:
        stripped = line.strip()
        title_jurisdiction = Jurisdiction.infer(stripped, allow_none=True)
        if (
            title_jurisdiction
            and title_jurisdiction.value
            and stripped.startswith(title_jurisdiction.value)
        ):
            title_jurisdiction = title_jurisdiction.value
            # Save previous paragraph if it's the one we want
            if current_location == selected_location and current_paragraph:
                result.append(current_location_line)
                result.extend(current_paragraph)
                break  # stop after finding the target location

            # Reset for new location
            current_location = title_jurisdiction
            current_location_line = stripped
            current_paragraph = []
        else:
            if current_location:
                current_paragraph.append(stripped)
            else:
                pre_location_text.append(stripped)

    # Handle edge case: if selected location is the last block
    if current_location == selected_location and current_paragraph:
        result = pre_location_text + [current_location_line] + current_paragraph
    elif not result and not current_location:
        return text
    elif not result and (current_location and current_location != selected_location):
        # If we didn't find the location, return the text before the first location occurrence
        result = pre_location_text
    return "\n".join(result)


def filter_doc_elements_by_jurisdiction(
    elements: list[Element],
    jurisdiction: Jurisdiction,
) -> list[Element]:
    """
    This unsets the element.text value for elements outside the selected jurisdiction.
    """
    if not elements or not jurisdiction:
        return elements

    selected_location = jurisdiction.value
    current_location = None
    current_location_idx = None
    search_result_idx = None
    pre_location_idx = []

    element_idx_map = {idx: [] for idx in range(len(elements))}

    for idx, element in enumerate(elements):
        text = element.text
        if isinstance(element, TableExtnded):
            continue
        title_jurisdiction = Jurisdiction.infer(text, allow_none=True)
        if (
            title_jurisdiction
            and title_jurisdiction.value
            and text.startswith(title_jurisdiction.value)
        ):
            title_jurisdiction = title_jurisdiction.value
            # Save previous paragraph id if it's the one we want
            if (
                current_location == selected_location
                and current_location_idx is not None
            ):
                search_result_idx = current_location_idx
                break  # stop after finding the target location

            # Reset for new location
            current_location = title_jurisdiction
            current_location_idx = idx
            element_idx_map[idx].append(idx)
            search_result_idx = None
        else:
            if current_location and current_location_idx is not None:
                element_idx_map[current_location_idx].append(idx)
            else:
                pre_location_idx.append(idx)

    # Handle edge case: if selected location is the last block
    if current_location == selected_location and current_location_idx:
        result_idx_ls = pre_location_idx + element_idx_map[current_location_idx]
    elif not search_result_idx and not current_location:
        return elements
    elif not search_result_idx and (
        current_location and current_location != selected_location
    ):
        # If we didn't find the location, return the text before the first location occurrence
        result_idx_ls = pre_location_idx
    else:
        if search_result_idx is None:
            raise ValueError
        result_idx_ls = pre_location_idx + element_idx_map[search_result_idx]

    # Extract the elements corresponding to the indices
    for idx in range(len(elements)):
        if idx not in result_idx_ls and not isinstance(elements[idx], TableExtnded):
            # Unset the text for elements outside the selected jurisdiction
            # and not a table
            elements[idx].text = ""
    return elements
