from enum import Enum

import orjson
from docx.table import Table as DocxTable

from abstracted.config import Config
from abstracted.markdown import convert_row_lists_to_markdown

from abstracted.log import log

# FIXME remove this hardcoding of content - detect column grouping in the source document instead
MERGEABLE_ROWS_VALUES = ["Controller to controller", "Controller to processor"]


class TableFormat(str, Enum):
    """Different structured data formats that a table can be represented using"""

    markdown = "markdown"
    json = "json"
    html = "html"




def convert_docx_table_to_structured_text(
    table: DocxTable,
    format: TableFormat = TableFormat(Config.DEFAULT_TABLE_TO_TEXT_FORMAT),
) -> str:
    """
    Convert a docx table to structured text format (markdown, json, or html).
    Handles merged cells and formatting.
    """

    def docx_table_to_markdown(table: DocxTable) -> str:
        """
        Convert a docx table to a markdown table.
        Handles merged cells and formatting.
        """
        rows = []
        max_cols = 0
        # Iterate through rows and handle merged cells
        for i, row in enumerate(table.rows):
            row_data = []
            for j, cell in enumerate(row.cells):
                # Check if the cell is merged from a previous row or column
                if cell._tc.getparent().tag.endswith("tblRow"):
                    cell_text = (
                        cell.text.strip().replace("\n", "<br>").replace("|", "\\|")
                    )
                    # Adjust for merged columns
                    if (
                        cell._tc.getparent().getparent().getchildren().index(cell._tc)
                        != j
                    ):
                        continue  # Skip merged cells
                    row_data.append(cell_text)
                else:
                    row_data.append(cell.text.strip())

            max_cols = max(max_cols, len(row_data))
            rows.append(row_data)

        return convert_row_lists_to_markdown(rows)

    def docx_table_to_json(table: DocxTable) -> str:
        """
        Convert a docx table to JSON format.
        Handles merged cells and formatting.
        """
        table_data = {"data": []}
        rows_ls = []

        # Extract headers (the first row in the table)
        header_row = table.rows[0]
        headers = [cell.text.strip() for cell in header_row.cells]

        # Extract the rest of the rows and handle merged cells
        for row in table.rows[1:]:
            row_data = []
            for i, cell in enumerate(row.cells):
                cell_text = cell.text.strip()
                row_data.append(cell_text)
            rows_ls.append(row_data)
        for row in rows_ls:
            table_data["data"].append({headers[i]: row[i] for i in range(len(headers))})
        return orjson.dumps(table_data).decode("utf-8")

    def docx_table_to_html(table: DocxTable) -> str:
        """
        Convert a docx table to HTML format.
        Handles merged cells and formatting.
        """
        html_table = "<table border='1'>\n"

        # Handling table header (first row)
        header_row = table.rows[0]
        html_table += "<thead>\n<tr>"
        for cell in header_row.cells:
            html_table += f"<th>{cell.text.strip()}</th>"
        html_table += "</tr>\n</thead>\n"

        # Handling the rest of the table rows
        html_table += "<tbody>\n"
        for i, row in enumerate(table.rows[1:]):  # Skip the header
            html_table += "<tr>"
            for cell in row.cells:
                # Check if the cell is merged vertically or horizontally
                cell_text = cell.text.replace("\n", "<br/>").strip()

                # Check for colspan and rowspan in merged cells
                cell_xml = cell._tc
                colspan = 1
                rowspan = 1

                # Check if the cell has a colspan attribute
                if cell_xml.get("v:colspan", None):
                    colspan = int(cell_xml.get("v:colspan", None))

                # Check if the cell has a rowspan attribute
                if cell_v_rowspan := cell_xml.get("v:rowspan", None):
                    rowspan = int(cell_v_rowspan)

                # Create the cell with the appropriate colspan and rowspan
                html_table += (
                    f"<td colspan='{colspan}' rowspan='{rowspan}'>{cell_text}</td>"
                )

            html_table += "</tr>\n"
        html_table += "</tbody>\n</table>\n"
        return html_table

    if format == TableFormat.markdown:
        return docx_table_to_markdown(table)
    elif format == TableFormat.json:
        return docx_table_to_json(table)
    elif format == TableFormat.html:
        return docx_table_to_html(table)
    else:
        raise ValueError(f"Unsupported format: {format}")


def convert_rows_to_structured_text(
    rows: list[list[str]],
    format: TableFormat = TableFormat(Config.DEFAULT_TABLE_TO_TEXT_FORMAT),
) -> str:
    """
    Convert a list of lists of strings to a structured text format.
    """

    def convert_to_json_table(rows: list[list[str]]) -> str:
        """
        Convert a list of lists to a JSON table.
        """
        # Create a list of dictionaries for each row
        json_table = []
        headers = rows[0]
        for row in rows[1:]:
            json_table.append({headers[i]: row[i] for i in range(len(headers))})
        return orjson.dumps({"data": json_table}).decode("utf-8")

    def generate_html_table_row(row_data: list[str]):
        # FIXME remove this rule. detect column grouping in the source document instead
        if len(row_data) > 1:
            rest = row_data[1:]
            num_distinct = len(set(rest))
            if num_distinct == 1:
                if rest[0] in MERGEABLE_ROWS_VALUES:
                    return f'<tr><td>{row_data[0]}</td><td colspan="{len(rest)}">{rest[0]}</td></tr>'
            elif num_distinct < len(rest):
                # FIXME this scenario is currently unhandled, it should be handled
                log.warning("Partially grouped columns in row not implemented")

        return "<tr>" + "".join([f"<td>{cell}</td>" for cell in row_data]) + "</tr>"

    def convert_to_html_table(rows: list[list[str]]) -> str:
        """
        Convert a list of lists to an HTML table.
        """
        header = (
            "<thead>\n<tr>"
            + "".join([f"<th>{cell}</th>" for cell in rows[0]])
            + "</tr>\n</thead>\n"
        )
        body = "".join([generate_html_table_row(r) for r in rows[1:]])
        html_table = f"<table>\n<tbody>\n{header}{body}\n</tbody>\n</table>\n"
        return html_table

    if not rows or len(rows) == 0:
        return ""

    match format:
        case TableFormat.markdown:
            return convert_row_lists_to_markdown(rows)
        case TableFormat.json:
            return convert_to_json_table(rows)
        case TableFormat.html:
            return convert_to_html_table(rows)
        case _:
            raise ValueError(f"Unsupported format: {format}")
